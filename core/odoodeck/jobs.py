"""Long-running operations: run in worker threads, report progress through the event bus."""

import logging
import sqlite3
import threading
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from odoodeck.events import EventBus

log = logging.getLogger("odoodeck.jobs")


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    kind: str
    state: JobState = JobState.QUEUED
    progress: float = 0.0
    message: str | None = None
    error: str | None = None
    error_code: str | None = None
    error_data: dict[str, Any] | None = None
    created_at: str = field(default_factory=_now)
    finished_at: str | None = None
    result: Any = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """The job's status; `result` is left out (it can be large) and read through the owning API."""
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "result"}
        data["state"] = str(self.state)
        return data


class JobCancelled(Exception):
    pass


class JobError(Exception):
    """A failure with a message written for the user: shown without the exception type or traceback.
    `code` is the stable error code the GUI picks a fix by."""

    def __init__(self, message: str, code: str | None = None, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class JobContext:
    def __init__(self, manager: "JobManager", job: Job) -> None:
        self._manager = manager
        self._job = job
        self._cancel = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check_cancelled(self) -> None:
        if self._cancel.is_set():
            raise JobCancelled()

    def progress(self, fraction: float, message: str | None = None) -> None:
        self._job.progress = max(0.0, min(1.0, fraction))
        if message is not None:
            self._job.message = message
        self._manager._changed(self._job, "job.progress")


JobFn = Callable[[JobContext], Any]


class JobManager:
    def __init__(self, bus: EventBus, conn: sqlite3.Connection | None = None, workers: int = 4) -> None:
        self._bus = bus
        self._conn = conn
        self._db_lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="job")
        self._jobs: dict[str, Job] = {}
        self._contexts: dict[str, JobContext] = {}

    def submit(self, kind: str, fn: JobFn) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind)
        ctx = JobContext(self, job)
        self._jobs[job.id] = job
        self._contexts[job.id] = ctx
        self._persist(job)
        self._pool.submit(self._run, job, ctx, fn)
        return job

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        ctx = self._contexts.get(job_id)
        job = self._jobs.get(job_id)
        if ctx is None or job is None or job.state not in (JobState.QUEUED, JobState.RUNNING):
            return False
        ctx._cancel.set()
        return True

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _run(self, job: Job, ctx: JobContext, fn: JobFn) -> None:
        if ctx.cancelled:
            self._finish(job, JobState.CANCELLED, "job.failed")
            return
        job.state = JobState.RUNNING
        self._changed(job, "job.progress")
        try:
            result = fn(ctx)
        except JobCancelled:
            self._finish(job, JobState.CANCELLED, "job.failed")
        except JobError as exc:
            job.error, job.error_code, job.error_data = str(exc), exc.code, exc.data
            log.warning("job %s %s failed: %s [%s]", job.kind, job.id, job.error, job.error_code or "-")
            self._finish(job, JobState.FAILED, "job.failed")
        except Exception as exc:  # noqa: BLE001 - a job failure must never crash the core
            job.error = f"{type(exc).__name__}: {exc}"
            job.message = traceback.format_exc(limit=5)
            log.error("job %s %s crashed", job.kind, job.id, exc_info=True)
            self._finish(job, JobState.FAILED, "job.failed")
        else:
            job.result = result
            job.progress = 1.0
            self._finish(job, JobState.DONE, "job.done")

    def _finish(self, job: Job, state: JobState, event: str) -> None:
        job.state = state
        job.finished_at = _now()
        self._changed(job, event)

    def _changed(self, job: Job, event: str) -> None:
        self._persist(job)
        self._bus.publish(event, job.to_dict())

    def _persist(self, job: Job) -> None:
        if self._conn is None:
            return
        with self._db_lock:
            self._conn.execute(
                "INSERT INTO jobs (id, kind, state, progress, message, created_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET state=excluded.state, "
                "progress=excluded.progress, message=excluded.message, finished_at=excluded.finished_at",
                (job.id, job.kind, str(job.state), job.progress, job.message, job.created_at, job.finished_at),
            )
            self._conn.commit()
