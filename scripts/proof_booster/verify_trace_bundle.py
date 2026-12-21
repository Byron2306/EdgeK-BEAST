#!/usr/bin/env python3
"""Standalone persisted trace verifier; intentionally does not import the producer."""
from __future__ import annotations
import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERIFIER_PATH = ROOT / "app" / "kernel" / "proof_booster" / "independent_verifier.py"
_spec = importlib.util.spec_from_file_location("beast_standalone_bundle_verifier", VERIFIER_PATH)
if _spec is None or _spec.loader is None:
    raise RuntimeError(f"cannot load independent verifier: {VERIFIER_PATH}")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
verify_bundle = _module.verify_bundle


def _emit(result: dict, *, seed: int, started: float, source: str, output: str) -> int:
    failed = int(not result.get("ok"))
    checks = max(1, int(result.get("events_checked") or 0) + 4)
    receipt = {
        "beast_object_type": "proof_booster_script_receipt",
        "seed": seed,
        "counts": {"checks": checks, "passed": checks - failed, "failed": failed},
        "ok": failed == 0,
        "duration_seconds": round(time.monotonic() - started, 6),
        "exit_code": failed,
        "verification": result,
        "source": source,
        "output": output,
    }
    print(json.dumps(receipt, sort_keys=True, indent=2))
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description="Independently recheck a persisted BEAST canonical trace bundle")
    parser.add_argument("--events", required=True, help="path to canonical trace bundle JSON")
    parser.add_argument("--output", default="", help="optional path for verification result JSON")
    parser.add_argument("--seed", type=int, default=17, help="receipt seed (does not affect verification)")
    args = parser.parse_args()
    started = time.monotonic()
    try:
        bundle = json.loads(Path(args.events).read_text(encoding="utf-8"))
        result = verify_bundle(bundle)
        if args.output:
            target = Path(args.output)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return _emit(result, seed=args.seed, started=started, source=args.events, output=args.output)
    except Exception as exc:
        failure = {"ok": False, "events_checked": 0, "errors": [{"reason": "verifier_error", "detail": f"{type(exc).__name__}: {exc}"}]}
        return _emit(failure, seed=args.seed, started=started, source=args.events, output=args.output)


if __name__ == "__main__":
    raise SystemExit(main())
