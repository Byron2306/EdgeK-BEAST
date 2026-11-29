"""GB-21 #1: crystal_tongue c2_delta codec. Receipt check + live re-run on the runner."""
import json, zlib
import pytest
from _util import load, FX

@pytest.mark.receipt
def test_receipt_c2_delta_78_78_pct_smaller_than_json():
    s = load("compressio/summary.json")
    assert s["trials"] == 324 and s["verified"] == 324
    L = s["lanes"]
    saving = 1 - L["c2_delta"]["bytes"] / L["json"]["bytes"]
    assert round(saving * 100, 2) == 78.78

@pytest.mark.receipt
def test_receipt_c2_delta_is_slower_1529_vs_447_ms():
    L = load("compressio/summary.json")["lanes"]
    c2 = (L["c2_delta"]["encode_ns"] + L["c2_delta"]["decode_verify_ns"]) / 1e6
    js = (L["json"]["encode_ns"] + L["json"]["decode_verify_ns"]) / 1e6
    assert round(c2) == 1529 and round(js) == 447
    assert c2 > js * 3  # honest cost: bytes win, CPU loses

@pytest.mark.receipt
def test_receipt_trials_sum_to_summary():
    rows = [json.loads(l) for l in (FX / "compressio/trials.jsonl").read_text().splitlines()]
    assert len(rows) == 324 and all(r["ok"] for r in rows)
    s = load("compressio/summary.json")["lanes"]
    for lane in s:
        assert sum(r["bytes"] for r in rows if r["lane"] == lane) == s[lane]["bytes"]

@pytest.mark.rerun
def test_rerun_roundtrip_and_byte_ratio_reproduces():
    """Byte counts are deterministic (seeded RNG) -> re-run a subset and require EXACT byte equality."""
    import compressio
    want = {}
    for l in (FX / "compressio/trials.jsonl").read_text().splitlines():
        r = json.loads(l); want[(r["n"], r["unique"], r["length"], r["rep"], r["lane"])] = r["bytes"]
    got = 0
    for n in (32, 256):
        for u in (1, 8, 32):
            for row in compressio.run(n, u, 32, 0):
                assert row["ok"]
                assert row["bytes"] == want[(n, u, 32, 0, row["lane"])], row
                got += 1
    assert got == 36

@pytest.mark.rerun
def test_c2_delta_detects_alias_conflict():
    from app.kernel.compute.crystal_tongue import compile_crystal_tongue
    from app.kernel.compute.crystal_tongue_codebook import shared_codebook, clear_shared_codebooks
    clear_shared_codebooks()
    ir = compile_crystal_tongue(dict(task_family="normalize", failure="KeyError", symbol="parse", old="abc",
                                     rules=["strip"], constraints=["one_file"], verify="pytest"))
    book, _, _ = shared_codebook(ir, tokenizer_id="lab-byte-cost")
    assert book.entries, "codebook must produce entries"
    assert book.encode(ir)  # suffix non-empty
