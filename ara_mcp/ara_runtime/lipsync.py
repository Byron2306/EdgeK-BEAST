"""Optional local MuseTalk v1.5 adapter. One short reply at a time."""
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import time
import wave

_slot = threading.Lock()


def _run(args, deadline, cwd=None):
    with subprocess.Popen(args, cwd=cwd, start_new_session=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as child:
        try:
            status = child.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            raise
        if status:
            raise subprocess.CalledProcessError(status, args[:1])


def _render(engine, folder, audio, portrait, deadline):
    face = folder / "face.jpg"
    face.write_bytes(portrait)
    source = folder / "speech"
    source.write_bytes(audio)
    wav = folder / "speech.wav"
    _run(["ffmpeg", "-v", "error", "-protocol_whitelist", "file", "-i", source,
          "-t", "13", "-vn", "-ac", "1", "-ar", "16000", wav], deadline)
    with wave.open(str(wav)) as track:
        samples = track.getnframes()
    if not 3200 <= samples <= 192000:
        raise ValueError("speech duration")
    config = folder / "turn.yaml"
    config.write_text(json.dumps({"turn": {"video_path": str(face),
                                          "audio_path": str(wav),
                                          "result_name": "reply.mp4"}}))
    out = folder / "out"
    _run([engine / "musetalk-py310/bin/python", "-m", "scripts.inference",
          "--version", "v15", "--use_float16", "--batch_size", "2",
          "--unet_config", "models/musetalkV15/musetalk.json",
          "--unet_model_path", "models/musetalkV15/unet.pth",
          "--inference_config", config, "--result_dir", out],
         deadline, engine / "MuseTalk")
    clip = folder / "ready.mp4"
    # Give the original TTS waveform its own track, independent of renderer audio.
    _run(["ffmpeg", "-v", "error", "-i", out / "v15/reply.mp4", "-i", source,
          "-map", "0:v:0", "-map", "1:a:0", "-vf",
          "setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=12",
          "-t", str(samples / 16000), "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-preset", "veryfast", "-c:a", "aac", "-movflags", "+faststart",
          "-fs", "16000000", clip], deadline)
    if not 0 < clip.stat().st_size < 15900000:
        raise ValueError("clip size")
    return clip.read_bytes(), samples


def animate(controller, body, payload):
    start = time.monotonic()
    receipt = {"request_id": body["request_id"]}
    state = "disabled"
    engine = os.getenv("ARA_MUSETALK_ENGINE")
    if not engine:
        return state
    if payload.get("appearance_job"):
        return "appearance_busy"
    if not _slot.acquire(blocking=False):
        return "busy"
    try:
        controller.identity.verify()
        path = controller.identity.root / "forma/portrait-cream.jpg"
        if path.is_symlink() or not path.is_file():
            raise ValueError("portrait")
        audio = base64.b64decode(payload["speech"]["base64"], validate=True)
        if not 0 < len(audio) <= 6000000:
            raise ValueError("audio size")
        receipt["audio_sha256"] = hashlib.sha256(audio).hexdigest()
        with tempfile.TemporaryDirectory(prefix="ara-", dir="/tmp") as tmp:
            video, samples = _render(Path(engine), Path(tmp), audio, path.read_bytes(), start + 90)
        receipt.update(samples_16khz=samples, video_sha256=hashlib.sha256(video).hexdigest())
        payload["animation"] = base64.b64encode(video).decode("ascii")
        state = "ready"
    except Exception as exc:
        state = type(exc).__name__
    finally:
        _slot.release()
    receipt.update(status=state, elapsed_ms=round((time.monotonic() - start) * 1000))
    try:
        event = controller.events.append("lipsync_result", receipt, body["session_id"])
        payload["event_head"] = event.hash
    except Exception:
        logging.exception("Unable to record lip-sync receipt")
    return state
