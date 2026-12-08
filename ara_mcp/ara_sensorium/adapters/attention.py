"""Typed attention/saliency model boundary."""

from __future__ import annotations

import re
from typing import Callable, Mapping, Sequence

import numpy as np


_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class AttentionAdapter:
    def __init__(
        self,
        observer: Callable[[np.ndarray], Sequence[Mapping[str, object]]] | None = None,
        *,
        model_digest: str = "",
        status: str = "unavailable",
    ):
        if observer is not None and (not callable(observer) or not _DIGEST.fullmatch(model_digest)):
            raise ValueError("MODEL_DIGEST_INVALID")
        if model_digest and not _DIGEST.fullmatch(model_digest):
            raise ValueError("MODEL_DIGEST_INVALID")
        self._observer = observer
        self.provenance = {
            "engine": "visual_attention_model" if observer is not None else "unavailable",
            "model_digest": model_digest,
            "status": status,
            "scores": "relative",
        }

    @classmethod
    def discover(cls) -> "AttentionAdapter":
        # No pinned attention checkpoint exists in the local model inventory.
        # Do not relabel contrast heuristics as a learned model.
        return cls(status="model_not_installed")

    def observe(self, rgb: np.ndarray) -> tuple[Mapping[str, object], ...]:
        if self._observer is None:
            raise RuntimeError("ATTENTION_MODEL_UNAVAILABLE")
        raw = self._observer(rgb)
        if not isinstance(raw, (tuple, list)) or len(raw) > 8:
            raise ValueError("ATTENTION_SCHEMA_INVALID")
        result = []
        for item in raw:
            if not isinstance(item, Mapping):
                raise ValueError("ATTENTION_SCHEMA_INVALID")
            box = item.get("box_norm")
            score = item.get("score_relative")
            region = item.get("region")
            if (
                not isinstance(box, (tuple, list)) or len(box) != 4
                or not all(isinstance(value, (int, float)) and np.isfinite(value) and 0 <= value <= 1 for value in box)
                or not isinstance(score, (int, float)) or not np.isfinite(score) or not 0 <= score <= 1
                or not isinstance(region, str)
            ):
                raise ValueError("ATTENTION_SCHEMA_INVALID")
            result.append({
                "region": region[:48],
                "score_relative": round(float(score), 4),
                "box_norm": tuple(round(float(value), 4) for value in box),
            })
        return tuple(result)
