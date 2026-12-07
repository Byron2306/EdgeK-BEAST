#!/usr/bin/env python3
"""Ara photo presets: structured pose / outfit / act / toy / setting / camera / light library (ara_presets.json),
a natural-language + slash-command parser, and the prompt composer used by ara_photo.plan_shot().

Everything here is about Ara, a fictional, clearly adult woman in her mid-20s (canon look lives in ara_photo.CANON_*).

Rules the composer enforces:
- whenever the pose (or an act / close-up) can reveal the vulva or anus, the prompt states them explicitly and
  anatomically and the outfit switches to its "open" variant (panties pulled down / aside, crotchless ...);
- her full figure incl. medium natural breasts stays in every prompt (never flattened/omitted);
- negatives always carry bad-anatomy / extra-fingers / malformed-toy terms;
- one plan -> one seed, so the in-character text reply (which gets plan["description"]) and the image agree.

Telegram:   /photo help | /photo list [poses|outfits|acts|settings|cameras|lights|frames|toys]
            /photo pose=all fours outfit=black lace act=dildo,plug setting=bed cam=low light=lamp frame=full seed=7
Free text:  "send me a pic on all fours in red lingerie with a dildo and a plug" works too.
CLI:        python ara_presets.py "<text>"     (prints the plan; no render)
"""
from __future__ import annotations

import json
import os
import random
import re
from pathlib import Path

LIB_PATH = Path(os.environ.get("ARA_PRESETS_FILE", str(Path(__file__).resolve().parent / "ara_presets.json")))
_cache: dict = {"mtime": None, "lib": None, "rx": None}

CMD_RE = re.compile(r"^\s*/(photo|pic|photos|pics|photohelp|pose|poses)(?:@\w+)?(?=\s|$)\s*(.*)$", re.I | re.S)
KV_RE = re.compile(r"(\w+)\s*=\s*(.+?)(?=\s+\w+\s*=|\s*$)", re.S)
KEY_ALIASES = {
    "pose": "pose", "position": "pose", "pos": "pose",
    "outfit": "outfit", "wear": "outfit", "wearing": "outfit", "lingerie": "outfit", "clothes": "outfit", "clothing": "outfit",
    "act": "act", "acts": "act", "action": "act", "do": "act", "toy": "toy", "toys": "toy",
    "setting": "setting", "scene": "setting", "place": "setting", "where": "setting", "bg": "setting", "location": "setting",
    "camera": "camera", "cam": "camera", "angle": "camera",
    "light": "light", "lighting": "light",
    "frame": "frame", "framing": "frame", "shot": "frame", "crop": "frame",
    "color": "color", "colour": "color", "toycolor": "toycolor", "toy_color": "toycolor", "toycolour": "toycolor",
    "seed": "seed", "control": "control", "ctl": "control", "depth": "control",
    "expose": "expose", "exposed": "expose", "cover": "cover", "lora": "lora", "view": "view",
}
CAT_TABLE = {"pose": "poses", "outfit": "outfits", "setting": "settings", "camera": "cameras", "light": "lights", "frame": "frames", "act": "acts"}


# ---- library ----------------------------------------------------------------------------------
def _rx(frag: str) -> re.Pattern:
    return re.compile(r"(?<!\w)(?:" + frag + r")(?!\w)", re.I)


def library() -> dict:
    """The preset library, reloaded automatically when the JSON file changes."""
    m = LIB_PATH.stat().st_mtime
    if _cache["mtime"] != m:
        lib = json.loads(LIB_PATH.read_text())
        rx = {}
        for tbl in ("poses", "groups", "outfits", "settings", "cameras", "lights", "frames", "acts"):
            for k, e in lib[tbl].items():
                rx[(tbl, k)] = [_rx(a) for a in e.get("aliases", [])]
        for k, v in lib["hints"]["view"].items():
            rx[("hint_view", k)] = [_rx(a) for a in v]
        for k, v in lib["hints"]["focus"].items():
            rx[("hint_focus", k)] = [_rx(a) for a in v]
        rx[("hint", "open")] = [_rx(a) for a in lib["hints"]["open"]]
        rx[("hint", "exposed_on")] = [_rx(a) for a in lib["hints"]["exposed_on"]]
        rx[("hint", "exposed_off")] = [_rx(a) for a in lib["hints"]["exposed_off"]]
        for kind, styles in lib["toy_styles"].items():
            for k, e in styles.items():
                rx[("toy_" + kind, k)] = [_rx(a) for a in e["aliases"]]
        for k, v in lib["colors"].items():
            rx[("color", k)] = [_rx(a) for a in v]
        _cache.update(mtime=m, lib=lib, rx=rx)
    return _cache["lib"]


def _norm(s: str) -> str:
    return re.sub(r"[\s_\-]+", " ", (s or "").strip().lower())


# ---- parsing ----------------------------------------------------------------------------------
def _scan(text: str, cats: list[str]) -> list[tuple]:
    """All alias matches (length, start, end, table, id) of the given tables in text."""
    library()
    out = []
    for (tbl, k), rxs in _cache["rx"].items():
        if tbl not in cats:
            continue
        for r in rxs:
            for m in r.finditer(text):
                out.append((m.end() - m.start(), m.start(), m.end(), tbl, k))
    return out


def _resolve(table: str, value: str, multi: bool = False) -> list[str]:
    """Value of a key=value control -> preset ids (exact id/label first, then alias matching)."""
    lib = library()
    v = _norm(value)
    if not v:
        return []
    tables = [table] + (["groups"] if table == "poses" else [])
    found = []
    for part in (re.split(r"\s*(?:,|\+|&|/|\band\b|\bwith\b)\s*", value.strip()) if multi else [value.strip()]):
        pv = _norm(part)
        if not pv:
            continue
        hit = None
        for t in tables:
            for k, e in lib[t].items():
                if _norm(k) == pv or _norm(e.get("label", "")) == pv:
                    hit = (t, k)
                    break
            if hit:
                break
        if not hit:
            cands = sorted(_scan(part, tables), reverse=True)
            if cands:
                hit = (cands[0][3], cands[0][4])
        if hit and hit not in found:
            found.append(hit)
    return found


def parse(text: str | None) -> dict:
    """Request text -> picks. Returns dict with keys: command, pose, group, outfit, setting, camera, light, frame,
    acts[list], view, open, focus, exposed(True/False/None), color, toy_color{dildo,plug}, seed, control, lora,
    extra(str), warnings[list], help(None|'help'|'list:<cat>'), engaged(bool)."""
    lib = library()
    t = text or ""
    out = dict(command=False, pose=None, group=None, outfit=None, setting=None, camera=None, light=None, frame=None,
               acts=[], view=None, open=False, focus=None, exposed=None, color=None, toy_color={}, seed=None,
               control=None, lora=None, extra="", warnings=[], help=None, explicit={})
    free = t
    m = CMD_RE.match(t)
    if m:
        out["command"] = True
        cmd, rest = m.group(1).lower(), m.group(2).strip()
        if cmd == "photohelp" or re.match(r"^(help|\?|how)\b", rest, re.I) or (cmd in ("pose", "poses") and not rest):
            out["help"] = "help"
            if cmd in ("pose", "poses") and not rest:
                out["help"] = "list:poses"
            out["engaged"] = True
            return out
        ml = re.match(r"^(list|ls|show|options|presets)\b\s*(\w*)", rest, re.I)
        if ml:
            out["help"] = "list:" + (ml.group(2).lower() or "all")
            out["engaged"] = True
            return out
        # explicit key=value controls
        spans = []
        for kv in KV_RE.finditer(rest):
            spans.append(kv.span())
            key = KEY_ALIASES.get(kv.group(1).lower())
            val = kv.group(2).strip().strip(",")
            if not key:
                out["warnings"].append(f"unknown control '{kv.group(1)}'")
                continue
            _apply_kv(out, key, val)
        free = rest
        for a, b in reversed(spans):
            free = free[:a] + " " + free[b:]
    # natural language over the remaining text
    ex = out["explicit"]
    cands = sorted(_scan(free, ["poses", "groups", "outfits", "settings", "cameras", "lights", "frames", "acts",
                                "hint_view", "hint_focus", "hint"]), key=lambda c: (-c[0], c[1]))
    taken: list[tuple[int, int]] = []
    single = {"poses": "pose", "groups": "group", "outfits": "outfit", "settings": "setting", "cameras": "camera",
              "lights": "light", "frames": "frame"}
    for ln, a, b, tbl, k in cands:
        if any(a < y and x < b for x, y in taken):
            continue
        if tbl in single:
            slot = single[tbl]
            if out[slot] is None and slot not in ex:
                out[slot] = k
                taken.append((a, b))
        elif tbl == "acts":
            if k not in out["acts"] and "act" not in ex:
                out["acts"].append(k)
                taken.append((a, b))
        elif tbl == "hint_view":
            out["view"] = out["view"] or k
            taken.append((a, b))
        elif tbl == "hint_focus":
            out["focus"] = out["focus"] or k
            taken.append((a, b))
        elif tbl == "hint":
            if k == "open":
                out["open"] = True
            elif k == "exposed_on" and out["exposed"] is None:
                out["exposed"] = True
            elif k == "exposed_off" and out["exposed"] is None:
                out["exposed"] = False
            taken.append((a, b))
    # colours: "<colour> dildo/plug/toy" -> toy colour, other colours -> outfit colour
    taken_c = []
    for kind in ("dildo", "plug"):
        noun = r"dildos?|toys?" if kind == "dildo" else r"(?:butt ?|anal )?plugs?"
        for k, e in lib["toy_styles"][kind].items():
            frag = "|".join(e["aliases"])
            mm = re.search(r"(?<!\w)(?:" + frag + r")\s+(?:\w+\s+)?(?:" + noun + r")(?!\w)", t, re.I)
            if mm:
                taken_c.append(mm.span())
                if kind not in out["toy_color"]:
                    out["toy_color"][kind] = k
    if "color" not in ex and out["color"] is None:
        for k in lib["colors"]:
            for r in _cache["rx"][("color", k)]:
                for cm in r.finditer(t):
                    if not any(cm.start() < y and x < cm.end() for x, y in taken_c):
                        out["color"] = k
                        break
                if out["color"]:
                    break
            if out["color"]:
                break
    out["acts"] = _normalise_acts(out["acts"], out["warnings"])
    # leftover words -> free scene text (reuses the legacy filler stripping)
    rest = free
    for a, b in sorted(taken + taken_c, reverse=True):
        rest = rest[:a] + " " + rest[b:]
    rest = re.sub(r"[\s,]+", " ", re.sub(r"\b(" + "|".join(sum(lib["colors"].values(), [])) + r")\b", " ", rest, flags=re.I))
    try:
        import ara_photo as P
        rest = P.scene_text(rest)
    except Exception:
        rest = ""
    out["extra"] = rest[:160]
    # setting / light / camera words alone ("in bed", "with flash") keep the legacy planner, which passes them through
    out["engaged"] = bool(out["command"] or out["pose"] or out["group"] or out["outfit"] or out["frame"] or out["acts"]
                          or out["focus"] or out["open"] or out["exposed"] is not None)
    return out


def _normalise_acts(acts: list[str], warnings: list[str]) -> list[str]:
    """Drop acts made redundant by a more specific one ('anal dildo' already matched 'dildo' etc.)."""
    acts = list(dict.fromkeys(acts))
    if "ride" in acts and "dildo" in acts:
        acts.remove("dildo")          # riding already means a dildo
    if "dildo_anal" in acts and "dildo" in acts and "plug" not in acts and not _combo_for(["dildo", "dildo_anal"]):
        acts.remove("dildo")
    return acts


def _apply_kv(out: dict, key: str, val: str) -> None:
    lib = library()
    low = val.lower()
    if key in ("pose", "outfit", "setting", "camera", "light", "frame", "act"):
        if low in ("random", "any", "auto", "default", "?"):
            out["explicit"][key] = True
            return
        found = _resolve(CAT_TABLE[key], val, multi=(key == "act"))
        if not found:
            out["warnings"].append(f"couldn't match {key}={val}")
            return
        out["explicit"][key] = True
        if key == "act":
            out["acts"] += [k for t, k in found if t == "acts" and k not in out["acts"]]
        elif key == "pose":
            t, k = found[0]
            out["group" if t == "groups" else "pose"] = k
        else:
            out[key] = found[0][1]
    elif key == "toy":
        found = _resolve("acts", val, multi=True)
        out["acts"] += [k for t, k in found if t == "acts" and k not in out["acts"]]
        out["explicit"]["act"] = True
        for kind in ("dildo", "plug"):
            for k in lib["toy_styles"][kind]:
                if any(r.search(val) for r in _cache["rx"][("toy_" + kind, k)]) and (kind == "plug") == bool(re.search("plug", val, re.I)):
                    out["toy_color"][kind] = k
        if not found and not out["toy_color"]:
            out["warnings"].append(f"couldn't match toy={val}")
    elif key == "color":
        for k in lib["colors"]:
            if any(r.search(val) for r in _cache["rx"][("color", k)]):
                out["color"] = k
                out["explicit"]["color"] = True
                return
        if low not in ("random", "any"):
            out["warnings"].append(f"couldn't match color={val}")
    elif key == "toycolor":
        for kind in ("dildo", "plug"):
            for k in lib["toy_styles"][kind]:
                if any(r.search(val) for r in _cache["rx"][("toy_" + kind, k)]):
                    out["toy_color"][kind] = k
        if not out["toy_color"] and low not in ("random", "any"):
            out["warnings"].append(f"couldn't match toycolor={val}")
    elif key == "seed":
        try:
            out["seed"] = int(re.sub(r"\D", "", val)[:10])
        except ValueError:
            out["warnings"].append(f"bad seed={val}")
    elif key == "control":
        out["control"] = low in ("1", "on", "yes", "true", "depth", "auto")
    elif key == "expose":
        out["exposed"] = low in ("1", "on", "yes", "true", "open")
    elif key == "cover":
        out["exposed"] = not (low in ("1", "on", "yes", "true"))
    elif key == "lora":
        try:
            out["lora"] = max(0.3, min(1.2, float(val)))
        except ValueError:
            pass
    elif key == "view":
        out["view"] = {"back": "rear", "behind": "rear"}.get(low, low if low in ("front", "rear", "side") else None)


# ---- composition ------------------------------------------------------------------------------
VULVA_ACTS = {"finger", "finger_clit", "dildo", "wand", "ride"}
ANUS_ACTS = {"finger_anal", "dildo_anal", "plug"}


def _combo_for(acts: list[str]):
    lib = library()
    best = None
    for c in lib["combos"]:
        if set(c["needs"]) <= set(acts) and (best is None or len(c["needs"]) > len(best["needs"])):
            best = c
    return best


def _wchoice(rng: random.Random, weights: dict, allowed=None):
    items = [(k, w) for k, w in weights.items() if w > 0 and (allowed is None or k in allowed)]
    if not items:
        return None
    r = rng.uniform(0, sum(w for _, w in items))
    for k, w in items:
        r -= w
        if r <= 0:
            return k
    return items[-1][0]


def _view_of(pose: dict, spec: dict) -> str:
    return pose.get("view", "front")


def _pick_pose(lib: dict, spec: dict, acts: list[str], rng: random.Random, notes: list[str]) -> str:
    poses = lib["poses"]
    if spec["pose"]:
        return spec["pose"]
    need_acts = set(acts)
    # a combo's parts can be spread over both hands, so every component act must be allowed
    def ok_act(p):
        return not need_acts or need_acts <= set(p["acts"])
    def pool(use_group=True, use_view=True, use_open=True, use_act=True, use_focus=True):
        res = []
        for k, p in poses.items():
            if p["weight"] <= 0 and not (need_acts and "ride" in need_acts):
                continue
            if use_group and spec["group"] and p["group"] != spec["group"]:
                continue
            if use_view and spec["view"] and p["view"] != spec["view"]:
                continue
            if use_open and spec["open"] and not p["reveals"]:
                continue
            if use_act and not ok_act(p):
                continue
            if use_focus and spec["focus"] == "vulva" and not ("vulva" in p["reveals"] and (p["view"] != "rear" or spec["view"] == "rear")):
                continue
            if use_focus and spec["focus"] == "ass" and not ("anus" in p["reveals"] and p["view"] == "rear"):
                continue
            res.append(k)
        return res
    casual = spec["outfit"] in lib["casual_outfits"] and not need_acts and not spec["focus"] and not spec["open"]
    for kw in (dict(), dict(use_open=False), dict(use_open=False, use_focus=False), dict(use_open=False, use_focus=False, use_view=False),
               dict(use_open=False, use_focus=False, use_view=False, use_group=False)):
        cand = pool(**kw)
        if casual:
            cand = [k for k in cand if not poses[k]["reveals"]] or cand
        if not need_acts and not spec["focus"] and not spec["open"] and not casual and spec["exposed"] is None \
                and rng.random() < 0.65:
            # nothing explicit asked for: mostly pretty / teasing poses, sometimes an open one
            cand = [k for k in cand if not poses[k]["reveals"]] or cand
        if cand:
            if need_acts and kw != dict():
                notes.append("relaxed pose filters to fit the act")
            w = {k: poses[k]["weight"] if poses[k]["weight"] > 0 else 3 for k in cand}
            return _wchoice(rng, w)
    return "standing_front"


def _rand_surface(text: str, setting: str, lib: dict) -> str:
    """Pose texts mention the bed; swap to the chosen setting's surface when it is not a bed."""
    if setting in ("bed", "hotel"):
        return text
    surf = lib["surfaces"].get(setting, "the floor")
    t = re.sub(r"\b(?:on |over )?the edge of a bed\b", "the edge of " + surf, text)
    t = re.sub(r"\bon (?:the|a) bed\b", "on " + surf, t)
    t = re.sub(r"\bover the edge of a bed\b", "over the edge of " + surf, t)
    t = re.sub(r"\b(?:the|a) mattress\b", surf, t)
    t = re.sub(r"\bon the sheets\b", "on " + surf, t)
    t = re.sub(r"\b(?:the|a) bed\b", surf, t)
    t = re.sub(r"\bhead propped on a pillow\b", "head resting back", t)
    t = re.sub(r"\bon the pillow\b", "back", t)
    return t


def _drop_face_clauses(text: str) -> str:
    parts = [p.strip() for p in text.split(",")]
    keep = [p for p in parts if not re.search(r"\b(looking|head|face|smile|eye contact|glasses|ponytail|looks?)\b", p, re.I)]
    return ", ".join(keep)


def plan(text: str | None, rng: random.Random | None = None) -> dict | None:
    """Preset plan for a request, or None when the text selects no preset (caller then uses the legacy shot planner).
    The returned dict is a superset of ara_photo.plan_shot()'s: shot, face, explicit, composition, canon, scene,
    negative, width, height, steps, lora, cfg, prompt + picks, description, seed, warnings, help, control."""
    import ara_photo as P
    lib = library()
    spec = parse(text)
    if spec["help"]:
        return dict(help=spec["help"], warnings=spec["warnings"], shot="help")
    if not spec["engaged"]:
        return None
    rng = rng or random.Random(spec["seed"])
    seed = spec["seed"] if spec["seed"] is not None else rng.randint(1, 2**31 - 1)
    notes = list(spec["warnings"])
    acts = list(spec["acts"])
    toy_pick = {}
    for kind in ("dildo", "plug"):
        styles = lib["toy_styles"][kind]
        toy_pick[kind] = spec["toy_color"].get(kind) or rng.choice(list(styles))
    # ride needs an upright toy: nothing else to do, the 'ride' act text carries {toy}
    pose_id = _pick_pose(lib, spec, acts, rng, notes)
    pose = lib["poses"][pose_id]
    view = _view_of(pose, spec)
    if spec["view"] and spec["view"] != view and spec["pose"]:
        notes.append(f"pose {pose_id} is a {view} view (ignored view={spec['view']})")

    frame_id = spec["frame"] or (("closeup" if spec["focus"] else None) or pose["frame"])
    frame = lib["frames"][frame_id]
    face = frame["face"] if frame["face"] is not None else pose["face"]
    if frame_id in ("closeup", "detail"):
        face = False

    # what the picture can reveal
    reveals = set(pose["reveals"])
    if frame_id in ("closeup", "detail"):
        reveals |= {"vulva"} | ({"anus"} if view == "rear" else set())
    if frame_id == "detail" and view == "rear":
        reveals |= {"anus"}
    if set(acts) & VULVA_ACTS:
        reveals.add("vulva")
    if set(acts) & ANUS_ACTS:
        reveals |= {"anus", "vulva"} if view != "side" else {"anus"}
    if spec["focus"] == "ass" and view == "rear":
        reveals |= {"anus", "vulva"}
    if spec["exposed"] is True and not reveals:
        reveals = {"vulva"} | ({"anus"} if view == "rear" else set())
    if spec["exposed"] is False and not acts:
        reveals = set()
    explicit = bool(reveals) or bool(acts)

    # outfit
    outfit_id = spec["outfit"]
    if not outfit_id:
        w = dict(lib["random"]["outfit_weights_act" if (acts or reveals) else "outfit_weights_no_act"])
        if spec["focus"] or "nude" in (text or "").lower():
            w["nude"] = w.get("nude", 1) * 4
        outfit_id = _wchoice(rng, w)
    outfit = lib["outfits"][outfit_id]
    color = spec["color"] or (rng.choice(outfit["palette"]) if outfit["palette"] else "")
    if spec["color"] and outfit["palette"] and spec["color"] not in " ".join(outfit["palette"]):
        pass  # honour whatever colour was asked for
    outfit_txt = (outfit["open"] if explicit else outfit["desc"]).replace("{c}", color).replace("  ", " ")

    # setting / light / camera
    setting_id = spec["setting"]
    needs_bed = bool(re.search(r"\b(bed|mattress|sheets|pillow)\b", pose["text"]))
    if not setting_id:
        sw = dict(lib["random"]["setting_weights"])
        if pose_id.startswith("mirror"):
            sw = {"bathroom": 3, "bed": 3, "window": 1}
        elif needs_bed:
            sw = {"bed": 8, "hotel": 2}
        elif re.search(r"\b(desk|table)\b", pose["text"]):
            sw = {"desk": 4, "kitchen": 2}
        elif "chair" in pose_id or "couch" in pose_id:
            sw = {"couch": 5, "bed": 1, "hotel": 1}
        setting_id = _wchoice(rng, sw)
    setting = lib["settings"][setting_id]
    light_id = spec["light"] or lib["setting_light"].get(setting_id) or _wchoice(rng, lib["random"]["light_weights"])
    light = lib["lights"][light_id]
    camera_id = spec["camera"]
    if not camera_id and frame_id not in ("closeup", "detail") and not pose_id.startswith("mirror") and rng.random() < 0.35:
        camera_id = rng.choice(["eye", "high", "low", "dutch"])
    camera = lib["cameras"].get(camera_id) if camera_id else None

    # acts
    act_txt, act_labels = "", []
    if acts:
        toy = lib["toy_styles"]["dildo"][toy_pick["dildo"]]["text"]
        plug = lib["toy_styles"]["plug"][toy_pick["plug"]]["text"]
        combo = _combo_for(acts) if len(acts) > 1 else None
        if combo:
            used = set(combo["needs"])
            act_txt = combo["text"].get(view) or combo["text"]["front"]
            act_labels = [combo["label"]]
            for a in acts:
                if a not in used:
                    notes.append(f"act '{a}' dropped (no combo with {sorted(used)})")
        else:
            a = acts[0]
            if len(acts) > 1:
                notes.append(f"no combo for {acts}; using '{a}' only")
            e = lib["acts"][a]
            act_txt = e["text"].get(view) or e["text"]["front"]
            act_labels = [e["label"]]
        act_txt = act_txt.replace("{toy}", toy).replace("{plug}", plug)
        if "dildo" in " ".join(acts) and toy_pick["dildo"] == "glass":
            pass
    # anatomy
    an = []
    if "vulva" in reveals:
        an.append(lib["anatomy"]["vulva"])
    if "anus" in reveals:
        an.append(lib["anatomy"]["anus"])
    nude_like = outfit.get("nude") or explicit
    an.append(lib["anatomy"]["breasts"] if nude_like else lib["anatomy"]["breasts_covered"])
    an.append(lib["anatomy"]["figure"])

    # composition text
    ptxt = _rand_surface(pose["text"], setting_id, lib)
    if frame_id in ("closeup", "detail"):
        ptxt = _drop_face_clauses(ptxt)
    ftxt = frame["text"].get(view) or frame["text"].get("any") or frame["text"]["front"]
    if frame_id in ("closeup", "detail") and view == "rear" and "vulva" not in an[0]:
        pass
    flash = light_id == "flash" or spec["camera"] == "dutch" or bool(P.KW_CANDID.search(text or ""))
    amateur = ("candid amateur phone-camera photo, slightly imperfect framing, realistic skin" if flash
               else "amateur phone-camera photo, realistic skin")
    if pose_id.startswith("mirror"):
        amateur = "amateur phone-camera mirror selfie, realistic skin"
    # the act goes FIRST: the model only draws a toy / fingers when they open the prompt (tested), pose follows
    comp = ", ".join(x for x in [act_txt, ftxt, (camera or {}).get("text"), ptxt] if x)
    if not face:
        canon = P.CANON_BACK if view == "rear" else P.CANON_BODY
    else:
        canon = P.CANON_FACE + (", freckled back and buttocks" if view == "rear" else "")
    scene = ", ".join(x for x in [outfit_txt, ", ".join(an), setting["text"], light["text"], spec["extra"]] if x)
    prompt = ", ".join([comp, scene, canon, amateur, P.QUALITY])

    # negative prompt
    N = lib["negatives"]
    neg = [P.NEG_BASE, N["anatomy"]]
    if acts and (set(acts) - {"finger", "finger_clit", "finger_anal"}):
        neg.append(N["toys"])
    if outfit_id == "nude":
        neg.append(N["nude"])
    if explicit and not outfit.get("nude"):
        neg.append(N["exposed"])
    elif explicit:
        neg.append("censored, mosaic, blurred genitals")
    if not face:
        neg.append(N["bodyonly"])
    else:
        neg.append(N["face"])
    negative = ", ".join(neg)

    # size / lora
    size = frame.get("size") or pose["size"]
    lora = spec["lora"] if spec["lora"] else ((0.75 if explicit else 0.9) if face else (0.8 if view == "rear" else 0.65))
    width, height = size

    # optional depth pose-control (see ara_photo.build_graph); only where a validated map exists
    control = None
    use_ctl = spec["control"] if spec["control"] is not None else (os.environ.get("ARA_PHOTO_CONTROL", "1") != "0")
    cmap = (lib.get("controls") or {}).get(pose_id)
    if use_ctl and cmap:
        control = dict(cmap)
        width, height = 512, 768

    # description for the in-character text reply (cloud + local persona)
    where = setting["label"]
    desc_bits = [pose["label"] if frame_id not in ("closeup", "detail") else frame["label"] + " from a " + view + " angle",
                 outfit["label"] + (f" ({color})" if color and not outfit.get("nude") and outfit_id != "nude" else ""),
                 ", ".join(act_labels), where]
    description = "; ".join(b for b in desc_bits if b)
    picks = dict(pose=pose_id, outfit=outfit_id, color=color, acts=acts, setting=setting_id, light=light_id, camera=camera_id,
                 frame=frame_id, view=view, reveals=sorted(reveals), toy=({k: toy_pick[k] for k in ("dildo", "plug") if any(
                     a.startswith(k) or (k == "dildo" and a == "ride") for a in acts)}))
    return dict(shot="preset:" + pose_id, face=face, explicit=explicit, composition=comp, canon=canon, scene=scene,
                negative=negative, width=int(width), height=int(height), steps=14, cfg=P.CFG, lora=float(lora),
                prompt=prompt, picks=picks, description=description, seed=int(seed), warnings=notes, help=None, control=control)


# ---- Telegram help / lists --------------------------------------------------------------------
def _fmt_list(title: str, table: dict, extra=None) -> str:
    rows = []
    for k, e in table.items():
        if e.get("weight", 1) == 0 and title == "poses" and k != "squat_ride":
            continue
        rows.append(f"• {k}" + (f" – {e['label']}" if e.get("label") else ""))
    return f"{title.upper()} ({len(rows)}):\n" + "\n".join(rows)


def help_text(which: str = "help") -> str:
    lib = library()
    if which.startswith("list:"):
        cat = which[5:] or "all"
        cmap = {"poses": "poses", "pose": "poses", "outfits": "outfits", "outfit": "outfits", "lingerie": "outfits", "acts": "acts",
                "act": "acts", "settings": "settings", "setting": "settings", "cameras": "cameras", "camera": "cameras",
                "lights": "lights", "light": "lights", "frames": "frames", "frame": "frames", "groups": "groups"}
        if cat == "toys":
            lines = ["TOYS (use toy=<colour> <toy>, e.g. toy=pink dildo / toy=fox tail plug):"]
            for kind, st in lib["toy_styles"].items():
                lines.append(f"{kind}: " + ", ".join(st))
            return "\n".join(lines)
        if cat in cmap:
            return _fmt_list(cmap[cat], lib[cmap[cat]])
        return "\n\n".join(_fmt_list(c, lib[c]) for c in ("groups", "outfits", "acts", "settings", "cameras", "lights", "frames"))
    return (
        "Photo controls\n"
        "Just ask in your own words (\"on all fours in red lace with a dildo and a plug\"), or be exact:\n"
        "/photo pose=lying legs spread outfit=black lace act=dildo,plug setting=bed light=lamp cam=low frame=full\n"
        "Keys: pose, outfit, act (or toy), setting, cam, light, frame, color, toycolor, seed, expose=on/off, ctl=on/off. "
        "Anything left out is picked at random; value 'random' also works.\n"
        "Acts: finger, finger_clit, finger_anal, dildo, dildo_anal, plug, wand, ride – combine with commas "
        "(dildo,plug / finger,plug / wand,dildo ...).\n"
        "Lists: /photo list poses | outfits | acts | settings | cameras | lights | frames | toys\n"
        "Examples:\n"
        "/photo pose=all fours act=plug outfit=garter\n"
        "/photo pose=squat act=ride toy=glass dildo setting=floor\n"
        "/photo pose=side lying act=finger frame=closeup\n"
        "/photo mirror selfie red babydoll")


def describe_for_text(text: str | None) -> str:
    """Short natural-language version of a command, for the in-character reply (e.g. '/photo pose=...' -> 'a pic ...')."""
    try:
        p = plan(text)
    except Exception:
        return ""
    return (p or {}).get("description", "") if p and not p.get("help") else ""


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    r = plan(" ".join(sys.argv[1:]))
    if r and r.get("help"):
        print(help_text(r["help"]))
    else:
        print(json.dumps(r, indent=1))
