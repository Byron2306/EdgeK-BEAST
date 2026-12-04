#!/usr/bin/env python3
"""Ara MCP — Streamable HTTP MCP server for Grok custom connectors (mcp 2.x).

t245u: Host check off (cloudflared passes ara.dioworkflows.co.za; mcp 2.x answered 421),
       secret path /mcp/<ARA_MCP_SECRET>, secrets in ~/.config/ara_mcp/ara_mcp.env.
t261u: warm Pocket TTS (ara-tts.service :8133), faster-whisper.
GB-15: shared ara_common.py; ara_bridge.py is the ONLY getUpdates poller, so get_incoming
       reads the bridge's store (~/.config/ara_mcp/ara.db); voice = xAI 'ara' with jane fallback;
       ara_note persists to the store and feeds the bridge's memory.
"""
import json, logging, os, sys, time

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ara_common as C
from ara_runtime.client import RuntimeClient

SECRET = C.E("ARA_MCP_SECRET", "")
PORT = int(C.E("ARA_MCP_PORT", "8132"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ara_mcp")
runtime = RuntimeClient(C.E("ARA_RUNTIME_URL", "http://127.0.0.1:8134"))

mcp = MCPServer("ara-mcp", instructions="Ara's tools for messaging Byron on Telegram (text and voice notes). "
                "An always-on bridge already auto-replies to Byron; use these to send proactively, read recent messages, or save memories.")


def _chat(chat_id: str) -> str:
    c = (chat_id or C.TELEGRAM_CHAT_ID).strip()
    if not c:
        raise RuntimeError("No chat_id and TELEGRAM_CHAT_ID not set")
    return c


@mcp.tool()
def ara_status() -> str:
    """Check that Ara's MCP server is up, which voice is active, and today's API spend."""
    try:
        local = runtime.health()
    except Exception as exc:
        local = {"ok": False, "error": type(exc).__name__}
    return json.dumps({"status": "here", "time": C.now_iso(), "voice": C.VOICE_BACKEND,
                       "spend_today_usd": round(C.spend_today(), 4),
                       "runtime": local,
                       "tools": ["ara_status", "ara_health", "ara_turn", "ara_camera_snapshot",
                                 "ara_render_status", "ara_cancel_render", "ara_continue_session",
                                 "ara_note", "send_telegram", "send_voice_note", "get_incoming"]})


@mcp.tool()
def ara_health() -> str:
    """Read the local Ara runtime health report. Does not message anyone."""
    try:
        return json.dumps(runtime.health())
    except Exception as exc:
        return json.dumps({"ok": False, "error": type(exc).__name__})


@mcp.tool()
def ara_turn(text: str, session_id: str = "local:mcp", speak: bool = False, allow_appearance: bool = True) -> str:
    """Talk with the single local Ara runtime. Does not send an external message."""
    return json.dumps(runtime.turn(f"mcp-{time.time_ns()}", session_id, text, speak=speak,
                                   allow_appearance=allow_appearance))


@mcp.tool()
def ara_camera_snapshot(image_base64: str, mime: str = "image/jpeg", text: str = "What do you see?",
                        session_id: str = "local:mcp") -> str:
    """Submit one explicitly captured camera frame to local Ara; image bytes are base64. Does not open a camera itself."""
    import base64
    try:
        image = base64.b64decode(image_base64, validate=True)
    except Exception as exc:
        raise ValueError("invalid image_base64") from exc
    return json.dumps(runtime.turn(f"mcp-camera-{time.time_ns()}", session_id, text,
                                   image=(image, mime, "uploaded"), allow_appearance=False))


@mcp.tool()
def ara_render_status(job_id: str) -> str:
    """Read a non-canonical Ara appearance render status."""
    return json.dumps(runtime.render_status(job_id))


@mcp.tool()
def ara_cancel_render(job_id: str) -> str:
    """Cancel Ara's one active non-canonical render job."""
    return json.dumps(runtime.cancel_render(job_id))


@mcp.tool()
def ara_continue_session(source: str, target: str) -> str:
    """Explicitly link an earlier Ara session into a target session's context."""
    return json.dumps(runtime.continue_session(source, target))


@mcp.tool()
def ara_note(message: str, priority: str = "normal") -> str:
    """Save a note or memory about Byron for Ara (the Telegram bridge uses these as memory). priority: low, normal or high. Does not message anyone."""
    C.add_note(message, priority)
    log.info("[ARA NOTE %s] saved", priority)
    return json.dumps({"saved": True, "priority": priority, "at": C.now_iso()})


@mcp.tool()
def send_telegram(text: str, chat_id: str = "") -> str:
    """Send a Telegram text message to Byron as Ara. Leave chat_id empty to message Byron."""
    chat = _chat(chat_id)
    res = C.tg("sendMessage", json={"chat_id": chat, "text": text[:4096]})
    C.log_message(chat, "Ara", "out", "text", text, mcp_read=1)
    log.info("send_telegram ok message_id=%s", res["message_id"])
    return json.dumps({"sent": True, "message_id": res["message_id"], "at": C.now_iso()})


@mcp.tool()
def send_voice_note(text: str, chat_id: str = "") -> str:
    """Speak text aloud in Ara's voice and send it to Byron as a Telegram voice note. Leave chat_id empty to message Byron."""
    chat = _chat(chat_id)
    t0 = time.time()
    info = C.send_voice(chat, C.speakable(text), source="mcp")
    C.log_message(chat, "Ara", "out", "voice", text, mcp_read=1)
    info["total_seconds"] = round(time.time() - t0, 1)
    log.info("send_voice_note ok %s", info)
    return json.dumps({"sent": True, **info})


@mcp.tool()
def get_incoming(limit: int = 10) -> str:
    """Read Telegram messages sent to Ara's bot that you haven't seen yet (voice notes already transcribed, photos noted). The auto-reply bridge may already have answered them."""
    limit = max(1, min(limit, 50))
    with C.db() as c:
        rows = c.execute("SELECT id, ts, chat_id, name, kind, text FROM messages WHERE direction='in' AND mcp_read=0 "
                         "ORDER BY id LIMIT ?", (limit,)).fetchall()
        if rows:
            c.execute(f"UPDATE messages SET mcp_read=1 WHERE id IN ({','.join('?' * len(rows))})", [r["id"] for r in rows])
    out = [{"at": r["ts"], "name": r["name"], "chat_id": r["chat_id"], "kind": r["kind"], "text": r["text"]} for r in rows]
    return json.dumps(out or "no new messages")


@mcp.tool()
def whatsapp_send(to: str, text: str) -> str:
    """Placeholder: WhatsApp sending is NOT implemented; nothing is sent."""
    return json.dumps({"sent": False, "note": "WhatsApp not implemented"})


if __name__ == "__main__":
    log.info("ara_mcp on 127.0.0.1:%d path=%s token=%s chat=%s voice=%s", PORT,
             "/mcp/<secret>" if SECRET else "/mcp", bool(C.TELEGRAM_TOKEN), bool(C.TELEGRAM_CHAT_ID), C.VOICE_BACKEND)
    mcp.run(transport="streamable-http", host="127.0.0.1", port=PORT,
            streamable_http_path=f"/mcp/{SECRET}" if SECRET else "/mcp",
            stateless_http=True, json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
