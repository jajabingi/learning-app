"""Background jobs on a database table: long work (document parsing, AI generation) runs outside HTTP requests.

Use:
    @handler("ingest_source", on_fail=mark_failed)
    def ingest(job: JobContext) -> dict | None: ...      # opens its own short sessions; may call AI between them

    job = enqueue(db, "ingest_source", {"document_id": "..."}, owner_id=user.id)   # inside the request transaction

Workers: a thread inside the API process (JOB_WORKER_IN_APP, default on) and/or `python -m app.worker` as its own
service. Any number can run: a job is claimed with a conditional UPDATE, so two workers never take the same one.
A job whose worker died is re-queued after JOB_LOCK_TIMEOUT_MINUTES. On AWS the same handlers can be driven by SQS.

Errors: raise JobError("message for the user") for a permanent failure (bad file, nothing to do). Any other exception
is retried with backoff up to max_attempts, then fails with a generic message; details go to the log only.
"""
import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models.base import utcnow
from app.models.builder import Job

log = logging.getLogger("recall.jobs")
settings = get_settings()
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"
GENERIC_FAILURE = "Processing failed. Try again; if it keeps failing, the file may be unsupported."


class JobError(Exception):
    """A permanent, user-facing failure: not retried."""


@dataclass(frozen=True)
class JobContext:
    id: uuid.UUID
    kind: str
    payload: dict
    owner_id: uuid.UUID | None
    attempt: int


@dataclass(frozen=True)
class _Handler:
    run: Callable[[JobContext], dict | None]
    on_fail: Callable[[JobContext, str], None] | None


HANDLERS: dict[str, _Handler] = {}


def handler(kind: str, on_fail: Callable[[JobContext, str], None] | None = None):
    """Register the function that runs jobs of `kind`. `on_fail(job, message)` runs once when the job finally fails."""
    def wrap(fn):
        HANDLERS[kind] = _Handler(fn, on_fail)
        return fn
    return wrap


def enqueue(db: Session, kind: str, payload: dict, *, owner_id: uuid.UUID | None = None, max_attempts: int = 3) -> Job:
    """Add a job in the caller's transaction (it becomes visible to workers when the request commits)."""
    if kind not in HANDLERS:
        raise ValueError(f"No handler registered for job kind {kind!r}")
    job = Job(kind=kind, payload=payload, owner_id=owner_id, max_attempts=max_attempts, run_after=utcnow())
    db.add(job)
    db.flush()
    return job


def _backoff(attempt: int) -> timedelta:
    return timedelta(seconds=min(30 * 2 ** (attempt - 1), 600))


def _claim(db: Session) -> Job | None:
    now = utcnow()
    candidates = db.scalars(select(Job.id).where(Job.status == "queued", Job.run_after <= now)
                            .order_by(Job.run_after, Job.created_at).limit(5)).all()
    for job_id in candidates:
        won = db.execute(update(Job).where(Job.id == job_id, Job.status == "queued")
                         .values(status="running", locked_at=now, locked_by=WORKER_ID, attempts=Job.attempts + 1,
                                 updated_at=now)).rowcount
        db.commit()
        if won:
            return db.get(Job, job_id)
    return None


def recover_stale(db: Session) -> int:
    """Re-queue (or fail) jobs whose worker stopped while running them."""
    cutoff = utcnow() - timedelta(minutes=settings.job_lock_timeout_minutes)
    stale = db.scalars(select(Job).where(Job.status == "running", Job.locked_at < cutoff)).all()
    for job in stale:
        log.warning("Job %s (%s) timed out on %s", job.id, job.kind, job.locked_by)
        _finish_attempt(db, job, None, "Processing took too long and was stopped.", retry=True)
    db.commit()
    return len(stale)


def _finish_attempt(db: Session, job: Job, result: dict | None, error: str | None, *, retry: bool) -> None:
    now = utcnow()
    job.locked_at, job.locked_by = None, ""
    if error is None:
        job.status, job.result, job.error, job.finished_at = "succeeded", result, "", now
        return
    if retry and job.attempts < job.max_attempts:
        job.status, job.run_after, job.error = "queued", now + _backoff(job.attempts), error
        return
    job.status, job.error, job.finished_at = "failed", error, now
    h = HANDLERS.get(job.kind)
    if h and h.on_fail:
        try:
            h.on_fail(_context(job), error)
        except Exception:
            log.exception("on_fail for job %s (%s) failed", job.id, job.kind)


def _context(job: Job) -> JobContext:
    return JobContext(job.id, job.kind, dict(job.payload or {}), job.owner_id, job.attempts)


def run_one() -> bool:
    """Claim and run one due job. Returns False when there was nothing to do."""
    with SessionLocal() as db:
        job = _claim(db)
        if job is None:
            return False
        ctx = _context(job)
    h = HANDLERS.get(ctx.kind)
    result, error, retry = None, None, False
    if h is None:
        error = f"Unknown job kind {ctx.kind!r}"
    else:
        try:
            result = h.run(ctx)  # no session is held here: handlers open their own, short ones
        except JobError as e:
            error = str(e) or GENERIC_FAILURE
        except Exception:
            log.exception("Job %s (%s) attempt %s failed", ctx.id, ctx.kind, ctx.attempt)
            error, retry = GENERIC_FAILURE, True
    with SessionLocal() as db:
        job = db.get(Job, ctx.id)
        if job is not None:
            _finish_attempt(db, job, result, error, retry=retry)
            db.commit()
    return True


def run_pending(limit: int = 100) -> int:
    """Run due jobs until none are left (tests, CLI). Returns how many ran."""
    n = 0
    while n < limit and run_one():
        n += 1
    return n


def worker_loop(stop: threading.Event, poll_seconds: float = 2.0) -> None:
    log.info("Job worker %s started", WORKER_ID)
    last_recovery = 0.0
    while not stop.is_set():
        try:
            if not run_one():
                now = time.monotonic()
                if now - last_recovery > 60:
                    with SessionLocal() as db:
                        recover_stale(db)
                    last_recovery = now
                stop.wait(poll_seconds)
        except Exception:  # a broken DB connection must not kill the worker
            log.exception("Job worker loop error")
            stop.wait(poll_seconds * 5)
    log.info("Job worker %s stopped", WORKER_ID)


def start_in_process_worker() -> threading.Event:
    """Start the background thread used when no separate worker service runs. Returns its stop event."""
    stop = threading.Event()
    threading.Thread(target=worker_loop, args=(stop,), name="job-worker", daemon=True).start()
    return stop
