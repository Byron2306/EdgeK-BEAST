from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ara_mcp.ara_conversation import SensoryEvidence
from ara_mcp.ara_sensorium.contracts import DecodedFrame, DecodedMedia, MediaInput, MediaReceipt
from ara_mcp.ara_sensorium.hearing import AsrAnalysis, CpuAcousticAnalysis
from ara_mcp.ara_sensorium.pipeline import DEFAULT_STAGE_TIMEOUTS, FullPerceptionPipeline, PerceptionResult
from ara_mcp.ara_sensorium.scheduler import DEFAULT_DEADLINE_S, GpuLease, StageScheduler


def _receipt(kind="video", has_audio=True):
    mime = {"video": "video/mp4", "image": "image/png", "audio": "audio/wav"}[kind]
    return MediaReceipt("0" * 64, mime, "uploaded", "clip", kind, 10, 2.0,
                        has_audio=has_audio, has_video=kind == "video")


@dataclass(frozen=True)
class FakeValidate:
    kind: str = "video"
    has_audio: bool = True
    delay: float = 0.0
    error: str = ""
    def __call__(self, media):
        time.sleep(self.delay)
        if self.error: raise ValueError(self.error)
        return _receipt(self.kind, self.has_audio)


@dataclass(frozen=True)
class FakeDecode:
    kind: str = "video"
    has_audio: bool = True
    delay: float = 0.0
    def __call__(self, receipt, workdir):
        time.sleep(self.delay)
        root = Path(workdir); root.mkdir(parents=True, exist_ok=True)
        audio = root / "a.wav" if self.has_audio else None
        if audio: audio.write_bytes(b"fake pcm")
        rgb = np.zeros((4, 4, 3), np.uint8); rgb[0, 0] = 255
        frames = (DecodedFrame(0.0, rgb),) if self.kind in {"video", "image"} else ()
        return DecodedMedia(self.kind, 2.0, audio, frames, receipt)


class FakeHearing:
    def __init__(self, asr_delay=0.0): self.asr_delay = asr_delay
    def observe_cpu(self, decoded, workdir):
        time.sleep(0.08)
        return CpuAcousticAnalysis(2.0, 440.0, (400.0, 480.0), 0.1, {"peak": "moderate"}, {}, {}, False, (),
                                   {"audio_sha256": decoded.receipt.sha256})
    def observe_asr(self, decoded):
        time.sleep(self.asr_delay or 0.08)
        return AsrAnalysis("hello ara", ((0.1, 0.9),), {"engine": "fake"}, None, None)
    def fuse(self, cpu, asr):
        from ara_mcp.ara_sensorium.hearing import HearingPipeline
        return HearingPipeline.fuse(self, cpu, asr)


class Events:
    provenance = {"engine": "test-events"}; degradation = None
    def scores(self, frames): return [0.0 for _ in frames]
class Semantic:
    provenance = {"engine": "semantic", "model_digest": "1" * 64}
    def observe(self, rgb, timestamp):
        return {"semantic": "a lamp", "objects": ("lamp",), "visible_text": (), "uncertainty": ()}
class Depth:
    provenance = {"engine": "depth", "model_digest": "2" * 64}
    def observe(self, rgb): return {"center": "foreground"}
class Attention:
    provenance = {"engine": "attention", "model_digest": "3" * 64}
    def observe(self, rgb):
        return ({"region": "center", "score_relative": 0.8, "box_norm": (0.1, 0.2, 0.7, 0.9)},)
class FakeSight:
    semantic, depth, attention, events = Semantic(), Depth(), Attention(), Events()


def _pipeline(tmp_path, *, kind="video", has_audio=True, scheduler=None, asr_timeout=45.0,
              validation_delay=0.0, decode_delay=0.0, validation_error=""):
    return FullPerceptionPipeline(
        hearing=FakeHearing(asr_delay=0.3 if asr_timeout < 0.3 else 0.08), sight=FakeSight(),
        scheduler=scheduler, validate=FakeValidate(kind, has_audio, validation_delay, validation_error),
        decode=FakeDecode(kind, has_audio, decode_delay), stage_timeouts={"hearing_asr": asr_timeout},
    )


def test_deadline_defaults_are_pinned():
    assert DEFAULT_DEADLINE_S == 120.0
    assert DEFAULT_STAGE_TIMEOUTS == {
        "hearing_cpu": 30.0, "hearing_asr": 45.0, "sight_still_semantic": 45.0,
        "sight_video_semantic": 90.0, "sight_depth": 45.0, "sight_attention": 45.0, "sight_fusion": 45.0,
    }


def test_pipeline_without_media_returns_empty_evidence(tmp_path):
    result = FullPerceptionPipeline(hearing=FakeHearing(), sight=FakeSight()).run(None, "hi", tmp_path)
    assert isinstance(result, PerceptionResult)
    assert result.evidence == SensoryEvidence()
    assert result.artifacts == ()


def test_validation_is_hard_bounded_by_overall_deadline(tmp_path):
    started = time.monotonic()
    result = _pipeline(tmp_path, scheduler=StageScheduler(deadline_s=0.15), validation_delay=2).run(
        MediaInput(b"x", "video/mp4", "uploaded"), "", tmp_path)
    assert time.monotonic() - started < 0.8
    assert result.degraded == ("media_validation_timeout", "perception_overall_timeout")


def test_decode_is_hard_bounded_by_remaining_overall_deadline(tmp_path):
    started = time.monotonic()
    result = _pipeline(tmp_path, scheduler=StageScheduler(deadline_s=0.35), decode_delay=2).run(
        MediaInput(b"x", "video/mp4", "uploaded"), "", tmp_path)
    assert time.monotonic() - started < 0.9
    assert result.degraded == ("media_decode_timeout", "perception_overall_timeout")


def test_pipeline_names_invalid_media(tmp_path):
    result = _pipeline(tmp_path, validation_error="MIME_MAGIC_MISMATCH").run(
        MediaInput(b"x", "image/png", "uploaded"), "", tmp_path)
    assert result.degraded == ("media_invalid:MIME_MAGIC_MISMATCH",)
    assert result.evidence == SensoryEvidence()


def test_pipeline_fuses_compact_hearing_and_sight_with_normalized_boxes(tmp_path):
    result = _pipeline(tmp_path).run(MediaInput(b"x", "video/mp4", "uploaded"), "look", tmp_path)
    evidence = result.evidence
    assert evidence.transcript == "hello ara"
    assert evidence.acoustic["dominant_hz"] == 440.0
    assert evidence.visual[0]["stable_objects"] == ("lamp",)
    assert evidence.visual[0]["attended_regions"][0]["box_norm"] == (0.1, 0.2, 0.7, 0.9)
    assert "box_norm" in json.dumps(evidence.visual)
    assert evidence.media[0]["sha256"] == "0" * 64
    assert {"media_validation", "media_decode", "hearing_cpu", "hearing_asr", "sight_semantic",
            "sight_depth", "sight_attention", "sight_fusion"} <= set(result.timings)
    assert all(path.is_relative_to(tmp_path) for path in result.artifacts)
    assert all(path.stat().st_mode & 0o222 == 0 for path in result.artifacts)


def test_pipeline_names_asr_timeout_and_keeps_cpu_acoustics(tmp_path):
    result = _pipeline(tmp_path, kind="audio", asr_timeout=0.05).run(
        MediaInput(b"x", "audio/wav", "uploaded"), "", tmp_path)
    assert "hearing_asr_timeout" in result.degraded
    assert result.evidence.transcript == ""
    assert result.evidence.acoustic["dominant_hz"] == 440.0


def test_gpu_lease_is_released_after_all_visual_children_are_reaped(tmp_path):
    lease = GpuLease()
    pipeline = FullPerceptionPipeline(
        hearing=FakeHearing(), sight=FakeSight(), gpu_lease=lease,
        validate=FakeValidate("image", False), decode=FakeDecode("image", False),
    )
    result = pipeline.run(MediaInput(b"x", "image/png", "uploaded"), "", tmp_path)
    assert result.evidence.visual
    assert lease.holder is None
    with lease.acquire("probe", 0.1):
        assert lease.holder == "probe"
