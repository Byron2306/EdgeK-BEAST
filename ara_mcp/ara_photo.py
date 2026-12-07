#!/usr/bin/env python3
"""Ara Telegram photos: local ComfyUI (Krea2 + arafreck LoRA) self-image generator.

Used by ara_bridge.py (photo intent -> sendPhoto) and ara_mcp.py (ara_generate_photo tool).
- Submits to the shared ComfyUI at 127.0.0.1:8188 (dio-comfyui-local.service). Never starts/stops it;
  if Lilith/Pictora jobs are queued ahead, ours simply waits in the ComfyUI queue.
- If VRAM is tight, asks Ollama (client API only) to unload its resident model with keep_alive:0.
- One retry with a fresh seed; overall timeout per attempt. Rate limit ~10 pics/hour.
- Presets: plan_shot() delegates to ara_presets.py (poses / outfits / acts / toys / settings / camera / light, optional
  Lilith depth pose-control, /photo slash controls); requests that select no preset use the original planner (plan_shot_legacy).
- CLI: python ara_photo.py "in a sundress on the beach" [--no-rate-limit]  |  python ara_photo.py "/photo pose=all fours act=plug" --plan-only
"""
from __future__ import annotations

import fcntl
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

COMFY = os.environ.get("ARA_COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
OLLAMA = os.environ.get("ARA_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
COMFY_OUT = Path(os.environ.get("ARA_COMFY_OUTPUT", "/data/byron/lilith-local/runtime/ComfyUI/output"))
UNET_NAME = "nudeFashionV1Krea2_v10_full_bf16.safetensors"
VAE_NAME = "qwen_image_vae.safetensors"
CLIP_NAME = "qwen3vl_4b_fp8_scaled.safetensors"
LORA_NAME = os.environ.get("ARA_PHOTO_LORA", "arafreck-final.safetensors")
LORA_STRENGTH = float(os.environ.get("ARA_PHOTO_LORA_STRENGTH", "1.0"))
WIDTH = int(os.environ.get("ARA_PHOTO_WIDTH", "512"))
HEIGHT = int(os.environ.get("ARA_PHOTO_HEIGHT", "768"))
STEPS = int(os.environ.get("ARA_PHOTO_STEPS", "10"))
CFG = float(os.environ.get("ARA_PHOTO_CFG", "1.0"))
TIMEOUT_S = int(os.environ.get("ARA_PHOTO_TIMEOUT", "420"))
MAX_PER_HOUR = int(os.environ.get("ARA_PHOTO_MAX_PER_HOUR", "10"))
FREE_AFTER = os.environ.get("ARA_PHOTO_FREE_AFTER", "1") != "0"   # RAM is tight: drop models after each pic
MIN_FREE_VRAM_MB = int(os.environ.get("ARA_PHOTO_MIN_FREE_VRAM_MB", "3500"))
STATE_DIR = Path(os.environ.get("ARA_PHOTO_DIR", "~/.config/ara_mcp/photos")).expanduser()
LOCK = STATE_DIR / ".lock"
RATE_FILE = STATE_DIR / "rate.json"

CANON_FACE = ("arafreck, a beautiful adult woman in her mid-20s, copper-red hair with wispy bangs and a high wavy ponytail, "
              "bright green eyes, thin round dark-framed glasses, dense freckles on her face, shoulders and body, "
              "slim figure, medium natural breasts")
CANON_BODY = ("arafreck, an adult woman in her mid-20s, fair skin with dense freckles on her thighs, hips, belly and body, "
              "slim figure, medium natural breasts, trimmed copper-red pubic hair")
CANON_BACK = ("arafreck, an adult woman in her mid-20s, fair skin with dense freckles on her back, hips, buttocks and thighs, "
              "slim waist, copper-red hair in a high wavy ponytail falling down her back, trimmed copper-red pubic hair")
QUALITY = "photorealistic, natural skin texture, sharp focus"
NEG_BASE = ("child, minor, underage, teen, young-looking, extra person, duplicate character, extra limbs, deformed, "
            "mutated hands, extra fingers, watermark, text, logo, distorted proportions, elongated torso, big head, "
            "blurry, lowres, cartoon, 3d render, illustration")
NEG_EXPLICIT = ("portrait, headshot, face close-up, clothed, clothes, dressed, underwear, panties, bra, censored, mosaic, "
                "blurred genitals, deformed genitals, extra holes, fused legs, cropped head, glasses")
NEG_FACE_SHOT = "cropped head, cropped feet"


def _kw(*words):
    return re.compile(r"\b(" + "|".join(words) + r")\b", re.I)


KW_GENITAL = _kw("pussy", "pussies", "vulva", "vagina", "cunt", "clit", "labia", "snatch", "cooch", "kitty", "twat")
KW_ASS = _kw("ass", "asshole", "anus", "butt", "butthole", "booty", "behind", "rear", "bum", "backside", "doggy",
             "doggystyle", "all fours", "bent over", "from behind", "rimming")
KW_BREASTS = _kw("tits", "titties", "boobs", "boob", "breasts", "breast", "nipples", "nipple", "topless", "chest", "cleavage")
KW_NUDE = _kw("nude", "nudes", "naked", "full body", "fullbody", "head to toe", "nothing on", "bare")
KW_SELFIE = _kw("selfie", "selfies", "mirror", "snapchat", "snap")
KW_OUTFIT = _kw("lingerie", "bikini", "dress", "outfit", "bra", "panties", "stockings", "thong", "skirt", "uniform",
                "sundress", "hoodie", "jeans", "shirt", "sweater", "pyjamas", "pajamas", "corset", "swimsuit", "wearing")
KW_FACE = _kw("portrait", "headshot", "your face", "face pic", "face shot", "close up of your face")
KW_SPREAD = _kw("spread", "spreading", "open", "legs open", "wide", "fingering", "fingers", "touching", "squat", "squatting")
KW_CANDID = _kw("candid", "sneaky", "sneak", "secret", "secretly", "quick", "casual", "random", "amateur")

# words dropped from the request before what is left is used as scene/setting text
_FILLER = _kw("please", "pls", "plz", "babe", "baby", "ara", "hey", "can you", "could you", "would you", "will you",
              "can i see", "can i get", "can i have", "i want", "i wanna", "wanna see", "send", "show", "give", "share",
              "snap", "take", "post", "got", "have", "a", "an", "the", "that", "this", "another", "new", "some", "more",
              "any", "one", "now", "for me", "right now", "me", "pic", "pics", "picture", "pictures", "photo", "photos",
              "image", "images", "of you", "of yourself", "of u", "yourself", "you", "your", "ur", "u", "of", "to", "so",
              "love", "darling", "sexy", "naughty", "hot", "cute", "sneaky", "candid")
_ALL_KW = [KW_GENITAL, KW_ASS, KW_BREASTS, KW_NUDE, KW_SELFIE, KW_FACE, KW_SPREAD, KW_CANDID]

PHOTO_INTENT = re.compile(
    r"\b(send|show|give|share|snap|take|post|got|have|can i (see|get|have))\b[^.?!]{0,60}"
    r"\b(pic|pics|picture|pictures|photo|photos|selfie|selfies|image|nude|nudes|snap)\b"
    r"|\b(pic|picture|photo|selfie|nudes?)\s+(of|for)\s+(you|me|yourself)\b"
    r"|\b(let me see you|show me (you|yourself)|what are you wearing.{0,20}(pic|photo))",
    re.I)


def wants_photo(text: str | None) -> bool:
    return bool(text and PHOTO_INTENT.search(text))


def scene_text(text: str | None) -> str:
    """Request words left after removing filler and shot keywords: setting / outfit / mood (e.g. 'at the table')."""
    t = (text or "").lower()
    t = re.sub(r"[^\w,'\- ]+", " ", t)
    for rx in _ALL_KW:
        t = rx.sub(" ", t)
    t = _FILLER.sub(" ", t)
    t = re.sub(r"\b(that|the|a|an)\b", " ", t) if len(t.split()) <= 2 else t
    t = re.sub(r"\s+", " ", t).strip(" ,-")
    return t[:200] if len(t) >= 3 else ""


def plan_shot(text: str | None) -> dict:
    """Preset-aware planner (ara_presets.py: poses / outfits / acts / toys / settings / camera / light, slash controls).
    Requests that select no preset fall through to the original keyword planner below."""
    try:
        import ara_presets
        p = ara_presets.plan(text)
        if p is not None:
            return p
    except Exception as e:  # noqa: BLE001  never let the preset layer break a photo: use the legacy planner
        sys.stderr.write(f"ara_photo: preset planner failed ({type(e).__name__}: {str(e)[:200]}); using legacy plan\n")
    return plan_shot_legacy(text)


def plan_shot_legacy(text: str | None) -> dict:
    """Map a request to composition. Composition tags come FIRST in the prompt, identity tags after.
    Returns dict(shot, face, explicit, composition, canon, scene, negative, width, height, steps, lora)."""
    t = text or ""
    candid = bool(KW_CANDID.search(t))
    spread = bool(KW_SPREAD.search(t))
    scene = scene_text(t)
    amateur = ("candid amateur phone-camera photo, harsh on-camera flash, realistic skin, slightly imperfect framing"
               if candid else "amateur phone-camera photo, realistic skin")
    if KW_GENITAL.search(t):
        shot = "genital"
        comp = ("extreme close-up of her bare pussy between her spread thighs, low-angle POV looking straight at her crotch, "
                "spread legs, fully visible vulva, detailed labia majora and labia minora, clitoris, glistening pink inner labia, "
                "a neat patch of copper-red pubic hair above the vulva, heavily freckled skin with visible freckles on the "
                "inner thighs, hips and belly, her belly and small breasts in the background, "
                "no face in frame, " + amateur)
        p = dict(face=False, explicit=True, canon=CANON_BODY, width=640, height=576, lora=0.6)
    elif KW_ASS.search(t):
        shot = "ass"
        comp = ("photo from directly behind her, bent over and on all fours with her ass raised high toward the camera, "
                "her hands pulling her buttocks wide apart, anus and pussy fully visible and explicit, detailed puckered anus, "
                "labia and a little copper-red pubic hair between her thighs, arched back, heavily freckled back, buttocks "
                "and thighs with visible freckles, head turned away out of frame, "
                + amateur)
        p = dict(face=False, explicit=True, canon=CANON_BACK, width=576, height=704, lora=0.8)
    elif KW_BREASTS.search(t) or (KW_NUDE.search(t) is None and re.search(r"\btopless\b", t, re.I)):
        if KW_SELFIE.search(t):
            shot = "topless_selfie"
            comp = ("arm's-length phone selfie, topless, bare medium natural breasts with erect nipples, freckled chest, "
                    "framed from the top of her head down to the waist so her whole head and hair are in frame, slight high angle, "
                    "her phone held in her hand, "
                    + amateur)
            p = dict(face=True, explicit=True, canon=CANON_FACE, width=544, height=736, lora=0.85)
        else:
            shot = "breasts"
            comp = ("topless close-up of her bare medium natural breasts with erect nipples, freckled chest and collarbones, "
                    "framed from the neck to the navel, chest centered, no face or only her chin in frame, " + amateur)
            p = dict(face=False, explicit=True, canon=CANON_BODY, width=576, height=704, lora=0.65)
    elif KW_NUDE.search(t):
        shot = "nude_full"
        comp = ("full-length photo of her standing completely naked, wide angle shot from across the room, head to toe, "
                "her whole body including thighs, knees, shins and bare feet resting on the floor is visible, "
                "bare breasts with nipples, a neat patch of copper-red pubic hair and visible pussy, slim waist, hips and "
                "long legs, freckles on her body, " + ("legs apart, " if spread else "") + amateur)
        p = dict(face=True, explicit=True, canon=CANON_FACE, width=448, height=896, lora=0.85)
    elif KW_SELFIE.search(t):
        shot = "selfie"
        comp = ("arm's-length phone selfie, front camera, slight high angle, her arm extended, "
                "framed from the face down to the waist, " + amateur)
        p = dict(face=True, explicit=False, canon=CANON_FACE, width=512, height=768, lora=1.0)
    elif KW_FACE.search(t):
        shot = "portrait"
        comp = "close-up portrait of her face and shoulders, looking at the viewer, " + amateur
        p = dict(face=True, explicit=False, canon=CANON_FACE, width=512, height=768, lora=1.0)
    elif KW_OUTFIT.search(t):
        shot = "outfit"
        comp = ("three-quarter body shot from head to mid-thigh, standing, full figure visible with her shape and breasts, "
                + amateur)
        p = dict(face=True, explicit=False, canon=CANON_FACE, width=512, height=768, lora=0.9)
    else:
        shot = "selfie_default"
        comp = ("arm's-length phone selfie, framed from the face down to the waist, playful smile, looking at the viewer, "
                + amateur)
        p = dict(face=True, explicit=False, canon=CANON_FACE, width=512, height=768, lora=1.0)
    neg = NEG_BASE
    if p["explicit"]:
        neg += ", " + NEG_EXPLICIT if not p["face"] else ", " + NEG_EXPLICIT.replace(", glasses", "").replace(", cropped head", "")
    if p["face"]:
        neg += ", " + NEG_FACE_SHOT
    p.update(shot=shot, composition=comp, scene=scene, negative=neg, steps=14, cfg=CFG)
    if p["face"] and p["explicit"]:  # faces stay in frame; glasses are wanted
        p["negative"] = p["negative"].replace("glasses, ", "")
    p["prompt"] = ", ".join(x for x in [comp.rstrip(", "), scene, p["canon"], QUALITY] if x)
    return p


def build_prompt(request_text: str | None) -> str:
    return plan_shot(request_text)["prompt"]


def build_graph(prompt: str, seed: int, prefix: str, negative: str = NEG_BASE, width: int = WIDTH, height: int = HEIGHT,
                steps: int = STEPS, lora: float = LORA_STRENGTH, cfg: float = CFG, control: dict | None = None) -> dict:
    g = {
        "1": {"class_type": "VAELoader", "inputs": {"vae_name": VAE_NAME}},
        "2": {"class_type": "UNETLoader", "inputs": {"unet_name": UNET_NAME, "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP_NAME, "type": "krea2", "device": "default"}},
        "6": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "10": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": prompt}},
        "11": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": negative}},
        "91": {"class_type": "VAEDecode", "inputs": {"samples": ["90", 0], "vae": ["1", 0]}},
        "92": {"class_type": "SaveImage", "inputs": {"images": ["91", 0], "filename_prefix": prefix}},
    }
    model = ["2", 0]
    if control:  # Krea2 depth control (same nodes as the Lilith worker): control image = a ComfyUI input file
        g["50"] = {"class_type": "LoadImage", "inputs": {"image": control["image"]}}
        g["52"] = {"class_type": "Krea2ControlImageEncode", "inputs": {
            "control_image": ["50", 0], "vae": ["1", 0], "resize": "match_latent_size", "upscale_method": "lanczos",
            "crop": "center", "channel_mode": "grayscale", "normalize": "per_image_minmax", "invert": False,
            "batch_mode": "independent_images", "latent": ["6", 0]}}
        g["53"] = {"class_type": "Krea2ControlLoRALoader", "inputs": {
            "model": model, "lora_name": control.get("lora", "depth-control-lora.safetensors"),
            "strength": float(control.get("strength", 0.8))}}
        g["54"] = {"class_type": "Krea2ControlApply", "inputs": {"model": ["53", 0], "control_latent": ["52", 0]}}
        model = ["54", 0]
    if LORA_NAME:
        g["41"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": model, "lora_name": LORA_NAME, "strength_model": float(lora)}}
        model = ["41", 0]
    g["90"] = {"class_type": "KSampler", "inputs": {
        "model": model, "positive": ["10", 0], "negative": ["11", 0], "latent_image": ["6", 0],
        "seed": int(seed), "steps": int(steps), "cfg": float(cfg), "sampler_name": "euler", "scheduler": "simple",
        "denoise": 1.0}}
    return g


def _get(url: str, timeout: int = 30):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def _post(url: str, payload: dict, timeout: int = 30):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        return json.loads(body) if body else {}


# ---- rate limit -------------------------------------------------------------------------------
def _rate_load() -> list[float]:
    try:
        return [float(x) for x in json.loads(RATE_FILE.read_text())]
    except Exception:
        return []


def remaining_this_hour() -> int:
    cutoff = time.time() - 3600
    return max(0, MAX_PER_HOUR - sum(1 for t in _rate_load() if t > cutoff))


def _rate_note() -> None:
    cutoff = time.time() - 3600
    ts = [t for t in _rate_load() if t > cutoff] + [time.time()]
    RATE_FILE.write_text(json.dumps(ts))


class RateLimited(RuntimeError):
    pass


# ---- VRAM -------------------------------------------------------------------------------------
def free_vram_mb() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15).stdout.strip().splitlines()[0]
        total, used = (int(x) for x in out.split(","))
        return total - used
    except Exception:
        return None


def unload_ollama_if_tight() -> list[str]:
    """Client-only: ask Ollama to drop resident models (keep_alive:0) when VRAM is short. Config untouched."""
    free = free_vram_mb()
    if free is not None and free >= MIN_FREE_VRAM_MB:
        return []
    dropped = []
    try:
        for m in _get(f"{OLLAMA}/api/ps", timeout=10).get("models") or []:
            name = m.get("name") or m.get("model")
            if name and m.get("size_vram"):
                _post(f"{OLLAMA}/api/generate", {"model": name, "keep_alive": 0}, timeout=60)
                dropped.append(name)
    except Exception:
        pass
    return dropped


def comfy_free() -> None:
    try:
        _post(f"{COMFY}/free", {"unload_models": True, "free_memory": True}, timeout=30)
    except Exception:
        pass


def comfy_up() -> bool:
    try:
        _get(f"{COMFY}/system_stats", timeout=10)
        return True
    except Exception:
        return False


# ---- generation -------------------------------------------------------------------------------
def _attempt(plan: dict, seed: int, prefix: str, timeout: int) -> Path:
    resp = _post(f"{COMFY}/prompt", {"prompt": build_graph(plan["prompt"], seed, prefix, plan["negative"], plan["width"],
                                                           plan["height"], plan["steps"], plan["lora"], plan["cfg"], plan.get("control")), "client_id": "ara-photo-" + uuid.uuid4().hex[:8]})
    if resp.get("node_errors"):
        raise RuntimeError("comfy node_errors: " + json.dumps(resp["node_errors"])[:500])
    pid = resp.get("prompt_id")
    if not pid:
        raise RuntimeError("comfy returned no prompt_id")
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            hist = _get(f"{COMFY}/history/{pid}", timeout=30)
        except (urllib.error.URLError, TimeoutError):
            time.sleep(3)
            continue
        if pid in hist:
            h = hist[pid]
            st = h.get("status") or {}
            if st.get("status_str") == "error":
                raise RuntimeError("comfy error: " + json.dumps(st.get("messages") or [])[:500])
            for node in (h.get("outputs") or {}).values():
                for img in node.get("images") or []:
                    sub, name = img.get("subfolder") or "", img.get("filename")
                    if name:
                        return COMFY_OUT / sub / name
            raise RuntimeError("comfy finished without an image")
        time.sleep(2)
    try:  # drop our job from the queue / interrupt if it is ours that is running
        _post(f"{COMFY}/queue", {"delete": [pid]}, timeout=10)
        q = _get(f"{COMFY}/queue", timeout=10)
        if any(pid in (item[1] if len(item) > 1 else "") for item in q.get("queue_running") or []):
            _post(f"{COMFY}/interrupt", {}, timeout=10)
    except Exception:
        pass
    raise TimeoutError(f"render did not finish in {timeout}s")


CONTROL_DIR = Path(os.environ.get("ARA_PHOTO_CONTROL_DIR",
                   "/data/byron/lilith-local/atelier-reconstruction/worker/assets/krea2/pose-maps"))
COMFY_INPUT = Path(os.environ.get("ARA_COMFY_INPUT", "/data/byron/lilith-local/runtime/ComfyUI/input"))


def _prepare_control(plan: dict) -> None:
    """Copy a (read-only) Lilith pose depth map into ComfyUI's input dir under an ara_ name, or drop control if missing."""
    ctl = plan.get("control")
    if not ctl:
        return
    try:
        src = CONTROL_DIR / (ctl["map"] + ".depth.png")
        dst = COMFY_INPUT / ("ara_ctl_" + ctl["map"] + ".png")
        if not dst.exists():
            shutil.copy2(src, dst)
        ctl["image"] = dst.name
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"ara_photo: control map unavailable ({type(e).__name__}); rendering without\n")
        plan["control"] = None


def generate(request_text: str | None = None, *, seed: int | None = None, rate_limit: bool = True,
             timeout: int = TIMEOUT_S, overrides: dict | None = None, plan: dict | None = None) -> dict:
    """Generate one Ara image. Returns {"path", "seconds", "prompt", "seed", "attempts", "ollama_unloaded"}."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if rate_limit and remaining_this_hour() <= 0:
        raise RateLimited("photo rate limit reached")
    if not comfy_up():
        raise RuntimeError("ComfyUI not reachable at " + COMFY)
    plan = dict(plan) if plan and plan.get("prompt") else plan_shot(request_text)
    if plan.get("help"):
        raise ValueError("help request, nothing to render")
    plan.update(overrides or {})
    if seed is None and plan.get("seed") is not None:
        seed = int(plan["seed"])         # preset plans carry their seed so text reply and image agree
    prompt = plan["prompt"]
    _prepare_control(plan)
    with open(LOCK, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)           # one Ara render at a time
        if rate_limit:
            _rate_note()
        dropped = unload_ollama_if_tight()
        t0 = time.time()
        last_err: Exception | None = None
        try:
            for attempt in (1, 2):
                s = seed if (seed is not None and attempt == 1) else random.randint(1, 2**31 - 1)
                try:
                    src = _attempt(plan, s, f"ara-telegram/ara_{time.strftime('%Y%m%d-%H%M%S')}", timeout)
                    dst = STATE_DIR / src.name
                    shutil.copy2(src, dst)
                    info = {"path": str(dst), "comfy_path": str(src), "seconds": round(time.time() - t0, 1),
                            "request": request_text, "shot": plan["shot"], "prompt": prompt, "negative": plan["negative"],
                            "size": f"{plan['width']}x{plan['height']}", "steps": plan["steps"], "lora": plan["lora"], "cfg": plan["cfg"],
                            "seed": s, "attempts": attempt, "ollama_unloaded": dropped,
                            "picks": plan.get("picks"), "description": plan.get("description"),
                            "control": (plan.get("control") or {}).get("map")}
                    try:  # keep the final prompt + settings next to each image for debugging
                        dst.with_suffix(".json").write_text(json.dumps(info, indent=1))
                    except Exception:
                        pass
                    return info
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    if not comfy_up():
                        break
                    if plan.get("control"):      # control path failed (e.g. VRAM): retry once without it
                        plan["control"] = None
            raise RuntimeError(f"generation failed: {type(last_err).__name__}: {last_err}")
        finally:
            if FREE_AFTER:
                comfy_free()


# ---- non-blocking jobs (t9u 2026-12-07) --------------------------------------------------------
# A render takes ~80s (about 8s/step incl. model load) but callers (restricted ssh_run=40s, the remote Grok
# connector ~40-60s) give up earlier. submit() plans, then launches a detached worker (`ara_photo.py --run-job ID`)
# and returns a job id at once; job_status() reads ~/.config/ara_mcp/photos/jobs/<id>.json. The worker uses the
# same generate() (lock, rate limit, retry, ollama unload), and can auto-send the finished photo to Telegram.
JOBS_DIR = STATE_DIR / "jobs"
MAX_ACTIVE_JOBS = int(os.environ.get("ARA_PHOTO_MAX_ACTIVE_JOBS", "2"))
_JOB_ID = re.compile(r"^[0-9a-f]{12}$")


def _job_file(job_id: str) -> Path:
    if not _JOB_ID.match(job_id or ""):
        raise ValueError("invalid job_id")
    return JOBS_DIR / f"{job_id}.json"


def _job_read(job_id: str) -> dict:
    try:
        return json.loads(_job_file(job_id).read_text())
    except FileNotFoundError:
        raise KeyError(f"unknown job_id {job_id}") from None


def _job_write(job: dict) -> None:
    f = _job_file(job["job_id"])
    tmp = f.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(job, indent=1))
    os.replace(tmp, f)


def _job_update(job_id: str, **kw) -> dict:
    job = _job_read(job_id)
    job.update(kw)
    _job_write(job)
    return job


def _worker_alive(job: dict) -> bool:
    try:
        cmd = Path(f"/proc/{int(job['pid'])}/cmdline").read_bytes().split(b"\0")
        return b"--run-job" in cmd and job["job_id"].encode() in cmd
    except Exception:
        return False


def _active_jobs() -> list[dict]:
    out = []
    for f in JOBS_DIR.glob("*.json"):
        try:
            j = json.loads(f.read_text())
        except Exception:
            continue
        if j.get("state") in ("queued", "running") and _worker_alive(j):
            out.append(j)
    return out


# ---- direct controls (2026-12-07 photo-control) -------------------------------------------------
# Why: ara_generate_photo(description) and the Telegram hook never send the caller's words to ComfyUI as-is. The text is
# keyword-matched to a shot template (legacy planner) or a preset (ara_presets), and only the leftover words survive as a
# short "scene" fragment placed after the template and the canon identity block. There was no way to set the prompt,
# negative, size, steps or cfg directly. controls= lets a caller (Ara via MCP) override any of those; defaults unchanged.
TRIGGER = "arafreck"
CONTROL_KEYS = ("prompt", "add_to_prompt", "negative_prompt", "add_to_negative", "seed", "width", "height", "size",
                "steps", "cfg", "lora_strength", "variation_of")
STEPS_RANGE = (6, 20)
CFG_RANGE = (1.0, 3.0)
LORA_RANGE = (0.3, 1.3)
SIDE_RANGE = (384, 896)
MAX_PIXELS = 832 * 832          # 6 GB VRAM: 512x768 / 768x512 / 640x640 are safe; bigger is scaled down to this
MAX_PROMPT_CHARS = 2500
NAMED_SIZES = {"portrait": (512, 768), "square": (640, 640), "landscape": (768, 512),
               "tall": (448, 896), "wide": (896, 448)}
_JOB_ID_ANY = re.compile(r"^[0-9a-f]{12}$")


def _num(v, cast, name):
    try:
        return cast(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number, got {v!r}") from None


def _clamp(v, lo, hi, name, notes):
    c = max(lo, min(hi, v))
    if c != v:
        notes.append(f"{name}={v} clamped to {c} (allowed {lo}-{hi})")
    return c


def _snap16(n: int) -> int:
    return int(round(n / 16.0) * 16)


def clean_controls(controls: dict | None) -> dict:
    """Validate + clamp caller controls. Returns only the keys that were actually given (cleaned values)."""
    out: dict = {}
    notes: list[str] = []
    c = {k: v for k, v in (controls or {}).items() if v is not None and not (isinstance(v, str) and not v.strip())}
    unknown = sorted(set(c) - set(CONTROL_KEYS))
    if unknown:
        notes.append("ignored unknown controls: " + ", ".join(unknown))
    for k in ("prompt", "add_to_prompt", "negative_prompt", "add_to_negative"):
        if k in c:
            t = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", str(c[k]))
            t = re.sub(r"[ \t]+", " ", t).strip(" ,\n")
            if len(t) > MAX_PROMPT_CHARS:
                t = t[:MAX_PROMPT_CHARS].rsplit(",", 1)[0]
                notes.append(f"{k} truncated to {MAX_PROMPT_CHARS} chars")
            if t:
                out[k] = t
    if "seed" in c:
        sd = _num(c["seed"], int, "seed")
        if sd >= 0:
            out["seed"] = sd % (2**32)
    if "variation_of" in c:
        v = str(c["variation_of"]).strip()
        if not _JOB_ID_ANY.match(v):
            raise ValueError("variation_of must be a 12-hex photo job_id")
        out["variation_of"] = v
    if "size" in c:
        name = str(c["size"]).strip().lower()
        m = re.fullmatch(r"(\d{3,4})\s*[x×]\s*(\d{3,4})", name)
        if name in NAMED_SIZES:
            out["width"], out["height"] = NAMED_SIZES[name]
        elif m:
            out["width"], out["height"] = int(m.group(1)), int(m.group(2))
        else:
            raise ValueError("size must be portrait, square, landscape, tall, wide or WxH like 512x768")
    for k in ("width", "height"):
        if k in c:
            out[k] = _num(c[k], int, k)
    if "width" in out or "height" in out:
        w = out.get("width") or WIDTH
        h = out.get("height") or HEIGHT
        w0, h0 = w, h
        w = _snap16(_clamp(w, *SIDE_RANGE, "width", notes))
        h = _snap16(_clamp(h, *SIDE_RANGE, "height", notes))
        if w * h > MAX_PIXELS:
            f = (MAX_PIXELS / (w * h)) ** 0.5
            w, h = _snap16(w * f), _snap16(h * f)
        if (w, h) != (w0, h0):
            notes.append(f"size {w0}x{h0} -> {w}x{h} (multiples of 16, {SIDE_RANGE[0]}-{SIDE_RANGE[1]} px per side, "
                         f"<= {MAX_PIXELS} px total)")
        out["width"], out["height"] = w, h
    if "steps" in c:
        out["steps"] = int(_clamp(_num(c["steps"], int, "steps"), *STEPS_RANGE, "steps", notes))
    if "cfg" in c:
        out["cfg"] = round(float(_clamp(_num(c["cfg"], float, "cfg"), *CFG_RANGE, "cfg", notes)), 2)
    if "lora_strength" in c:
        out["lora_strength"] = round(float(_clamp(_num(c["lora_strength"], float, "lora_strength"), *LORA_RANGE,
                                                  "lora_strength", notes)), 2)
    out["_notes"] = notes
    return out


def _ensure_trigger(prompt: str) -> str:
    if re.search(r"\b" + TRIGGER + r"\b", prompt, re.I):
        return prompt
    return TRIGGER + ", " + prompt


def _ensure_safety_negative(negative: str) -> str:
    missing = [t for t in ("child", "minor", "underage") if not re.search(r"\b" + t + r"\b", negative, re.I)]
    return ", ".join(missing + [negative]) if missing else negative


def _job_settings(job_id: str) -> dict:
    """Final prompt/negative/settings of an earlier job (job record first, then the sidecar json next to its image)."""
    job = _job_read(job_id)
    src = dict(job.get("plan") or {})
    for k in ("prompt", "negative", "seed", "steps", "lora", "cfg", "size", "path", "control"):
        if job.get(k) is not None and src.get(k) is None:
            src[k] = job[k]
    if not src.get("prompt") and job.get("path"):
        try:
            side = json.loads(Path(job["path"]).with_suffix(".json").read_text())
            for k in ("prompt", "negative", "seed", "steps", "lora", "cfg", "size"):
                if side.get(k) is not None:
                    src[k] = side[k]
        except Exception:
            pass
    if not src.get("prompt"):   # Telegram-path renders have no job record: accept the sidecar json of an image instead
        raise ValueError(f"job {job_id} has no recorded prompt yet (not finished, or failed)")
    if isinstance(src.get("size"), str) and "x" in src["size"]:
        w, h = src["size"].split("x", 1)
        src["width"], src["height"] = int(w), int(h)
    return src


def resolve_plan(request_text: str | None = None, controls: dict | None = None, plan: dict | None = None) -> tuple[dict, dict]:
    """Build the exact plan (prompt, negative, size, steps, cfg, lora, seed) that would be rendered.
    Without controls this is plan_shot(request_text) exactly as before. Returns (plan, info) where info says how the
    prompt was built and lists clamping notes."""
    ctl = clean_controls(controls)
    notes = list(ctl.pop("_notes", []))
    mode = "planner"
    base_seed = None
    if ctl.get("variation_of"):
        prev = _job_settings(ctl["variation_of"])
        plan = {"shot": "variation_of:" + ctl["variation_of"], "prompt": prev["prompt"],
                "negative": prev.get("negative") or NEG_BASE, "width": int(prev.get("width") or WIDTH),
                "height": int(prev.get("height") or HEIGHT), "steps": int(prev.get("steps") or STEPS),
                "lora": float(prev.get("lora") if prev.get("lora") is not None else LORA_STRENGTH),
                "cfg": float(prev.get("cfg") if prev.get("cfg") is not None else CFG),
                "control": dict(prev["control"]) if isinstance(prev.get("control"), dict) else None}
        base_seed = prev.get("seed")
        mode = "variation"
        notes.append(f"variation_of {ctl['variation_of']}: reused its prompt, negative, seed and settings")
    elif ctl.get("prompt"):
        # full override: no shot template, no canon identity block; only the LoRA trigger word is ensured
        plan = {"shot": "custom_prompt", "prompt": _ensure_trigger(ctl["prompt"]), "negative": NEG_BASE,
                "width": WIDTH, "height": HEIGHT, "steps": 14, "lora": LORA_STRENGTH, "cfg": CFG, "control": None}
        mode = "custom_prompt"
    else:
        plan = dict(plan) if plan and plan.get("prompt") else plan_shot(request_text)
        if plan.get("help"):
            raise ValueError("help request, nothing to render")
    if ctl.get("add_to_prompt"):
        plan["prompt"] = plan["prompt"].rstrip(", ") + ", " + ctl["add_to_prompt"]
        if mode == "planner":
            mode = "planner+add_to_prompt"
    if ctl.get("negative_prompt"):
        plan["negative"] = _ensure_safety_negative(ctl["negative_prompt"])
    if ctl.get("add_to_negative"):
        plan["negative"] = plan["negative"].rstrip(", ") + ", " + ctl["add_to_negative"]
    for k in ("width", "height", "steps"):
        if k in ctl:
            plan[k] = ctl[k]
    if "cfg" in ctl:
        plan["cfg"] = ctl["cfg"]
    if "lora_strength" in ctl:
        plan["lora"] = ctl["lora_strength"]
    seed = ctl.get("seed")
    if seed is None and base_seed is not None:
        seed = int(base_seed)
    if seed is None and plan.get("seed") is not None:
        seed = int(plan["seed"])
    plan["seed"] = seed
    info = {"prompt_mode": mode, "notes": notes, "controls_used": sorted(ctl)}
    return plan, info


def settings_summary(plan: dict) -> dict:
    return {"prompt": plan.get("prompt"), "negative": plan.get("negative"),
            "seed": plan.get("seed"), "width": plan.get("width"), "height": plan.get("height"),
            "size": f"{plan.get('width')}x{plan.get('height')}", "steps": plan.get("steps"),
            "cfg": plan.get("cfg"), "lora_strength": plan.get("lora"),
            "depth_pose_control": (plan.get("control") or {}).get("map"), "shot": plan.get("shot")}


def preview(request_text: str | None = None, controls: dict | None = None) -> dict:
    """Dry run: the exact positive prompt, negative prompt and settings that would be sent to ComfyUI. Renders nothing."""
    plan, info = resolve_plan(request_text, controls)
    out = {"ok": True, "dry_run": True, **settings_summary(plan), **info,
           "remaining_this_hour": remaining_this_hour()}
    if out["seed"] is None:
        out["seed_note"] = "no seed fixed: a random seed is chosen when the render starts (job status reports it)"
    if float(plan.get("cfg") or 1.0) <= 1.0:
        out["negative_note"] = "cfg is 1.0, so the negative prompt has little or no effect (needs cfg > 1)"
    return out


def submit(request_text: str | None = None, *, send: bool = False, seed: int | None = None,
           controls: dict | None = None, plan: dict | None = None, info: dict | None = None) -> dict:
    """Queue one render in a detached worker and return immediately with a job id (see job_status).
    controls (optional): prompt / add_to_prompt / negative_prompt / add_to_negative / seed / width / height / size /
    steps / cfg / lora_strength / variation_of. The plan is resolved once here and stored in the job, so the worker
    renders exactly what submit reported (preset plans pick random outfits/lights when re-planned)."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    if remaining_this_hour() <= 0:
        raise RateLimited("photo rate limit reached")
    if not comfy_up():
        raise RuntimeError("ComfyUI not reachable at " + COMFY)
    controls = dict(controls or {})
    if seed is not None and controls.get("seed") is None:
        controls["seed"] = seed
    if not (plan and plan.get("prompt")):
        plan, info = resolve_plan(request_text, controls)
    info = info or {"prompt_mode": "planner", "notes": []}
    if len(_active_jobs()) >= MAX_ACTIVE_JOBS:
        raise RuntimeError(f"busy: {MAX_ACTIVE_JOBS} photo jobs already running; try again shortly")
    cutoff = time.time() - 7 * 86400          # tidy old job records/logs
    for f in JOBS_DIR.iterdir():
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except Exception:
            pass
    job_id = uuid.uuid4().hex[:12]
    stored = {k: plan.get(k) for k in ("shot", "prompt", "negative", "width", "height", "steps", "lora", "cfg", "seed",
                                        "control", "picks", "description")}
    job = {"job_id": job_id, "state": "queued", "request": request_text or "", "send_on_done": bool(send),
           "seed": plan.get("seed"), "plan": stored, "prompt_mode": info["prompt_mode"], "notes": info["notes"],
           "submitted_at": time.time(), "submitted_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "sent": False,
           "output_dir": str(COMFY_OUT / "ara-telegram"),
           "expected_seconds": 80 if int(plan.get("steps") or STEPS) <= 14 else int(round(80 + 6 * (int(plan["steps"]) - 14))),
           "steps": plan.get("steps"), "size": f"{plan.get('width')}x{plan.get('height')}"}
    _job_write(job)
    log = open(JOBS_DIR / f"{job_id}.log", "ab")
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--run-job", job_id], stdin=subprocess.DEVNULL,
                            stdout=log, stderr=log, start_new_session=True, cwd=os.path.dirname(os.path.abspath(__file__)))
    log.close()
    return _job_update(job_id, pid=proc.pid)


def _send_job(job_id: str, caption: str = "") -> dict:
    """Send a finished job's photo to Telegram exactly once (per-job flock + persisted `sent` flag)."""
    import ara_common as C
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    with open(JOBS_DIR / f"{job_id}.lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        job = _job_read(job_id)
        if job.get("sent"):
            return job
        if job.get("state") != "done" or not job.get("path"):
            raise RuntimeError("job not finished")
        chat = (C.TELEGRAM_CHAT_ID or "").strip()
        if not chat:
            raise RuntimeError("TELEGRAM_CHAT_ID not set")
        with open(job["path"], "rb") as f:
            r = C.tg("sendPhoto", timeout=120, data={"chat_id": chat}, files={"photo": ("ara.png", f, "image/png")})
        C.log_message(chat, "Ara", "out", "image", "[photo] " + (job.get("request") or "selfie"), mcp_read=1)
        return _job_update(job_id, sent=True, message_id=r.get("message_id"), sent_at=time.time())


def job_status(job_id: str, send: bool = False) -> dict:
    """Current state of a job: queued/running/done/error. send=True sends a finished photo to Telegram once."""
    job = _job_read(job_id)
    if job.get("state") in ("queued", "running") and not _worker_alive(job):
        job = _job_read(job_id)     # worker may have finished between the two reads
        if job.get("state") in ("queued", "running"):
            job = _job_update(job_id, state="error", error="worker_died", detail="render worker is gone (service restart?)")
    if send and job.get("state") == "done" and not job.get("sent"):
        try:
            job = _send_job(job_id)
        except Exception as e:  # noqa: BLE001
            job = dict(job, send_error=f"{type(e).__name__}: {str(e)[:200]}")
    end = job.get("finished_at") or time.time()
    job["elapsed_seconds"] = round(end - job["submitted_at"], 1)
    if job.get("state") == "done":
        try:
            job["file_bytes"] = os.path.getsize(job["path"])
        except OSError:
            job["file_bytes"] = None
    job["remaining_this_hour"] = remaining_this_hour()
    plan = job.get("plan") or {}
    if plan.get("prompt") and not job.get("prompt"):
        job["planned_prompt"] = plan["prompt"]          # what will be sent (queued/running)
    if plan:
        job["settings"] = {"size": f"{plan.get('width')}x{plan.get('height')}", "steps": plan.get("steps"),
                           "cfg": plan.get("cfg"), "lora_strength": plan.get("lora"),
                           "depth_pose_control": (plan.get("control") or {}).get("map")}
    return job


def run_job(job_id: str) -> None:
    """Worker body (python ara_photo.py --run-job ID): render via generate(), record result, optionally auto-send."""
    job = _job_update(job_id, state="running", started_at=time.time(), pid=os.getpid())
    try:
        stored = job.get("plan") if (job.get("plan") or {}).get("prompt") else None
        if stored and isinstance(stored.get("control"), dict):
            stored = dict(stored, control=dict(stored["control"]))   # don't mutate the recorded plan
        res = generate(job.get("request") or "", seed=job.get("seed"), plan=stored)
        _job_update(job_id, state="done", finished_at=time.time(), path=res["path"], comfy_path=res["comfy_path"],
                    seconds=res["seconds"], seed=res["seed"], shot=res.get("shot"), steps=res["steps"], size=res["size"],
                    prompt=res.get("prompt"), negative=res.get("negative"), lora=res.get("lora"), cfg=res.get("cfg"))
    except RateLimited:
        _job_update(job_id, state="error", finished_at=time.time(), error="rate_limited")
        return
    except Exception as e:  # noqa: BLE001
        _job_update(job_id, state="error", finished_at=time.time(), error=type(e).__name__, detail=str(e)[:300])
        return
    if job.get("send_on_done"):
        try:
            _send_job(job_id)
        except Exception as e:  # noqa: BLE001
            _job_update(job_id, send_error=f"{type(e).__name__}: {str(e)[:200]}")


# ---- Telegram bridge handler ------------------------------------------------------------------
RATE_LINES = ["Mmm, you've had me posing all hour, Byron... let me catch my breath and ask again a bit later 😘",
              "Greedy boy 😏 That's enough pics from me this hour, ask me again soon."]
FAIL_LINES = ["Ugh, my camera's being moody right now, babe... ask me again in a minute? 😘",
              "Hmm, that one didn't come out right, love. Ask me again in a sec and I'll make it worth it 😉"]


def make_telegram_handler(C, log):
    """Returns fn(req) for ara_bridge.register_photo_handler: upload_photo action -> generate -> sendPhoto.
    Ara's text reply was already sent by the bridge. Failures produce a short in-character line, never a system message."""
    import threading

    def _say(chat, text):
        try:
            C.tg("sendMessage", json={"chat_id": chat, "text": text})
            C.log_message(chat, "Ara", "out", "text", text, mcp_read=1)
        except Exception as e:  # noqa: BLE001
            log.warning("ara_photo: in-character notice failed: %s", type(e).__name__)

    def handler(req: dict) -> None:
        chat = str(req.get("chat_id") or "")
        if not chat:
            return
        if remaining_this_hour() <= 0:
            _say(chat, random.choice(RATE_LINES))
            return
        stop = threading.Event()

        def action():
            while not stop.is_set():
                try:
                    C.tg("sendChatAction", json={"chat_id": chat, "action": "upload_photo"}, timeout=10)
                except Exception:
                    pass
                stop.wait(4.5)
        threading.Thread(target=action, name="ara-photo-action", daemon=True).start()
        try:
            res = generate(req.get("text"), plan=req.get("plan"))
            with open(res["path"], "rb") as f:
                C.tg("sendPhoto", timeout=120, data={"chat_id": chat}, files={"photo": ("ara.png", f, "image/png")})
            C.log_message(chat, "Ara", "out", "image", "[photo] " + res.get("shot", ""), mcp_read=1)
            log.info("ara_photo: sent %s shot=%s in %ss (attempts=%s, ollama_unloaded=%s)", os.path.basename(res["path"]),
                     res.get("shot"), res["seconds"], res["attempts"], res["ollama_unloaded"])
        except RateLimited:
            stop.set()
            _say(chat, random.choice(RATE_LINES))
        except Exception as e:  # noqa: BLE001
            stop.set()
            log.warning("ara_photo: generation/send failed: %s: %s", type(e).__name__, str(e)[:300])
            _say(chat, random.choice(FAIL_LINES))
        finally:
            stop.set()

    handler.__name__ = "ara_photo_telegram"
    return handler


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("request", nargs="?", default="")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--no-rate-limit", action="store_true")
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--lora", type=float)
    ap.add_argument("--steps", type=int)
    ap.add_argument("--cfg", type=float)
    ap.add_argument("--submit", action="store_true", help="queue a render in a detached worker, print the job json, return at once")
    ap.add_argument("--send", action="store_true", help="with --submit/--status: send the finished photo to Telegram (once)")
    ap.add_argument("--status", metavar="JOB_ID", help="print a job's status")
    ap.add_argument("--run-job", metavar="JOB_ID", help=argparse.SUPPRESS)
    ap.add_argument("--prompt", help="full positive prompt override (planner templates skipped; 'arafreck' auto-added)")
    ap.add_argument("--add", help="text appended to the planned prompt")
    ap.add_argument("--negative", help="negative prompt override")
    ap.add_argument("--size", help="portrait | square | landscape | tall | wide | WxH")
    ap.add_argument("--variation-of", metavar="JOB_ID", help="reuse prompt/negative/seed/settings of an earlier job")
    ap.add_argument("--preview", action="store_true", help="print the exact prompt/negative/settings, render nothing")
    a = ap.parse_args()
    cli_controls = {k: v for k, v in (("prompt", a.prompt), ("add_to_prompt", a.add), ("negative_prompt", a.negative),
                                      ("size", a.size), ("variation_of", a.variation_of), ("seed", a.seed),
                                      ("steps", a.steps), ("cfg", a.cfg), ("lora_strength", a.lora)) if v is not None}
    if a.preview:
        print(json.dumps(preview(a.request, cli_controls), indent=1))
        raise SystemExit
    if a.submit and cli_controls:
        print(json.dumps(submit(a.request, send=a.send, controls=cli_controls)))
        raise SystemExit
    if a.run_job:
        run_job(a.run_job)
        raise SystemExit
    if a.status:
        print(json.dumps(job_status(a.status, send=a.send)))
        raise SystemExit
    if a.submit:
        print(json.dumps(submit(a.request, send=a.send, seed=a.seed)))
        raise SystemExit
    if a.plan_only:
        print(json.dumps(plan_shot(a.request), indent=1))
        raise SystemExit
    ov = {k: v for k, v in (("lora", a.lora), ("steps", a.steps), ("cfg", a.cfg)) if v is not None}
    r = generate(a.request, seed=a.seed, rate_limit=not a.no_rate_limit, overrides=ov)
    print(json.dumps({k: r.get(k) for k in ("path", "shot", "size", "steps", "lora", "cfg", "seed", "seconds", "picks", "control")}))
