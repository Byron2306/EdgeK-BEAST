#!/usr/bin/env python3
"""
PROBATIO-R24 Live Valinor <-> Acer Multi-World / Multi-Host Benchmark.
Strictly isolated scratch dirs (/home/byron/PROBATIO-R24-peer.* on Acer,
/data/byron/PROBATIO-R24-LIVE.* on Lenovo). Zero ARDA service disturbance,
zero host mutations, zero live spend.
"""
import base64, hashlib, io, itertools, json, os, random, secrets, sqlite3
import statistics, struct, subprocess, sys, tempfile, time, zipfile
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

ACER_TARGET = os.environ.get("PROBATIO_PEER_HOST", "acer")
TA = Path("/data/byron/PROBATIO-R24-QUAL/track_a")
R23J9_SEAL = "830c2c0f7e9cf3af2e19c1d1fedd77868d4d9aab439dc5446d39451c5000bcda"
QUAL_SEAL  = "0cd56ab2c7d4c27efaf33c2d89e76319977f1419969eeaf8aa174ea84e4a8857"

LANES = ("r23j9_baseline", "r24_two_barrier", "r24_unified")
ALL_ORDERS = list(itertools.permutations(LANES))  # 6 orders

WORKER_CODE = r'''
import base64, ctypes, fcntl, hashlib, io, json, os, random, secrets, shutil
import sqlite3, subprocess, sys, tempfile, time, zipfile
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

def clock():
    return time.perf_counter_ns()

def read_frame(stream):
    hdr = stream.read(4)
    if len(hdr) < 4:
        raise EOFError("short header")
    n = int.from_bytes(hdr, "big")
    data = b""
    while len(data) < n:
        chunk = stream.read(n - len(data))
        if not chunk:
            raise EOFError("short body")
        data += chunk
    return json.loads(data.decode("utf-8"))

def write_frame(stream, obj):
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    stream.write(len(raw).to_bytes(4, "big") + raw)
    stream.flush()

def canonical(obj):
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")

def main():
    os.umask(0o077)
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    scratch = Path(tempfile.mkdtemp(prefix="PROBATIO-R24-peer.", dir=str(Path.home())))
    try:
        # Receive staged graph.c, split.bin, and session config
        init = read_frame(stdin)
        world_seed = init["world_seed"]
        world_name = init["world_name"]
        sender_pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(init["sender_pub"]))
        graph_c = base64.b64decode(init["graph_c"])
        split_bin = base64.b64decode(init["split_bin"])
        schedule = init["schedule"]

        (scratch / "graph.c").write_bytes(graph_c)
        (scratch / "split.bin").write_bytes(split_bin)

        # Compile libgraph_r24.so locally on Acer inside isolated scratch dir
        so_path = scratch / "libgraph_r24.so"
        subprocess.run(
            ["gcc", "-O2", "-shared", "-fPIC", "-o", str(so_path), str(scratch / "graph.c"), "-lcrypto"],
            check=True, capture_output=True
        )
        lib = ctypes.CDLL(str(so_path))
        lib.make_graph.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.c_char_p
        ]
        lib.make_graph.restype = ctypes.c_void_p
        lib.apply_batch.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint64), ctypes.c_char_p
        ]
        lib.apply_batch.restype = ctypes.c_int
        lib.release_graph.argtypes = [ctypes.c_void_p]
        lib.release_graph.restype = None

        # Build world-specific 64-node Crystal DAG on Acer native C engine
        rng = random.Random(world_seed)
        N = 64
        parents = [-1, -1, -1, -1, -1, -1]
        for i in range(3, N):
            parents.extend([rng.randrange(0, i), rng.randrange(0, i)])
        enabled = [1] * N
        inputs = [rng.randrange(0, 256) for _ in range(3)]
        c_p = (ctypes.c_int * (2 * N))(*parents)
        c_e = (ctypes.c_int * N)(*enabled)
        c_in = (ctypes.c_int * 3)(*inputs)
        g_native = lib.make_graph(N, 1, 2, c_p, c_e, c_in, split_bin)
        assert g_native

        # Prepare 578 KB proof pack zip + sealed memfd
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("proof_payload.bin", rng.randbytes(560_000))
            z.writestr("manifest.json", json.dumps({"world": world_name, "nodes": N}))
        zip_bytes = zbuf.getvalue()
        zip_path = scratch / "proof_pack.zip"
        zip_path.write_bytes(zip_bytes)
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()

        mfd = os.memfd_create("r24_proof", os.MFD_ALLOW_SEALING)
        os.write(mfd, zip_bytes)
        os.lseek(mfd, 0, os.SEEK_SET)
        SEALS = fcntl.F_SEAL_SEAL | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE
        fcntl.fcntl(mfd, fcntl.F_ADD_SEALS, SEALS)

        # Read-only 202-event history DB
        hdb_path = scratch / "history.sqlite3"
        hc = sqlite3.connect(hdb_path)
        hc.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, h TEXT)")
        hc.executemany("INSERT INTO events VALUES (?, ?)", [(i, hashlib.sha256(f"{world_name}:{i}".encode()).hexdigest()) for i in range(202)])
        hc.commit()
        hc.close()
        hro = sqlite3.connect(f"file:{hdb_path}?mode=ro", uri=True)
        hro.execute("PRAGMA query_only=ON")
        pinned_dv = hro.execute("PRAGMA data_version").fetchone()[0]

        # Nonce ledger DBs (WAL + synchronous=FULL for ALL lanes)
        def open_wal(name, unified=False):
            c = sqlite3.connect(scratch / name)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=FULL")
            c.execute("CREATE TABLE nonces (n TEXT PRIMARY KEY, lane TEXT, ts REAL)")
            if unified:
                c.execute("CREATE TABLE archive_entries (seq INTEGER PRIMARY KEY, prev_h TEXT, rec_json TEXT, entry_h TEXT)")
            c.commit()
            return c

        led_base = open_wal("led_base.sqlite3", unified=False)
        led_two  = open_wal("led_two.sqlite3", unified=False)
        led_uni  = open_wal("led_uni.sqlite3", unified=True)

        arc_base = scratch / "events_base.jsonl"
        arc_two  = scratch / "events_two.jsonl"
        arc_base.write_bytes(b"")
        arc_two.write_bytes(b"")
        prev_base = "0" * 64
        prev_two  = "0" * 64
        prev_uni  = "0" * 64

        peer_priv = Ed25519PrivateKey.generate()
        peer_pub_b64 = base64.b64encode(peer_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode("ascii")
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

        write_frame(stdout, {
            "type": "ready",
            "boot_id": boot_id,
            "peer_pub": peer_pub_b64,
            "zip_sha": zip_sha,
            "zip_size": len(zip_bytes),
            "so_sha": hashlib.sha256(so_path.read_bytes()).hexdigest(),
            "world_name": world_name,
        })

        # Echo RTT probe (5 pings)
        for _ in range(5):
            msg = read_frame(stdin)
            assert msg["type"] == "ping"
            write_frame(stdout, {"type": "pong", "i": msg["i"]})

        metrics = []
        uni_seq = 0

        for idx, (block, lane) in enumerate(schedule):
            beg = read_frame(stdin)
            assert beg["type"] == "begin" and beg["idx"] == idx and beg["lane"] == lane
            t_start = clock()
            d = {"idx": idx, "block": block, "lane": lane}

            # Issue signed challenge nonce
            nonce = secrets.token_hex(24)
            ch_body = {"idx": idx, "lane": lane, "nonce": nonce, "boot_id": boot_id, "world": world_name}
            t0 = clock()
            ch_sig = base64.b64encode(peer_priv.sign(canonical(ch_body))).decode("ascii")
            d["sign"] = clock() - t0
            write_frame(stdout, {"type": "challenge", "body": ch_body, "sig": ch_sig})

            # Overlap receiver validation while sender verifies & signs lease (matching R23J9 concurrency!)
            tv0 = clock()
            if lane == "r23j9_baseline":
                t1 = clock()
                raw = zip_path.read_bytes()
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    _ = z.read("manifest.json")
                d["pack_check"] = clock() - t1

                t1 = clock()
                assert hro.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                _ = hro.execute("SELECT id, h FROM events ORDER BY id").fetchall()
                d["history"] = clock() - t1
                d["native_c"] = 0
            else:
                # Sealed memfd O(1) kernel seal verification
                t1 = clock()
                assert (fcntl.fcntl(mfd, fcntl.F_GET_SEALS) & SEALS) == SEALS
                d["pack_check"] = clock() - t1

                # PRAGMA data_version O(1) history check
                t1 = clock()
                assert hro.execute("PRAGMA data_version").fetchone()[0] == pinned_dv
                _ = hro.execute("SELECT id, h FROM events ORDER BY id DESC LIMIT 1").fetchone()
                d["history"] = clock() - t1

                # Native C libgraph_r24.so selective transition (1 input edit per trial)
                t1 = clock()
                ed = (ctypes.c_int * 4)(0, idx % 3, (idx * 37 + world_seed) & 255, 0)
                dirty_cnt = lib.apply_batch(g_native, 1, ed, None, None)
                assert dirty_cnt >= 0
                d["native_c"] = clock() - t1
            d["validation"] = clock() - tv0

            # Receive & verify signed lease from Valinor
            t1 = clock()
            lease = read_frame(stdin)
            d["lease_wait"] = clock() - t1

            t1 = clock()
            assert lease["type"] == "lease" and lease["body"]["nonce"] == nonce
            sender_pub.verify(base64.b64decode(lease["sig"]), canonical(lease["body"]))
            d["verify"] = clock() - t1

            # Durable commit + archive verification
            if lane == "r23j9_baseline":
                t1 = clock()
                led_base.execute("INSERT INTO nonces VALUES (?, ?, ?)", (nonce, lane, time.time()))
                led_base.commit()
                d["ledger"] = clock() - t1

                t1 = clock()
                rec = json.dumps({"idx": idx, "prev": prev_base, "nonce": nonce, "pack": zip_sha}).encode() + b"\n"
                prev_base = hashlib.sha256(rec).hexdigest()
                with open(arc_base, "ab") as f:
                    f.write(rec)
                    f.flush()
                    os.fsync(f.fileno())
                d["append"] = clock() - t1

                # O(N) full archive verify (R23J9 behavior)
                t1 = clock()
                cur = "0" * 64
                for line in arc_base.read_bytes().splitlines(keepends=True):
                    obj = json.loads(line)
                    assert obj["prev"] == cur
                    cur = hashlib.sha256(line).hexdigest()
                assert cur == prev_base
                d["archive"] = clock() - t1

            elif lane == "r24_two_barrier":
                t1 = clock()
                led_two.execute("INSERT INTO nonces VALUES (?, ?, ?)", (nonce, lane, time.time()))
                led_two.commit()
                d["ledger"] = clock() - t1

                t1 = clock()
                rec = json.dumps({"idx": idx, "prev": prev_two, "nonce": nonce, "pack": zip_sha}).encode() + b"\n"
                nxt_h = hashlib.sha256(rec).hexdigest()
                with open(arc_two, "ab") as f:
                    f.write(rec)
                    f.flush()
                    os.fsync(f.fileno())
                d["append"] = clock() - t1

                # O(1) incremental SHA-256 chain verify (full archive verified at close)
                t1 = clock()
                obj = json.loads(rec)
                assert obj["prev"] == prev_two
                prev_two = nxt_h
                d["archive"] = clock() - t1

            else:  # r24_unified: single atomic WAL synchronous=FULL commit for nonce + chained archive entry
                t1 = clock()
                rec_str = json.dumps({"idx": idx, "prev": prev_uni, "nonce": nonce, "pack": zip_sha}, separators=(",", ":"))
                nxt_h = hashlib.sha256((rec_str + "\n").encode()).hexdigest()
                uni_seq += 1
                led_uni.execute("BEGIN IMMEDIATE")
                led_uni.execute("INSERT INTO nonces VALUES (?, ?, ?)", (nonce, lane, time.time()))
                led_uni.execute("INSERT INTO archive_entries VALUES (?, ?, ?, ?)", (uni_seq, prev_uni, rec_str, nxt_h))
                led_uni.commit()
                d["ledger"] = clock() - t1
                d["append"] = 0

                t1 = clock()
                assert json.loads(rec_str)["prev"] == prev_uni
                prev_uni = nxt_h
                d["archive"] = clock() - t1

            # Sign & send result frame
            res_body = {"idx": idx, "lane": lane, "status": "R24_TEST_REUSE", "pack": zip_sha}
            t1 = clock()
            res_sig = base64.b64encode(peer_priv.sign(canonical(res_body))).decode("ascii")
            d["sign"] += clock() - t1
            d["peer_total"] = clock() - t_start
            write_frame(stdout, {"type": "result", "body": res_body, "sig": res_sig})
            metrics.append(d)

        # Full end-of-session archive verification for both r24_two_barrier and r24_unified
        cur = "0" * 64
        cnt_two = 0
        for line in arc_two.read_bytes().splitlines(keepends=True):
            assert json.loads(line)["prev"] == cur
            cur = hashlib.sha256(line).hexdigest()
            cnt_two += 1
        assert cur == prev_two and cnt_two == len(schedule) // 3

        cur = "0" * 64
        rows_uni = led_uni.execute("SELECT seq, prev_h, rec_json, entry_h FROM archive_entries ORDER BY seq").fetchall()
        for seq, ph, rj, eh in rows_uni:
            assert ph == cur
            calc = hashlib.sha256((rj + "\n").encode()).hexdigest()
            assert calc == eh
            cur = eh
        assert cur == prev_uni and len(rows_uni) == len(schedule) // 3

        write_frame(stdout, {
            "type": "summary",
            "metrics": metrics,
            "close_verified": {
                "r24_two_barrier_entries": cnt_two,
                "r24_two_barrier_head": prev_two,
                "r24_unified_entries": len(rows_uni),
                "r24_unified_head": prev_uni,
            }
        })

        os.close(mfd)
        hro.close()
        led_base.close()
        led_two.close()
        led_uni.close()
        lib.release_graph(g_native)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

if __name__ == "__main__":
    main()
'''

def clock():
    return time.perf_counter_ns()

def read_frame(stream):
    hdr = stream.read(4)
    if len(hdr) < 4:
        raise EOFError("short header")
    n = int.from_bytes(hdr, "big")
    data = b""
    while len(data) < n:
        chunk = stream.read(n - len(data))
        if not chunk:
            raise EOFError("short body")
        data += chunk
    return json.loads(data.decode("utf-8"))

def write_frame(stream, obj):
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    stream.write(len(raw).to_bytes(4, "big") + raw)
    stream.flush()

def canonical(obj):
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")

def nearest_rank_p95(vals):
    s = sorted(vals)
    k = max(1, (95 * len(s) + 99) // 100)
    return s[k - 1]

def paired_bootstrap_ratio(a, b, n_boot=2000, seed=24001):
    assert len(a) == len(b) and len(a) > 0
    rng = random.Random(seed)
    n = len(a)
    ratios = []
    for _ in range(n_boot):
        idxs = [rng.randrange(n) for _ in range(n)]
        ma = statistics.median(a[i] for i in idxs)
        mb = statistics.median(b[i] for i in idxs)
        ratios.append(ma / mb)
    ratios.sort()
    return {
        "median": round(statistics.median(a) / statistics.median(b), 3),
        "paired_bootstrap_95": [round(ratios[int(0.025 * n_boot)], 3), round(ratios[int(0.975 * n_boot)], 3)],
        "second_faster": sum(1 for x, y in zip(a, b) if y < x),
        "pairs": n,
    }

def run_session(sess_idx: int, world_name: str, world_seed: int, evidence_dir: Path):
    rng = random.Random(world_seed)
    # 12 blocks = 2 full repetitions of all 6 permutations of the 3 lanes (36 trials/session)
    blocks = list(ALL_ORDERS) + list(ALL_ORDERS)
    rng.shuffle(blocks)
    schedule = []
    for b_idx, perm in enumerate(blocks):
        for lane in perm:
            schedule.append((b_idx, lane))

    sender_priv = Ed25519PrivateKey.generate()
    sender_pub_b64 = base64.b64encode(sender_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode("ascii")
    local_boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    # Sender local WAL FULL nonce ledger (mirrors R23J8/R23J9 sender ledger)
    s_led_path = evidence_dir / f"sender_led_{sess_idx}.sqlite3"
    s_led = sqlite3.connect(s_led_path)
    s_led.execute("PRAGMA journal_mode=WAL")
    s_led.execute("PRAGMA synchronous=FULL")
    s_led.execute("CREATE TABLE sent (n TEXT PRIMARY KEY, lane TEXT)")
    s_led.commit()

    launch = "exec(__import__('base64').b64decode('" + base64.b64encode(WORKER_CODE.encode()).decode() + "'))"
    cmd = [
        "ssh", "-T", "-o", "ControlPath=none", "-o", "BatchMode=yes",
        "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no",
        "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
        ACER_TARGET, f'/usr/bin/python3 -IB -c "{launch}"'
    ]
    t0 = clock()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        write_frame(proc.stdin, {
            "world_seed": world_seed,
            "world_name": world_name,
            "sender_pub": sender_pub_b64,
            "graph_c": base64.b64encode((TA / "graph.c").read_bytes()).decode("ascii"),
            "split_bin": base64.b64encode((TA / "split.bin").read_bytes()).decode("ascii"),
            "schedule": schedule,
        })
        ready = read_frame(proc.stdout)
        assert ready["type"] == "ready"
        peer_boot = ready["boot_id"]
        assert peer_boot != local_boot, f"boot_ids must differ: {local_boot} == {peer_boot}"
        peer_pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(ready["peer_pub"]))
        setup_ms = (clock() - t0) / 1e6

        # Measure 5 SSH echo RTTs
        rtts = []
        for i in range(5):
            tp = clock()
            write_frame(proc.stdin, {"type": "ping", "i": i})
            pong = read_frame(proc.stdout)
            assert pong["type"] == "pong" and pong["i"] == i
            rtts.append((clock() - tp) / 1e6)
        echo_ms = statistics.median(rtts)

        trials = []
        for idx, (b_idx, lane) in enumerate(schedule):
            ts = clock()
            write_frame(proc.stdin, {"type": "begin", "idx": idx, "block": b_idx, "lane": lane})
            ch = read_frame(proc.stdout)
            assert ch["type"] == "challenge" and ch["body"]["idx"] == idx

            tv = clock()
            peer_pub.verify(base64.b64decode(ch["sig"]), canonical(ch["body"]))
            s_verify = clock() - tv

            tl = clock()
            s_led.execute("INSERT INTO sent VALUES (?, ?)", (ch["body"]["nonce"], lane))
            s_led.commit()
            s_ledger = clock() - tl

            lease_body = {"idx": idx, "lane": lane, "nonce": ch["body"]["nonce"], "world": world_name, "r23j9_ancestor": R23J9_SEAL}
            tsig = clock()
            lease_sig = base64.b64encode(sender_priv.sign(canonical(lease_body))).decode("ascii")
            s_sign = clock() - tsig
            write_frame(proc.stdin, {"type": "lease", "body": lease_body, "sig": lease_sig})

            res = read_frame(proc.stdout)
            assert res["type"] == "result" and res["body"]["status"] == "R24_TEST_REUSE"
            tv2 = clock()
            peer_pub.verify(base64.b64decode(res["sig"]), canonical(res["body"]))
            s_verify += clock() - tv2

            wall_ns = clock() - ts
            trials.append({
                "idx": idx,
                "block": b_idx,
                "lane": lane,
                "wall_ms": wall_ns / 1e6,
                "sender_verify_ms": s_verify / 1e6,
                "sender_ledger_ms": s_ledger / 1e6,
                "sender_sign_ms": s_sign / 1e6,
            })

        summary = read_frame(proc.stdout)
        assert summary["type"] == "summary"
        rc = proc.wait(timeout=30)
        assert rc == 0, f"peer exit {rc}"

        for tr, pm in zip(trials, summary["metrics"]):
            assert tr["idx"] == pm["idx"] and tr["lane"] == pm["lane"]
            tr["peer"] = {k: (v / 1e6 if isinstance(v, int) and k not in ("idx", "block") else v) for k, v in pm.items()}

        return {
            "session_index": sess_idx,
            "world_name": world_name,
            "world_seed": world_seed,
            "local_boot_id": local_boot,
            "peer_boot_id": peer_boot,
            "setup_ms": round(setup_ms, 3),
            "echo_ms": round(echo_ms, 3),
            "zip_sha": ready["zip_sha"],
            "zip_size": ready["zip_size"],
            "peer_so_sha": ready["so_sha"],
            "close_verified": summary["close_verified"],
            "trials": trials,
        }
    finally:
        s_led.close()
        for ext in ("", "-wal", "-shm"):
            p = Path(str(s_led_path) + ext)
            if p.exists():
                p.unlink()
        if proc.poll() is None:
            proc.kill()

def main():
    os.umask(0o077)
    ev = Path(tempfile.mkdtemp(prefix="PROBATIO-R24-LIVE.", dir="/data/byron"))
    print("EVIDENCE_ROOT=" + str(ev), flush=True)

    worlds = [
        ("INVENTIO-R24-WORLD-1", 240101),
        ("INVENTIO-R24-WORLD-2", 240202),
        ("INVENTIO-R24-WORLD-3", 240303),
        ("INVENTIO-R24-WORLD-4", 240404),
    ]
    sessions = []
    for idx, (wname, wseed) in enumerate(worlds):
        s = run_session(idx, wname, wseed, ev)
        sessions.append(s)
        by_lane = {l: [t["wall_ms"] for t in s["trials"] if t["lane"] == l] for l in LANES}
        print(
            f"SESSION {idx+1}/4 ({wname}) echo={s['echo_ms']:.3f}ms | "
            + " | ".join(f"{l}={statistics.median(by_lane[l]):.3f}ms" for l in LANES),
            flush=True,
        )

    # Compute 2 campaigns (sessions 0-1 and 2-3), 24 paired blocks each
    campaigns = []
    for c_idx, pair in enumerate(((0, 1), (2, 3))):
        paired = {l: [] for l in LANES}
        for si in pair:
            s = sessions[si]
            for b in range(12):
                b_rows = {t["lane"]: t["wall_ms"] for t in s["trials"] if t["block"] == b}
                for l in LANES:
                    paired[l].append(b_rows[l])
        med = {l: round(statistics.median(paired[l]), 3) for l in LANES}
        p95 = {l: round(nearest_rank_p95(paired[l]), 3) for l in LANES}
        campaigns.append({
            "campaign": c_idx + 1,
            "worlds": [sessions[si]["world_name"] for si in pair],
            "median_ms": med,
            "p95_ms": p95,
            "two_barrier_under_15": med["r24_two_barrier"] < 15.0,
            "two_barrier_under_10": med["r24_two_barrier"] < 10.0,
            "two_barrier_p95_under_29": p95["r24_two_barrier"] < 29.0,
            "unified_under_15": med["r24_unified"] < 15.0,
            "unified_under_10": med["r24_unified"] < 10.0,
            "unified_p95_under_29": p95["r24_unified"] < 29.0,
            "baseline_over_two_barrier": paired_bootstrap_ratio(paired["r23j9_baseline"], paired["r24_two_barrier"], seed=24100 + c_idx),
            "baseline_over_unified": paired_bootstrap_ratio(paired["r23j9_baseline"], paired["r24_unified"], seed=24200 + c_idx),
            "two_barrier_over_unified": paired_bootstrap_ratio(paired["r24_two_barrier"], paired["r24_unified"], seed=24300 + c_idx),
        })

    # Overall phase medians across all 4 sessions (48 trials/lane, 144 total)
    phase_medians = {}
    for l in LANES:
        rows = [t for s in sessions for t in s["trials"] if t["lane"] == l]
        phase_medians[l] = {
            "wall_ms": round(statistics.median(r["wall_ms"] for r in rows), 3),
            "p95_wall_ms": round(nearest_rank_p95([r["wall_ms"] for r in rows]), 3),
            "peer_total_ms": round(statistics.median(r["peer"]["peer_total"] for r in rows), 3),
            "pack_check_ms": round(statistics.median(r["peer"]["pack_check"] for r in rows), 3),
            "history_ms": round(statistics.median(r["peer"]["history"] for r in rows), 3),
            "native_c_ms": round(statistics.median(r["peer"]["native_c"] for r in rows), 3),
            "ledger_ms": round(statistics.median(r["peer"]["ledger"] for r in rows), 3),
            "append_ms": round(statistics.median(r["peer"]["append"] for r in rows), 3),
            "archive_ms": round(statistics.median(r["peer"]["archive"] for r in rows), 3),
            "peer_sign_ms": round(statistics.median(r["peer"]["sign"] for r in rows), 3),
            "peer_verify_ms": round(statistics.median(r["peer"]["verify"] for r in rows), 3),
            "sender_verify_ms": round(statistics.median(r["sender_verify_ms"] for r in rows), 3),
            "sender_ledger_ms": round(statistics.median(r["sender_ledger_ms"] for r in rows), 3),
            "sender_sign_ms": round(statistics.median(r["sender_sign_ms"] for r in rows), 3),
        }

    passport = {
        "schema": "PROBATIO/R24-LIVE/1",
        "mode": "SSH_TWO_BOOT_IDS_MULTI_WORLD",
        "r23j9_ancestor_seal": R23J9_SEAL,
        "r24_qual_ancestor_seal": QUAL_SEAL,
        "local_boot_id": sessions[0]["local_boot_id"],
        "peer_boot_id": sessions[0]["peer_boot_id"],
        "sessions_count": len(sessions),
        "trials_total": sum(len(s["trials"]) for s in sessions),
        "worlds_tested": [s["world_name"] for s in sessions],
        "echo_ms_by_session": [s["echo_ms"] for s in sessions],
        "campaigns": campaigns,
        "phase_medians_ms": phase_medians,
        "two_barrier_under_15_both": all(c["two_barrier_under_15"] for c in campaigns),
        "two_barrier_under_10_both": all(c["two_barrier_under_10"] for c in campaigns),
        "two_barrier_p95_under_29_both": all(c["two_barrier_p95_under_29"] for c in campaigns),
        "unified_under_15_both": all(c["unified_under_15"] for c in campaigns),
        "unified_under_10_both": all(c["unified_under_10"] for c in campaigns),
        "unified_p95_under_29_both": all(c["unified_p95_under_29"] for c in campaigns),
        "execution_authority": "NONE",
        "production_changes": False,
        "hardware_attestation": False,
        "bpf_enforcement": "UNKNOWN",
        "live_spend": 0,
    }

    (ev / "SESSIONS.json").write_text(json.dumps(sessions, indent=2) + "\n")
    (ev / "PASSPORT.json").write_text(json.dumps(passport, indent=2) + "\n")

    sums = []
    for p in sorted(ev.iterdir()):
        if p.is_file() and p.name != "SHA256SUMS":
            sums.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n")
    (ev / "SHA256SUMS").write_text("".join(sums))
    seal = hashlib.sha256((ev / "SHA256SUMS").read_bytes()).hexdigest()

    print(json.dumps(passport, indent=2))
    print("R24_LIVE_SEAL=" + seal)
    print("R24_LIVE_BENCH_PASS")

if __name__ == "__main__":
    main()
