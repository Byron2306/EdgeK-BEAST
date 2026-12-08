"""Typed relative-depth adapter boundary."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Callable, Mapping

import numpy as np


_POINTER = Path("/home/byron/sensorium-current-depth")
_RELATIVE_TERMS = frozenset({"foreground", "midground", "background", "nearer", "farther", "same_relative_plane"})
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class DepthAdapter:
    def __init__(
        self,
        observer: Callable[[np.ndarray], Mapping[str, str]] | None = None,
        *,
        model_digest: str = "",
        status: str = "unavailable",
        source_pointer_digest: str = "",
    ):
        if observer is not None and (not callable(observer) or not _DIGEST.fullmatch(model_digest)):
            raise ValueError("MODEL_DIGEST_INVALID")
        if model_digest and not _DIGEST.fullmatch(model_digest):
            raise ValueError("MODEL_DIGEST_INVALID")
        self._observer = observer
        self.provenance = {
            "engine": "monocular_relative_depth" if observer is not None else "unavailable",
            "model_digest": model_digest,
            "source_pointer_digest": source_pointer_digest,
            "status": status,
            "units": "relative_only",
        }

    @classmethod
    def discover(cls) -> "DepthAdapter":
        pointer_digest = ""
        target = None
        if _POINTER.is_file() and not _POINTER.is_symlink():
            content = _POINTER.read_bytes()
            pointer_digest = hashlib.sha256(content).hexdigest()
            target = Path(content.decode("utf-8", "replace").strip())
        status = "stale_install_pointer" if target is not None and not target.is_dir() else "model_not_configured"
        return cls(status=status, source_pointer_digest=pointer_digest)

    def observe(self, rgb: np.ndarray) -> Mapping[str, str]:
        if self._observer is None:
            raise RuntimeError("RELATIVE_DEPTH_UNAVAILABLE")
        raw = self._observer(rgb)
        if not isinstance(raw, Mapping) or len(raw) > 16:
            raise ValueError("RELATIVE_DEPTH_SCHEMA_INVALID")
        result = {}
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, str) or value not in _RELATIVE_TERMS:
                raise ValueError("RELATIVE_DEPTH_SCHEMA_INVALID")
            result[key[:48]] = value
        return result
