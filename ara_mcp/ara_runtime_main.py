#!/usr/bin/env python3
"""Build and serve Ara's single native local runtime."""

from __future__ import annotations

import asyncio
import base64
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ara_mcp.ara_runtime.appearance import AppearanceService
from ara_mcp.ara_runtime.cognition import CognitionService
from ara_mcp.ara_runtime.config import RuntimeConfig
from ara_mcp.ara_runtime.controller import RuntimeController
from ara_mcp.ara_runtime.events import EventStore
from ara_mcp.ara_runtime.identity import IdentityStore
from ara_mcp.ara_runtime.memory import HistoricalMemory, MemoryService
from ara_mcp.ara_runtime.sensors import SensorService
from ara_mcp.ara_runtime.vision import VisionService
from ara_mcp.ara_runtime.web import create_app


def _marker(home: Path, name: str) -> Path | None:
    path = home / name
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return Path(value).expanduser().resolve() if value else None


def build_controller(config: RuntimeConfig) -> RuntimeController:
    import requests
    events = EventStore(config.runtime_db)
    events.initialize()
    identity = IdentityStore(config.identity_root)
    home = Path(os.environ.get("HOME", str(Path.home()))).expanduser().resolve()
    historical = HistoricalMemory(
        config.historical_memory_root,
        _marker(home, "memoria-current-crystallis"),
        _marker(home, "memoria-current-vectoris"),
    )
    memory = MemoryService(historical, events)
    sensors = SensorService(config.media_root, retention_days=config.raw_retention_days, pinned=events.is_media_pinned)
    vision = VisionService(config.ollama_url, config.vision_model)
    cognition = CognitionService(config.ollama_url, config.conversation_model)
    def local_tts(text: str) -> dict[str, str]:
        response = requests.post(
            f"{config.tts_url}/tts",
            data={"text": text, "voice_url": os.environ.get("POCKET_VOICE", "jane")},
            timeout=120,
        )
        response.raise_for_status()
        return {
            "backend": f"local:{os.environ.get('POCKET_VOICE', 'jane')}",
            "mime": response.headers.get("content-type", "audio/wav").split(";", 1)[0],
            "base64": base64.b64encode(response.content).decode("ascii"),
        }
    comfy_root = Path(os.environ.get("ARA_COMFY_ROOT", "/data/byron/lilith-local/runtime/ComfyUI")).expanduser().resolve()
    try:
        forma = identity.verify().projection["profile"]["FORMA"]
    except Exception:
        forma = {}
    appearance = AppearanceService(
        config.comfy_url,
        comfy_root / "input",
        comfy_root / "output",
        forma,
        enabled=config.appearance_enabled,
        model_root=comfy_root / "models",
    ) if config.appearance_enabled else None
    return RuntimeController(identity, memory, sensors, vision, cognition, events, tts=local_tts, appearance=appearance)


def build_app(config: RuntimeConfig):
    controller = build_controller(config)

    @asynccontextmanager
    async def lifespan(app):
        async def retention_loop():
            from datetime import datetime, timezone
            while True:
                await asyncio.sleep(6 * 60 * 60)
                await asyncio.to_thread(controller.sensors.cleanup, datetime.now(timezone.utc))
        task = asyncio.create_task(retention_loop())
        try:
            yield
        finally:
            task.cancel()

    app = create_app(controller)
    app.router.lifespan_context = lifespan
    app.state.controller = controller
    return app


def main() -> None:
    import uvicorn
    config = RuntimeConfig.from_env(os.environ)
    uvicorn.run(build_app(config), host=config.api_host, port=config.api_port, log_level="info")


if __name__ == "__main__":
    main()
