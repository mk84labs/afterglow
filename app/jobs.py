"""In-memory analysis jobs.

A job exists so long analyses never hold an HTTP request open: the API returns
an id immediately and the client polls. Finished jobs are kept for a TTL and
evicted afterwards. While a wallet has a queued/running job, a second request
for the same wallet receives that job instead of starting another analysis.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

DEFAULT_TTL = 30 * 60.0
DEFAULT_MAX_FINISHED = 200


def _iso(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    wallet: str
    status: str = "queued"  # queued | running | done | error
    stage: str = "queued"
    percent: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "wallet": self.wallet,
            "status": self.status,
            "stage": self.stage,
            "percent": self.percent,
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
            "finished_at": _iso(self.finished_at),
            "result": self.result,
            "error": self.error,
        }


class JobStore:
    def __init__(
        self,
        ttl: float = DEFAULT_TTL,
        max_finished: int = DEFAULT_MAX_FINISHED,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._ttl = ttl
        self._max_finished = max(1, max_finished)
        self._clock = clock
        self._jobs: dict[str, Job] = {}
        self._active_by_wallet: dict[str, str] = {}
        self._lock = threading.Lock()

    def start(self, wallet: str) -> tuple[Job, bool]:
        """Return (job, reused). Reuses an active job for the same wallet."""
        with self._lock:
            self._purge_locked()
            active_id = self._active_by_wallet.get(wallet)
            if active_id:
                job = self._jobs.get(active_id)
                if job is not None and job.status in {"queued", "running"}:
                    return job, True
                self._active_by_wallet.pop(wallet, None)
            now = self._clock()
            job = Job(id=uuid.uuid4().hex[:12], wallet=wallet, created_at=now, updated_at=now)
            self._jobs[job.id] = job
            self._active_by_wallet[wallet] = job.id
            return job, False

    def update(
        self,
        job_id: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        percent: int | None = None,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if status is not None:
                job.status = status
            if stage is not None:
                job.stage = stage
            if percent is not None:
                job.percent = max(0, min(100, int(percent)))
            if result is not None:
                job.result = result
            if error is not None:
                job.error = error
            job.updated_at = self._clock()
            if job.status in {"done", "error"}:
                if job.finished_at is None:
                    job.finished_at = job.updated_at
                if self._active_by_wallet.get(job.wallet) == job.id:
                    del self._active_by_wallet[job.wallet]
                self._trim_locked()
            return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            self._purge_locked()
            return self._jobs.get(job_id)

    def _purge_locked(self) -> None:
        now = self._clock()
        expired = [
            job.id
            for job in self._jobs.values()
            if job.finished_at is not None and now - job.finished_at > self._ttl
        ]
        for job_id in expired:
            job = self._jobs.pop(job_id, None)
            if job and self._active_by_wallet.get(job.wallet) == job_id:
                del self._active_by_wallet[job.wallet]

    def _trim_locked(self) -> None:
        finished = sorted(
            (job for job in self._jobs.values() if job.finished_at is not None),
            key=lambda job: job.finished_at or 0.0,
        )
        excess = len(finished) - self._max_finished
        for job in finished[: max(0, excess)]:
            self._jobs.pop(job.id, None)
            if self._active_by_wallet.get(job.wallet) == job.id:
                del self._active_by_wallet[job.wallet]
