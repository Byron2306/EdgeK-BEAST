import base64
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from types import SimpleNamespace

from starlette.testclient import TestClient

from ara_mcp.ara_runtime.web import create_app


class Events:
    def __init__(self): self.pinned = []
    def pin_media(self, digest): self.pinned.append(digest); return SimpleNamespace(hash="e" * 64)


class Appearance:
    def status(self, job): return SimpleNamespace(job_id=job, state="completed", canonical=False, image_sha256="a" * 64)
    def cancel(self, job): return job == "known"


class Controller:
    def __init__(self): self.requests = []; self.events = Events(); self.appearance = Appearance(); self.links = []; self.barrier = None
    def health(self): return SimpleNamespace(ok=False, identity_usable=False, event_chain_usable=True, event_head="f" * 64, details={"identity": {"error": "bad"}})
    def turn(self, request):
        self.requests.append(request)
        if self.barrier: self.barrier.wait(timeout=2)
        return SimpleNamespace(reply="Hello", transcript="heard" if request.audio else None, observation="A desk may be visible" if request.image else None, memory_refs=(), visual_refs=(), appearance_job=None, degraded=(), event_head="b" * 64, provenance={"model": "local", "model_digest": "d" * 64})
    def continue_session(self, source, target): self.links.append((source, target)); return SimpleNamespace(hash="c" * 64)


def client():
    controller = Controller(); return controller, TestClient(create_app(controller))


def test_health_and_session_expose_no_secrets():
    controller, web = client()
    health = web.get("/health")
    assert health.status_code == 503 and health.json()["identity_usable"] is False
    assert "token" not in health.text.lower() and "api_key" not in health.text.lower()
    session = web.post("/api/session").json()["session_id"]
    assert session.startswith("local:")


def test_text_voice_and_camera_turns_decode_bounded_base64():
    controller, web = client()
    text = web.post("/api/turn", json={"session_id": "local:a", "request_id": "1", "text": "hi", "speak": True})
    assert text.status_code == 200 and text.json()["reply"] == "Hello" and controller.requests[-1].speak
    voice = web.post("/api/turn", json={"session_id": "local:a", "request_id": "2", "audio": {"base64": base64.b64encode(b"RIFF0000WAVEaudio").decode(), "mime": "audio/wav", "source": "live_capture"}, "speak": True})
    assert voice.json()["transcript"] == "heard"
    image = web.post("/api/turn", json={"session_id": "local:a", "request_id": "3", "image": {"base64": base64.b64encode(b"\x89PNG\r\n\x1a\npixels").decode(), "mime": "image/png", "source": "live_capture"}})
    assert image.json()["observation"].startswith("A desk")


def test_json_base64_and_text_limits_are_rejected_before_decode():
    _, web = client()
    assert web.post("/api/turn", content=b"{" + b"x" * (46 * 1024 * 1024), headers={"content-type": "application/json"}).status_code == 413
    huge_encoded = "A" * ((20 * 1024 * 1024 * 4 // 3) + 20)
    response = web.post("/api/turn", json={"session_id": "local:a", "request_id": "x", "audio": {"base64": huge_encoded, "mime": "audio/wav", "source": "uploaded"}})
    assert response.status_code == 413
    assert web.post("/api/turn", json={"session_id": "local:a", "request_id": "x", "text": "x" * 4001}).status_code == 422


def test_render_pin_and_continue_endpoints():
    controller, web = client()
    assert web.get("/api/render/job1").json()["canonical"] is False
    assert web.post("/api/render/known/cancel").json()["cancelled"] is True
    digest = "a" * 64
    assert web.post(f"/api/media/{digest}/pin").json()["event_head"] == "e" * 64
    assert web.post("/api/session/continue", json={"source": "telegram:1", "target": "local:1"}).status_code == 200
    assert controller.links == [("telegram:1", "local:1")]


def test_origin_forwarding_and_path_traversal_are_rejected():
    _, web = client()
    assert web.get("/health", headers={"origin": "https://evil.example"}).status_code == 403
    assert web.get("/health", headers={"x-forwarded-for": "8.8.8.8"}).status_code == 403
    assert web.get("/api/render/..%2Fsecret").status_code in {403, 404}
    assert web.post("/api/media/not-a-hash/pin").status_code == 422


def test_static_ui_contains_explicit_capture_and_local_labels():
    _, web = client()
    html = web.get("/").text
    script = web.get("/static/ara.js").text
    assert "Push to talk" in html and "Camera snapshot" in html and "Local processing" in html
    assert "MediaRecorder" in script and "getUserMedia" in script
    assert "stopTracks" in script


def test_simultaneous_local_sessions_are_not_globally_serialized():
    controller, web = client(); controller.barrier = threading.Barrier(2)
    def send(index): return web.post("/api/turn", json={"session_id": f"local:{index}", "request_id": str(index), "text": "hi"}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(send, range(2))) == [200, 200]


def test_animation_requires_explicit_speech_and_animation(monkeypatch):
    controller, web = client()
    turn = controller.turn
    def with_audio(request):
        result = turn(request)
        result.speech = {"base64": "AAAA", "mime": "audio/wav"}
        return result

    controller.turn = with_audio
    def animate(controller, body, payload):
        payload["animation"] = "clip"
        return "ready"

    monkeypatch.setattr("ara_mcp.ara_runtime.web.animate", animate)
    for i, (speak, enabled) in enumerate([(True, False), (False, True), (True, True)]):
        response = web.post("/api/turn", json={"session_id": "local:a", "request_id": str(i),
                             "text": "hi", "speak": speak, "animate": enabled})
        assert response.status_code == 200
        assert ("animation" in response.json()) == (speak and enabled)
