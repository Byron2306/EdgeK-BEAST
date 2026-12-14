"""Manifest-backed retention of the scheduler's sealed perception artifacts."""

from __future__ import annotations

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

from .scheduler import (
    MAX_ARTIFACT_DIRECTORIES,
    MAX_ARTIFACT_FILES,
    ArtifactLimitExceeded,
    UnsafeArtifact,
    _Inventory,
    _open_chain,
    _valid_artifact_path,
    _valid_name,
)

if TYPE_CHECKING:
    from ara_mcp.ara_runtime.events import EventStore

    from .pipeline import PerceptionResult

RETENTION = timedelta(days=7)
_MANIFEST = "manifest.json"
_MAX_MANIFEST_BYTES = 2 * 1024 * 1024
_MAX_STAGES = 16
# A failed stage can leave a staging, publication, and quarantine name.
_MAX_RESIDUES = _MAX_STAGES * 3 + 1
_MAX_RECEIPT_BYTES = 16 * 1024
_REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_GENERATION = re.compile(r"[0-9a-f]{32}")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_PROBE = os.O_PATH | os.O_NOFOLLOW
_RENAME_NOREPLACE = 1


class UnsafeArtifactStore(ValueError):
    """The artifact tree could not be verified without crossing its boundary."""


@dataclass(frozen=True)
class CleanupReceipt:
    deleted: tuple[str, ...]
    pinned: tuple[str, ...]
    refused: tuple[str, ...]


@dataclass(frozen=True)
class _Node:
    info: os.stat_result
    children: dict[str, _Node] | None = None


def _request_id(value: object) -> bool:
    return isinstance(value, str) and _REQUEST_ID.fullmatch(value) is not None


def _digest(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("ARTIFACT_TIME_REQUIRES_TIMEZONE")
    return value.astimezone(timezone.utc)


def _json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _mount(fd: int) -> str:
    # st_dev alone cannot distinguish a bind mount from its source filesystem.
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return line.split()[1]
    raise UnsafeArtifactStore("ARTIFACT_MOUNT_UNKNOWN")


def _identity(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)


def _signature(info: os.stat_result) -> tuple:
    return _identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink


def _entry(parent: int, name: str) -> os.stat_result:
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def _require_entry(parent: int, name: str, expected: os.stat_result, *, file: bool = False) -> None:
    compare = _signature if file else _identity
    if compare(_entry(parent, name)) != compare(expected):
        raise UnsafeArtifactStore("ARTIFACT_ENTRY_CHANGED")


@contextmanager
def _open_entry(parent: int, name: str, mount: str, info: os.stat_result, *, directory: bool) -> Iterator[int]:
    flags = _DIRECTORY if directory else _FILE_PROBE
    fd = os.open(name, flags, dir_fd=parent)
    try:
        if _identity(os.fstat(fd)) != _identity(info) or _mount(fd) != mount:
            raise UnsafeArtifactStore("ARTIFACT_ENTRY_CHANGED")
        if directory:
            yield fd
        else:
            # Open the checked inode through its kernel descriptor. A replacement
            # FIFO, device, or mount cannot acquire a readable descriptor.
            readable = os.open(f"/proc/self/fd/{fd}", os.O_RDONLY)
            try:
                yield readable
            finally:
                os.close(readable)
    finally:
        os.close(fd)


def _regular(info: os.stat_result, limit: int) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 <= info.st_size <= limit:
        raise UnsafeArtifactStore("ARTIFACT_FILE_UNSAFE")


def _rename_new(parent: int, source: str, target: str, *, destination: int | None = None) -> None:
    """Move an entry without replacing a concurrent entry."""
    renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    renameat2.restype = ctypes.c_int
    target_parent = parent if destination is None else destination
    if renameat2(parent, os.fsencode(source), target_parent, os.fsencode(target), _RENAME_NOREPLACE) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def _write_manifest(directory: int, manifest: dict) -> None:
    data = _json(manifest)
    if len(data) > _MAX_MANIFEST_BYTES:
        raise UnsafeArtifactStore("ARTIFACT_MANIFEST_TOO_LARGE")
    temp = f".manifest-{uuid.uuid4().hex}"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, _MANIFEST, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temp, dir_fd=directory)
        except FileNotFoundError:
            pass


def _read_json_entry(directory: int, name: str, mount: str, info: os.stat_result, limit: int) -> object:
    _regular(info, limit)
    with _open_entry(directory, name, mount, info, directory=False) as fd:
        with os.fdopen(os.dup(fd), "rb") as file:
            data = file.read(limit + 1)
        if _signature(os.fstat(fd)) != _signature(info):
            raise UnsafeArtifactStore("ARTIFACT_FILE_CHANGED")
    _require_entry(directory, name, info, file=True)
    return json.loads(data)


def _read_manifest(directory: int, mount: str, request_id: str) -> tuple[dict, os.stat_result]:
    info = _entry(directory, _MANIFEST)
    manifest = _read_json_entry(directory, _MANIFEST, mount, info, _MAX_MANIFEST_BYTES)
    if (not isinstance(manifest, dict)
            or manifest.keys() != {
                "version", "request_id", "generation", "created_at", "files", "directories", "media_sha256",
            }
            or type(manifest["version"]) is not int or manifest["version"] != 1
            or manifest["request_id"] != request_id
            or not isinstance(manifest["generation"], str) or not _GENERATION.fullmatch(manifest["generation"])
            or not isinstance(manifest["created_at"], str)
            or len(manifest["created_at"]) > 40
            or (manifest["media_sha256"] is not None and not _digest(manifest["media_sha256"]))):
        raise UnsafeArtifactStore("ARTIFACT_MANIFEST_INVALID")
    return manifest, info


def _stage_path(relative: str, *, directory: bool = False) -> tuple[str, str]:
    if not isinstance(relative, str):
        raise UnsafeArtifactStore("ARTIFACT_PATH_INVALID")
    root, _, tail = relative.partition("/")
    stage, _, path = tail.partition("/")
    if (root != "perception" or not _valid_name(stage)
            or (path and not _valid_artifact_path(path))
            or (not path and (not directory or tail != stage))):
        raise UnsafeArtifactStore("ARTIFACT_PATH_INVALID")
    return stage, path


def _stages(files: dict, directories: list) -> dict[str, tuple[dict[str, str], set[str]]]:
    if not isinstance(files, dict) or len(files) > _MAX_STAGES * MAX_ARTIFACT_FILES:
        raise UnsafeArtifactStore("ARTIFACT_MANIFEST_INVALID")
    stages: dict[str, tuple[dict[str, str], set[str]]] = {}
    for relative, sha256 in files.items():
        stage, name = _stage_path(relative)
        if not _digest(sha256):
            raise UnsafeArtifactStore("ARTIFACT_MANIFEST_INVALID")
        stages.setdefault(stage, ({}, set()))[0][name] = sha256
    if not isinstance(directories, list) or len(directories) > _MAX_STAGES * (MAX_ARTIFACT_DIRECTORIES + 1):
        raise UnsafeArtifactStore("ARTIFACT_MANIFEST_INVALID")
    for relative in directories:
        stage, name = _stage_path(relative, directory=True)
        stage_dirs = stages.setdefault(stage, ({}, set()))[1]
        if name in stage_dirs:
            raise UnsafeArtifactStore("ARTIFACT_MANIFEST_INVALID")
        stage_dirs.add(name)
    if len(stages) > _MAX_STAGES:
        raise UnsafeArtifactStore("ARTIFACT_MANIFEST_INVALID")
    for stage_files, stage_dirs in stages.values():
        if (len(stage_files) > MAX_ARTIFACT_FILES or len(stage_dirs) > MAX_ARTIFACT_DIRECTORIES + 1
                or "" not in stage_dirs):
            raise UnsafeArtifactStore("ARTIFACT_MANIFEST_INVALID")
    return stages


def _hash_file(parent: int, name: str, mount: str, info: os.stat_result) -> str:
    _regular(info, info.st_size)
    with _open_entry(parent, name, mount, info, directory=False) as fd:
        digest = hashlib.sha256()
        remaining = info.st_size
        while remaining:
            chunk = os.read(fd, min(1024 * 1024, remaining))
            if not chunk:
                raise UnsafeArtifactStore("ARTIFACT_FILE_CHANGED")
            remaining -= len(chunk)
            digest.update(chunk)
        if os.read(fd, 1) or _signature(os.fstat(fd)) != _signature(info):
            raise UnsafeArtifactStore("ARTIFACT_FILE_CHANGED")
    _require_entry(parent, name, info, file=True)
    return digest.hexdigest()


def _sealed_stage(parent: int, stage: str, mount: str, expected: dict[str, str],
                  directories: set[str]) -> _Node:
    inventory = _Inventory()

    def inspect(parent_fd: int, name: str, prefix: str, info: os.stat_result, depth: int) -> _Node:
        if info.st_mode & 0o222:
            raise UnsafeArtifactStore("ARTIFACT_NOT_SEALED")
        children = {}
        with _open_entry(parent_fd, name, mount, info, directory=True) as directory:
            with os.scandir(directory) as entries:
                for entry in entries:
                    child = f"{prefix}/{entry.name}" if prefix else entry.name
                    child_info = entry.stat(follow_symlinks=False)
                    inventory.add(child, depth + 1, child_info)
                    if child_info.st_mode & 0o222:
                        raise UnsafeArtifactStore("ARTIFACT_NOT_SEALED")
                    if stat.S_ISDIR(child_info.st_mode):
                        if child not in directories:
                            raise UnsafeArtifactStore("ARTIFACT_UNREGISTERED_DIRECTORY")
                        children[entry.name] = inspect(directory, entry.name, child, child_info, depth + 1)
                    else:
                        if child not in expected or _hash_file(directory, entry.name, mount, child_info) != expected[child]:
                            raise UnsafeArtifactStore("ARTIFACT_HASH_MISMATCH")
                        children[entry.name] = _Node(child_info)
        _require_entry(parent_fd, name, info)
        return _Node(info, children)

    node = inspect(parent, stage, "", _entry(parent, stage), 0)
    if inventory.files.keys() != expected.keys() or directories != inventory.directories | {""}:
        raise UnsafeArtifactStore("ARTIFACT_TREE_MISMATCH")
    return node


def _exact_names(directory: int, expected: dict) -> None:
    remaining = set(expected)
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.name not in remaining:
                raise UnsafeArtifactStore("ARTIFACT_UNREGISTERED_ENTRY")
            remaining.remove(entry.name)
    if remaining:
        raise UnsafeArtifactStore("ARTIFACT_TREE_CHANGED")


def _extra_entries(directory: int, required: set[str]) -> dict[str, os.stat_result]:
    extras = {}
    remaining = set(required)
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.name in remaining:
                remaining.remove(entry.name)
                continue
            if len(extras) >= _MAX_RESIDUES:
                raise ArtifactLimitExceeded("ARTIFACT_RESIDUE_LIMIT_EXCEEDED")
            extras[entry.name] = entry.stat(follow_symlinks=False)
    if remaining:
        raise UnsafeArtifactStore("ARTIFACT_TREE_CHANGED")
    return extras


def _residue_name(name: str, *, perception: bool) -> bool:
    prefix, _, suffix = name.rpartition("-")
    if not prefix.startswith(".") or not _GENERATION.fullmatch(suffix):
        return False
    # The scheduler stages beside perception and publishes within it. Quarantine
    # normally goes beside perception but can remain inside it across mounts.
    return prefix == ".discard" or (prefix == ".publish" if perception else _valid_name(prefix[1:]))


def _residue_stage(parent: int, name: str, mount: str, info: os.stat_result, hashes: set[str]) -> _Node:
    inventory = _Inventory()

    def inspect(parent_fd: int, name: str, prefix: str, info: os.stat_result, depth: int) -> _Node:
        children = {}
        with _open_entry(parent_fd, name, mount, info, directory=True) as directory:
            with os.scandir(directory) as entries:
                for entry in entries:
                    child = f"{prefix}/{entry.name}" if prefix else entry.name
                    child_info = entry.stat(follow_symlinks=False)
                    inventory.add(child, depth + 1, child_info)
                    if stat.S_ISDIR(child_info.st_mode):
                        children[entry.name] = inspect(directory, entry.name, child, child_info, depth + 1)
                    else:
                        hashes.add(_hash_file(directory, entry.name, mount, child_info))
                        children[entry.name] = _Node(child_info)
            # A completed validation may be the only durable place the source
            # digest exists when a crash prevents final manifest registration.
            receipt = children.get("validation.json")
            if depth == 0 and receipt and receipt.children is None and receipt.info.st_size <= _MAX_RECEIPT_BYTES:
                try:
                    fields = _read_json_entry(directory, "validation.json", mount, receipt.info, _MAX_RECEIPT_BYTES)
                except (json.JSONDecodeError, UnicodeError, RecursionError):
                    fields = None
                if isinstance(fields, dict) and _digest(fields.get("sha256")):
                    hashes.add(fields["sha256"])
        _require_entry(parent_fd, name, info)
        return _Node(info, children)

    return inspect(parent, name, "", info, 0)


def _walk_plan(parent: int, name: str, node: _Node, mount: str, attached: Callable[[], None], *,
               discard: Callable[[int, str, _Node, Callable[[], None]], None] | None = None) -> None:
    """Verify the bounded plan again after detaching, then remove only its entries."""
    attached()
    _require_entry(parent, name, node.info, file=node.children is None)
    if node.children is None:
        if discard is not None:
            discard(parent, name, node, attached)
        return

    def check_attached() -> None:
        attached()
        _require_entry(parent, name, node.info)

    with _open_entry(parent, name, mount, node.info, directory=True) as directory:
        _exact_names(directory, node.children)
        if discard is not None and not node.info.st_mode & stat.S_IWUSR:
            check_attached()
            os.fchmod(directory, 0o700)
            check_attached()
        for child, child_node in node.children.items():
            _walk_plan(directory, child, child_node, mount, check_attached, discard=discard)
        if discard is not None:
            discard(parent, name, node, attached)


@dataclass(frozen=True)
class TurnArtifacts:
    root: Path
    request_id: str
    _store: ArtifactStore
    _identity: tuple[int, int, int]
    _generation: str

    def record(self, result: PerceptionResult) -> str:
        """Atomically retain sealed output and return a path-free manifest digest."""
        files, folders = {}, []
        fence = result._fence
        if fence is not None:
            if fence.root != self.root / "perception" or set(result.artifacts) != fence.hashes.keys():
                raise UnsafeArtifactStore("ARTIFACTS_FROM_ANOTHER_TURN")
            files = {path.relative_to(self.root).as_posix(): digest for path, digest in fence.hashes.items()}
            folders = sorted(path.relative_to(self.root).as_posix() for path in fence.directories)
        elif result.artifacts or result.evidence.media:
            raise UnsafeArtifactStore("ARTIFACT_SEAL_REQUIRED")
        stages = _stages(files, folders)
        source = result.evidence.media[0].get("sha256") if result.evidence.media else None
        if source is not None and not _digest(source):
            raise UnsafeArtifactStore("ARTIFACT_MEDIA_HASH_INVALID")
        with self._store._locked_root() as root:
            info = _entry(root, self.request_id)
            if _identity(info) != self._identity:
                raise UnsafeArtifactStore("ARTIFACT_REQUEST_CHANGED")
            mount = self._store._mount_id
            with _open_entry(root, self.request_id, mount, info, directory=True) as directory:
                manifest, manifest_info = _read_manifest(directory, mount, self.request_id)
                if manifest["generation"] != self._generation:
                    raise UnsafeArtifactStore("ARTIFACT_REQUEST_CHANGED")
                if stages:
                    perception_info = _entry(directory, "perception")
                    with _open_entry(directory, "perception", mount, perception_info, directory=True) as perception:
                        for stage, (expected, directories) in stages.items():
                            _sealed_stage(perception, stage, mount, expected, directories)
                    _require_entry(directory, "perception", perception_info)
                payload = {"files": files, "directories": folders, "media_sha256": source}
                if manifest["files"] is None:
                    self._store._require_root(root)
                    _require_entry(root, self.request_id, info)
                    _require_entry(directory, _MANIFEST, manifest_info, file=True)
                    _write_manifest(directory, {**manifest, **payload})
                elif any(manifest[key] != value for key, value in payload.items()):
                    raise UnsafeArtifactStore("ARTIFACT_MANIFEST_ALREADY_SEALED")
        return hashlib.sha256(_json(payload)).hexdigest()


class ArtifactStore:
    def __init__(self, root: Path | str, events: EventStore,
                 *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.root = Path(root).expanduser().absolute()
        self.events = events
        self._clock = clock
        if ".." in self.root.parts or self.root == Path(self.root.anchor):
            raise UnsafeArtifactStore("ARTIFACT_ROOT_UNSAFE")
        try:
            fd = _open_chain(self.root, create=True)
            try:
                self._root_identity = _identity(os.fstat(fd))
                self._mount_id = _mount(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            raise UnsafeArtifactStore("ARTIFACT_ROOT_UNSAFE") from exc

    def _require_root(self, root: int) -> None:
        try:
            current = _open_chain(self.root)
            try:
                if (_identity(os.fstat(current)) != _identity(os.fstat(root))
                        or _identity(os.fstat(current)) != self._root_identity
                        or _mount(current) != self._mount_id):
                    raise UnsafeArtifactStore("ARTIFACT_ROOT_CHANGED")
            finally:
                os.close(current)
        except OSError as exc:
            raise UnsafeArtifactStore("ARTIFACT_ROOT_UNSAFE") from exc

    @contextmanager
    def _locked_root(self) -> Iterator[int]:
        try:
            root = _open_chain(self.root)
        except OSError as exc:
            raise UnsafeArtifactStore("ARTIFACT_ROOT_UNSAFE") from exc
        try:
            fcntl.flock(root, fcntl.LOCK_EX)
            self._require_root(root)
            yield root
        finally:
            os.close(root)

    def begin(self, request_id: str) -> TurnArtifacts:
        """Publish a new private request directory. A duplicate loses without overwriting it."""
        if not _request_id(request_id):
            raise ValueError("ARTIFACT_REQUEST_ID_INVALID")
        generation = uuid.uuid4().hex
        manifest = {
            "version": 1, "request_id": request_id, "generation": generation,
            "created_at": _utc(self._clock()).isoformat(),
            "files": None, "directories": [], "media_sha256": None,
        }
        temporary = f".begin-{generation}"
        with self._locked_root() as root:
            os.mkdir(temporary, 0o700, dir_fd=root)
            info = _entry(root, temporary)
            with _open_entry(root, temporary, self._mount_id, info, directory=True) as directory:
                published = False
                try:
                    _write_manifest(directory, manifest)
                    self._require_root(root)
                    _require_entry(root, temporary, info)
                    _rename_new(root, temporary, request_id)
                    published = True
                    _require_entry(root, request_id, info)
                    os.fsync(root)
                finally:
                    if not published:
                        _require_entry(root, temporary, info)
                        try:
                            os.unlink(_MANIFEST, dir_fd=directory)
                        except FileNotFoundError:
                            pass
                        os.rmdir(temporary, dir_fd=root)
        return TurnArtifacts(self.root / request_id, request_id, self, _identity(info), generation)

    def _expire(self, root: int, request_id: str, cutoff: datetime) -> str | None:
        mount = self._mount_id
        info = _entry(root, request_id)
        with _open_entry(root, request_id, mount, info, directory=True) as directory:
            manifest, manifest_info = _read_manifest(directory, mount, request_id)
            if _utc(datetime.fromisoformat(manifest["created_at"])) > cutoff:
                return None
            incomplete = manifest["files"] is None
            hashes: set[str] = set()
            if incomplete:
                if manifest["directories"] != [] or manifest["media_sha256"] is not None:
                    raise UnsafeArtifactStore("ARTIFACT_MANIFEST_INVALID")
                stages = {}
            else:
                stages = _stages(manifest["files"], manifest["directories"])
                hashes.update(manifest["files"].values())
                if manifest["media_sha256"]:
                    hashes.add(manifest["media_sha256"])
                payload = {key: manifest[key] for key in ("files", "directories", "media_sha256")}
                hashes.add(hashlib.sha256(_json(payload)).hexdigest())
            entries = {}
            try:
                perception_info = _entry(directory, "perception")
            except FileNotFoundError:
                if stages:
                    raise
            else:
                children = {}
                with _open_entry(directory, "perception", mount, perception_info, directory=True) as perception:
                    residue = _extra_entries(perception, set(stages))
                    for stage, (expected, folders) in stages.items():
                        children[stage] = _sealed_stage(perception, stage, mount, expected, folders)
                    for name, stage_info in residue.items():
                        if not (_residue_name(name, perception=True) or (incomplete and _valid_name(name))):
                            raise UnsafeArtifactStore("ARTIFACT_UNREGISTERED_ENTRY")
                        children[name] = _residue_stage(perception, name, mount, stage_info, hashes)
                entries["perception"] = _Node(perception_info, children)
            for name, residue_info in _extra_entries(directory, {*entries, _MANIFEST}).items():
                if (not stat.S_ISDIR(residue_info.st_mode) and name.startswith(".manifest-")
                        and _GENERATION.fullmatch(name.removeprefix(".manifest-"))):
                    _regular(residue_info, _MAX_MANIFEST_BYTES)
                    hashes.add(_hash_file(directory, name, mount, residue_info))
                    entries[name] = _Node(residue_info)
                elif _residue_name(name, perception=False):
                    entries[name] = _residue_stage(directory, name, mount, residue_info, hashes)
                else:
                    raise UnsafeArtifactStore("ARTIFACT_UNREGISTERED_ENTRY")
            entries[_MANIFEST] = _Node(manifest_info)
            return self._delete_expired(root, request_id, _Node(os.fstat(directory), entries), hashes)

    def _delete_expired(self, root: int, request_id: str, plan: _Node, hashes: set[str]) -> str:
        with self.events.media_pin_guard(hashes) as pinned:
            if pinned:
                return "pinned"
            self._require_root(root)
            quarantine_name = f".expire-{uuid.uuid4().hex}"
            os.mkdir(quarantine_name, 0o700, dir_fd=root)
            quarantine_info = _entry(root, quarantine_name)

            def require_quarantine() -> None:
                self._require_root(root)
                _require_entry(root, quarantine_name, quarantine_info)

            try:
                with _open_entry(root, quarantine_name, self._mount_id, quarantine_info, directory=True) as quarantine:
                    def discard(parent: int, name: str, node: _Node, attached: Callable[[], None]) -> None:
                        # Claim the entry in the private quarantine before deleting it. A moved
                        # source parent can only cause a refused claim, with the name put back.
                        claimed_name = f".entry-{uuid.uuid4().hex}"
                        _require_entry(parent, name, node.info, file=node.children is None)
                        attached()
                        _rename_new(parent, name, claimed_name, destination=quarantine)
                        claimed = _entry(quarantine, claimed_name)
                        try:
                            attached()
                            require_quarantine()
                            _require_entry(quarantine, claimed_name, node.info)
                            if node.children is None:
                                os.unlink(claimed_name, dir_fd=quarantine)
                            else:
                                os.rmdir(claimed_name, dir_fd=quarantine)
                        except (OSError, UnsafeArtifactStore):
                            require_quarantine()
                            _require_entry(quarantine, claimed_name, claimed)
                            _rename_new(quarantine, claimed_name, name, destination=parent)
                            raise

                    require_quarantine()
                    _require_entry(root, request_id, plan.info)
                    _rename_new(root, request_id, request_id, destination=quarantine)
                    try:
                        _walk_plan(quarantine, request_id, plan, self._mount_id, require_quarantine)
                    except (OSError, UnsafeArtifactStore):
                        require_quarantine()
                        _rename_new(quarantine, request_id, request_id, destination=root)
                        raise
                    _walk_plan(quarantine, request_id, plan, self._mount_id, require_quarantine, discard=discard)
            finally:
                require_quarantine()
                try:
                    os.rmdir(quarantine_name, dir_fd=root)
                except OSError as exc:
                    if exc.errno != errno.ENOTEMPTY:
                        raise
            os.fsync(root)
            return "deleted"

    def cleanup(self, now: datetime) -> CleanupReceipt:
        cutoff = _utc(now) - RETENTION
        deleted, pinned, refused = [], [], []
        results = {"deleted": deleted, "pinned": pinned, "refused": refused}
        with self._locked_root() as root:
            # Snapshot only the flat request index. Each candidate's tree is
            # independently bounded and verified before any mutation.
            with os.scandir(root) as entries:
                request_ids = sorted(entry.name for entry in entries if _request_id(entry.name))
            for request_id in request_ids:
                try:
                    status = self._expire(root, request_id, cutoff)
                except (OSError, ValueError, UnsafeArtifact, ArtifactLimitExceeded, RecursionError):
                    status = "refused"
                if status is not None:
                    results[status].append(request_id)
        return CleanupReceipt(tuple(deleted), tuple(pinned), tuple(refused))
