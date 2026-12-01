"""Background jobs with step status derived from real command results."""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable

from .runner import Log


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Step:
    def __init__(self, key: str, label: str):
        self.key, self.label = key, label
        self.status = "pending"  # pending | running | ok | failed | skipped
        self.detail = ""
        self.started: str | None = None
        self.ended: str | None = None
        self.seconds: float | None = None

    def to_dict(self) -> dict:
        return dict(key=self.key, label=self.label, status=self.status, detail=self.detail,
                    started=self.started, ended=self.ended, seconds=self.seconds)


class Job:
    def __init__(self, kind: str, steps: list[tuple[str, str]]):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind
        self.status = "running"
        self.steps = [Step(k, l) for k, l in steps]
        self.log = Log()
        self.result: dict[str, Any] | None = None
        self.error: str | None = None
        self.started = _now()
        self.ended: str | None = None

    @contextmanager
    def step(self, key: str):
        s = next(x for x in self.steps if x.key == key)
        s.status, s.started = "running", _now()
        t0 = time.monotonic()
        self.log.write(f"== {s.label}")
        try:
            yield s
        except BaseException as exc:
            s.status = "failed"
            s.detail = s.detail or str(exc).splitlines()[0]
            raise
        else:
            s.status = "ok"
        finally:
            s.ended = _now()
            s.seconds = round(time.monotonic() - t0, 2)

    def to_dict(self, log_since: int = 0) -> dict:
        return dict(id=self.id, kind=self.kind, status=self.status, started=self.started,
                    ended=self.ended, error=self.error, result=self.result,
                    steps=[s.to_dict() for s in self.steps],
                    log=self.log.lines(log_since), log_total=len(self.log))


class JobManager:
    """Runs one lab job at a time; the lab has a single primary and restore slot."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self._busy = threading.Lock()

    def active(self) -> Job | None:
        return next((j for j in self.jobs.values() if j.status == "running"), None)

    def start(self, kind: str, steps: list[tuple[str, str]], fn: Callable[[Job], dict | None]) -> Job:
        if not self._busy.acquire(blocking=False):
            raise RuntimeError("Another lab job is already running.")
        job = Job(kind, steps)
        self.jobs[job.id] = job

        def target() -> None:
            try:
                job.result = fn(job)
                job.status = "succeeded" if not (job.result or {}).get("failed") else "failed"
            except Exception as exc:  # recorded and shown, never hidden
                job.status = "failed"
                job.error = str(exc)
                job.log.write("! " + "".join(traceback.format_exception_only(type(exc), exc)).strip())
            finally:
                for s in job.steps:
                    if s.status == "pending":
                        s.status = "skipped"
                job.ended = _now()
                self._busy.release()

        threading.Thread(target=target, daemon=True, name=f"job-{job.id}").start()
        return job

    def run_sync(self, kind: str, steps: list[tuple[str, str]], fn: Callable[[Job], dict | None]) -> Job:
        job = self.start(kind, steps, fn)
        while job.status == "running":
            time.sleep(0.2)
        return job
