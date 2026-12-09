from __future__ import annotations

import hashlib
import math
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from ara_mcp.ara_sensorium.scheduler import ArtifactFence, GpuLease, Stage, StageScheduler


@dataclass(frozen=True)
class TimedStage:
    delay: float
    artifact: str = "result.bin"
    payload: bytes = b"sealed"

    def __call__(self, token, fence):
        started = time.monotonic()
        time.sleep(self.delay)
        fence.write_bytes(self.artifact, self.payload)
        return started, time.monotonic()


@dataclass(frozen=True)
class InfiniteLateWriter:
    outside_pid: Path

    def __call__(self, token, fence):
        self.outside_pid.write_text(str(os.getpid()), encoding="ascii")
        fence.write_bytes("partial.bin", b"partial")
        while True:
            time.sleep(0.02)
            (fence.root / "late.bin").write_bytes(b"late")


@dataclass(frozen=True)
class SuccessfulBackgroundWriter:
    outside_pid: Path

    def __call__(self, token, fence):
        fence.write_bytes("stable.bin", b"initial")
        child = os.fork()
        if child == 0:
            self.outside_pid.write_text(str(os.getpid()), encoding="ascii")
            while True:
                with (fence.root / "stable.bin").open("ab") as handle:
                    handle.write(b"mutation")
                time.sleep(0.01)
        while not self.outside_pid.exists() or not self.outside_pid.read_text(encoding="ascii"):
            time.sleep(0.001)
        return "ok"


@dataclass(frozen=True)
class NestedSymlinkWriter:
    target: Path

    def __call__(self, token, fence):
        os.symlink(self.target, fence.root / "nested")
        return "unsafe"


def _alive(pid: int) -> bool:
    status = Path(f"/proc/{pid}/stat")
    if status.exists() and status.read_text().split()[2] == "Z":
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_timeout_kills_process_group_and_discards_partial_artifacts(tmp_path):
    pid_path = tmp_path / "worker.pid"
    visible = tmp_path / "visible"
    result = StageScheduler().run(
        [Stage("malicious", InfiniteLateWriter(pid_path), 0.4)], ArtifactFence(visible)
    )["malicious"]
    assert result.status == "timeout"
    assert tuple(visible.rglob("*")) == ()
    pid = int(pid_path.read_text())
    time.sleep(0.08)
    assert not _alive(pid)
    assert tuple(visible.rglob("*")) == ()


def test_success_kills_background_descendants_then_publishes_sealed_copy(tmp_path):
    pid_path = tmp_path / "descendant.pid"
    fence = ArtifactFence(tmp_path / "visible")
    result = StageScheduler().run(
        [Stage("success", SuccessfulBackgroundWriter(pid_path), 1)], fence
    )["success"]
    assert result.status == "ok"
    published = fence.committed[0]
    before = published.read_bytes()
    digest = hashlib.sha256(before).hexdigest()
    pid = int(pid_path.read_text())
    time.sleep(0.08)
    assert not _alive(pid)
    assert published.read_bytes() == before
    assert fence.hashes[published] == digest
    assert published.stat().st_mode & 0o222 == 0


def test_fence_rejects_symlink_root_and_ancestor(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    root_link = tmp_path / "root-link"
    root_link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match="ARTIFACT_ROOT_UNSAFE"):
        ArtifactFence(root_link)
    ancestor = tmp_path / "ancestor"
    ancestor.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match="ARTIFACT_ROOT_UNSAFE"):
        ArtifactFence(ancestor / "child")


def test_nested_symlink_is_never_published(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    fence = ArtifactFence(tmp_path / "visible")
    result = StageScheduler().run(
        [Stage("unsafe", NestedSymlinkWriter(outside), 1)], fence
    )["unsafe"]
    assert result.status == "failed"
    assert result.error == "UnsafeArtifact"
    assert fence.committed == ()
    assert tuple(outside.iterdir()) == ()


def test_publish_race_cannot_follow_swapped_nested_directory(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"outside")
    parent = ArtifactFence(tmp_path / "visible")
    child = parent.child("raced")
    child.write_bytes("nested/value.bin", b"inside")
    nested = child.root / "nested"
    parked = child.root / "parked"
    stop = threading.Event()

    def swap():
        while not stop.is_set():
            try:
                nested.rename(parked)
                nested.symlink_to(outside, target_is_directory=True)
                nested.unlink()
                parked.rename(nested)
            except FileNotFoundError:
                pass

    racer = threading.Thread(target=swap)
    racer.start()
    try:
        try:
            child.publish(("nested/value.bin",))
        except (OSError, RuntimeError):
            child.abort()
    finally:
        stop.set()
        racer.join(1)
    assert sentinel.read_bytes() == b"outside"
    if parent.committed:
        assert parent.committed[0].read_bytes() == b"inside"


def test_gpu_stages_serialize_and_cpu_stages_overlap_in_spawned_processes(tmp_path):
    stages = [
        Stage("gpu_a", TimedStage(0.12, "a"), 2, gpu=True),
        Stage("gpu_b", TimedStage(0.12, "b"), 2, gpu=True),
        Stage("cpu_a", TimedStage(0.12, "c"), 2),
        Stage("cpu_b", TimedStage(0.12, "d"), 2),
    ]
    results = StageScheduler(max_workers=4).run(stages, ArtifactFence(tmp_path / "visible"), gpu_lease=GpuLease())
    assert all(result.status == "ok" for result in results.values())
    cpu_a, cpu_b = results["cpu_a"].value, results["cpu_b"].value
    assert max(cpu_a[0], cpu_b[0]) < min(cpu_a[1], cpu_b[1])
    gpu_a, gpu_b = results["gpu_a"].value, results["gpu_b"].value
    assert min(gpu_a[1], gpu_b[1]) <= max(gpu_a[0], gpu_b[0])


def test_actual_completion_after_due_is_timeout_even_if_message_is_ready(tmp_path):
    result = StageScheduler().run(
        [Stage("late", TimedStage(0.08), 0.03)], ArtifactFence(tmp_path / "visible")
    )["late"]
    assert result.status == "timeout"


@pytest.mark.parametrize("timeout", [0, -1, math.nan, math.inf])
def test_gpu_lease_rejects_non_finite_or_non_positive_timeout(timeout):
    with pytest.raises(ValueError, match="INVALID_GPU_LEASE_TIMEOUT"):
        with GpuLease().acquire("sight", timeout):
            pass


@pytest.mark.parametrize("name", ["", "../escape", "x" * 129])
def test_scheduler_rejects_invalid_stage_names(tmp_path, name):
    with pytest.raises(ValueError, match="INVALID_STAGE_NAME"):
        StageScheduler().run([Stage(name, TimedStage(0), 1)], ArtifactFence(tmp_path / "visible"))


def test_unsafe_injected_callable_fails_closed_without_thread_fallback(tmp_path):
    result = StageScheduler().run(
        [Stage("unsafe", lambda token, fence: "no", 1)], ArtifactFence(tmp_path / "visible")
    )["unsafe"]
    assert result.status == "failed"
    assert result.error == "StageNotSpawnSafe"
