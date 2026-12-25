"""Project generation token and single-flight cache writer coordination.

The interactive shell publishes one generation token per project, configuration,
or plugin state. Background prewarm captures that token; a generation change or
an explicit cancel invalidates it and cancels the active prewarm. One
process-wide coordinator also serializes cache-writing work in the UI process,
so prewarm, report probing, analysis, and manual cache refreshes never write
the cache concurrently.
"""

from __future__ import annotations

import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

from .cancellation import AnalysisCancellation

__all__ = ["PrewarmCoordinator", "ProjectGenerationToken"]

_WAIT_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class ProjectGenerationToken:
    """The published generation and in-flight operation epoch of one project."""

    generation: int
    epoch: int


@dataclass(slots=True)
class _PrewarmJob:
    token: ProjectGenerationToken
    cancellation: AnalysisCancellation
    finished: threading.Event


class PrewarmCoordinator:
    """Single-flight prewarm and cache-writer coordination for one UI process."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._writer_lock = threading.RLock()
        self._generation = 0
        self._epoch = 0
        self._job: _PrewarmJob | None = None
        self._closed = False

    def _token_unlocked(self) -> ProjectGenerationToken:
        return ProjectGenerationToken(generation=self._generation, epoch=self._epoch)

    @property
    def token(self) -> ProjectGenerationToken:
        with self._condition:
            return self._token_unlocked()

    @property
    def generation(self) -> int:
        with self._condition:
            return self._generation

    @property
    def is_running(self) -> bool:
        with self._condition:
            return self._job is not None

    def is_current(self, token: ProjectGenerationToken) -> bool:
        with self._condition:
            return not self._closed and token == self._token_unlocked()

    def advance_generation(self) -> int:
        """Publish a new generation and cancel any prewarm from the old one."""
        with self._condition:
            if not self._closed:
                self._generation += 1
                self._epoch += 1
            job = self._job
            generation = self._generation
        if job is not None:
            job.cancellation.cancel()
        return generation

    def cancel_active(self, *, wait: bool = True, timeout: float | None = _WAIT_TIMEOUT_SECONDS) -> bool:
        """Invalidate in-flight tokens and cancel the active prewarm.

        Returns ``False`` when ``wait`` is requested and the active job did not
        finish before the timeout. A canceled job still clears its registration
        in its own ``finally`` block.
        """
        with self._condition:
            self._epoch += 1
            job = self._job
        if job is None:
            return True
        job.cancellation.cancel()
        if not wait:
            return True
        return job.finished.wait(timeout)

    def begin_job(self, token: ProjectGenerationToken, cancellation: AnalysisCancellation) -> bool:
        """Register *cancellation* as the one active prewarm for *token*."""
        while True:
            with self._condition:
                if self._closed or token != self._token_unlocked():
                    return False
                existing = self._job
                if existing is None:
                    self._job = _PrewarmJob(token=token, cancellation=cancellation, finished=threading.Event())
                    return True
                if not existing.cancellation.cancelled:
                    return False
            # A canceled job is still unwinding; waiting keeps two prewarm
            # jobs from overlapping even for a few instructions.
            if not existing.finished.wait(_WAIT_TIMEOUT_SECONDS):
                return False

    def finish_job(self, cancellation: AnalysisCancellation) -> None:
        """Release the registration owned by *cancellation*."""
        with self._condition:
            job = self._job
            if job is not None and job.cancellation is cancellation:
                self._job = None
                job.finished.set()
                self._condition.notify_all()

    def wait_idle(self, timeout: float | None = _WAIT_TIMEOUT_SECONDS) -> bool:
        with self._condition:
            job = self._job
        if job is None:
            return True
        return job.finished.wait(timeout)

    @contextmanager
    def cache_writer(self) -> Generator[None]:
        """Serialize cache-writing work inside the UI process."""
        with self._writer_lock:
            yield

    def close(self) -> None:
        """Invalidate tokens, cancel any prewarm, and refuse new jobs."""
        with self._condition:
            self._closed = True
            self._epoch += 1
            job = self._job
        if job is not None:
            job.cancellation.cancel(force=True)
            job.finished.wait(_WAIT_TIMEOUT_SECONDS)
