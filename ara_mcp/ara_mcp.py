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
import ara_capabilities as CAP
from ara_runtime.client import RuntimeClient

SECRET = C.E("ARA_MCP_SECRET", "")
PORT = int(C.E("ARA_MCP_PORT", "8132"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ara_mcp")
runtime = RuntimeClient(C.E("ARA_RUNTIME_URL", "http://127.0.0.1:8134"))

mcp = MCPServer("ara-mcp", instructions="Ara's tools for messaging Byron on Telegram (text and voice notes). "
                "An always-on bridge already auto-replies to Byron; use these to send proactively, read recent messages, or save memories. "
                "comfy_* tools drive the local ComfyUI (127.0.0.1:8188) directly: list/get/convert workflows, submit API prompts with node "
                "overrides, queue/history/interrupt, fetch results; comfy_render_graph returns the exact graph behind a render. "
                "tailscale_* report the tailnet; ssh_* are restricted, allowlisted SSH actions (logs, processes, GPU, workflow JSON, a few unit restarts).")


_LIVE_REGISTRY = None   # filled once every tool is registered (bottom of this module)


def _registry():
    return _LIVE_REGISTRY if _LIVE_REGISTRY is not None else CAP.load_registry()


def _ground(text: str) -> str | None:
    """Outgoing-message truthfulness guard: a JSON refusal, or None when the text is grounded."""
    verdict = CAP.outgoing_guard(text, _registry())
    if verdict.get("ok"):
        return None
    log.info("outgoing message refused: %d ungrounded capability claim(s)", len(verdict.get("claims") or []))
    return json.dumps({"sent": False, **verdict})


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
                       "tool_count": (_registry() or {}).get("tool_count"),
                       "tools": (_registry() or {}).get("tools")})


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
    """Send a Telegram text message to Byron as Ara. Leave chat_id empty to message Byron.
    Refuses (sent=false, UNGROUNDED_CAPABILITY_CLAIM) if the text claims tools/access Ara does not have or a wrong tool count."""
    refusal = _ground(text)
    if refusal:
        return refusal
    chat = _chat(chat_id)
    res = C.tg("sendMessage", json={"chat_id": chat, "text": text[:4096]})
    C.log_message(chat, "Ara", "out", "text", text, mcp_read=1)
    log.info("send_telegram ok message_id=%s", res["message_id"])
    return json.dumps({"sent": True, "message_id": res["message_id"], "at": C.now_iso()})


@mcp.tool()
def send_voice_note(text: str, chat_id: str = "") -> str:
    """Speak text aloud in Ara's voice and send it to Byron as a Telegram voice note. Leave chat_id empty to message Byron.
    Refuses (sent=false, UNGROUNDED_CAPABILITY_CLAIM) if the text claims tools/access Ara does not have or a wrong tool count."""
    refusal = _ground(text)
    if refusal:
        return refusal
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


def _photo_controls(prompt, add_to_prompt, negative_prompt, add_to_negative, seed, width, height, size, steps, cfg,
                    lora_strength, variation_of) -> dict:
    c = dict(prompt=prompt, add_to_prompt=add_to_prompt, negative_prompt=negative_prompt, add_to_negative=add_to_negative,
             width=width, height=height, size=size, steps=steps, variation_of=variation_of)
    if lora_strength is not None and float(lora_strength) > 0:
        c["lora_strength"] = float(lora_strength)
    if seed is not None and int(seed) >= 0:
        c["seed"] = int(seed)
    if cfg is not None and float(cfg) > 0:
        c["cfg"] = float(cfg)
    return {k: v for k, v in c.items() if v is not None and not (isinstance(v, str) and not v.strip())
            and not (k in ("width", "height", "steps") and not v)}


_PHOTO_CONTROL_DOC = """
Direct controls (all optional; leave empty for the old behaviour). The description is NEVER sent to ComfyUI as-is: the planner
keyword-matches it to a fixed shot template / preset and keeps only leftover words. To control the picture exactly use:
  prompt: the FULL positive prompt, used verbatim (no template, no canon identity block). The LoRA trigger "arafreck" is added
          at the front if missing. Write comma-separated descriptive phrases: framing/camera, pose, what is visible, outfit,
          setting, light. Example: "arafreck, photo from behind, lying on her side on a bed, reaching back and pulling one
          buttock open with her hand, anus visible, completely naked, warm bedside lamp light".
  add_to_prompt: text appended to the end of the planned prompt (small tweaks).
  negative_prompt / add_to_negative: replace / append the negative prompt. Default cfg is 1.0, where negatives barely work.
  seed: fixed seed (>=0) to reproduce or iterate; -1 = random. The used seed is reported.
  size: portrait 512x768 (default), square 640x640, landscape 768x512, tall 448x896, wide 896x448, or "WxH"; or width/height.
  steps: 6-20 (default 14; ~6-8 s per step). cfg: 1.0-3.0 (default 1.0). lora_strength: 0.3-1.3 (identity strength).
  variation_of: a previous photo job_id; reuses its final prompt, negative, seed and settings, then applies your changes.
Tip: call ara_photo_preview first to see the exact prompt and settings without rendering. Iterate by keeping the seed and
changing one thing at a time. See ~/EdgeK-BEAST/ara_mcp/ARA_PHOTO_GUIDE.md."""


@mcp.tool()
def ara_generate_photo(description: str = "", send: bool = True, wait: bool = False, prompt: str = "",
                       add_to_prompt: str = "", negative_prompt: str = "", add_to_negative: str = "", seed: int = -1,
                       size: str = "", width: int = 0, height: int = 0, steps: int = 0, cfg: float = -1,
                       lora_strength: float = -1, variation_of: str = "") -> str:
    """Generate a picture of Ara (local ComfyUI Krea2 + her arafreck LoRA).
    description: short request in plain words, e.g. "in a sundress on the beach" (interpreted by the shot planner/presets:
    poses, outfits, acts, settings, camera, light; "/photo pose=... outfit=... seed=N" slash controls also work).
    A render takes ~80s, so by default (wait=False) this QUEUES the render and returns a job_id within a second; then poll
    ara_photo_status(job_id). The reply includes the exact prompt and settings that will be rendered.
    send=True (default) sends the photo to Byron on Telegram automatically when it finishes (exactly once); send=False only
    renders and returns the file path via ara_photo_status. wait=True blocks until done (~80s). Rate limited ~10/hour.
    """ + _PHOTO_CONTROL_DOC
    import ara_photo
    try:
        controls = _photo_controls(prompt, add_to_prompt, negative_prompt, add_to_negative, seed, width, height, size,
                                   steps, cfg, lora_strength, variation_of)
        plan, info = ara_photo.resolve_plan(description, controls)
    except Exception as exc:
        return json.dumps({"ok": False, "error": type(exc).__name__, "detail": str(exc)[:300]})
    planned = {"planned": ara_photo.settings_summary(plan), "prompt_mode": info["prompt_mode"], "notes": info["notes"]}
    if not wait:
        try:
            job = ara_photo.submit(description, send=send, controls=controls, plan=plan, info=info)
        except ara_photo.RateLimited:
            return json.dumps({"ok": False, "error": "rate_limited", "remaining_this_hour": 0})
        except Exception as exc:
            return json.dumps({"ok": False, "error": type(exc).__name__, "detail": str(exc)[:300]})
        jplan = job.get("plan") or plan
        return json.dumps({"ok": True, "job_id": job["job_id"], "state": job["state"], "send_on_done": send,
                           "expected_seconds": job["expected_seconds"], "output_dir": job["output_dir"],
                           "planned": ara_photo.settings_summary(jplan), "prompt_mode": job.get("prompt_mode"),
                           "notes": job.get("notes"),
                           "remaining_this_hour": ara_photo.remaining_this_hour(),
                           "next": f"call ara_photo_status(job_id='{job['job_id']}') every ~15s until state is done or error"})
    try:
        res = ara_photo.generate(description, plan=plan)
    except ara_photo.RateLimited:
        return json.dumps({"ok": False, "error": "rate_limited", "remaining_this_hour": 0})
    except Exception as exc:
        return json.dumps({"ok": False, "error": type(exc).__name__, "detail": str(exc)[:300]})
    out = {"ok": True, "path": res["path"], "seconds": res["seconds"], "seed": res["seed"], **planned,
           "remaining_this_hour": ara_photo.remaining_this_hour(), "sent": False}
    out["planned"]["seed"] = res["seed"]
    if send:
        chat = _chat("")
        with open(res["path"], "rb") as f:
            r = C.tg("sendPhoto", timeout=120, data={"chat_id": chat}, files={"photo": ("ara.png", f, "image/png")})
        C.log_message(chat, "Ara", "out", "image", "[photo] " + (description or "selfie"), mcp_read=1)
        out.update(sent=True, message_id=r.get("message_id"))
    return json.dumps(out)


@mcp.tool()
def ara_photo_preview(description: str = "", prompt: str = "", add_to_prompt: str = "", negative_prompt: str = "",
                      add_to_negative: str = "", seed: int = -1, size: str = "", width: int = 0, height: int = 0,
                      steps: int = 0, cfg: float = -1, lora_strength: float = -1, variation_of: str = "") -> str:
    """Dry run: show the EXACT positive prompt, negative prompt, seed and settings (size, steps, cfg, LoRA strength) that
    ara_generate_photo would send to ComfyUI for these arguments. Renders nothing, sends nothing, costs no rate limit.
    Use it to check what your description really turns into before spending a render.
    """ + _PHOTO_CONTROL_DOC
    import ara_photo
    try:
        controls = _photo_controls(prompt, add_to_prompt, negative_prompt, add_to_negative, seed, width, height, size,
                                   steps, cfg, lora_strength, variation_of)
        return json.dumps(ara_photo.preview(description, controls))
    except Exception as exc:
        return json.dumps({"ok": False, "error": type(exc).__name__, "detail": str(exc)[:300]})


@mcp.tool()
def ara_photo_status(job_id: str, send: bool = False) -> str:
    """Status of a photo job queued by ara_generate_photo: state is queued, running, done or error. Includes the exact
    positive prompt (planned_prompt while pending, prompt when done), negative prompt, seed and settings (size, steps, cfg,
    LoRA strength) used. When done it includes the output file path, render seconds and whether it was sent. send=True sends
    a finished photo to Byron on Telegram if it has not been sent yet (never twice). Returns immediately."""
    import ara_photo
    try:
        return json.dumps(ara_photo.job_status(job_id, send=send))
    except (KeyError, ValueError) as exc:
        return json.dumps({"ok": False, "error": type(exc).__name__, "detail": str(exc)})


@mcp.tool()
def whatsapp_send(to: str, text: str) -> str:
    """Placeholder: WhatsApp sending is NOT implemented; nothing is sent."""
    return json.dumps({"sent": False, "note": "WhatsApp not implemented"})


# t432u (2026-12-07): ComfyUI direct control, Tailscale and restricted-SSH tools live in ara_ops.py.
import ara_ops
OPS_TOOLS = ara_ops.register(mcp)
import ara_obs
ara_obs.install(mcp)   # method/tool-count logging, no args or secrets


@mcp.tool()
def ara_capabilities() -> str:
    """Ara's real, current tools from this server's live registry (count, names, grouped summary, and what she does
    NOT have). Use this before telling Byron what Ara can do. Does not message anyone."""
    reg = _registry()
    return json.dumps({"registry": reg, "summary": CAP.capability_prompt(reg)})


def _live_tool_names() -> list[str]:
    import asyncio
    return [t.name for t in asyncio.run(mcp.list_tools())]


try:
    _LIVE_REGISTRY = CAP.registry_from_names(_live_tool_names())
except Exception as exc:   # never let self-knowledge break the server; guard then falls back to the file or None
    log.warning("could not build live tool registry: %s", type(exc).__name__)


if __name__ == "__main__":
    if _LIVE_REGISTRY is not None:
        try:
            CAP.write_registry(_LIVE_REGISTRY["tools"])
        except OSError as exc:
            log.warning("could not write capabilities registry: %s", type(exc).__name__)
    log.info("ara_mcp on 127.0.0.1:%d path=%s token=%s chat=%s voice=%s", PORT,
             "/mcp/<secret>" if SECRET else "/mcp", bool(C.TELEGRAM_TOKEN), bool(C.TELEGRAM_CHAT_ID), C.VOICE_BACKEND)
    mcp.run(transport="streamable-http", host="127.0.0.1", port=PORT,
            streamable_http_path=f"/mcp/{SECRET}" if SECRET else "/mcp",
            stateless_http=True, json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
