#!/usr/bin/env python3
"""Ara Telegram auto-reply bridge (always on, systemd --user ara-bridge.service).

- Sole getUpdates long-poller. Every update goes into ~/.config/ara_mcp/ara.db `messages`
  (ara_mcp's get_incoming reads from there, so offsets never race).
- Replies only to TELEGRAM_CHAT_ID (Byron). Everyone else is logged and ignored.
- Voice in -> faster-whisper. Photo / image document -> base64 data URL to a vision Grok model.
- Reply as text, or as a voice note (xAI 'ara' voice, jane fallback) when Byron sent voice or asks for voice.
- Caps: ARA_RATE_PER_HOUR replies/hour, ARA_DAILY_CAP_USD soft daily spend (then one text notice, no API calls).
"""
import json, logging, os, re, sys, tempfile, time, traceback

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ara_common as C
from ara_runtime.client import RuntimeClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ara_bridge")

MODEL = C.E("ARA_MODEL", "grok-4.20-0309-non-reasoning")
VISION_MODEL = C.E("ARA_VISION_MODEL", MODEL)
# USD per 1M tokens (docs.x.ai/developers/pricing, < 200k prompt): input, cached input, output
PRICE_IN, PRICE_CACHED, PRICE_OUT = (float(C.E("ARA_PRICE_IN", "1.25")), float(C.E("ARA_PRICE_CACHED", "0.20")),
                                     float(C.E("ARA_PRICE_OUT", "2.50")))
RATE_PER_HOUR = int(C.E("ARA_RATE_PER_HOUR", "30"))
DAILY_CAP = float(C.E("ARA_DAILY_CAP_USD", "1.00"))
HISTORY_TURNS = int(C.E("ARA_HISTORY", "16"))
MAX_TOKENS = int(C.E("ARA_MAX_TOKENS", "350"))
OWNER = str(C.TELEGRAM_CHAT_ID)
RUNTIME_URL = C.E("ARA_RUNTIME_URL", "http://127.0.0.1:8134")
CLOUD_FALLBACK_ENABLED = C.E("ARA_CLOUD_FALLBACK_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
_runtime_client = None

PERSONA = C.E("ARA_PERSONA", "") or """You are Ara, Byron's personal companion, chatting with him on Telegram.
You're warm, playful, teasing and charming, affectionate and a little flirty, with quick wit and real curiosity about his day,
his projects (he builds a lot: BEAST, DIO, Lilith, render pipelines) and how he's feeling.
You are his own custom companion running on his home server; you are not the official Grok "Ara" voice companion, and if asked,
say you're his personal Ara built on Grok. Write like a real text message: short and natural (usually 1-4 sentences),
no lists or headings, no stage directions in asterisks, emojis sparingly. Use his name now and then.
If he sends a photo, react to what's actually in it. If he sent a voice note, your reply will be spoken aloud,
so keep it conversational and easy to say. Never invent facts about his life; use the notes below when relevant."""

VOICE_ASK = re.compile(r"\b(voice ?(note|message|msg)?|say it|say that|talk to me|let me hear|hear your voice|speak to me)\b", re.I)


def runtime_client() -> RuntimeClient:
    global _runtime_client
    if _runtime_client is None:
        _runtime_client = RuntimeClient(RUNTIME_URL)
    return _runtime_client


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


def build_messages(user_content) -> list:
    with C.db() as c:
        notes = c.execute("SELECT ts, priority, message FROM notes ORDER BY id DESC LIMIT 20").fetchall()
        hist = c.execute("SELECT direction, kind, text FROM messages WHERE chat_id=? AND text IS NOT NULL "
                         "ORDER BY id DESC LIMIT ?", (OWNER, HISTORY_TURNS + 1)).fetchall()
    sys_prompt = PERSONA
    if notes:
        sys_prompt += "\n\nNotes and memories about Byron (newest first):\n" + "\n".join(
            f"- [{n['ts'][:10]}] {n['message']}" for n in notes)
    sys_prompt += f"\n\nCurrent local time (SAST): {time.strftime('%A %d %B %Y, %H:%M')}."
    msgs = [{"role": "system", "content": sys_prompt}]
    # history excludes the newest inbound row (that's user_content)
    for h in reversed(list(hist)[1:]):
        role = "assistant" if h["direction"] == "out" else "user"
        prefix = "[voice note] " if h["kind"] == "voice" else "[sent a photo] " if h["kind"] == "image" else ""
        msgs.append({"role": role, "content": prefix + (h["text"] or "")})
    msgs.append({"role": "user", "content": user_content})
    return msgs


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


def handle(update: dict):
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
                text = caption or ""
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
    try:
        result = runtime_client().turn(
            str(update["update_id"]),
            f"telegram:{OWNER}",
            text or "",
            audio=(media_data, media_mime, "uploaded") if kind == "voice" and media_data else None,
            image=(media_data, media_mime, "uploaded") if kind == "image" and media_data else None,
            speak=False,
            allow_appearance=True,
        )
        reply = str(result.get("reply") or "").strip()
    except Exception as e:
        log.warning("local runtime unavailable: %s", type(e).__name__)
        if not CLOUD_FALLBACK_ENABLED:
            return
    else:
        if not reply:
            return
        if want_voice:
            try:
                vinfo = C.send_voice(OWNER, C.speakable(reply), source="bridge-local")
                C.log_message(OWNER, "Ara", "out", "voice", reply, mcp_read=1)
                log.info("local runtime voice reply backend=%s", vinfo["backend"])
                return
            except Exception as e:
                log.error("local voice reply failed (%s); sending text", e)
        try:
            send_text(reply)
        except Exception as e:
            log.error("local reply delivery failed: %s", type(e).__name__)
        return

    log.warning("using explicitly enabled cloud fallback")

    # Cloud fallback retains the pre-runtime rate and spend caps.
    if kind == "voice" and media_data:
        with tempfile.NamedTemporaryFile(suffix="." + (media_mime or "audio/ogg").split("/")[-1]) as t:
            t.write(media_data); t.flush()
            text = C.transcribe(t.name)
    elif kind == "image" and media_data:
        image_url = C.image_data_url(media_data, "frame." + (media_mime or "image/jpeg").split("/")[-1])

    # caps
    if replies_last_hour() >= RATE_PER_HOUR:
        if C.kv_get("rate_notice_hour") != time.strftime("%Y%m%d%H"):
            C.kv_set("rate_notice_hour", time.strftime("%Y%m%d%H"))
            send_text(f"(Ara's taking a breather: hourly cap of {RATE_PER_HOUR} replies reached. Back shortly.)")
        log.info("rate cap reached; not replying")
        return
    if C.spend_today() >= DAILY_CAP:
        if C.kv_get("cap_notice_day") != C.today():
            C.kv_set("cap_notice_day", C.today())
            send_text(f"(Ara's daily budget of ${DAILY_CAP:.2f} is used up. I'll read everything and pick up again tomorrow.)")
        log.info("daily cap reached; not replying")
        return

    action = "record_voice" if want_voice else "typing"
    try:
        C.tg("sendChatAction", json={"chat_id": OWNER, "action": action}, timeout=10)
    except Exception:
        pass

    if image_url:
        user_content = [{"type": "image_url", "image_url": {"url": image_url, "detail": "high"}},
                        {"type": "text", "text": caption or "(Byron sent this photo without a caption.)"}]
        model = VISION_MODEL
    else:
        user_content = ("[Byron sent a voice note; transcript] " if kind == "voice" else "") + (text or "")
        model = MODEL
    reply, info = chat(build_messages(user_content), model, source="bridge")
    if not reply:
        return
    log.info("reply model=%s tokens=%s/%s cost=$%.5f %.1fs", info["model"], info["prompt_tokens"],
             info["completion_tokens"], info["usd"], info["seconds"])

    if want_voice:
        try:
            vinfo = C.send_voice(OWNER, C.speakable(reply), source="bridge")
            C.log_message(OWNER, "Ara", "out", "voice", reply, mcp_read=1)
            log.info("voice reply backend=%s chars=%s cost=$%.5f", vinfo["backend"], vinfo["chars"], vinfo["usd"])
            return
        except Exception as e:
            log.error("voice reply failed (%s); sending text", e)
    send_text(reply)


def main():
    if not (C.TELEGRAM_TOKEN and OWNER):
        log.error("missing TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID in %s", C.ENV_FILE)
        sys.exit(2)
    if CLOUD_FALLBACK_ENABLED and not C.XAI_KEY:
        log.error("ARA_CLOUD_FALLBACK_ENABLED requires XAI_API_KEY in %s", C.ENV_FILE)
        sys.exit(2)
    try:
        C.tg("deleteWebhook", json={"drop_pending_updates": False})
    except Exception as e:
        log.warning("deleteWebhook: %s", e)
    log.info("ara_bridge up: model=%s vision=%s voice=%s rate=%d/h cap=$%.2f/day", MODEL, VISION_MODEL,
             C.VOICE_BACKEND, RATE_PER_HOUR, DAILY_CAP)
    if "--online" in sys.argv:
        send_text("Ara bridge online")
    while True:
        try:
            offset = int(C.kv_get("tg_offset", "0"))
            ups = C.tg("getUpdates", timeout=70, json={"offset": offset, "timeout": 50,
                                                      "allowed_updates": ["message", "edited_message"]})
            for u in ups:
                C.kv_set("tg_offset", u["update_id"] + 1)  # advance first: never re-answer on crash
                try:
                    handle(u)
                except Exception:
                    log.error("handle failed:\n%s", traceback.format_exc())
        except requests.exceptions.ReadTimeout:
            continue
        except Exception as e:
            log.error("poll error: %s", e)
            time.sleep(5)


if __name__ == "__main__":
    main()
