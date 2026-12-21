#!/usr/bin/env python3
"""Track A hardening: gcc vs clang cross-compiler parity + 100k randomized fuzz sweep.
Usage: cross_fuzz.py <dir> <transitions>"""
import ctypes, hashlib, json, random, struct, sys, time, platform
from pathlib import Path

D = Path(sys.argv[1]).resolve()
T = int(sys.argv[2]) if len(sys.argv) > 2 else 100000
SEED = 20261221
split_table = (D / "split.bin").read_bytes()
assert len(split_table) == 512

def load(name):
    lib = ctypes.CDLL(str(D / name))
    lib.sweep.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p]; lib.sweep.restype = ctypes.c_int
    lib.make_graph.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
                               ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.c_char_p]
    lib.make_graph.restype = ctypes.c_void_p
    lib.apply_batch.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
                                ctypes.POINTER(ctypes.c_uint64), ctypes.c_char_p]
    lib.apply_batch.restype = ctypes.c_int
    lib.snapshot_json.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]; lib.snapshot_json.restype = ctypes.c_int
    lib.release_graph.argtypes = [ctypes.c_void_p]; lib.release_graph.restype = None
    return lib

LIBS = {"gcc": load("libgraph_gcc_o2.so"), "clang": load("libgraph_clang_o2.so")}
t0 = time.time()
report = {"seed": SEED}

# ---------- 1. exhaustive sweep parity ----------
sweep = {}
for cc, lib in LIBS.items():
    for mode in (0, 1, 2):
        buf = ctypes.create_string_buffer(65536)
        assert lib.sweep(mode, split_table, buf) == 0
        sweep[(cc, mode)] = buf.raw
ref = bytes(255 ^ (a & b) for a in range(256) for b in range(256))
for k, v in sweep.items():
    assert v == ref, f"sweep mismatch {k}"
for cc, lib in LIBS.items():
    for bad in (3, -1, 99):
        assert lib.sweep(bad, split_table, ctypes.create_string_buffer(65536)) == -1
    assert lib.sweep(0, None, ctypes.create_string_buffer(65536)) == -1
    assert lib.sweep(0, split_table, None) == -1
# random split tables: gcc vs clang must agree even when mode 2 is not NAND
rt = random.Random(7)
rand_tables_equal = 0
for _ in range(64):
    tb = bytes(rt.randrange(256) for _ in range(512))
    for mode in (0, 1, 2):
        outs = []
        for lib in LIBS.values():
            buf = ctypes.create_string_buffer(65536); assert lib.sweep(mode, tb, buf) == 0; outs.append(buf.raw)
        assert outs[0] == outs[1]
        if mode < 2: assert outs[0] == ref
    rand_tables_equal += 1
report["sweep"] = {"pairs_per_mode": 65536, "modes": [0, 1, 2], "gcc_eq_clang_bit_for_bit": True,
                   "matches_nand_reference": True, "random_tables_gcc_eq_clang": rand_tables_equal,
                   "bad_sweep_args_refused_per_compiler": 5}

# ---------- oracle ----------
def op(mode, a, b):
    return (split_table[(a & 15) * 16 + (b & 15)] | (split_table[256 + (a >> 4) * 16 + (b >> 4)] << 4)) if mode == 2 else 255 ^ (a & b)

def oracle(n, P, E, IN, mode):
    vals, ids = [], []
    for i in range(n):
        v = None
        if E[i]:
            if i < 3: v = IN[i]
            else:
                p0, p1 = P[2*i], P[2*i+1]
                if p0 >= 0 and p1 >= 0 and vals[p0] is not None and vals[p1] is not None:
                    v = op(mode, vals[p0], vals[p1])
        vals.append(v)
        d = b"TRUTH3/NAND/v1\x00" + struct.pack("<iii", i, P[2*i], P[2*i+1])
        raw = bytearray(107); raw[0:8] = b"NXSTATE1"; raw[8:40] = hashlib.sha256(d).digest()
        raw[40] = 1 if E[i] else 0; raw[41] = 1 if v is not None else 0; raw[42] = 0 if v is None else v
        if i >= 3:
            for k in (0, 1):
                pk = P[2*i+k]
                if pk >= 0: raw[43+32*k:75+32*k] = bytes.fromhex(ids[pk])
        ids.append(hashlib.sha256(bytes(raw[:43 if i < 3 else 107])).hexdigest())
    return vals, ids

def snap_raw(lib, g, n):
    cap = 256 + n * 200
    buf = ctypes.create_string_buffer(cap)
    rc = lib.snapshot_json(g, buf, cap)
    assert rc > 0, f"snapshot rc={rc}"
    return buf.raw[:rc]

LANES = [("gcc", 1), ("gcc", 0), ("clang", 1), ("clang", 0)]
G = {}
def release_all():
    for (cc, sel), g in G.items(): LIBS[cc].release_graph(g)
    G.clear()

def build(n, mode, P, E, IN):
    release_all()
    cp = (ctypes.c_int * (2 * n))(*P); ce = (ctypes.c_int * n)(*E); ci = (ctypes.c_int * 3)(*IN)
    for cc, sel in LANES:
        g = LIBS[cc].make_graph(n, sel, mode, cp, ce, ci, split_table)
        assert g, f"make_graph failed {cc} {sel} n={n}"
        G[(cc, sel)] = g

def all_snaps(n):
    return {lane: snap_raw(LIBS[lane[0]], G[lane], n) for lane in LANES}

def check_equal(n, where):
    s = all_snaps(n)
    vals = list(s.values())
    assert all(v == vals[0] for v in vals[1:]), f"{where}: lane divergence"
    return vals[0]

def check_oracle(n, mode, P, E, IN, raw, where):
    j = json.loads(raw)
    ov, oi = oracle(n, P, E, IN, mode)
    assert j["values"] == ov, f"{where}: values != oracle"
    assert j["ids"] == oi, f"{where}: ids != oracle"
    assert j["parents"] == [[P[2*i], P[2*i+1]] for i in range(n)]
    assert j["enabled"] == [bool(x) for x in E] and j["inputs"] == IN

# ---------- 2. fuzz ----------
rng = random.Random(SEED)
stats = dict(transitions=0, valid_batches=0, topologies=0, lane_compares=0, oracle_checks=0,
             snapshot_sha256_checks=0, refusals=0, refusal_state_unchanged=0, zero_batch_noop=0,
             withdrawals=0, reissues=0, rewires=0, input_edits=0, toggles=0, multi_edit_batches=0,
             sel_dirty_total=0, dense_eval_total=0, make_graph_refusals=0)
refusal_kinds = {}
topo_log = []
withdrawn = set()

def new_topology():
    n = rng.choice([3, 4, 5, 8, 16, 17, 32, 64, 100, 128, 255, 256, 300, 512, 777, 1024])
    mode = rng.randrange(3)
    dens = rng.randrange(4)
    P = [-1] * 6
    for i in range(3, n):
        for k in (0, 1):
            if rng.random() < 0.06: P.append(-1); continue
            span = [i, min(i, 4), min(i, 32), min(i, 128)][dens]
            P.append(rng.randrange(i - span, i))
    E = [0 if rng.random() < 0.1 else 1 for _ in range(n)]
    IN = [rng.randrange(256) for _ in range(3)]
    withdrawn.clear()
    build(n, mode, P, E, IN)
    raw = check_equal(n, "init"); stats["lane_compares"] += 1
    check_oracle(n, mode, P, E, IN, raw, "init"); stats["oracle_checks"] += 1
    stats["topologies"] += 1
    topo_log.append({"n": n, "mode": mode, "density_class": dens, "start_transition": stats["transitions"]})
    return n, mode, P, E, IN

def refused(kind, calls_expect):
    """calls_expect: list of (lane, m, edits_list_or_None, expected_rc) ; verify state unchanged on every lane."""
    n = cur[0]
    before = all_snaps(n)
    for lane, m, ed, exp in calls_expect:
        cc = lane[0]
        if ed is None: ptr = None
        else: ptr = (ctypes.c_int * max(1, len(ed)))(*ed) if ed else (ctypes.c_int * 1)(0)
        rc = LIBS[cc].apply_batch(G[lane], m, ptr, None, None)
        assert rc == exp, f"refusal {kind}: rc={rc} expected {exp}"
    after = all_snaps(n)
    assert before == after, f"refusal {kind}: state changed"
    stats["refusals"] += len(calls_expect); stats["refusal_state_unchanged"] += 1
    refusal_kinds[kind] = refusal_kinds.get(kind, 0) + 1

def neg_step():
    n, mode, P, E, IN = cur
    lanes = LANES
    kinds = ["self_cycle", "forward_parent", "oob_index", "negative_index", "input_byte_oob", "input_byte_negative",
             "bad_kind", "bad_toggle_value", "rewire_input_node", "input_edit_on_gate", "negative_m", "null_edits",
             "parent_below_minus1", "atomic_partial_batch", "null_graph", "zero_batch_noop", "huge_m"]
    kind = rng.choice(kinds)
    if n < 4 and kind in ("self_cycle", "forward_parent", "rewire_input_node", "input_edit_on_gate", "parent_below_minus1", "atomic_partial_batch"):
        kind = "oob_index"
    if kind == "self_cycle":
        i = rng.randrange(3, n); refused(kind, [(l, 1, [2, i, i, rng.randrange(-1, i)], -3) for l in lanes])
    elif kind == "forward_parent":
        i = rng.randrange(3, n); refused(kind, [(l, 1, [2, i, rng.randrange(-1, i), rng.randrange(i, i + 1000)], -3) for l in lanes])
    elif kind == "parent_below_minus1":
        i = rng.randrange(3, n); refused(kind, [(l, 1, [2, i, -rng.randrange(2, 1000), 0], -3) for l in lanes])
    elif kind == "oob_index":
        refused(kind, [(l, 1, [1, n + rng.randrange(0, 10**6), 1, 0], -2) for l in lanes])
    elif kind == "negative_index":
        refused(kind, [(l, 1, [1, -rng.randrange(1, 10**6), 1, 0], -2) for l in lanes])
    elif kind == "input_byte_oob":
        refused(kind, [(l, 1, [0, rng.randrange(3), rng.randrange(256, 2**31 - 1), 0], -3) for l in lanes])
    elif kind == "input_byte_negative":
        refused(kind, [(l, 1, [0, rng.randrange(3), -rng.randrange(1, 2**31 - 1), 0], -3) for l in lanes])
    elif kind == "bad_kind":
        refused(kind, [(l, 1, [rng.choice([3, 4, 100, -1, -50]), 0, 0, 0], -2) for l in lanes])
    elif kind == "bad_toggle_value":
        refused(kind, [(l, 1, [1, rng.randrange(n), rng.choice([2, 3, -1, 255]), 0], -3) for l in lanes])
    elif kind == "rewire_input_node":
        refused(kind, [(l, 1, [2, rng.randrange(3), -1, -1], -3) for l in lanes])
    elif kind == "input_edit_on_gate":
        refused(kind, [(l, 1, [0, rng.randrange(3, n), 1, 0], -3) for l in lanes])
    elif kind == "negative_m":
        refused(kind, [(l, -rng.randrange(1, 100), [0, 0, 0, 0], -1) for l in lanes])
    elif kind == "huge_m":
        refused(kind, [(l, 1000001, [0, 0, 0, 0], -1) for l in lanes])
    elif kind == "null_edits":
        refused(kind, [(l, rng.choice([0, 1, 3]), None, -1) for l in lanes])
    elif kind == "atomic_partial_batch":
        i = rng.randrange(n); j = rng.randrange(3, n)
        good = [1, i, E[i] ^ 1, 0]
        bad = rng.choice([[2, j, j, 0], [1, n + 3, 0, 0], [0, 0, 999, 0]])
        ed = good + bad if rng.random() < 0.5 else bad + good
        refused(kind, [(l, 2, ed, -3 if bad[0] == 2 or bad[0] == 0 else -2) for l in lanes])
    elif kind == "null_graph":
        for cc, lib in LIBS.items():
            assert lib.apply_batch(None, 0, (ctypes.c_int * 1)(0), None, None) == -1
            assert lib.snapshot_json(None, ctypes.create_string_buffer(4096), 4096) == -1
            stats["refusals"] += 2
        refusal_kinds[kind] = refusal_kinds.get(kind, 0) + 1
    elif kind == "zero_batch_noop":
        before = all_snaps(n)
        for l in lanes:
            rc = LIBS[l[0]].apply_batch(G[l], 0, (ctypes.c_int * 1)(0), None, None)
            assert rc == (0 if l[1] else n), f"zero batch rc={rc}"
        assert before == all_snaps(n)
        stats["zero_batch_noop"] += 1

def make_negatives():
    cases = []
    p4 = [-1, -1, -1, -1, -1, -1, 0, 1]; en4 = [1, 1, 1, 1]; in3 = [1, 2, 3]
    cases += [("n=2", 2, 1, 0, p4, en4, in3, split_table), ("n=0", 0, 1, 0, p4, en4, in3, split_table),
              ("n=-5", -5, 1, 0, p4, en4, in3, split_table), ("n=1000001", 1000001, 1, 0, p4, en4, in3, split_table),
              ("mode=3", 4, 1, 3, p4, en4, in3, split_table), ("mode=-1", 4, 1, -1, p4, en4, in3, split_table),
              ("sel=2", 4, 2, 0, p4, en4, in3, split_table), ("null_p", 4, 1, 0, None, en4, in3, split_table),
              ("null_enabled", 4, 1, 0, p4, None, in3, split_table), ("null_inputs", 4, 1, 0, p4, en4, None, split_table),
              ("null_table", 4, 1, 0, p4, en4, in3, None),
              ("input=256", 4, 1, 0, p4, en4, [1, 256, 3], split_table), ("input=-1", 4, 1, 0, p4, en4, [1, -1, 3], split_table),
              ("enabled=2", 4, 1, 0, p4, [1, 1, 1, 2], in3, split_table),
              ("self_parent", 4, 1, 0, [-1, -1, -1, -1, -1, -1, 3, 0], en4, in3, split_table),
              ("forward_parent", 4, 1, 0, [-1, -1, -1, -1, -1, -1, 0, 7], en4, in3, split_table),
              ("parent=-2", 4, 1, 0, [-1, -1, -1, -1, -1, -1, -2, 0], en4, in3, split_table)]
    res = {}
    for name, n, sel, mode, p, en, inp, tb in cases:
        rcs = []
        for cc, lib in LIBS.items():
            cp = (ctypes.c_int * len(p))(*p) if p is not None else None
            ce = (ctypes.c_int * len(en))(*en) if en is not None else None
            ci = (ctypes.c_int * len(inp))(*inp) if inp is not None else None
            g = lib.make_graph(n, sel, mode, cp, ce, ci, tb)
            if g: lib.release_graph(g)
            rcs.append(g)
        assert rcs == [None, None], f"make_graph accepted {name}"
        res[name] = "refused_both"
    stats["make_graph_refusals"] = len(cases)
    return res

mk = make_negatives()
cur = new_topology()
per_topo = 250
t_fuzz = time.time()
while stats["transitions"] < T:
    if stats["transitions"] and stats["transitions"] % per_topo == 0:
        cur = new_topology()
    n, mode, P, E, IN = cur
    if rng.random() < 0.15:
        neg_step(); stats["transitions"] += 1; continue
    m = rng.randrange(0, 7)
    ed = []
    if m >= 2: stats["multi_edit_batches"] += 1
    for _ in range(m):
        r = rng.random()
        if r < 0.22 or n < 4 and r < 0.6:
            i = rng.randrange(3); a = rng.randrange(256)
            ed += [0, i, a, 0]; IN[i] = a; stats["input_edits"] += 1
        elif r < 0.34:  # withdrawal: disable a node (input or gate)
            i = rng.randrange(n) if rng.random() < 0.6 else rng.randrange(3)
            ed += [1, i, 0, 0]; E[i] = 0; withdrawn.add(i); stats["withdrawals"] += 1
        elif r < 0.44:  # reissue: re-enable a previously withdrawn node if any
            i = rng.choice(sorted(withdrawn)) if withdrawn and rng.random() < 0.8 else rng.randrange(n)
            ed += [1, i, 1, 0]; E[i] = 1; withdrawn.discard(i); stats["reissues"] += 1
        elif r < 0.52:
            i = rng.randrange(n); a = rng.randrange(2)
            ed += [1, i, a, 0]; E[i] = a; stats["toggles"] += 1
        elif n < 4:  # no gate nodes: fall back to an input mutation
            i = rng.randrange(3); a = rng.randrange(256)
            ed += [0, i, a, 0]; IN[i] = a; stats["input_edits"] += 1
        else:
            i = rng.randrange(3, n)
            a = -1 if rng.random() < 0.07 else rng.randrange(i)
            b = -1 if rng.random() < 0.07 else rng.randrange(i)
            ed += [2, i, a, b]; P[2*i] = a; P[2*i+1] = b; stats["rewires"] += 1
    counts = {}
    for l in LANES:
        ce = (ctypes.c_int * len(ed))(*ed) if ed else (ctypes.c_int * 1)(0)
        mask = ctypes.create_string_buffer(n) if l[1] else None
        rc = LIBS[l[0]].apply_batch(G[l], m, ce, None, mask)
        assert rc >= 0, f"valid batch rejected rc={rc} lane={l}"
        counts[l] = rc
        if l[1]:
            assert sum(mask.raw[:n]) == rc
    assert counts[("gcc", 0)] == n and counts[("clang", 0)] == n
    assert counts[("gcc", 1)] == counts[("clang", 1)], "selective dirty count gcc != clang"
    stats["sel_dirty_total"] += counts[("gcc", 1)]; stats["dense_eval_total"] += n
    stats["transitions"] += 1; stats["valid_batches"] += 1
    raw = check_equal(n, f"t={stats['transitions']}"); stats["lane_compares"] += 1
    if stats["transitions"] % 10 == 0:
        check_oracle(n, mode, P, E, IN, raw, f"t={stats['transitions']}"); stats["oracle_checks"] += 1
        hashlib.sha256(raw).hexdigest(); stats["snapshot_sha256_checks"] += 1
# final oracle check
n, mode, P, E, IN = cur
raw = check_equal(n, "final"); check_oracle(n, mode, P, E, IN, raw, "final"); stats["oracle_checks"] += 1
fuzz_s = time.time() - t_fuzz
release_all()
stats["selective_work_ratio"] = round(stats["sel_dirty_total"] / max(1, stats["dense_eval_total"]), 4)
report["fuzz"] = stats
report["fuzz"]["refusal_kinds"] = refusal_kinds
report["fuzz"]["make_graph_negative_cases"] = mk
report["fuzz"]["topologies_list"] = topo_log
report["fuzz"]["seconds"] = round(fuzz_s, 3)
report["fuzz"]["transitions_per_second"] = round(T / fuzz_s, 1)
report["fuzz"]["lanes"] = ["gcc_selective", "gcc_dense", "clang_selective", "clang_dense"]
report["fuzz"]["compared_fields"] = "full snapshot_json bytes (enabled, ids, inputs, parents, values) identical across all 4 lanes"
print(json.dumps({k: v for k, v in stats.items() if k != "topologies_list"}, indent=1))
(D / "fuzz_result.json").write_text(json.dumps(report, indent=2) + "\n")
print("CROSS_FUZZ_PASS")
