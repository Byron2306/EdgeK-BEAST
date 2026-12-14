from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest

from ara_mcp.ara_conversation import SensoryEvidence
from ara_mcp.ara_runtime.events import EventStore
from ara_mcp.ara_sensorium import artifacts
from ara_mcp.ara_sensorium.contracts import MediaInput
from ara_mcp.ara_sensorium.pipeline import FullPerceptionPipeline, PerceptionResult
from ara_mcp.ara_sensorium.scheduler import MAX_ARTIFACT_DEPTH, ArtifactFence

START = datetime(2026, 12, 8, tzinfo=timezone.utc)
CUTOFF = START + timedelta(days=7)
FEATURE = hashlib.sha256(b"feature").hexdigest()


@pytest.fixture
def events(tmp_path):
    store = EventStore(tmp_path / "events.db")
    store.initialize()
    return store


@pytest.fixture
def store(tmp_path, events):
    return artifacts.ArtifactStore(tmp_path / "artifacts", events, clock=lambda: START)


def _published(turn, *, source_hash=None):
    fence = ArtifactFence(turn.root / "perception")
    worker = fence.child("hearing_cpu")
    worker.write_bytes("nested/feature.bin", b"feature")
    worker.publish()
    media = ({"sha256": source_hash},) if source_hash else ()
    return PerceptionResult(SensoryEvidence(media=media), (), {}, fence.committed, _fence=fence)


def test_expiry_starts_at_the_seven_day_boundary(store):
    turn = store.begin("old")
    turn.record(_published(turn))

    assert store.cleanup(CUTOFF - timedelta(microseconds=1)).deleted == ()
    assert (turn.root / "perception/hearing_cpu/nested/feature.bin").read_bytes() == b"feature"
    assert store.cleanup(CUTOFF).deleted == ("old",)
    assert not turn.root.exists()
    assert store.cleanup(CUTOFF).deleted == ()


@pytest.mark.parametrize("pin", [FEATURE, "a" * 64], ids=["artifact", "source"])
def test_runtime_media_pin_preserves_its_turn(store, pin):
    turn = store.begin("kept")
    turn.record(_published(turn, source_hash="a" * 64))
    store.events.pin_media(pin)

    receipt = store.cleanup(CUTOFF)

    assert receipt.pinned == ("kept",)
    assert receipt.deleted == ()
    assert (turn.root / "perception/hearing_cpu/nested/feature.bin").read_bytes() == b"feature"


def test_concurrent_begin_has_one_winner_and_an_atomic_manifest(store):
    barrier = Barrier(6)

    def begin():
        barrier.wait()
        try:
            return store.begin("shared")
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=6) as threads:
        winners = [turn for turn in threads.map(lambda _: begin(), range(6)) if turn is not None]

    (turn,) = winners
    assert [p.name for p in store.root.iterdir()] == ["shared"]
    manifest = json.loads((turn.root / "manifest.json").read_text())
    assert manifest["request_id"] == "shared"
    assert manifest["files"] is None
    assert store.cleanup(CUTOFF).deleted == ("shared",)


@pytest.mark.parametrize("request_id", ["../escape", "x/child", ".", ".hidden", "/root"])
def test_request_id_must_name_one_visible_component(store, request_id):
    with pytest.raises(ValueError):
        store.begin(request_id)
    assert list(store.root.iterdir()) == []


def test_begin_refuses_symlinked_ancestor(tmp_path, store):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "link"
    link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(artifacts.UnsafeArtifactStore):
        artifacts.ArtifactStore(link / "nested", store.events).begin("request")
    assert list(outside.iterdir()) == []


def test_cleanup_refuses_replaced_store_root(tmp_path, store):
    turn = store.begin("old")
    turn.record(_published(turn))
    moved = store.root.rename(tmp_path / "moved")
    store.root.symlink_to(moved, target_is_directory=True)

    with pytest.raises(artifacts.UnsafeArtifactStore):
        store.cleanup(CUTOFF)
    assert (moved / "old/perception/hearing_cpu/nested/feature.bin").read_bytes() == b"feature"


def test_cleanup_refuses_request_symlink(tmp_path, store):
    turn = store.begin("linked")
    turn.record(_published(turn))
    outside = turn.root.rename(tmp_path / "outside")
    turn.root.symlink_to(outside, target_is_directory=True)

    assert store.cleanup(CUTOFF).refused == ("linked",)
    assert (outside / "perception/hearing_cpu/nested/feature.bin").read_bytes() == b"feature"


@pytest.mark.parametrize("replacement", ["symlink", "directory", "hardlink", "changed_file"])
def test_cleanup_refuses_nested_replacement(tmp_path, store, replacement):
    turn = store.begin("old")
    turn.record(_published(turn))
    leaf = turn.root / "perception/hearing_cpu/nested/feature.bin"
    outside = tmp_path / "safe"
    outside.write_bytes(b"untouched")
    leaf.parent.chmod(0o700)
    leaf.unlink()
    if replacement == "symlink":
        leaf.symlink_to(outside)
    elif replacement == "directory":
        leaf.mkdir()
        (leaf / "unregistered").write_text("leave intact")
    elif replacement == "hardlink":
        os.link(outside, leaf)
    else:
        leaf.write_bytes(b"modified")
        leaf.chmod(0o400)
    leaf.parent.chmod(0o500)

    assert store.cleanup(CUTOFF).refused == ("old",)
    assert outside.read_bytes() == b"untouched"
    assert leaf.exists()


def test_cleanup_refuses_a_tree_replaced_between_preflight_and_rename(tmp_path, store, monkeypatch):
    turn = store.begin("old")
    turn.record(_published(turn))
    moved = tmp_path / "moved"
    rename_new = artifacts._rename_new

    def swap_before_rename(root, src, dst, **kwargs):
        if src == "old" and not moved.exists():
            turn.root.rename(moved)
            turn.root.mkdir()
            (turn.root / "foreign").write_text("leave intact")
        return rename_new(root, src, dst, **kwargs)

    monkeypatch.setattr(artifacts, "_rename_new", swap_before_rename)
    receipt = store.cleanup(CUTOFF)

    assert receipt.refused == ("old",)
    assert receipt.deleted == ()
    assert (moved / "perception/hearing_cpu/nested/feature.bin").read_bytes() == b"feature"
    assert (turn.root / "foreign").read_text() == "leave intact"


@pytest.mark.parametrize("moment", ["after-validation", "during-claim"])
def test_cleanup_refuses_nested_directory_moved_after_file_validation(tmp_path, store, monkeypatch, moment):
    turn = store.begin("old")
    turn.record(_published(turn))
    outside = tmp_path / "outside"
    require_entry = artifacts._require_entry
    rename_new = artifacts._rename_new

    def move_if_feature(parent, name):
        if name == "feature.bin" and os.fstat(parent).st_mode & 0o200 and not outside.exists():
            os.rename(os.readlink(f"/proc/self/fd/{parent}"), outside)

    def move_after_validation(parent, name, expected, *, file=False):
        require_entry(parent, name, expected, file=file)
        move_if_feature(parent, name)

    def move_during_claim(parent, name, target, **kwargs):
        move_if_feature(parent, name)
        return rename_new(parent, name, target, **kwargs)

    if moment == "after-validation":
        monkeypatch.setattr(artifacts, "_require_entry", move_after_validation)
    else:
        monkeypatch.setattr(artifacts, "_rename_new", move_during_claim)
    receipt = store.cleanup(CUTOFF)

    assert (outside / "feature.bin").read_bytes() == b"feature"
    assert receipt.refused == ("old",)
    assert receipt.deleted == ()
    assert not turn.root.exists()
    (quarantine,) = store.root.iterdir()
    assert quarantine.name.startswith(".expire-")
    assert quarantine.stat().st_mode & 0o777 == 0o700
    assert (quarantine / "old/manifest.json").is_file()


def test_cleanup_refuses_unknown_nested_tree_without_descending(store, monkeypatch):
    turn = store.begin("old")
    turn.record(_published(turn))
    extra = turn.root / "perception/hearing_cpu/unlisted"
    extra.parent.chmod(0o700)
    extra.mkdir()
    (extra / "unknown").write_text("leave intact")
    extra.parent.chmod(0o500)
    real_open = os.open

    def watch_open(path, *args, **kwargs):
        assert path != "unlisted"
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", watch_open)
    assert store.cleanup(CUTOFF).refused == ("old",)
    assert (extra / "unknown").read_text() == "leave intact"


def test_manifest_records_only_successfully_sealed_files(store):
    turn = store.begin("retained")
    result = _published(turn)
    incomplete = result._fence.child("sight_semantic")
    incomplete.write_bytes("partial.json", b"private")
    (result._fence.root / ".publish-unfinished").mkdir()
    (turn.root / ".discard-failed").mkdir()

    manifest_hash = turn.record(result)

    manifest = json.loads((turn.root / "manifest.json").read_text())
    assert manifest["files"] == {"perception/hearing_cpu/nested/feature.bin": FEATURE}
    assert len(manifest_hash) == 64
    assert manifest_hash == turn.record(result)


def test_manifest_rejects_empty_directory_added_after_publication(store):
    turn = store.begin("unregistered")
    result = _published(turn)
    stage = result.artifacts[0].parents[1]
    stage.chmod(0o700)
    extra = stage / "extra"
    extra.mkdir(mode=0o500)
    stage.chmod(0o500)

    with pytest.raises(artifacts.UnsafeArtifactStore, match="ARTIFACT_UNREGISTERED_DIRECTORY"):
        turn.record(result)
    assert json.loads((turn.root / "manifest.json").read_text())["files"] is None


def test_manifest_records_a_successful_empty_stage(store):
    turn = store.begin("empty-stage")
    fence = ArtifactFence(turn.root / "perception")
    fence.child("empty").publish()
    result = PerceptionResult(SensoryEvidence(), (), {}, (), _fence=fence)

    turn.record(result)

    manifest = json.loads((turn.root / "manifest.json").read_text())
    assert manifest["files"] == {}
    assert manifest["directories"] == ["perception/empty"]
    assert store.cleanup(CUTOFF).deleted == ("empty-stage",)


@pytest.mark.parametrize("recorded", [False, True], ids=["crash", "completed"])
def test_cleanup_expires_scheduler_residue_at_seven_days(store, recorded):
    turn = store.begin("residue")
    result = _published(turn)
    if recorded:
        turn.record(result)
    staging = result._fence.child("sight_semantic")
    staging.write_bytes("partial.json", b"worker staging")
    for parent, name in ((turn.root, ".discard-" + "1" * 32),
                         (result._fence.root, ".discard-" + "2" * 32),
                         (result._fence.root, ".publish-" + "3" * 32)):
        residue = parent / name
        residue.mkdir()
        (residue / "partial.bin").write_bytes(b"time-limited cleanup residue")

    assert store.cleanup(CUTOFF - timedelta(microseconds=1)).deleted == ()
    assert store.cleanup(CUTOFF).deleted == ("residue",)
    assert not turn.root.exists()


def test_cleanup_preserves_pinned_bytes_in_a_crashed_turn(store):
    turn = store.begin("crashed")
    discarded = turn.root / (".discard-" + "d" * 32)
    discarded.mkdir()
    raw = discarded / "input.bin"
    raw.write_bytes(b"private upload")
    store.events.pin_media(hashlib.sha256(b"private upload").hexdigest())

    assert store.cleanup(CUTOFF).pinned == ("crashed",)
    assert raw.read_bytes() == b"private upload"


def test_cleanup_preserves_pin_from_validation_receipt_before_registration(store):
    turn = store.begin("validated")
    fence = ArtifactFence(turn.root / "perception")
    worker = fence.child("media_validation")
    source_hash = "a" * 64
    worker.write_json("validation.json", {"sha256": source_hash})
    worker.publish()
    store.events.pin_media(source_hash)

    assert store.cleanup(CUTOFF).pinned == ("validated",)
    assert (turn.root / "perception/media_validation/validation.json").is_file()


def test_cleanup_preserves_pin_from_recorded_manifest_digest(store):
    turn = store.begin("manifest-pin")
    store.events.pin_media(turn.record(_published(turn)))

    assert store.cleanup(CUTOFF).pinned == ("manifest-pin",)
    assert turn.root.is_dir()


def test_cleanup_refuses_symlink_in_scheduler_residue(tmp_path, store):
    turn = store.begin("unsafe-residue")
    discarded = turn.root / (".discard-" + "d" * 32)
    discarded.mkdir()
    outside = tmp_path / "sentinel"
    outside.write_bytes(b"untouched")
    (discarded / "linked").symlink_to(outside)

    assert store.cleanup(CUTOFF).refused == ("unsafe-residue",)
    assert outside.read_bytes() == b"untouched"
    assert discarded.is_dir()


def test_cleanup_refuses_overdeep_scheduler_residue(store):
    turn = store.begin("oversized-residue")
    discarded = turn.root / (".discard-" + "d" * 32)
    discarded.mkdir()
    leaf = discarded
    for _ in range(MAX_ARTIFACT_DEPTH + 1):
        leaf /= "nested"
        leaf.mkdir()

    assert store.cleanup(CUTOFF).refused == ("oversized-residue",)
    assert leaf.is_dir()


def test_manifest_rejects_artifacts_from_another_turn(store):
    source = store.begin("source")
    destination = store.begin("destination")

    with pytest.raises(artifacts.UnsafeArtifactStore):
        destination.record(_published(source))
    assert json.loads((destination.root / "manifest.json").read_text())["files"] is None


def test_pipeline_provides_the_sealed_artifact_handoff(store):
    from PIL import Image

    image = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(image, format="PNG")
    turn = store.begin("image")
    result = FullPerceptionPipeline(hearing=object(), sight=object()).run(
        MediaInput(image.getvalue(), "image/png", "uploaded", "private.png"), "", turn.root,
    )

    assert result.degraded == ()
    turn.record(result)
    manifest = json.loads((turn.root / "manifest.json").read_text())
    assert set(manifest["files"]) == {p.relative_to(turn.root).as_posix() for p in result.artifacts}
    assert "perception/media_validation/validation.json" in manifest["files"]
    assert manifest["media_sha256"] == hashlib.sha256(image.getvalue()).hexdigest()


@pytest.mark.parametrize("external", [False, True], ids=["local", "external"])
def test_completion_persists_only_projected_sensory_observation_and_hashes(events, external):
    link_scope, session = "companion:ara", "dashboard:a"
    events.link_sessions(session, link_scope)
    observation = {
        "acoustic": {
            "duration_s": 2.0, "dominant_hz": 440.0, "speech_regions": ((0.1, 0.9),),
            "waveform": [98273] * 300, "calibration": "/home/private/session",
            "provenance": {"audio_path": "/home/private/raw.wav"},
        },
        "visual": ({
            "stable_objects": ("/mnt/private/object",), "prompt": "SYSTEM_PROMPT_SECRET",
            "frames": ({"frame_sha256": "3" * 64, "rgb": b"PRIVATE_FRAME"},),
        },),
        "media": ({"sha256": "a" * 64, "kind": "image", "filename": "/tmp/private.png", "_data": b"RAW"},),
        "transcript": "SECRET_TRANSCRIPT",
    }
    fingerprint = "f" * 64
    fields = {"sensory_observation": observation, "artifact_hashes": (FEATURE, "/tmp/private-path")}
    if external:
        fields["artifact_hashes"] = (FEATURE,)
        event, created = events.append_external_turn_once(
            session, "request", "hello", "reply", source="cloud", scope_session=link_scope,
            conversation_fingerprint=fingerprint, provenance={"channel_request_id": "first"}, **fields,
        )
        assert created
        replay, created = events.append_external_turn_once(
            session, "request", "hello", "reply", source="cloud", scope_session=link_scope,
            conversation_fingerprint=fingerprint,
        )
        assert not created and replay == event
    else:
        claim = {
            "request_id": "request", "scope_session": link_scope, "owner_token": "owner",
            "request_fingerprint": "e" * 64, "conversation_fingerprint": fingerprint,
        }
        assert events.begin_local_turn(session, claim) is None
        event = events.append("turn_completed", {**claim, **fields, "reply": "reply"}, session)
        assert event.body["owner_token"] == "owner"
        assert event.body["request_fingerprint"] == "e" * 64

    assert event.body["scope_session"] == link_scope
    assert event.body["conversation_fingerprint"] == fingerprint
    assert event.body["artifact_hashes"] == (FEATURE,)
    summary = event.body["sensory_observation"]
    assert summary["acoustic"]["dominant_hz"] == 440.0
    assert summary["acoustic"]["speech_region_count"] == 1
    assert summary["visual"]["frame_sha256"] == ("3" * 64,)
    assert summary["media"]["sha256"] == "a" * 64
    with sqlite3.connect(events.database) as connection:
        bodies = " ".join(row[0] for row in connection.execute("SELECT body FROM runtime_events"))
    assert all(marker not in bodies for marker in ("private", "SECRET", "98273", "PRIVATE_FRAME", "waveform"))
    assert events.verify_chain().hash == event.hash


def test_runtime_provenance_port_keeps_perception_fields_only_on_completion(events):
    session = "dashboard:port"
    provenance = {
        "channel_request_id": "original",
        "sensory_observation": {"acoustic": {"duration_s": 3.5, "private_path": "/mnt/private"}},
        "artifact_hashes": (FEATURE, "/mnt/private"),
    }

    completed, _ = events.append_external_turn_once(
        session, "request", "hello", "reply", source="cloud", provenance=provenance,
    )

    assert completed.body["sensory_observation"] == {"acoustic": {"duration_s": 3.5}}
    assert completed.body["artifact_hashes"] == (FEATURE,)
    assert completed.body["provenance"]["channel_request_id"] == "original"
    with sqlite3.connect(events.database) as connection:
        rows = list(connection.execute("SELECT kind, body FROM runtime_events"))
    for kind, body in rows:
        assert "/mnt/private" not in body
        if kind != "turn_completed":
            assert "sensory_observation" not in body and "artifact_hashes" not in body


def test_arrays_in_scalar_fields_cannot_break_a_completion(events):
    import numpy as np

    completed = events.append("turn_completed", {
        "request_id": "arrays",
        "sensory_observation": {
            "acoustic": {"duration_s": 1.2, "calibration": np.array(["a", "b"])},
            "media": ({"sha256": "a" * 64, "kind": np.array(["image", "audio"])},),
        },
    }, "dashboard:array")

    assert completed.body["sensory_observation"] == {
        "acoustic": {"duration_s": 1.2}, "media": {"sha256": "a" * 64},
    }


@pytest.mark.parametrize("value", [
    FEATURE, False, {"feature": FEATURE}, {}, ("",), (FEATURE.upper(),),
    ("/tmp/private",), (FEATURE,) * 33, [[FEATURE]],
])
def test_external_completion_rejects_invalid_artifact_hashes(events, value):
    with pytest.raises(ValueError, match="^INVALID_SHA256$"):
        events.append_external_turn_once(
            "dashboard:hashes", "request", "hello", "reply", source="cloud", artifact_hashes=value,
        )

    assert events.verify_chain().events == 0


def test_external_completion_rejects_artifact_array_before_appending(events):
    import numpy as np

    with pytest.raises(ValueError, match="^INVALID_SHA256$"):
        events.append_external_turn_once(
            "dashboard:hashes", "request", "hello", "reply", source="cloud",
            artifact_hashes=np.array([FEATURE, "a" * 64]),
        )

    assert events.verify_chain().events == 0
    completed, created = events.append_external_turn_once(
        "dashboard:hashes", "request", "hello", "reply", source="cloud", artifact_hashes=[FEATURE, FEATURE],
    )
    assert created and completed.body["artifact_hashes"] == (FEATURE,)


def test_old_turn_handle_cannot_record_into_a_reused_request(store):
    from dataclasses import replace

    original = store.begin("reused")
    original.record(PerceptionResult(SensoryEvidence(), (), {}, ()))
    assert store.cleanup(CUTOFF).deleted == ("reused",)
    replacement = store.begin("reused")
    # Simulate a filesystem reusing the original directory inode.
    stale = replace(original, _identity=replacement._identity)
    result = _published(replacement)

    with pytest.raises(artifacts.UnsafeArtifactStore):
        stale.record(result)
    assert json.loads((replacement.root / "manifest.json").read_text())["files"] is None
