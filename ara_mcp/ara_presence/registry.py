"""Load presence metadata and keep preview assets out of runtime selection."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, fields
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

CANONICAL_LOOP_ID = "canonical-loop"
PRESENCE_STATES = frozenset({
    "resting", "listening", "thinking", "warm_reply", "speaking", "disconnected",
    "neutral", "blink", "glance_left", "glance_right", "head_tilt", "attentive",
    "soft_smile", "bright_smile", "mouth_relaxation", "thinking_glance", "yawn",
    "return_to_neutral",
})

CLIP_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}")
_PATH_COMPONENT = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")


@dataclass(frozen=True)
class PresenceClip:
    id: str
    state: str
    path: str
    duration_s: float
    fps: float
    width: int
    height: int
    entry_signature: str
    exit_signature: str
    cooldown_s: float
    weight: float
    approved: bool


def _validate_state(state: object) -> None:
    if not isinstance(state, str) or state not in PRESENCE_STATES:
        raise ValueError(f"unknown presence state: {state!r}")


def _validate_path(path: object, root: Path) -> None:
    if not isinstance(path, str) or not path.endswith(".mp4"):
        raise ValueError(f"unsafe clip path: {path!r}")
    for part in path.split("/"):
        if not _PATH_COMPONENT.fullmatch(part):
            raise ValueError(f"unsafe clip path: {path!r}")
        root /= part
        if root.is_symlink():
            raise ValueError(f"unsafe clip path: {path!r}")


def _number(value: object, field: str, *, zero_allowed: bool = False) -> None:
    if type(value) not in (float, int):
        raise ValueError(f"invalid clip {field}")
    try:
        if math.isfinite(value) and (value >= 0 if zero_allowed else value > 0):
            return
    except OverflowError:
        pass
    raise ValueError(f"invalid clip {field}")


def _parse_clip(value: object, root: Path) -> PresenceClip:
    if not isinstance(value, dict) or value.keys() != {field.name for field in fields(PresenceClip)}:
        raise ValueError("invalid presence clip fields")
    clip = PresenceClip(**value)
    if not isinstance(clip.id, str) or not CLIP_ID_PATTERN.fullmatch(clip.id):
        raise ValueError("invalid presence clip ID")
    _validate_state(clip.state)
    _validate_path(clip.path, root)
    for field in ("duration_s", "fps", "weight"):
        _number(getattr(clip, field), field)
    _number(clip.cooldown_s, "cooldown_s", zero_allowed=True)
    for field in ("width", "height"):
        dimension = getattr(clip, field)
        if type(dimension) is not int or dimension <= 0:
            raise ValueError(f"invalid clip {field}")
    for field in ("entry_signature", "exit_signature"):
        signature = getattr(clip, field)
        if not isinstance(signature, str) or not signature.strip():
            raise ValueError(f"invalid clip {field}")
    if type(clip.approved) is not bool:
        raise ValueError("invalid clip approved flag")
    return clip


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate registry field: {key}")
        result[key] = value
    return result


@dataclass(frozen=True)
class PresenceRegistry:
    """JSON manifest with a canonical fallback ID, clips, and optional state defaults.

    Clip paths are relative to the manifest directory. Media availability and
    decoding are independent of metadata validation so missing candidates can
    fall back through the dashboard's canonical-loop route.
    """

    clips: tuple[PresenceClip, ...]
    fallback: PresenceClip
    defaults: Mapping[str, PresenceClip]

    @classmethod
    def load(cls, path: Path) -> PresenceRegistry:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
        if not isinstance(data, dict) or not isinstance(data.get("clips"), list):
            raise ValueError("presence registry must contain a clips list")

        clips: dict[str, PresenceClip] = {}
        for raw_clip in data["clips"]:
            clip = _parse_clip(raw_clip, path.parent.resolve())
            if clip.id in clips:
                raise ValueError(f"duplicate clip ID: {clip.id}")
            clips[clip.id] = clip

        fallback = clips.get(CANONICAL_LOOP_ID)
        if (data.get("fallback") != CANONICAL_LOOP_ID or fallback is None
                or not fallback.approved or fallback.state != "resting"):
            raise ValueError("presence registry requires the approved canonical loop fallback")
        baseline = (fallback.width, fallback.height, fallback.fps)
        for clip in clips.values():
            if (clip.width, clip.height, clip.fps) != baseline:
                raise ValueError(f"clip dimensions or fps differ from the canonical loop: {clip.id}")

        state_defaults = data.get("defaults", {})
        if not isinstance(state_defaults, dict):
            raise ValueError("presence defaults must map states to clip IDs")
        defaults = {}
        for state, clip_id in state_defaults.items():
            _validate_state(state)
            if not isinstance(clip_id, str) or clip_id not in clips:
                raise ValueError(f"default clip is missing for {state}")
            clip = clips[clip_id]
            if not clip.approved:
                raise ValueError(f"default clip must be approved: {clip_id}")
            if clip.state != state and clip != fallback:
                raise ValueError(f"default clip state does not match: {clip_id} is not {state}")
            defaults[state] = clip

        return cls(tuple(clips.values()), fallback, MappingProxyType(defaults))

    @property
    def approved_clips(self) -> tuple[PresenceClip, ...]:
        return tuple(clip for clip in self.clips if clip.approved)

    def default_for(self, state: str) -> PresenceClip:
        _validate_state(state)
        return self.defaults.get(state, self.fallback)
