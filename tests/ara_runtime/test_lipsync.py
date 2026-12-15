import base64
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from ara_mcp.ara_runtime import lipsync


def test_disabled_and_busy(monkeypatch):
    monkeypatch.delenv("ARA_MUSETALK_ENGINE", raising=False)
    body = {"request_id": "r"}
    assert lipsync.animate(None, body, {}) == "disabled"
    monkeypatch.setenv("ARA_MUSETALK_ENGINE", "/missing")
    with lipsync._slot:
        assert lipsync.animate(None, body, {}) == "busy"
    assert lipsync.animate(None, body, {"appearance_job": "j"}) == "appearance_busy"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs local media tools")
def test_clip_and_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("ARA_MUSETALK_ENGINE", str(tmp_path))
    (tmp_path / "forma").mkdir()
    (tmp_path / "forma/portrait-cream.jpg").write_bytes(b"fixture")
    events = []
    def append(kind, data, session):
        events.append(data)
        return SimpleNamespace(hash="e" * 64)
    controller = SimpleNamespace(identity=SimpleNamespace(root=tmp_path, verify=lambda: None),
                                 events=SimpleNamespace(append=append))
    audio = subprocess.check_output(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                     "sine=duration=1", "-f", "wav", "-"])
    speech = {"base64": base64.b64encode(audio).decode(), "mime": "audio/wav"}
    body = {"request_id": "r", "session_id": "s"}
    payload = {"speech": speech}
    run = lipsync._run

    def emulate(args, deadline, cwd=None):
        if "scripts.inference" in args:
            config = json.loads(args[args.index("--inference_config")+1].read_text())
            assert config["turn"]["audio_path"].endswith("speech.wav")
            out = args[args.index("--result_dir")+1] / "v15"
            out.mkdir(parents=True)
            args = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "color=size=64x64:duration=1", out / "reply.mp4"]
        run(args, deadline)

    monkeypatch.setattr(lipsync, "_run", emulate)
    assert lipsync.animate(controller, body, payload) == "ready"
    clip = tmp_path / "test.mp4"
    clip.write_bytes(base64.b64decode(payload["animation"]))
    streams = json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", clip]))["streams"]
    assert {s["codec_name"] for s in streams} == {"aac", "h264"}
    assert all(abs(float(s["duration"]) - 1) < 0.05 for s in streams)
    assert events[0]["samples_16khz"] == 16000
    monkeypatch.setattr(lipsync, "_run", run)
    fallback = {"speech": speech}
    assert lipsync.animate(controller, body, fallback) == "FileNotFoundError"
    assert fallback["speech"] == speech and "animation" not in fallback
