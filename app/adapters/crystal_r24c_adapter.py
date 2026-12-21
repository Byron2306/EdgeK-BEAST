"""Thin adapter from EdgeK-BEAST to the ARDA Gen18 Crystal Compute / R24C native bridge.

The bridge module beast_crystal_r24c (plus libgraph_r24.so, libarda_gen18_abi.so
and split.bin) is installed on Valinor under
/usr/local/libexec/arda/foedus/gen18/r24 and exposed to the BEAST venv through
arda_crystal_r24c.pth. It is imported lazily and every failure is converted
into a structured status, so hosts and CI runners without the native install
keep working unchanged.

Environment gates:
  BEAST_CRYSTAL_R24C_DISABLE=1   force the adapter to report the bridge as disabled
  BEAST_CRYSTAL_R24C_BRIDGE     explicit path to a beast_crystal_r24c.py to load
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import threading
import time
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Optional, Tuple

BRIDGE_MODULE = "beast_crystal_r24c"
DEFAULT_BRIDGE_DIR = Path("/usr/local/libexec/arda/foedus/gen18/r24")
STATUS_SCHEMA = "beast.crystal_r24c.status.v1"
VERIFY_SCHEMA = "beast.crystal_r24c.verify.v1"

_lock = threading.Lock()
_cached: Optional[Tuple[Optional[ModuleType], Dict[str, Any]]] = None


def _disabled() -> bool:
    return os.environ.get("BEAST_CRYSTAL_R24C_DISABLE", "").strip().lower() in {"1", "true", "yes", "on"}


def _load_bridge() -> Tuple[Optional[ModuleType], Dict[str, Any]]:
    """Return (module, info). module is None when the bridge cannot be loaded."""
    if _disabled():
        return None, {"reason": "disabled_by_env", "detail": "BEAST_CRYSTAL_R24C_DISABLE is set"}

    explicit = os.environ.get("BEAST_CRYSTAL_R24C_BRIDGE", "").strip()
    candidates = [Path(explicit)] if explicit else [DEFAULT_BRIDGE_DIR / f"{BRIDGE_MODULE}.py"]

    try:
        module = importlib.import_module(BRIDGE_MODULE)
        return module, {"source": "import", "module_path": getattr(module, "__file__", None)}
    except Exception as exc:  # ImportError, or a broken bridge raising at import
        import_error = f"{type(exc).__name__}: {exc}"

    for path in candidates:
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location(BRIDGE_MODULE, path)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules.setdefault(BRIDGE_MODULE, module)
            spec.loader.exec_module(module)
            return module, {"source": "path", "module_path": str(path)}
        except Exception as exc:
            return None, {"reason": "bridge_load_failed", "detail": f"{type(exc).__name__}: {exc}", "module_path": str(path)}

    return None, {
        "reason": "bridge_module_unavailable",
        "detail": import_error,
        "searched": [str(p) for p in candidates],
    }


def get_bridge(refresh: bool = False) -> Tuple[Optional[ModuleType], Dict[str, Any]]:
    global _cached
    with _lock:
        if _cached is None or refresh or _disabled():
            _cached = _load_bridge()
        return _cached


def reset_cache() -> None:
    """Forget the cached bridge lookup (used by tests)."""
    global _cached
    with _lock:
        _cached = None


def _native_artifacts(module: ModuleType) -> Tuple[bool, Dict[str, Any]]:
    resolver = getattr(module, "resolve_r24_paths", None)
    if resolver is None:
        return False, {"reason": "bridge_api_mismatch", "detail": "resolve_r24_paths missing"}
    try:
        paths = resolver()
    except Exception as exc:
        return False, {"reason": "native_artifacts_unavailable", "detail": f"{type(exc).__name__}: {exc}"}
    return True, {k: str(v) for k, v in dict(paths).items()}


def r24c_status() -> Dict[str, Any]:
    """Cheap availability probe: never raises, never runs the native self-test."""
    started = time.perf_counter()
    module, info = get_bridge()
    result: Dict[str, Any] = {
        "schema": STATUS_SCHEMA,
        "beast_object_type": "crystal_r24c_status",
        "bridge_module": BRIDGE_MODULE,
    }
    if module is None:
        result.update({"available": False, "native_ready": False, **info})
    else:
        ready, artifacts = _native_artifacts(module)
        result.update({
            "available": True,
            "native_ready": ready,
            "bridge": info,
            "bridge_api": sorted(
                name for name in ("self_test", "bind_r24c_envelope", "verify_r24c_envelope", "QuorumStateABI")
                if hasattr(module, name)
            ),
        })
        if ready:
            result["artifacts"] = artifacts
        else:
            result.update(artifacts)
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
    return result


def r24c_verify() -> Dict[str, Any]:
    """Run the bridge's non-destructive native self-test (libgraph_r24 sweeps,
    selective/dense parity, 56-byte C ABI quorum verify, R24C envelope bind/verify).
    Never raises; unavailable hosts get a structured unavailable result."""
    started = time.perf_counter()
    status = r24c_status()
    result: Dict[str, Any] = {
        "schema": VERIFY_SCHEMA,
        "beast_object_type": "crystal_r24c_verify",
        "status": status,
    }
    if not status.get("available") or not status.get("native_ready"):
        result.update({"ok": False, "outcome": "unavailable"})
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
        return result

    module, _ = get_bridge()
    self_test = getattr(module, "self_test", None)
    if self_test is None:
        result.update({"ok": False, "outcome": "bridge_api_mismatch", "detail": "self_test missing"})
    else:
        t0 = time.perf_counter()
        try:
            receipt = self_test()
            result.update({
                "ok": bool(receipt.get("ok")),
                "outcome": "pass" if receipt.get("ok") else "fail",
                "native_elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                "receipt": receipt,
            })
        except Exception as exc:
            result.update({
                "ok": False,
                "outcome": "fail",
                "native_elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                "error": f"{type(exc).__name__}: {exc}",
            })
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
    return result

