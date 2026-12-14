"""Full Perception under one hard, cumulative process deadline."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from ara_mcp.ara_conversation import SensoryEvidence
from .contracts import DecodedMedia, MediaInput, MediaReceipt
from .hearing import AsrAnalysis
from .scheduler import ArtifactFence, GpuLease, Stage, StageResult, StageScheduler

DEFAULT_STAGE_TIMEOUTS = {
    "hearing_cpu": 30.0, "hearing_asr": 45.0, "sight_still_semantic": 45.0,
    "sight_video_semantic": 90.0, "sight_depth": 45.0, "sight_attention": 45.0, "sight_fusion": 45.0,
}

@dataclass(frozen=True)
class PerceptionResult:
    evidence: SensoryEvidence
    degraded: tuple[str, ...]
    timings: Mapping[str, float]
    artifacts: tuple[Path, ...]
    _fence: ArtifactFence | None = field(default=None, repr=False, compare=False)

@dataclass(frozen=True)
class _DecodedDescriptor:
    kind: str
    duration_s: float
    audio: str | None
    frames: tuple[tuple[float, str], ...]

@dataclass(frozen=True)
class _DecodedSource:
    descriptor: _DecodedDescriptor
    root: Path
    receipt: Any
    def load(self) -> DecodedMedia:
        import numpy as np
        from PIL import Image
        from .contracts import DecodedFrame
        audio = self.root / self.descriptor.audio if self.descriptor.audio else None
        frames = []
        for timestamp, relative in self.descriptor.frames:
            with Image.open(self.root / relative) as image:
                image.load(); rgb = np.ascontiguousarray(np.asarray(image.convert("RGB"), dtype=np.uint8))
            frames.append(DecodedFrame(timestamp, rgb))
        return DecodedMedia(self.descriptor.kind, self.descriptor.duration_s, audio, tuple(frames), self.receipt)

def _compact(value: Any) -> Any:
    if hasattr(value, "to_compact"): return value.to_compact()
    if is_dataclass(value): return asdict(value)
    return value

@dataclass(frozen=True)
class _Validate:
    validate: Callable; media: MediaInput
    def __call__(self, token, fence):
        value = self.validate(self.media)
        fence.write_json("validation.json", value.compact())
        return dict(value.compact())

@dataclass(frozen=True)
class _Decode:
    decode: Callable; receipt: Any
    def __call__(self, token, fence):
        from PIL import Image
        value = self.decode(self.receipt, fence.root / "work")
        audio = None
        if value.audio_path is not None:
            try: audio = Path(value.audio_path).relative_to(fence.root).as_posix()
            except ValueError: raise ValueError("DECODE_ARTIFACT_PATH") from None
        frames = []
        for index, frame in enumerate(value.frames):
            relative = f"work/frame-{index:02d}.png"
            target = fence.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            Image.fromarray(frame.rgb, "RGB").save(target, format="PNG", optimize=True)
            frames.append((frame.timestamp_s, relative))
        fence.register_tree("work")
        fence.write_json("decode.json", {"kind": value.kind, "duration_s": value.duration_s,
                                          "frame_count": len(value.frames), "has_audio": value.audio_path is not None})
        return _DecodedDescriptor(value.kind, value.duration_s, audio, tuple(frames))

@dataclass(frozen=True)
class _HearingCpu:
    hearing: Any; decoded: _DecodedSource
    def __call__(self, token, fence):
        value = self.hearing.observe_cpu(self.decoded.load(), fence.root / "work" / "hearing")
        fence.register_tree("work"); fence.write_json("hearing_cpu.json", _compact(value)); return value

@dataclass(frozen=True)
class _HearingAsr:
    hearing: Any; decoded: _DecodedSource
    def __call__(self, token, fence):
        loaded = self.decoded.load()
        contained = getattr(self.hearing, "observe_asr_contained", None)
        value = contained(loaded) if contained is not None else self.hearing.observe_asr(loaded)
        fence.write_json("hearing_asr.json", _compact(value)); return value

@dataclass(frozen=True)
class _AdapterRef:
    kind: str; value: Any
    @classmethod
    def make(cls, adapter):
        from .sight import QwenSemanticAdapter
        if isinstance(adapter, QwenSemanticAdapter):
            return cls("qwen", (adapter.endpoint, adapter.model, adapter.model_digest, adapter.timeout_s))
        return cls("direct", adapter)
    def resolve(self):
        if self.kind == "qwen":
            from .sight import QwenSemanticAdapter
            return QwenSemanticAdapter(*self.value[:3], timeout_s=self.value[3])
        return self.value

@dataclass(frozen=True)
class _Select:
    events: Any; decoded: _DecodedSource
    def __call__(self, token, fence):
        from .sight import _select_indices
        decoded = self.decoded.load()
        value = _select_indices(decoded.frames, self.events.scores(decoded.frames))
        fence.write_json("sight_selection.json", {"indices": value}); return value

@dataclass(frozen=True)
class _VisualAdapter:
    name: str; adapter: _AdapterRef; decoded: _DecodedSource; indices: tuple[int, ...]; timestamp: bool = False
    def __call__(self, token, fence):
        from .sight import _is_blank
        adapter = self.adapter.resolve(); values = []; decoded = self.decoded.load()
        for index in self.indices:
            frame = decoded.frames[index]
            if _is_blank(frame.rgb): continue
            value = adapter.observe(frame.rgb, frame.timestamp_s) if self.timestamp else adapter.observe(frame.rgb)
            values.append((index, value))
        result = tuple(values); fence.write_json(f"{self.name}.json", _compact(result)); return result

class _ReplayAdapter:
    def __init__(self, values, provenance): self.values, self.provenance = values, dict(provenance)
    def observe(self, rgb, *_args):
        if id(rgb) not in self.values: raise RuntimeError("STAGED_VISUAL_ADAPTER_UNAVAILABLE")
        return self.values[id(rgb)]

@dataclass(frozen=True)
class _FuseSight:
    decoded: _DecodedSource; semantic: tuple; depth: tuple; attention: tuple
    events: Any; provenance: Mapping[str, Mapping[str, object]]
    def __call__(self, token, fence):
        from .sight import SightPipeline
        decoded = self.decoded.load()
        def replay(values, key):
            return _ReplayAdapter({id(decoded.frames[index].rgb): value for index, value in values}, self.provenance[key])
        pipeline = SightPipeline(semantic=replay(self.semantic, "semantic"), depth=replay(self.depth, "depth"),
                                attention=replay(self.attention, "attention"), events=self.events)
        value = pipeline.observe(decoded, fence.root / "work" / "sight")
        fence.register_tree("work"); fence.write_json("sight_fusion.json", value.to_compact()); return value

class FullPerceptionPipeline:
    def __init__(self, *, hearing=None, sight=None, gpu_lease=None, scheduler=None, validate=None, decode=None,
                 stage_timeouts=None, clock: Callable[[], float] = time.monotonic) -> None:
        if hearing is None:
            from .hearing import HearingPipeline
            hearing = HearingPipeline()
        if sight is None:
            from .sight import SightPipeline
            sight = SightPipeline()
        if validate is None or decode is None:
            from . import media as media_module
            validate, decode = validate or media_module.validate_media, decode or media_module.decode_media
        self.hearing, self.sight, self.validate, self.decode = hearing, sight, validate, decode
        self.gpu_lease, self.scheduler, self.clock = gpu_lease or GpuLease(), scheduler or StageScheduler(), clock
        self.stage_timeouts = {**DEFAULT_STAGE_TIMEOUTS, **dict(stage_timeouts or {})}

    def run(self, media: MediaInput | None, text: str, workdir: Path) -> PerceptionResult:
        if media is None: return PerceptionResult(SensoryEvidence(), (), {}, ())
        started = self.clock(); fence = ArtifactFence(Path(workdir) / "perception")
        timings: dict[str, float] = {}; degraded: list[str] = []
        def remaining(): return max(0., self.scheduler.deadline_s - (self.clock() - started))
        def batch(stages):
            if remaining() <= 0:
                return {stage.name: StageResult(stage.name, "timeout", error="OVERALL_TIMEOUT", seconds=0.) for stage in stages}
            values = self.scheduler.run(stages, fence, deadline_s=remaining(), gpu_lease=self.gpu_lease)
            timings.update({name: result.seconds or 0. for name, result in values.items()}); return values

        validation = batch([Stage("media_validation", _Validate(self.validate, media), remaining())])["media_validation"]
        if validation.status != "ok":
            label = f"media_invalid:{validation.detail}" if validation.status == "failed" and validation.error == "ValueError" else (
                "media_validation_timeout" if validation.status == "timeout" else "media_validation_failed")
            labels = (label, "perception_overall_timeout") if validation.error == "OVERALL_TIMEOUT" else (label,)
            return PerceptionResult(SensoryEvidence(), labels, timings, fence.committed, _fence=fence)
        receipt = MediaReceipt(**validation.value, _data=media.data)
        decode_result = batch([Stage("media_decode", _Decode(self.decode, receipt), remaining())])["media_decode"]
        if decode_result.status != "ok":
            label = "media_decode_timeout" if decode_result.status == "timeout" else f"media_decode_failed:{decode_result.detail or decode_result.error}"
            labels = (label, "perception_overall_timeout") if decode_result.error == "OVERALL_TIMEOUT" else (label,)
            return PerceptionResult(SensoryEvidence(media=(receipt.compact(),)), labels, timings, fence.committed, _fence=fence)
        descriptor = decode_result.value
        decoded = _DecodedSource(descriptor, fence.root / "media_decode", receipt)

        stages = []
        if descriptor.audio is not None:
            stages += [Stage("hearing_cpu", _HearingCpu(self.hearing, decoded), self.stage_timeouts["hearing_cpu"]),
                       Stage("hearing_asr", _HearingAsr(self.hearing, decoded), self.stage_timeouts["hearing_asr"])]
        staged_sight = bool(descriptor.frames) and all(hasattr(self.sight, item) for item in ("semantic", "depth", "attention", "events"))
        if staged_sight:
            stages.append(Stage("sight_selection", _Select(self.sight.events, decoded), self.stage_timeouts["sight_attention"]))
        results = batch(stages)
        if staged_sight and results["sight_selection"].status == "ok":
            indices = results["sight_selection"].value
            semantic_timeout = self.stage_timeouts["sight_video_semantic" if descriptor.kind == "video" else "sight_still_semantic"]
            visual = batch([
                Stage("sight_semantic", _VisualAdapter("sight_semantic", _AdapterRef.make(self.sight.semantic), decoded, indices, True), semantic_timeout, True),
                Stage("sight_depth", _VisualAdapter("sight_depth", _AdapterRef.make(self.sight.depth), decoded, indices), self.stage_timeouts["sight_depth"], True),
                Stage("sight_attention", _VisualAdapter("sight_attention", _AdapterRef.make(self.sight.attention), decoded, indices), self.stage_timeouts["sight_attention"], True),
            ])
            results.update(visual)
            provenance = {key: getattr(getattr(self.sight, key), "provenance", {}) for key in ("semantic", "depth", "attention")}
            successful = lambda name: results[name].value if results[name].status == "ok" else ()
            fusion = batch([Stage("sight_fusion", _FuseSight(decoded, successful("sight_semantic"), successful("sight_depth"),
                                successful("sight_attention"), self.sight.events, provenance), self.stage_timeouts["sight_fusion"])])
            results.update(fusion)
        elif staged_sight:
            degraded.append("sight_selection_failed" if results["sight_selection"].status == "failed" else "sight_selection_timeout")

        for name, result in results.items():
            if result.status == "timeout": degraded.append(f"{name}_timeout")
            elif result.status == "failed": degraded.append(f"{name}_failed")
            if result.error == "OVERALL_TIMEOUT": degraded.append("perception_overall_timeout")
        transcript, acoustic, visual_evidence = "", None, ()
        cpu, asr = results.get("hearing_cpu"), results.get("hearing_asr")
        if cpu and cpu.status == "ok":
            asr_value = asr.value if asr and asr.status == "ok" else AsrAnalysis("", (), {"status": asr.status if asr else "absent"}, None, None)
            observation = self.hearing.fuse(cpu.value, asr_value); transcript, acoustic = observation.transcript, observation.to_compact()
            degraded.extend(item for item in (observation.provenance or {}).get("degraded", ()) if item not in degraded)
        sight_result = results.get("sight_fusion")
        if sight_result and sight_result.status == "ok": visual_evidence = (sight_result.value.to_compact(),)
        evidence = SensoryEvidence(transcript=transcript, acoustic=acoustic, visual=visual_evidence, media=(receipt.compact(),))
        return PerceptionResult(evidence, tuple(dict.fromkeys(degraded)), timings, fence.committed, _fence=fence)
