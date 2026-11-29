import os
import json
import math
import statistics as st
from pathlib import Path
from collections import defaultdict, Counter
from itertools import product

S = Path(os.environ["S"])
OUT = Path(os.environ["OUT"])

def save(name, obj):
    (OUT / name).write_text(
        json.dumps(obj, indent=2) + "\n"
    )

def median(xs):
    return st.median(xs)

def quantile(xs, p):
    xs = sorted(xs)
    i = (len(xs)-1)*p
    lo, hi = math.floor(i), math.ceil(i)
    return xs[lo] + (xs[hi]-xs[lo])*(i-lo)

def stats(xs):
    return {
        "n": len(xs),
        "min": min(xs),
        "p05": quantile(xs, .05),
        "median": median(xs),
        "p95": quantile(xs, .95),
        "max": max(xs),
        "mean": st.mean(xs),
    }

rows = [
    json.loads(line)
    for line in
    (S / "results/trials.jsonl").read_text().splitlines()
]

dims = (
    "roots", "depth", "target_overlap",
    "cost", "order"
)

lanes = "ABCDEFGH"

expected = set(product(
    [256, 1024, 4096],
    [4, 6, 8],
    [0, 50, 90, 99, 100],
    [64, 1024],
    ["sequential", "random"]
))

index = {}
configs = {}
reverse = {}
errors = []

for r in rows:
    cfg = tuple(r[k] for k in dims)
    key = (r["config"], r["rep"], r["lane"])

    if key in index:
        errors.append(["DUPLICATE_TRIAL", key])

    index[key] = r

    if configs.setdefault(r["config"], cfg) != cfg:
        errors.append(["CONFIG_DRIFT", key])

    if reverse.setdefault(cfg, r["config"]) != r["config"]:
        errors.append(["DUPLICATE_CONFIGURATION", key])

    if r["verified_roots"] != r["roots"]:
        errors.append(["ROOT_COUNT_MISMATCH", key])

    if r["wall_ns"] <= 0 or r["cpu_ns"] <= 0:
        errors.append(["INVALID_DURATION", key])

    if not 0 < r["p50_ns"] <= r["p95_ns"] <= r["p99_ns"]:
        errors.append(["INVALID_LATENCY", key])

    if not 0 <= r["actual_overlap"] <= 100:
        errors.append(["INVALID_OVERLAP", key])

    for field in ("operations", "hits"):
        if any(type(v) is not int or v < 0
               for v in r[field].values()):
            errors.append(["INVALID_COUNTER", key, field])

    for field in ("evictions", "peak_payload_bytes"):
        if type(r[field]) is not int or r[field] < 0:
            errors.append(["INVALID_COUNTER", key, field])

expected_keys = set(product(
    range(180), range(3), lanes
))

if set(index) != expected_keys:
    errors.append(["TRIAL_MATRIX_MISMATCH"])

if set(configs.values()) != expected:
    errors.append(["CONFIGURATION_MATRIX_MISMATCH"])

if len(rows) != 4320:
    errors.append(["TRIAL_COUNT_MISMATCH"])

verified = sum(r["verified_roots"] for r in rows)

if verified != 7741440:
    errors.append(["TOTAL_ROOT_COUNT_MISMATCH"])

save("validation-errors.json", errors)

if errors:
    raise SystemExit("REFUSE: INVALID_MATRIX")

print("MATRIX_VALIDATION=PASS")
print("VERIFIED_ROOTS=", verified)

pairs = []

for config in sorted(configs):
    for rep in range(3):
        a = index[config, rep, "A"]

        for lane in lanes[1:]:
            b = index[config, rep, lane]

            assert all(a[k] == b[k] for k in dims)
            assert a["actual_overlap"] == b["actual_overlap"]

            ao = sum(a["operations"].values())
            bo = sum(b["operations"].values())

            assert ao > 0

            pairs.append({
                **{k: b[k] for k in dims},
                "config": config,
                "rep": rep,
                "lane": lane,
                "actual_overlap": b["actual_overlap"],
                "wall_speedup": a["wall_ns"]/b["wall_ns"],
                "cpu_speedup": a["cpu_ns"]/b["cpu_ns"],
                "p50_speedup": a["p50_ns"]/b["p50_ns"],
                "p95_speedup": a["p95_ns"]/b["p95_ns"],
                "p99_speedup": a["p99_ns"]/b["p99_ns"],
                "wall_saved_ns": a["wall_ns"]-b["wall_ns"],
                "baseline_operations": ao,
                "reuse_operations": bo,
                "operation_reduction_pct": 100*(ao-bo)/ao,
                "hits": b["hits"],
                "operations": b["operations"],
                "evictions": b["evictions"],
                "peak_payload_bytes": b["peak_payload_bytes"],
            })

assert len(pairs) == 3780

save("paired-comparisons.json", pairs)

def summarize(group):
    speeds = [r["wall_speedup"] for r in group]

    return {
        "pairs": len(group),
        "wall_speedup": stats(speeds),
        "cpu_speedup": stats([
            r["cpu_speedup"] for r in group
        ]),
        "p99_speedup": stats([
            r["p99_speedup"] for r in group
        ]),
        "operation_reduction_pct": stats([
            r["operation_reduction_pct"] for r in group
        ]),
        "wins": sum(x > 1 for x in speeds),
        "losses": sum(x < 1 for x in speeds),
        "ties": sum(x == 1 for x in speeds),
        "material_wins_5pct": sum(x >= 1.05 for x in speeds),
        "material_losses_5pct": sum(x <= .95 for x in speeds),
        "median_payload_bytes": median([
            r["peak_payload_bytes"] for r in group
        ]),
        "median_evictions": median([
            r["evictions"] for r in group
        ]),
    }

lane_summary = {
    lane: summarize([
        r for r in pairs if r["lane"] == lane
    ])
    for lane in lanes[1:]
}

save("lane-summary.json", lane_summary)

print("=== GLOBAL LANE COMPARISONS ===")

for lane, r in lane_summary.items():
    print(
        lane,
        "median_wall_speedup=", round(
            r["wall_speedup"]["median"], 4),
        "median_cpu_speedup=", round(
            r["cpu_speedup"]["median"], 4),
        "median_p99_speedup=", round(
            r["p99_speedup"]["median"], 4),
        "wins=", r["wins"],
        "losses=", r["losses"],
        "operation_reduction_pct=", round(
            r["operation_reduction_pct"]["median"], 3),
    )

# Reduce repetitions before comparing configurations.
cells = []

for config in sorted(configs):
    for lane in lanes:
        g = [
            index[config, rep, lane]
            for rep in range(3)
        ]

        a = [
            index[config, rep, "A"]
            for rep in range(3)
        ]

        cells.append({
            "config": config,
            "lane": lane,
            **{k: g[0][k] for k in dims},
            "actual_overlap": g[0]["actual_overlap"],
            "median_wall_ns": median([
                r["wall_ns"] for r in g
            ]),
            "median_paired_speedup": median([
                x["wall_ns"]/y["wall_ns"]
                for x,y in zip(a,g)
            ]),
            "median_operations": median([
                sum(r["operations"].values()) for r in g
            ]),
            "median_payload_bytes": median([
                r["peak_payload_bytes"] for r in g
            ]),
            "median_evictions": median([
                r["evictions"] for r in g
            ]),
        })

save("configuration-cells.json", cells)

cell_index = {
    (r["config"], r["lane"]): r
    for r in cells
}

# Fastest lane per configuration, including primitive.
winners = []

for config in sorted(configs):
    g = [cell_index[config,l] for l in lanes]

    fastest = min(r["median_wall_ns"] for r in g)

    best = [
        r["lane"] for r in g
        if r["median_wall_ns"] == fastest
    ]

    winners.append({
        "config": config,
        **{k:g[0][k] for k in dims},
        "fastest_lanes": best,
        "best_wall_ns": fastest,
        "speedup_vs_primitive":
            g[0]["median_wall_ns"]/fastest,
    })

save("configuration-winners.json", winners)

print("=== FASTEST LANE COUNTS ===")
print(dict(Counter(
    "+".join(r["fastest_lanes"]) for r in winners
)))

# Stratified results.
strata = defaultdict(list)

for r in pairs:
    for dimension in dims:
        strata[
            (r["lane"], dimension, r[dimension])
        ].append(r)

stratified = []

for (lane, dim, value), group in strata.items():
    stratified.append({
        "lane": lane,
        "dimension": dim,
        "value": value,
        **summarize(group),
    })

save("stratified-results.json", stratified)

print("=== OVERLAP AMORTIZATION ===")

for order in ("sequential", "random"):
    for overlap in (0, 50, 90, 99, 100):
        result = {}

        for lane in lanes[1:]:
            g = [
                r["wall_speedup"] for r in pairs
                if r["order"] == order
                and r["target_overlap"] == overlap
                and r["lane"] == lane
            ]
            result[lane] = round(median(g), 4)

        print(order, overlap, result)

# Direct architecture comparisons.
architecture_pairs = []

for config in sorted(configs):
    for rep in range(3):
        for base, target in (
            ("F","G"), ("G","H"), ("F","H"),
            ("B","F"), ("C","F"),
            ("D","F"), ("E","F"),
        ):
            a = index[config,rep,base]
            b = index[config,rep,target]

            architecture_pairs.append({
                "config": config,
                "rep": rep,
                "base": base,
                "target": target,
                **{k:b[k] for k in dims},
                "wall_speedup":
                    a["wall_ns"]/b["wall_ns"],
                "cpu_speedup":
                    a["cpu_ns"]/b["cpu_ns"],
                "operation_delta":
                    sum(b["operations"].values())
                    -sum(a["operations"].values()),
                "payload_delta_bytes":
                    b["peak_payload_bytes"]
                    -a["peak_payload_bytes"],
                "eviction_delta":
                    b["evictions"]-a["evictions"],
            })

save("architecture-comparisons.json", architecture_pairs)

print("=== DIRECT ARCHITECTURE COMPARISONS ===")

for base,target in (
    ("F","G"), ("G","H"), ("F","H"),
    ("B","F"), ("C","F"),
    ("D","F"), ("E","F"),
):
    g = [
        r["wall_speedup"]
        for r in architecture_pairs
        if r["base"] == base and r["target"] == target
    ]

    print(
        base+"->"+target,
        "median=", round(median(g), 4),
        "wins=", sum(x > 1 for x in g),
        "losses=", sum(x < 1 for x in g),
    )

# Preserve positive and negative configuration results.
positive = sorted(
    [r for r in cells if r["lane"] != "A"],
    key=lambda r:r["median_paired_speedup"],
    reverse=True
)

negative = [
    r for r in positive
    if r["median_paired_speedup"] < 1
]

save("positive-ranked-cells.json", [
    r for r in positive
    if r["median_paired_speedup"] > 1
])

save("negative-cells.json", negative)

print("=== TOP 15 CONFIGURATION RESULTS ===")

for r in positive[:15]:
    print(json.dumps(r))

print("=== WORST 15 CONFIGURATION RESULTS ===")

for r in positive[-15:]:
    print(json.dumps(r))

print("=== FIXED SCALE COMPARISON ===")

for order in ("sequential", "random"):
    for overlap in (0,50,90,99,100):
        g = [
            r for r in cells
            if r["roots"] == 4096
            and r["depth"] == 8
            and r["cost"] == 1024
            and r["order"] == order
            and r["target_overlap"] == overlap
        ]

        print(order, overlap, {
            r["lane"]: round(
                r["median_paired_speedup"], 4
            ) for r in g
        })

summary = {
    "schema": "beast.g9.mycelium.metrica.v1",
    "matrix_valid": True,
    "configurations": len(configs),
    "trial_records": len(rows),
    "verified_roots": verified,
    "primitive_matched_pairs": len(pairs),
    "configuration_lane_cells": len(cells),
    "direct_architecture_pairs":
        len(architecture_pairs),
    "positive_configuration_cells": sum(
        r["median_paired_speedup"] > 1
        for r in positive
    ),
    "negative_configuration_cells": len(negative),
    "tied_configuration_cells": sum(
        r["median_paired_speedup"] == 1
        for r in positive
    ),
    "primitive_fastest_configurations": sum(
        "A" in r["fastest_lanes"]
        for r in winners
    ),
    "best_configuration": positive[0],
    "worst_configuration": positive[-1],
    "native_engine_inference_verified": False,
    "economic_claims_authorized": False,
    "publication_authorized": False,
}

save("summary.json", summary)

print("=== METRICA SUMMARY ===")
print(json.dumps(summary, indent=2))
