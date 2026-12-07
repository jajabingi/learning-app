"""Course builder pipeline (Phase 3b). Stage 2, outline: the creator picks ready sources and describes the course;
a background job sends a compact map of the material to the model in ONE bounded call and stores the outline as a
draft the creator reviews and edits. Later stages (lessons, assessments, validation, import) extend `CourseBuild`.

Every outline, from the model or from the creator's editor, goes through `normalize()`: stable unique keys,
prerequisites that point only at earlier lessons, and source references that point only at the build's own chunks.
"""
import logging
import re
import uuid
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.models.builder import CourseBuild, SourceChunk, SourceDocument
from app.schemas.course_builder import Outline
from app.services import jobs
from app.services.ai import outline as ai_outline
from app.services.ai.provider import AIError

log = logging.getLogger("recall.builder")

MAP_CHARS = 60000            # the section map sent to the model (~15k tokens)
GROUP_CHUNKS = 3             # consecutive chunks under one heading share a label
EXCERPTS = (400, 250, 150, 80, 0)
MAX_ACTIVE_BUILDS = 3        # builds generating at once, per creator
OUTLINE_JOB = "course_outline"


# ---------------- the section map ----------------
@dataclass
class _Entry:
    label: str
    doc: str
    path: list[str]
    pages: tuple[int | None, int | None]
    text: str

    def line(self, excerpt: int) -> str:
        where = " › ".join(self.path) or "(no heading)"
        a, b = self.pages
        pages = "" if a is None else (f" (p. {a})" if a == b or b is None else f" (pp. {a}-{b})")
        head = f"[{self.label}] {self.doc}: {where}{pages}"
        if not excerpt:
            return head
        body = re.sub(r"\s+", " ", self.text).lstrip("… ").strip()
        return head + "\n    " + (body[:excerpt] + "…" if len(body) > excerpt else body)


def source_map(docs: list[SourceDocument], chunks: list[SourceChunk], budget: int = MAP_CHARS) -> tuple[str, dict[str, list[str]]]:
    """The material as labelled sections, within ``budget`` characters, and each label's chunk ids. Consecutive chunks
    under the same heading are grouped (at most GROUP_CHUNKS) so long documents still fit; excerpts shrink, down to
    headings only, before giving up."""
    by_doc: dict[uuid.UUID, list[SourceChunk]] = {}
    for c in sorted(chunks, key=lambda c: c.ordinal):
        by_doc.setdefault(c.document_id, []).append(c)
    entries: list[_Entry] = []
    labels: dict[str, list[str]] = {}
    header = ["Documents:"]
    for n, d in enumerate(docs, 1):
        header.append(f"D{n} = {d.title or d.filename}")
        group: list[SourceChunk] = []
        for c in by_doc.get(d.id, []) + [None]:
            if group and (c is None or c.heading_path != group[0].heading_path or len(group) == GROUP_CHUNKS):
                label = f"s{len(entries) + 1}"
                labels[label] = [str(g.id) for g in group]
                entries.append(_Entry(label, f"D{n}", list(group[0].heading_path), (group[0].page_start, group[-1].page_end),
                                      group[0].text))
                group = []
            if c is not None:
                group.append(c)
    head = "\n".join(header)
    for excerpt in EXCERPTS:
        text = head + "\n\n" + "\n".join(e.line(excerpt) for e in entries)
        if len(text) <= budget:
            return text, labels
    raise jobs.JobError("There is too much material for one course. Select fewer documents.")


# ---------------- normalisation and review warnings ----------------
def _free(base: str, taken: set[str]) -> str:
    key, n = base, 2
    while key in taken or len(key) > 20:
        key = f"{base}-{n}" if len(f"{base}-{n}") <= 20 else f"x{len(taken) + n}"
        n += 1
    return key


def normalize(o: Outline, allowed_refs: set[str], *, keep_keys: bool) -> Outline:
    """Make an outline consistent. ``keep_keys``: keep the creator's existing keys (so edits survive later stages) and
    give new or duplicate items fresh ones; otherwise (a model reply) number everything by position."""
    o = o.model_copy(deep=True)
    taken_m: set[str] = set()
    taken_l: set[str] = set()
    if keep_keys:   # reserve every first occurrence before handing out new keys
        for m in o.modules:
            if m.key and m.key not in taken_m:
                taken_m.add(m.key)
            else:
                m.key = ""
            for les in m.lessons:
                if les.key and les.key not in taken_l:
                    taken_l.add(les.key)
                else:
                    les.key = ""
    rename: dict[str, str] = {}
    for i, m in enumerate(o.modules, 1):
        if not keep_keys or not m.key:
            m.key = _free(f"m{i}", taken_m)
            taken_m.add(m.key)
        for j, les in enumerate(m.lessons, 1):
            old = les.key
            if not keep_keys or not les.key:
                les.key = _free(f"{m.key}-l{j}", taken_l)
                taken_l.add(les.key)
            if old and old not in rename:
                rename[old] = les.key
    seen: set[str] = set()
    for m in o.modules:
        for les in m.lessons:
            prereqs = []
            for p in les.prerequisites:
                k = p if keep_keys else rename.get(p)   # a model's unknown key must not hit a renumbered one
                if k in seen and k not in prereqs:
                    prereqs.append(k)
            les.prerequisites = prereqs
            les.source_refs = list(dict.fromkeys(r for r in les.source_refs if r in allowed_refs))
            seen.add(les.key)
    return o


def issues(outline: dict | None, request: dict, existing_refs: set[str]) -> list[dict]:
    """Warnings for the creator's review (they never block saving)."""
    if not outline:
        return []
    out: list[dict] = []

    def warn(code: str, item: str, message: str):
        out.append({"severity": "warning", "code": code, "item": item, "message": message})

    total = 0
    for m in outline.get("modules", []):
        n = len(m.get("objectives", []))
        if not 2 <= n <= 5:
            warn("module_objectives", m["key"], "A module should state 2-5 measurable objectives.")
        for les in m.get("lessons", []):
            total += les.get("estimated_minutes", 0)
            refs = les.get("source_refs", [])
            if not refs:
                warn("lesson_without_sources", les["key"], "This lesson cites no source material; its content would not be grounded.")
            elif any(r not in existing_refs for r in refs):
                warn("missing_sources", les["key"], "Some of this lesson's source material was deleted or re-processed.")
    budget = request.get("time_budget_minutes")
    if budget and abs(total - budget) > budget * 0.25:
        warn("time_budget", "course", f"The lessons add up to {total} minutes; the course was planned for {budget}.")
    return out


# ---------------- requests (inside the HTTP transaction) ----------------
def ready_documents(db: Session, owner_id: uuid.UUID, ids: list[uuid.UUID]) -> list[SourceDocument]:
    """The owner's documents in the requested order; 404 if any isn't theirs, 409 if any isn't processed yet."""
    ids = list(dict.fromkeys(ids))
    docs = {d.id: d for d in db.scalars(select(SourceDocument).where(SourceDocument.owner_id == owner_id, SourceDocument.id.in_(ids)))}
    if len(docs) != len(ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    if any(d.status != "ready" for d in docs.values()):
        raise HTTPException(status.HTTP_409_CONFLICT, "Wait until every selected source has been read, or remove the ones that failed.")
    return [docs[i] for i in ids]


def start_outline(db: Session, build: CourseBuild) -> None:
    """Queue (or re-queue) the outline stage. A creator may have only MAX_ACTIVE_BUILDS generating at once."""
    active = db.scalar(select(func.count()).select_from(CourseBuild).where(
        CourseBuild.owner_id == build.owner_id, CourseBuild.status == "outlining", CourseBuild.id != build.id)) or 0
    if active >= MAX_ACTIVE_BUILDS:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Several courses are already being generated. Wait for one to finish.")
    build.status, build.error = "outlining", ""
    build.job_id = jobs.enqueue(db, OUTLINE_JOB, {"build_id": str(build.id)}, owner_id=build.owner_id, max_attempts=2).id


def build_chunk_ids(db: Session, build: CourseBuild) -> set[str]:
    """Ids of the chunks that currently belong to the build's sources."""
    ids = [uuid.UUID(i) for i in build.request.get("source_document_ids", [])]
    rows = db.scalars(select(SourceChunk.id).join(SourceDocument).where(
        SourceDocument.owner_id == build.owner_id, SourceDocument.id.in_(ids)))
    return {str(r) for r in rows}


# ---------------- the job ----------------
def _current(db: Session, job: jobs.JobContext) -> CourseBuild | None:
    """The build, unless it was deleted or a newer job has taken over."""
    b = db.get(CourseBuild, uuid.UUID(job.payload["build_id"]))
    return b if b is not None and b.job_id == job.id else None


def _mark_failed(job: jobs.JobContext, message: str) -> None:
    with SessionLocal() as db:
        b = _current(db, job)
        if b is not None:
            b.status, b.error = "failed", message
            db.commit()


@jobs.handler(OUTLINE_JOB, on_fail=_mark_failed)
def outline_job(job: jobs.JobContext) -> dict | None:
    with SessionLocal() as db:
        b = _current(db, job)
        if b is None:
            return {"skipped": "superseded"}
        request = dict(b.request)
        ids = [uuid.UUID(i) for i in request.get("source_document_ids", [])]
        found = {d.id: d for d in db.scalars(select(SourceDocument).where(
            SourceDocument.owner_id == b.owner_id, SourceDocument.id.in_(ids), SourceDocument.status == "ready"))}
        docs = [found[i] for i in ids if i in found]
        if not docs:
            raise jobs.JobError("The selected sources are no longer available. Start again with other sources.")
        chunks = list(db.scalars(select(SourceChunk).where(SourceChunk.document_id.in_([d.id for d in docs]))))
        text, labels = source_map(docs, chunks)
    # no session is open during the model call
    try:
        draft = ai_outline.generate_outline(source_map=text, labels=labels, request=request)
    except AIError as e:   # bad replies were already retried once inside the call; another attempt costs as much
        raise jobs.JobError(e.message)
    draft = normalize(draft, {c for ids in labels.values() for c in ids}, keep_keys=False)
    if request.get("language"):
        draft.language = request["language"]
    with SessionLocal() as db:
        b = _current(db, job)
        if b is None:
            return {"skipped": "superseded"}
        b.outline = draft.model_dump(mode="json")
        b.title = draft.title[:200]
        b.status, b.error = "outline_ready", ""
        db.commit()
    return {"modules": len(draft.modules), "lessons": sum(len(m.lessons) for m in draft.modules)}
