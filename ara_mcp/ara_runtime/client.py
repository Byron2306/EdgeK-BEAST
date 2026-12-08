"""Bounded loopback client used by Ara's Telegram and MCP adapters."""

from __future__ import annotations

import base64
import math
from urllib.parse import urlparse


class RuntimeClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8134", *, http=None, timeout: float = 240.0):
        parsed = urlparse(base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed.username or parsed.password:
            raise ValueError("RUNTIME_CLIENT_MUST_BE_LOOPBACK")
        if http is None:
            import requests
            http = requests
        self.base_url = base_url.rstrip("/")
        self.http = http
        self.timeout = timeout

    def health(self) -> dict[str, object]:
        response = self.http.get(f"{self.base_url}/health", timeout=10)
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _media(value: tuple[bytes, str, str] | None, limit: int):
        if value is None:
            return None
        data, mime, source = value
        if not isinstance(data, bytes) or len(data) > limit:
            raise ValueError("RUNTIME_MEDIA_TOO_LARGE")
        return {"base64": base64.b64encode(data).decode("ascii"), "mime": mime, "source": source}

    def _post(self, path: str, payload: dict[str, object], timeout: float | None = None) -> dict[str, object]:
        response = self.http.post(f"{self.base_url}{path}", json=payload, timeout=timeout or self.timeout)
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError("RUNTIME_RESPONSE_INVALID")
        return result

    def turn(
        self,
        request_id: str,
        session_id: str,
        text: str = "",
        *,
        audio: tuple[bytes, str, str] | None = None,
        image: tuple[bytes, str, str] | None = None,
        speak: bool = False,
        allow_appearance: bool = True,
        presentation_persona: str | None = None,
        timeout: float | None = None,
        recent_dialogue: list | None = None,
        scope_session: str | None = None,
        provenance: dict[str, str] | None = None,
        degraded: tuple[str, ...] | None = None,
        conversation_fingerprint: str | None = None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "request_id": request_id,
            "session_id": session_id,
            "text": text,
            "audio": self._media(audio, 20 * 1024 * 1024),
            "image": self._media(image, 12 * 1024 * 1024),
            "speak": speak,
            "allow_appearance": allow_appearance,
        }
        if presentation_persona is not None:
            payload["presentation_persona"] = presentation_persona
        if recent_dialogue is not None:
            payload["recent_dialogue"] = [{"role": d["role"], "content": d["content"]} for d in recent_dialogue]
        if scope_session is not None:
            payload["scope_session"] = scope_session
        if provenance is not None:
            payload["provenance"] = provenance
        if degraded is not None:
            payload["degraded"] = degraded
        if conversation_fingerprint is not None:
            payload["conversation_fingerprint"] = conversation_fingerprint
        return self._post("/api/turn", payload, timeout=timeout)

    def recall(self, session_id: str, query: str, limit: int = 5, timeout: float = 20,
               *, scope_session: str | None = None) -> dict[str, object]:
        payload = {"session_id": session_id, "query": query, "limit": limit}
        if scope_session is not None:
            payload["scope_session"] = scope_session
        return self._post("/api/recall", payload, timeout=timeout)

    def remember(self, session_id: str, request_id: str, user_text: str, reply: str, *, model: str = "",
                 source: str = "cloud", timeout: float = 20, provenance: dict[str, str] | None = None,
                 degraded: tuple[str, ...] | None = None, memory_refs: tuple[str, ...] | None = None,
                 scope_session: str | None = None, conversation_fingerprint: str | None = None) -> dict[str, object]:
        payload = {"session_id": session_id, "request_id": request_id, "user_text": user_text,
                   "reply": reply, "model": model, "source": source}
        if provenance is not None:
            payload["provenance"] = provenance
        if degraded is not None:
            payload["degraded"] = degraded
        if scope_session is not None:
            payload["scope_session"] = scope_session
        if memory_refs is not None:
            payload["memory_refs"] = memory_refs
        if conversation_fingerprint is not None:
            payload["conversation_fingerprint"] = conversation_fingerprint
        return self._post("/api/remember", payload, timeout=timeout)

    def dialogue(self, scope_session: str, limit: int = 28) -> dict[str, object]:
        response = self.http.get(f"{self.base_url}/api/dialogue", params={"scope_session": scope_session, "limit": limit},
                                 timeout=10)
        response.raise_for_status()
        return response.json()

    def _status(self, path: str, session_id: str, request_id: str, timeout: float) -> str:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("INVALID_STATUS_TIMEOUT")
        response = self.http.get(f"{self.base_url}{path}", params={"session_id": session_id, "request_id": request_id},
                                 timeout=min(timeout, 5))
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or result.get("status") not in ("pending", "completed", "failed"):
            raise ValueError("INVALID_RUNTIME_STATUS")
        return result["status"]

    def local_status(self, session_id: str, request_id: str, *, timeout: float = 5) -> str:
        return self._status("/api/turn/status", session_id, request_id, timeout)

    def remember_status(self, session_id: str, request_id: str, *, timeout: float = 5) -> str:
        return self._status("/api/remember/status", session_id, request_id, timeout)

    def continue_session(self, source: str, target: str) -> dict[str, object]:
        return self._post("/api/session/continue", {"source": source, "target": target})

    def render_status(self, job_id: str) -> dict[str, object]:
        response = self.http.get(f"{self.base_url}/api/render/{job_id}", timeout=30)
        response.raise_for_status()
        return response.json()

    def cancel_render(self, job_id: str) -> dict[str, object]:
        return self._post(f"/api/render/{job_id}/cancel", {}, timeout=30)

    def pin_media(self, sha256: str) -> dict[str, object]:
        return self._post(f"/api/media/{sha256}/pin", {}, timeout=30)
