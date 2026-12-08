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

        stages = []
        if decoded.audio_path is not None:
            stages.append(Stage("hearing_cpu", recorded(
                "hearing_cpu", lambda tok, stage_root: self.hearing.observe_cpu(decoded, stage_root / "hearing")),
                self.stage_timeouts["hearing_cpu"]))
            stages.append(Stage("hearing_asr", recorded(
                "hearing_asr", lambda tok, stage_root: self.hearing.observe_asr(decoded)),
                self.stage_timeouts["hearing_asr"]))
        if decoded.frames:
            def see(tok, stage_root):
                with self.gpu_lease.acquire("sight", timeout_s=GPU_LEASE_WAIT_S):
                    tok.check()
                    return self.sight.observe(decoded, stage_root / "sight")
            semantic_timeout = self.stage_timeouts[
                "sight_video_semantic" if decoded.kind == "video" else "sight_still_semantic"
            ]
            stages.append(Stage("sight", recorded("sight", see), semantic_timeout))
        remaining_deadline = max(0.0, self.scheduler.deadline_s - (self.clock() - pipeline_started))
        results = self.scheduler.run(stages, fence, deadline_s=remaining_deadline)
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
        sight = results.get("sight")
        if sight is not None and sight.status == "ok":
            visual = (sight.value.to_compact(),)
            for item in getattr(sight.value, "uncertainty", ()):
                if isinstance(item, str) and (
                    item.endswith("_unavailable") or item.endswith("_timeout")
                ):
                    degraded.append(item)
        evidence = SensoryEvidence(transcript=transcript, acoustic=acoustic, visual=visual, media=(receipt.compact(),))
        return PerceptionResult(evidence, tuple(dict.fromkeys(degraded)), timings, fence.committed)
