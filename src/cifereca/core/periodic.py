"""One Core worker for bounded periodic maintenance; jobs own their policies."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from threading import Condition, Thread, current_thread
from time import monotonic

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class _Job:
    run: Callable[[], None]
    interval: float
    due: float


class PeriodicCoordinator:
    def __init__(self) -> None:
        self._changed = Condition()
        self._jobs: dict[str, _Job] = {}
        self._running: _Job | None = None
        self._thread: Thread | None = None
        self._closed = False

    def register(self, name: str, run: Callable[[], None], *, interval: float) -> bool:
        with self._changed:
            if self._closed or name in self._jobs:
                return False
            self._jobs[name] = _Job(run, interval, monotonic())
            if self._thread is None:
                self._thread = Thread(target=self._work, daemon=True, name="core-periodic")
                self._thread.start()
            self._changed.notify_all()
            return True

    def unregister(self, name: str) -> None:
        with self._changed:
            job = self._jobs.pop(name, None)
            self._changed.notify_all()
            if job is not None and current_thread() is not self._thread:
                self._changed.wait_for(lambda: self._running is not job)

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._jobs.clear()
            thread = self._thread
            self._changed.notify_all()
        if thread is not None and current_thread() is not thread:
            thread.join()

    def _work(self) -> None:
        while True:
            with self._changed:
                while not self._closed and not self._jobs:
                    self._changed.wait()
                if self._closed:
                    return
                job = min(self._jobs.values(), key=lambda candidate: candidate.due)
                delay = job.due - monotonic()
                if delay > 0:
                    self._changed.wait(delay)
                    continue
                self._running = job
            try:
                job.run()
            except Exception:
                _LOG.exception("Core periodic maintenance failed")
            finally:
                with self._changed:
                    job.due = monotonic() + job.interval
                    self._running = None
                    self._changed.notify_all()
