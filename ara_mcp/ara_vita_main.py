#!/usr/bin/env python3
"""Run Ara Vita on loopback with the shared conversation and local presentation ports.

Set ARA_VITA_TOKEN to the token entered in the dashboard. Asset roots come from
the existing sensorium markers and can be overridden with ARA_VITA_VOX_ROOT,
ARA_VITA_IDLE_VIDEO and ARA_VITA_MOTION_VIDEO. ARA_VITA_MUSETALK=1 enables
speaking video. ARA_VITA_LEGACY_ADAPTER selects the installed R4 adapter script.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ara_mcp.ara_sensorium.artifacts import ArtifactStore
from ara_mcp.ara_sensorium.pipeline import FullPerceptionPipeline
from ara_mcp.ara_vita.app import create_app
from ara_mcp.ara_presence.registry import PresenceRegistry
from ara_mcp.ara_vita.state import PLAYBACK_LIMIT, Playback, ProgressScheduler, report_progress


def _marker(name: str) -> Path:
    value = (Path.home() / f"sensorium-current-{name}").read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError("VITA_ASSET_MARKER_EMPTY")
    return Path(value).expanduser()


def _asset(setting: str, marker: str, relative: str = "") -> Path:
    configured = os.environ.get(setting)
    return Path(configured).expanduser() if configured else _marker(marker) / relative


def _playback(path: Path, mime: str) -> Playback:
    with path.open("rb") as stream:
        data = stream.read(PLAYBACK_LIMIT + 1)
    if not data or len(data) > PLAYBACK_LIMIT:
        raise ValueError("INVALID_VITA_PLAYBACK_SIZE")
    return Playback(data, mime)


class _Presentation:
    """Use the installed Bella and MuseTalk routines without starting legacy Vita."""

    def __init__(self, script: Path, pipeline: FullPerceptionPipeline):
        self.script = script
        self.gpu_lease = pipeline.gpu_lease

    def synthesize(self, reply: str) -> Playback:
        vox = _asset("ARA_VITA_VOX_ROOT", "vox")
        configured = os.environ.get("ARA_VITA_BELLA_PYTHON")
        python = Path(configured).expanduser() if configured else vox / "venv/bin/python"
        if not configured and not python.is_file():
            python = _marker("lab") / "vox-arae.s2u65XUJ/venv/bin/python"
        with TemporaryDirectory(prefix="ara-bella-") as temp:
            root = Path(temp)
            text, audio = root / "speech.txt", root / "reply.wav"
            text.write_text(reply, encoding="utf-8")
            env = {
                **os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                "CUDA_VISIBLE_DEVICES": "", "ONNX_PROVIDER": "CPUExecutionProvider",
                "OMP_NUM_THREADS": "6", "MKL_NUM_THREADS": "6",
            }
            subprocess.run(
                [str(python), "-B", str(self.script), "--tts", str(vox), str(text), str(audio)],
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=120, check=True,
            )
            return _playback(audio, "audio/wav")

    def render(self, _reply: str, audio: Playback) -> Playback:
        motion = _asset("ARA_VITA_MOTION_VIDEO", "naturalis-full", "inputs/motion-loop.mp4")
        spec = importlib.util.spec_from_file_location("_ara_vita_presentation_r4", self.script)
        if spec is None or spec.loader is None:
            raise ValueError("VITA_PRESENTATION_ADAPTER_UNAVAILABLE")
        adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adapter)
        with TemporaryDirectory(prefix="ara-musetalk-") as temp:
            root = Path(temp)
            (root / "reply.wav").write_bytes(audio.data)
            with self.gpu_lease.acquire("musetalk", 45):
                adapter.Runtime.render(SimpleNamespace(motion=motion), root)
            return _playback(root / "reply.mp4", "video/mp4")


def _cognition(port, *, gpu_lease=None):
    def call(*args, **kwargs):
        report_progress("thinking")
        if gpu_lease is None:
            return port(*args, **kwargs)
        with gpu_lease.acquire("local_cognition", 45):
            return port(*args, **kwargs)

    return call


def build_app(*, token: str, port: int = 8790):
    from ara_mcp.ara_bridge import conversation_service

    pipeline = FullPerceptionPipeline(scheduler=ProgressScheduler())
    conversation = copy.copy(conversation_service())
    if conversation.cloud_chat is not None:
        conversation.cloud_chat = _cognition(conversation.cloud_chat)
    conversation.local_turn = _cognition(conversation.local_turn, gpu_lease=pipeline.gpu_lease)
    channel = "dashboard:byron"
    events = conversation.events
    events.link_sessions(channel, conversation.scope_session)
    artifact_root = Path(os.environ.get(
        "ARA_VITA_ARTIFACT_ROOT", str(Path.home() / ".local/share/ara-vita/perception"),
    ))
    script = Path(os.environ.get(
        "ARA_VITA_LEGACY_ADAPTER", str(Path.home() / "Downloads/vita_continua_arae_r4.py"),
    )).expanduser()
    presentation = _Presentation(script, pipeline)
    presence = None
    presence_root = None
    configured_presence = os.environ.get("ARA_VITA_PRESENCE_REGISTRY")
    default_presence = Path(__file__).resolve().parent / "ara_presence/assets/presence.json"
    manifest = Path(configured_presence).expanduser() if configured_presence else default_presence
    if manifest.is_file():
        try:
            presence = PresenceRegistry.load(manifest)
            presence_root = manifest.parent
        except (OSError, ValueError) as exc:
            # A bad optional library must never prevent the cognition dashboard from starting.
            print(f"Vita presence registry unavailable: {type(exc).__name__}", file=sys.stderr)
    try:
        idle = _playback(_asset("ARA_VITA_IDLE_VIDEO", "forma", "render/samples/ara-cream.mp4"), "video/mp4")
    except (OSError, ValueError):
        idle = None
    return create_app(
        pipeline=pipeline, conversation=conversation, events=events,
        artifacts=ArtifactStore(artifact_root, events), channel_session=channel,
        token=token, port=port, synthesize=presentation.synthesize, idle=idle,
        render=presentation.render if os.environ.get("ARA_VITA_MUSETALK") == "1" else None,
        presence=presence, presence_root=presence_root,
    )


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    token = os.environ.get("ARA_VITA_TOKEN", "")
    if not token or not all(33 <= ord(character) <= 126 for character in token):
        parser.error("Set ARA_VITA_TOKEN to a private ASCII token without spaces")
    os.umask(0o077)
    uvicorn.run(build_app(token=token, port=args.port), host="127.0.0.1", port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
