"""LOCK-GENESIS: receipt 100/100 + userspace re-run of terminal arbitration with real processes + SQLite."""
import json, sqlite3, multiprocessing as mp, hashlib, time
import pytest
from _util import load, FX

@pytest.mark.receipt
def test_receipt_100_of_100_races():
    s = load("lock_genesis/summary.json"); races = load("lock_genesis/races.json")
    assert s["races_passed"] == 100 == s["races_total"] == len(races)
    assert all(r["passed"] for r in races)
    for r in races:
        assert sum(row["status"] == "WIN" for row in r["rows"]) == 1
    assert s["xdp"] == "NOT_RUN"  # honest scope: no native XDP in this receipt

@pytest.mark.receipt
def test_receipt_sqlite_terminal_has_single_winner():
    for f in FX.glob("lock_genesis/race-*.sqlite"):
        db = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
        assert db.execute("select count(*) from terminal").fetchone()[0] == 1

def _racer(path, lane, barrier, q):
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    barrier.wait(); t = time.perf_counter_ns()
    try:
        db.execute("insert into terminal(id,lane,digest) values(1,?,?)", (lane, hashlib.sha256(b"terminal").hexdigest()))
        q.put((lane, "WIN", time.perf_counter_ns() - t))
    except sqlite3.IntegrityError:
        q.put((lane, "REFUSED", time.perf_counter_ns() - t))

@pytest.mark.rerun
@pytest.mark.parametrize("racers", [2, 8, 32])
def test_rerun_terminal_arbitration(tmp_path, racers):
    ctx = mp.get_context("fork")
    for rep in range(5):
        p = str(tmp_path / f"race-{racers}-{rep}.sqlite")
        db = sqlite3.connect(p); db.execute("pragma journal_mode=wal")
        db.execute("create table terminal (id INTEGER PRIMARY KEY CHECK(id=1), lane INTEGER, digest TEXT)"); db.commit(); db.close()
        b = ctx.Barrier(racers); q = ctx.Queue()
        ps = [ctx.Process(target=_racer, args=(p, i, b, q)) for i in range(racers)]
        [x.start() for x in ps]; [x.join(60) for x in ps]
        res = [q.get(timeout=5) for _ in range(racers)]
        assert sum(r[1] == "WIN" for r in res) == 1, res
        assert sqlite3.connect(p).execute("select count(*) from terminal").fetchone()[0] == 1
