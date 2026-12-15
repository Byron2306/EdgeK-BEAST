"""Loopback HTTP adapter for Full Perception and the shared conversation service."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from ara_mcp.ara_conversation import ConversationRequest, ConversationService, SensoryEvidence
from ara_mcp.ara_runtime.events import EventStore, _compact_sensory
from ara_mcp.ara_sensorium.artifacts import ArtifactStore
from ara_mcp.ara_sensorium.contracts import MediaInput
from ara_mcp.ara_sensorium.media import MAX_AUDIO_VIDEO_BYTES, MAX_IMAGE_BYTES, validate_attachment_schema
from ara_mcp.ara_sensorium.pipeline import FullPerceptionPipeline
from ara_mcp.ara_presence.registry import PresenceRegistry, PresenceClip, CANONICAL_LOOP_ID

from .state import Playback, VitaState, progress_reporter

_LOG = logging.getLogger(__name__)
_STATIC = Path(__file__).with_name("static")
_MAX_BODY = 4 * ((MAX_AUDIO_VIDEO_BYTES + 2) // 3) + 32 * 1024
_TURN_ID = re.compile(r"[0-9a-f]{32}")
_RANGE = re.compile(r"bytes=([0-9]{0,20})-([0-9]{0,20})")
_PUBLIC_CODE = re.compile(r"[a-z][a-z0-9_-]{0,79}", re.ASCII)
_MEDIA_ERRORS = frozenset({
    "INVALID_MEDIA", "EMPTY_MEDIA", "INVALID_MEDIA_SOURCE", "UNSUPPORTED_MEDIA_TYPE",
    "MEDIA_TOO_LARGE", "MIME_MAGIC_MISMATCH", "IMAGE_DIMENSIONS_EXCEEDED", "CORRUPT_MEDIA",
    "UNSUPPORTED_MEDIA_CODEC", "MEDIA_DURATION_EXCEEDED",
})
_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self' blob:; media-src 'self' blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=_HEADERS)


class _LocalBoundary:
    def __init__(self, app, *, port: int, token: str):
        self.app = app
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        self.bearer = f"Bearer {token}".encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        try:
            loopback = request.client is not None and ipaddress.ip_address(request.client.host).is_loopback
        except ValueError:
            loopback = False
        hosts = request.headers.getlist("host")
        host = hosts[0].lower() if len(hosts) == 1 else ""
        origins = request.headers.getlist("origin")
        auth = request.headers.getlist("authorization")
        protected = scope["path"] not in {"/", "/static/ara.css", "/static/ara.js"}
        if not loopback or host not in self.hosts or any(
            key in request.headers for key in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto")
        ):
            response = _error("LOOPBACK_ONLY", 403)
        elif (origins or request.method == "POST") and origins != [f"http://{host}"]:
            response = _error("ORIGIN_REJECTED", 403)
        elif protected and (len(auth) != 1 or not hmac.compare_digest(auth[0].encode("latin-1"), self.bearer)):
            response = _error("TOKEN_REQUIRED", 403)
        else:
            await self.app(scope, receive, send)
            return
        await response(scope, receive, send)


def _unique_fields(pairs: list[tuple]) -> dict:
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("INVALID_JSON")
        fields[key] = value
    return fields


async def _read_json(request: Request) -> object:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise ValueError("JSON_REQUIRED")
    declared = request.headers.get("content-length")
    if declared is not None:
        if not re.fullmatch(r"[0-9]{1,20}", declared):
            raise ValueError("INVALID_CONTENT_LENGTH")
        if int(declared) > _MAX_BODY:
            raise OverflowError("REQUEST_TOO_LARGE")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > _MAX_BODY:
            raise OverflowError("REQUEST_TOO_LARGE")
        body.extend(part)
    try:
        return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ValueError("INVALID_JSON") from exc


def _attachment(item: object) -> MediaInput:
    if not isinstance(item, dict) or set(item) != {"mime", "base64"}:
        raise ValueError("INVALID_ATTACHMENT")
    mime, encoded = item["mime"], item["base64"]
    if not isinstance(mime, str) or len(mime) > 64 or not isinstance(encoded, str):
        raise ValueError("INVALID_ATTACHMENT")
    limit = MAX_IMAGE_BYTES if mime.startswith("image/") else MAX_AUDIO_VIDEO_BYTES
    if len(encoded) > 4 * ((limit + 2) // 3):
        raise OverflowError("MEDIA_TOO_LARGE")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("INVALID_BASE64") from exc
    if len(data) > limit:
        raise OverflowError("MEDIA_TOO_LARGE")
    if not data:
        raise ValueError("EMPTY_MEDIA")
    return MediaInput(data, mime, "uploaded")


def _turn_input(payload: object) -> tuple[str, MediaInput | None, str | None, str | None]:
    if not isinstance(payload, dict) or payload.keys() - {"text", "attachments", "attachment", "request_id"}:
        raise ValueError("INVALID_TURN")
    request_id = payload.get("request_id")
    if "request_id" in payload and (not isinstance(request_id, str) or not _TURN_ID.fullmatch(request_id)):
        raise ValueError("INVALID_REQUEST_ID")
    text = payload.get("text", "")
    if not isinstance(text, str) or len(text) > 4000:
        raise ValueError("INVALID_TEXT")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("INVALID_TEXT") from exc
    if "attachment" in payload and "attachments" in payload:
        raise ValueError("ONE_ATTACHMENT_ONLY")
    items = payload.get("attachments", [])
    if payload.get("attachment") is not None:
        items = [payload["attachment"]]
    if not isinstance(items, list):
        raise ValueError("INVALID_ATTACHMENT")
    if len(items) > 1:
        raise ValueError("ONE_ATTACHMENT_ONLY")
    media = validate_attachment_schema(_attachment(item) for item in items)
    text = text.strip()
    if not text and media is None:
        raise ValueError("EMPTY_TURN")
    fingerprint = None
    if request_id is not None:
        digest = hashlib.sha256(media.data).hexdigest() if media else None
        original = json.dumps((text, media.mime if media else None, digest), separators=(",", ":"))
        fingerprint = hashlib.sha256(original.encode("ascii")).hexdigest()
    return text, media, request_id, fingerprint


def _degradations(labels: tuple[str, ...]) -> tuple[str, ...]:
    names = (label.partition(":")[0] for label in labels[:32])
    return tuple(dict.fromkeys(name if _PUBLIC_CODE.fullmatch(name) else "component_unavailable" for name in names))


def _media_response(request: Request, playback: Playback) -> Response:
    size = len(playback.data)
    headers = {**_HEADERS, "Accept-Ranges": "bytes"}
    requested = request.headers.get("range")
    if requested is None:
        return Response(playback.data, media_type=playback.mime, headers=headers)
    match = _RANGE.fullmatch(requested)
    if match and any(match.groups()):
        left, right = match.groups()
        start = int(left) if left else max(0, size - int(right))
        stop = min(size, int(right) + 1) if left and right else size
        if start < stop:
            headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
            return Response(playback.data[start:stop], status_code=206, media_type=playback.mime, headers=headers)
    return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})


def create_app(
    *,
    pipeline: FullPerceptionPipeline,
    conversation: ConversationService,
    artifacts: ArtifactStore,
    events: EventStore,
    channel_session: str,
    token: str,
    port: int = 8790,
    synthesize: Callable[[str], Playback] | None = None,
    render: Callable[[str, Playback], Playback] | None = None,
    idle: Playback | None = None,
    presence: PresenceRegistry | None = None,
    presence_root: Path | None = None,
) -> Starlette:
    if not token or not all(33 <= ord(character) <= 126 for character in token):
        raise ValueError("INVALID_VITA_TOKEN")
    state = VitaState()
    presence_base = (presence_root or _STATIC).resolve()
    submissions = asyncio.Lock()
    jobs: set[asyncio.Task] = set()

    def run_turn(turn_id: str, text: str, media: MediaInput | None) -> None:
        def progress(phase: str, stages: tuple[str, ...] = ()) -> None:
            state.update(turn_id, phase, stages=stages)

        reset = progress_reporter.set(progress)
        degraded: tuple[str, ...] = ()
        evidence = SensoryEvidence()
        try:
            if media is not None:
                progress("validating")
                artifact_id = turn_id
                try:
                    turn_artifacts = artifacts.begin(artifact_id)
                except FileExistsError:
                    # An interrupted attempt can leave an existing artifact directory.
                    artifact_id = uuid.uuid4().hex
                    turn_artifacts = artifacts.begin(artifact_id)
                result = pipeline.run(media, text, turn_artifacts.root)
                manifest = turn_artifacts.record(result)
                for label in result.degraded:
                    prefix, _, detail = label.partition(":")
                    if prefix == "media_invalid":
                        code = detail if detail in _MEDIA_ERRORS else "INVALID_MEDIA"
                        state.update(turn_id, "failed", error=code)
                        return
                evidence = result.evidence
                degraded = _degradations(result.degraded)
                state.update(turn_id, "integrating", degraded=degraded)
                events.append("perception_completed", {
                    "request_id": turn_id,
                    "artifact_id": artifact_id,
                    "manifest_sha256": manifest,
                    "observation": _compact_sensory({
                        "acoustic": evidence.acoustic, "visual": evidence.visual, "media": evidence.media,
                    }),
                    "degraded": degraded,
                }, channel_session)
                if not text and not (evidence.transcript.strip() or evidence.acoustic or evidence.visual):
                    text = "I sent an attachment."
            progress("remembering")
            answer = conversation.respond(ConversationRequest(
                turn_id, conversation.scope_session, channel_session, text, evidence, want_voice=synthesize is not None,
            ))
            degraded = _degradations((*degraded, *answer.degraded))
            state.update(turn_id, degraded=degraded, reply=answer.reply)
            if synthesize is not None:
                progress("synthesizing")
                try:
                    audio = synthesize(answer.reply)
                    if not audio.usable_for("audio"):
                        raise ValueError("INVALID_AUDIO_PLAYBACK")
                    state.update(turn_id, audio=audio)
                except Exception as exc:
                    _LOG.warning("Vita audio unavailable (%s)", type(exc).__name__)
                    degraded = (*degraded, "bella_tts_failed")
                else:
                    if render is not None:
                        progress("rendering")
                        try:
                            video = render(answer.reply, audio)
                            if not video.usable_for("video"):
                                raise ValueError("INVALID_VIDEO_PLAYBACK")
                            state.update(turn_id, video=video)
                        except Exception as exc:
                            _LOG.warning("Vita video unavailable (%s)", type(exc).__name__)
                            degraded = (*degraded, "musetalk_failed")
            state.update(turn_id, "complete", degraded=degraded)
        except Exception as exc:
            _LOG.error("Vita turn %s failed (%s)", turn_id, type(exc).__name__)
            state.update(turn_id, "failed", error="TURN_FAILED")
        finally:
            progress_reporter.reset(reset)

    async def submit(request: Request):
        try:
            text, media, request_id, fingerprint = await asyncio.to_thread(_turn_input, await _read_json(request))
        except ClientDisconnect:
            return _error("CLIENT_DISCONNECTED", 400)
        except ValueError as exc:
            return _error(str(exc), 422)
        except OverflowError as exc:
            return _error(str(exc), 413)
        turn_id = request_id or uuid.uuid4().hex
        kind = media.mime.partition("/")[0] if media else None
        kind = kind if kind in {"image", "audio", "video"} else None
        acknowledgment = JSONResponse({"id": turn_id}, status_code=202, headers=_HEADERS)
        async with submissions:
            accept_new = not state.busy()
            if fingerprint is not None:
                try:
                    accepted, answer = await asyncio.to_thread(
                        conversation.reconcile_submission, channel_session, turn_id, fingerprint,
                        accept_new=accept_new,
                    )
                except ValueError as exc:
                    if str(exc) in {"REQUEST_ID_CONFLICT", "REQUEST_SCOPE_CONFLICT"}:
                        return _error(str(exc), 409)
                    raise
                if state.contains(turn_id):
                    return acknowledgment if accepted else _error("REQUEST_ID_CONFLICT", 409)
                if answer is not None:
                    receipt = None
                    if media is not None:
                        receipt = await asyncio.to_thread(
                            events.first_request_event, channel_session, turn_id, "perception_completed",
                        )
                    perceived = receipt.body["degraded"] if receipt else ()
                    state.restore(turn_id, text, kind, answer.reply, _degradations((*perceived, *answer.degraded)))
                    return acknowledgment
            if not accept_new:
                return _error("TURN_IN_PROGRESS", 409)
            state.start(turn_id, text, kind)
            job = asyncio.create_task(asyncio.to_thread(run_turn, turn_id, text, media))
            jobs.add(job)
            job.add_done_callback(jobs.discard)
            return acknowledgment

    def continuity() -> str:
        try:
            sessions = events.linked_sessions(conversation.scope_session)
        except Exception as exc:
            _LOG.warning("Vita continuity unavailable (%s)", type(exc).__name__)
            return "unavailable"
        if channel_session in sessions and any(session.startswith("telegram:") for session in sessions):
            return "shared"
        return "unlinked"

    async def get_state(_: Request):
        status = await asyncio.to_thread(continuity)
        idle_url = "/asset/idle" if idle is not None and idle.usable_for("video") else None
        return JSONResponse({**state.snapshot(status), "idle": idle_url}, headers=_HEADERS)

    async def get_media(request: Request):
        turn_id, kind = request.path_params["turn_id"], request.path_params["kind"]
        if not _TURN_ID.fullmatch(turn_id) or kind not in {"audio", "video"}:
            return _error("NOT_FOUND", 404)
        playback = state.playback(turn_id, kind)
        return _media_response(request, playback) if playback else _error("NOT_FOUND", 404)

    async def get_idle(request: Request):
        if idle is None or not idle.usable_for("video"):
            return _error("NOT_FOUND", 404)
        return _media_response(request, idle)

    async def get_presence(_: Request):
        if presence is None:
            return JSONResponse({"fallback": None, "clips": []}, headers=_HEADERS)
        clips = [{"id": clip.id, "state": clip.state, "path": f"/asset/presence/{clip.id}",
                  "duration_s": clip.duration_s, "fps": clip.fps, "width": clip.width,
                  "height": clip.height, "entry_signature": clip.entry_signature,
                  "exit_signature": clip.exit_signature, "cooldown_s": clip.cooldown_s,
                  "weight": clip.weight} for clip in presence.approved_clips]
        return JSONResponse({"fallback": CANONICAL_LOOP_ID, "clips": clips}, headers=_HEADERS)

    async def get_presence_asset(request: Request):
        if presence is None:
            return _error("NOT_FOUND", 404)
        clip_id = request.path_params["clip_id"]
        if clip_id != clip_id.strip() or "/" in clip_id or "\\" in clip_id:
            return _error("NOT_FOUND", 404)
        clip = next((item for item in presence.approved_clips if item.id == clip_id), None)
        if clip is None:
            clip = presence.fallback if clip_id == CANONICAL_LOOP_ID else None
        if clip is None:
            return _error("NOT_FOUND", 404)
        target = (presence_base / clip.path).resolve()
        try:
            target.relative_to(presence_base)
        except ValueError:
            return _error("NOT_FOUND", 404)
        if not target.is_file() or target.is_symlink():
            return _error("NOT_FOUND", 404)
        return FileResponse(target, media_type="video/mp4", headers={**_HEADERS, "Cache-Control": "public, max-age=3600, immutable"})

    async def clean_artifacts():
        while True:
            try:
                await asyncio.to_thread(artifacts.cleanup, datetime.now(timezone.utc))
            except Exception as exc:
                _LOG.warning("Vita artifact cleanup unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(6 * 60 * 60)

    @asynccontextmanager
    async def lifespan(_):
        cleanup = asyncio.create_task(clean_artifacts())
        try:
            yield
        finally:
            cleanup.cancel()
            with suppress(asyncio.CancelledError):
                await cleanup
            await asyncio.gather(*jobs)

    async def index(_: Request):
        return FileResponse(_STATIC / "index.html", headers=_HEADERS)

    async def css(_: Request):
        return FileResponse(_STATIC / "ara.css", media_type="text/css", headers=_HEADERS)

    async def js(_: Request):
        return FileResponse(_STATIC / "ara.js", media_type="text/javascript", headers=_HEADERS)

    async def presence_js(_: Request):
        return FileResponse(_STATIC / "presence.js", media_type="text/javascript", headers=_HEADERS)

    app = Starlette(routes=[
        Route("/", index), Route("/static/ara.css", css), Route("/static/ara.js", js),
        Route("/static/presence.js", presence_js), Route("/api/presence", get_presence),
        Route("/api/turn", submit, methods=["POST"]), Route("/api/state", get_state),
        Route("/turn/{turn_id}/{kind}", get_media), Route("/asset/idle", get_idle),
        Route("/asset/presence/{clip_id}", get_presence_asset),
    ], lifespan=lifespan)
    app.add_middleware(_LocalBoundary, port=port, token=token)
    app.state.vita = state
    return app
