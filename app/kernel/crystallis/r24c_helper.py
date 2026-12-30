"""Least-privilege unprivileged Unix-socket helper for ARDA R24C native ABI.

Instead of broadly bind-mounting host ARDA directories into an IDE or gateway
container, this helper runs unprivileged with minimal read-only inputs (the 5
R24C files only), dropped capabilities, read-only rootfs, and NoNewPrivileges,
exposing ONLY two strictly-validated read-only JSON-RPC operations over AF_UNIX:
  - {"op": "status"}
  - {"op": "verify", "generation": 21, "boot_id": "..."}
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

DEFAULT_R24C_DIR = Path("/usr/local/libexec/arda/foedus/gen18/r24")
MAX_FRAME_BYTES = 65536
ALLOWED_OPS = frozenset({"status", "verify"})
REQUIRED_R24C_FILES = (
    "beast_crystal_r24c.py",
    "identity_r24c.py",
    "libarda_gen18_abi.so",
    "libgraph_r24.so",
    "split.bin",
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_r24c_module(r24_dir: Path) -> Any:
    bridge_py = r24_dir / "beast_crystal_r24c.py"
    if not bridge_py.is_file():
        raise FileNotFoundError(f"missing {bridge_py}")
    r24_str = str(r24_dir)
    if r24_str not in sys.path:
        sys.path.insert(0, r24_str)
    spec = importlib.util.spec_from_file_location("beast_crystal_r24c", bridge_py)
    if spec is None or spec.loader is None:
        raise RuntimeError("failed to construct import spec for beast_crystal_r24c")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["beast_crystal_r24c"] = mod
    spec.loader.exec_module(mod)
    return mod



# ---------------------------------------------------------------------------
# Real native C ABI execution (fail-closed).
#
# Mirrors the R24C stage of the BEAST<->ARDA GEN21 gauntlet
# (gauntlet_beast_arda_gen21.py, stage_f_live_arda_gen21_integration) and the
# wrapper's own self_test():
#   * libgraph_r24.so  : sweep(mode 0/1/2) over split.bin, make_graph (selective
#                        + dense), apply_batch on a fixed op batch, snapshot_json,
#                        release_graph -- results compared with the NAND
#                        reference and pinned graph roots.
#   * libarda_gen18_abi.so : verify_quorum_state_bytes on a 56-byte
#                        arda_quorum_state_v1 bound to generation 21 and the
#                        live boot_id (expect rc 0), plus the gauntlet's
#                        negative controls (wrong boot_id rc < 0, generation 20
#                        rc -5, expired state rc -7).
# Everything runs in-process via ctypes through beast_crystal_r24c.py, with the
# library paths pinned to the helper's own read-only r24_dir. No child processes,
# no writes, no network.
# ---------------------------------------------------------------------------

ZERO_BOOT_ID = "00000000-0000-0000-0000-000000000000"
NAND_SWEEP_SHA256 = "ed273dcd8d3f8984f76c9e25580f60b38977b03af5698416a4ff676134fd6732"
GRAPH_N = 32
GRAPH_INITIAL_ROOT = "8044c095db5f7fbed7d873dd5c57e0cb5fbaec77a20755b0a545505baca8f9be"
GRAPH_POST_BATCH_ROOT = "6cf94e9405ba7ccb90b8f5ad2d018aa31fa6f7d54335aa70c38649b755755ee9"
GRAPH_BATCH_OPS = ((0, 0, 0x3C, 0), (0, 2, 0x0F, 0), (1, 5, 0, 0), (2, 7, 1, 3))
GRAPH_SELECTIVE_DIRTY = 31
GRAPH_DENSE_DIRTY = GRAPH_N
QUORUM_TTL_NS = 600_000_000_000
QUORUM_EXPIRED_OFFSET_NS = 700_000_000_000


class NativeABIError(RuntimeError):
    """Raised when the native R24C ABI cannot be loaded or called."""


def _boottime_ns() -> int:
    # arda_quorum_state_v1 timestamps are CLOCK_BOOTTIME based.
    return int(time.clock_gettime_ns(time.CLOCK_BOOTTIME))


def execute_native_r24c_abi(mod: Any, r24_dir: Path, live_boot: str) -> Dict[str, Any]:
    """Execute the real R24C native ABI on fixed inputs and check every result.

    Returns a report dict with verified True only if every native call was made
    and every result matched its expectation. Raises NativeABIError if the
    libraries or wrapper entry points cannot be loaded or called.
    """
    graph_so = r24_dir / "libgraph_r24.so"
    abi_so = r24_dir / "libarda_gen18_abi.so"
    split_bin = r24_dir / "split.bin"
    for attr in ("CrystalGraphEngine", "QuorumStateABI", "QuorumStateV1", "snapshot_root_sha256"):
        if not hasattr(mod, attr):
            raise NativeABIError(f"beast_crystal_r24c lacks {attr}")
    try:
        engine = mod.CrystalGraphEngine(graph_so, split_bin)
        abi = mod.QuorumStateABI(abi_so)
    except Exception as exc:
        raise NativeABIError(f"native library load failed: {type(exc).__name__}: {exc}") from exc

    called: List[str] = []
    checks: Dict[str, Any] = {}
    mismatches: List[str] = []

    def expect(name: str, actual: Any, expected: Any) -> None:
        ok = actual == expected
        checks[name] = {"actual": actual, "expected": expected, "match": ok}
        if not ok:
            mismatches.append(name)

    try:
        # 1. libgraph_r24.sweep over the pinned split table, modes 0/1/2.
        ref = bytes(255 ^ (a & b) for a in range(256) for b in range(256))
        expect("nand_reference_sha256", hashlib.sha256(ref).hexdigest(), NAND_SWEEP_SHA256)
        for mode in (0, 1, 2):
            out = bytes(engine.sweep(mode))
            called.append(f"libgraph_r24.so:sweep(mode={mode})")
            expect(f"sweep_mode_{mode}_len", len(out), 65536)
            expect(f"sweep_mode_{mode}_sha256", hashlib.sha256(out).hexdigest(), NAND_SWEEP_SHA256)
            expect(f"sweep_mode_{mode}_equals_nand_reference", out == ref, True)

        # 2. Fixed 32-node graph, selective vs dense, fixed batch.
        n = GRAPH_N
        parents: List[int] = [-1, -1, -1, -1, -1, -1]
        for i in range(3, n):
            parents.extend([(i - 1) % i, (i - 2) % i])
        enabled = [1] * n
        inputs = [0xAA, 0x55, 0xF0]
        g_sel = engine.create_graph(n, parents, enabled, inputs, select=1, mode=2)
        called.append("libgraph_r24.so:make_graph(select=1,mode=2)")
        try:
            g_den = engine.create_graph(n, parents, enabled, inputs, select=0, mode=0)
            called.append("libgraph_r24.so:make_graph(select=0,mode=0)")
            try:
                s_sel = g_sel.snapshot()
                s_den = g_den.snapshot()
                called.append("libgraph_r24.so:snapshot_json(initial)")
                expect("graph_initial_selective_equals_dense", s_sel == s_den, True)
                expect("graph_initial_root", mod.snapshot_root_sha256(s_sel), GRAPH_INITIAL_ROOT)
                ops = [tuple(o) for o in GRAPH_BATCH_OPS]
                d_sel = int(g_sel.apply_batch(ops)[0])
                d_den = int(g_den.apply_batch(ops)[0])
                called.append("libgraph_r24.so:apply_batch(selective)")
                called.append("libgraph_r24.so:apply_batch(dense)")
                expect("graph_selective_dirty_count", d_sel, GRAPH_SELECTIVE_DIRTY)
                expect("graph_dense_dirty_count", d_den, GRAPH_DENSE_DIRTY)
                s_sel2 = g_sel.snapshot()
                s_den2 = g_den.snapshot()
                called.append("libgraph_r24.so:snapshot_json(post_batch)")
                expect("graph_post_batch_selective_equals_dense", s_sel2 == s_den2, True)
                expect("graph_post_batch_root", mod.snapshot_root_sha256(s_sel2), GRAPH_POST_BATCH_ROOT)
            finally:
                g_den.close()
                called.append("libgraph_r24.so:release_graph(dense)")
        finally:
            g_sel.close()
            called.append("libgraph_r24.so:release_graph(selective)")

        # 3. libarda_gen18_abi.verify_quorum_state_bytes, bound to gen 21 + live boot.
        now_ns = _boottime_ns()
        qs = mod.QuorumStateV1(
            updated_boottime_ns=now_ns,
            expires_boottime_ns=now_ns + QUORUM_TTL_NS,
            active_generation=21,
            boot_id=live_boot,
            abi_version=1,
            quorum_ok=1,
            approvals_count=2,
            max_vote_age_s=2,
        )
        raw_qs = qs.to_bytes()
        expect("quorum_state_bytes_len", len(raw_qs), 56)
        sym = "libarda_gen18_abi.so:verify_quorum_state_bytes"

        ok_live, rc_live, msg_live = abi.verify_bytes(
            raw_qs, now_ns=now_ns, expected_generation=21, expected_boot_id=live_boot
        )
        called.append(f"{sym}(gen=21,live_boot)")
        expect("quorum_live_gen21_boot_rc", int(rc_live), 0)
        expect("quorum_live_gen21_boot_ok", bool(ok_live), True)

        ok_wb, rc_wb, msg_wb = abi.verify_bytes(
            raw_qs, now_ns=now_ns, expected_generation=21, expected_boot_id=ZERO_BOOT_ID
        )
        called.append(f"{sym}(gen=21,wrong_boot)")
        expect("quorum_wrong_boot_rejected", (not ok_wb) and int(rc_wb) < 0, True)

        ok_wg, rc_wg, msg_wg = abi.verify_bytes(
            raw_qs, now_ns=now_ns, expected_generation=20, expected_boot_id=live_boot
        )
        called.append(f"{sym}(gen=20,live_boot)")
        expect("quorum_wrong_generation_rc", int(rc_wg), -5)

        ok_exp, rc_exp, msg_exp = abi.verify_bytes(
            raw_qs, now_ns=now_ns + QUORUM_EXPIRED_OFFSET_NS, expected_generation=21, expected_boot_id=live_boot
        )
        called.append(f"{sym}(gen=21,expired)")
        expect("quorum_expired_rc", int(rc_exp), -7)
    except NativeABIError:
        raise
    except Exception as exc:
        raise NativeABIError(f"native ABI call failed: {type(exc).__name__}: {exc}") from exc

    return {
        "executed": bool(called),
        "verified": bool(called) and not mismatches,
        "called_symbols": called,
        "loaded_symbols": sorted({c.split("(")[0] for c in called}),
        "checks": checks,
        "mismatches": mismatches,
        "quorum_state": {
            "bytes": len(raw_qs),
            "sha256": hashlib.sha256(raw_qs).hexdigest(),
            "active_generation": 21,
            "boot_id": live_boot,
            "live": {"ok": bool(ok_live), "rc": int(rc_live), "msg": str(msg_live)},
            "wrong_boot_id": {"ok": bool(ok_wb), "rc": int(rc_wb), "msg": str(msg_wb)},
            "wrong_generation_20": {"ok": bool(ok_wg), "rc": int(rc_wg), "msg": str(msg_wg)},
            "expired": {"ok": bool(ok_exp), "rc": int(rc_exp), "msg": str(msg_exp)},
        },
        "libraries": {"graph": str(graph_so), "abi": str(abi_so), "split_table": str(split_bin)},
    }


def handle_r24c_request(
    req: Mapping[str, Any],
    *,
    r24_dir: Path = DEFAULT_R24C_DIR,
) -> Dict[str, Any]:
    """Handle one strictly-validated read-only R24C request (fail-closed)."""
    t0 = time.perf_counter()
    if not isinstance(req, Mapping):
        return {"ok": False, "reason": "INVALID_REQUEST_TYPE"}
    op = str(req.get("op") or "").strip()
    if op not in ALLOWED_OPS:
        return {"ok": False, "reason": "OPERATION_NOT_ALLOWED", "op": op}

    digests: Dict[str, str] = {}
    missing = []
    for fname in REQUIRED_R24C_FILES:
        fp = r24_dir / fname
        if fp.is_file():
            digests[fname] = _sha256_file(fp)
        else:
            missing.append(fname)

    if missing:
        return {
            "ok": False,
            "available": False,
            "native_ready": False,
            "reason": "R24C_ARTIFACTS_MISSING",
            "missing": missing,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    try:
        mod = _load_r24c_module(r24_dir)
    except Exception as exc:
        return {
            "ok": False,
            "available": False,
            "native_ready": False,
            "reason": "BRIDGE_LOAD_FAILED",
            "detail": f"{type(exc).__name__}: {exc}",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    if op == "status":
        return {
            "ok": True,
            "schema": "beast.crystal_r24c.helper_status.v1",
            "available": True,
            "native_ready": True,
            "least_privilege_helper": True,
            "artifacts_sha256": digests,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    # op == "verify": exercise real native libarda_gen18_abi.so via beast_crystal_r24c
    expected_gen = int(req.get("generation", 21))
    expected_boot = str(req.get("boot_id") or "").strip()
    live_boot = ""
    boot_path = Path("/proc/sys/kernel/random/boot_id")
    if boot_path.is_file():
        live_boot = boot_path.read_text(encoding="utf-8").strip()
    if expected_boot and live_boot and expected_boot != live_boot:
        return {
            "ok": False,
            "reason": "BOOT_ID_MISMATCH",
            "expected_boot_id": expected_boot,
            "live_boot_id": live_boot,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }
    if expected_gen != 21:
        return {
            "ok": False,
            "reason": "GENERATION_MISMATCH",
            "expected_generation": expected_gen,
            "required_generation": 21,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }
    # Execute the real native C ABI (libgraph_r24.so + libarda_gen18_abi.so) on
    # fixed inputs and compare with pinned expectations. Fail closed.
    if not live_boot:
        return {
            "ok": False,
            "available": True,
            "native_ready": False,
            "reason": "NATIVE_ABI_UNVERIFIED",
            "detail": "live boot_id unavailable; cannot bind native quorum-state call",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }
    try:
        native_abi = execute_native_r24c_abi(mod, r24_dir, live_boot)
    except Exception as exc:
        return {
            "ok": False,
            "available": True,
            "native_ready": False,
            "native_abi_executed": False,
            "reason": "NATIVE_ABI_CALL_FAILED",
            "detail": f"{type(exc).__name__}: {exc}",
            "generation": expected_gen,
            "boot_id": live_boot,
            "artifacts_sha256": digests,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }
    if not native_abi.get("executed") or not native_abi.get("called_symbols") or not native_abi.get("verified"):
        return {
            "ok": False,
            "available": True,
            "native_ready": False,
            "native_abi_executed": bool(native_abi.get("executed")),
            "reason": "NATIVE_ABI_UNVERIFIED",
            "mismatches": native_abi.get("mismatches", []),
            "generation": expected_gen,
            "boot_id": live_boot,
            "artifacts_sha256": digests,
            "native_abi": native_abi,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }
    return {
        "ok": True,
        "schema": "beast.crystal_r24c.helper_verify.v2",
        "available": True,
        "native_ready": True,
        "native_abi_executed": True,
        "native_abi_verified": True,
        "generation": expected_gen,
        "boot_id": live_boot,
        "artifacts_sha256": digests,
        "called_symbols": native_abi["called_symbols"],
        "native_probe": {
            "loaded_symbols": native_abi["loaded_symbols"],
            "called_symbols": native_abi["called_symbols"],
        },
        "native_abi": native_abi,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


class R24CHelperServer:
    """Narrow unprivileged AF_UNIX JSON-RPC server for R24C read-only status/verify."""

    def __init__(self, socket_path: Path, *, r24_dir: Path = DEFAULT_R24C_DIR) -> None:
        self.socket_path = Path(socket_path)
        self.r24_dir = Path(r24_dir)
        self._stop = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None

    def start_background(self) -> None:
        if self.socket_path.exists():
            self.socket_path.unlink()
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        srv.listen(16)
        srv.settimeout(0.2)
        self._sock = srv
        self._thread = threading.Thread(target=self._serve_loop, name="r24c-helper", daemon=True)
        self._thread.start()

    def _serve_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2.0)
                try:
                    raw = conn.recv(MAX_FRAME_BYTES + 1)
                    if not raw or len(raw) > MAX_FRAME_BYTES:
                        resp = {"ok": False, "reason": "FRAME_SIZE_EXCEEDED"}
                    else:
                        req = json.loads(raw.decode("utf-8"))
                        resp = handle_r24c_request(req, r24_dir=self.r24_dir)
                except Exception as exc:
                    resp = {"ok": False, "reason": "BAD_REQUEST", "detail": f"{type(exc).__name__}: {exc}"}
                try:
                    conn.sendall(json.dumps(resp, sort_keys=True).encode("utf-8") + b"\n")
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass


def query_r24c_helper(
    socket_path: Path,
    payload: Mapping[str, Any],
    *,
    timeout_s: float = 2.0,
) -> Dict[str, Any]:
    """Query the least-privilege R24C Unix socket helper (fail-closed)."""
    sp = Path(socket_path)
    if not sp.exists():
        return {"ok": False, "available": False, "reason": "R24C_HELPER_SOCKET_MISSING", "socket": str(sp)}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout_s)
            cli.connect(str(sp))
            cli.sendall(json.dumps(dict(payload), sort_keys=True).encode("utf-8"))
            chunks = []
            total = 0
            while total < MAX_FRAME_BYTES:
                part = cli.recv(4096)
                if not part:
                    break
                chunks.append(part)
                total += len(part)
                if b"\n" in part:
                    break
            return json.loads(b"".join(chunks).decode("utf-8").strip())
    except Exception as exc:
        return {"ok": False, "available": False, "reason": "R24C_HELPER_QUERY_FAILED", "detail": f"{type(exc).__name__}: {exc}"}


def main() -> None:
    sock_path = Path(os.environ.get("BEAST_R24C_HELPER_SOCKET", "/r24c-sock/r24c.sock"))
    r24_dir = Path(os.environ.get("BEAST_R24C_DIR", str(DEFAULT_R24C_DIR)))
    server = R24CHelperServer(sock_path, r24_dir=r24_dir)
    server.start_background()
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
