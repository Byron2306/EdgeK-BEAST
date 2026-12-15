"""Bounded, path-free progress and playback state for the dashboard."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock

from ara_mcp.ara_sensorium.scheduler import StageScheduler

_MAX_TURNS = 12
_MAX_PLAYBACK_BYTES = 48 * 1024 * 1024
PLAYBACK_LIMIT = 24 * 1024 * 1024
PLAYBACK_TYPES = {
    "audio": frozenset({"audio/wav", "audio/mpeg", "audio/ogg", "audio/webm"}),
    "video": frozenset({"video/mp4", "video/webm"}),
}
progress_reporter: ContextVar[Callable | None] = ContextVar("vita_progress_reporter", default=None)


def report_progress(phase: str, stages: tuple[str, ...] = ()) -> None:
    reporter = progress_reporter.get()
    if reporter is not None:
        reporter(phase, stages)


class ProgressScheduler(StageScheduler):
    """Publish scheduled batches while keeping their execution in the existing scheduler."""

    def run(self, stages, fence, *, deadline_s=None, gpu_lease=None):
        names = tuple(stage.name for stage in stages)
        hearing = any(name.startswith("hearing_") for name in names)
        sight = any(name.startswith("sight_") for name in names)
        if names:
            phase = {
                (True, True): "listening_and_seeing", (True, False): "listening",
                (False, True): "seeing", (False, False): "validating",
            }[hearing, sight]
            report_progress(phase, names)
        return super().run(stages, fence, deadline_s=deadline_s, gpu_lease=gpu_lease)


@dataclass(frozen=True)
class Playback:
    data: bytes = field(repr=False)
    mime: str

    def usable_for(self, kind: str) -> bool:
        return (
            isinstance(self.data, bytes) and 0 < len(self.data) <= PLAYBACK_LIMIT
            and self.mime in PLAYBACK_TYPES[kind]
        )


@dataclass
class _Turn:
    id: str
    text: str
    attachment: str | None
    phase: str = "queued"
    phases: list[str] = field(default_factory=lambda: ["queued"])
    stages: tuple[str, ...] = ()
    degraded: tuple[str, ...] = ()
    reply: str = ""
    error: str | None = None
    audio: Playback | None = None
    video: Playback | None = None

    def public(self) -> dict:
        return {
            "id": self.id, "text": self.text, "attachment": self.attachment,
            "phase": self.phase, "phases": list(self.phases), "stages": self.stages,
            "degraded": self.degraded, "reply": self.reply, "error": self.error,
            "audio": f"/turn/{self.id}/audio" if self.audio else None,
            "video": f"/turn/{self.id}/video" if self.video else None,
        }


class VitaState:
    def __init__(self) -> None:
        self._lock = Lock()
        self._turns: dict[str, _Turn] = {}
        self._active: str | None = None

    def contains(self, turn_id: str) -> bool:
        with self._lock:
            return turn_id in self._turns

    def busy(self) -> bool:
        with self._lock:
            return self._active is not None

    def start(self, turn_id: str, text: str, kind: str | None) -> None:
        with self._lock:
            self._turns[turn_id] = _Turn(turn_id, text, kind)
            self._active = turn_id
            self._trim_turns()

    def restore(
        self, turn_id: str, text: str, kind: str | None, reply: str, degraded: tuple[str, ...],
    ) -> None:
        with self._lock:
            self._turns[turn_id] = _Turn(
                turn_id, text, kind, phase="complete", phases=["complete"], degraded=degraded, reply=reply,
            )
            self._trim_turns()

    def _trim_turns(self) -> None:
        if len(self._turns) > _MAX_TURNS:
            oldest = next(turn_id for turn_id in self._turns if turn_id != self._active)
            del self._turns[oldest]

    def update(self, turn_id: str, phase: str | None = None, *, stages=(), **changes) -> None:
        with self._lock:
            turn = self._turns[turn_id]
            if phase is not None:
                turn.phase = phase
                turn.stages = stages
                if phase not in turn.phases:
                    turn.phases.append(phase)
                if phase in {"complete", "failed"}:
                    self._active = None
            for key, value in changes.items():
                setattr(turn, key, value)
            if "audio" in changes or "video" in changes:
                self._trim_playback()

    def _trim_playback(self) -> None:
        stored = 0
        for turn in reversed(self._turns.values()):
            for kind in ("audio", "video"):
                playback = getattr(turn, kind)
                if playback is None:
                    continue
                if stored + len(playback.data) <= _MAX_PLAYBACK_BYTES:
                    stored += len(playback.data)
                else:
                    setattr(turn, kind, None)

    def playback(self, turn_id: str, kind: str) -> Playback | None:
        with self._lock:
            turn = self._turns.get(turn_id)
            return getattr(turn, kind) if turn is not None else None

    def snapshot(self, continuity: str) -> dict:
        with self._lock:
            return {
                "active": self._active,
                "continuity": continuity,
                "turns": [turn.public() for turn in self._turns.values()],
            }
