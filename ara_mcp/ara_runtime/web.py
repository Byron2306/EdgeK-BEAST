"""Loopback-only ASGI API and browser interface for Ara."""

from __future__ import annotations

import base64
import hashlib
import binascii
import re
import uuid
from dataclasses import asdict, is_dataclass
from pathlib import Path
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .controller import TurnRequest
from .lipsync import animate


PORTRAIT_SHA256 = (
    "1a1dc19541176c8dc8caf8d8750e6eb420cc1bea91a3a65e093fdccc967686a1"
)

MAX_JSON = 46 * 1024 * 1024
MAX_AUDIO = 20 * 1024 * 1024
MAX_IMAGE = 12 * 1024 * 1024
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _jsonable(value):
    if is_dataclass(value):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    if hasattr(value, "__dict__"):
        return {str(key): _jsonable(item) for key, item in vars(value).items() if not str(key).startswith("_")}
    if isinstance(value, Path):
        return value.name
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class LoopbackBoundary(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        host = request.headers.get("host", "").split(":", 1)[0].strip("[]").lower()
        if host not in {"127.0.0.1", "localhost", "::1", "testserver"}:
            return JSONResponse({"error": "LOOPBACK_ONLY"}, status_code=403)
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded and forwarded.strip() not in {"127.0.0.1", "::1"}:
            return JSONResponse({"error": "FORWARDING_REJECTED"}, status_code=403)
        origin = request.headers.get("origin")
        if origin:
            parsed = urlparse(origin)
            if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
                return JSONResponse({"error": "ORIGIN_REJECTED"}, status_code=403)
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            return JSONResponse({"error": "INVALID_CONTENT_LENGTH"}, status_code=400)
        if length > MAX_JSON:
            return JSONResponse({"error": "REQUEST_TOO_LARGE"}, status_code=413)
        return await call_next(request)


async def _body(request: Request) -> dict[str, object]:
    try:
        body = await request.json()
    except Exception as exc:
        raise ValueError("INVALID_JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("JSON_OBJECT_REQUIRED")
    return body


def _media(value: object, limit: int) -> tuple[bytes, str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"base64", "mime", "source"}:
        raise ValueError("INVALID_MEDIA_OBJECT")
    encoded = value["base64"]
    if not isinstance(encoded, str) or len(encoded) > 4 * ((limit + 2) // 3):
        raise OverflowError("MEDIA_TOO_LARGE")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("INVALID_BASE64") from exc
    if len(data) > limit:
        raise OverflowError("MEDIA_TOO_LARGE")
    if not isinstance(value["mime"], str) or not isinstance(value["source"], str):
        raise ValueError("INVALID_MEDIA_OBJECT")
    return data, value["mime"], value["source"]


def _dialogue(value) -> tuple:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > 40:
        raise ValueError("INVALID_RECENT_DIALOGUE")
    out = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"role", "content"}:
            raise ValueError("INVALID_RECENT_DIALOGUE")
        out.append((item["role"], item["content"]))
    return tuple(out)


def _error(exc: Exception) -> JSONResponse:
    if isinstance(exc, OverflowError):
        return JSONResponse({"error": str(exc)}, status_code=413)
    if isinstance(exc, (ValueError, TypeError)):
        return JSONResponse({"error": str(exc)}, status_code=422)
    if isinstance(exc, KeyError):
        return JSONResponse({"error": "NOT_FOUND"}, status_code=404)
    return JSONResponse({"error": type(exc).__name__}, status_code=503)


def create_app(controller) -> Starlette:
    static_root = Path(__file__).with_name("static")

    async def index(_: Request):
        return FileResponse(static_root / "index.html")

    async def health(_: Request):
        value = await run_in_threadpool(controller.health)
        payload = {
            "ok": bool(value.ok),
            "identity_usable": bool(value.identity_usable),
            "event_chain_usable": bool(value.event_chain_usable),
            "event_head": value.event_head,
            "details": _jsonable(value.details),
        }
        return JSONResponse(payload, status_code=200 if value.ok else 503)

    async def portrait(_: Request):
        try:
            await run_in_threadpool(controller.identity.verify)

            path = (
                controller.identity.root
                / "forma"
                / "portrait-cream.jpg"
            )

            if path.is_symlink() or not path.is_file():
                raise ValueError("PORTRAIT_UNAVAILABLE")

            data = path.read_bytes()

            if hashlib.sha256(data).hexdigest() != PORTRAIT_SHA256:
                raise ValueError("PORTRAIT_HASH_MISMATCH")

            return Response(
                data,
                media_type="image/jpeg",
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "X-Ara-Portrait-SHA256": PORTRAIT_SHA256,
                },
            )
        except Exception:
            return JSONResponse(
                {"error": "VERIFIED_PORTRAIT_UNAVAILABLE"},
                status_code=503,
            )

    async def new_session(_: Request):
        return JSONResponse({"session_id": f"local:{uuid.uuid4().hex}"})

    async def turn(request: Request):
        try:
            body = await _body(request)
            allowed = {"request_id", "session_id", "text", "audio", "image", "speak", "animate", "allow_appearance", "presentation_persona", "recent_dialogue",
                       "scope_session", "provenance", "degraded", "conversation_fingerprint"}
            if not set(body) <= allowed:
                raise ValueError("UNKNOWN_TURN_FIELD")
            text = body.get("text", "")
            if not isinstance(text, str) or len(text) > 4000:
                raise ValueError("USER_TEXT_TOO_LONG")
            persona = body.get("presentation_persona")
            if persona is not None and (not isinstance(persona, str) or len(persona) > 8000):
                raise ValueError("INVALID_PRESENTATION_PERSONA")
            dialogue = _dialogue(body.get("recent_dialogue"))
            session = body.get("session_id")
            request_id = body.get("request_id")
            if not isinstance(session, str) or not isinstance(request_id, str):
                raise ValueError("INVALID_SESSION_OR_REQUEST")
            if session.startswith("local:"):
                channel = "local"
            elif session.startswith("dashboard:"):
                channel = "dashboard"
            elif session.startswith("telegram:"):
                channel = "telegram"
            else:
                raise ValueError("INVALID_SESSION_OR_REQUEST")
            result = await run_in_threadpool(
                controller.turn,
                TurnRequest(
                    request_id=request_id,
                    session_id=session,
                    channel=channel,
                    text=text,
                    audio=_media(body.get("audio"), MAX_AUDIO),
                    image=_media(body.get("image"), MAX_IMAGE),
                    speak=bool(body.get("speak", False)),
                    allow_appearance=bool(body.get("allow_appearance", False)),
                    presentation_persona=persona,
                    recent_dialogue=dialogue,
                    scope_session=body.get("scope_session"),
                    provenance=body.get("provenance"),
                    degraded=body.get("degraded", ()),
                    conversation_fingerprint=body.get("conversation_fingerprint"),
                ),
            )
            payload = {
                "reply": result.reply,
                "transcript": result.transcript,
                "observation": result.observation,
                "memory_refs": list(result.memory_refs),
                "visual_refs": list(result.visual_refs),
                "appearance_job": _jsonable(result.appearance_job),
                "degraded": list(result.degraded),
                "event_head": result.event_head,
                "provenance": _jsonable(result.provenance),
                "speech": _jsonable(getattr(result, "speech", None)),
            }
            if body.get("animate") is True and body.get("speak") is True and payload["speech"]:
                payload["animation_status"] = await run_in_threadpool(animate, controller, body, payload)
            if getattr(result, "scope_session", None) is not None:
                payload["scope_session"] = result.scope_session
            return JSONResponse(payload)
        except Exception as exc:
            return _error(exc)

    async def recall(request: Request):
        try:
            body = await _body(request)
            if not set(body) <= {"session_id", "query", "limit", "scope_session"} or not isinstance(body.get("session_id"), str):
                raise ValueError("INVALID_RECALL")
            context = await run_in_threadpool(controller.recall, body.get("query"), body["session_id"], int(body.get("limit", 5)),
                                              scope_session=body.get("scope_session"))
            return JSONResponse({"hits": [{"id": h.memory_id, "source": h.source, "excerpt": h.excerpt, "role": h.role} for h in context.hits]})
        except Exception as exc:
            return _error(exc)

    async def remember(request: Request):
        try:
            body = await _body(request)
            allowed = {"session_id", "request_id", "user_text", "reply", "model", "source", "provenance", "degraded", "memory_refs", "scope_session", "conversation_fingerprint"}
            if not set(body) <= allowed:
                raise ValueError("UNKNOWN_REMEMBER_FIELD")
            record = await run_in_threadpool(
                controller.record_external_turn, body.get("session_id"), body.get("request_id"),
                body.get("user_text", ""), body.get("reply"), str(body.get("model", "")), str(body.get("source", "cloud")),
                provenance=body.get("provenance"), degraded=body.get("degraded", ()),
                memory_refs=body.get("memory_refs", ()), scope_session=body.get("scope_session"),
                conversation_fingerprint=body.get("conversation_fingerprint"),
            )
            result = {"event_head": record.hash}
            requested_scope = body.get("scope_session")
            if requested_scope is not None and record.body.get("scope_session") == requested_scope:
                provenance = record.body.get("provenance") or {}
                result.update({
                    "scope_session": requested_scope,
                    "provenance": {key: provenance[key] for key in ("channel_session", "channel_request_id", "source", "model")
                                   if key in provenance and isinstance(provenance[key], str)},
                    "degraded": list(record.body.get("degraded", ())),
                    "memory_refs": list(record.body.get("memory_refs", ())),
                })
            return JSONResponse(result)
        except Exception as exc:
            return _error(exc)

    async def dialogue(request: Request):
        try:
            params = request.query_params
            messages = await run_in_threadpool(controller.dialogue, params.get("scope_session"), int(params.get("limit", 28)))
            return JSONResponse({"messages": messages})
        except Exception as exc:
            return _error(exc)

    async def request_status(request: Request):
        try:
            params = request.query_params
            status = await run_in_threadpool(controller.request_status, params.get("session_id"), params.get("request_id"))
            return JSONResponse({"status": status}, headers={"Cache-Control": "no-store"})
        except Exception as exc:
            return _error(exc)

    async def pin(request: Request):
        digest = request.path_params["sha256"].lower()
        if not _DIGEST.fullmatch(digest):
            return JSONResponse({"error": "INVALID_SHA256"}, status_code=422)
        try:
            record = await run_in_threadpool(controller.events.pin_media, digest)
            return JSONResponse({"sha256": digest, "pinned": True, "event_head": record.hash})
        except Exception as exc:
            return _error(exc)

    async def render_status(request: Request):
        job_id = request.path_params["job_id"]
        if not _IDENTIFIER.fullmatch(job_id):
            return JSONResponse({"error": "INVALID_JOB_ID"}, status_code=422)
        if controller.appearance is None:
            return JSONResponse({"error": "APPEARANCE_DISABLED"}, status_code=503)
        try:
            receipt = await run_in_threadpool(controller.appearance.status, job_id)
            return JSONResponse(_jsonable(receipt))
        except Exception as exc:
            return _error(exc)

    async def render_cancel(request: Request):
        job_id = request.path_params["job_id"]
        if not _IDENTIFIER.fullmatch(job_id):
            return JSONResponse({"error": "INVALID_JOB_ID"}, status_code=422)
        if controller.appearance is None:
            return JSONResponse({"error": "APPEARANCE_DISABLED"}, status_code=503)
        try:
            cancelled = await run_in_threadpool(controller.appearance.cancel, job_id)
            return JSONResponse({"job_id": job_id, "cancelled": bool(cancelled)})
        except Exception as exc:
            return _error(exc)

    async def continue_session(request: Request):
        try:
            body = await _body(request)
            if set(body) != {"source", "target"} or not all(isinstance(body[key], str) and _IDENTIFIER.fullmatch(body[key]) for key in body):
                raise ValueError("INVALID_SESSION_LINK")
            record = await run_in_threadpool(controller.continue_session, body["source"], body["target"])
            return JSONResponse({"source": body["source"], "target": body["target"], "event_head": record.hash})
        except Exception as exc:
            return _error(exc)

    routes = [
        Route("/", index),
        Route("/health", health),
        Route("/api/identity/portrait", portrait),
        Route("/api/session", new_session, methods=["POST"]),
        Route("/api/turn", turn, methods=["POST"]),
        Route("/api/turn/status", request_status, methods=["GET"]),
        Route("/api/remember/status", request_status, methods=["GET"]),
        Route("/api/dialogue", dialogue, methods=["GET"]),
        Route("/api/recall", recall, methods=["POST"]),
        Route("/api/remember", remember, methods=["POST"]),
        Route("/api/media/{sha256:str}/pin", pin, methods=["POST"]),
        Route("/api/render/{job_id:str}", render_status, methods=["GET"]),
        Route("/api/render/{job_id:str}/cancel", render_cancel, methods=["POST"]),
        Route("/api/session/continue", continue_session, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=static_root), name="static"),
    ]
    app = Starlette(routes=routes)
    app.add_middleware(LoopbackBoundary)
    app.state.bind_host = "127.0.0.1"
    return app
