"""Bounded, explicit audio and image intake for Ara."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable


_AUDIO = {
    "audio/ogg": ("ogg", lambda data: data.startswith(b"OggS")),
    "audio/webm": ("webm", lambda data: data.startswith(b"\x1aE\xdf\xa3")),
    "audio/wav": ("wav", lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"),
    "audio/mpeg": ("mp3", lambda data: data.startswith(b"ID3") or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)),
}
_IMAGES = {
    "image/jpeg": ("jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
    "image/png": ("png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/webp": ("webp", lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"),
}
_SOURCES = frozenset({"live_capture", "uploaded", "recorded"})
_NAME = re.compile(r"^([0-9a-f]{64})\.(ogg|webm|wav|mp3|jpg|png|webp)$")


@dataclass(frozen=True)
class MediaReceipt:
    sha256: str
    path: Path
    mime: str
    source: str
    kind: str
    bytes: int
    created_at: str


@dataclass(frozen=True)
class SpeechEvidence:
    receipt: MediaReceipt
    transcript: str


@dataclass(frozen=True)
class CleanupReceipt:
    removed: tuple[str, ...]
    preserved: tuple[str, ...]
    refused: tuple[str, ...]


class SensorService:
    def __init__(
        self,
        media_root: Path | str,
        transcriber: Callable[[str], str] | None = None,
        retention_days: int = 7,
        pinned: Callable[[str], bool] | None = None,
    ):
        self.media_root = Path(media_root).expanduser().absolute()
        if transcriber is None:
            from ara_mcp.ara_common import transcribe
            transcriber = transcribe
        self.transcriber = transcriber
        self.retention_days = retention_days
        self.pinned = pinned or (lambda _: False)

    @property
    def raw_root(self) -> Path:
        return self.media_root / "raw"

    @staticmethod
    def _refuse_symlink_components(path: Path) -> None:
        current = Path(path.anchor)
        for part in path.parts[1:]:
            current = current / part
            if current.exists() and current.is_symlink():
                raise ValueError("MEDIA_ROOT_UNSAFE")

    def _prepare_raw_root(self) -> None:
        self._refuse_symlink_components(self.media_root)
        self.media_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._refuse_symlink_components(self.media_root)
        if self.raw_root.is_symlink():
            raise ValueError("MEDIA_ROOT_UNSAFE")
        self.raw_root.mkdir(exist_ok=True, mode=0o700)
        if self.raw_root.is_symlink() or not self.raw_root.is_dir():
            raise ValueError("MEDIA_ROOT_UNSAFE")

    def _accept(self, data: bytes, mime: str, source: str, *, audio: bool) -> tuple[MediaReceipt, bool]:
        if not isinstance(data, bytes) or not data:
            raise ValueError("EMPTY_MEDIA")
        if source not in _SOURCES:
            raise ValueError("INVALID_MEDIA_SOURCE")
        formats = _AUDIO if audio else _IMAGES
        if mime not in formats:
            raise ValueError("UNSUPPORTED_MEDIA_TYPE")
        limit = 20 * 1024 * 1024 if audio else 12 * 1024 * 1024
        if len(data) > limit:
            raise ValueError("MEDIA_TOO_LARGE")
        extension, matches = formats[mime]
        if not matches(data):
            raise ValueError("MIME_MAGIC_MISMATCH")
        digest = hashlib.sha256(data).hexdigest()
        self._prepare_raw_root()
        path = self.raw_root / f"{digest}.{extension}"
        created = False
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(path, flags, 0o600)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError("MEDIA_PATH_COLLISION")
        else:
            created = True
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        receipt = MediaReceipt(
            sha256=digest,
            path=path,
            mime=mime,
            source=source,
            kind="audio" if audio else "image",
            bytes=len(data),
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        return receipt, created

    def accept_audio(self, data: bytes, mime: str, source: str) -> SpeechEvidence:
        receipt, created = self._accept(data, mime, source, audio=True)
        try:
            transcript = self.transcriber(str(receipt.path)).strip()
        except Exception:
            if created:
                receipt.path.unlink(missing_ok=True)
            raise
        return SpeechEvidence(receipt, transcript)

    def accept_image(self, data: bytes, mime: str, source: str) -> MediaReceipt:
        receipt, _ = self._accept(data, mime, source, audio=False)
        return receipt

    def cleanup(self, now: datetime) -> CleanupReceipt:
        if now.tzinfo is None:
            raise ValueError("CLEANUP_TIME_MUST_BE_AWARE")
        removed: list[str] = []
        preserved: list[str] = []
        refused: list[str] = []
        self._refuse_symlink_components(self.media_root)
        if self.raw_root.is_symlink():
            raise ValueError("MEDIA_ROOT_UNSAFE")
        if not self.raw_root.is_dir():
            return CleanupReceipt((), (), ())
        cutoff = now - timedelta(days=self.retention_days)
        for path in self.raw_root.iterdir():
            info = path.lstat()
            match = _NAME.fullmatch(path.name)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or match is None:
                refused.append(path.name)
                continue
            digest = match.group(1)
            if self.pinned(digest):
                preserved.append(digest)
                continue
            modified = datetime.fromtimestamp(info.st_mtime, timezone.utc)
            if modified < cutoff:
                path.unlink()
                removed.append(digest)
        return CleanupReceipt(tuple(sorted(removed)), tuple(sorted(preserved)), tuple(sorted(refused)))
