"""Filesystem, approval and provenance contracts for Ara's offline presence assets."""

import hashlib
import json
import shutil
import subprocess
import sys

import pytest

from ara_mcp.ara_presence import generate
from ara_mcp.ara_presence.registry import PresenceRegistry


def _clip(clip_id, *, state="resting", approved=True):
    return {
        "id": clip_id,
        "state": state,
        "path": f"clips/{clip_id}.mp4",
        "duration_s": 3.0,
        "fps": 25,
        "width": 708,
        "height": 1064,
        "entry_signature": "001100",
        "exit_signature": "001101",
        "cooldown_s": 5,
        "weight": 1,
        "approved": approved,
    }


@pytest.fixture
def manifest(tmp_path):
    path = tmp_path / "presence.json"
    data = {
        "fallback": "canonical-loop",
        "clips": [
            _clip("canonical-loop"),
            _clip("rest-1"),
            _clip("rest-preview", approved=False),
            _clip("thinking-1", state="thinking", approved=False),
        ],
    }

    def load():
        path.write_text(json.dumps(data), encoding="utf-8")
        return PresenceRegistry.load(path)

    return data, load


def test_duplicate_ids_are_rejected(manifest):
    data, load = manifest
    data["clips"].append(_clip("rest-1"))
    with pytest.raises(ValueError, match="duplicate clip ID"):
        load()


def test_unknown_state_is_rejected(manifest):
    data, load = manifest
    data["clips"][1]["state"] = "working"
    with pytest.raises(ValueError, match="unknown presence state"):
        load()


@pytest.mark.parametrize("path", [
    "../escape.mp4", "/etc/escape.mp4", "https://example.test/a.mp4", r"..\escape.mp4",
    "clips/../escape.mp4", "clips//a.mp4", "clips/%2e%2e/a.mp4", "clips/./a.mp4",
    "C:/escape.mp4",
])
def test_unsafe_clip_path_is_rejected(manifest, path):
    data, load = manifest
    data["clips"][1]["path"] = path
    with pytest.raises(ValueError, match="unsafe clip path"):
        load()


def test_symlink_clip_path_is_rejected(manifest, tmp_path):
    _, load = manifest
    (tmp_path / "clips").symlink_to(tmp_path.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe clip path"):
        load()


@pytest.mark.parametrize(("field", "bad"), [("fps", 30), ("width", 640), ("height", 480)])
def test_clips_must_match_fallback_frame_format(manifest, field, bad):
    data, load = manifest
    data["clips"][2][field] = bad
    with pytest.raises(ValueError, match="dimensions or fps differ"):
        load()


def test_default_and_runtime_selection_are_approved_only(manifest):
    data, load = manifest
    registry = load()
    assert registry.default_for("resting") == registry.fallback
    assert registry.default_for("thinking") == registry.fallback
    assert [clip.id for clip in registry.approved_clips] == ["canonical-loop", "rest-1"]
    assert {clip.id for clip in registry.clips if not clip.approved} == {
        "rest-preview", "thinking-1",
    }
    data["defaults"] = {"resting": "rest-preview"}
    with pytest.raises(ValueError, match="default clip must be approved"):
        load()

    data["defaults"] = {"resting": "rest-1"}
    assert load().default_for("resting").id == "rest-1"
    data["defaults"] = {"thinking": "rest-1"}
    with pytest.raises(ValueError, match="default clip state does not match"):
        load()
    data["defaults"] = {"thinking": "missing"}
    with pytest.raises(ValueError, match="default clip is missing"):
        load()


@pytest.mark.parametrize("scenario", [
    "missing-field", "missing-clip", "unapproved", "replacement", "wrong-state",
])
def test_fallback_must_reference_approved_canonical_loop(manifest, scenario):
    data, load = manifest
    if scenario == "missing-field":
        data.pop("fallback")
    elif scenario == "missing-clip":
        data["clips"].pop(0)
    elif scenario == "unapproved":
        data["clips"][0]["approved"] = False
    elif scenario == "replacement":
        data["fallback"] = "rest-1"
    else:
        data["clips"][0]["state"] = "thinking"
    with pytest.raises(ValueError, match="canonical loop fallback"):
        load()


@pytest.mark.parametrize(("field", "bad"), [
    ("approved", "false"), ("width", True), ("duration_s", float("inf")),
    ("fps", 0), ("cooldown_s", -1), ("weight", 0), ("entry_signature", ""),
])
def test_malformed_metadata_is_rejected(manifest, field, bad):
    data, load = manifest
    data["clips"][1][field] = bad
    with pytest.raises(ValueError, match=field):
        load()


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_generation_refuses_output_outside_staging(monkeypatch, tmp_path):
    staging = tmp_path / "staging"
    monkeypatch.setattr(generate, "STAGING_ROOT", staging)
    output = tmp_path / "live" / "test"
    with pytest.raises(generate.GenerationError, match="unsafe_staging_output"):
        generate.generate_candidate(tmp_path / "p.jpg", tmp_path / "d.mp4", "resting", output)
    assert not output.exists()
    assert not staging.exists()


def test_generation_refuses_symlinked_staging(monkeypatch, tmp_path):
    staging = tmp_path / "staging"
    outside = tmp_path / "live"
    outside.mkdir()
    staging.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(generate, "STAGING_ROOT", staging)
    with pytest.raises(generate.GenerationError, match="unsafe_staging_output"):
        generate.generate_candidate(tmp_path / "p.jpg", tmp_path / "d.mp4", "resting", staging / "test")
    assert list(outside.iterdir()) == []


def test_generation_reports_missing_install_before_creating_output(monkeypatch, tmp_path):
    staging = tmp_path / "staging"
    monkeypatch.setattr(generate, "STAGING_ROOT", staging)
    monkeypatch.setenv("ARA_LIVEPORTRAIT_ROOT", str(tmp_path / "missing"))
    with pytest.raises(generate.GenerationError, match="liveportrait_unavailable"):
        generate.generate_candidate(tmp_path / "p.jpg", tmp_path / "d.mp4", "resting", staging / "test")
    assert not staging.exists()


@pytest.fixture
def install(monkeypatch, tmp_path):
    if not all(shutil.which(tool) for tool in ("git", "ffmpeg", "ffprobe")):
        pytest.skip("git, ffmpeg, and ffprobe are required")

    engine = tmp_path / "LivePortrait"
    engine.mkdir()
    (engine / "inference.py").write_text(
        "from pathlib import Path\n"
        "import os, shutil, sys\n"
        "args = sys.argv\n"
        "source = Path(args[args.index('-s') + 1])\n"
        "driver = Path(args[args.index('-d') + 1])\n"
        "out = Path(args[args.index('-o') + 1])\n"
        "assert os.getenv('HF_HUB_OFFLINE') == '1'\n"
        "assert os.getenv('TRANSFORMERS_OFFLINE') == '1'\n"
        "driver.with_suffix('.pkl').write_bytes(b'engine side effect')\n"
        "shutil.copyfile(driver, out / f'{source.stem}--{driver.stem}.mp4')\n",
        encoding="utf-8",
    )
    for relative in generate._WEIGHTS:
        path = engine / "pretrained_weights" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture weight")
    subprocess.run(["git", "init", "-q", str(engine)], check=True)
    subprocess.run(["git", "-C", str(engine), "add", "inference.py"], check=True)
    subprocess.run(
        ["git", "-C", str(engine), "-c", "user.name=Test", "-c", "user.email=test@local",
         "-c", "commit.gpgsign=false", "commit", "-qm", "engine"],
        check=True,
    )
    revision = subprocess.check_output(["git", "-C", str(engine), "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.setattr(generate, "LIVEPORTRAIT_REVISION", revision)
    monkeypatch.setenv("ARA_LIVEPORTRAIT_ROOT", str(engine))
    monkeypatch.setenv("ARA_LIVEPORTRAIT_PYTHON", sys.executable)
    staging = tmp_path / "staging"
    monkeypatch.setattr(generate, "STAGING_ROOT", staging)

    from PIL import Image

    portrait = tmp_path / "portrait-cream.jpg"
    Image.new("RGB", (709, 1536), "brown").save(portrait)
    monkeypatch.setattr(generate, "CANONICAL_PORTRAIT_SHA256", _sha(portrait))
    driver = tmp_path / "input.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=16x24:r=25",
         "-f", "lavfi", "-i", "sine", "-t", "0.2", "-c:v", "libx264", "-c:a", "aac", str(driver)],
        check=True,
    )
    return portrait, driver, staging / "resting-1", revision


def test_generation_preserves_inputs_and_records_staged_receipt(install):
    portrait, driver, out, revision = install
    portrait_hash, driver_hash = _sha(portrait), _sha(driver)
    receipt_path = generate.generate_candidate(portrait, driver, "resting", out)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    assert receipt_path == out / "receipt.json"
    assert {p.name for p in out.iterdir()} == {"clip.mp4", "receipt.json"}
    assert receipt["approved"] is False
    assert receipt["state"] == "resting"
    assert receipt["engine_revision"] == revision
    assert receipt["portrait_sha256"] == _sha(portrait) == portrait_hash
    assert receipt["driver_sha256"] == _sha(driver) == driver_hash
    assert receipt["prepared_driver_sha256"] != driver_hash
    assert receipt["output_sha256"] == _sha(out / "clip.mp4")
    assert receipt["command"][2].endswith("/inference.py")
    assert receipt["duration_s"] == pytest.approx(0.2)
    assert receipt["render_elapsed_s"] > 0
    assert receipt["frames"] == {
        "count": 5, "width": 16, "height": 24, "fps": 25, "codec": "h264", "pixel_format": "yuv420p",
    }
    assert not driver.with_suffix(".pkl").exists()

    with pytest.raises(generate.GenerationError, match="staging_output_exists"):
        generate.generate_candidate(portrait, driver, "resting", out)
    assert json.loads(receipt_path.read_text(encoding="utf-8")) == receipt


def test_generation_requires_exact_canonical_portrait(install):
    portrait, driver, out, _ = install
    portrait.write_bytes(b"not Ara's canonical portrait")
    with pytest.raises(generate.GenerationError, match="canonical_portrait_hash_mismatch"):
        generate.generate_candidate(portrait, driver, "resting", out)
    assert not out.exists()


def test_non_mp4_driver_is_refused_and_failed_stage_is_removed(install):
    portrait, driver, out, _ = install
    driver.write_text("#EXTM3U\nhttps://example.test/video.ts\n", encoding="utf-8")
    with pytest.raises(generate.GenerationError, match="invalid_presence_driver"):
        generate.generate_candidate(portrait, driver, "resting", out)
    assert not out.exists()
