"""Typed event-vision boundary with a deterministic motion fallback.

The locally recorded v2e installation pointer is inspected, but v2e output is
never claimed unless an actual scorer is injected.  Ordinary frame-difference
scores remain useful for deterministic representative-frame selection and are
identified as a baseline rather than synthetic DVS events.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from ..contracts import DecodedFrame


_POINTER = Path("/home/byron/sensorium-current-v2e")
_REFERENCE = Path("/home/byron/sensorium-reference-sources/v2e")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def _source_digest(path: Path) -> str | None:
    if not path.is_dir():
        return None
    digest = hashlib.sha256()
    found = False
    for name in ("pyproject.toml", "setup.py", "v2e.py", "README.md"):
        candidate = path / name
        if candidate.is_file() and not candidate.is_symlink():
            found = True
            digest.update(name.encode("utf-8"))
            digest.update(b"\0")
            digest.update(candidate.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest() if found else None


class EventVisionAdapter:
    def __init__(
        self,
        *,
        scorer: Callable[[Sequence[DecodedFrame]], Sequence[float]] | None = None,
        source_digest: str | None = None,
        source_status: str | None = None,
    ):
        if scorer is not None and (not callable(scorer) or not _DIGEST.fullmatch(source_digest or "")):
            raise ValueError("MODEL_DIGEST_INVALID")
        if source_digest and not _DIGEST.fullmatch(source_digest):
            raise ValueError("MODEL_DIGEST_INVALID")
        self._scorer = scorer
        self.degradation = None if scorer is not None else "event_vision_unavailable"
        self.provenance = {
            "engine": "v2e" if scorer is not None else "frame_difference_baseline",
            "source_status": source_status or ("configured" if scorer is not None else "unavailable"),
            "source_digest": source_digest or "",
            "measurement": "relative_frame_change",
        }

    @classmethod
    def discover(cls) -> "EventVisionAdapter":
        target = None
        if _POINTER.is_file() and not _POINTER.is_symlink():
            try:
                target = Path(_POINTER.read_text(encoding="utf-8").strip())
            except OSError:
                target = None
        if target is not None and target.is_dir() and not target.is_symlink():
            # A source tree alone is not a safe runnable adapter: v2e can fetch
            # a large interpolation checkpoint on first use.  It therefore
            # remains explicitly unavailable until a no-download scorer is
            # configured by the scheduler/deployment layer.
            return cls(source_digest=_source_digest(target), source_status="source_only")
        reference_digest = _source_digest(_REFERENCE)
        status = "stale_install_pointer" if target is not None else "not_installed"
        return cls(source_digest=reference_digest, source_status=status)

    def scores(self, frames: Sequence[DecodedFrame]) -> tuple[float, ...]:
        if not frames:
            return ()
        if self._scorer is not None:
            values = tuple(float(value) for value in self._scorer(frames))
            if len(values) != len(frames) or any(not np.isfinite(value) or value < 0 for value in values):
                raise ValueError("EVENT_VISION_SCHEMA_INVALID")
            return values
        scores = [0.0]
        for previous, current in zip(frames, frames[1:]):
            if previous.rgb.shape != current.rgb.shape:
                scores.append(1.0)
                continue
            delta = np.mean(
                np.abs(current.rgb.astype(np.float32) - previous.rgb.astype(np.float32)),
                dtype=np.float64,
            ) / 255.0
            scores.append(round(float(delta), 8))
        return tuple(scores)
