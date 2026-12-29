"""Collect non-mutating host observations. Report the checked scope and provenance."""
import hashlib
import json
import os
import platform
from datetime import datetime, timezone
from pathlib import Path
from subprocess import SubprocessError, check_output

root = Path(__file__).resolve().parents[2]


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def historical_reboot():
    recorded = {}
    hashes = {"preboot":"8f8c3854bd684b0c9fc9d87b387d09b97941e498d316d20adbdcbbfc25c3caa0",
              "receipt":"de74baa94f56fafe29a36754040f9968e1e8da4b388874b7fed0e169793ff0b4",
              "recurrence":"85609f6f9c0dcfb3331f1475de123f6524f87791f483e759544a18632c339b60"}
    for kind, digest in hashes.items():
        name = f"docs/evidence/reboot-continuity-{kind}-2026-07-15.json"
        data = check_output(["git", "show", f"HEAD:{name}"], cwd=root)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Historical continuity digest mismatch")
        recorded[kind] = json.loads(data)
    receipt = recorded["receipt"]
    if (receipt["preboot_witness_digest"] != recorded["preboot"]["witness_digest"] or
            receipt["recurrence_receipt_digest"] != recorded["recurrence"]["receipt_digest"] or
            receipt["verified"] is not True or not all(v is True for v in receipt["checks"].values())):
        raise ValueError("Historical continuity receipts do not correspond")
    return {"date":"2026-07-15", "boot":receipt["new_boot_id"], "sha256":hashes["receipt"],
            "checks":len(receipt["checks"])}


release = platform.release()
vrf = Path("/lib/modules") / release / "kernel/drivers/net"
mounts = read("/proc/self/mountinfo") or ""
damon = Path("/sys/kernel/mm/damon/admin/kdamonds")
count = read(damon / "nr_kdamonds")
try:
    with open("/proc/kallsyms") as symbols:
        xsk = any(line.split()[2:3] == ["xsk_proto"] for line in symbols)
except OSError:
    xsk = False
caps = {
    "sched_ext": "Scheduler interface exposed" if Path("/sys/kernel/sched_ext").is_dir() else "No scheduler interface exposed",
    "vrf": "Module loaded" if Path("/sys/module/vrf").exists() else "Module installed, unloaded" if list(vrf.glob("vrf.ko*")) else "Module unobserved",
    "resctrl": "Filesystem mounted" if " - resctrl " in mounts else "Kernel supports filesystem, unmounted" if "resctrl" in (read("/proc/filesystems") or "").split() else "Support unobserved",
    "damon": f"{count} monitoring daemons" if count is not None else "Admin interface present, daemon count unreadable" if damon.is_dir() else "Admin interface unobserved",
    "af_xdp": "Kernel socket implementation present, attachment unmeasured" if xsk else "Socket implementation unconfirmed",
}
continuity = Path(os.environ.get("XDG_STATE_HOME", Path.home()/".local/state")) / "beast/reboot-continuity"
try:
    unit = check_output(["systemctl", "show", "beast-socket-guardian.service", "-p", "ActiveState", "-p", "SubState"],
                        text=True, timeout=2).splitlines()
    guardian = dict(row.split("=", 1) for row in unit if "=" in row)
except (OSError, SubprocessError):
    guardian = {}
agent_runs = Path(os.environ.get("BEAST_OPERATOR_STATE", Path.home()/"GitHub/EdgeK-BEAST/.beast")) / "agent_runs"
damping = {}
for lane in ("ollama", "nim"):
    file = agent_runs / f"{lane}_route_damping.json"
    try:
        scores = json.loads(file.read_bytes())
        damping[lane] = [{"route":key, "penalty":float(row["penalty"]), "at":float(row["updated_at"])}
                         for key, row in scores.items()]
    except (OSError, ValueError, KeyError, TypeError):
        damping[lane] = None
try:
    archive = historical_reboot()
except (OSError, ValueError, KeyError, SubprocessError):
    archive = None
print(json.dumps({"provider_damping":damping, "guardian_unit":guardian, "boot":read("/proc/sys/kernel/random/boot_id"), "kernel":release, "captured_at":datetime.now(timezone.utc).isoformat(),
                  "capabilities":caps, "witness_file":(continuity/"preboot.json").is_file(), "receipt_file":(continuity/"receipt.json").is_file(),
                  "continuity_directory":str(continuity), "archived_reboot":archive}))
