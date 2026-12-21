"""Tests for the ARDA Gen18 Crystal Compute / R24C native bridge adapter and routes.

Live tests exercise the real installed bridge (libgraph_r24.so + 56-byte C ABI
quorum verifier) and skip on hosts without it; the fallback tests simulate a
non-Valinor host so portable CI stays green either way.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.adapters import crystal_r24c_adapter as adapter

LIVE_BRIDGE = Path("/usr/local/libexec/arda/foedus/gen18/r24/beast_crystal_r24c.py")


@pytest.fixture(autouse=True)
def _fresh_adapter_cache(monkeypatch):
    monkeypatch.delenv("BEAST_CRYSTAL_R24C_DISABLE", raising=False)
    monkeypatch.delenv("BEAST_CRYSTAL_R24C_BRIDGE", raising=False)
    adapter.reset_cache()
    yield
    adapter.reset_cache()


def _live_ready() -> bool:
    status = adapter.r24c_status()
    adapter.reset_cache()
    return bool(status.get("available") and status.get("native_ready"))


live_only = pytest.mark.skipif(not _live_ready(), reason="ARDA Gen18 R24C native bridge not installed on this host")


def _simulate_absent_bridge(monkeypatch, tmp_path):
    """Make 'import beast_crystal_r24c' fail and hide the installed bridge file."""
    monkeypatch.setitem(sys.modules, "beast_crystal_r24c", None)
    monkeypatch.setattr(adapter, "DEFAULT_BRIDGE_DIR", tmp_path / "no-such-r24-dir")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "gen18/r24" not in str(p)])
    adapter.reset_cache()


# ---------------------------------------------------------------- live Valinor


@live_only
def test_live_status_reports_native_bridge_ready():
    status = adapter.r24c_status()
    assert status["schema"] == "beast.crystal_r24c.status.v1"
    assert status["available"] is True
    assert status["native_ready"] is True
    artifacts = status["artifacts"]
    assert artifacts["graph_so"].endswith("libgraph_r24.so")
    assert artifacts["abi_so"].endswith("libarda_gen18_abi.so")
    assert {"self_test", "bind_r24c_envelope", "verify_r24c_envelope"} <= set(status["bridge_api"])


@live_only
def test_live_verify_runs_real_native_r24c_selftest():
    result = adapter.r24c_verify()
    assert result["outcome"] == "pass", result
    assert result["ok"] is True
    receipt = result["receipt"]
    assert receipt["schema"] == "arda.beast.crystal_r24c_selftest.v1"
    checks = receipt["checks"]
    assert checks["quorum_abi_56b_verify"] == "PASS"
    assert checks["r24c_envelope_bind_verify"] == "PASS"
    assert checks["selective_vs_dense_parity"] == "PASS"
    assert Path(receipt["artifacts"]["libgraph_r24_so"]).is_file()
    assert result["native_elapsed_ms"] > 0
    print(
        f"\nLIVE R24C round-trip from EdgeK-BEAST: native={result['native_elapsed_ms']} ms "
        f"total={result['elapsed_ms']} ms bridge_reported={receipt.get('elapsed_ms')} ms"
    )


@live_only
def test_live_bridge_is_the_installed_gen18_module():
    module, info = adapter.get_bridge()
    assert module is not None
    assert Path(info["module_path"]).resolve() == LIVE_BRIDGE.resolve()


# ------------------------------------------------------ portable fallback (CI)


def test_fallback_when_bridge_absent(monkeypatch, tmp_path):
    _simulate_absent_bridge(monkeypatch, tmp_path)
    status = adapter.r24c_status()
    assert status["available"] is False
    assert status["native_ready"] is False
    assert status["reason"] == "bridge_module_unavailable"

    result = adapter.r24c_verify()
    assert result["ok"] is False
    assert result["outcome"] == "unavailable"
    assert result["status"]["reason"] == "bridge_module_unavailable"


def test_fallback_when_disabled_by_env(monkeypatch):
    monkeypatch.setenv("BEAST_CRYSTAL_R24C_DISABLE", "1")
    adapter.reset_cache()
    status = adapter.r24c_status()
    assert status["available"] is False
    assert status["reason"] == "disabled_by_env"
    assert adapter.r24c_verify()["outcome"] == "unavailable"


def test_fallback_when_native_libraries_missing(monkeypatch):
    class FakeBridge:
        __file__ = "/nonexistent/beast_crystal_r24c.py"

        @staticmethod
        def resolve_r24_paths():
            raise RuntimeError("Unable to locate libgraph_r24.so")

        @staticmethod
        def self_test():  # pragma: no cover - must not be reached
            raise AssertionError("self_test must not run without native artifacts")

    monkeypatch.setattr(adapter, "_load_bridge", lambda: (FakeBridge, {"source": "mock"}))
    adapter.reset_cache()
    status = adapter.r24c_status()
    assert status["available"] is True
    assert status["native_ready"] is False
    assert status["reason"] == "native_artifacts_unavailable"
    result = adapter.r24c_verify()
    assert result["ok"] is False and result["outcome"] == "unavailable"


def test_verify_reports_native_failure_without_raising(monkeypatch):
    class FailingBridge:
        __file__ = "fake"

        @staticmethod
        def resolve_r24_paths():
            return {"graph_so": "g", "abi_so": "a", "split_bin": "s"}

        @staticmethod
        def self_test():
            raise RuntimeError("sweep mode 1 mismatch against NAND reference")

    monkeypatch.setattr(adapter, "_load_bridge", lambda: (FailingBridge, {"source": "mock"}))
    adapter.reset_cache()
    result = adapter.r24c_verify()
    assert result["ok"] is False
    assert result["outcome"] == "fail"
    assert "sweep mode 1 mismatch" in result["error"]


def test_explicit_bridge_path_env_loads_file(monkeypatch, tmp_path):
    fake = tmp_path / "beast_crystal_r24c.py"
    fake.write_text(
        "def resolve_r24_paths():\n    return {'graph_so': 'g', 'abi_so': 'a', 'split_bin': 's'}\n"
        "def self_test():\n    return {'ok': True, 'checks': {}}\n",
        encoding="utf-8",
    )
    monkeypatch.setitem(sys.modules, "beast_crystal_r24c", None)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "gen18/r24" not in str(p)])
    monkeypatch.setenv("BEAST_CRYSTAL_R24C_BRIDGE", str(fake))
    adapter.reset_cache()
    try:
        status = adapter.r24c_status()
        assert status["available"] is True and status["native_ready"] is True
        assert status["bridge"]["source"] == "path"
        assert adapter.r24c_verify()["outcome"] == "pass"
    finally:
        sys.modules.pop("beast_crystal_r24c", None)


# ---------------------------------------------------------------- HTTP routes


async def _client():
    main = importlib.import_module("app.main")
    return AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test")


@pytest.mark.asyncio
async def test_route_status_unavailable_is_structured_200(monkeypatch, tmp_path):
    _simulate_absent_bridge(monkeypatch, tmp_path)
    async with await _client() as client:
        resp = await client.get("/edgek/crystal-compute/r24c/status")
        verify = await client.post("/edgek/crystal-compute/r24c/verify")
    assert resp.status_code == 200
    assert resp.json()["available"] is False
    assert verify.status_code == 200
    assert verify.json()["outcome"] == "unavailable"


@pytest.mark.asyncio
async def test_existing_crystal_compute_route_still_served():
    async with await _client() as client:
        resp = await client.get("/edgek/crystal-compute")
    assert resp.status_code == 200
    assert resp.json()["beast_object_type"] == "crystal_compute_state"


@live_only
@pytest.mark.asyncio
async def test_route_live_status_and_verify():
    async with await _client() as client:
        status = await client.get("/edgek/crystal-compute/r24c/status")
        verify = await client.post("/edgek/crystal-compute/r24c/verify")
    assert status.status_code == 200
    assert status.json()["native_ready"] is True
    assert verify.status_code == 200
    body = verify.json()
    assert body["ok"] is True and body["outcome"] == "pass"
    assert body["receipt"]["checks"]["quorum_abi_56b_verify"] == "PASS"
    print(f"\nLIVE R24C route round-trip: native={body['native_elapsed_ms']} ms total={body['elapsed_ms']} ms")

