"""Real native R24C C ABI execution in the least-privilege helper (fail-closed).

Positive: verify() really calls libgraph_r24.so and libarda_gen18_abi.so and the
results match pinned expectations. Negative: missing/unloadable library or a
wrong native result is refused. Disallowed operations stay refused.
"""

from __future__ import annotations

import os
import pathlib
import shutil

import pytest

from app.kernel.crystallis import r24c_helper as h

LIVE_R24C_DIR = pathlib.Path("/usr/local/libexec/arda/foedus/gen18/r24")
FILES = h.REQUIRED_R24C_FILES

pytestmark = pytest.mark.skipif(
    not all((LIVE_R24C_DIR / f).is_file() for f in FILES),
    reason="Host R24C native artifacts not installed",
)


def _boot() -> str:
    return pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def _short_sock_dir() -> pathlib.Path:
    base = pathlib.Path(f"/run/user/{os.getuid()}")
    if not base.is_dir():
        base = pathlib.Path("/tmp")
    d = base / f"r24c-abitest-{os.getpid()}"
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def _copy_artifacts(dst: pathlib.Path) -> pathlib.Path:
    dst.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        shutil.copy2(LIVE_R24C_DIR / f, dst / f)
    return dst


class _Server:
    def __init__(self, r24_dir: pathlib.Path):
        self.dir = _short_sock_dir()
        self.sock = self.dir / "r24c.sock"
        self.srv = h.R24CHelperServer(self.sock, r24_dir=r24_dir)

    def __enter__(self):
        self.srv.start_background()
        return self

    def __exit__(self, *exc):
        self.srv.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def rpc(self, payload):
        return h.query_r24c_helper(self.sock, payload)


def test_verify_executes_real_native_abi_over_unix_socket():
    boot = _boot()
    with _Server(LIVE_R24C_DIR) as s:
        st = s.rpc({"op": "status"})
        assert st["ok"] is True
        vr = s.rpc({"op": "verify", "generation": 21, "boot_id": boot})
    assert vr["ok"] is True, vr
    assert vr["native_abi_executed"] is True and vr["native_abi_verified"] is True
    called = vr["called_symbols"]
    assert called, "verify must report the native symbols it actually called"
    for sym in (
        "libgraph_r24.so:sweep(mode=0)",
        "libgraph_r24.so:make_graph(select=1,mode=2)",
        "libgraph_r24.so:apply_batch(selective)",
        "libgraph_r24.so:snapshot_json(post_batch)",
        "libarda_gen18_abi.so:verify_quorum_state_bytes(gen=21,live_boot)",
    ):
        assert sym in called
    assert vr["native_probe"]["loaded_symbols"]
    na = vr["native_abi"]
    assert na["mismatches"] == []
    assert all(c["match"] is True for c in na["checks"].values())
    assert na["checks"]["sweep_mode_2_sha256"]["actual"] == h.NAND_SWEEP_SHA256
    assert na["checks"]["graph_post_batch_root"]["actual"] == h.GRAPH_POST_BATCH_ROOT
    q = na["quorum_state"]
    assert q["bytes"] == 56 and q["boot_id"] == boot and q["active_generation"] == 21
    assert q["live"]["rc"] == 0
    assert q["wrong_boot_id"]["rc"] < 0
    assert q["wrong_generation_20"]["rc"] == -5
    assert q["expired"]["rc"] == -7


def test_disallowed_operations_still_refused():
    with _Server(LIVE_R24C_DIR) as s:
        for op in ("exec", "exec_shell", "eval", "read", "load", ""):
            r = s.rpc({"op": op, "cmd": "id", "path": "/etc/shadow"})
            assert r["ok"] is False and r["reason"] == "OPERATION_NOT_ALLOWED", (op, r)
        bad_boot = s.rpc({"op": "verify", "generation": 21, "boot_id": h.ZERO_BOOT_ID})
        assert bad_boot["ok"] is False and bad_boot["reason"] == "BOOT_ID_MISMATCH"
        bad_gen = s.rpc({"op": "verify", "generation": 20, "boot_id": _boot()})
        assert bad_gen["ok"] is False and bad_gen["reason"] == "GENERATION_MISMATCH"


def test_missing_native_library_refused(tmp_path: pathlib.Path):
    d = _copy_artifacts(tmp_path / "r24")
    (d / "libarda_gen18_abi.so").unlink()
    r = h.handle_r24c_request({"op": "verify", "generation": 21, "boot_id": _boot()}, r24_dir=d)
    assert r["ok"] is False and r["reason"] == "R24C_ARTIFACTS_MISSING"
    assert "libarda_gen18_abi.so" in r["missing"]


def test_unloadable_native_library_fails_closed(tmp_path: pathlib.Path):
    d = _copy_artifacts(tmp_path / "r24")
    (d / "libgraph_r24.so").write_bytes(b"not an ELF shared object")
    r = h.handle_r24c_request({"op": "verify", "generation": 21, "boot_id": _boot()}, r24_dir=d)
    assert r["ok"] is False
    assert r["reason"] == "NATIVE_ABI_CALL_FAILED", r
    assert r["native_abi_executed"] is False


def test_corrupt_split_table_fails_closed(tmp_path: pathlib.Path):
    d = _copy_artifacts(tmp_path / "r24")
    (d / "split.bin").write_bytes(b"\x00" * 16)
    r = h.handle_r24c_request({"op": "verify", "generation": 21, "boot_id": _boot()}, r24_dir=d)
    assert r["ok"] is False and r["reason"] == "NATIVE_ABI_CALL_FAILED", r


def test_wrong_graph_result_is_unverified(monkeypatch: pytest.MonkeyPatch):
    real_load = h._load_r24c_module

    def patched(r24_dir):
        mod = real_load(r24_dir)
        monkeypatch.setattr(mod.CrystalGraphEngine, "sweep", lambda self, mode: bytes(65536))
        return mod

    monkeypatch.setattr(h, "_load_r24c_module", patched)
    r = h.handle_r24c_request({"op": "verify", "generation": 21, "boot_id": _boot()})
    assert r["ok"] is False and r["reason"] == "NATIVE_ABI_UNVERIFIED", r
    assert "sweep_mode_0_equals_nand_reference" in r["mismatches"]


def test_wrong_quorum_abi_result_is_unverified(monkeypatch: pytest.MonkeyPatch):
    real_load = h._load_r24c_module

    def patched(r24_dir):
        mod = real_load(r24_dir)
        # Native verifier that accepts everything (e.g. a stubbed/forged library).
        monkeypatch.setattr(mod.QuorumStateABI, "verify_bytes", lambda self, raw, **kw: (True, 0, "OK"))
        return mod

    monkeypatch.setattr(h, "_load_r24c_module", patched)
    r = h.handle_r24c_request({"op": "verify", "generation": 21, "boot_id": _boot()})
    assert r["ok"] is False and r["reason"] == "NATIVE_ABI_UNVERIFIED", r
    assert "quorum_wrong_boot_rejected" in r["mismatches"]
    assert "quorum_wrong_generation_rc" in r["mismatches"]
    assert "quorum_expired_rc" in r["mismatches"]


def test_live_quorum_rejection_is_unverified(monkeypatch: pytest.MonkeyPatch):
    real_load = h._load_r24c_module

    def patched(r24_dir):
        mod = real_load(r24_dir)
        monkeypatch.setattr(mod.QuorumStateABI, "verify_bytes", lambda self, raw, **kw: (False, -3, "QUORUM_NOT_OK"))
        return mod

    monkeypatch.setattr(h, "_load_r24c_module", patched)
    r = h.handle_r24c_request({"op": "verify", "generation": 21, "boot_id": _boot()})
    assert r["ok"] is False and r["reason"] == "NATIVE_ABI_UNVERIFIED", r
    assert "quorum_live_gen21_boot_rc" in r["mismatches"]


def test_helper_source_has_no_exec_primitives():
    src = pathlib.Path(h.__file__).read_text(encoding="utf-8")
    for bad in ("subprocess", "os.system", "os.exec", "eval(", "exec(", "popen"):
        assert bad not in src, bad
    assert h.ALLOWED_OPS == frozenset({"status", "verify"})
