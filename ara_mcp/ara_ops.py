#!/usr/bin/env python3
"""Ara MCP ops tools (t432u, 2026-12-07): direct ComfyUI control, Tailscale status, restricted SSH.

Registered into the existing ara-mcp server by ara_mcp.py -> ara_ops.register(mcp).

Safety rules baked in here (see also ara_ssh_gate.py, the target-side forced command):
- ComfyUI is driven over its HTTP API only (127.0.0.1:8188). dio-comfyui-local is never started/stopped/restarted.
- SSH: dedicated key (~/.config/ara_mcp/ssh/ara_mcp_ed25519), allowlisted hosts and verbs only, no shell, no sudo.
  Every SSH action is logged to ~/.config/ara_mcp/ssh_actions.log (JSONL). The target key is also pinned to a
  forced command (ara-ssh-gate) in authorized_keys, so the server-side allowlist is enforced twice.
- Hard deny for ARDA / 8101 / seraph / Ollama / LiteLLM / Pictora (42153) / Lilith worker / BPF in both layers.
"""
from __future__ import annotations

import base64, json, os, random, re, shlex, shutil, struct, subprocess, time, urllib.error, urllib.parse, urllib.request, uuid, zlib
from pathlib import Path

HOME = Path.home()
COMFY = os.environ.get("ARA_COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
COMFY_ROOT = Path(os.environ.get("ARA_COMFY_ROOT", "/data/byron/lilith-local/runtime/ComfyUI"))
COMFY_OUT = COMFY_ROOT / "output"
COMFY_IN = COMFY_ROOT / "input"
COMFY_TEMP = COMFY_ROOT / "temp"
TAILNET_IP = os.environ.get("ARA_TAILNET_IP", "100.113.55.14")
STATE = HOME / ".config" / "ara_mcp"
RENDERS = STATE / "comfy_renders"          # exact final graphs we submitted, one JSON per prompt_id
RESULTS = STATE / "comfy_results"          # default copy target for fetched images
SSH_DIR = STATE / "ssh"
SSH_KEY = SSH_DIR / "ara_mcp_ed25519"
SSH_KNOWN = SSH_DIR / "known_hosts"
SSH_LOG = STATE / "ssh_actions.log"

WORKFLOW_ROOTS = {
    "comfy_user": COMFY_ROOT / "user" / "default" / "workflows",
    "ara_runtime": HOME / "EdgeK-BEAST" / "ara_mcp" / "ara_runtime" / "workflows",
    "krea2_node": COMFY_ROOT / "custom_nodes" / "ComfyUI-Krea2-Ostris-Edit" / "workflow",
    "nsfw_prompt_node": COMFY_ROOT / "custom_nodes" / "ComfyUI-NSFW-Prompt" / "workflows",
    "lilith_worker": Path("/data/byron/lilith-local/atelier-reconstruction/worker/workflows"),
    "lilith_local_space": Path("/data/byron/lilith-local/lilith-local-space/workflows"),
    "ara_renders": RENDERS,
}
SAVE_BASES = [RESULTS, HOME / "Pictures", COMFY_OUT]

# ---- SSH policy (mirrors ara_ssh_gate.py) ----------------------------------------------------------
SSH_HOSTS = {
    "lenovo": {"addr": "127.0.0.1", "port": 22, "user": "byron"},
    # LAN IP on purpose: port 22 on the Acer's tailnet IP (100.100.171.61) is Tailscale SSH, which authenticates by
    # tailnet ACL ("none" auth) and would bypass the key's forced command. The LAN sshd enforces ara-ssh-gate.
    "acer": {"addr": os.environ.get("ARA_SSH_ACER_ADDR", "192.168.8.74"), "port": 22, "user": "byron"},
    "phone": {"addr": "100.112.39.36", "port": 8022, "user": "u0"},
}
DENY_RE = re.compile(r"arda|seraph|ollama|litellm|pictora|lilith|bpf|8101|42153", re.I)
READ_UNITS = {"lenovo": ["ara-bridge", "ara-runtime", "ara-mcp", "ara-tts", "ara-mcp-tunnel", "dio-comfyui-local"],
              "acer": [], "phone": []}
ACTION_UNITS = {"lenovo": ["ara-bridge", "ara-runtime", "ara-mcp"], "acer": [], "phone": []}
VERBS = {"ping", "ps", "top", "gpu", "journal", "status", "units", "unit", "wf-list", "wf-get", "exec"}


# ---- small helpers --------------------------------------------------------------------------------
def _http(method: str, path: str, payload=None, timeout: int = 30, raw: bool = False, base: str | None = None):
    url = (base or COMFY) + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:4000].decode("utf-8", "replace")
        raise RuntimeError(f"comfy HTTP {e.code} {path}: {detail}") from None
    if raw:
        return body
    if not body:
        return {}
    try:
        return json.loads(body)
    except ValueError:
        return {"text": body[:4000].decode("utf-8", "replace")}


def _j(obj, max_chars: int = 0) -> str:
    s = json.dumps(obj, default=str)
    if max_chars and len(s) > max_chars:
        return json.dumps({"truncated": True, "chars": len(s), "max_chars": max_chars, "head": s[:max_chars]})
    return s


def _loads(s, what: str):
    if s is None or s == "":
        return None
    if isinstance(s, (dict, list)):
        return s
    try:
        return json.loads(s)
    except ValueError as e:
        raise ValueError(f"{what} is not valid JSON: {e}") from None


def _under(p: Path, bases) -> bool:
    rp = p.resolve()
    for b in bases:
        try:
            rp.relative_to(Path(b).resolve())
            return True
        except ValueError:
            pass
    return False


def _view_urls(img: dict) -> dict:
    q = urllib.parse.urlencode({"filename": img.get("filename", ""), "subfolder": img.get("subfolder", ""),
                                "type": img.get("type", "output")})
    return {"local_url": f"{COMFY}/view?{q}", "tailnet_url": f"http://{TAILNET_IP}:8188/view?{q}"}


def _img_path(img: dict) -> Path:
    base = {"output": COMFY_OUT, "input": COMFY_IN, "temp": COMFY_TEMP}.get(img.get("type", "output"), COMFY_OUT)
    return base / (img.get("subfolder") or "") / img.get("filename", "")


# ---- workflows: UI -> API conversion, overrides, summaries ----------------------------------------
CONTROL_VALUES = {"fixed", "increment", "decrement", "randomize"}
WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
SKIP_UI = {"Note", "MarkdownNote", "Reroute", "PrimitiveNode", "PrimitiveString", "PrimitiveInt"}


def is_api_format(wf) -> bool:
    return isinstance(wf, dict) and "nodes" not in wf and all(isinstance(v, dict) and "class_type" in v for v in wf.values()) and bool(wf)


def _object_info_all() -> dict:
    return _http("GET", "/object_info", timeout=60)


def ui_to_api(wf: dict, info: dict | None = None) -> tuple[dict, list[str]]:
    """Best-effort ComfyUI UI-workflow (frontend save format) -> API prompt. Returns (prompt, warnings)."""
    warnings: list[str] = []
    if wf.get("definitions", {}).get("subgraphs"):
        warnings.append("workflow contains subgraphs; nodes inside subgraphs are NOT converted")
    info = info if info is not None else _object_info_all()
    nodes = {n["id"]: n for n in wf.get("nodes", [])}
    links = {}
    for l in wf.get("links", []) or []:
        if isinstance(l, list):
            links[l[0]] = {"o": l[1], "os": l[2], "t": l[3], "ts": l[4], "type": l[5] if len(l) > 5 else None}
        elif isinstance(l, dict):
            links[l["id"]] = {"o": l["origin_id"], "os": l["origin_slot"], "t": l["target_id"], "ts": l["target_slot"], "type": l.get("type")}

    def resolve(link_id, depth=0):
        lk = links.get(link_id)
        if lk is None or depth > 50:
            return None
        src = nodes.get(lk["o"])
        if src is None:
            return None
        if src.get("type") == "Reroute":
            ins = src.get("inputs") or []
            return resolve(ins[0].get("link"), depth + 1) if ins and ins[0].get("link") is not None else None
        if src.get("mode") == 4:  # bypassed: pass through first input of matching type
            for inp in src.get("inputs") or []:
                if inp.get("link") is not None and (lk.get("type") in (None, "*") or inp.get("type") == lk.get("type")):
                    return resolve(inp["link"], depth + 1)
            return None
        if src.get("mode") == 2:
            return None
        if src.get("type") in SKIP_UI:
            return ("PRIMITIVE", src)
        return [str(lk["o"]), lk["os"]]

    out = {}
    for nid, n in nodes.items():
        ctype = n.get("type")
        if ctype in SKIP_UI or n.get("mode") in (2, 4):
            continue
        spec = info.get(ctype)
        inputs = {}
        if spec is None:
            warnings.append(f"node {nid} ({ctype}): class not in object_info (missing custom node?); widgets not mapped")
        else:
            req = spec.get("input", {}).get("required", {}) or {}
            opt = spec.get("input", {}).get("optional", {}) or {}
            order = spec.get("input_order")
            names = (order.get("required", []) + order.get("optional", [])) if order else list(req) + list(opt)
            allspec = {**req, **opt}
            link_inputs = {i.get("name") for i in n.get("inputs") or [] if i.get("link") is not None}
            wv = n.get("widgets_values")
            widget_names = []
            for name in names:
                s = allspec.get(name)
                if not s:
                    continue
                t, opts = s[0], (s[1] if len(s) > 1 and isinstance(s[1], dict) else {})
                if opts.get("forceInput"):
                    continue
                if isinstance(t, list) or t in WIDGET_TYPES:
                    widget_names.append((name, t, opts))
            if isinstance(wv, dict):
                for name, _t, _o in widget_names:
                    if name in wv:
                        inputs[name] = wv[name]
            elif isinstance(wv, list):
                i = 0
                for name, t, opts in widget_names:
                    if i >= len(wv):
                        break
                    inputs[name] = wv[i]
                    i += 1
                    if t == "INT" and (opts.get("control_after_generate") or name in ("seed", "noise_seed")) \
                            and i < len(wv) and wv[i] in CONTROL_VALUES:
                        i += 1
                    elif opts.get("image_upload") and i < len(wv) and wv[i] in ("image", "upload"):
                        i += 1
        for inp in n.get("inputs") or []:
            if inp.get("link") is None:
                continue
            r = resolve(inp["link"])
            if r is None:
                warnings.append(f"node {nid} ({ctype}) input {inp.get('name')}: link source muted/missing")
                continue
            if isinstance(r, tuple):  # primitive node: widget value already holds it
                pv = (r[1].get("widgets_values") or [None])[0]
                if inp.get("name") not in inputs and pv is not None:
                    inputs[inp.get("name")] = pv
                continue
            inputs[inp.get("name")] = r
        node = {"class_type": ctype, "inputs": inputs}
        if n.get("title"):
            node["_meta"] = {"title": n["title"]}
        out[str(nid)] = node
    return out, warnings


def apply_overrides(prompt: dict, overrides) -> list[dict]:
    """overrides: list of {node_id|class_type|title, inputs:{name:value}} or {.., input:name, value:v} or {.., remove:true};
    or a dict {"<node_id>.<input>": v, "class:<Class>.<input>": v, "title:<Title>.<input>": v}. Applies to every match;
    raises if a selector matches nothing (unless "optional": true)."""
    applied = []
    if not overrides:
        return applied
    if isinstance(overrides, dict):
        conv = []
        for k, v in overrides.items():
            sel, _, inp = k.rpartition(".")
            if not sel:
                raise ValueError(f"override key {k!r} must look like '<node>.<input>'")
            if sel.startswith("class:"):
                conv.append({"class_type": sel[6:], "inputs": {inp: v}})
            elif sel.startswith("title:"):
                conv.append({"title": sel[6:], "inputs": {inp: v}})
            else:
                conv.append({"node_id": sel, "inputs": {inp: v}})
        overrides = conv
    for ov in overrides:
        if "node_id" in ov:
            ids = [str(ov["node_id"])] if str(ov["node_id"]) in prompt else []
        elif "class_type" in ov:
            ids = [k for k, n in prompt.items() if n.get("class_type") == ov["class_type"]]
        elif "title" in ov:
            ids = [k for k, n in prompt.items() if (n.get("_meta") or {}).get("title") == ov["title"]]
        else:
            raise ValueError(f"override needs node_id, class_type or title: {ov}")
        if not ids:
            if ov.get("optional"):
                continue
            raise ValueError(f"override matched no node: {ov}")
        for k in ids:
            if ov.get("remove"):
                prompt.pop(k, None)
                applied.append({"node_id": k, "removed": True})
                continue
            vals = dict(ov.get("inputs") or {})
            if "input" in ov:
                vals[ov["input"]] = ov.get("value")
            for name, v in vals.items():
                old = prompt[k]["inputs"].get(name)
                prompt[k]["inputs"][name] = v
                applied.append({"node_id": k, "class_type": prompt[k].get("class_type"), "input": name,
                                "old": old if not isinstance(old, str) or len(old) < 300 else old[:300] + "...", "new": v})
    return applied


def randomize_seeds(prompt: dict) -> list[dict]:
    done = []
    for k, n in prompt.items():
        for name in ("seed", "noise_seed"):
            if isinstance(n.get("inputs", {}).get(name), int):
                n["inputs"][name] = random.randint(1, 2**48)
                done.append({"node_id": k, "input": name, "value": n["inputs"][name]})
    return done


TEXT_KEYS = ("text", "prompt", "positive", "negative", "text_g", "text_l", "string", "clip_l", "t5xxl", "value")
SUMMARY_KEYS = ("seed", "noise_seed", "steps", "cfg", "sampler_name", "scheduler", "denoise", "width", "height",
                "batch_size", "lora_name", "strength_model", "strength_clip", "ckpt_name", "unet_name", "vae_name",
                "clip_name", "clip_name1", "clip_name2", "image", "filename_prefix", "guidance", "shift", "weight", "control_net_name")


def _texts_upstream(prompt: dict, ref, depth=0, seen=None) -> list[str]:
    seen = seen if seen is not None else set()
    if not isinstance(ref, list) or depth > 15:
        return []
    nid = str(ref[0])
    if nid in seen or nid not in prompt:
        return []
    seen.add(nid)
    out = []
    for key, v in prompt[nid].get("inputs", {}).items():
        if isinstance(v, str) and key in TEXT_KEYS:
            out.append(v)
        elif isinstance(v, list) and len(v) == 2 and isinstance(v[1], int):
            out += _texts_upstream(prompt, v, depth + 1, seen)
    return out


def summarize_graph(prompt: dict) -> dict:
    nodes, samplers = [], []
    for k in sorted(prompt, key=lambda x: (len(x), x)):
        n = prompt[k]
        ins = n.get("inputs", {})
        row = {"id": k, "class_type": n.get("class_type")}
        t = (n.get("_meta") or {}).get("title")
        if t:
            row["title"] = t
        for key, v in ins.items():
            if key in SUMMARY_KEYS and not isinstance(v, list):
                row[key] = v
            elif key in TEXT_KEYS and isinstance(v, str):
                row[key] = v
        nodes.append(row)
        if "positive" in ins and isinstance(ins.get("positive"), list):
            samplers.append({"id": k, "class_type": n.get("class_type"),
                             "positive": _texts_upstream(prompt, ins.get("positive")),
                             "negative": _texts_upstream(prompt, ins.get("negative"))})
    return {"samplers": samplers, "nodes": nodes}


# ---- PNG metadata (ComfyUI writes 'prompt' and 'workflow' tEXt chunks) ------------------------------
def png_text_chunks(path: Path) -> dict:
    out = {}
    with open(path, "rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError("not a PNG")
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            ln, typ = struct.unpack(">I4s", hdr)
            data = f.read(ln)
            f.read(4)
            if typ == b"tEXt":
                k, _, v = data.partition(b"\x00")
                out[k.decode("latin-1")] = v.decode("utf-8", "replace")
            elif typ == b"iTXt":
                k, _, rest = data.partition(b"\x00")
                comp, rest = rest[0], rest[2:]
                _lang, _, rest = rest.partition(b"\x00")
                _tk, _, txt = rest.partition(b"\x00")
                out[k.decode("latin-1")] = (zlib.decompress(txt) if comp else txt).decode("utf-8", "replace")
            elif typ == b"IEND":
                break
    return out


# ---- render records --------------------------------------------------------------------------------
def _record_path(pid: str) -> Path:
    if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", pid or ""):
        raise ValueError("bad prompt_id")
    return RENDERS / f"{pid}.json"


def _outputs_from_history(entry: dict) -> list[dict]:
    imgs = []
    for nid, out in (entry.get("outputs") or {}).items():
        for kind in ("images", "gifs", "videos", "audio"):
            for im in out.get(kind, []) or []:
                if isinstance(im, dict) and im.get("filename"):
                    imgs.append({"node_id": nid, "kind": kind, **im, "path": str(_img_path(im)), **_view_urls(im)})
    return imgs


def _history(pid: str) -> dict | None:
    h = _http("GET", f"/history/{urllib.parse.quote(pid)}", timeout=30)
    return h.get(pid)


def _wait(pid: str, timeout_s: int) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        e = _history(pid)
        if e and (e.get("status") or {}).get("completed") is not None and (e.get("status", {}).get("status_str") in ("success", "error") or e.get("outputs")):
            return e
        time.sleep(1.5)
    return {}


# ---- tailscale -------------------------------------------------------------------------------------
def _ts(*args, timeout=20) -> str:
    r = subprocess.run(["tailscale", *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:500])
    return r.stdout


def _ts_status() -> dict:
    return json.loads(_ts("status", "--json"))


def _peer_row(p: dict) -> dict:
    return {"name": p.get("HostName"), "dns": p.get("DNSName"), "os": p.get("OS"), "ips": p.get("TailscaleIPs"),
            "online": p.get("Online"), "active": p.get("Active"), "relay": p.get("Relay"),
            "cur_addr": p.get("CurAddr"), "last_seen": p.get("LastSeen")}


# ---- ssh -------------------------------------------------------------------------------------------
def _ssh_log(rec: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    with open(SSH_LOG, "a") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **rec}) + "\n")


def ssh_validate(host: str, argv: list[str]) -> None:
    if host not in SSH_HOSTS:
        raise PermissionError(f"host {host!r} not allowlisted ({sorted(SSH_HOSTS)})")
    if not argv or argv[0] not in VERBS:
        raise PermissionError(f"verb not allowlisted; allowed: {sorted(VERBS)}")
    for a in argv:
        if not re.fullmatch(r"[A-Za-z0-9_.@:/+=,-]{1,300}", a) or ".." in a:
            raise PermissionError(f"argument rejected: {a!r}")
    verb = argv[0]
    if verb in ("journal", "status"):
        if len(argv) < 2 or argv[1] not in READ_UNITS[host]:
            raise PermissionError(f"unit not in read allowlist for {host}: {READ_UNITS[host]}")
    if verb == "unit":
        if len(argv) != 3 or argv[1] not in ("start", "stop", "restart") or argv[2] not in ACTION_UNITS[host] or DENY_RE.search(argv[2]):
            raise PermissionError(f"unit action not allowlisted for {host}: actions start/stop/restart on {ACTION_UNITS[host]}"
                                  + ("; dio-comfyui-local is read-only (status/journal) until Byron allows restarts" if "comfy" in " ".join(argv) else ""))


def ssh_run(host: str, argv: list[str], timeout: int = 40) -> dict:
    t0 = time.time()
    try:
        ssh_validate(host, argv)
    except PermissionError as e:
        _ssh_log({"host": host, "argv": argv, "result": "denied", "why": str(e)})
        return {"host": host, "argv": argv, "denied": True, "why": str(e)}
    if not SSH_KEY.exists():
        raise RuntimeError(f"SSH key missing: {SSH_KEY}")
    h = SSH_HOSTS[host]
    cmd = ["ssh", "-i", str(SSH_KEY), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
           "-o", f"UserKnownHostsFile={SSH_KNOWN}", "-o", "StrictHostKeyChecking=accept-new", "-o", "ForwardAgent=no",
           "-o", "ClearAllForwardings=yes", "-T", "-p", str(h["port"]), f"{h['user']}@{h['addr']}", shlex.join(argv)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc, out, err = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        rc, out, err = 124, "", "timeout"
    rec = {"host": host, "argv": argv, "rc": rc, "seconds": round(time.time() - t0, 2), "out_bytes": len(out)}
    _ssh_log(rec)
    return {**rec, "stdout": out[-60000:], "stderr": err.strip()[-2000:]}


# ---- registration ----------------------------------------------------------------------------------
def register(mcp) -> list[str]:
    names: list[str] = []

    def tool(fn):
        mcp.tool()(fn)
        names.append(fn.__name__)
        return fn

    # ---------- ComfyUI ----------
    @tool
    def comfy_system_stats() -> str:
        """ComfyUI (dio-comfyui-local, 127.0.0.1:8188) system stats: version, RAM, GPU/VRAM. Read-only."""
        return _j(_http("GET", "/system_stats"))

    @tool
    def comfy_list_workflows(source: str = "all") -> str:
        """List saved ComfyUI workflow JSON files. source: all, or one of comfy_user, ara_runtime, krea2_node,
        nsfw_prompt_node, lilith_worker, lilith_local_space, ara_renders. Also includes Comfy's userdata API listing."""
        res = {}
        for key, root in WORKFLOW_ROOTS.items():
            if source not in ("all", key):
                continue
            files = []
            if root.is_dir():
                for p in sorted(root.rglob("*.json")):
                    if p.is_file():
                        st = p.stat()
                        files.append({"name": str(p.relative_to(root)), "bytes": st.st_size,
                                      "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
            res[key] = {"root": str(root), "exists": root.is_dir(), "files": files[:500]}
        if source in ("all", "comfy_user"):
            try:
                res["comfy_userdata_api"] = _http("GET", "/api/userdata?dir=workflows&recurse=true&split=false")
            except Exception as e:
                res["comfy_userdata_api"] = {"error": str(e)[:200]}
        return _j(res)

    def _load_workflow(name: str, source: str) -> tuple[dict, Path]:
        root = WORKFLOW_ROOTS.get(source)
        if root is None:
            raise ValueError(f"unknown source {source!r}; one of {sorted(WORKFLOW_ROOTS)}")
        p = (root / name)
        if not _under(p, [root]) or p.suffix != ".json" or not p.is_file():
            raise ValueError(f"no such workflow {name!r} under {root}")
        if p.stat().st_size > 16_000_000:
            raise ValueError("workflow file too large")
        return json.loads(p.read_text()), p

    @tool
    def comfy_get_workflow(name: str, source: str = "comfy_user", as_api: bool = False, max_chars: int = 200000) -> str:
        """Get a saved workflow JSON by name (relative path from comfy_list_workflows) and source. Reports whether it is
        UI or API format. as_api=True converts a UI workflow to an API prompt (best effort, warnings listed)."""
        wf, p = _load_workflow(name, source)
        if source == "ara_renders" and isinstance(wf, dict) and "prompt" in wf:
            wf = wf["prompt"]
        fmt = "api" if is_api_format(wf) else "ui"
        out = {"path": str(p), "format": fmt}
        if as_api and fmt == "ui":
            api, warns = ui_to_api(wf)
            out.update(format="api(converted)", warnings=warns, workflow=api)
        else:
            out["workflow"] = wf
        return _j(out, max_chars)

    @tool
    def comfy_convert_workflow(workflow_json: str, max_chars: int = 200000) -> str:
        """Convert a UI-format ComfyUI workflow (frontend save) JSON string into an API-format prompt using live object_info.
        Handles reroutes, muted/bypassed nodes, primitive nodes and seed control widgets; subgraphs are not converted."""
        wf = _loads(workflow_json, "workflow_json")
        if is_api_format(wf):
            return _j({"format": "api", "warnings": ["already API format"], "prompt": wf}, max_chars)
        api, warns = ui_to_api(wf)
        return _j({"format": "api(converted)", "warnings": warns, "prompt": api}, max_chars)

    @tool
    def comfy_save_workflow(name: str, workflow_json: str, overwrite: bool = False) -> str:
        """Save a workflow JSON into ComfyUI's user workflows (user/default/workflows/<name>.json) via Comfy's userdata API,
        so it shows in the ComfyUI sidebar. Will not overwrite unless overwrite=True."""
        wf = _loads(workflow_json, "workflow_json")
        if not re.fullmatch(r"[A-Za-z0-9 _.()+-]{1,120}(/[A-Za-z0-9 _.()+-]{1,120})?", name) or ".." in name:
            raise ValueError("bad name")
        fn = name if name.endswith(".json") else name + ".json"
        q = urllib.parse.quote("workflows/" + fn, safe="")
        url = f"{COMFY}/api/userdata/{q}?overwrite={'true' if overwrite else 'false'}&full_info=true"
        req = urllib.request.Request(url, data=json.dumps(wf).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return _j({"saved": False, "http": e.code, "detail": e.read()[:500].decode("utf-8", "replace")})
        return _j({"saved": True, "path": str(WORKFLOW_ROOTS["comfy_user"] / fn), "api": body[:500]})

    @tool
    def comfy_submit_prompt(prompt_json: str = "", workflow_name: str = "", workflow_source: str = "comfy_user",
                            overrides_json: str = "", randomize_seed: bool = False, wait: bool = False,
                            timeout_s: int = 300, front: bool = False, save_results: bool = False) -> str:
        """Queue a render on ComfyUI. Give either prompt_json (full API-format prompt) or workflow_name+workflow_source
        (UI workflows are auto-converted). overrides_json: list like [{"node_id":"6","inputs":{"text":"..."}},
        {"class_type":"KSampler","inputs":{"seed":5,"steps":20}}, {"title":"Positive","input":"text","value":"..."},
        {"node_id":"12","remove":true}] or dict {"6.text":"...","class:KSampler.cfg":4,"title:Neg.text":"..."}.
        The exact final graph is saved to ~/.config/ara_mcp/comfy_renders/<prompt_id>.json. wait=True blocks until done
        (max 600 s) and returns outputs; save_results copies images to ~/.config/ara_mcp/comfy_results/<prompt_id>/."""
        warnings: list[str] = []
        src = {}
        if prompt_json:
            prompt = _loads(prompt_json, "prompt_json")
            if isinstance(prompt, dict) and "prompt" in prompt and is_api_format(prompt["prompt"]):
                prompt = prompt["prompt"]
            if not is_api_format(prompt):
                prompt, warnings = ui_to_api(prompt)
            src = {"kind": "prompt_json"}
        elif workflow_name:
            wf, p = _load_workflow(workflow_name, workflow_source)
            if workflow_source == "ara_renders" and isinstance(wf, dict) and "prompt" in wf:
                wf = wf["prompt"]
            prompt = wf if is_api_format(wf) else None
            if prompt is None:
                prompt, warnings = ui_to_api(wf)
            src = {"kind": "workflow", "path": str(p)}
        else:
            raise ValueError("give prompt_json or workflow_name")
        applied = apply_overrides(prompt, _loads(overrides_json, "overrides_json"))
        seeds = randomize_seeds(prompt) if randomize_seed else []
        client_id = "ara-mcp-" + uuid.uuid4().hex[:8]
        body = {"prompt": prompt, "client_id": client_id}
        if front:
            body["front"] = True
        resp = _http("POST", "/prompt", body, timeout=60)
        if resp.get("node_errors"):
            return _j({"queued": False, "error": resp.get("error"), "node_errors": resp["node_errors"], "warnings": warnings})
        pid = resp.get("prompt_id")
        RENDERS.mkdir(parents=True, exist_ok=True)
        rec = {"prompt_id": pid, "client_id": client_id, "submitted_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               "source": src, "overrides_applied": applied, "seeds_randomized": seeds, "warnings": warnings, "prompt": prompt}
        _record_path(pid).write_text(json.dumps(rec, indent=1))
        out = {"queued": True, "prompt_id": pid, "number": resp.get("number"), "overrides_applied": applied,
               "seeds_randomized": seeds, "warnings": warnings, "graph_record": str(_record_path(pid)),
               "summary": summarize_graph(prompt)}
        if wait:
            e = _wait(pid, max(5, min(int(timeout_s), 600)))
            if not e:
                out["done"] = False
                out["note"] = "still running; poll comfy_history"
            else:
                imgs = _outputs_from_history(e)
                out.update(done=True, status=e.get("status"), outputs=imgs)
                if save_results:
                    out["saved"] = _save_imgs(pid, imgs, RESULTS / pid)
                rec["outputs"] = imgs
                rec["status"] = e.get("status")
                _record_path(pid).write_text(json.dumps(rec, indent=1))
        return _j(out, 300000)

    def _save_imgs(pid, imgs, dest: Path) -> list[str]:
        if not _under(dest, SAVE_BASES):
            raise ValueError(f"save dir must be under {[str(b) for b in SAVE_BASES]}")
        dest.mkdir(parents=True, exist_ok=True)
        saved = []
        for im in imgs:
            p = Path(im["path"])
            if p.is_file():
                d = dest / p.name
                shutil.copy2(p, d)
                saved.append(str(d))
        return saved

    @tool
    def comfy_queue() -> str:
        """ComfyUI queue: running and pending prompts (prompt_id, number, client_id, node count). Read-only."""
        q = _http("GET", "/queue")

        def rows(items):
            out = []
            for it in items or []:
                out.append({"number": it[0], "prompt_id": it[1], "nodes": len(it[2]) if isinstance(it[2], dict) else None,
                            "client_id": (it[3] or {}).get("client_id") if len(it) > 3 and isinstance(it[3], dict) else None})
            return out
        return _j({"running": rows(q.get("queue_running")), "pending": rows(q.get("queue_pending"))})

    @tool
    def comfy_history(prompt_id: str = "", max_items: int = 10) -> str:
        """ComfyUI history. With prompt_id: status, outputs (paths + /view URLs). Without: the last max_items prompts."""
        if prompt_id:
            e = _history(prompt_id)
            if not e:
                return _j({"found": False, "prompt_id": prompt_id, "note": "not in Comfy history (queued, unknown, or Comfy restarted)"})
            return _j({"found": True, "prompt_id": prompt_id, "status": e.get("status"), "outputs": _outputs_from_history(e)})
        h = _http("GET", f"/history?max_items={max(1, min(int(max_items), 100))}")
        return _j([{"prompt_id": k, "status": (v.get("status") or {}).get("status_str"),
                    "outputs": [o["filename"] for o in _outputs_from_history(v)]} for k, v in h.items()])

    @tool
    def comfy_interrupt(prompt_id: str = "") -> str:
        """Interrupt the currently running ComfyUI prompt (all clients share this ComfyUI). With prompt_id, only
        interrupts if that prompt is the one running."""
        if prompt_id:
            q = _http("GET", "/queue")
            running = [it[1] for it in q.get("queue_running") or []]
            if prompt_id not in running:
                return _j({"interrupted": False, "note": "that prompt is not running", "running": running})
            _http("POST", "/interrupt", {"prompt_id": prompt_id})
        else:
            _http("POST", "/interrupt", {})
        return _j({"interrupted": True, "prompt_id": prompt_id or None})

    @tool
    def comfy_delete_queued(prompt_ids: str = "", clear_all_pending: bool = False) -> str:
        """Remove pending prompts from the ComfyUI queue. prompt_ids: comma-separated. clear_all_pending=True clears every
        pending prompt (other clients' too). Does not stop the running one (use comfy_interrupt)."""
        if clear_all_pending:
            _http("POST", "/queue", {"clear": True})
            return _j({"cleared": True})
        ids = [x.strip() for x in prompt_ids.split(",") if x.strip()]
        if not ids:
            raise ValueError("give prompt_ids or clear_all_pending=True")
        _http("POST", "/queue", {"delete": ids})
        return _j({"deleted": ids})

    @tool
    def comfy_object_info(node_class: str = "", search: str = "", max_chars: int = 120000) -> str:
        """ComfyUI node definitions. node_class: full input/output spec for one class (e.g. KSampler). Without it: list of
        class names, optionally filtered by search substring (case-insensitive)."""
        if node_class:
            return _j(_http("GET", f"/object_info/{urllib.parse.quote(node_class)}"), max_chars)
        allinfo = _object_info_all()
        names = sorted(k for k in allinfo if search.lower() in k.lower() or search.lower() in str(allinfo[k].get("display_name", "")).lower())
        return _j({"count": len(names), "classes": names}, max_chars)

    @tool
    def comfy_fetch_results(prompt_id: str, save: bool = False, include_base64: bool = False, max_base64_bytes: int = 4000000) -> str:
        """Output files of a finished prompt: absolute paths and /view URLs (local and tailnet). save=True copies them to
        ~/.config/ara_mcp/comfy_results/<prompt_id>/. include_base64=True inlines image bytes (capped)."""
        e = _history(prompt_id)
        imgs = _outputs_from_history(e) if e else []
        if not imgs:
            rp = _record_path(prompt_id)
            if rp.exists():
                imgs = json.loads(rp.read_text()).get("outputs") or []
        out = {"prompt_id": prompt_id, "status": (e or {}).get("status"), "outputs": imgs}
        if save and imgs:
            out["saved"] = _save_imgs(prompt_id, imgs, RESULTS / prompt_id)
        if include_base64:
            budget = max(0, min(int(max_base64_bytes), 12_000_000))
            for im in imgs:
                p = Path(im["path"])
                if p.is_file() and p.stat().st_size <= budget:
                    im["base64"] = base64.b64encode(p.read_bytes()).decode()
                    budget -= p.stat().st_size
                else:
                    im["base64_skipped"] = "missing or over byte budget"
        return _j(out, 20_000_000)

    @tool
    def comfy_render_graph(prompt_id: str = "", image_path: str = "", include_ui_workflow: bool = False, max_chars: int = 300000) -> str:
        """The exact final API graph that produced a render, plus a summary (per-sampler positive/negative prompt text,
        seeds, steps, cfg, sampler, size, LoRAs/models). Source order: Comfy history -> our saved record -> the PNG's
        embedded metadata. Give prompt_id, or image_path of a ComfyUI PNG (output/input/temp or comfy_results)."""
        res = {}
        if prompt_id:
            e = _history(prompt_id)
            if e and isinstance(e.get("prompt"), list) and len(e["prompt"]) > 2:
                g = e["prompt"][2]
                res = {"source": "comfy_history", "prompt_id": prompt_id, "graph": g, "outputs": _outputs_from_history(e)}
                extra = e["prompt"][3] if len(e["prompt"]) > 3 else {}
                if include_ui_workflow and isinstance(extra, dict):
                    res["ui_workflow"] = (extra.get("extra_pnginfo") or {}).get("workflow")
            else:
                rp = _record_path(prompt_id)
                if rp.exists():
                    r = json.loads(rp.read_text())
                    res = {"source": "ara_mcp_record", "prompt_id": prompt_id, "graph": r["prompt"],
                           "outputs": r.get("outputs"), "overrides_applied": r.get("overrides_applied")}
        if not res and image_path:
            p = Path(image_path).expanduser()
            if not _under(p, [COMFY_OUT, COMFY_IN, COMFY_TEMP, RESULTS, STATE / "photos"]) or not p.is_file():
                raise ValueError("image_path must be an existing file under ComfyUI output/input/temp or ~/.config/ara_mcp")
            ch = png_text_chunks(p)
            if "prompt" not in ch:
                return _j({"found": False, "note": "PNG has no embedded ComfyUI prompt", "keys": list(ch)})
            res = {"source": "png_metadata", "image_path": str(p), "graph": json.loads(ch["prompt"])}
            if include_ui_workflow and "workflow" in ch:
                res["ui_workflow"] = json.loads(ch["workflow"])
        if not res:
            return _j({"found": False, "note": "give a prompt_id still in Comfy history / our records, or an image_path"})
        res["summary"] = summarize_graph(res["graph"])
        return _j(res, max_chars)

    @tool
    def comfy_upload_image(image_base64: str, filename: str, overwrite: bool = False, subfolder: str = "") -> str:
        """Upload an image into ComfyUI's input folder (for LoadImage / ControlNet / IP-Adapter nodes). Returns the name to
        put in a LoadImage 'image' input."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}\.(png|jpg|jpeg|webp)", filename, re.I):
            raise ValueError("filename must be simple and end in png/jpg/jpeg/webp")
        if subfolder and not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", subfolder):
            raise ValueError("bad subfolder")
        data = base64.b64decode(image_base64, validate=True)
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (("overwrite", "true" if overwrite else "false"), ("type", "input"), ("subfolder", subfolder)):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{filename}"\r\n'
                     f'Content-Type: application/octet-stream\r\n\r\n'.encode() + data + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(f"{COMFY}/upload/image", data=b"".join(parts), method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read())
        name = (res.get("subfolder") + "/" if res.get("subfolder") else "") + res.get("name", filename)
        return _j({"uploaded": True, "loadimage_value": name, **res})

    @tool
    def comfy_free(unload_models: bool = True, free_memory: bool = True) -> str:
        """Ask ComfyUI to unload models / free VRAM (does not restart the ComfyUI process)."""
        _http("POST", "/free", {"unload_models": bool(unload_models), "free_memory": bool(free_memory)})
        return _j({"ok": True})

    @tool
    def comfy_ara_photo_graph(description: str = "", seed: int = -1) -> str:
        """Build (without submitting) the exact API graph ara_generate_photo would render for a description, with the
        shot plan. Edit it and send it through comfy_submit_prompt for full control."""
        import ara_photo
        plan = ara_photo.plan_shot(description)
        if plan.get("help"):
            return _j({"help": True, "plan": plan})
        s = int(plan["seed"]) if seed < 0 and plan.get("seed") is not None else (seed if seed >= 0 else random.randint(1, 2**31 - 1))
        if plan.get("control"):
            ara_photo._prepare_control(plan)
        g = ara_photo.build_graph(plan["prompt"], s, f"ara-mcp/ara_{time.strftime('%Y%m%d-%H%M%S')}", plan["negative"],
                                  plan["width"], plan["height"], plan["steps"], plan["lora"], plan["cfg"], plan.get("control"))
        return _j({"seed": s, "plan": plan, "prompt": g, "summary": summarize_graph(g)}, 300000)

    # ---------- Tailscale ----------
    @tool
    def tailscale_status(raw: bool = False) -> str:
        """Tailscale status of the Lenovo (debian): backend state, self node, peers (raw=True returns full JSON)."""
        st = _ts_status()
        if raw:
            return _j(st, 400000)
        peers = [_peer_row(p) for p in (st.get("Peer") or {}).values()]
        return _j({"backend": st.get("BackendState"), "version": st.get("Version"), "tailnet": (st.get("CurrentTailnet") or {}).get("Name"),
                   "magic_dns_suffix": st.get("MagicDNSSuffix"), "self": _peer_row(st.get("Self") or {}),
                   "peers_online": sum(1 for p in peers if p["online"]), "peers_total": len(peers),
                   "health": st.get("Health")})

    @tool
    def tailscale_ips() -> str:
        """This machine's Tailscale IPv4/IPv6 addresses and MagicDNS name."""
        st = _ts_status()
        return _j({"ips": st.get("TailscaleIPs"), "dns": (st.get("Self") or {}).get("DNSName"),
                   "hostname": (st.get("Self") or {}).get("HostName")})

    @tool
    def tailscale_peers(online_only: bool = True) -> str:
        """Tailscale peers (name, IPs, OS, online, relay/direct, last seen). online_only=False includes offline nodes."""
        st = _ts_status()
        peers = [_peer_row(p) for p in (st.get("Peer") or {}).values()]
        if online_only:
            peers = [p for p in peers if p["online"]]
        return _j(sorted(peers, key=lambda p: (not p["online"], p["name"] or "")))

    @tool
    def tailscale_ping(peer: str) -> str:
        """tailscale ping one peer (hostname or 100.x IP), 1 try, 5 s timeout."""
        if not re.fullmatch(r"[A-Za-z0-9.:-]{1,100}", peer):
            raise ValueError("bad peer")
        r = subprocess.run(["tailscale", "ping", "-c", "1", "--timeout", "5s", peer], capture_output=True, text=True, timeout=15)
        return _j({"rc": r.returncode, "out": (r.stdout + r.stderr).strip()[-1000:]})

    @tool
    def tailscale_check_comfy() -> str:
        """Check ComfyUI reachability on loopback and on the tailnet IP (port 8188), plus tailscale serve config."""
        res = {}
        for label, base in (("loopback", COMFY), ("tailnet", f"http://{TAILNET_IP}:8188")):
            t0 = time.time()
            try:
                s = _http("GET", "/system_stats", timeout=5, base=base)
                res[label] = {"url": base, "ok": True, "ms": int((time.time() - t0) * 1000),
                              "comfyui_version": (s.get("system") or {}).get("comfyui_version")}
            except Exception as e:
                res[label] = {"url": base, "ok": False, "error": str(e)[:200]}
        try:
            res["tailscale_serve"] = _ts("serve", "status").strip()
        except Exception as e:
            res["tailscale_serve"] = "error: " + str(e)[:200]
        if not res["tailnet"]["ok"]:
            res["note"] = ("dio-comfyui-local listens on 127.0.0.1 only, so the tailnet IP does not answer. Remote control works "
                           "through these MCP tools. To expose raw Comfy to the tailnet Byron can run (root): "
                           "sudo tailscale serve --bg --tcp 8188 tcp://127.0.0.1:8188")
        return _j(res)

    # ---------- SSH (restricted) ----------
    @tool
    def ssh_hosts() -> str:
        """Show the restricted-SSH policy: allowlisted hosts, verbs, readable units, units that may be started/stopped/restarted."""
        return _j({"key": str(SSH_KEY), "key_present": SSH_KEY.exists(), "log": str(SSH_LOG),
                   "hosts": {h: {**v, "read_units": READ_UNITS[h], "action_units": ACTION_UNITS[h]} for h, v in SSH_HOSTS.items()},
                   "verbs": sorted(VERBS), "hard_deny": DENY_RE.pattern,
                   "notes": ["no shell, no sudo; target enforces the same policy via forced command ara-ssh-gate",
                             "dio-comfyui-local: status/journal only (restart not allowed until Byron says so)"]})

    @tool
    def ssh_ping(host: str) -> str:
        """Check the restricted SSH path to a host (lenovo, acer, phone)."""
        return _j(ssh_run(host, ["ping"]))

    @tool
    def ssh_logs(host: str, unit: str, lines: int = 100) -> str:
        """Tail the user-journal of an allowlisted systemd user unit on a host (see ssh_hosts)."""
        return _j(ssh_run(host, ["journal", unit, str(max(1, min(int(lines), 2000)))]))

    @tool
    def ssh_processes(host: str, mode: str = "ps", limit: int = 40) -> str:
        """Process snapshot on a host: mode=ps (top CPU users) or top (one batch frame)."""
        if mode not in ("ps", "top"):
            raise ValueError("mode is ps or top")
        return _j(ssh_run(host, [mode, str(max(5, min(int(limit), 300)))]))

    @tool
    def ssh_gpu(host: str = "lenovo", full: bool = False) -> str:
        """nvidia-smi on a host: compact CSV (GPU, util, VRAM, temp, power, processes) or full=True for the full table."""
        return _j(ssh_run(host, ["gpu", "full" if full else "csv"]))

    @tool
    def ssh_unit(host: str, unit: str, action: str = "status") -> str:
        """systemd --user unit control on a host. action=status for any readable unit; start/stop/restart only for the
        action allowlist (lenovo: ara-bridge, ara-runtime, ara-mcp). dio-comfyui-local is status-only."""
        if action == "status":
            return _j(ssh_run(host, ["status", unit]))
        if action == "list":
            return _j(ssh_run(host, ["units"]))
        return _j(ssh_run(host, ["unit", action, unit], timeout=60))

    @tool
    def ssh_exec(host: str, cmd: str) -> str:
        """Run one allowlisted command on a host via the free key (exec verb). cmd is a single string (no shell metacharacters)."""
        parts = shlex.split(cmd)
        if not parts:
            raise ValueError("empty cmd")
        return _j(ssh_run(host, ["exec"] + parts))

    @tool
    def ssh_workflow_list(host: str = "lenovo") -> str:
        """List workflow JSON files in the host's allowlisted workflow folders (over restricted SSH)."""
        return _j(ssh_run(host, ["wf-list"]))

    @tool
    def ssh_workflow_get(host: str, root: str, path: str) -> str:
        """Read one workflow JSON file (root key + relative path from ssh_workflow_list) over restricted SSH."""
        return _j(ssh_run(host, ["wf-get", root, path], timeout=60))

    return names
