"""GB-21 items that cannot honestly run on a hosted runner. Documented skips, not fake passes."""
import sqlite3, threading, os
import pytest

@pytest.mark.skip(reason="HOMEOSTASIS 7/24 CANTOPEN repro: no HOMEOSTASIS harness/receipt was found on the Lenovo "
                         "(searched /data/byron/beast-research, /home/byron/BEAST-*, known-good tree). Needs the source.")
def test_homeostasis_cantopen_original_repro():
    pass

@pytest.mark.rerun
def test_generic_sqlite_wal_24_concurrent_openers(tmp_path):
    """Generic probe only (NOT the HOMEOSTASIS code): 24 threads open/write/close a WAL DB with the G6 schema shape."""
    p = tmp_path / "runs.sqlite3"
    db = sqlite3.connect(p); db.execute("pragma journal_mode=wal")
    db.execute("create table agent_run_events(run_id text, sequence int, payload_json text)"); db.commit(); db.close()
    errs = []
    def w(i):
        try:
            for s in range(20):
                c = sqlite3.connect(p, timeout=30); c.execute("insert into agent_run_events values(?,?,?)", (f"r{i}", s, "{}")); c.commit(); c.close()
        except Exception as e: errs.append(repr(e))
    ts = [threading.Thread(target=w, args=(i,)) for i in range(24)]; [t.start() for t in ts]; [t.join() for t in ts]
    assert errs == []
    assert sqlite3.connect(p).execute("select count(*) from agent_run_events").fetchone()[0] == 480
    assert len(os.listdir(f"/proc/{os.getpid()}/fd")) < 200  # no descriptor leak in the generic path

@pytest.mark.skip(reason="HERMES X3/X6 AF_XDP needs CAP_BPF/root + XDP attach; forbidden on Lenovo and not available on hosted runners")
def test_hermes_xdp_rerun(): pass

@pytest.mark.skip(reason="LOCK native XDP arbitration needs BPF; receipt itself says xdp=NOT_RUN")
def test_lock_native_xdp(): pass

@pytest.mark.skip(reason="COMMONS crystal (#3) needs the live COMMONS node lattice + provider keys; not portable without secrets")
def test_commons_crystal_roundtrip(): pass

@pytest.mark.skip(reason="Endogenesis on/off (#6): no receipt located; needs the Direct Coder runtime + model endpoint")
def test_endogenesis_on_off(): pass
