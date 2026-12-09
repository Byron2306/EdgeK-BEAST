"""Hard-bounded process scheduling and sealed artifact publication."""
from __future__ import annotations

import base64, hashlib, json, math, multiprocessing, os, pickle, shutil, signal, stat, threading, time, uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

DEFAULT_DEADLINE_S = 120.0
DEFAULT_MAX_WORKERS = 4
MAX_STAGE_NAME = 128
MAX_IPC_BYTES = 256 * 1024
# One decode can contain the 16 MiB validated source plus at most 25 bounded
# 2048px RGB PNGs (~12 MiB each), audio, and compact stage sidecars.
MAX_ARTIFACT_FILES = 64
MAX_ARTIFACT_FILE_BYTES = 20 * 1024 * 1024
MAX_ARTIFACT_TOTAL_BYTES = 384 * 1024 * 1024

class GpuLeaseTimeout(TimeoutError): pass
class LateWriteBlocked(RuntimeError): pass
class StageCancelled(RuntimeError): pass
class UnsafeArtifact(RuntimeError): pass
class ArtifactLimitExceeded(RuntimeError): pass
class ArtifactDeadlineExceeded(TimeoutError): pass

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

def _remove_tree(path: Path) -> None:
    """Remove a parent-owned sealed/private tree without following links."""
    try: info = path.lstat()
    except FileNotFoundError: return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        path.unlink(missing_ok=True); return
    for directory, child_dirs, files in os.walk(path, topdown=False, followlinks=False):
        root = Path(directory)
        try: os.chmod(root, 0o700, follow_symlinks=False)
        except FileNotFoundError: continue
        for name in files:
            (root / name).unlink(missing_ok=True)
        for name in child_dirs:
            child = root / name
            try:
                if child.is_symlink(): child.unlink()
                else: child.rmdir()
            except FileNotFoundError: pass
    try: path.rmdir()
    except FileNotFoundError: pass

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
        if base.is_file() and not base.is_symlink():
            normalized = base.relative_to(self.root).as_posix()
            if normalized not in self._registered: self._registered.append(normalized)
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
    @staticmethod
    def _check_deadline(deadline: float | None) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise ArtifactDeadlineExceeded("ARTIFACT_SEAL_DEADLINE")
    def _scan(self, source: int, prefix: tuple[str, ...], registered: set[str], deadline: float | None,
              totals: list[int]) -> None:
        self._check_deadline(deadline)
        for name in sorted(os.listdir(source)):
            self._check_deadline(deadline)
            info = os.stat(name, dir_fd=source, follow_symlinks=False); relative = "/".join((*prefix, name))
            if stat.S_ISLNK(info.st_mode): raise UnsafeArtifact("ARTIFACT_SYMLINK_REJECTED")
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source)
                try: self._scan(child, (*prefix, name), registered, deadline, totals)
                finally: os.close(child)
                continue
            if not stat.S_ISREG(info.st_mode): raise UnsafeArtifact("ARTIFACT_SPECIAL_FILE_REJECTED")
            if relative not in registered: raise UnsafeArtifact("ARTIFACT_UNREGISTERED_FILE")
            totals[0] += 1; totals[1] += info.st_size
            if (totals[0] > MAX_ARTIFACT_FILES or info.st_size > MAX_ARTIFACT_FILE_BYTES
                    or totals[1] > MAX_ARTIFACT_TOTAL_BYTES):
                raise ArtifactLimitExceeded("ARTIFACT_LIMIT_EXCEEDED")
    def _copy(self, source: int, destination: int, prefix: tuple[str, ...], registered: set[str],
              hashes: dict[str, str], deadline: float | None = None, probe: Callable[[str], None] | None = None) -> None:
        self._check_deadline(deadline)
        for name in sorted(os.listdir(source)):
            self._check_deadline(deadline)
            info = os.stat(name, dir_fd=source, follow_symlinks=False); relative = "/".join((*prefix, name))
            if stat.S_ISLNK(info.st_mode): raise UnsafeArtifact("ARTIFACT_SYMLINK_REJECTED")
            if stat.S_ISDIR(info.st_mode):
                os.mkdir(name, mode=0o700, dir_fd=destination)
                src = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source)
                dst = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=destination)
                try: self._copy(src, dst, (*prefix, name), registered, hashes, deadline, probe); os.fchmod(dst, 0o500)
                finally: os.close(src); os.close(dst)
                continue
            if not stat.S_ISREG(info.st_mode): raise UnsafeArtifact("ARTIFACT_SPECIAL_FILE_REJECTED")
            if relative not in registered: raise UnsafeArtifact("ARTIFACT_UNREGISTERED_FILE")
            src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=source)
            dst = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=destination)
            digest = hashlib.sha256()
            try:
                while True:
                    self._check_deadline(deadline)
                    chunk = os.read(src, 1024 * 1024)
                    if not chunk: break
                    digest.update(chunk); view = memoryview(chunk)
                    while view:
                        self._check_deadline(deadline); view = view[os.write(dst, view):]
                self._check_deadline(deadline)
                os.fsync(dst); os.fchmod(dst, 0o400)
                if probe is not None: probe("fsync")
                self._check_deadline(deadline)
            finally: os.close(src); os.close(dst)
            hashes[relative] = digest.hexdigest()
    def publish(self, registered: Sequence[str] | None = None, *, deadline: float | None = None,
                temporary_name: str | None = None, probe: Callable[[str], None] | None = None) -> tuple[Path, ...]:
        parent = self._parent
        if parent is None or self._stage_name is None: return self.committed
        expected = set(registered if registered is not None else self._registered)
        if len(expected) > MAX_ARTIFACT_FILES or any(not isinstance(item, str) or len(item) > 512 for item in expected):
            raise ArtifactLimitExceeded("ARTIFACT_LIMIT_EXCEEDED")
        self._check_deadline(deadline)
        root_fd = _dirfd(parent.root); source_fd = _dirfd(self.root)
        temporary = temporary_name or f".publish-{uuid.uuid4().hex}"
        hashes: dict[str, str] = {}
        try:
            self._scan(source_fd, (), expected, deadline, [0, 0])
            self._check_deadline(deadline)
            os.mkdir(temporary, mode=0o700, dir_fd=root_fd)
            destination = os.open(temporary, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            try:
                self._copy(source_fd, destination, (), expected, hashes, deadline, probe)
                if set(hashes) != expected: raise UnsafeArtifact("ARTIFACT_REGISTRATION_MISMATCH")
                self._check_deadline(deadline)
                os.fchmod(destination, 0o500); os.fsync(destination)
                if probe is not None: probe("fsync")
                self._check_deadline(deadline)
            finally: os.close(destination)
            self._check_deadline(deadline)
            os.rename(temporary, self._stage_name, src_dir_fd=root_fd, dst_dir_fd=root_fd)
            try:
                if probe is not None: probe("rename")
                self._check_deadline(deadline)
            except ArtifactDeadlineExceeded:
                _remove_tree(parent.root / self._stage_name)
                raise
        except BaseException:
            _remove_tree(parent.root / temporary); raise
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

def _allowed_dataclasses() -> Mapping[str, type]:
    from .hearing import AsrAnalysis, CpuAcousticAnalysis
    from .pipeline import _DecodedDescriptor
    from .sight import FrameObservation, VisualObservation
    values = (AsrAnalysis, CpuAcousticAnalysis, _DecodedDescriptor, FrameObservation, VisualObservation)
    return {f"{value.__module__}:{value.__qualname__}": value for value in values}

def _json_value(value: Any) -> Any:
    from dataclasses import fields, is_dataclass
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value): raise ValueError("NON_FINITE_STAGE_RESULT")
        return value
    if isinstance(value, bytes):
        return {"$bytes": base64.b64encode(value).decode("ascii")}
    if isinstance(value, tuple):
        return {"$tuple": [_json_value(item) for item in value]}
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value): raise TypeError("NON_STRING_RESULT_KEY")
        return {key: _json_value(item) for key, item in value.items()}
    if is_dataclass(value):
        name = f"{type(value).__module__}:{type(value).__qualname__}"
        if name not in _allowed_dataclasses(): raise TypeError("UNSUPPORTED_RESULT_DATACLASS")
        return {"$dataclass": name, "fields": {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}}
    if hasattr(value, "item"):
        return _json_value(value.item())
    raise TypeError("UNSUPPORTED_STAGE_RESULT")

def _restore_value(value: Any) -> Any:
    if isinstance(value, list): return [_restore_value(item) for item in value]
    if not isinstance(value, dict): return value
    if set(value) == {"$bytes"}:
        return base64.b64decode(value["$bytes"], validate=True)
    if set(value) == {"$tuple"} and isinstance(value["$tuple"], list):
        return tuple(_restore_value(item) for item in value["$tuple"])
    if set(value) == {"$dataclass", "fields"}:
        cls = _allowed_dataclasses().get(value["$dataclass"])
        if cls is None or not isinstance(value["fields"], dict): raise ValueError("UNKNOWN_RESULT_DATACLASS")
        return cls(**{key: _restore_value(item) for key, item in value["fields"].items()})
    return {key: _restore_value(item) for key, item in value.items()}

def _encode_envelope(status: str, value: Any, error: str | None, detail: str | None,
                     registered: Sequence[str], completed: float) -> bytes:
    envelope = {
        "version": 1, "status": status, "value": _json_value(value), "error": error,
        "detail": detail, "registered": list(registered), "completed": completed,
    }
    return json.dumps(envelope, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")

def _send_frame(connection, payload: bytes) -> None:
    framed = len(payload).to_bytes(8, "big") + payload
    descriptor = connection.fileno(); offset = 0
    while offset < len(framed):
        offset += os.write(descriptor, framed[offset:])

def _supervise(fn, staging: str, connection) -> None:
    try:
        os.setsid(); fence = ArtifactFence._worker(Path(staging)); value = fn(CancelToken(), fence)
        try:
            payload = _encode_envelope("ok", value, None, None, tuple(fence._registered), time.monotonic())
            if len(payload) > MAX_IPC_BYTES:
                payload = _encode_envelope("failed", None, "StageResultTooLarge", None, (), time.monotonic())
        except BaseException as exc:
            payload = _encode_envelope("failed", None, "StageResultSchemaInvalid", type(exc).__name__, (), time.monotonic())
        _send_frame(connection, payload)
    except BaseException as exc:
        try:
            payload = _encode_envelope("failed", None, type(exc).__name__, str(exc)[:500], (), time.monotonic())
            _send_frame(connection, payload)
        except BaseException: pass
    finally: connection.close()

def _publisher_supervise(fence: ArtifactFence, registered: Sequence[str], deadline: float,
                          temporary_name: str, probe: Callable[[str], None] | None, connection) -> None:
    try:
        os.setsid()
        fence.publish(registered, deadline=deadline, temporary_name=temporary_name, probe=probe)
        target = fence._parent.root / fence._stage_name
        manifest = {
            path.relative_to(target).as_posix(): digest
            for path, digest in fence._parent._hashes.items()
            if path.is_relative_to(target)
        }
        payload = _encode_envelope("ok", {"manifest": manifest}, None, None, (), time.monotonic())
        if len(payload) > MAX_IPC_BYTES:
            raise ArtifactLimitExceeded("PUBLISH_MANIFEST_TOO_LARGE")
        _send_frame(connection, payload)
    except BaseException as exc:
        try:
            payload = _encode_envelope("failed", None, type(exc).__name__, str(exc)[:500], (), time.monotonic())
            _send_frame(connection, payload)
        except BaseException:
            pass
    finally:
        connection.close()

def _rollback_publication(fence: ArtifactFence, temporary_name: str) -> None:
    parent = fence._parent
    if parent is None or fence._stage_name is None: return
    _remove_tree(parent.root / temporary_name)
    _remove_tree(parent.root / fence._stage_name)
    fence.abort()

def _verify_publication(fence: ArtifactFence, manifest: Mapping[str, str], deadline: float) -> None:
    parent = fence._parent
    if parent is None or fence._stage_name is None: raise UnsafeArtifact("ARTIFACT_PARENT_MISSING")
    if len(manifest) > MAX_ARTIFACT_FILES or any(
        not isinstance(path, str) or not isinstance(digest, str) or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
        for path, digest in manifest.items()
    ):
        raise ArtifactLimitExceeded("ARTIFACT_MANIFEST_INVALID")
    target = parent.root / fence._stage_name
    root_fd = _dirfd(target); found: dict[str, int] = {}
    if os.fstat(root_fd).st_mode & 0o222:
        os.close(root_fd); raise UnsafeArtifact("ARTIFACT_NOT_SEALED")
    def walk(directory: int, prefix: tuple[str, ...]) -> None:
        ArtifactFence._check_deadline(deadline)
        for name in sorted(os.listdir(directory)):
            ArtifactFence._check_deadline(deadline)
            info = os.stat(name, dir_fd=directory, follow_symlinks=False); relative = "/".join((*prefix, name))
            if stat.S_ISLNK(info.st_mode): raise UnsafeArtifact("ARTIFACT_SYMLINK_REJECTED")
            if stat.S_ISDIR(info.st_mode):
                if info.st_mode & 0o222: raise UnsafeArtifact("ARTIFACT_NOT_SEALED")
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                try: walk(child, (*prefix, name))
                finally: os.close(child)
            elif stat.S_ISREG(info.st_mode):
                if info.st_mode & 0o222: raise UnsafeArtifact("ARTIFACT_NOT_SEALED")
                found[relative] = info.st_size
            else: raise UnsafeArtifact("ARTIFACT_SPECIAL_FILE_REJECTED")
    try: walk(root_fd, ())
    finally: os.close(root_fd)
    if set(found) != set(manifest): raise UnsafeArtifact("ARTIFACT_MANIFEST_MISMATCH")
    if (len(found) > MAX_ARTIFACT_FILES or any(size > MAX_ARTIFACT_FILE_BYTES for size in found.values())
            or sum(found.values()) > MAX_ARTIFACT_TOTAL_BYTES):
        raise ArtifactLimitExceeded("ARTIFACT_LIMIT_EXCEEDED")
    ArtifactFence._check_deadline(deadline)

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
    buffer: bytearray = field(default_factory=bytearray); expected: int | None = None

class StageScheduler:
    def __init__(self, *, deadline_s: float = DEFAULT_DEADLINE_S, max_workers: int = DEFAULT_MAX_WORKERS,
                 clock: Callable[[], float] = time.monotonic,
                 publisher_probe: Callable[[str], None] | None = None) -> None:
        self.deadline_s = _positive(deadline_s, "INVALID_SCHEDULER_DEADLINE")
        self.max_workers = max(1, int(max_workers)); self.clock = clock
        self._context = multiprocessing.get_context("spawn")
        if publisher_probe is not None:
            try: pickle.dumps(publisher_probe)
            except BaseException as exc: raise ValueError("PUBLISHER_PROBE_NOT_SPAWN_SAFE") from exc
        self.publisher_probe = publisher_probe
    def _publish_bounded(self, fence: ArtifactFence, registered: Sequence[str], due: float,
                         overall_due: float) -> tuple[str, str | None, str | None]:
        parent = fence._parent
        if parent is None or fence._stage_name is None: return "failed", "ArtifactParentMissing", None
        target = parent.root / fence._stage_name
        if target.exists(): return "failed", "FileExistsError", f"ARTIFACT_STAGE_EXISTS:{fence._stage_name}"
        temporary = f".publish-{uuid.uuid4().hex}"
        receiver, sender = self._context.Pipe(duplex=False)
        publisher = self._context.Process(
            target=_publisher_supervise,
            args=(fence, tuple(registered), due, temporary, self.publisher_probe, sender),
            name=f"ara-publisher-{fence._stage_name}",
        )
        try:
            publisher.start(); sender.close(); os.set_blocking(receiver.fileno(), False)
        except BaseException as exc:
            receiver.close(); sender.close(); _rollback_publication(fence, temporary)
            return "failed", "PublisherSpawnFailed", type(exc).__name__
        buffer = bytearray(); expected = None; payload = None; protocol_error = None
        while time.monotonic() < due:
            eof = False
            while True:
                try: chunk = os.read(receiver.fileno(), 64 * 1024)
                except BlockingIOError: break
                except OSError: eof = True; break
                if not chunk: eof = True; break
                buffer.extend(chunk)
                if expected is None and len(buffer) >= 8:
                    expected = int.from_bytes(buffer[:8], "big"); del buffer[:8]
                    if expected > MAX_IPC_BYTES: protocol_error = "PublisherResultTooLarge"; break
                if expected is not None and len(buffer) >= expected:
                    if len(buffer) != expected: protocol_error = "PublisherProtocolError"
                    else: payload = bytes(buffer)
                    break
            if payload is not None or protocol_error is not None: break
            if eof or not publisher.is_alive():
                protocol_error = "PublisherProcessExited"; break
            time.sleep(0.002)
        _terminate(publisher); receiver.close()
        if time.monotonic() >= due or payload is None:
            _rollback_publication(fence, temporary)
            error = "OVERALL_TIMEOUT" if time.monotonic() >= overall_due else "STAGE_TIMEOUT"
            return "timeout", error, protocol_error
        try:
            envelope = json.loads(payload)
            if time.monotonic() >= due: raise ArtifactDeadlineExceeded("PUBLISH_IPC_DEADLINE")
            if not isinstance(envelope, dict) or set(envelope) != {
                "version", "status", "value", "error", "detail", "registered", "completed",
            } or envelope["version"] != 1:
                raise ValueError("PUBLISH_ENVELOPE_SCHEMA")
            completed = envelope["completed"]
            if not isinstance(completed, (int, float)) or not math.isfinite(completed):
                raise ValueError("PUBLISH_ENVELOPE_SCHEMA")
            if completed > due: raise ArtifactDeadlineExceeded("PUBLISH_COMPLETION_DEADLINE")
            if envelope["status"] != "ok":
                if envelope["error"] == ArtifactDeadlineExceeded.__name__:
                    raise ArtifactDeadlineExceeded("PUBLISHER_DEADLINE")
                _rollback_publication(fence, temporary)
                return "failed", str(envelope["error"] or "PublisherFailed"), str(envelope["detail"] or "")[:500]
            value = _restore_value(envelope["value"])
            if not isinstance(value, dict) or set(value) != {"manifest"} or not isinstance(value["manifest"], dict):
                raise ValueError("PUBLISH_MANIFEST_SCHEMA")
            manifest = value["manifest"]
            _verify_publication(fence, manifest, due)
            if time.monotonic() >= due: raise ArtifactDeadlineExceeded("PUBLISH_VERIFY_DEADLINE")
        except ArtifactDeadlineExceeded as exc:
            _rollback_publication(fence, temporary)
            error = "OVERALL_TIMEOUT" if time.monotonic() >= overall_due else "STAGE_TIMEOUT"
            return "timeout", error, str(exc)
        except BaseException as exc:
            _rollback_publication(fence, temporary)
            return "failed", type(exc).__name__, str(exc)[:500]
        published = tuple(target / relative for relative in sorted(manifest))
        parent._committed.extend(published)
        parent._hashes.update({target / relative: digest for relative, digest in manifest.items()})
        fence.abort()
        return "ok", None, None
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
        def read_frame(item: _Active) -> tuple[bytes | None, str | None, bool]:
            eof = False
            while True:
                try: chunk = os.read(item.connection.fileno(), 64 * 1024)
                except BlockingIOError: break
                except OSError: eof = True; break
                if not chunk: eof = True; break
                item.buffer.extend(chunk)
                if item.expected is None and len(item.buffer) >= 8:
                    item.expected = int.from_bytes(item.buffer[:8], "big")
                    del item.buffer[:8]
                    if item.expected > MAX_IPC_BYTES:
                        return None, "StageResultTooLarge", eof
                if item.expected is not None and len(item.buffer) >= item.expected:
                    if len(item.buffer) != item.expected:
                        return None, "StageProtocolError", eof
                    return bytes(item.buffer), None, eof
            return None, ("StageProtocolError" if eof else None), eof
        def finish(item: _Active, payload: bytes | None = None, timeout=False, protocol_error: str | None = None) -> None:
            result = item.result; _terminate(item.process); item.connection.close()
            if item.lease is not None: item.lease._release()
            result.seconds = round(time.monotonic() - item.launched, 4)
            if timeout or time.monotonic() >= item.due:
                result.status = "timeout"
                result.error = "OVERALL_TIMEOUT" if time.monotonic() >= overall_due else "STAGE_TIMEOUT"
                result.fence.abort(); return
            if protocol_error is not None or payload is None:
                result.status, result.error = "failed", protocol_error or "StageProtocolError"
                result.fence.abort(); return
            try:
                envelope = json.loads(payload)
                if time.monotonic() >= item.due: raise ArtifactDeadlineExceeded("IPC_DECODE_DEADLINE")
                if not isinstance(envelope, dict) or set(envelope) != {
                    "version", "status", "value", "error", "detail", "registered", "completed",
                } or envelope["version"] != 1:
                    raise ValueError("STAGE_ENVELOPE_SCHEMA")
                status, value = envelope["status"], _restore_value(envelope["value"])
                error, detail, registered, completed = (
                    envelope["error"], envelope["detail"], envelope["registered"], envelope["completed"]
                )
                if (status not in {"ok", "failed"} or not isinstance(registered, list)
                        or not all(isinstance(path, str) for path in registered)
                        or not isinstance(completed, (int, float)) or not math.isfinite(completed)):
                    raise ValueError("STAGE_ENVELOPE_SCHEMA")
                if time.monotonic() >= item.due:
                    raise ArtifactDeadlineExceeded("IPC_VALIDATION_DEADLINE")
            except ArtifactDeadlineExceeded:
                result.status = "timeout"
                result.error = "OVERALL_TIMEOUT" if time.monotonic() >= overall_due else "STAGE_TIMEOUT"
                result.fence.abort(); return
            except BaseException as exc:
                result.status, result.error, result.detail = "failed", "StageProtocolError", type(exc).__name__
                result.fence.abort(); return
            if completed > item.due or completed > overall_due:
                result.status = "timeout"
                result.error = "OVERALL_TIMEOUT" if completed > overall_due else "STAGE_TIMEOUT"
                result.fence.abort(); return
            if status != "ok":
                result.status, result.error, result.detail = "failed", error, detail; result.fence.abort(); return
            publication, publish_error, publish_detail = self._publish_bounded(
                result.fence, registered, item.due, overall_due,
            )
            if publication == "ok": result.status, result.value = "ok", value
            else: result.status, result.error, result.detail = publication, publish_error, publish_detail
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
                        child_conn.close(); os.set_blocking(parent_conn.fileno(), False); active.append(_Active(stage, result, process, parent_conn, launched,
                            min(overall_due, launched + float(stage.timeout_s)), held))
                    pending.remove(stage); progressed = True
                    if len(active) >= self.max_workers: break
            handled = False
            for item in list(active):
                now = time.monotonic(); payload, protocol_error, eof = read_frame(item)
                if payload is not None or protocol_error is not None:
                    finish(item, payload, protocol_error=protocol_error); active.remove(item); handled = True
                elif now >= item.due:
                    finish(item, timeout=True); active.remove(item); handled = True
                elif eof or not item.process.is_alive():
                    finish(item, protocol_error="StageProcessExited"); active.remove(item); handled = True
            if not handled: time.sleep(0.002)
        return results
