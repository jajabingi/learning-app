"""Source ingestion: an uploaded document -> text with its structure -> chunks with heading paths (a background job).

Formats: PDF (text layer; scanned pages need OCR, not supported yet), DOCX, PPTX (slides and speaker notes), Markdown,
plain text. Uploaded files are untrusted: types are checked by content, Office files are checked for zip bombs before
parsing, parsing runs in the worker (never in a request), and page / size / text limits bound the work.
"""
import hashlib
import io
import logging
import math
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException, status
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models.builder import SourceChunk, SourceDocument
from app.services import jobs, storage

log = logging.getLogger("recall.ingest")
settings = get_settings()

SOURCE_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".md": "text/markdown", ".markdown": "text/markdown",
    ".txt": "text/plain",
}
_OFFICE_MAIN_PART = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml"}
MAX_UNZIPPED_BYTES = 300 * 1024 * 1024
MAX_ZIP_ENTRIES = 10_000
MAX_ZIP_RATIO = 200
MAX_TEXT_CHARS = 3_000_000          # ~750k tokens: far more than one course needs

# Chunk sizes in characters (~4 characters per token for Latin scripts; an estimate, not a tokenizer).
TARGET_CHARS, MAX_CHARS, OVERLAP_CHARS = 2400, 3600, 300


def _bad(code: int, msg: str) -> HTTPException:
    return HTTPException(code, msg)


# ---------------- upload validation (in the request: cheap checks only) ----------------
def validate_source(filename: str, data: bytes) -> tuple[str, str]:
    """(media_type, safe filename) or 413/415/422. Content is checked, not just the extension."""
    safe = re.sub(r"[^\w.\- ]", "_", Path(filename or "").name, flags=re.UNICODE)[:200].strip() or "document"
    ext = Path(safe).suffix.lower()
    media = SOURCE_TYPES.get(ext)
    if media is None:
        raise _bad(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Upload a PDF, Word (.docx), PowerPoint (.pptx), Markdown or text file.")
    if len(data) > settings.max_source_mb * 1024 * 1024:
        raise _bad(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"The file is larger than {settings.max_source_mb} MB.")
    if not data:
        raise _bad(422, "The file is empty.")
    if ext == ".pdf" and b"%PDF-" not in data[:1024]:
        raise _bad(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "The file content is not a PDF.")
    if ext in _OFFICE_MAIN_PART:
        _check_office_zip(data, _OFFICE_MAIN_PART[ext])
    if media.startswith("text/"):
        _decode_text(data)
    return media, safe


def _check_office_zip(data: bytes, main_part: str) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            names = {i.filename for i in infos}
    except zipfile.BadZipFile:
        raise _bad(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "The file is not a valid Office document (.docx / .pptx).")
    if main_part not in names:
        raise _bad(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "The file content does not match its extension.")
    total = sum(i.file_size for i in infos)
    if (len(infos) > MAX_ZIP_ENTRIES or total > MAX_UNZIPPED_BYTES
            or any(i.compress_size and i.file_size / i.compress_size > MAX_ZIP_RATIO for i in infos if i.file_size > 1024 * 1024)):
        raise _bad(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "The document expands to too much data to process.")


def _decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise _bad(422, "Text files must be UTF-8 encoded.")
    if "\x00" in text:
        raise _bad(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "The file looks binary, not text.")
    return text


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------- extraction (in the worker) ----------------
@dataclass
class Section:
    heading_path: list[str]
    page: int | None
    text: str


@dataclass
class Extracted:
    sections: list[Section] = field(default_factory=list)
    pages: int | None = None
    title: str = ""


def _clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t ]+\n", "\n", text)
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)          # words hyphenated across PDF line breaks
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract(media_type: str, data: bytes) -> Extracted:
    try:
        if media_type == "application/pdf":
            out = _pdf(data)
        elif media_type == SOURCE_TYPES[".docx"]:
            out = _docx(data)
        elif media_type == SOURCE_TYPES[".pptx"]:
            out = _pptx(data)
        elif media_type == "text/markdown":
            out = _markdown(_decode_text(data))
        elif media_type == "text/plain":
            out = Extracted([Section([], None, _decode_text(data))])
        else:
            raise jobs.JobError("This file type is not supported.")
    except (jobs.JobError, HTTPException) as e:
        raise jobs.JobError(e.detail if isinstance(e, HTTPException) else str(e))
    except Exception as e:  # malformed files make parsers raise anything
        log.warning("Could not parse a %s upload: %s", media_type, type(e).__name__)
        raise jobs.JobError("This file could not be read. It may be damaged, password-protected or in an unsupported format.")
    out.sections = [Section(s.heading_path, s.page, _clean(s.text)) for s in out.sections if s.text and s.text.strip()]
    if sum(len(s.text) for s in out.sections) < 40:
        raise jobs.JobError("No text was found in this file. Scanned documents (images of pages) are not supported yet.")
    return out


def _pdf(data: bytes) -> Extracted:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise jobs.JobError("This PDF is password-protected. Remove the password and upload it again.")
    n = len(reader.pages)
    if n > settings.max_source_pages:
        raise jobs.JobError(f"The PDF has {n} pages; the limit is {settings.max_source_pages}. Split it into parts.")
    starts = _pdf_outline_starts(reader)  # page index -> heading path starting on that page
    out, path, total = Extracted(pages=n), [], 0
    meta = reader.metadata
    out.title = str(meta.title).strip() if meta and meta.title else ""
    for i, page in enumerate(reader.pages):
        path = starts.get(i, path)
        text = page.extract_text() or ""
        total += len(text)
        if total > MAX_TEXT_CHARS:
            break
        out.sections.append(Section(list(path), i + 1, text))
    return out


def _pdf_outline_starts(reader) -> dict[int, list[str]]:
    starts: dict[int, list[str]] = {}

    def walk(items, parents):
        last = None
        for item in items:
            if isinstance(item, list):
                if last is not None:
                    walk(item, last)
                continue
            try:
                page = reader.get_destination_page_number(item)
            except Exception:
                continue
            title = str(getattr(item, "title", "") or "").strip()[:200]
            if title and page is not None and page >= 0:
                path = parents + [title]
                starts.setdefault(page, path)
                last = path

    try:
        walk(reader.outline or [], [])
    except Exception:  # broken outlines are common: structure is a bonus, not a requirement
        return {}
    return starts


def _docx(data: bytes) -> Extracted:
    import docx
    from docx.table import Table

    d = docx.Document(io.BytesIO(data))
    out, path, buf, total = Extracted(title=(d.core_properties.title or "").strip()), [], [], 0

    def flush():
        if buf:
            out.sections.append(Section(list(path), None, "\n\n".join(buf)))
            buf.clear()

    for item in d.iter_inner_content():
        if isinstance(item, Table):
            text = "\n".join(" | ".join(c.text.strip() for c in row.cells) for row in item.rows)
        else:
            text = item.text.strip()
            level = _heading_level(item.style.name if item.style is not None else "")
            if level and text:
                flush()
                path = path[: level - 1] + [text[:200]]
                if not out.title and level == 1:
                    out.title = text[:300]
                continue
        if text:
            buf.append(text)
            total += len(text)
            if total > MAX_TEXT_CHARS:
                break
    flush()
    return out


def _heading_level(style: str) -> int:
    if style == "Title":
        return 1
    m = re.match(r"Heading (\d)", style or "")
    return int(m.group(1)) if m else 0


def _pptx(data: bytes) -> Extracted:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    slides = list(prs.slides)
    if len(slides) > settings.max_source_pages:
        raise jobs.JobError(f"The presentation has {len(slides)} slides; the limit is {settings.max_source_pages}.")
    out = Extracted(pages=len(slides), title=(prs.core_properties.title or "").strip())
    for i, slide in enumerate(slides, start=1):
        title_shape = slide.shapes.title
        title = (title_shape.text_frame.text.strip() if title_shape is not None and title_shape.has_text_frame else "")[:200]
        parts = []
        for shape in slide.shapes:
            if shape is title_shape:
                continue
            if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                parts.append(shape.text_frame.text.strip())
            elif getattr(shape, "has_table", False):
                parts.append("\n".join(" | ".join(c.text.strip() for c in row.cells) for row in shape.table.rows))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append("Speaker notes: " + notes)
        text = "\n\n".join(parts)
        out.sections.append(Section([title or f"Slide {i}"], i, (title + "\n\n" + text) if title and text else (title or text)))
    return out


def _markdown(text: str) -> Extracted:
    out, path, buf, fenced = Extracted(), [], [], False

    def flush():
        if buf:
            out.sections.append(Section(list(path), None, "\n".join(buf)))
            buf.clear()

    for line in text[:MAX_TEXT_CHARS].split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        m = None if fenced else re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if m:
            flush()
            level, title = len(m.group(1)), m.group(2).strip()[:200]
            path = path[: level - 1] + [title]
            if not out.title and level == 1:
                out.title = title[:300]
        else:
            buf.append(line)
    flush()
    return out


# ---------------- chunking ----------------
@dataclass
class Chunk:
    heading_path: list[str]
    page_start: int | None
    page_end: int | None
    text: str

    @property
    def tokens(self) -> int:
        return math.ceil(len(self.text) / 4)


def _pieces(text: str) -> list[str]:
    """Paragraphs, with any paragraph longer than MAX_CHARS split at line, sentence or word boundaries."""
    out = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        while len(para) > MAX_CHARS:
            cut = max(para.rfind("\n", 0, TARGET_CHARS), para.rfind(". ", 0, TARGET_CHARS) + 1, para.rfind(" ", 0, TARGET_CHARS))
            cut = cut if cut > TARGET_CHARS // 2 else TARGET_CHARS
            out.append(para[:cut].strip())
            para = para[cut:].strip()
        if para:
            out.append(para)
    return out


def make_chunks(sections: list[Section]) -> list[Chunk]:
    """Structure first (a chunk never spans two heading paths), then size (~TARGET_CHARS, never above MAX_CHARS plus
    the overlap), with a short overlap between neighbouring chunks of the same section."""
    chunks: list[Chunk] = []
    group: list[tuple[int | None, str]] = []
    group_path: list[str] | None = None

    def pack(path: list[str], items: list[tuple[int | None, str]]):
        cur: list[str] = []
        pages: list[int] = []
        size, prev_tail = 0, ""
        for page, piece in items:
            if cur and size + len(piece) > TARGET_CHARS:
                text = "\n\n".join(cur)
                chunks.append(Chunk(path, min(pages) if pages else None, max(pages) if pages else None, text))
                prev_tail = _tail(text)
                cur, pages, size = ([prev_tail] if prev_tail else []), [], len(prev_tail)
            cur.append(piece)
            size += len(piece) + 2
            if page is not None:
                pages.append(page)
        if cur and (len(cur) > 1 or cur[0] != prev_tail):
            chunks.append(Chunk(path, min(pages) if pages else None, max(pages) if pages else None, "\n\n".join(cur)))

    for s in sections:
        if group_path is not None and s.heading_path != group_path:
            pack(group_path, group)
            group = []
        group_path = s.heading_path
        group.extend((s.page, p) for p in _pieces(s.text))
    if group_path is not None:
        pack(group_path, group)
    return chunks


def _tail(text: str) -> str:
    """The last ~OVERLAP_CHARS of a chunk, starting at a word boundary."""
    if len(text) <= OVERLAP_CHARS:
        return ""
    tail = text[-OVERLAP_CHARS:]
    space = tail.find(" ")
    return ("…" + tail[space + 1:]) if 0 <= space < OVERLAP_CHARS // 2 else ""


# ---------------- the job ----------------
def _mark_failed(job: jobs.JobContext, message: str) -> None:
    with SessionLocal() as db:
        doc = db.get(SourceDocument, uuid.UUID(job.payload["document_id"]))
        if doc is not None:
            doc.status, doc.error = "failed", message
            db.commit()


@jobs.handler("ingest_source", on_fail=_mark_failed)
def ingest_job(job: jobs.JobContext) -> dict | None:
    doc_id = uuid.UUID(job.payload["document_id"])
    with SessionLocal() as db:
        doc = db.get(SourceDocument, doc_id)
        if doc is None:
            return {"skipped": "document deleted"}
        key, media, filename = doc.storage_key, doc.media_type, doc.filename
    try:
        data = storage.read(key)
    except HTTPException:
        raise jobs.JobError("The uploaded file is missing. Upload it again.")
    parsed = extract(media, data)
    chunks = make_chunks(parsed.sections)
    if not chunks:
        raise jobs.JobError("No usable text was found in this file.")
    with SessionLocal() as db:
        doc = db.get(SourceDocument, doc_id)
        if doc is None:
            return {"skipped": "document deleted"}
        db.execute(delete(SourceChunk).where(SourceChunk.document_id == doc_id))  # idempotent if retried
        db.add_all(SourceChunk(document_id=doc_id, ordinal=i, heading_path=c.heading_path[:8], page_start=c.page_start,
                               page_end=c.page_end, text=c.text, tokens=c.tokens) for i, c in enumerate(chunks))
        doc.status, doc.error = "ready", ""
        doc.pages, doc.chunk_count = parsed.pages, len(chunks)
        doc.char_count = sum(len(s.text) for s in parsed.sections)
        doc.title = (parsed.title or Path(filename).stem)[:300]
        db.commit()
    return {"chunks": len(chunks)}
