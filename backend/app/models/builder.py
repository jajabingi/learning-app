"""Course builder: background jobs and the source material courses are generated from.

Design notes
- `Job` is a small database-backed queue (services/jobs.py). It needs no extra infrastructure, so it runs on any host
  today; on AWS the same handlers can be driven by SQS instead. Status moves queued -> running -> succeeded | failed;
  a failed attempt with retries left goes back to queued with a later `run_after`.
- `SourceDocument` is one uploaded file in its owner's private library. The bytes live in storage (`storage_key`);
  only extracted text is kept in the database, as `SourceChunk` rows: structure-aware pieces (~600 tokens) carrying
  their heading path and page range. Generation stages retrieve chunks; they never read whole documents.
"""
import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.base import IdMixin, JSONType, TimestampMixin, TZDateTime, utcnow

JOB_STATUSES = ("queued", "running", "succeeded", "failed")
SOURCE_STATUSES = ("processing", "ready", "failed")
BUILD_STATUSES = ("outlining", "outline_ready", "failed")


class Job(IdMixin, TimestampMixin, Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status_run_after", "status", "run_after"),)

    kind: Mapped[str] = mapped_column(String(40))
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(12), default="queued")
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    result: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")        # user-facing message only, never a stack trace
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = mapped_column(TZDateTime(), default=utcnow)
    locked_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    locked_by: Mapped[str] = mapped_column(String(80), default="")
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)


class SourceDocument(IdMixin, TimestampMixin, Base):
    __tablename__ = "source_documents"
    __table_args__ = (UniqueConstraint("owner_id", "sha256", name="uq_source_documents_owner_sha256"),)

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(12), default="processing", index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(300), default="")   # from document metadata or first heading

    chunks: Mapped[list["SourceChunk"]] = relationship(back_populates="document", cascade="all, delete-orphan",
                                                       passive_deletes=True, order_by="SourceChunk.ordinal")


class SourceChunk(IdMixin, Base):
    __tablename__ = "source_chunks"
    __table_args__ = (UniqueConstraint("document_id", "ordinal", name="uq_source_chunks_document_ordinal"),)

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("source_documents.id", ondelete="CASCADE"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    heading_path: Mapped[list] = mapped_column(JSONType, default=list)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    text: Mapped[str] = mapped_column(Text)
    tokens: Mapped[int] = mapped_column(Integer)

    document: Mapped[SourceDocument] = relationship(back_populates="chunks")


class CourseBuild(IdMixin, TimestampMixin, Base):
    """One run of the course builder: what the creator asked for and each stage's persisted output. Stages are
    background jobs; `job_id` is the job whose result the row is waiting for (an older job's result is ignored).
    The outline is a draft the creator reviews and edits (services/course_builder.py validates it)."""
    __tablename__ = "course_builds"

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="outlining")
    request: Mapped[dict] = mapped_column(JSONType, default=dict)
    outline: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
