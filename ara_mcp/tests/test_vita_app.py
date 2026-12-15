from __future__ import annotations

import asyncio
import base64
import io
import json
import shutil
import subprocess
import threading
import time
import wave
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PIL import Image
from starlette.testclient import TestClient

from ara_mcp.ara_conversation import ConversationResult, ConversationService, SensoryEvidence
from ara_mcp.ara_runtime.events import EventStore
from ara_mcp.ara_sensorium.artifacts import ArtifactStore
from ara_mcp.ara_sensorium.media import validate_media
from ara_mcp.ara_sensorium.pipeline import FullPerceptionPipeline, PerceptionResult
from ara_mcp.ara_sensorium.scheduler import StageScheduler
from ara_mcp.ara_vita import app as vita_app
from ara_mcp.ara_vita.app import create_app
from ara_mcp.ara_vita.state import Playback, ProgressScheduler, progress_reporter, report_progress


ORIGIN = "http://127.0.0.1:8790"
TOKEN = "test-dashboard-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SUBMIT = {**AUTH, "Origin": ORIGIN}
SCOPE = "companion:vita"
CHANNEL = "dashboard:vita"
TELEGRAM = "telegram:42"


class Perception:
    def __init__(self):
        self.calls = []
        self.degraded = ()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def run(self, media, text, workdir):
        self.calls.append((media, text, workdir))
        if media is None:
            return PerceptionResult(SensoryEvidence(), (), {}, ())
        try:
            receipt = validate_media(media)
        except ValueError as exc:
            return PerceptionResult(SensoryEvidence(), (f"media_invalid:{exc}",), {}, ())
        report_progress("listening" if receipt.kind == "audio" else "seeing")
        self.entered.set()
        assert self.release.wait(5)
        evidence = SensoryEvidence(
            transcript="Sound in the clip" if receipt.kind == "audio" else "",
            acoustic={"duration_s": receipt.duration_s} if receipt.kind == "audio" else None,
            visual=({"frames": [{"frame_sha256": "a" * 64}], "private_path": "/private/raw.png"},)
            if receipt.kind != "audio" else (),
            media=(receipt.compact(),),
        )
        return PerceptionResult(evidence, self.degraded, {}, ())


class Conversation:
    scope_session = SCOPE

    def __init__(self):
        self.calls = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def respond(self, request):
        self.calls.append(request)
        report_progress("thinking")
        self.entered.set()
        assert self.release.wait(5)
        return ConversationResult("I received it.", "local", "fake", ("cloud",), (), None)


class FakeArtifacts:
    def __init__(self, store):
        self.store = store

    def begin(self, request_id):
        actual = self.store.begin(request_id)
        return FakeTurnArtifacts(actual)

    def cleanup(self, now):
        return self.store.cleanup(now)


class FakeTurnArtifacts:
    def __init__(self, actual):
        self.actual = actual
        self.root = actual.root

    def record(self, result):
        # Fake observations have no genuine scheduler seal.
        return self.actual.record(PerceptionResult(SensoryEvidence(), (), {}, ()))


@pytest.fixture
def deps(tmp_path):
    events = EventStore(tmp_path / "events.sqlite")
    events.initialize()
    events.link_sessions(CHANNEL, SCOPE)
    events.link_sessions(TELEGRAM, SCOPE)
    store = ArtifactStore(tmp_path / "perception-private", events)
    return events, store, Perception(), Conversation()


def build(deps, **overrides):
    events, artifacts, pipeline, conversation = deps
    return create_app(**{
        "pipeline": pipeline, "conversation": conversation, "artifacts": FakeArtifacts(artifacts),
        "events": events, "channel_session": CHANNEL, "token": TOKEN, **overrides,
    })


def client_for(app, **kwargs):
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 45678), **kwargs)


def state(client):
    response = client.get("/api/state", headers=AUTH)
    assert response.status_code == 200
    return response.json()


def wait_turn(client, turn_id, phase=None, done=False):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        for turn in state(client)["turns"]:
            if turn["id"] == turn_id and (
                (phase is None or turn["phase"] == phase)
                and (not done or turn["phase"] in ("complete", "failed"))
            ):
                return turn
        time.sleep(0.01)
    pytest.fail(f"Turn {turn_id} did not reach {phase}: {state(client)}")


def submit(client, payload):
    response = client.post("/api/turn", json=payload, headers=SUBMIT)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def attachment(mime, data):
    return {"mime": mime, "base64": base64.b64encode(data).decode("ascii")}


def still(fmt):
    data = io.BytesIO()
    Image.new("RGB", (12, 8), "chocolate").save(data, format=fmt)
    return data.getvalue()


def wav():
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x10\x00" * 800)
    return output.getvalue()


@pytest.fixture(scope="module")
def mp4(tmp_path_factory):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe required")
    path = tmp_path_factory.mktemp("vita-video") / "fixture.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         "testsrc2=size=32x32:rate=5:duration=0.4", "-c:v", "libx264", str(path)],
        check=True, timeout=10,
    )
    return path.read_bytes()


@pytest.mark.parametrize(("mime", "fmt"), [("image/jpeg", "JPEG"), ("image/png", "PNG"), ("image/webp", "WEBP")])
def test_still_attaches_without_text(deps, mime, fmt):
    with client_for(build(deps)) as client:
        turn = wait_turn(client, submit(client, {"attachments": [attachment(mime, still(fmt))]}), done=True)
    assert turn["phase"] == "complete"
    request, = deps[3].calls
    assert request.text == ""
    assert request.evidence.media[0]["mime"] == mime
    assert request.evidence.media[0]["source"] == "uploaded"
    assert request.evidence.visual


def test_audio_and_caption(deps):
    with client_for(build(deps)) as client:
        turn_id = submit(client, {"text": "Listen to this", "attachments": [attachment("audio/wav", wav())]})
        assert wait_turn(client, turn_id, done=True)["reply"] == "I received it."
    request, = deps[3].calls
    assert request.text == "Listen to this"
    assert request.evidence.transcript == "Sound in the clip"
    assert request.scope_session == SCOPE
    assert request.channel_session == CHANNEL


def test_video_without_caption(deps, mp4):
    with client_for(build(deps)) as client:
        turn_id = submit(client, {"attachments": [attachment("video/mp4", mp4)]})
        assert wait_turn(client, turn_id, done=True)["phase"] == "complete"
    assert deps[3].calls[0].evidence.media[0]["kind"] == "video"


def test_text_only_and_shared_continuity(deps):
    with client_for(build(deps)) as client:
        assert state(client)["continuity"] == "shared"
        turn = wait_turn(client, submit(client, {"text": "Hello"}), done=True)
        assert turn["phases"] == ["queued", "remembering", "thinking", "complete"]
    assert deps[2].calls == []
    assert deps[3].calls[0].evidence == SensoryEvidence()


def test_schema_rejects_two_empty_bad_base64_and_unknown_fields(deps):
    item = attachment("image/png", still("PNG"))
    with client_for(build(deps)) as client:
        for payload, code in [
            ({"attachments": [item, item]}, "ONE_ATTACHMENT_ONLY"),
            ({"attachments": [], "text": "  "}, "EMPTY_TURN"),
            ({"attachments": [{"mime": "image/png", "base64": "a====!"}]}, "INVALID_BASE64"),
            ({"text": "Hello", "audio": item}, "INVALID_TURN"),
            ({"text": "Hello", "request_id": "../bad"}, "INVALID_REQUEST_ID"),
        ]:
            response = client.post("/api/turn", headers=SUBMIT, json=payload)
            assert response.status_code == 422
            assert response.json()["error"] == code
    assert not deps[2].calls
    assert not deps[3].calls


def test_magic_and_media_duration_rejected_before_cognition(deps):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\0\0" * 8000 * 13)
    with client_for(build(deps)) as client:
        for item, error in [
            (attachment("image/jpeg", still("PNG")), "MIME_MAGIC_MISMATCH"),
            (attachment("audio/wav", output.getvalue()), "MEDIA_DURATION_EXCEEDED"),
        ]:
            turn_id = submit(client, {"text": "Read this", "attachments": [item]})
            assert wait_turn(client, turn_id, phase="failed")["error"] == error
    assert not deps[3].calls


def test_image_size_and_chunked_body_are_bounded(deps, monkeypatch):
    monkeypatch.setattr(vita_app, "MAX_IMAGE_BYTES", 8)
    monkeypatch.setattr(vita_app, "_MAX_BODY", 500)
    with client_for(build(deps)) as client:
        image = client.post("/api/turn", headers=SUBMIT, json={
            "attachment": attachment("image/png", still("PNG")),
        })
        assert (image.status_code, image.json()["error"]) == (413, "MEDIA_TOO_LARGE")
        body = iter([b'{"text":"', b"x" * 300, b"x" * 300, b'"}'])
        chunked = client.post(
            "/api/turn", headers={**SUBMIT, "Content-Type": "application/json"}, content=body,
        )
        assert (chunked.status_code, chunked.json()["error"]) == (413, "REQUEST_TOO_LARGE")
    assert not deps[2].calls and not deps[3].calls


def test_loopback_origin_and_token(deps):
    app = build(deps)
    with client_for(app) as client:
        assert TOKEN not in client.get("/").text
        assert client.get("/api/state").status_code == 403
        assert client.get("/api/state", headers={"Authorization": "Bearer wrong"}).status_code == 403
        for origin in ("http://evil.example", "http://localhost:8790", "null", ""):
            assert client.post("/api/turn", headers={**AUTH, "Origin": origin}, json={"text": "No"}).status_code == 403
        assert client.post("/api/turn", headers=AUTH, json={"text": "No"}).status_code == 403
        assert client.post("/api/turn", headers={"Origin": ORIGIN}, json={"text": "No"}).status_code == 403
        assert client.get("/api/state", headers={**AUTH, "Origin": "http://evil.example"}).status_code == 403
        assert client.get("/api/state", headers={**AUTH, "Host": "evil.example"}).status_code == 403
        assert client.get("/api/state", headers={**AUTH, "Host": "["}).status_code == 403
        assert client.get("/api/state", headers={**AUTH, "X-Forwarded-For": "192.0.2.22"}).status_code == 403
    with TestClient(app, base_url=ORIGIN, client=("192.0.2.22", 45678)) as remote:
        assert remote.get("/api/state", headers=AUTH).status_code == 403
    assert not deps[3].calls


def test_progress_degradation_busy_and_path_privacy(deps):
    events, store, perception, conversation = deps
    perception.degraded = ("sight_depth_timeout", "sight_attention_failed:/private/process.log")
    perception.release.clear()
    conversation.release.clear()
    with client_for(build(deps)) as client:
        turn_id = submit(client, {"attachments": [attachment("image/png", still("PNG"))]})
        try:
            assert perception.entered.wait(5)
            assert wait_turn(client, turn_id, phase="seeing")["phases"] == ["queued", "validating", "seeing"]
            assert client.post("/api/turn", headers=SUBMIT, json={"text": "Another"}).status_code == 409
            assert not conversation.calls
            perception.release.set()
            assert conversation.entered.wait(5)
            assert wait_turn(client, turn_id, phase="thinking")["degraded"] == [
                "sight_depth_timeout", "sight_attention_failed",
            ]
        finally:
            perception.release.set()
            conversation.release.set()
        turn = wait_turn(client, turn_id, phase="complete")
        assert turn["phases"] == ["queued", "validating", "seeing", "integrating", "remembering", "thinking", "complete"]
        assert turn["degraded"] == ["sight_depth_timeout", "sight_attention_failed", "cloud"]
        rendered = client.get("/api/state", headers=AUTH).text
    assert str(store.root) not in rendered and "/private/" not in rendered
    receipt, = [event for event in events.session_context(CHANNEL, 10) if event.kind == "perception_completed"]
    assert receipt.body["request_id"] == turn_id
    assert receipt.body["observation"]["visual"]["frame_sha256"] == ("a" * 64,)
    assert len(receipt.body["manifest_sha256"]) == 64
    assert "/private/" not in str(receipt.body)


def test_combined_progress_publishes_both_senses_in_one_update(monkeypatch):
    names = ("hearing_cpu", "hearing_asr", "sight_selection")
    seen = []

    def run(_scheduler, _stages, _fence, **_options):
        assert seen == [("listening_and_seeing", names)]
        return {}

    monkeypatch.setattr(StageScheduler, "run", run)
    reset = progress_reporter.set(lambda phase, stages: seen.append((phase, stages)))
    try:
        ProgressScheduler().run([SimpleNamespace(name=name) for name in names], None)
    finally:
        progress_reporter.reset(reset)


def test_disconnect_after_request_body_does_not_cancel_shared_turn(deps):
    conversation = deps[3]
    app = build(deps)

    async def scenario():
        body = json.dumps({"text": "Finish this turn"}).encode()
        events = iter([{"type": "http.request", "body": body}, {"type": "http.disconnect"}])
        response = []

        async def receive():
            return next(events)

        async def send(message):
            if message["type"] == "http.response.start":
                response.append(message["status"])
            else:
                raise OSError("client went away")

        scope = {
            "type": "http", "method": "POST", "path": "/api/turn", "root_path": "",
            "scheme": "http", "query_string": b"", "client": ("127.0.0.1", 45678),
            "headers": [(b"host", b"127.0.0.1:8790"), (b"content-type", b"application/json"),
                        (b"origin", ORIGIN.encode()), (b"authorization", AUTH["Authorization"].encode())],
        }
        with pytest.raises(OSError, match="client went away"):
            await app(scope, receive, send)
        assert response == [202]
        async with app.router.lifespan_context(app):
            async with asyncio.timeout(5):
                while not conversation.calls or app.state.vita.snapshot("shared")["active"] is not None:
                    await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert conversation.calls[0].text == "Finish this turn"


def test_lost_ack_retry_reconciles_one_persisted_turn(deps, tmp_path):
    events, _, perception, _ = deps
    prompts = []

    def cloud(messages):
        prompts.append(messages)
        return "This is the original reply.", {"model": "fake"}

    perception.degraded = ("hearing_asr_timeout",)
    conversation = ConversationService(
        events=events, scope_session=SCOPE, cloud_chat=cloud, local_turn=None, local_status=None,
        recall=lambda *a, **kw: {"hits": []}, lock_root=tmp_path / "locks", notes=lambda: (),
        style_path=tmp_path / "style.json", clock=lambda: datetime.now(timezone.utc),
    )
    turn_id = "ab" * 16
    payload = {"request_id": turn_id, "text": "Listen to this", "attachment": attachment("audio/wav", wav())}
    app = build(deps, conversation=conversation)

    async def drop_ack():
        body = json.dumps(payload).encode()

        async def receive():
            return {"type": "http.request", "body": body}

        async def send(message):
            assert message["type"] == "http.response.start"
            assert message["status"] == 202
            raise OSError("submission acknowledgment lost")

        scope = {
            "type": "http", "method": "POST", "path": "/api/turn", "root_path": "",
            "scheme": "http", "query_string": b"", "client": ("127.0.0.1", 45678),
            "headers": [(b"host", b"127.0.0.1:8790"), (b"content-type", b"application/json"),
                        (b"origin", ORIGIN.encode()), (b"authorization", AUTH["Authorization"].encode())],
        }
        with pytest.raises(OSError, match="submission acknowledgment lost"):
            await app(scope, receive, send)

    def assert_conflict(client, altered):
        response = client.post("/api/turn", json={**payload, **altered}, headers=SUBMIT)
        assert (response.status_code, response.json()) == (409, {"error": "REQUEST_ID_CONFLICT"})

    perception.release.clear()
    with client_for(app) as client:
        try:
            client.portal.call(drop_ack)
            assert perception.entered.wait(5)
            assert submit(client, payload) == turn_id
            assert_conflict(client, {"text": "Different caption"})
            assert_conflict(client, {"attachment": attachment("audio/wav", wav().replace(b"\x10", b"\x11"))})
        finally:
            perception.release.set()
        original = wait_turn(client, turn_id, phase="complete")
        assert original["reply"] == "This is the original reply."
        assert submit(client, payload) == turn_id
        assert wait_turn(client, turn_id, phase="complete") == original

    with client_for(build(deps, conversation=conversation)) as restarted:
        assert_conflict(restarted, {"text": "Different caption"})
        assert submit(restarted, payload) == turn_id
        restored = wait_turn(restarted, turn_id, phase="complete")
        assert restored["reply"] == original["reply"]
        assert restored["degraded"] == original["degraded"] == ["hearing_asr_timeout"]

    assert len(prompts) == len(perception.calls) == 1
    kinds = [event.kind for event in events.session_context(CHANNEL, 20)]
    for kind in ("turn_submitted", "user_message", "assistant_message", "turn_completed", "perception_completed"):
        assert kinds.count(kind) == 1


def test_playback_ready_before_video_and_authorized_ranges(deps, mp4):
    started = threading.Event()
    release = threading.Event()
    audio = Playback(wav(), "audio/wav")

    def synthesize(reply):
        assert reply == "I received it."
        return audio

    def render(reply, sound):
        assert reply == "I received it." and sound == audio
        started.set()
        assert release.wait(5)
        return Playback(mp4, "video/mp4")

    with client_for(build(deps, synthesize=synthesize, render=render)) as client:
        turn_id = submit(client, {"text": "Hello"})
        audio_url, video_url = (f"/turn/{turn_id}/{kind}" for kind in ("audio", "video"))
        try:
            assert started.wait(5)
            assert wait_turn(client, turn_id, phase="rendering")["audio"] == audio_url
            assert client.get(video_url, headers=AUTH).status_code == 404
            assert client.get(audio_url).status_code == 403
            assert client.get(audio_url, headers={**AUTH, "Origin": "http://evil.example"}).status_code == 403
            part = client.get(audio_url, headers={**AUTH, "Range": "bytes=0-3"})
            assert (part.status_code, part.content) == (206, b"RIFF")
            assert part.headers["content-range"] == f"bytes 0-3/{len(audio.data)}"
            assert client.get(audio_url, headers={**AUTH, "Range": "bytes=1000000-"}).status_code == 416
            assert client.get(audio_url, headers=AUTH).content == audio.data
            assert client.get(f"/turn/{turn_id}%2f../audio", headers=AUTH).status_code == 404
            assert client.get("/turn/manifest.json/audio", headers=AUTH).status_code == 404
        finally:
            release.set()
        assert wait_turn(client, turn_id, phase="complete")["video"] == video_url
        response = client.get(video_url, headers=AUTH)
        assert response.content == mp4 and response.headers["content-type"] == "video/mp4"


def test_real_pipeline_artifact_store_and_shared_service(deps, tmp_path):
    events, _, _, _ = deps
    clock = datetime.now(timezone.utc)
    store = ArtifactStore(tmp_path / "real-perception", events, clock=lambda: clock)
    prompts = []

    def cloud(messages):
        prompts.append(messages)
        return "I can see the upload.", {"model": "fake"}

    events.append_external_turn_once(TELEGRAM, "old", "A fact from Telegram", "I remember that.", source="cloud")
    service = ConversationService(
        events=events, scope_session=SCOPE, cloud_chat=cloud, local_turn=None, local_status=None,
        recall=lambda *a, **kw: {"hits": []}, lock_root=tmp_path / "locks", notes=lambda: (),
        style_path=tmp_path / "style.json", clock=lambda: clock,
    )
    pipeline = FullPerceptionPipeline(hearing=object(), sight=object(), scheduler=ProgressScheduler())
    with client_for(build(deps, artifacts=store, pipeline=pipeline, conversation=service)) as client:
        turn_id = submit(client, {"attachments": [attachment("image/png", still("PNG"))]})
        assert wait_turn(client, turn_id, phase="complete")["reply"] == "I can see the upload."
    assert any(message["content"] == "A fact from Telegram" for message in prompts[0])
    assert (store.root / turn_id / "manifest.json").is_file()
    assert store.cleanup(clock + timedelta(days=7)).deleted == (turn_id,)
    assert [event.kind for event in events.session_context(CHANNEL, 10)].count("turn_completed") == 1
    assert any(event.kind == "perception_completed" for event in events.session_context(CHANNEL, 10))
    assert events.verify_chain().seq > 0
