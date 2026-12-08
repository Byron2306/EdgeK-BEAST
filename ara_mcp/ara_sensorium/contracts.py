"""Typed, transport-neutral media contracts.

Raw media is deliberately kept in repr-hidden fields.  Only ``compact``
receipts are suitable for persistence or prompt construction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import numpy as np


@dataclass(frozen=True)
class MediaInput:
    data: bytes = field(repr=False)
    mime: str
    source: str
    filename: str = ""


@dataclass(frozen=True)
class MediaReceipt:
    sha256: str
    mime: str
    source: str
    filename: str
    kind: str
    size: int
    duration_s: float
    width: int | None = None
    height: int | None = None
    has_audio: bool = False
    has_video: bool = False
    container: str = ""
    codecs: tuple[str, ...] = ()
    frame_rate: float | None = None
    _data: bytes = field(default=b"", repr=False, compare=False)

    def compact(self) -> Mapping[str, Any]:
        """Return the bounded, persistence-safe part of this receipt."""

        return {
            "sha256": self.sha256,
            "mime": self.mime,
            "source": self.source,
            "filename": self.filename,
            "kind": self.kind,
            "size": self.size,
            "duration_s": self.duration_s,
            "width": self.width,
            "height": self.height,
            "has_audio": self.has_audio,
            "has_video": self.has_video,
            "container": self.container,
            "codecs": self.codecs,
            "frame_rate": self.frame_rate,
        }


@dataclass(frozen=True)
class DecodedFrame:
    timestamp_s: float
    rgb: np.ndarray = field(repr=False, compare=False)


@dataclass(frozen=True)
class DecodedMedia:
    kind: str
    duration_s: float
    audio_path: Path | None
    frames: tuple[DecodedFrame, ...]
    receipt: MediaReceipt
