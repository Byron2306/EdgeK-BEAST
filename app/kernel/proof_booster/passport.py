"""Short-lived HMAC passport cookies with audience binding and one-use nonces."""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _secret(secret: str | bytes | None) -> bytes:
    value = secret if secret is not None else os.environ.get("BEAST_PASSPORT_HMAC_KEY", "")
    if isinstance(value, str):
        value = value.encode("utf-8")
    if len(value) < 32:
        raise ValueError("BEAST_PASSPORT_HMAC_KEY must contain at least 32 bytes")
    return value


def issue_passport(subject: str, audience: str, *, binding: str = "", secret: str | bytes | None = None, ttl_seconds: int = 300, now: int | None = None) -> str:
    if not subject or not audience:
        raise ValueError("subject and audience are required")
    ttl = max(1, min(int(ttl_seconds), 900))
    issued = int(time.time() if now is None else now)
    payload = {"sub": str(subject), "aud": str(audience), "bind": str(binding or ""), "iat": issued, "exp": issued + ttl, "jti": secrets.token_urlsafe(24), "v": 1}
    body = _b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(secret), body.encode("ascii"), hashlib.sha256).digest())
    return body + "." + sig


def admit_passport(token: str, audience: str, *, binding: str = "", secret: str | bytes | None = None, replay_db: str | Path, now: int | None = None, leeway_seconds: int = 15) -> dict[str, Any]:
    """Validate and atomically consume jti; a valid token is admitted once only."""
    try:
        body, supplied = str(token or "").split(".", 1)
        expected = _b64(hmac.new(_secret(secret), body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(supplied, expected):
            return {"ok": False, "reason": "bad_signature"}
        claims = json.loads(_unb64(body))
        current = int(time.time() if now is None else now)
        if claims.get("v") != 1 or claims.get("aud") != audience:
            return {"ok": False, "reason": "audience_or_version_mismatch"}
        if str(claims.get("bind") or "") != str(binding or ""):
            return {"ok": False, "reason": "binding_mismatch"}
        if not claims.get("sub") or not claims.get("jti"):
            return {"ok": False, "reason": "missing_claim"}
        if int(claims.get("iat", 0)) > current + int(leeway_seconds) or int(claims.get("exp", 0)) <= current:
            return {"ok": False, "reason": "expired_or_not_yet_valid"}
        path = Path(replay_db)
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(path), timeout=5) as db:
            db.execute("CREATE TABLE IF NOT EXISTS consumed_passports(jti TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
            db.execute("DELETE FROM consumed_passports WHERE expires < ?", (current,))
            try:
                db.execute("INSERT INTO consumed_passports(jti,expires) VALUES(?,?)", (str(claims["jti"]), int(claims["exp"])))
            except sqlite3.IntegrityError:
                return {"ok": False, "reason": "replay"}
        return {"ok": True, "subject": str(claims["sub"]), "audience": audience, "expires_at": int(claims["exp"]), "jti_hash": hashlib.sha256(str(claims["jti"]).encode()).hexdigest()}
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, OSError, sqlite3.Error):
        return {"ok": False, "reason": "malformed_or_unavailable"}


def admission_decision(request: Any, root: str | Path, audience: str, *, binding: str = "") -> dict[str, Any]:
    """Feature policy: shadow reports; enforce requires cookie; kill switch disables enforcement."""
    mode = os.environ.get("BEAST_PROOF_BOOSTER_MODE", "shadow").strip().lower()
    killed = os.environ.get("BEAST_PROOF_BOOSTER_KILL_SWITCH", "0").strip().lower() in {"1", "true", "yes", "on"}
    enforce = mode == "enforce" and not killed
    token = request.cookies.get("beast_passport", "") if request is not None else ""
    result = admit_passport(token, audience, binding=binding, replay_db=Path(root) / ".beast" / "proof_booster" / "passport_replay.sqlite3") if token else {"ok": False, "reason": "missing_cookie"}
    return {**result, "mode": mode, "enforced": enforce, "allowed": bool(result.get("ok") or not enforce), "kill_switch": killed}
