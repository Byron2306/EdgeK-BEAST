"""Validated configuration for Ara's local runtime."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


def _path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _marker(home: Path, name: str) -> Path:
    marker = home / name
    try:
        value = marker.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError(f"MARKER_UNAVAILABLE: {marker}") from exc
    if not value:
        raise ValueError(f"MARKER_EMPTY: {marker}")
    return _path(value)


def _integer(env: Mapping[str, str], name: str, default: int, minimum: int, maximum: int) -> int:
    raw = env.get(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"INVALID_INTEGER: {name}") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"INTEGER_OUT_OF_RANGE: {name}")
    return value


def _boolean(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name, str(default)).strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"INVALID_BOOLEAN: {name}")


@dataclass(frozen=True)
class RuntimeConfig:
    identity_root: Path
    historical_memory_root: Path
    runtime_db: Path
    media_root: Path
    ollama_url: str
    comfy_url: str
    tts_url: str
    conversation_model: str
    vision_model: str
    api_host: str
    api_port: int
    raw_retention_days: int
    appearance_enabled: bool

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "RuntimeConfig":
        home = _path(env.get("HOME", str(Path.home())))
        identity_root = (
            _path(env["ARA_IDENTITY_ROOT"])
            if "ARA_IDENTITY_ROOT" in env
            else _marker(home, "sensorium-current-ara")
        )
        historical_root = (
            _path(env["ARA_HISTORICAL_MEMORY_ROOT"])
            if "ARA_HISTORICAL_MEMORY_ROOT" in env
            else _marker(home, "memoria-current-protecta")
        )
        host = env.get("ARA_RUNTIME_HOST", "127.0.0.1").strip()
        if host != "127.0.0.1":
            raise ValueError("RUNTIME_HOST_MUST_BE_LOOPBACK")
        return cls(
            identity_root=identity_root,
            historical_memory_root=historical_root,
            runtime_db=_path(env.get("ARA_RUNTIME_DB", str(home / ".config/ara_mcp/ara.db"))),
            media_root=_path(env.get("ARA_MEDIA_ROOT", str(home / ".local/share/ara-runtime/media"))),
            ollama_url=env.get("ARA_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/"),
            comfy_url=env.get("ARA_COMFY_URL", "http://127.0.0.1:8188").rstrip("/"),
            tts_url=env.get("ARA_TTS_URL", "http://127.0.0.1:8133").rstrip("/"),
            conversation_model=env.get("ARA_LOCAL_MODEL", "lilith-stheno:8b"),
            vision_model=env.get("ARA_LOCAL_VISION_MODEL", "qwen2.5vl:3b"),
            api_host=host,
            api_port=_integer(env, "ARA_RUNTIME_PORT", 8134, 1, 65535),
            raw_retention_days=_integer(env, "ARA_RAW_RETENTION_DAYS", 7, 1, 365),
            appearance_enabled=_boolean(env, "ARA_APPEARANCE_ENABLED", True),
        )
