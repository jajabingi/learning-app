"""Course builder: the creator's source library. Upload returns at once; text extraction runs as a background job and
the client polls the document's status. Documents are private to their owner (404 for anyone else)."""
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func, select

from app.api.deps import DB
from app.core.config import get_settings
from app.core.permissions import P_COURSES_MANAGE, require_permission
from app.models.builder import SourceChunk, SourceDocument
from app.models.user import User
from app.services import ingest, jobs, storage

router = APIRouter(prefix="/teach/sources", tags=["course-builder"], dependencies=[Depends(require_permission(P_COURSES_MANAGE))])
Creator = Depends(require_permission(P_COURSES_MANAGE))
settings = get_settings()


def _out(d: SourceDocument) -> dict:
    return {"id": str(d.id), "filename": d.filename, "title": d.title, "media_type": d.media_type, "size_bytes": d.size_bytes,
            "status": d.status, "error": d.error, "pages": d.pages, "char_count": d.char_count, "chunk_count": d.chunk_count,
            "created_at": d.created_at.isoformat(), "updated_at": d.updated_at.isoformat()}


def _own(db, user: User, doc_id: uuid.UUID) -> SourceDocument:
    d = db.scalar(select(SourceDocument).where(SourceDocument.id == doc_id, SourceDocument.owner_id == user.id))
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return d


def _start(db, user: User, d: SourceDocument) -> None:
    d.status, d.error = "processing", ""
    d.job_id = jobs.enqueue(db, "ingest_source", {"document_id": str(d.id)}, owner_id=user.id).id


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def upload(response: Response, db: DB, user: User = Creator, file: UploadFile = File(...)):
    """Store the file and queue its processing. The same file uploaded twice returns the existing document (200)."""
    limit = settings.max_source_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    media, name = ingest.validate_source(file.filename or "", data)
    digest = ingest.sha256(data)
    existing = db.scalar(select(SourceDocument).where(SourceDocument.owner_id == user.id, SourceDocument.sha256 == digest))
    if existing is not None:
        response.status_code = status.HTTP_200_OK
        return {"document": _out(existing), "duplicate": True}
    key = storage.save(user.id, data, name)
    d = SourceDocument(owner_id=user.id, filename=name, media_type=media, size_bytes=len(data), sha256=digest, storage_key=key,
                       title="")
    db.add(d)
    db.flush()
    _start(db, user, d)
    db.flush()
    return {"document": _out(d), "duplicate": False}


@router.get("")
def list_documents(db: DB, user: User = Creator):
    docs = db.scalars(select(SourceDocument).where(SourceDocument.owner_id == user.id).order_by(SourceDocument.created_at.desc()))
    return {"documents": [_out(d) for d in docs]}


@router.get("/{doc_id}")
def get_document(doc_id: uuid.UUID, db: DB, user: User = Creator):
    return {"document": _out(_own(db, user, doc_id))}


@router.get("/{doc_id}/chunks")
def chunks(doc_id: uuid.UUID, db: DB, user: User = Creator, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    """Preview of the extracted text, in reading order."""
    d = _own(db, user, doc_id)
    total = db.scalar(select(func.count()).select_from(SourceChunk).where(SourceChunk.document_id == d.id)) or 0
    rows = db.scalars(select(SourceChunk).where(SourceChunk.document_id == d.id).order_by(SourceChunk.ordinal).offset(offset).limit(limit))
    return {"total": total, "chunks": [{"id": str(c.id), "ordinal": c.ordinal, "heading_path": c.heading_path, "page_start": c.page_start,
                                        "page_end": c.page_end, "tokens": c.tokens, "text": c.text} for c in rows]}


@router.post("/{doc_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry(doc_id: uuid.UUID, db: DB, user: User = Creator):
    d = _own(db, user, doc_id)
    if d.status != "failed":
        raise HTTPException(status.HTTP_409_CONFLICT, "Only a document whose processing failed can be retried")
    _start(db, user, d)
    db.flush()
    return {"document": _out(d)}


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(doc_id: uuid.UUID, db: DB, user: User = Creator):
    d = _own(db, user, doc_id)
    key = d.storage_key
    db.delete(d)
    db.flush()
    storage.delete(key)
