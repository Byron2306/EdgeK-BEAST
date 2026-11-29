"""GB-21 #5: Mycelium policy. Receipt 415/845 recomputed from the raw cell table + policy re-run."""
import random, re
import pytest
from _util import load, FX

@pytest.mark.receipt
def test_receipt_415_positive_845_negative_recomputed_from_cells():
    cells = load("mycelium/configuration-cells.json")
    s = load("mycelium/summary.json")
    non_a = [c for c in cells if c["lane"] != "A"]
    pos = sum(c["median_paired_speedup"] > 1 for c in non_a)
    neg = sum(c["median_paired_speedup"] < 1 for c in non_a)
    assert (pos, neg) == (415, 845) == (s["positive_configuration_cells"], s["negative_configuration_cells"])
    assert len(cells) == s["configuration_lane_cells"] == 1440

@pytest.mark.receipt
def test_receipt_mycelium_loses_more_often_than_it_wins():
    s = load("mycelium/summary.json")
    assert s["negative_configuration_cells"] > 2 * s["positive_configuration_cells"]
    assert s["native_engine_inference_verified"] is False

def _load_eval():
    src = (FX / "mycelium/original_test_mycelium.py").read_text()
    body = src.split("@pytest.mark.asyncio")[0]
    body = body.replace("from test_authenticated_custody import NativeLab\n", "").replace("P=Path('/campaign/results')\n", "")
    ns = {}; exec(compile(body, "original_test_mycelium.py", "exec"), ns); return ns

@pytest.mark.rerun
def test_rerun_policy_correctness_against_oracle():
    """Also actually EXERCISES the corruption guard per tier (the original G9 test only asserted sha(bad)!=digest)."""
    ns = _load_eval(); Eval, oracle, op, sha = ns["Eval"], ns["oracle"], ns["op"], ns["sha"]
    ctx = sha(b"ci-context"); f = {i: op(i.to_bytes(4, "big"), 256) for i in range(1024)}
    r = tuple(range(16)); e = Eval(f.copy(), 256, 4, 5, ctx); v = e.run(r, 4)
    assert v == oracle(r, f, 256) and e.run(r, 4) == v
    e.f[0] = b"changed"; e.ids[0] = sha(e.f[0]); assert e.run(r, 4) == oracle(r, e.f, 256) != v  # mutation invalidates
    e.f[0] = f[0]; e.ids[0] = sha(f[0]); assert e.run(r, 4) == v
    for k in range(4):
        e = Eval(f, 256, 4, 5, ctx); e.run(r, 4); t = e.tables[0]
        key = next(x for x in t if x[0] == k); val, s = t[key]; t[key] = (b"bad", s)
        for hk in [x for x in t if x[0] >= k and x != key]: del t[hk]  # force the walk down to the corrupted entry
        with pytest.raises(AssertionError, match="cache corruption"):
            e.run(r, 4)

@pytest.mark.rerun
def test_rerun_policy_wins_on_overlap_and_costs_on_none():
    """Ops-count proxy (deterministic, timing-free): high overlap -> big reuse, zero overlap -> pure overhead."""
    ns = _load_eval(); Eval, sha, op = ns["Eval"], ns["sha"], ns["op"]
    ctx = sha(b"ci"); f = {i: op(i.to_bytes(4, "big"), 64) for i in range(1024)}
    def total_ops(lane, roots):
        e = Eval(f, 64, 6, lane, ctx)
        for r in roots: e.run(r, 6)
        return sum(e.ops.values())
    rng = random.Random(1)
    same = [tuple(range(64))] * 16
    distinct = [tuple(rng.sample(range(1024), 64)) for _ in range(16)]
    assert total_ops(5, same) * 8 < total_ops(0, same)          # reuse: >8x fewer ops
    # no overlap: only leaf-level incidental reuse; nothing like the overlap win
    assert total_ops(5, distinct) > 0.8 * total_ops(0, distinct)
