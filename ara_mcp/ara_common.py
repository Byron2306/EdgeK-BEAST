"""Shared helpers for ara_mcp.py (Grok connector) and ara_bridge.py (Telegram auto-reply).

Config: ~/.config/ara_mcp/ara_mcp.env (0600). Store: ~/.config/ara_mcp/ara.db (SQLite).
The bridge is the ONLY getUpdates poller; it writes every update into `messages`,
and ara_mcp's get_incoming reads unread rows from there.
"""
import base64, json, logging, os, pathlib, re, sqlite3, subprocess, tempfile, time
from datetime import datetime, timezone

import requests

CFG_DIR = pathlib.Path("~/.config/ara_mcp").expanduser()
ENV_FILE = pathlib.Path(os.environ.get("ARA_MCP_ENV", str(CFG_DIR / "ara_mcp.env"))).expanduser()
if ENV_FILE.exists():
    for _l in ENV_FILE.read_text().splitlines():
        _l = _l.strip()
        if _l and not _l.startswith("#") and "=" in _l:
            _k, _v = _l.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

E = os.environ.get
TELEGRAM_TOKEN = E("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = E("TELEGRAM_CHAT_ID", "")
XAI_KEY = E("XAI_API_KEY", "")
VOICE_BACKEND = E("VOICE_BACKEND", "xai" if XAI_KEY else "local").lower()
XAI_VOICE = E("XAI_VOICE", "ara")
POCKET_TTS_URL = E("POCKET_TTS_URL", "http://127.0.0.1:8133")
POCKET_VOICE = E("POCKET_VOICE", "jane")  # stock preset, never 'vera'
POCKET_TTS_BIN = os.path.expanduser(E("POCKET_TTS_BIN", "~/.local/share/dio-pocket-tts/venv/bin/pocket-tts"))
TTS_USD_PER_CHAR = 15 / 1_000_000
DB_PATH = pathlib.Path(E("ARA_DB", str(CFG_DIR / "ara.db"))).expanduser()
TG = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"

log = logging.getLogger("ara")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")  # local (SAST) day


# ---------------- store ----------------
def db() -> sqlite3.Connection:
    CFG_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY, ts TEXT, update_id INTEGER, chat_id TEXT, name TEXT,
        direction TEXT, kind TEXT, text TEXT, mcp_read INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, ts TEXT, priority TEXT, message TEXT);
    CREATE TABLE IF NOT EXISTS spend(id INTEGER PRIMARY KEY, ts TEXT, day TEXT, source TEXT,
        model TEXT, prompt_tokens INTEGER, cached_tokens INTEGER, completion_tokens INTEGER,
        tts_chars INTEGER, usd REAL, note TEXT);
    """)
    return c


def kv_get(k, default=None):
    with db() as c:
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def kv_set(k, v):
    with db() as c:
        c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def log_message(chat_id, name, direction, kind, text, update_id=None, mcp_read=0):
    with db() as c:
        c.execute("INSERT INTO messages(ts,update_id,chat_id,name,direction,kind,text,mcp_read) VALUES(?,?,?,?,?,?,?,?)",
                  (now_iso(), update_id, str(chat_id), name, direction, kind, text, mcp_read))


def add_note(message, priority="normal"):
    with db() as c:
        c.execute("INSERT INTO notes(ts,priority,message) VALUES(?,?,?)", (now_iso(), priority, message))


def log_spend(source, usd, model="", prompt_tokens=0, cached_tokens=0, completion_tokens=0, tts_chars=0, note=""):
    with db() as c:
        c.execute("INSERT INTO spend(ts,day,source,model,prompt_tokens,cached_tokens,completion_tokens,tts_chars,usd,note)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)", (now_iso(), today(), source, model, prompt_tokens, cached_tokens,
                                                   completion_tokens, tts_chars, usd, note))


def spend_today() -> float:
    with db() as c:
        return c.execute("SELECT COALESCE(SUM(usd),0) s FROM spend WHERE day=?", (today(),)).fetchone()["s"]


# ---------------- telegram ----------------
def tg(method: str, timeout=60, **kw) -> dict:
    if not TELEGRAM_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN missing")
    r = requests.post(f"{TG}/{method}", timeout=timeout, **kw)
    j = r.json()
    if not j.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {j.get('error_code')} {j.get('description')}")
    return j["result"]


def tg_download(file_id: str) -> tuple[bytes, str]:
    f = tg("getFile", json={"file_id": file_id})
    data = requests.get(f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{f['file_path']}", timeout=120).content
    return data, f["file_path"]


# ---------------- speech ----------------
def _ffmpeg_ogg(src: str, dst: str):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", src, "-ac", "1", "-ar", "48000",
                    "-c:a", "libopus", "-b:a", "48k", "-application", "voip", dst], check=True, timeout=120)


def speakable(text: str) -> str:
    t = re.sub(r"\*[^*]{1,200}\*", "", text)          # drop *action* asides
    t = re.sub(r"[*_`#>~]", "", t)
    return re.sub(r"\s+", " ", t).strip()[:2000]


def synth_ogg(text: str, d: str, source: str = "tts") -> tuple[str, dict]:
    """Returns (ogg_path, info). xAI 'ara' voice first (if VOICE_BACKEND=xai), jane fallback."""
    info = {"backend": None, "chars": len(text), "usd": 0.0}
    raw = None
    if VOICE_BACKEND == "xai" and XAI_KEY:
        try:
            t0 = time.time()
            r = requests.post("https://api.x.ai/v1/tts", timeout=90,
                              headers={"Authorization": f"Bearer {XAI_KEY}"},
                              json={"text": text, "voice_id": XAI_VOICE, "language": "en",
                                    "output_format": {"codec": "mp3", "sample_rate": 48000, "bit_rate": 128000}})
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code} {r.text[:160]}")
            raw = f"{d}/raw.mp3"
            pathlib.Path(raw).write_bytes(r.content)
            usd = len(text) * TTS_USD_PER_CHAR
            log_spend(source, usd, model=f"tts:{XAI_VOICE}", tts_chars=len(text))
            info.update(backend=f"xai:{XAI_VOICE}", usd=usd, tts_seconds=round(time.time() - t0, 2))
        except Exception as e:
            log.warning("xAI TTS failed (%s); falling back to jane", e)
            raw = None
    if raw is None:
        raw = f"{d}/raw.wav"
        try:
            r = requests.post(f"{POCKET_TTS_URL}/tts", data={"text": text, "voice_url": POCKET_VOICE}, timeout=120)
            r.raise_for_status()
            pathlib.Path(raw).write_bytes(r.content)
        except Exception as e:
            log.warning("pocket-tts server unavailable (%s); using CLI", e)
            subprocess.run([POCKET_TTS_BIN, "generate", "--quiet", "--voice", POCKET_VOICE, "--text", text,
                            "--output-path", raw], check=True, timeout=300, env={**os.environ, "CUDA_VISIBLE_DEVICES": ""})
        info["backend"] = f"local:{POCKET_VOICE}"
    ogg = f"{d}/voice.ogg"
    _ffmpeg_ogg(raw, ogg)
    return ogg, info


def send_voice(chat_id: str, text: str, source: str = "tts") -> dict:
    with tempfile.TemporaryDirectory() as d:
        ogg, info = synth_ogg(text, d, source)
        with open(ogg, "rb") as f:
            res = tg("sendVoice", data={"chat_id": chat_id}, files={"voice": ("ara.ogg", f, "audio/ogg")})
    info["message_id"] = res["message_id"]
    info["duration_s"] = res.get("voice", {}).get("duration")
    return info


_whisper = None


def transcribe(path: str) -> str:
    global _whisper
    import numpy as np
    from faster_whisper import WhisperModel
    if _whisper is None:
        _whisper = WhisperModel(E("WHISPER_MODEL", "base"), device="cpu", compute_type="int8")
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                         check=True, capture_output=True, timeout=120).stdout
    audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
    segs, _ = _whisper.transcribe(audio, beam_size=1, vad_filter=True)
    return " ".join(s.text.strip() for s in segs).strip()


def image_data_url(data: bytes, path_hint: str) -> str:
    """xAI accepts jpg/png; convert anything else with ffmpeg."""
    ext = path_hint.rsplit(".", 1)[-1].lower() if "." in path_hint else ""
    if ext in ("jpg", "jpeg"):
        mime = "image/jpeg"
    elif ext == "png":
        mime = "image/png"
    else:
        with tempfile.TemporaryDirectory() as d:
            src, dst = f"{d}/in.{ext or 'bin'}", f"{d}/out.jpg"
            pathlib.Path(src).write_bytes(data)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", src, "-frames:v", "1", "-q:v", "3", dst],
                           check=True, timeout=60)
            data, mime = pathlib.Path(dst).read_bytes(), "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"
