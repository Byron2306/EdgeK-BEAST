#!/usr/bin/env python3
"""Ara Telegram auto-reply bridge (always on, systemd --user ara-bridge.service).

- Sole getUpdates long-poller. Every update goes into ~/.config/ara_mcp/ara.db `messages`
  (ara_mcp's get_incoming reads from there, so offsets never race).
- Replies only to TELEGRAM_CHAT_ID (Byron). Everyone else is logged and ignored.
- Voice in -> faster-whisper. Photo / image document -> base64 data URL to a vision Grok model.
- Reply as text, or as a voice note (xAI 'ara' voice, jane fallback) when Byron sent voice or asks for voice.
- Caps: ARA_RATE_PER_HOUR replies/hour, ARA_DAILY_CAP_USD soft daily spend (then local cognition answers).
- Persona, linked history, recall, routing and exactly-once persistence belong to ConversationService.
"""
import hashlib, logging, os, re, sys, tempfile, threading, time, traceback
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ara_common as C
from ara_mcp.ara_capabilities import capability_prompt, load_registry
from ara_mcp.ara_conversation import ConversationRequest, ConversationService, SensoryEvidence
from ara_mcp.ara_persona import clean_reply
from ara_runtime.client import RuntimeClient
from ara_runtime.events import EventStore

_SECRET_PATTERNS = (
    (re.compile(r"bot[0-9]{5,}:[A-Za-z0-9_-]{20,}"), "bot<redacted>"),
    (re.compile(r"(xai-)[A-Za-z0-9]{8,}"), r"\1<redacted>"),
)


def redact_secrets(text: str) -> str:
    """Scrub Telegram bot tokens and xAI keys from text before it reaches a log."""
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class _RedactingFormatter(logging.Formatter):
    """Redacts the fully formatted record, including exception tracebacks and request URLs."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record))


_log_handler = logging.StreamHandler()
_log_handler.setFormatter(_RedactingFormatter("%(asctime)s %(levelname)s %(message)s"))
logging.basicConfig(level=logging.INFO, handlers=[_log_handler])
log = logging.getLogger("ara_bridge")

MODEL = C.E("ARA_MODEL", "grok-4.20-0309-non-reasoning")
VISION_MODEL = C.E("ARA_VISION_MODEL", MODEL)
# USD per 1M tokens (docs.x.ai/developers/pricing, < 200k prompt): input, cached input, output
PRICE_IN, PRICE_CACHED, PRICE_OUT = (float(C.E("ARA_PRICE_IN", "1.25")), float(C.E("ARA_PRICE_CACHED", "0.20")),
                                     float(C.E("ARA_PRICE_OUT", "2.50")))
RATE_PER_HOUR = int(C.E("ARA_RATE_PER_HOUR", "30"))
DAILY_CAP = float(C.E("ARA_DAILY_CAP_USD", "1.00"))
MAX_TOKENS = int(C.E("ARA_MAX_TOKENS", "350"))
OWNER = str(C.TELEGRAM_CHAT_ID)
RUNTIME_URL = C.E("ARA_RUNTIME_URL", "http://127.0.0.1:8134")
LOCAL_TURN_TIMEOUT = float(C.E("ARA_LOCAL_TURN_TIMEOUT", "120"))   # per local-runtime attempt (s)
LOCAL_RETRY_BACKOFF = float(C.E("ARA_LOCAL_RETRY_BACKOFF", "3"))      # pause before the single retry (s)
TYPING_REFRESH_S = 4.0                                                # Telegram shows "typing" for ~5s
TYPING_MAX_S = 600.0
STYLE_FILE = os.path.expanduser(C.E("ARA_STYLE_EXAMPLES", "~/.config/ara_mcp/ara_style_examples.json"))
_runtime_client = None
_conversation_service = None
_conversation_service_key = None


class CloudUnavailable(Exception):
    """Cloud inference is unavailable; the shared core should use local cognition."""

VOICE_ASK = re.compile(r"\b(voice ?(note|message|msg)?|say it|say that|talk to me|let me hear|hear your voice|speak to me)\b", re.I)

# ---------------------------------------------------------------------------------------------
# PHOTO-REQUEST HOOK (for the image tool that is added separately)
#   wants_photo(text, kind)  -> True when Byron is asking Ara for a photo / pic / selfie / nude of her
#   register_photo_handler(fn) -> fn(req: dict) is called AFTER Ara's in-character text reply has been
#       delivered, in a background thread (the text never waits on it). req keys:
#       update_id, chat_id, text (Byron's request), reply (what Ara just sent), kind, source ("local"|"cloud")
#   on_photo_request(...) dispatches to the registered handlers; with none registered it only logs.
# ---------------------------------------------------------------------------------------------
PHOTO_WORDS = re.compile(r"\b(pic|pics|picture|pictures|photo|photos|selfie|selfies|nude|nudes|snap|snaps|image|images)\b", re.I)
PHOTO_SENT_BY_HIM = re.compile(r"\b(i sent|i just sent|sent you|sending you|here'?s|here is|attached|look at (this|my)|check (this|my) out)\b", re.I)
PHOTO_HINT = ("Byron is asking you for a photo / pic of you right now. Reply in one or two short, teasing, in-character "
              "sentences saying you're sending it. Do not refuse, do not describe the picture, do not mention tools, "
              "policies or being unable to.")


def photo_hint() -> str:
    """PHOTO_HINT plus, when the photo plan is already chosen (presets), what the picture will show, so Ara's text
    (cloud Grok or local model) fits the image and never contradicts it."""
    d = getattr(_turn, "photo_desc", "") or ""
    if not d:
        return PHOTO_HINT
    return (PHOTO_HINT + " For your own reference only, the picture that arrives right after your text shows: " + d +
            ". Do not recite or describe it in detail, but flirt in a way that fits it and never contradict it.")


_photo_handlers: list = []
_turn = threading.local()   # per-update state: photo flag, request text, the reply that was actually delivered


def wants_photo(text, kind: str = "text") -> bool:
    """True when Byron's message asks Ara for a photo (not when he attached/sent one himself)."""
    if kind == "image" or not text:
        return False
    return bool(PHOTO_WORDS.search(text)) and not PHOTO_SENT_BY_HIM.search(text)


def register_photo_handler(fn) -> None:
    """Image-tool entry point: fn(req: dict). Called after the text reply is delivered, off the poll thread."""
    if fn not in _photo_handlers:
        _photo_handlers.append(fn)


def on_photo_request(req: dict) -> None:
    if not _photo_handlers:
        log.info("photo request noticed (update %s); no image tool registered yet", req.get("update_id"))
        return
    for fn in list(_photo_handlers):
        def run(fn=fn):
            try:
                fn(dict(req))
            except Exception:
                log.error("photo handler %s failed:\n%s", getattr(fn, "__name__", fn), traceback.format_exc())
        threading.Thread(target=run, name="ara-photo", daemon=True).start()


def _sent(reply: str) -> None:
    _turn.reply = reply


def runtime_client() -> RuntimeClient:
    global _runtime_client
    if _runtime_client is None:
        _runtime_client = RuntimeClient(RUNTIME_URL)
    return _runtime_client


def _notes() -> list:
    with C.db() as connection:
        return connection.execute("SELECT ts, priority, message FROM notes ORDER BY id DESC LIMIT 20").fetchall()


def _set_inbound_text(update_id, text: str) -> None:
    """Replace a provisional voice-note label with the transcript recovered by runtime hearing."""
    if update_id is None or not text:
        return
    with C.db() as connection:
        connection.execute(
            "UPDATE messages SET text=? WHERE update_id=? AND direction='in' AND chat_id=?",
            (text, update_id, OWNER),
        )


def _shared_cloud_chat(messages: list[dict]) -> tuple[str, dict]:
    """Cloud inference port for the shared core; transport media remains bridge-owned."""
    if not C.XAI_KEY:
        raise CloudUnavailable("no xAI key")
    if replies_last_hour() >= RATE_PER_HOUR:
        raise CloudUnavailable(f"hourly cap {RATE_PER_HOUR}/h reached")
    if C.spend_today() >= DAILY_CAP:
        raise CloudUnavailable(f"daily cap ${DAILY_CAP:.2f} reached")

    outbound = [dict(message) for message in messages]
    if getattr(_turn, "photo", False):
        outbound[0]["content"] = f"{outbound[0]['content']}\n\n{photo_hint()}"
    model = MODEL
    if getattr(_turn, "kind", "") == "image" and getattr(_turn, "media_data", None):
        image_url = C.image_data_url(_turn.media_data, "frame." + (_turn.media_mime or "image/jpeg").split("/")[-1])
        caption = getattr(_turn, "request_text", "") or "(Byron sent this photo without a caption.)"
        outbound[-1]["content"] = [
            {"type": "image_url", "image_url": {"url": image_url, "detail": "high"}},
            {"type": "text", "text": caption},
        ]
        model = VISION_MODEL
    reply, info = chat(outbound, model, source="bridge")
    log.info("shared cloud reply model=%s tokens=%s/%s cost=$%.5f %.1fs", info["model"], info["prompt_tokens"],
             info["completion_tokens"], info["usd"], info["seconds"])
    return (reply or "").strip(), {"model": info.get("model") or model}


def _shared_local_turn(request_id: str, session_id: str, text: str, **kwargs) -> dict:
    """Runtime inference port with the bridge's bounded retry and raw media forwarding."""
    persona = kwargs.pop("presentation_persona")
    if getattr(_turn, "photo", False):
        persona = f"{persona}\n\n{photo_hint()}"
    audio = None
    image = None
    if getattr(_turn, "media_data", None):
        media = (_turn.media_data, _turn.media_mime, "uploaded")
        if getattr(_turn, "kind", "") == "voice":
            audio = media
        elif getattr(_turn, "kind", "") == "image":
            image = media
    last = None
    for attempt in (1, 2):
        try:
            return runtime_client().turn(
                request_id, session_id, text, audio=audio, image=image,
                presentation_persona=persona, timeout=LOCAL_TURN_TIMEOUT, **kwargs,
            )
        except requests.exceptions.RequestException as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            body = (getattr(response, "text", "") or "")[:300].replace("\n", " ")
            log.warning("local runtime attempt %d/2 failed: %s status=%s body=%s", attempt,
                        type(exc).__name__, status, body)
            last = exc
            if attempt == 1:
                time.sleep(LOCAL_RETRY_BACKOFF)
    raise last


def conversation_service() -> ConversationService:
    """Return the process-local adapter for Ara's shared append-only conversation core."""
    global _conversation_service, _conversation_service_key
    database = Path(C.DB_PATH).expanduser().resolve()
    key = (database, RUNTIME_URL, OWNER)
    if _conversation_service is not None and _conversation_service_key == key:
        return _conversation_service
    events = EventStore(database)
    events.initialize()
    client = runtime_client()
    _conversation_service = ConversationService(
        events=events,
        scope_session="companion:byron",
        cloud_chat=_shared_cloud_chat,
        local_turn=_shared_local_turn,
        local_status=client.local_status,
        recall=client.recall,
        remember=client.remember,
        remember_status=client.remember_status,
        lock_root=database.parent / "conversation-locks",
        style_path=Path(STYLE_FILE).expanduser(),
        notes=_notes,
        clock=lambda: datetime.now(timezone.utc),
        local_resolution_timeout=LOCAL_TURN_TIMEOUT,
        capabilities=lambda: capability_prompt(load_registry()),
    )
    _conversation_service_key = key
    return _conversation_service


class _Typing:
    """Keeps Telegram's typing / recording indicator alive (refreshed every ~4s) until stop()."""

    def __init__(self, action: str):
        self.action = action
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="ara-typing", daemon=True)
        self._thread.start()

    def _run(self):
        deadline = time.time() + TYPING_MAX_S
        while not self._stop.is_set() and time.time() < deadline:
            try:
                C.tg("sendChatAction", json={"chat_id": OWNER, "action": self.action}, timeout=10)
            except Exception:
                pass
            self._stop.wait(TYPING_REFRESH_S)

    def stop(self):
        self._stop.set()


def _media_mime(path: str, fallback: str) -> str:
    suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {
        "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg", "wav": "audio/wav",
        "mp3": "audio/mpeg", "mpeg": "audio/mpeg", "webm": "audio/webm",
        "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp",
    }.get(suffix, fallback)


def cost(usage: dict) -> tuple[float, int, int, int]:
    p = int(usage.get("prompt_tokens", 0))
    cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0)
    # xAI reports reasoning tokens separately; both bill at the output rate
    out = int(usage.get("completion_tokens", 0)) + int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0)
    usd = ((p - cached) * PRICE_IN + cached * PRICE_CACHED + out * PRICE_OUT) / 1_000_000
    return usd, p, cached, out


def chat(messages, model, source="chat") -> tuple[str, dict]:
    t0 = time.time()
    r = requests.post("https://api.x.ai/v1/chat/completions", timeout=120,
                      headers={"Authorization": f"Bearer {C.XAI_KEY}"},
                      json={"model": model, "messages": messages, "max_tokens": MAX_TOKENS, "temperature": 0.9})
    if r.status_code != 200:
        raise RuntimeError(f"xAI chat HTTP {r.status_code}: {r.text[:200]}")
    j = r.json()
    text = (j["choices"][0]["message"].get("content") or "").strip()
    usd, p, cached, out = cost(j.get("usage", {}))
    C.log_spend(source, usd, model=model, prompt_tokens=p, cached_tokens=cached, completion_tokens=out)
    return text, {"usd": usd, "prompt_tokens": p, "cached_tokens": cached, "completion_tokens": out,
                  "seconds": round(time.time() - t0, 2), "model": model}


def replies_last_hour() -> int:
    cutoff = time.time() - 3600
    with C.db() as c:
        rows = c.execute("SELECT ts FROM messages WHERE chat_id=? AND direction='out' ORDER BY id DESC LIMIT ?",
                         (OWNER, RATE_PER_HOUR + 5)).fetchall()
    from datetime import datetime
    return sum(1 for r in rows if datetime.fromisoformat(r["ts"]).timestamp() > cutoff)


def send_text(text: str):
    res = C.tg("sendMessage", json={"chat_id": OWNER, "text": text[:4096]})
    C.log_message(OWNER, "Ara", "out", "text", text, mcp_read=1)
    return res


def _owner_notice(text: str) -> None:
    """Plain control-interface notice to Byron (help text, unmatched control values). Never routed through the LLM."""
    try:
        C.tg("sendMessage", json={"chat_id": OWNER, "text": text[:4000]})
        C.log_message(OWNER, "Ara", "out", "text", text[:500], mcp_read=1)
    except Exception as e:  # noqa: BLE001
        log.warning("owner notice failed: %s", type(e).__name__)


def _photo_controls(text, kind):
    """Slash controls for the photo presets (ara_presets.py): /photo help, /photo list <what>, /photo pose=... .
    Returns (text_for_reply, forced_photo, plan). text None = fully handled here (help/list)."""
    if kind != "text" or not text or not text.lstrip().startswith("/"):
        return text, False, None
    try:
        import ara_presets as AP
    except Exception:
        return text, False, None
    if not AP.CMD_RE.match(text):
        return text, False, None
    p = AP.plan(text)
    if p and p.get("help"):
        _owner_notice(AP.help_text(p["help"]))
        return None, False, None
    desc = (p or {}).get("description") or "a surprise"
    if p and p.get("warnings"):
        _owner_notice("Heads up: " + "; ".join(p["warnings"][:4]) + ". I picked something for those. (/photo help)")
    return f"Send me a pic of you: {desc}.", True, p


def _plan_photo(raw_text) -> None:
    """Choose the photo plan once (preset pose/outfit/act... + seed) so the text reply and the render agree."""
    try:
        import ara_presets as AP
        p = AP.plan(raw_text)
    except Exception as e:  # noqa: BLE001
        log.warning("photo plan failed (%s); the renderer will plan on its own", type(e).__name__)
        return
    if p and not p.get("help"):
        _turn.plan = p
        _turn.photo_desc = p.get("description") or ""
        log.info("photo plan: %s | %s", p.get("shot"), p.get("description"))


def handle(update: dict):
    """Wrapper: typing indicator from the moment an owner message arrives until we are done."""
    m = update.get("message") or update.get("edited_message") or {}
    typing = None
    try:
        if m and str((m.get("chat") or {}).get("id")) == OWNER and (m.get("text") or "").strip() != "/start":
            wants_voice = "voice" in m or "audio" in m or bool(m.get("text") and VOICE_ASK.search(m["text"]))
            typing = _Typing("record_voice" if wants_voice else "typing")
        _turn.reply, _turn.photo, _turn.text, _turn.kind, _turn.source = None, False, None, None, "local"
        _turn.plan, _turn.photo_desc = None, ""
        _turn.media_data, _turn.media_mime, _turn.request_text = None, None, ""
        _handle(update)
        if getattr(_turn, "photo", False) and getattr(_turn, "reply", None):
            try:
                on_photo_request({"update_id": update.get("update_id"), "chat_id": OWNER, "text": _turn.text,
                                  "reply": _turn.reply, "kind": _turn.kind, "source": _turn.source,
                                  "plan": getattr(_turn, "plan", None)})
            except Exception:
                log.error("photo hook dispatch failed:\n%s", traceback.format_exc())
    finally:
        if typing:
            typing.stop()


def _deliver(reply: str, want_voice: bool, source: str) -> None:
    if want_voice:
        try:
            vinfo = C.send_voice(OWNER, C.speakable(reply), source="bridge" if source == "cloud" else "bridge-local")
            C.log_message(OWNER, "Ara", "out", "voice", reply, mcp_read=1)
            _sent(reply)
            log.info("voice reply source=%s backend=%s", source, vinfo.get("backend"))
            return
        except Exception as e:
            log.error("voice reply failed (%s); sending text", e)
    try:
        send_text(reply)
        _sent(reply)
    except Exception as e:
        log.error("reply delivery failed: %s", type(e).__name__)


def _handle(update: dict):
    m = update.get("message") or update.get("edited_message") or {}
    if not m:
        return
    chat_id = str(m["chat"]["id"])
    name = m["chat"].get("first_name") or m["chat"].get("title") or ""
    caption = m.get("caption") or ""
    kind, text, image_url = "text", m.get("text"), None
    media_data, media_mime = None, None

    try:
        if "voice" in m or "audio" in m:
            kind = "voice"
            data, path = C.tg_download((m.get("voice") or m.get("audio"))["file_id"])
            if chat_id == OWNER:
                media_data, media_mime = data, _media_mime(path, "audio/ogg")
                try:
                    suffix = "." + path.rsplit(".", 1)[-1] if "." in path else ".ogg"
                    with tempfile.NamedTemporaryFile(suffix=suffix) as audio_file:
                        audio_file.write(data)
                        audio_file.flush()
                        text = C.transcribe(audio_file.name)
                except Exception as e:
                    log.warning("voice transcription failed (%s); local hearing will use the raw note", type(e).__name__)
                    text = caption or "(Byron sent a voice note.)"
            else:
                text = "[voice note]"
        elif "photo" in m:
            kind = "image"
            if chat_id == OWNER:
                data, path = C.tg_download(m["photo"][-1]["file_id"])  # largest size is last
                media_data, media_mime = data, _media_mime(path, "image/jpeg")
            text = caption or ""
        elif (m.get("document") or {}).get("mime_type", "").startswith("image/"):
            kind = "image"
            if chat_id == OWNER:
                data, path = C.tg_download(m["document"]["file_id"])
                media_data = data
                media_mime = m["document"].get("mime_type") or _media_mime(m["document"].get("file_name") or path, "image/jpeg")
            text = caption or ""
    except Exception as e:
        log.error("media handling failed: %s", e)
        text = (text or caption or "") + f" [media could not be processed: {e}]"

    C.log_message(chat_id, name, "in", kind, text if text is not None else f"[{kind}]", update_id=update["update_id"])
    if chat_id != OWNER:
        log.info("ignored message from non-owner chat %s", chat_id)
        return
    if text and text.strip() in ("/start",):
        return

    want_voice = kind == "voice" or bool(text and VOICE_ASK.search(text))
    raw_text = text
    text, photo_forced, cmd_plan = _photo_controls(text, kind)
    if text is None:
        return                      # /photo help or /photo list: answered directly, nothing else to do
    photo = photo_forced or wants_photo(text, kind)
    if cmd_plan:
        _turn.plan, _turn.photo_desc = cmd_plan, cmd_plan.get("description") or ""
    elif photo and kind == "text":
        _plan_photo(raw_text)
    _turn.photo, _turn.text, _turn.kind = photo, raw_text, kind
    _turn.media_data, _turn.media_mime, _turn.request_text = media_data, media_mime, text or caption or ""
    evidence = SensoryEvidence(
        transcript=(text or "") if kind == "voice" else "",
        acoustic={"kind": "voice_note", "mime": media_mime or "audio/ogg"} if kind == "voice" else None,
        visual=({"kind": "image", "mime": media_mime or "image/jpeg", "caption": caption},) if kind == "image" else (),
        media=({
            "sha256": hashlib.sha256(media_data).hexdigest(),
            "mime": media_mime or ("audio/ogg" if kind == "voice" else "image/jpeg"),
            "source": "telegram",
        },) if media_data is not None else (),
    )
    try:
        result = conversation_service().respond(ConversationRequest(
            request_id=str(update["update_id"]),
            scope_session="companion:byron",
            channel_session=f"telegram:{OWNER}",
            text="" if kind == "voice" else (text or ""),
            evidence=evidence,
            want_voice=want_voice,
        ))
        if kind == "voice" and result.transcript:
            try:
                _set_inbound_text(update.get("update_id"), result.transcript)
            except Exception as exc:
                log.warning("recovered transcript could not update Telegram history: %s", type(exc).__name__)
        reply = clean_reply(result.reply)
        _turn.source = result.source
    except Exception as e:
        log.warning("shared conversation failed: %s %s", type(e).__name__, str(e)[:160])
        reply = None
    if not reply:
        log.warning("no reply produced for update %s", update.get("update_id"))
        return
    _deliver(reply, want_voice, _turn.source)


POLL_BACKOFF_BASE = 5.0
POLL_BACKOFF_MAX = 120.0
POLL_STALL_SECONDS = float(C.E("ARA_POLL_STALL_SECONDS", "240"))   # > getUpdates timeout (70s) with margin
_poll_progress = [time.monotonic()]
_handling = threading.Event()   # set while a received update is being processed


def poll_backoff(failures: int) -> float:
    """Exponential backoff for consecutive poll failures: 5s, 10s, 20s ... capped at 120s."""
    return min(POLL_BACKOFF_MAX, POLL_BACKOFF_BASE * (2 ** max(0, failures - 1)))


def _start_poll_watchdog() -> None:
    """Exit (so systemd restarts us) if the poll loop makes no progress, e.g. a hung DNS lookup.

    Python socket timeouts do not cover name resolution, so a stuck getaddrinfo() can wedge the loop
    with no log output. handle() can legitimately run long, so progress is only judged while polling.
    """
    def watch():
        while True:
            time.sleep(30)
            idle = time.monotonic() - _poll_progress[0]
            if idle > POLL_STALL_SECONDS and not _handling.is_set():
                log.error("poll loop stalled for %.0fs with no progress; exiting for systemd restart", idle)
                logging.shutdown()
                os._exit(75)
    threading.Thread(target=watch, name="poll-watchdog", daemon=True).start()


def main():
    if not (C.TELEGRAM_TOKEN and OWNER):
        log.error("missing TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID in %s", C.ENV_FILE)
        sys.exit(2)
    try:  # local ComfyUI self-photos (ara_photo.py); registered only in the live bridge, not under tests
        import ara_photo
        register_photo_handler(ara_photo.make_telegram_handler(C, log))
        log.info("photo handler registered: ara_photo (ComfyUI %s, lora=%s, %dx%d, %d steps, %d/h)", ara_photo.COMFY,
                 ara_photo.LORA_NAME, ara_photo.WIDTH, ara_photo.HEIGHT, ara_photo.STEPS, ara_photo.MAX_PER_HOUR)
    except Exception as e:
        log.warning("photo handler not registered: %s", type(e).__name__)
    try:
        C.tg("deleteWebhook", json={"drop_pending_updates": False})
    except Exception as e:
        log.warning("deleteWebhook: %s", e)
    log.info("ara_bridge up: model=%s vision=%s voice=%s rate=%d/h cap=$%.2f/day", MODEL, VISION_MODEL,
             C.VOICE_BACKEND, RATE_PER_HOUR, DAILY_CAP)
    if "--online" in sys.argv:
        send_text("Ara bridge online")
    _start_poll_watchdog()
    failures = 0
    while True:
        try:
            offset = int(C.kv_get("tg_offset", "0"))
            _poll_progress[0] = time.monotonic()
            ups = C.tg("getUpdates", timeout=70, json={"offset": offset, "timeout": 50,
                                                      "allowed_updates": ["message", "edited_message"]})
            if failures:
                log.info("poll recovered after %d failed attempt(s)", failures)
                failures = 0
            _poll_progress[0] = time.monotonic()
            for u in ups:
                C.kv_set("tg_offset", u["update_id"] + 1)  # advance first: never re-answer on crash
                _handling.set()
                try:
                    handle(u)
                except Exception:
                    log.error("handle failed:\n%s", traceback.format_exc())
                finally:
                    _handling.clear()
                    _poll_progress[0] = time.monotonic()
        except requests.exceptions.ReadTimeout:
            continue
        except Exception as e:
            failures += 1
            delay = poll_backoff(failures)
            log.error("poll error (attempt %d, retrying in %.0fs): %s", failures, delay, e)
            time.sleep(delay)


if __name__ == "__main__":
    main()
