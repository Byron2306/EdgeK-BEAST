import importlib
import subprocess
from pathlib import Path

from ara_mcp.ara_runtime.config import RuntimeConfig


def test_runtime_entrypoint_builds_one_controller_and_loopback_app(tmp_path, monkeypatch):
    runtime = importlib.import_module("ara_mcp.ara_runtime_main")
    calls = []
    sentinel = object()
    monkeypatch.setattr(runtime, "build_controller", lambda config: calls.append(config) or sentinel)
    config = RuntimeConfig(
        identity_root=tmp_path / "identity", historical_memory_root=tmp_path / "memory", runtime_db=tmp_path / "ara.db",
        media_root=tmp_path / "media", ollama_url="http://127.0.0.1:11434", comfy_url="http://127.0.0.1:8188",
        tts_url="http://127.0.0.1:8133", conversation_model="local", vision_model="vision", api_host="127.0.0.1",
        api_port=8134, raw_retention_days=7, appearance_enabled=True,
    )
    app = runtime.build_app(config)
    assert calls == [config] and app.state.controller is sentinel and app.state.bind_host == "127.0.0.1"


def test_service_unit_is_loopback_and_security_scoped():
    unit = Path("ara_mcp/systemd/ara-runtime.service").read_text()
    assert "127.0.0.1" in unit and "UMask=0077" in unit
    assert "ara_runtime_main.py" in unit
    assert "WantedBy=default.target" in unit


def test_operator_documentation_covers_boundaries_and_rollback():
    text = Path("ara_mcp/README-RUNTIME.md").read_text()
    for phrase in ("retention", "canon", "identity", "backup", "rollback", "127.0.0.1:8134"):
        assert phrase.lower() in text.lower()


def test_runtime_entrypoint_imports_from_service_working_directory():
    result = subprocess.run(
        [
            "/home/byron/sapientia-tongue/venv/bin/python",
            "-c",
            "import runpy; runpy.run_path('ara_runtime_main.py', run_name='ara_runtime_import_probe')",
        ],
        cwd="ara_mcp",
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
