import base64
import importlib
import inspect

import pytest

from ara_mcp.ara_runtime.client import RuntimeClient


class Response:
    def __init__(self, payload, status=200): self.payload, self.status_code, self.text = payload, status, str(payload)
    def raise_for_status(self):
        if self.status_code >= 400: raise RuntimeError(f"HTTP {self.status_code}")
    def json(self): return self.payload


class HTTP:
    def __init__(self): self.calls = []
    def get(self, url, timeout): self.calls.append(("get", url)); return Response({"ok": True})
    def post(self, url, json, timeout): self.calls.append(("post", url, json)); return Response({"reply": "local Ara", "degraded": [], "event_head": "a" * 64})


def test_runtime_client_is_loopback_bounded_and_encodes_media():
    with pytest.raises(ValueError, match="LOOPBACK"):
        RuntimeClient("https://example.com")
    http = HTTP(); client = RuntimeClient("http://127.0.0.1:8134", http=http)
    result = client.turn("r1", "telegram:42", "hello", audio=(b"voice", "audio/ogg", "uploaded"), speak=False)
    payload = http.calls[-1][2]
    assert result["reply"] == "local Ara"
    assert base64.b64decode(payload["audio"]["base64"]) == b"voice"
    assert payload["session_id"] == "telegram:42"


def test_bridge_routes_owner_to_runtime_without_cloud_spend(monkeypatch):
    bridge = importlib.import_module("ara_mcp.ara_bridge")
    sent, logged = [], []
    class Local:
        def turn(self, *args, **kwargs): return {"reply": "from local runtime", "degraded": []}
    monkeypatch.setattr(bridge, "OWNER", "42")
    monkeypatch.setattr(bridge, "runtime_client", lambda: Local())
    monkeypatch.setattr(bridge, "send_text", sent.append)
    monkeypatch.setattr(bridge.C, "log_message", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(bridge.C, "tg", lambda *a, **k: {})
    monkeypatch.setattr(bridge, "chat", lambda *a, **k: (_ for _ in ()).throw(AssertionError("cloud called")))
    bridge.handle({"update_id": 7, "message": {"chat": {"id": 42, "first_name": "Byron"}, "text": "hello"}})
    assert sent == ["from local runtime"]
    assert any(row[2] == "in" for row in logged)


def test_bridge_ignores_non_owner_before_runtime(monkeypatch):
    bridge = importlib.import_module("ara_mcp.ara_bridge")
    called = []
    monkeypatch.setattr(bridge, "OWNER", "42")
    monkeypatch.setattr(bridge, "runtime_client", lambda: called.append(True))
    monkeypatch.setattr(bridge.C, "log_message", lambda *a, **k: None)
    bridge.handle({"update_id": 8, "message": {"chat": {"id": 99}, "text": "hello"}})
    assert called == []


def test_cloud_caps_remain_only_on_runtime_fallback(monkeypatch):
    bridge = importlib.import_module("ara_mcp.ara_bridge")
    monkeypatch.setattr(bridge, "CLOUD_FALLBACK_ENABLED", True)
    class Down:
        def turn(self, *args, **kwargs): raise RuntimeError("down")
    sent = []
    monkeypatch.setattr(bridge, "OWNER", "42")
    monkeypatch.setattr(bridge, "runtime_client", lambda: Down())
    monkeypatch.setattr(bridge.C, "log_message", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "replies_last_hour", lambda: bridge.RATE_PER_HOUR)
    monkeypatch.setattr(bridge.C, "kv_get", lambda *a: "never")
    monkeypatch.setattr(bridge.C, "kv_set", lambda *a: None)
    monkeypatch.setattr(bridge, "send_text", sent.append)
    monkeypatch.setattr(bridge, "chat", lambda *a, **k: (_ for _ in ()).throw(AssertionError("cap bypassed")))
    bridge.handle({"update_id": 9, "message": {"chat": {"id": 42}, "text": "hello"}})
    assert sent and "hourly cap" in sent[0]


def test_runtime_failure_does_not_use_cloud_without_explicit_opt_in(monkeypatch):
    bridge = importlib.import_module("ara_mcp.ara_bridge")
    class Down:
        def turn(self, *args, **kwargs): raise RuntimeError("down")
    cloud = []
    monkeypatch.setattr(bridge, "OWNER", "42")
    monkeypatch.setattr(bridge, "CLOUD_FALLBACK_ENABLED", False)
    monkeypatch.setattr(bridge, "runtime_client", lambda: Down())
    monkeypatch.setattr(bridge.C, "log_message", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "chat", lambda *a, **k: cloud.append(True))
    bridge.handle({"update_id": 10, "message": {"chat": {"id": 42}, "text": "private"}})
    assert cloud == []


def test_non_owner_media_is_not_downloaded(monkeypatch):
    bridge = importlib.import_module("ara_mcp.ara_bridge")
    monkeypatch.setattr(bridge, "OWNER", "42")
    monkeypatch.setattr(bridge.C, "log_message", lambda *a, **k: None)
    monkeypatch.setattr(bridge.C, "tg_download", lambda *_: (_ for _ in ()).throw(AssertionError("downloaded")))
    bridge.handle({"update_id": 11, "message": {"chat": {"id": 99}, "voice": {"file_id": "secret"}}})


def test_bridge_remains_only_poller_and_mcp_tools_are_explicit():
    bridge = inspect.getsource(importlib.import_module("ara_mcp.ara_bridge"))
    mcp = open("ara_mcp/ara_mcp.py", encoding="utf-8").read()
    assert bridge.count('"getUpdates"') == 1
    assert '"getUpdates"' not in mcp
    assert "send_telegram" in mcp and "ara_health" in mcp and "ara_turn" in mcp
    assert "TELEGRAM_TOKEN" not in inspect.getsource(importlib.import_module("ara_mcp.ara_runtime.client"))
