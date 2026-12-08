"""Bounded stage scheduling for Full Perception.

CPU stages run concurrently on a bounded thread pool; GPU work is serialized by
``GpuLease``.  Every submitted stage ends as ``ok``, ``failed`` or ``timeout``
before ``StageScheduler.run`` returns.  A timed-out stage gets its cancel token
set and its artifact fence closed, so a worker that keeps running cannot write
artifacts after the scheduler has moved on.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

DEFAULT_DEADLINE_S = 120.0
DEFAULT_MAX_WORKERS = 4


class GpuLeaseTimeout(TimeoutError):
    pass


class LateWriteBlocked(RuntimeError):
    pass


class StageCancelled(RuntimeError):
    pass


class GpuLease:
    """Process-local exclusive GPU lease; one GPU stage at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.holder: str | None = None

    @contextmanager
    def acquire(self, stage: str, timeout_s: float) -> Iterator["GpuLease"]:
        if not self._lock.acquire(timeout=max(0.0, float(timeout_s))):
            raise GpuLeaseTimeout(f"GPU_LEASE_TIMEOUT:{stage}:held_by={self.holder}")
        self.holder = stage
        try:
            yield self
        finally:
            self.holder = None
            self._lock.release()


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    def check(self) -> None:
        if self._event.is_set():
            raise StageCancelled("STAGE_CANCELLED")


class ArtifactFence:
    """Atomic artifact publisher with isolated per-stage generations.

    A stage never receives the visible result directory.  It writes into a
    sibling generation directory which is atomically renamed into ``root``
    only after the future finishes successfully.  Closing a stage therefore
    contains even a non-cooperative worker that bypasses ``write_bytes`` and
    writes directly to the path it was given: it can mutate only an unpublished
    generation, never the visible result or committed-path list.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root).absolute()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.Lock()
        self._closed = False
        self._committed: list[Path] = []
        self._parent: ArtifactFence | None = None
        self._stage_name: str | None = None
        self._published = False

    @property
    def committed(self) -> tuple[Path, ...]:
        with self._lock:
            return tuple(self._committed)

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def child(self, stage_name: str = "stage") -> "ArtifactFence":
        """Return an isolated generation which may later publish atomically."""
        if not stage_name or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for character in stage_name):
            raise ValueError("INVALID_ARTIFACT_STAGE")
        fence = ArtifactFence.__new__(ArtifactFence)
        staging = Path(tempfile.mkdtemp(
            prefix=f".{stage_name}-{uuid.uuid4().hex}-", dir=self.root.parent,
        )).absolute()
        fence.root, fence._lock, fence._closed, fence._committed = staging, threading.Lock(), False, []
        fence._parent = self
        fence._stage_name = stage_name
        fence._published = False
        return fence

    def publish(self) -> tuple[Path, ...]:
        """Atomically expose a successful child generation through its parent."""
        parent = self._parent
        if parent is None:
            self.close()
            return self.committed
        with self._lock:
            if self._closed or self._published:
                raise LateWriteBlocked("ARTIFACT_GENERATION_CLOSED")
            relative = tuple(path.relative_to(self.root) for path in self._committed)
            self._closed = True
            stage_name = self._stage_name
        target = parent.root / str(stage_name)
        with parent._lock:
            if parent._closed:
                raise LateWriteBlocked("ARTIFACT_PARENT_CLOSED")
            if target.exists():
                raise FileExistsError(f"ARTIFACT_STAGE_EXISTS:{stage_name}")
            os.replace(self.root, target)
            published = tuple(target / path for path in relative)
            parent._committed.extend(published)
        with self._lock:
            self._published = True
        return published

    def abort(self) -> None:
        """Close and remove an unpublished generation; safe to call repeatedly."""
        with self._lock:
            self._closed = True
            if self._parent is None or self._published:
                return
            root = self.root
        shutil.rmtree(root, ignore_errors=True)

    def _target(self, relative: str) -> Path:
        target = (self.root / relative).absolute()
        try:
            target.resolve().relative_to(self.root.resolve())
        except ValueError:
            raise ValueError("ARTIFACT_PATH_ESCAPES_ROOT") from None
        if ".." in Path(relative).parts or Path(relative).is_absolute():
            raise ValueError("ARTIFACT_PATH_ESCAPES_ROOT")
        return target

    def write_bytes(self, relative: str, data: bytes) -> Path:
        target = self._target(relative)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._lock:
            if self._closed:
                raise LateWriteBlocked(f"LATE_WRITE_BLOCKED:{relative}")
            fd, tmp = tempfile.mkstemp(prefix=".", suffix=".tmp", dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, target)
            except BaseException:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
                raise
            self._committed.append(target)
        return target

    def write_json(self, relative: str, payload: Any) -> Path:
        return self.write_bytes(relative, json.dumps(payload, sort_keys=True, default=str).encode())


@dataclass(frozen=True)
class Stage:
    name: str
    fn: Callable[[CancelToken, ArtifactFence], Any]
    timeout_s: float


@dataclass
class StageResult:
    name: str
    status: str = "pending"          # ok | failed | timeout
    value: Any = None
    error: str | None = None
    seconds: float | None = None
    token: CancelToken = field(default_factory=CancelToken, repr=False)
    fence: ArtifactFence | None = field(default=None, repr=False)


class StageScheduler:
    def __init__(self, *, deadline_s: float = DEFAULT_DEADLINE_S, max_workers: int = DEFAULT_MAX_WORKERS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.deadline_s = float(deadline_s)
        self.max_workers = max(1, int(max_workers))
        self.clock = clock

    def run(
        self, stages: Sequence[Stage], fence: ArtifactFence, *, deadline_s: float | None = None,
    ) -> Mapping[str, StageResult]:
        start = self.clock()
        budget = self.deadline_s if deadline_s is None else min(self.deadline_s, max(0.0, float(deadline_s)))
        names = [s.name for s in stages]
        if len(set(names)) != len(names):
            raise ValueError("DUPLICATE_STAGE_NAME")
        results = {s.name: StageResult(s.name, fence=fence.child(s.name)) for s in stages}
        if not stages:
            return results
        pool = ThreadPoolExecutor(max_workers=min(self.max_workers, len(stages)), thread_name_prefix="ara-perception")
        futures: dict[Future, Stage] = {}
        submitted_at: dict[str, float] = {}
        due: dict[str, float] = {}
        try:
            for stage in stages:
                res = results[stage.name]
                submitted_at[stage.name] = time.monotonic()
                futures[pool.submit(stage.fn, res.token, res.fence)] = stage
            remaining_budget = budget - (self.clock() - start)
            wall0 = time.monotonic()
            for stage in stages:
                due[stage.name] = wall0 + max(0.0, min(float(stage.timeout_s), remaining_budget))
            pending = set(futures)
            while pending:
                next_due = min(due[futures[f].name] for f in pending)
                done, pending = wait(pending, timeout=max(0.0, next_due - time.monotonic()), return_when=FIRST_COMPLETED)
                for fut in done:
                    self._finish(results[futures[fut].name], fut, submitted_at)
                now = time.monotonic()
                for fut in list(pending):
                    name = futures[fut].name
                    if now >= due[name]:
                        res = results[name]
                        res.fence.abort()
                        res.token.cancel()
                        fut.cancel()
                        fut.add_done_callback(lambda _future, stage_fence=res.fence: stage_fence.abort())
                        res.status, res.error = "timeout", "STAGE_TIMEOUT"
                        res.seconds = round(now - submitted_at[name], 4)
                        pending.discard(fut)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return results

    @staticmethod
    def _finish(res: StageResult, fut: Future, submitted_at: Mapping[str, float]) -> None:
        res.seconds = round(time.monotonic() - submitted_at[res.name], 4)
        exc = fut.exception()
        if exc is None:
            try:
                res.fence.publish()
            except Exception as publish_error:
                res.fence.abort()
                res.status, res.error = "failed", type(publish_error).__name__
            else:
                res.status, res.value = "ok", fut.result()
        else:
            res.fence.abort()
            res.status, res.error = "failed", type(exc).__name__
