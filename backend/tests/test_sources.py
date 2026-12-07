"""Course builder sources: upload validation, background ingestion per format, chunking, access, and the job runner."""
import io
import uuid
import zipfile
from datetime import timedelta

import pytest
from fastapi import HTTPException

from app.core.db import SessionLocal
from app.models.base import as_utc, utcnow
from app.models.builder import Job, SourceChunk, SourceDocument
from app.services import ingest, jobs

URL = "/api/teach/sources"


# ---------------- sample files, built in memory ----------------
def make_pdf(pages: list[str], outline: list[tuple[str, int]] | None = None) -> bytes:
    """A real PDF with one line of text per page (hand-written objects), plus an optional outline added by pypdf."""
    from pypdf import PdfReader, PdfWriter

    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
        content_id = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, body in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n{body}\nendobj\n".encode())
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    if not outline:
        return out.getvalue()
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(out.getvalue())))
    for title, page in outline:
        w.add_outline_item(title, page)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def make_docx() -> bytes:
    import docx

    d = docx.Document()
    d.core_properties.title = "Finance notes"
    d.add_heading("Chapter 1", level=1)
    d.add_paragraph("Money today is worth more than money tomorrow.")
    d.add_heading("Net present value", level=2)
    d.add_paragraph("NPV discounts each cash flow to today and adds them up.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text, t.cell(1, 0).text, t.cell(1, 1).text = "Year", "Cash", "1", "100"
    d.add_heading("Chapter 2", level=1)
    d.add_paragraph("Bonds pay coupons.")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_pptx() -> bytes:
    from pptx import Presentation

    prs = Presentation()
    for title, body, notes in (("Interest rates", "Rates move prices.", "Mention the Fed."), ("Duration", "Sensitivity to rates.", "")):
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = title
        s.placeholders[1].text = body
        if notes:
            s.notes_slide.notes_text_frame.text = notes
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def upload(client, h, name, data):
    return client.post(URL, files={"file": (name, data)}, headers=h)


def chunks_of(client, h, doc_id):
    return client.get(f"{URL}/{doc_id}/chunks?limit=100", headers=h).json()["chunks"]


def ingested(client, h, name, data):
    r = upload(client, h, name, data)
    assert r.status_code == 202, r.text
    assert r.json()["document"]["status"] == "processing"
    assert jobs.run_pending() >= 1
    doc = client.get(f"{URL}/{r.json()['document']['id']}", headers=h).json()["document"]
    return doc, chunks_of(client, h, doc["id"])


# ---------------- formats ----------------
def test_docx_keeps_heading_paths_and_tables(client, teacher_auth):
    doc, chunks = ingested(client, teacher_auth, "notes.docx", make_docx())
    assert doc["status"] == "ready" and doc["title"] == "Finance notes" and doc["chunk_count"] == len(chunks) == 3
    assert [c["heading_path"] for c in chunks] == [["Chapter 1"], ["Chapter 1", "Net present value"], ["Chapter 2"]]
    assert "Year | Cash" in chunks[1]["text"] and "NPV discounts" in chunks[1]["text"]


def test_pdf_uses_its_outline_and_page_numbers(client, teacher_auth):
    pdf = make_pdf(["Intro to discounting", "More on discounting", "Bonds and coupons"], outline=[("Discounting", 0), ("Bonds", 2)])
    doc, chunks = ingested(client, teacher_auth, "lecture.pdf", pdf)
    assert doc["status"] == "ready" and doc["pages"] == 3
    assert [(c["heading_path"], c["page_start"], c["page_end"]) for c in chunks] == [(["Discounting"], 1, 2), (["Bonds"], 3, 3)]


def test_pptx_slides_titles_and_speaker_notes(client, teacher_auth):
    doc, chunks = ingested(client, teacher_auth, "deck.pptx", make_pptx())
    assert doc["pages"] == 2
    assert [c["heading_path"] for c in chunks] == [["Interest rates"], ["Duration"]]
    assert "Speaker notes: Mention the Fed." in chunks[0]["text"] and chunks[0]["page_start"] == 1


def test_markdown_headings_ignore_code_fences(client, teacher_auth):
    md = "# Course\nIntro text here.\n## Part A\nA text.\n```\n# not a heading\n```\n## Part B\nB text, enough words.\n"
    _doc, chunks = ingested(client, teacher_auth, "notes.md", md.encode())
    assert [c["heading_path"] for c in chunks] == [["Course"], ["Course", "Part A"], ["Course", "Part B"]]
    assert "# not a heading" in chunks[1]["text"]


def test_non_latin_text_and_utf8_bom(client, teacher_auth):
    text = "﻿ערך נוכחי נקי מחשב את ערך תזרימי המזומנים היום. " * 3
    doc, chunks = ingested(client, teacher_auth, "hebrew.txt", text.encode("utf-8"))
    assert doc["status"] == "ready" and chunks[0]["text"].startswith("ערך נוכחי")


# ---------------- chunking ----------------
def test_long_sections_split_with_overlap_and_never_mix_headings():
    para = "Discounting moves money through time. " * 40          # ~1.5k chars per paragraph
    sections = [ingest.Section(["A"], 1, "\n\n".join([para] * 5)), ingest.Section(["B"], 2, "Short.")]
    chunks = ingest.make_chunks(sections)
    a = [c for c in chunks if c.heading_path == ["A"]]
    assert len(a) >= 3 and chunks[-1].heading_path == ["B"] and chunks[-1].text == "Short."
    assert all(len(c.text) <= ingest.MAX_CHARS + ingest.OVERLAP_CHARS for c in chunks)
    assert all(c.text.startswith("…") for c in a[1:])               # neighbours overlap
    giant = ingest.make_chunks([ingest.Section([], None, "word " * 5000)])  # one paragraph with no breaks
    assert len(giant) > 5 and all(len(c.text) <= ingest.MAX_CHARS + ingest.OVERLAP_CHARS for c in giant)


# ---------------- validation (in the request) ----------------
def zip_with(names: dict[str, bytes], compression=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
        for n, data in names.items():
            z.writestr(n, data)
    return buf.getvalue()


@pytest.mark.parametrize("name,data,code", [
    ("virus.exe", b"MZ...", 415),
    ("fake.pdf", b"hello, not a pdf", 415),
    ("fake.docx", b"not a zip", 415),
    ("slides.pptx", zip_with({"word/document.xml": b"<x/>"}), 415),         # a .docx renamed to .pptx
    ("bomb.docx", zip_with({"word/document.xml": b"<x/>", "big.bin": b"\0" * (20 * 1024 * 1024)}), 413),
    ("binary.txt", b"abc\x00def", 415),
    ("latin1.txt", "café".encode("latin-1"), 422),
    ("empty.md", b"", 422),
])
def test_upload_validation(client, teacher_auth, name, data, code):
    assert upload(client, teacher_auth, name, data).status_code == code
    assert client.get(URL, headers=teacher_auth).json()["documents"] == []   # nothing stored


def test_size_limit(client, teacher_auth, monkeypatch):
    monkeypatch.setattr(ingest.settings, "max_source_mb", 1)
    assert upload(client, teacher_auth, "big.txt", b"a" * (1024 * 1024 + 1)).status_code == 413


# ---------------- failures, retry, duplicates ----------------
def test_pdf_without_text_fails_with_a_clear_message_and_can_be_retried(client, teacher_auth):
    r = upload(client, teacher_auth, "scan.pdf", make_pdf([""]))
    doc_id = r.json()["document"]["id"]
    assert client.post(f"{URL}/{doc_id}/retry", headers=teacher_auth).status_code == 409   # still processing
    jobs.run_pending()
    doc = client.get(f"{URL}/{doc_id}", headers=teacher_auth).json()["document"]
    assert doc["status"] == "failed" and "Scanned documents" in doc["error"]
    with SessionLocal() as db:
        assert db.query(Job).one().attempts == 1           # permanent: not retried
    assert client.post(f"{URL}/{doc_id}/retry", headers=teacher_auth).status_code == 202
    assert client.get(f"{URL}/{doc_id}", headers=teacher_auth).json()["document"]["status"] == "processing"


def test_damaged_office_file_fails_cleanly(client, teacher_auth):
    bad = zip_with({"word/document.xml": b"<not really xml", "[Content_Types].xml": b"<x/>"})
    upload(client, teacher_auth, "broken.docx", bad)
    jobs.run_pending()
    doc = client.get(URL, headers=teacher_auth).json()["documents"][0]
    assert doc["status"] == "failed" and "could not be read" in doc["error"]


def test_same_file_twice_returns_the_existing_document(client, teacher_auth, teacher2_auth):
    first = upload(client, teacher_auth, "a.md", b"# T\nSome text for the course.")
    again = upload(client, teacher_auth, "renamed.md", b"# T\nSome text for the course.")
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert again.json()["document"]["id"] == first.json()["document"]["id"]
    assert upload(client, teacher2_auth, "a.md", b"# T\nSome text for the course.").status_code == 202   # per owner


# ---------------- access ----------------
def test_access_rules(client, teacher_auth, teacher2_auth, student_auth):
    doc_id = upload(client, teacher_auth, "a.md", b"# T\nPrivate notes for my course.").json()["document"]["id"]
    jobs.run_pending()
    assert client.get(URL).status_code == 401
    assert upload(client, student_auth, "a.md", b"# T\nx").status_code == 403
    for method, path in (("get", ""), ("get", "/chunks"), ("post", "/retry"), ("delete", "")):
        assert getattr(client, method)(f"{URL}/{doc_id}{path}", headers=teacher2_auth).status_code == 404
    assert client.get(URL, headers=teacher2_auth).json()["documents"] == []
    assert client.get(f"{URL}/{uuid.uuid4()}", headers=teacher_auth).status_code == 404


def test_delete_removes_chunks_and_file(client, teacher_auth):
    doc, _ = ingested(client, teacher_auth, "notes.docx", make_docx())
    with SessionLocal() as db:
        key = db.get(SourceDocument, uuid.UUID(doc["id"])).storage_key
    assert client.delete(f"{URL}/{doc['id']}", headers=teacher_auth).status_code == 204
    with SessionLocal() as db:
        assert db.query(SourceChunk).count() == 0
    with pytest.raises(HTTPException):
        ingest.storage.read(key)


def test_document_deleted_before_processing_is_skipped(client, teacher_auth):
    doc_id = upload(client, teacher_auth, "a.md", b"# T\nSome text for the course.").json()["document"]["id"]
    client.delete(f"{URL}/{doc_id}", headers=teacher_auth)
    jobs.run_pending()
    with SessionLocal() as db:
        job = db.query(Job).one()
        assert job.status == "succeeded" and job.result == {"skipped": "document deleted"}


# ---------------- the job runner ----------------
@pytest.fixture
def flaky():
    state = {"fails": 1, "failed_with": None}

    @jobs.handler("test_flaky", on_fail=lambda job, msg: state.update(failed_with=msg))
    def run(job):
        if state["fails"] > 0:
            state["fails"] -= 1
            raise RuntimeError("transient")
        return {"ok": job.payload["n"]}

    yield state
    jobs.HANDLERS.pop("test_flaky", None)


def _due_now():
    with SessionLocal() as db:
        for j in db.query(Job).filter(Job.status == "queued"):
            j.run_after = utcnow() - timedelta(seconds=1)
        db.commit()


def test_transient_errors_are_retried_with_backoff(flaky):
    with SessionLocal() as db:
        jobs.enqueue(db, "test_flaky", {"n": 7})
        db.commit()
    assert jobs.run_one() is True
    with SessionLocal() as db:
        j = db.query(Job).one()
        assert j.status == "queued" and j.attempts == 1 and as_utc(j.run_after) > utcnow()     # backed off
    assert jobs.run_one() is False                                                   # not due yet
    _due_now()
    jobs.run_one()
    with SessionLocal() as db:
        j = db.query(Job).one()
        assert j.status == "succeeded" and j.result == {"ok": 7} and j.error == "" and j.finished_at is not None


def test_final_failure_runs_on_fail_with_a_generic_message(flaky):
    flaky["fails"] = 99
    with SessionLocal() as db:
        jobs.enqueue(db, "test_flaky", {"n": 1}, max_attempts=2)
        db.commit()
    jobs.run_one()
    _due_now()
    jobs.run_one()
    with SessionLocal() as db:
        j = db.query(Job).one()
        assert j.status == "failed" and j.attempts == 2 and "transient" not in j.error   # no internals leak
    assert flaky["failed_with"] == jobs.GENERIC_FAILURE


def test_a_job_is_claimed_once_and_stale_jobs_are_requeued(flaky):
    with SessionLocal() as db:
        jobs.enqueue(db, "test_flaky", {"n": 1})
        db.commit()
    with SessionLocal() as a, SessionLocal() as b:
        first, second = jobs._claim(a), jobs._claim(b)
        assert (first is None) != (second is None)                     # exactly one worker wins
    with SessionLocal() as db:
        j = db.query(Job).one()
        j.locked_at = utcnow() - timedelta(hours=1)                    # its worker died
        db.commit()
        assert jobs.recover_stale(db) == 1
        assert db.query(Job).one().status == "queued"


def test_enqueue_rejects_unknown_kinds():
    with SessionLocal() as db, pytest.raises(ValueError):
        jobs.enqueue(db, "no_such_kind", {})
