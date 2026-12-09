from __future__ import annotations

import os
import signal
import sys
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

from ara_mcp.ara_sensorium import scheduler as scheduling
from ara_mcp.ara_sensorium.contracts import DecodedFrame, DecodedMedia, MediaReceipt
from ara_mcp.ara_sensorium.hearing import HearingPipeline
from ara_mcp.ara_sensorium.pipeline import _Decode


@dataclass(frozen=True)
class OversizedResult:
    def __call__(self, token, fence):
        return b"x" * (512 * 1024)


@dataclass(frozen=True)
class TooManyArtifacts:
    count: int

    def __call__(self, token, fence):
        for index in range(self.count):
            fence.write_bytes(f"items/{index:03d}.bin", b"x")
        return "done"


@dataclass(frozen=True)
class OversizedArtifact:
    size: int

    def __call__(self, token, fence):
        target = fence.root / "oversized.bin"
        with target.open("wb") as handle:
            handle.truncate(self.size)
        fence.register_tree("oversized.bin")
        return "done"


@dataclass(frozen=True)
class SmallArtifact:
    def __call__(self, token, fence):
        fence.write_bytes("small.bin", b"sealed")
        return "done"


@dataclass(frozen=True)
class PublisherProbe:
    operation: str
    delay_s: float
    child_pid: Path | None = None

    def __call__(self, operation):
        if operation != self.operation:
            return
        if self.child_pid is not None and not self.child_pid.exists():
            child = os.fork()
            if child == 0:
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                self.child_pid.write_text(str(os.getpid()), encoding="ascii")
                while True:
                    time.sleep(0.05)
            while not self.child_pid.exists():
                time.sleep(0.005)
        time.sleep(self.delay_s)


@dataclass(frozen=True)
class ArrayDecode:
    def __call__(self, receipt, workdir):
        root = Path(workdir)
        root.mkdir(parents=True, exist_ok=True)
        rgb = np.zeros((32, 32, 3), dtype=np.uint8)
        rgb[0, 0] = 255
        return DecodedMedia("image", 0.0, None, (DecodedFrame(0.0, rgb),), receipt)


@dataclass(frozen=True)
class ResistantTranscriber:
    leader_pid: Path
    child_pid: Path

    def __call__(self, path):
        self.leader_pid.write_text(str(os.getpid()), encoding="ascii")
        child = os.fork()
        if child == 0:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            self.child_pid.write_text(str(os.getpid()), encoding="ascii")
            while True:
                time.sleep(0.05)
        while not self.child_pid.exists():
            time.sleep(0.005)
        while True:
            time.sleep(0.05)


@dataclass(frozen=True)
class RunContainedAsr:
    audio_path: Path
    leader_pid: Path
    child_pid: Path

    def __call__(self, token, fence):
        receipt = MediaReceipt(
            "0" * 64, "audio/wav", "uploaded", "sample.wav", "audio",
            self.audio_path.stat().st_size, 1.0, has_audio=True,
        )
        decoded = DecodedMedia("audio", 1.0, self.audio_path, (), receipt)
        pipeline = HearingPipeline(
            transcriber=ResistantTranscriber(self.leader_pid, self.child_pid), asr_timeout_s=5.0,
        )
        return pipeline.observe_asr_contained(decoded)


def _write_wav(path: Path):
    samples = (np.sin(np.arange(16_000) * 2 * np.pi * 440 / 16_000) * 12_000).astype("<i2")
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16_000)
        output.writeframes(samples.tobytes())


def _process_exists(pid: int) -> bool:
    status = Path(f"/proc/{pid}/stat")
    try:
        return status.read_text().split()[2] != "Z"
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return False


def test_oversized_ipc_result_fails_closed(tmp_path):
    result = scheduling.StageScheduler().run(
        [scheduling.Stage("large", OversizedResult(), 2)],
        scheduling.ArtifactFence(tmp_path / "visible"),
    )["large"]
    assert result.status == "failed"
    assert result.error == "StageResultTooLarge"


def test_decode_stage_returns_artifact_descriptor_without_rgb_arrays(tmp_path):
    receipt = MediaReceipt("0" * 64, "image/png", "uploaded", "image.png", "image", 1, 0.0)
    result = scheduling.StageScheduler().run(
        [scheduling.Stage("decode", _Decode(ArrayDecode(), receipt), 2)],
        scheduling.ArtifactFence(tmp_path / "visible"),
    )["decode"]
    assert result.status == "ok"
    assert type(result.value).__name__ == "_DecodedDescriptor"
    assert result.value.frames == ((0.0, "work/frame-00.png"),)


def test_too_many_artifacts_are_rejected_before_publication(tmp_path):
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    result = scheduling.StageScheduler().run(
        [scheduling.Stage("many", TooManyArtifacts(scheduling.MAX_ARTIFACT_FILES + 1), 3)], fence
    )["many"]
    assert result.status == "failed"
    assert result.error == "ArtifactLimitExceeded"
    assert fence.committed == ()


def test_oversized_artifact_is_rejected_before_copy(tmp_path):
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    result = scheduling.StageScheduler().run(
        [scheduling.Stage("large", OversizedArtifact(scheduling.MAX_ARTIFACT_FILE_BYTES + 1), 3)], fence
    )["large"]
    assert result.status == "failed"
    assert result.error == "ArtifactLimitExceeded"
    assert fence.committed == ()


def test_delayed_publisher_rename_is_killed_at_deadline_without_exposure(tmp_path):
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    started = time.monotonic()
    result = scheduling.StageScheduler(
        deadline_s=0.6, publisher_probe=PublisherProbe("rename", 3.0),
    ).run(
        [scheduling.Stage("slow_seal", SmallArtifact(), 2)], fence
    )["slow_seal"]
    elapsed = time.monotonic() - started
    assert result.status == "timeout"
    assert result.error == "OVERALL_TIMEOUT"
    assert elapsed < 1.2
    assert fence.committed == ()
    assert not (fence.root / "slow_seal").exists()


def test_delayed_publisher_fsync_is_killed_at_deadline_without_exposure(tmp_path):
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    started = time.monotonic()
    result = scheduling.StageScheduler(
        deadline_s=0.6, publisher_probe=PublisherProbe("fsync", 3.0),
    ).run([scheduling.Stage("slow_fsync", SmallArtifact(), 2)], fence)["slow_fsync"]
    elapsed = time.monotonic() - started
    assert result.status == "timeout"
    assert result.error == "OVERALL_TIMEOUT"
    assert elapsed < 1.2
    assert fence.committed == ()
    assert not (fence.root / "slow_fsync").exists()


def test_timed_out_publisher_kills_term_resistant_descendant_and_rolls_back(tmp_path):
    child_pid = tmp_path / "publisher-child.pid"
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    started = time.monotonic()
    result = scheduling.StageScheduler(
        deadline_s=0.7, publisher_probe=PublisherProbe("rename", 3.0, child_pid),
    ).run([scheduling.Stage("resistant", SmallArtifact(), 2)], fence)["resistant"]
    assert time.monotonic() - started < 1.3
    assert result.status == "timeout"
    assert fence.committed == ()
    assert not (fence.root / "resistant").exists()
    child = int(child_pid.read_text())
    for _ in range(100):
        if not _process_exists(child):
            break
        time.sleep(0.01)
    assert not _process_exists(child)


def test_publisher_rename_completed_before_due_is_accepted(tmp_path):
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    result = scheduling.StageScheduler(
        deadline_s=1.5, publisher_probe=PublisherProbe("rename", 0.15),
    ).run([scheduling.Stage("accepted", SmallArtifact(), 2)], fence)["accepted"]
    assert result.status == "ok"
    assert [path.name for path in fence.committed] == ["small.bin"]
    assert (fence.root / "accepted" / "small.bin").read_bytes() == b"sealed"


def test_slow_parent_envelope_decode_is_charged_to_overall_deadline(tmp_path, monkeypatch):
    original = scheduling.json.loads

    def delayed(payload):
        time.sleep(0.6)
        return original(payload)

    monkeypatch.setattr(scheduling.json, "loads", delayed)
    result = scheduling.StageScheduler(deadline_s=0.45).run(
        [scheduling.Stage("receive", SmallArtifact(), 2)],
        scheduling.ArtifactFence(tmp_path / "visible"),
    )["receive"]
    assert result.status == "timeout"
    assert result.error == "OVERALL_TIMEOUT"


def test_outer_deadline_kills_contained_asr_and_term_resistant_descendant(tmp_path):
    audio = tmp_path / "sample.wav"
    leader_pid = tmp_path / "leader.pid"
    child_pid = tmp_path / "child.pid"
    _write_wav(audio)
    result = scheduling.StageScheduler().run(
        [scheduling.Stage("asr", RunContainedAsr(audio, leader_pid, child_pid), 0.8)],
        scheduling.ArtifactFence(tmp_path / "visible"),
    )["asr"]
    assert result.status == "timeout"
    assert leader_pid.exists() and child_pid.exists()
    leader = int(leader_pid.read_text())
    child = int(child_pid.read_text())
    for _ in range(100):
        if not _process_exists(leader) and not _process_exists(child):
            break
        time.sleep(0.01)
    assert not _process_exists(leader)
    assert not _process_exists(child)


@dataclass(frozen=True)
class DirectoryFixture:
    width: int
    depth: int
    files: int = 0

    def __call__(self, token, fence):
        for index in range(self.width):
            (fence.root / f"dir-{index}").mkdir()
        if self.depth:
            fence.root.joinpath(*(["nested"] * self.depth)).mkdir(parents=True)
        for index in range(self.files):
            fence.write_bytes(f"{index}.bin", b"x")
        return "done"


@pytest.mark.parametrize("limit", ["width", "depth", "entries"])
def test_artifact_structure_limits_reject_before_publication(tmp_path, limit):
    width, depth, files = {
        "width": (33, 0, 0), "depth": (0, 9, 0), "entries": (32, 0, 49),
    }[limit]
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    started = time.monotonic()
    result = scheduling.StageScheduler(deadline_s=1.5).run(
        [scheduling.Stage("shape", DirectoryFixture(width, depth, files), 2)], fence,
    )["shape"]
    assert time.monotonic() - started < 1.9
    assert (result.status, result.error) == ("failed", "ArtifactLimitExceeded")
    assert fence.committed == ()
    assert list(fence.root.iterdir()) == []


def test_artifact_structure_just_under_caps_is_published(tmp_path):
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    result = scheduling.StageScheduler().run(
        [scheduling.Stage("shape", DirectoryFixture(24, 7, 48), 3)], fence,
    )["shape"]
    assert result.status == "ok"
    target = fence.root / "shape"
    assert len(list(target.rglob("*"))) == 79
    assert len(fence.committed) == 48


def test_artifact_structure_manifest_directory_count_mismatch_rolls_back(tmp_path, monkeypatch):
    decode = scheduling.json.loads

    def drop_directory(payload):
        envelope = decode(payload)
        if isinstance(envelope.get("value"), dict) and "manifest" in envelope["value"]:
            envelope["value"]["manifest"]["directories"] = []
        return envelope

    monkeypatch.setattr(scheduling.json, "loads", drop_directory)
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    result = scheduling.StageScheduler().run(
        [scheduling.Stage("shape", DirectoryFixture(1, 0, 1), 2)], fence,
    )["shape"]
    assert (result.status, result.error) == ("failed", "UnsafeArtifact")
    assert result.detail == "ARTIFACT_MANIFEST_MISMATCH"
    assert fence.committed == ()
    assert list(fence.root.iterdir()) == []


def test_artifact_structure_private_abort_returns_without_server_tree_walk(tmp_path, monkeypatch):
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    child = fence.child("shape")
    (child.root / "empty").mkdir()
    with monkeypatch.context() as patch:
        def unexpected_walk(*args, **kwargs):
            pytest.fail("private staging traversed by server during rollback")
        patch.setattr(os, "scandir", unexpected_walk)
        started = time.monotonic()
        child.abort()
    assert time.monotonic() - started < 0.5
    assert not child.root.exists()
    assert fence.committed == ()
    assert list(fence.root.iterdir()) == []


def test_artifact_structure_slow_cleanup_leaves_only_private_quarantine(tmp_path, monkeypatch):
    fence = scheduling.ArtifactFence(tmp_path / "visible")
    child = fence.child("shape")
    for index in range(100):
        (child.root / f"dir-{index}").mkdir()
    slow_python = tmp_path / "slow-python"
    slow_python.write_text("#!/bin/sh\nexec /bin/sleep 2\n", encoding="ascii")
    slow_python.chmod(0o700)
    monkeypatch.setattr(sys, "executable", str(slow_python))

    started = time.monotonic()
    child.abort()

    assert time.monotonic() - started < 0.5
    assert not child.root.exists()
    assert fence.committed == ()
    assert list(fence.root.iterdir()) == []
    assert len(list(tmp_path.glob(".discard-*"))) == 1
