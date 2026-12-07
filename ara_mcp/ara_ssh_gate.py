#!/usr/bin/env python3
"""ara-ssh-gate: forced command for the ara-mcp SSH key (t432u, 2026-12-07).

authorized_keys entry (one line):
  restrict,command="/usr/bin/python3 ~/.local/bin/ara-ssh-gate --host lenovo" ssh-ed25519 AAAA... ara-mcp@debian
Only the verbs below run; anything else is refused. No shell, no sudo, no arbitrary paths.
Every call is logged to ~/.local/state/ara-ssh-gate.log.
"""
import json, os, re, shlex, subprocess, sys, time
from pathlib import Path

HOME = Path.home()
DENY_RE = re.compile(r"arda|seraph|ollama|litellm|pictora|lilith|bpf|8101|42153", re.I)
POLICY = {
    "lenovo": {
        "read_units": ["ara-bridge", "ara-runtime", "ara-mcp", "ara-tts", "ara-mcp-tunnel", "dio-comfyui-local"],
        "action_units": ["ara-bridge", "ara-runtime", "ara-mcp"],
        "wf_roots": {
            "comfy_user": "/data/byron/lilith-local/runtime/ComfyUI/user/default/workflows",
            "ara_runtime": str(HOME / "EdgeK-BEAST/ara_mcp/ara_runtime/workflows"),
            "krea2_node": "/data/byron/lilith-local/runtime/ComfyUI/custom_nodes/ComfyUI-Krea2-Ostris-Edit/workflow",
            "nsfw_prompt_node": "/data/byron/lilith-local/runtime/ComfyUI/custom_nodes/ComfyUI-NSFW-Prompt/workflows",
            "lilith_worker": "/data/byron/lilith-local/atelier-reconstruction/worker/workflows",
            "lilith_local_space": "/data/byron/lilith-local/lilith-local-space/workflows",
            "ara_renders": str(HOME / ".config/ara_mcp/comfy_renders"),
        },
    },
    "acer": {"read_units": [], "action_units": [], "wf_roots": {}},
    "phone": {"read_units": [], "action_units": [], "wf_roots": {}},
}
ARG_RE = re.compile(r"[A-Za-z0-9_.@:/+=,-]{1,300}")


def log(host, argv, result):
    p = HOME / ".local/state"
    p.mkdir(parents=True, exist_ok=True)
    with open(p / "ara-ssh-gate.log", "a") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "host": host, "argv": argv,
                            "from": os.environ.get("SSH_CLIENT", "").split(" ")[0], "result": result}) + "\n")


def deny(host, argv, why):
    log(host, argv, "denied: " + why)
    print("DENIED: " + why, file=sys.stderr)
    sys.exit(126)


def run(cmd, limit_lines=None, timeout=40):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, "SYSTEMD_PAGER": "", "PAGER": "cat"})
    except FileNotFoundError:
        print(f"{cmd[0]}: not installed", file=sys.stderr)
        return 127
    out = r.stdout
    if limit_lines:
        out = "\n".join(out.splitlines()[:limit_lines]) + "\n"
    sys.stdout.write(out)
    sys.stderr.write(r.stderr[-4000:])
    return r.returncode


def main():
    host = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--host" else "unknown"
    pol = POLICY.get(host)
    raw = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    try:
        argv = shlex.split(raw)
    except ValueError:
        deny(host, [raw[:200]], "unparseable")
    if pol is None:
        deny(host, argv, "unknown host profile")
    if not argv:
        deny(host, argv, "no command (interactive shells are not allowed)")
    if any(not ARG_RE.fullmatch(a) or ".." in a for a in argv):
        deny(host, argv, "argument rejected")
    v, a = argv[0], argv[1:]
    num = lambda i, d, lo, hi: max(lo, min(int(a[i]), hi)) if len(a) > i and a[i].isdigit() else d
    if v == "ping":
        log(host, argv, "ok")
        print(json.dumps({"ok": True, "host": host, "hostname": os.uname().nodename, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}))
        return 0
    if v == "ps":
        log(host, argv, "ok")
        return run(["ps", "-eo", "pid,ppid,user,%cpu,%mem,rss,etime,comm,args", "--sort=-%cpu", "--cols", "220"], num(0, 40, 5, 300) + 1)
    if v == "top":
        log(host, argv, "ok")
        return run(["top", "-b", "-n", "1", "-w", "200"], num(0, 40, 5, 300) + 7)
    if v == "gpu":
        log(host, argv, "ok")
        if a and a[0] == "full":
            return run(["nvidia-smi"])
        rc = run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                  "--format=csv"])
        run(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv"])
        return rc
    if v in ("journal", "status"):
        if not a or a[0] not in pol["read_units"]:
            deny(host, argv, f"unit not readable here: {pol['read_units']}")
        log(host, argv, "ok")
        if v == "journal":
            return run(["journalctl", "--user", "-u", a[0], "-n", str(num(1, 100, 1, 2000)), "--no-pager", "-o", "short-iso"])
        return run(["systemctl", "--user", "status", a[0], "--no-pager", "-n", "0", "-l"])
    if v == "units":
        log(host, argv, "ok")
        units = pol["read_units"]
        return run(["systemctl", "--user", "list-units", "--all", "--no-pager", "--plain"] + [u + ".service" for u in units]) if units else 0
    if v == "unit":
        if len(a) != 2 or a[0] not in ("start", "stop", "restart"):
            deny(host, argv, "usage: unit start|stop|restart <unit>")
        if a[1] not in pol["action_units"] or DENY_RE.search(a[1]):
            deny(host, argv, f"unit action not allowed; allowed: {pol['action_units']}")
        log(host, argv, "ok")
        return run(["systemctl", "--user", a[0], "--no-block", a[1] + ".service"])
    if v == "wf-list":
        log(host, argv, "ok")
        out = {}
        for k, root in pol["wf_roots"].items():
            r = Path(root)
            out[k] = {"root": root, "files": sorted(str(p.relative_to(r)) for p in r.rglob("*.json") if p.is_file())[:500] if r.is_dir() else []}
        print(json.dumps(out))
        return 0
    if v == "wf-get":
        if len(a) != 2 or a[0] not in pol["wf_roots"]:
            deny(host, argv, "usage: wf-get <root> <relative.json>")
        root = Path(pol["wf_roots"][a[0]]).resolve()
        p = (root / a[1]).resolve()
        try:
            p.relative_to(root)
        except ValueError:
            deny(host, argv, "path escapes root")
        if p.suffix != ".json" or not p.is_file() or p.stat().st_size > 16_000_000:
            deny(host, argv, "not a readable workflow json")
        log(host, argv, "ok")
        sys.stdout.write(p.read_text())
        return 0
    if v == "exec":
        if not a:
            deny(host, argv, "usage: exec <command...>")
        log(host, argv, "ok")
        return run(a, timeout=120)
        deny(host, argv, "verb not allowed")


if __name__ == "__main__":
    sys.exit(main() or 0)
