"""Full Perception: decode once, then hear (CPU + killable ASR in parallel) and
see (GPU-leased) under one bounded scheduler.  Only compact, persistence-safe
evidence leaves this module; raw arrays stay in request-local artifacts."""

from __future__ import annotations

import time
from dataclasses import dataclass, is_dataclass, asdict
from pathlib import Path
from typing import Any, Callable, Mapping

from ara_mcp.ara_conversation import SensoryEvidence

from .contracts import DecodedMedia, MediaInput
from .hearing import AsrAnalysis
from .scheduler import ArtifactFence, GpuLease, GpuLeaseTimeout, Stage, StageScheduler

DEFAULT_STAGE_TIMEOUTS = {
    "hearing_cpu": 30.0,
    "hearing_asr": 45.0,
    "sight_still_semantic": 45.0,
    "sight_video_semantic": 90.0,
    "sight_depth": 45.0,
    "sight_attention": 45.0,
    "sight_fusion": 45.0,
}
GPU_LEASE_WAIT_S = 30.0


@dataclass(frozen=True)
class PerceptionResult:
    evidence: SensoryEvidence
    degraded: tuple[str, ...]
    timings: Mapping[str, float]
    artifacts: tuple[Path, ...]


def _compact(value: Any) -> Any:
    if hasattr(value, "to_compact"):
        return value.to_compact()
    if is_dataclass(value):
        return asdict(value)
    return value


class _ReplayAdapter:
    """Replay already bounded adapter results during the CPU fusion stage."""

    def __init__(self, values: Mapping[int, object], provenance: Mapping[str, object]):
        self.values = values
        self.provenance = dict(provenance)

    def observe(self, rgb, *_args):
        try:
            return self.values[id(rgb)]
        except KeyError:
            raise RuntimeError("STAGED_VISUAL_ADAPTER_UNAVAILABLE") from None


class FullPerceptionPipeline:
    def __init__(self, *, hearing=None, sight=None, gpu_lease: GpuLease | None = None,
                 scheduler: StageScheduler | None = None, validate: Callable | None = None,
                 decode: Callable | None = None, stage_timeouts: Mapping[str, float] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if hearing is None:
            from .hearing import HearingPipeline
            hearing = HearingPipeline()
        if sight is None:
            from .sight import SightPipeline
            sight = SightPipeline()
        if validate is None or decode is None:
            from . import media as _media
            validate = validate or _media.validate_media
            decode = decode or _media.decode_media
        self.hearing, self.sight = hearing, sight
        self.gpu_lease = gpu_lease or GpuLease()
        self.scheduler = scheduler or StageScheduler()
        self.validate, self.decode = validate, decode
        self.clock = clock
        self.stage_timeouts = {**DEFAULT_STAGE_TIMEOUTS, **dict(stage_timeouts or {})}

    def run(self, media: MediaInput | None, text: str, workdir: Path) -> PerceptionResult:
        pipeline_started = self.clock()
        if media is None:
            return PerceptionResult(SensoryEvidence(), (), {}, ())
        root = Path(workdir)
        degraded: list[str] = []
        timings: dict[str, float] = {}
        try:
            receipt = self.validate(media)
        except ValueError as exc:
            return PerceptionResult(SensoryEvidence(), (f"media_invalid:{exc}",), {}, ())
        t0 = self.clock()
        try:
            decoded: DecodedMedia = self.decode(receipt, root / "decode")
        except ValueError as exc:
            return PerceptionResult(SensoryEvidence(media=(receipt.compact(),)), (f"media_decode_failed:{exc}",),
                                    {"decode": round(self.clock() - t0, 4)}, ())
        timings["decode"] = round(self.clock() - t0, 4)
        fence = ArtifactFence(root / "perception")

        def recorded(name, fn):
            def run(token, stage_fence):
                value = fn(token, stage_fence.root / "work")
                token.check()
                stage_fence.write_json(f"{name}.json", {"stage": name, "result": _compact(value)})
                return value
            return run

        results = {}

        def run_batch(stages):
            if not stages:
                return
            remaining = max(0.0, self.scheduler.deadline_s - (self.clock() - pipeline_started))
            results.update(self.scheduler.run(stages, fence, deadline_s=remaining))

        first_stages = []
        if decoded.audio_path is not None:
            first_stages.append(Stage("hearing_cpu", recorded(
                "hearing_cpu", lambda tok, stage_root: self.hearing.observe_cpu(decoded, stage_root / "hearing")),
                self.stage_timeouts["hearing_cpu"]))
            first_stages.append(Stage("hearing_asr", recorded(
                "hearing_asr", lambda tok, stage_root: self.hearing.observe_asr(decoded)),
                self.stage_timeouts["hearing_asr"]))
        staged_sight = decoded.frames and all(
            hasattr(self.sight, name) for name in ("semantic", "depth", "attention", "events")
        )
        selected_indices = ()
        is_blank = lambda _rgb: False
        if staged_sight:
            try:
                from .sight import _is_blank, _select_indices
                scores = self.sight.events.scores(decoded.frames)
                selected_indices = _select_indices(decoded.frames, scores)
                is_blank = _is_blank
            except Exception:
                degraded.append("sight_selection_failed")
                staged_sight = False

        def visual_adapter_stage(name, adapter, *, timestamp=False):
            def observe(tok, _stage_root):
                values = []
                with self.gpu_lease.acquire(name, timeout_s=GPU_LEASE_WAIT_S):
                    for index in selected_indices:
                        tok.check()
                        frame = decoded.frames[index]
                        if is_blank(frame.rgb):
                            continue
                        value = adapter.observe(frame.rgb, frame.timestamp_s) if timestamp else adapter.observe(frame.rgb)
                        values.append((index, value))
                return tuple(values)
            return observe

        if staged_sight:
            semantic_name = "sight_semantic"
            semantic_timeout = self.stage_timeouts[
                "sight_video_semantic" if decoded.kind == "video" else "sight_still_semantic"
            ]
            first_stages.append(Stage(
                semantic_name,
                recorded(semantic_name, visual_adapter_stage(semantic_name, self.sight.semantic, timestamp=True)),
                semantic_timeout,
            ))
        elif decoded.frames and "sight_selection_failed" not in degraded:
            def see(tok, stage_root):
                with self.gpu_lease.acquire("sight", timeout_s=GPU_LEASE_WAIT_S):
                    tok.check()
                    return self.sight.observe(decoded, stage_root / "sight")
            semantic_timeout = self.stage_timeouts[
                "sight_video_semantic" if decoded.kind == "video" else "sight_still_semantic"
            ]
            first_stages.append(Stage("sight", recorded("sight", see), semantic_timeout))
        run_batch(first_stages)

        if staged_sight:
            for name, adapter, timeout_key in (
                ("sight_depth", self.sight.depth, "sight_depth"),
                ("sight_attention", self.sight.attention, "sight_attention"),
            ):
                run_batch([Stage(
                    name, recorded(name, visual_adapter_stage(name, adapter)), self.stage_timeouts[timeout_key],
                )])

            def replay_for(name, adapter):
                result = results.get(name)
                values = {}
                if result is not None and result.status == "ok":
                    values = {id(decoded.frames[index].rgb): value for index, value in result.value}
                return _ReplayAdapter(values, getattr(adapter, "provenance", {}))

            def fuse_sight(tok, stage_root):
                from .sight import SightPipeline
                tok.check()
                staged = SightPipeline(
                    semantic=replay_for("sight_semantic", self.sight.semantic),
                    depth=replay_for("sight_depth", self.sight.depth),
                    attention=replay_for("sight_attention", self.sight.attention),
                    events=self.sight.events,
                )
                return staged.observe(decoded, stage_root / "sight")

            run_batch([Stage(
                "sight_fusion", recorded("sight_fusion", fuse_sight), self.stage_timeouts["sight_fusion"],
            )])

        for name, res in results.items():
            timings[name] = res.seconds if res.seconds is not None else 0.0
            if res.status == "timeout":
                degraded.append(f"{name}_timeout")
            elif res.status == "failed":
                degraded.append(f"{name}_gpu_busy" if res.error == GpuLeaseTimeout.__name__ else f"{name}_failed")

        transcript, acoustic, visual = "", None, ()
        cpu = results.get("hearing_cpu")
        asr = results.get("hearing_asr")
        if cpu is not None and cpu.status == "ok":
            asr_value = asr.value if asr is not None and asr.status == "ok" else AsrAnalysis(
                "", (), {"status": asr.status if asr else "absent"}, None, None)
            observation = self.hearing.fuse(cpu.value, asr_value)
            transcript, acoustic = observation.transcript, observation.to_compact()
            for item in (observation.provenance or {}).get("degraded", ()):
                if item not in degraded:
                    degraded.append(item)
        sight = results.get("sight_fusion") or results.get("sight")
        if sight is not None and sight.status == "ok":
            visual = (sight.value.to_compact(),)
            for item in getattr(sight.value, "uncertainty", ()):
                if isinstance(item, str) and (
                    item.endswith("_unavailable") or item.endswith("_timeout")
                ):
                    degraded.append(item)
        evidence = SensoryEvidence(transcript=transcript, acoustic=acoustic, visual=visual, media=(receipt.compact(),))
        return PerceptionResult(evidence, tuple(dict.fromkeys(degraded)), timings, fence.committed)
