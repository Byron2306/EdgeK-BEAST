"""Hard-bounded process scheduling and sealed artifact publication."""
from __future__ import annotations

import hashlib, json, math, multiprocessing, os, pickle, shutil, signal, stat, threading, time, uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

DEFAULT_DEADLINE_S = 120.0
DEFAULT_MAX_WORKERS = 4
MAX_STAGE_NAME = 128

class GpuLeaseTimeout(TimeoutError): pass
class LateWriteBlocked(RuntimeError): pass
class StageCancelled(RuntimeError): pass
class UnsafeArtifact(RuntimeError): pass

def _valid_name(name: object) -> bool:
    return isinstance(name, str) and 0 < len(name) <= MAX_STAGE_NAME and all(
        c.isascii() and (c.isalnum() or c in "_-") for c in name)

def _positive(value: object, error: str) -> float:
    try: parsed = float(value)
    except (TypeError, ValueError): raise ValueError(error) from None
    if not math.isfinite(parsed) or parsed <= 0: raise ValueError(error)
    return parsed

class GpuLease:
    def __init__(self) -> None:
        self._lock = threading.Lock(); self.holder: str | None = None
    def _try_acquire(self, stage: str) -> bool:
        if not self._lock.acquire(blocking=False): return False
        self.holder = stage; return True
    def _release(self) -> None:
        self.holder = None; self._lock.release()
    @contextmanager
    def acquire(self, stage: str, timeout_s: float) -> Iterator["GpuLease"]:
        if not _valid_name(stage): raise ValueError("INVALID_STAGE_NAME")
        timeout = _positive(timeout_s, "INVALID_GPU_LEASE_TIMEOUT")
        if not self._lock.acquire(timeout=timeout):
            raise GpuLeaseTimeout(f"GPU_LEASE_TIMEOUT:{stage}:held_by={self.holder}")
        self.holder = stage
        try: yield self
        finally: self._release()

class CancelToken:
    """Compatibility token; cancellation is hard process-group termination."""
    @property
    def cancelled(self) -> bool: return False
    def cancel(self) -> None: return None
    def check(self) -> None: return None

def _open_chain(path: Path, *, create: bool = False) -> int:
    """Open an absolute directory one no-follow component at a time."""
    absolute = path.absolute()
    current = os.open(absolute.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in absolute.parts[1:]:
            if create:
                try: os.mkdir(part, mode=0o700, dir_fd=current)
                except FileExistsError: pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            os.close(current); current = child
        return current
    except BaseException:
        os.close(current); raise

def _secure_directory(path: Path) -> Path:
    root = path.absolute()
    try: fd = _open_chain(root, create=True)
    except OSError as exc: raise ValueError("ARTIFACT_ROOT_UNSAFE") from exc
    os.close(fd); return root

def _dirfd(path: Path) -> int:
    return _open_chain(path)

def _parts(relative: str) -> tuple[str, ...]:
    path = Path(relative)
    if path.is_absolute() or not path.parts or ".." in path.parts or any(p in {"", "."} for p in path.parts):
        raise ValueError("ARTIFACT_PATH_ESCAPES_ROOT")
    return path.parts

class ArtifactFence:
    """Private worker staging and parent-owned no-follow sealed publication."""
    def __init__(self, root: Path) -> None:
        self.root = _secure_directory(Path(root)); self._parent = None; self._stage_name = None
        self._committed: list[Path] = []; self._hashes: dict[Path, str] = {}; self._registered: list[str] = []
        self._closed = False
    @classmethod
    def _worker(cls, root: Path) -> "ArtifactFence":
        item = cls.__new__(cls); item.root = Path(root).absolute(); item._parent = None; item._stage_name = None
        item._committed = []; item._hashes = {}; item._registered = []; item._closed = False
        return item
    @property
    def committed(self) -> tuple[Path, ...]: return tuple(self._committed)
    @property
    def hashes(self) -> Mapping[Path, str]: return dict(self._hashes)
    def close(self) -> None: self._closed = True
    def child(self, stage_name: str = "stage") -> "ArtifactFence":
        if not _valid_name(stage_name): raise ValueError("INVALID_STAGE_NAME")
        name = f".{stage_name}-{uuid.uuid4().hex}"
        parent_fd = _dirfd(self.root.parent)
        try: os.mkdir(name, mode=0o700, dir_fd=parent_fd)
        finally: os.close(parent_fd)
        staging = self.root.parent / name
        item = ArtifactFence._worker(staging); item._parent = self; item._stage_name = stage_name
        return item
    def write_bytes(self, relative: str, data: bytes) -> Path:
        if self._closed: raise LateWriteBlocked(f"LATE_WRITE_BLOCKED:{relative}")
        parts = _parts(relative); root_fd = _dirfd(self.root); current = root_fd; opened = []
        try:
            for part in parts[:-1]:
                try: os.mkdir(part, mode=0o700, dir_fd=current)
                except FileExistsError: pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                opened.append(child); current = child
            temporary = f".{parts[-1]}.{uuid.uuid4().hex}.tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=current)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data); handle.flush(); os.fsync(handle.fileno())
                os.rename(temporary, parts[-1], src_dir_fd=current, dst_dir_fd=current)
            except BaseException:
                try: os.unlink(temporary, dir_fd=current)
                except FileNotFoundError: pass
                raise
        finally:
            for fd in reversed(opened): os.close(fd)
            os.close(root_fd)
        normalized = "/".join(parts)
        if normalized not in self._registered: self._registered.append(normalized)
        return self.root.joinpath(*parts)
    def write_json(self, relative: str, payload: Any) -> Path:
        return self.write_bytes(relative, json.dumps(payload, sort_keys=True, default=str).encode())
    def register_tree(self, relative: str) -> None:
        """Register direct adapter outputs after rejecting links/special files."""
        base = self.root.joinpath(*_parts(relative))
        if not base.exists():
            return
        for path in base.rglob("*"):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise UnsafeArtifact("ARTIFACT_SYMLINK_REJECTED")
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                raise UnsafeArtifact("ARTIFACT_SPECIAL_FILE_REJECTED")
            normalized = path.relative_to(self.root).as_posix()
            if normalized not in self._registered:
                self._registered.append(normalized)
    def _copy(self, source: int, destination: int, prefix: tuple[str, ...], registered: set[str], hashes: dict[str, str]) -> None:
        for name in sorted(os.listdir(source)):
            info = os.stat(name, dir_fd=source, follow_symlinks=False); relative = "/".join((*prefix, name))
            if stat.S_ISLNK(info.st_mode): raise UnsafeArtifact("ARTIFACT_SYMLINK_REJECTED")
            if stat.S_ISDIR(info.st_mode):
                os.mkdir(name, mode=0o700, dir_fd=destination)
                src = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source)
                dst = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=destination)
                try: self._copy(src, dst, (*prefix, name), registered, hashes); os.fchmod(dst, 0o500)
                finally: os.close(src); os.close(dst)
                continue
            if not stat.S_ISREG(info.st_mode): raise UnsafeArtifact("ARTIFACT_SPECIAL_FILE_REJECTED")
            if relative not in registered: raise UnsafeArtifact("ARTIFACT_UNREGISTERED_FILE")
            src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=source)
            dst = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=destination)
            digest = hashlib.sha256()
            try:
                while True:
                    chunk = os.read(src, 1024 * 1024)
                    if not chunk: break
                    digest.update(chunk); view = memoryview(chunk)
                    while view: view = view[os.write(dst, view):]
                os.fsync(dst); os.fchmod(dst, 0o400)
            finally: os.close(src); os.close(dst)
            hashes[relative] = digest.hexdigest()
    def publish(self, registered: Sequence[str] | None = None) -> tuple[Path, ...]:
        parent = self._parent
        if parent is None or self._stage_name is None: return self.committed
        expected = set(registered if registered is not None else self._registered)
        root_fd = _dirfd(parent.root); source_fd = _dirfd(self.root); temporary = f".publish-{uuid.uuid4().hex}"
        hashes: dict[str, str] = {}
        try:
            os.mkdir(temporary, mode=0o700, dir_fd=root_fd)
            destination = os.open(temporary, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            try:
                self._copy(source_fd, destination, (), expected, hashes)
                if set(hashes) != expected: raise UnsafeArtifact("ARTIFACT_REGISTRATION_MISMATCH")
                os.fchmod(destination, 0o500); os.fsync(destination)
            finally: os.close(destination)
            os.rename(temporary, self._stage_name, src_dir_fd=root_fd, dst_dir_fd=root_fd)
        except BaseException:
            shutil.rmtree(parent.root / temporary, ignore_errors=True); raise
        finally: os.close(source_fd); os.close(root_fd)
        published = tuple(parent.root / self._stage_name / item for item in sorted(expected))
        parent._committed.extend(published)
        parent._hashes.update({parent.root / self._stage_name / item: digest for item, digest in hashes.items()})
        self.abort(); return published
    def abort(self) -> None:
        self._closed = True
        if self._parent is not None: shutil.rmtree(self.root, ignore_errors=True)

@dataclass(frozen=True)
class Stage:
    name: str; fn: Callable[[CancelToken, ArtifactFence], Any]; timeout_s: float; gpu: bool = False
@dataclass
class StageResult:
    name: str; status: str = "pending"; value: Any = None; error: str | None = None; detail: str | None = None
    seconds: float | None = None; fence: ArtifactFence | None = field(default=None, repr=False)

def _supervise(fn, staging: str, connection) -> None:
    try:
        os.setsid(); fence = ArtifactFence._worker(Path(staging)); value = fn(CancelToken(), fence)
        connection.send(("ok", value, None, None, tuple(fence._registered), time.monotonic()))
    except BaseException as exc:
        try: connection.send(("failed", None, type(exc).__name__, str(exc)[:500], (), time.monotonic()))
        except BaseException: pass
    finally: connection.close()

def _terminate(process) -> None:
    pid = process.pid
    if pid is None: return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try: os.killpg(pid, sig)
        except ProcessLookupError:
            # Spawn startup may not have reached setsid() yet.  Kill the leader
            # directly in that narrow window; no descendants can exist yet.
            try:
                (process.terminate if sig == signal.SIGTERM else process.kill)()
            except (ProcessLookupError, AttributeError):
                pass
        process.join(0.08)
    process.join(0.05)
    reap_due = time.monotonic() + 0.2
    while time.monotonic() < reap_due:
        try: child, _ = os.waitpid(-pid, os.WNOHANG)
        except ChildProcessError: break
        if child <= 0:
            time.sleep(0.002)

@dataclass
class _Active:
    stage: Stage; result: StageResult; process: Any; connection: Any; launched: float; due: float; lease: GpuLease | None

class StageScheduler:
    def __init__(self, *, deadline_s: float = DEFAULT_DEADLINE_S, max_workers: int = DEFAULT_MAX_WORKERS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.deadline_s = _positive(deadline_s, "INVALID_SCHEDULER_DEADLINE")
        self.max_workers = max(1, int(max_workers)); self.clock = clock
        self._context = multiprocessing.get_context("spawn")
    def run(self, stages: Sequence[Stage], fence: ArtifactFence, *, deadline_s: float | None = None,
            gpu_lease: GpuLease | None = None) -> Mapping[str, StageResult]:
        logical_start = self.clock(); budget = self.deadline_s if deadline_s is None else min(self.deadline_s, max(0., float(deadline_s)))
        wall_start = time.monotonic(); overall_due = wall_start + max(0., budget - max(0., self.clock() - logical_start))
        names = [s.name for s in stages]
        if len(names) != len(set(names)): raise ValueError("DUPLICATE_STAGE_NAME")
        for stage in stages:
            if not _valid_name(stage.name): raise ValueError("INVALID_STAGE_NAME")
            _positive(stage.timeout_s, "INVALID_STAGE_TIMEOUT")
        results = {s.name: StageResult(s.name, fence=fence.child(s.name)) for s in stages}
        if not stages: return results
        pending = list(stages); active: list[_Active] = []; lease = gpu_lease or GpuLease()
        def finish(item: _Active, message=None, timeout=False) -> None:
            result = item.result; _terminate(item.process); item.connection.close()
            if item.lease is not None: item.lease._release()
            result.seconds = round(time.monotonic() - item.launched, 4)
            if timeout or message is None:
                result.status = "timeout"
                result.error = "OVERALL_TIMEOUT" if time.monotonic() >= overall_due else "STAGE_TIMEOUT"
                result.fence.abort(); return
            status, value, error, detail, registered, completed = message
            if completed > item.due or completed > overall_due:
                result.status = "timeout"
                result.error = "OVERALL_TIMEOUT" if completed > overall_due else "STAGE_TIMEOUT"
                result.fence.abort(); return
            if status != "ok":
                result.status, result.error, result.detail = "failed", error, detail; result.fence.abort(); return
            try: result.fence.publish(registered)
            except BaseException as exc:
                result.fence.abort(); result.status, result.error, result.detail = "failed", type(exc).__name__, str(exc)[:500]
            else: result.status, result.value = "ok", value
        while pending or active:
            if time.monotonic() >= overall_due:
                for item in list(active): finish(item, timeout=True); active.remove(item)
                for stage in pending:
                    result = results[stage.name]; result.status, result.error, result.seconds = "timeout", "OVERALL_TIMEOUT", 0.0; result.fence.abort()
                pending.clear(); break
            progressed = True
            while pending and len(active) < self.max_workers and progressed:
                progressed = False
                for stage in list(pending):
                    held = None
                    if stage.gpu:
                        if not lease._try_acquire(stage.name): continue
                        held = lease
                    result = results[stage.name]
                    try: pickle.dumps(stage.fn)
                    except BaseException as exc:
                        if held: held._release()
                        result.status, result.error, result.detail, result.seconds = "failed", "StageNotSpawnSafe", type(exc).__name__, 0.0
                        result.fence.abort(); pending.remove(stage); progressed = True; continue
                    parent_conn, child_conn = self._context.Pipe(duplex=False)
                    process = self._context.Process(target=_supervise, args=(stage.fn, str(result.fence.root), child_conn))
                    launched = time.monotonic()
                    try: process.start()
                    except BaseException as exc:
                        parent_conn.close(); child_conn.close()
                        if held: held._release()
                        result.status, result.error, result.detail, result.seconds = "failed", "StageSpawnFailed", type(exc).__name__, 0.0; result.fence.abort()
                    else:
                        child_conn.close(); active.append(_Active(stage, result, process, parent_conn, launched,
                            min(overall_due, launched + float(stage.timeout_s)), held))
                    pending.remove(stage); progressed = True
                    if len(active) >= self.max_workers: break
            handled = False
            for item in list(active):
                now = time.monotonic(); message = None
                if item.connection.poll():
                    try: message = item.connection.recv()
                    except EOFError: message = ("failed", None, "StageProcessExited", None, (), now)
                    finish(item, message); active.remove(item); handled = True
                elif now >= item.due or not item.process.is_alive():
                    if item.connection.poll():
                        try: message = item.connection.recv()
                        except EOFError: pass
                    finish(item, message, timeout=now >= item.due); active.remove(item); handled = True
            if not handled: time.sleep(0.002)
        return results
