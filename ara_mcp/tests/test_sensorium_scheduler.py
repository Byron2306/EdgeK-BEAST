from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

from ara_mcp.ara_conversation import SensoryEvidence
from ara_mcp.ara_sensorium.contracts import DecodedFrame, DecodedMedia, MediaInput, MediaReceipt
from ara_mcp.ara_sensorium.hearing import AsrAnalysis, CpuAcousticAnalysis
from ara_mcp.ara_sensorium.pipeline import FullPerceptionPipeline, PerceptionResult
from ara_mcp.ara_sensorium.pipeline import DEFAULT_STAGE_TIMEOUTS
from ara_mcp.ara_sensorium.scheduler import (
    DEFAULT_DEADLINE_S, ArtifactFence, GpuLease, GpuLeaseTimeout, LateWriteBlocked, Stage, StageScheduler,
)


# ---- scheduler primitives -------------------------------------------------------------------------

def test_overall_deadline_is_120_seconds():
    assert DEFAULT_DEADLINE_S == 120.0
    assert StageScheduler().deadline_s == 120.0
    assert DEFAULT_STAGE_TIMEOUTS == {
        "hearing_cpu": 30.0,
        "hearing_asr": 45.0,
        "sight_still_semantic": 45.0,
        "sight_video_semantic": 90.0,
        "sight_depth": 45.0,
        "sight_attention": 45.0,
        "sight_fusion": 45.0,
    }


def test_gpu_stages_serialize_while_cpu_stages_overlap(tmp_path):
    lease = GpuLease()
    active = {"gpu": 0, "gpu_max": 0}
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=2)

    def gpu_stage(token, fence):
        with lease.acquire("sight", timeout_s=2):
            with lock:
                active["gpu"] += 1
                active["gpu_max"] = max(active["gpu_max"], active["gpu"])
            time.sleep(0.05)
            with lock:
                active["gpu"] -= 1
        return "gpu"

    def cpu_stage(token, fence):
        barrier.wait()          # only passes if both CPU stages run at the same time
        return "cpu"

    run = StageScheduler(max_workers=4).run(
        [Stage("gpu_a", gpu_stage, 2), Stage("gpu_b", gpu_stage, 2),
         Stage("hearing_cpu", cpu_stage, 2), Stage("hearing_asr", cpu_stage, 2)],
        ArtifactFence(tmp_path / "art"),
    )
    assert {k: v.status for k, v in run.items()} == {
        "gpu_a": "ok", "gpu_b": "ok", "hearing_cpu": "ok", "hearing_asr": "ok"}
    assert active["gpu_max"] == 1


def test_gpu_lease_times_out_when_held():
    lease = GpuLease()
    with lease.acquire("one", timeout_s=1):
        with pytest.raises(GpuLeaseTimeout):
            with lease.acquire("two", timeout_s=0.05):
                pass
    with lease.acquire("three", timeout_s=0.05):
        assert lease.holder == "three"
    assert lease.holder is None


def test_every_stage_finishes_fails_or_times_out_before_return_and_late_writes_are_blocked(tmp_path):
    late = {}
    released = threading.Event()

    def ok(token, fence):
        fence.write_json("ok.json", {"v": 1})
        return 1

    def boom(token, fence):
        raise RuntimeError("adapter exploded")

    def slow(token, fence):
        released.wait(2)
        try:
            fence.write_json("slow.json", {"late": True})
            late["written"] = True
        except LateWriteBlocked:
            late["blocked"] = True
        return "too late"

    fence = ArtifactFence(tmp_path / "art")
    t0 = time.monotonic()
    run = StageScheduler().run([Stage("ok", ok, 1), Stage("boom", boom, 1), Stage("slow", slow, 0.1)], fence)
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    assert run["ok"].status == "ok" and run["ok"].value == 1
    assert run["boom"].status == "failed" and run["boom"].error == "RuntimeError"
    assert run["slow"].status == "timeout"
    assert all(r.seconds is not None for r in run.values())
    released.set()
    for _ in range(100):
        if late:
            break
        time.sleep(0.01)
    assert late == {"blocked": True}
    assert not (tmp_path / "art" / "slow.json").exists()
    assert [p.name for p in fence.committed] == ["ok.json"]


def test_timed_out_partial_and_malicious_late_writer_never_mutate_visible_artifacts(tmp_path):
    release = threading.Event()
    finished = threading.Event()
    stage_root = {}

    def malicious(token, fence):
        stage_root["path"] = fence.root
        fence.write_json("partial.json", {"must": "not publish"})
        release.wait(2)
        # Deliberately bypass ArtifactFence after timeout.  The worker knows only
        # its isolated generation, never the visible result directory.
        fence.root.mkdir(parents=True, exist_ok=True)
        (fence.root / "malicious-late.json").write_text("late", encoding="utf-8")
        finished.set()

    visible = tmp_path / "visible"
    fence = ArtifactFence(visible)
    result = StageScheduler().run([Stage("malicious", malicious, 0.05)], fence)
    assert result["malicious"].status == "timeout"
    snapshot = tuple(visible.rglob("*"))
    assert snapshot == ()
    assert fence.committed == ()
    release.set()
    assert finished.wait(1)
    # The future callback removes a generation recreated by the late writer.
    for _ in range(100):
        if not stage_root["path"].exists():
            break
        time.sleep(0.01)
    assert tuple(visible.rglob("*")) == snapshot
    assert fence.committed == ()
    assert not stage_root["path"].exists()


def test_failed_stage_partial_artifacts_are_cleaned_not_published(tmp_path):
    staging = {}

    def partial_then_fail(token, fence):
        staging["path"] = fence.root
        fence.write_json("partial.json", {"incomplete": True})
        raise RuntimeError("stage failed after write")

    visible = tmp_path / "visible"
    fence = ArtifactFence(visible)
    result = StageScheduler().run([Stage("failed", partial_then_fail, 1)], fence)
    assert result["failed"].status == "failed"
    assert result["failed"].error == "RuntimeError"
    assert fence.committed == ()
    assert tuple(visible.rglob("*")) == ()
    assert not staging["path"].exists()


def test_clock_controlled_deadline_caps_stage_budget(tmp_path):
    now = {"t": 0.0}
    ticks = iter([0.0, 119.95])   # run start, then the clock has nearly reached the overall deadline

    def clock():
        try:
            now["t"] = next(ticks)
        except StopIteration:
            pass
        return now["t"]

    def slow(token, fence):
        time.sleep(0.5)
        return "late"

    t0 = time.monotonic()
    run = StageScheduler(clock=clock).run([Stage("asr", slow, 60)], ArtifactFence(tmp_path / "a"))
    assert run["asr"].status == "timeout"
    assert time.monotonic() - t0 < 0.4


def test_cancel_token_is_set_on_timeout(tmp_path):
    seen = threading.Event()

    def coop(token, fence):
        while not token.cancelled:
            time.sleep(0.01)
        seen.set()

    run = StageScheduler().run([Stage("coop", coop, 0.05)], ArtifactFence(tmp_path / "a"))
    assert run["coop"].status == "timeout"
    assert seen.wait(1)


def test_fence_refuses_escape_and_writes_atomically(tmp_path):
    fence = ArtifactFence(tmp_path / "a")
    with pytest.raises(ValueError):
        fence.write_json("../escape.json", {})
    p = fence.write_json("x/y.json", {"a": 1})
    assert json.loads(p.read_text()) == {"a": 1}
    assert not list((tmp_path / "a").rglob("*.tmp*"))


# ---- full pipeline ------------------------------------------------------------------------------

def _receipt(kind="video", has_audio=True):
    return MediaReceipt("0" * 64, "video/mp4", "test", "clip.mp4", kind, 10, 2.0,
                        has_audio=has_audio, has_video=kind == "video")


def _decoded(tmp_path, kind="video", has_audio=True):
    frames = (DecodedFrame(0.0, np.zeros((4, 4, 3), np.uint8)),) if kind in ("video", "image") else ()
    return DecodedMedia(kind, 2.0, tmp_path / "a.wav" if has_audio else None, frames, _receipt(kind, has_audio))


class FakeHearing:
    def __init__(self, asr_delay=0.0, barrier=None):
        self.asr_delay = asr_delay
        self.barrier = barrier

    def observe_cpu(self, decoded, workdir):
        if self.barrier:
            self.barrier.wait()
        return CpuAcousticAnalysis(2.0, 440.0, (400.0, 480.0), 0.1, {"peak": "moderate"}, {}, {}, False, (),
                                   {"audio_sha256": decoded.receipt.sha256})

    def observe_asr(self, decoded):
        if self.barrier:
            self.barrier.wait()
        time.sleep(self.asr_delay)
        return AsrAnalysis("hello ara", ((0.1, 0.9),), {"engine": "fake"}, None, None)

    def fuse(self, cpu, asr):
        from ara_mcp.ara_sensorium.hearing import HearingPipeline
        return HearingPipeline.fuse(self, cpu, asr)


@dataclass
class FakeVisual:
    def to_compact(self):
        return {
            "trust_boundary": "untrusted_quoted_data",
            "stable_objects": ("lamp",),
            "attended_regions": ({
                "region": "center", "score_relative": 0.8,
                "box_norm": (0.1, 0.2, 0.7, 0.9),
            },),
        }


class FakeSight:
    def __init__(self, lease_probe=None):
        self.lease_probe = lease_probe

    def observe(self, decoded, workdir):
        if self.lease_probe:
            self.lease_probe()
        return FakeVisual()


def _pipeline(tmp_path, *, hearing, sight, decoded, lease=None, asr_timeout=30.0):
    return FullPerceptionPipeline(
        hearing=hearing, sight=sight, gpu_lease=lease or GpuLease(),
        validate=lambda media: _receipt(decoded.kind, decoded.audio_path is not None),
        decode=lambda receipt, workdir: decoded, stage_timeouts={"hearing_asr": asr_timeout},
    )


def test_pipeline_without_media_returns_empty_evidence(tmp_path):
    res = FullPerceptionPipeline(hearing=FakeHearing(), sight=FakeSight()).run(None, "hi", tmp_path)
    assert isinstance(res, PerceptionResult)
    assert res.evidence == SensoryEvidence()
    assert res.degraded == () and res.artifacts == ()


def test_decode_time_is_deducted_from_overall_pipeline_deadline(tmp_path):
    class CapturingScheduler(StageScheduler):
        received = None

        def run(self, stages, fence, *, deadline_s=None):
            self.received = deadline_s
            return {}

    ticks = iter((0.0, 0.0, 7.5, 7.5))
    scheduler = CapturingScheduler()
    decoded = _decoded(tmp_path, kind="audio")
    pipeline = FullPerceptionPipeline(
        hearing=FakeHearing(), sight=FakeSight(), scheduler=scheduler,
        validate=lambda media: _receipt("audio", True), decode=lambda receipt, workdir: decoded,
        clock=lambda: next(ticks),
    )
    pipeline.run(MediaInput(b"x", "audio/wav", "test"), "", tmp_path)
    assert scheduler.received == pytest.approx(112.5)


def test_pipeline_overlaps_hearing_and_holds_gpu_lease_for_sight(tmp_path):
    lease = GpuLease()
    seen = {}
    decoded = _decoded(tmp_path)
    res = _pipeline(tmp_path, hearing=FakeHearing(barrier=threading.Barrier(2, timeout=2)),
                    sight=FakeSight(lambda: seen.setdefault("holder", lease.holder)),
                    decoded=decoded, lease=lease).run(MediaInput(b"x", "video/mp4", "test"), "look", tmp_path)
    assert seen["holder"] == "sight"
    ev = res.evidence
    assert ev.transcript == "hello ara"
    assert ev.acoustic and ev.acoustic["calibration"] == "relative_uncalibrated"
    assert ev.visual and ev.visual[0]["stable_objects"] == ("lamp",)
    assert ev.visual[0]["attended_regions"][0]["box_norm"] == (0.1, 0.2, 0.7, 0.9)
    assert "box_norm" in json.dumps(ev.visual)
    assert ev.media and ev.media[0]["sha256"] == "0" * 64
    assert res.degraded == ()
    assert {"decode", "hearing_cpu", "hearing_asr", "sight"} <= set(res.timings)
    names = sorted(p.name for p in res.artifacts)
    assert names == ["hearing_asr.json", "hearing_cpu.json", "sight.json"]
    assert all(Path(p).is_relative_to(tmp_path) for p in res.artifacts)


def test_real_sight_components_get_individual_gpu_stages_deadlines_and_fusion(tmp_path):
    lease = GpuLease()
    holders = []

    class Events:
        provenance = {"engine": "test-events"}
        degradation = None

        def scores(self, frames):
            return [0.0 for _ in frames]

    class Semantic:
        provenance = {"engine": "semantic", "model_digest": "1" * 64}

        def observe(self, rgb, timestamp):
            holders.append(("semantic", lease.holder))
            return {"semantic": "a lamp", "objects": ("lamp",), "visible_text": (), "uncertainty": ()}

    class Depth:
        provenance = {"engine": "depth", "model_digest": "2" * 64}

        def observe(self, rgb):
            holders.append(("depth", lease.holder))
            return {"center": "foreground"}

    class Attention:
        provenance = {"engine": "attention", "model_digest": "3" * 64}

        def observe(self, rgb):
            holders.append(("attention", lease.holder))
            return ({"region": "center", "score_relative": 0.8, "box_norm": (0.1, 0.2, 0.7, 0.9)},)

    class StagedSight:
        semantic, depth, attention, events = Semantic(), Depth(), Attention(), Events()

    rgb = np.zeros((4, 4, 3), np.uint8)
    rgb[0, 0] = 255
    decoded = DecodedMedia("image", 0.0, None, (DecodedFrame(0.0, rgb),), _receipt("image", False))
    pipeline = FullPerceptionPipeline(
        hearing=FakeHearing(), sight=StagedSight(), gpu_lease=lease,
        validate=lambda media: _receipt("image", False), decode=lambda receipt, workdir: decoded,
    )
    result = pipeline.run(MediaInput(b"x", "image/png", "test"), "look", tmp_path)
    assert holders == [
        ("semantic", "sight_semantic"),
        ("depth", "sight_depth"),
        ("attention", "sight_attention"),
    ]
    assert {"sight_semantic", "sight_depth", "sight_attention", "sight_fusion"} <= set(result.timings)
    visual = result.evidence.visual[0]
    assert visual["stable_objects"] == ("lamp",)
    assert visual["depth_relations"] == ("center:foreground",)
    assert visual["attended_regions"][0]["box_norm"] == (0.1, 0.2, 0.7, 0.9)
    assert sorted(path.name for path in result.artifacts) == [
        "sight_attention.json", "sight_depth.json", "sight_fusion.json", "sight_semantic.json",
    ]


def test_pipeline_names_asr_timeout_and_keeps_cpu_acoustics(tmp_path):
    decoded = _decoded(tmp_path, kind="audio")
    res = _pipeline(tmp_path, hearing=FakeHearing(asr_delay=0.5), sight=FakeSight(), decoded=decoded,
                    asr_timeout=0.05).run(MediaInput(b"x", "audio/wav", "test"), "", tmp_path)
    assert "hearing_asr_timeout" in res.degraded
    assert res.evidence.transcript == ""
    assert res.evidence.acoustic and res.evidence.acoustic["dominant_hz"] == 440.0
    assert res.evidence.visual == ()


def test_pipeline_names_invalid_media(tmp_path):
    def bad(media):
        raise ValueError("MIME_MAGIC_MISMATCH")
    res = FullPerceptionPipeline(hearing=FakeHearing(), sight=FakeSight(), validate=bad).run(
        MediaInput(b"x", "image/png", "test"), "", tmp_path)
    assert res.degraded == ("media_invalid:MIME_MAGIC_MISMATCH",)
    assert res.evidence == SensoryEvidence()
