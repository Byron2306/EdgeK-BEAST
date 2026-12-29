"""Project release-pinned repository observations. Current gateway readings have separate sources."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from app.kernel.compute.grand_closure_g9 import verify_bundle_signature


def phase_evidence(root: Path):
    pins = json.loads(Path(__file__).with_name("phase-receipts.json").read_bytes())
    readings = Path(__file__).with_name("kernel-experiment-readings.json").read_bytes()
    readings_digest = hashlib.sha256(readings).hexdigest()
    if readings_digest != "7bab5f1c7d47496c673c398981b0aa462c8a3b04cea10d0555fb2cafc2da29fe":
        raise ValueError("Kernel experiment readings failed their release digest check")
    # Preserve the input bytes so the report can be independently reproduced.
    placement_file = Path(__file__).with_name("r7-pinned-placement.jsonl")
    placement_hash = "c675cee4786e3b8b0d1d2a53994553fe78fb10523098b41ada595168273317ba"
    placements = []
    try:
        placement_bytes = placement_file.read_bytes()
        if hashlib.sha256(placement_bytes).hexdigest() == placement_hash:
            for line in placement_bytes.splitlines():
                row = json.loads(line)
                if "case" in row:
                    closure = row["body"].get("closure", {})
                    placements.append({"executor": row["case"], "route": closure.get("selected_route"),
                                       "verified": closure.get("outcome_verified"), "http": row["status"],
                                       "wall_ms": row["wall_ns"] / 1e6, "request": row["request"],
                                       "closure": row["body"].get("closure_digest")})
    except (OSError, ValueError, KeyError):
        placements = []
    sources = {}
    docs = {}
    for name, pin in pins.items():
        path = root / pin["path"]
        try:
            raw = path.read_bytes()
            status = "matched" if hashlib.sha256(raw).hexdigest() == pin["sha256"] else "digest_mismatch"
            docs[name] = json.loads(raw) if status == "matched" else {}
        except (OSError, ValueError):
            status, docs[name] = "unavailable", {}
        sources[name] = {**pin, "status": status}
    def source(name):
        return pins[name]["path"] if docs[name] else None

    bundle = docs["closure"]
    signed = bool(bundle and bundle["validation"]["valid"] and verify_bundle_signature(bundle))
    gates, gate_docs = {}, {}
    for item in bundle.get("items", []):
        gate = item["gate"]
        try:
            raw = (root / "grand_closure" / item["relative_path"]).read_bytes()
            valid = signed and "sha256:" + hashlib.sha256(raw).hexdigest() == item["file_digest"]
            if valid:
                gate_docs[gate] = json.loads(raw)
        except (OSError, ValueError):
            valid = False
        gates[gate] = {"status": "PASS" if valid else "UNVERIFIED", "validated": valid,
                       "receipt": item["relative_path"], "receipt_digest": item["file_digest"],
                       "authority": item.get("authority"), "host": "repository evidence"}
    complete = signed and len(gate_docs) == 8
    gates["G9"] = {"status": "PASS" if complete else "UNVERIFIED", "validated": complete,
                   "receipt": source("closure"), "receipt_digest": bundle.get("signed_root_digest"),
                   "merkle_root": bundle.get("merkle_root"), "host": "repository evidence"}

    bpf, lab, xdp, prism, kv = (docs[k] for k in ("bpf", "sensorium", "xdp", "prism", "kv"))
    x2 = lab.get("x2", {})
    echo = xdp.get("result", {})
    historical_kv = {"status": "RECORDED" if kv.get("validated") else "UNREPORTED",
                     "cache_n": next((trial["cached"].get("cache_n") for trial in kv.get("trials", [])), None),
                     "authority": kv.get("authority"), "receipt": source("kv")}
    routes = {row["route"]: {"eligible": row.get("eligible"), "cost": row.get("cost_us"),
                             "digest": prism.get("receipt_digest")} for row in prism.get("alternatives", [])}
    trace = [{"message": row["route"], "status": "eligible" if row.get("eligible") else "ineligible",
              "cost": str(row["cost_us"]) + " µs"} for row in prism.get("alternatives", [])]
    g7 = gate_docs.get("G7", {})
    last = (g7.get("lifecycle_receipts") or [{}])[-1]
    profitable = next((c for c in g7.get("capsules", []) if c.get("role") == "profitable"), {})
    projections = {
        "grandClosure": ("closure", complete if bundle else None), "bpf": ("sensorium", lab.get("x1", {}).get("live_bpf_loaded")),
        "x2": ("sensorium", lab.get("validated")), "x3": ("xdp", xdp.get("validated")),
        "x4": ("local", docs["local"].get("reconstruction_verified")), "x5": ("governed", docs["governed"].get("reconstruction_verified")),
        "x6": ("peer", docs["peer"].get("reconstruction_verified")), "x7": ("nic", docs["nic"].get("live_production_nic_run")),
        "x8": ("prism", prism.get("reconstruction_verified")), "llamacpp": ("kv", kv.get("validated")),
    }
    events = [{"program": p["program"], "target": p["target"], "kind": p["kind"], "timestamp": "historical attachment"}
              for p in x2.get("programs_attached", [])]
    return {
        "source": "repository_evidence", "sources": sources, "generated_at": datetime.now(timezone.utc).isoformat(),
        "grandClosure": {"gates": gates},
        "computeFabric": {"placements": placements, "placementSource": "R7 release-gpu2.jsonl",
                          "placementSha256": placement_hash if placements else None, "selectedRoute": prism.get("selected_route"), "routes": routes, "decisionTrace": trace,
                          "receipt": source("prism"), "scope": "historical"},
        "liveFabric": {
            "experiments": json.loads(readings), "experiments_sha256": readings_digest,
            "events": events, "bpf": {"ready": bpf.get("load_ready"), "receipt": source("sensorium"),
                                      "recorded_load": lab.get("x1", {}).get("live_bpf_loaded")},
            "x2": {**x2, "receipt": source("sensorium"), "verified": lab.get("validated")},
            "xdp": {"mode": echo.get("mode"), "verified": xdp.get("validated"), "rx_packets": echo.get("packets_rx"),
                    "tx_packets": echo.get("packets_tx"), "completions": echo.get("tx_completions"),
                    "drops": echo.get("echo_drops"), "p50_us": echo.get("p50_latency_us"),
                    "p99_us": echo.get("p99_latency_us"), "receipt": source("xdp")},
            "transport": {}, "archivedKV": historical_kv, "sources": sources,
        },
        "sensorium": {"authority": lab.get("authority"), "recent_events": events},
        "providers": {"kv": {"llamacpp": historical_kv}},
        "economy": {"netSavings": prism.get("net_savings_us"), "transportBytesAvoided": docs["governed"].get("bytes_avoided"),
                    "breakEven": docs["governed"].get("break_even"), "preparationDebt": profitable.get("preparation_debt_ms"),
                    "creditEligible": profitable.get("credit_eligible")},
        "system": {"historicalPressure": last},
        "reality": {key: {"installed": docs["nic"].get("installed") if key == "x7" else None,
                          "ready": bpf.get("load_ready") if key == "bpf" else None,
                          "live": None, "verified": verified, "receipt": source(name)} for key, (name, verified) in projections.items()},
    }
