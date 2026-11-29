"""Overstated / disputed claims, checked against the raw receipts. Strict xfail = claim refuted."""
import sqlite3, re
import pytest
from _util import load, FX

def g6():
    return sqlite3.connect(f"file:{FX/'g6/agent_runs.sqlite3'}?mode=ro", uri=True)

@pytest.mark.receipt
def test_g6_actual_event_and_token_counts():
    db = g6()
    assert db.execute("select count(*) from agent_run_events").fetchone()[0] == 128
    per_run = sorted(n for (n,) in db.execute("select count(*) from agent_run_events group by run_id"))
    assert per_run == [37, 91]
    toks = sum(int(m) for (p,) in db.execute("select payload_json from agent_run_events")
               for m in re.findall(r'"tokens_total":\s*(\d+)', p))
    assert toks == 818

@pytest.mark.xfail(strict=True, reason="REFUTED: G6 logged 128 events across 2 runs (91 is only the agent run)")
def test_claim_g6_logged_91_events():
    assert g6().execute("select count(*) from agent_run_events").fetchone()[0] == 91

@pytest.mark.xfail(strict=True, reason="REFUTED: G6 provider calls used 818 tokens (560 prompt + 258 completion)")
def test_claim_g6_zero_token():
    toks = sum(int(m) for (p,) in g6().execute("select payload_json from agent_run_events")
               for m in re.findall(r'"tokens_total":\s*(\d+)', p))
    assert toks == 0

@pytest.mark.receipt
def test_hermes_r1_failed_r2_passed():
    r1, r2 = load("hermes/hermes_i_r1.json"), load("hermes/hermes_i_r2.json")
    assert r1["passed"] is False and sum(bool(x["verified"]) for x in r1["rows"]) == 18 and len(r1["rows"]) == 33
    assert r2["passed"] is True and all(x["verified"] for x in r2["rows"]) and len(r2["rows"]) == 33
    assert r2["native_zero_copy_observed"] in (False, None) or isinstance(r2["native_zero_copy_observed"], bool)

@pytest.mark.receipt
def test_hermes_r2_xdp_not_faster_at_256KiB():
    s = load("hermes/hermes_i_r2.json")["summary"]["256KiB"]
    assert s["udp"]["median_goodput_MiB_s"] > s["x3"]["median_goodput_MiB_s"]  # plain UDP won at 256KiB

@pytest.mark.receipt
def test_sapientia_1_3837x_artifact_exists():
    """The claim 'SAPIENTIA 1.3837x has no artifact' is wrong: policy-summary.json carries it."""
    rows = {r["policy"]: r for r in load("sapientia/policy-summary.json") if r["group"] == "ALL"}
    assert round(rows["SAPIENTIA"]["speedup"], 4) == 1.3837
    assert load("sapientia/summary.json")["native"] is False

@pytest.mark.receipt
def test_sapientia_margin_over_ablations_is_small():
    rows = {r["policy"]: r for r in load("sapientia/policy-summary.json") if r["group"] == "ALL"}
    best_ablation = max(v["speedup"] for k, v in rows.items() if k.startswith("NO_"))
    assert rows["SAPIENTIA"]["speedup"] - best_ablation < 0.02  # within 2 points of its own ablations
