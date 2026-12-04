"""Bounded loopback client used by Ara's Telegram and MCP adapters."""

from __future__ import annotations

import base64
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
    ) -> dict[str, object]:
        return self._post("/api/turn", {
            "request_id": request_id,
            "session_id": session_id,
            "text": text,
            "audio": self._media(audio, 20 * 1024 * 1024),
            "image": self._media(image, 12 * 1024 * 1024),
            "speak": speak,
            "allow_appearance": allow_appearance,
        })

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
