"""Course builder runs: start one from ready sources, poll it, review and edit the outline draft. Generation runs as a
background job (services/course_builder.py); nothing becomes a course until the import stage. Builds are private to
their owner (404 for anyone else)."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from app.api.deps import DB
from app.core.permissions import P_COURSES_MANAGE, require_permission
from app.core.security import ai_limiter
from app.models.builder import CourseBuild, SourceChunk, SourceDocument
from app.models.user import User
from app.schemas.course_builder import GenerationRequest, Outline
from app.services import course_builder as cb
from app.services.ai.provider import get_provider

router = APIRouter(prefix="/teach/builds", tags=["course-builder"], dependencies=[Depends(require_permission(P_COURSES_MANAGE))])
Creator = Depends(require_permission(P_COURSES_MANAGE))


def _own(db, user: User, build_id: uuid.UUID) -> CourseBuild:
    b = db.scalar(select(CourseBuild).where(CourseBuild.id == build_id, CourseBuild.owner_id == user.id))
    if b is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Course build not found")
    return b


def _summary(b: CourseBuild) -> dict:
    mods = (b.outline or {}).get("modules", [])
    return {"id": str(b.id), "title": b.title, "status": b.status, "error": b.error, "modules": len(mods),
            "lessons": sum(len(m.get("lessons", [])) for m in mods),
            "created_at": b.created_at.isoformat(), "updated_at": b.updated_at.isoformat()}


def _detail(db, b: CourseBuild) -> dict:
    """The build with its outline, review warnings and a label for every chunk the outline cites."""
    current = cb.build_chunk_ids(db, b)
    cited = {r for m in (b.outline or {}).get("modules", []) for les in m.get("lessons", []) for r in les.get("source_refs", [])}
    sources = {}
    wanted = [uuid.UUID(r) for r in cited & current]
    if wanted:
        rows = db.execute(select(SourceChunk.id, SourceChunk.heading_path, SourceChunk.page_start, SourceChunk.page_end,
                                 SourceDocument.id, SourceDocument.title, SourceDocument.filename)
                          .join(SourceDocument).where(SourceChunk.id.in_(wanted)))
        for cid, path, a, z, did, title, filename in rows:
            sources[str(cid)] = {"document_id": str(did), "document": title or filename, "heading_path": path,
                                 "page_start": a, "page_end": z}
    return {"build": {**_summary(b), "request": b.request, "outline": b.outline}, "sources": sources,
            "issues": cb.issues(b.outline, b.request, current)}


def _require_ai() -> None:
    if get_provider() is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "AI is not configured. Set ANTHROPIC_API_KEY on the server.")


@router.post("", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(ai_limiter)])
def create(data: GenerationRequest, db: DB, user: User = Creator):
    """Start a build: the outline is generated in the background; poll GET /teach/builds/{id}."""
    _require_ai()
    docs = cb.ready_documents(db, user.id, data.source_document_ids)
    req = data.model_dump(mode="json")
    req["source_document_ids"] = [str(d.id) for d in docs]
    b = CourseBuild(owner_id=user.id, title=(data.title_hint.strip() or docs[0].title or docs[0].filename)[:200], request=req)
    db.add(b)
    db.flush()
    cb.start_outline(db, b)
    db.flush()
    return _detail(db, b)


@router.get("")
def list_builds(db: DB, user: User = Creator):
    rows = db.scalars(select(CourseBuild).where(CourseBuild.owner_id == user.id).order_by(CourseBuild.created_at.desc()))
    return {"builds": [_summary(b) for b in rows]}


@router.get("/{build_id}")
def get_build(build_id: uuid.UUID, db: DB, user: User = Creator):
    return _detail(db, _own(db, user, build_id))


@router.put("/{build_id}/outline")
def save_outline(build_id: uuid.UUID, data: Outline, db: DB, user: User = Creator):
    """Save the creator's edited outline. Keys are kept (new items get fresh ones); references to material outside
    the build's sources and prerequisites that aren't earlier lessons are dropped."""
    b = _own(db, user, build_id)
    if b.status == "outlining":
        raise HTTPException(status.HTTP_409_CONFLICT, "The outline is still being generated")
    if b.outline is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "There is no outline to edit yet")
    o = cb.normalize(data, cb.build_chunk_ids(db, b), keep_keys=True)
    b.outline, b.title = o.model_dump(mode="json"), o.title[:200]
    db.flush()
    return _detail(db, b)


@router.post("/{build_id}/regenerate", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(ai_limiter)])
def regenerate(build_id: uuid.UUID, db: DB, user: User = Creator):
    """Generate the outline again from the same request. It replaces the current outline when it is done."""
    b = _own(db, user, build_id)
    if b.status == "outlining":
        raise HTTPException(status.HTTP_409_CONFLICT, "The outline is already being generated")
    _require_ai()
    try:
        cb.ready_documents(db, user.id, [uuid.UUID(i) for i in b.request.get("source_document_ids", [])])
    except HTTPException as e:
        if e.status_code != status.HTTP_404_NOT_FOUND:
            raise
        raise HTTPException(status.HTTP_409_CONFLICT, "Some of this course's sources were deleted. Start a new course from your current sources.")
    cb.start_outline(db, b)
    db.flush()
    return _detail(db, b)


@router.delete("/{build_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_build(build_id: uuid.UUID, db: DB, user: User = Creator):
    db.delete(_own(db, user, build_id))
    db.flush()
