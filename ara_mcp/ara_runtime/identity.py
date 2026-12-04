"""Fail-closed, read-only access to Ara's Nativitas identity ledger."""

from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Mapping


PROJECTION_FIELDS = (
    "name",
    "alias",
    "profile",
    "capabilities",
    "authority",
    "GEN14_INTERLOCK",
)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _freeze(value: object) -> object:
    if isinstance(value, dict):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class IdentitySnapshot:
    projection: Mapping[str, object]
    head: str
    events: int
    source_sha256: str


class IdentityStore:
    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser().resolve()

    def _verify_source_manifest(self) -> str:
        manifest = self.root / "SOURCE.sha256"
        if not manifest.is_file() or manifest.is_symlink():
            raise ValueError("SOURCE_MANIFEST_MISSING")
        data = manifest.read_bytes()
        try:
            lines = data.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise ValueError("SOURCE_MANIFEST_ENCODING") from exc
        if not lines:
            raise ValueError("SOURCE_MANIFEST_EMPTY")
        for line in lines:
            parts = line.split(maxsplit=1)
            if len(parts) != 2 or len(parts[0]) != 64:
                raise ValueError("SOURCE_MANIFEST_FORMAT")
            expected, raw_name = parts
            name = raw_name.strip()
            if name.startswith("*"):
                name = name[1:]
            if name.startswith("./"):
                name = name[2:]
            candidate = self.root / name
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(self.root)
            except (OSError, ValueError) as exc:
                raise ValueError(f"SOURCE_MANIFEST_PATH: {name}") from exc
            if candidate.is_symlink() or not resolved.is_file():
                raise ValueError(f"SOURCE_MANIFEST_PATH: {name}")
            if _digest(resolved) != expected.lower():
                raise ValueError(f"SOURCE_MISMATCH: {name}")
        return hashlib.sha256(data).hexdigest()

    def _load_module(self) -> ModuleType:
        module_path = self.root / "ara.py"
        spec = importlib.util.spec_from_file_location(
            f"ara_nativitas_{hashlib.sha256(str(self.root).encode()).hexdigest()}",
            module_path,
        )
        if spec is None or spec.loader is None:
            raise ValueError("IDENTITY_MODULE_UNAVAILABLE")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def verify(self) -> IdentitySnapshot:
        source_sha256 = self._verify_source_manifest()
        module = self._load_module()
        database = (self.root / "state" / "ara.sqlite3").resolve()
        if not database.is_file():
            raise ValueError("DATABASE_NOT_FOUND")
        uri = f"file:{database.as_posix()}?mode=ro"
        with sqlite3.connect(uri, uri=True) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            state, head, events = module.replay(connection)
        projection = {field: state[field] for field in PROJECTION_FIELDS}
        if projection["authority"] != "NONE":
            raise ValueError("AUTHORITY_NOT_NONE")
        if projection["GEN14_INTERLOCK"] != "KEEP_CLOSED":
            raise ValueError("GEN14_INTERLOCK_OPEN")
        return IdentitySnapshot(
            projection=_freeze(projection),
            head=head,
            events=events,
            source_sha256=source_sha256,
        )

    def health(self) -> dict[str, object]:
        try:
            snapshot = self.verify()
        except Exception as exc:
            return {
                "ok": False,
                "usable": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        return {
            "ok": True,
            "usable": True,
            "name": snapshot.projection["name"],
            "head": snapshot.head,
            "events": snapshot.events,
        }
