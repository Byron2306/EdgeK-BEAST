"""Benchmark job: re-run Compressio (full 324-trial grid) and Bitmap (16M) on the runner, compare to Lenovo receipts.
Writes bench-out/*.json for upload as a CI artifact. Exits non-zero only on correctness failure, not on speed."""
import json, os, sys, subprocess, tempfile, csv, statistics, collections, platform, shutil, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "beast_src")); sys.path.insert(0, str(ROOT / "fixtures/compressio"))
OUT = Path(os.environ.get("BENCH_OUT", ROOT / "bench-out")); OUT.mkdir(parents=True, exist_ok=True)
env = {"python": sys.version.split()[0], "machine": platform.machine(), "cpus": os.cpu_count(),
       "cpu": next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), "?")}

# Compressio
d = Path(tempfile.mkdtemp()) / "run"; t = time.time()
subprocess.run([sys.executable, str(ROOT / "fixtures/compressio/compressio.py"), str(d)], check=True, cwd=ROOT,
               env={**os.environ, "PYTHONPATH": str(ROOT / "beast_src")}, stdout=subprocess.DEVNULL)
ci = json.loads((d / "summary.json").read_text()); lenovo = json.loads((ROOT / "fixtures/compressio/summary.json").read_text())
def ms(L, k): return (L[k]["encode_ns"] + L[k]["decode_verify_ns"]) / 1e6
comp = {"env": env, "wall_s": round(time.time() - t, 2), "trials": ci["trials"], "verified": ci["verified"],
        "bytes_identical_to_lenovo": all(ci["lanes"][k]["bytes"] == lenovo["lanes"][k]["bytes"] for k in lenovo["lanes"]),
        "c2_delta_saving_pct": round(100 * (1 - ci["lanes"]["c2_delta"]["bytes"] / ci["lanes"]["json"]["bytes"]), 2),
        "ms": {k: {"ci": round(ms(ci["lanes"], k)), "lenovo": round(ms(lenovo["lanes"], k))} for k in lenovo["lanes"]},
        "c2_delta_over_json_time_ratio": {"ci": round(ms(ci["lanes"], "c2_delta") / ms(ci["lanes"], "json"), 2),
                                          "lenovo": round(ms(lenovo["lanes"], "c2_delta") / ms(lenovo["lanes"], "json"), 2)}}
(OUT / "compressio.json").write_text(json.dumps(comp, indent=2)); shutil.copy(d / "trials.jsonl", OUT / "compressio-trials.jsonl")

# Bitmap
exe = Path(tempfile.mkdtemp()) / "bitmap"
subprocess.run(["gcc", "-O3", "-Wall", "-Wextra", "-Werror", str(ROOT / "fixtures/bitmap/bitmap.c"), "-o", str(exe)], check=True)
p = subprocess.run([str(exe), os.environ.get("BITMAP_MAX", "16777216")], capture_output=True, text=True, check=True, timeout=600)
(OUT / "bitmap-trials.csv").write_text(p.stdout)
g = collections.defaultdict(list)
for r in csv.DictReader(p.stdout.splitlines()): g[(int(r["positions"]), int(r["density"]), r["lane"])].append(int(r["query_ns"]))
m = {k: statistics.median(v) for k, v in g.items()}; top = max(k[0] for k in m); best = "bitmap_avx2" if "AVX2=1" in p.stderr else "bitmap_scalar"
bm = {"env": env, "stderr": p.stderr.strip().splitlines(), "positions": top, "lane": best,
      "speedup_records_scalar_over_best": {d: round(m[(top, d, "records_scalar")] / m[(top, d, best)], 2) for d in (1, 50, 99)},
      "lenovo_headline": 16.68}
(OUT / "bitmap.json").write_text(json.dumps(bm, indent=2))
print(json.dumps({"compressio": comp, "bitmap": bm}, indent=2))
ok = comp["verified"] == comp["trials"] == 324 and comp["bytes_identical_to_lenovo"] and "BITMAP_EXACT=PASS" in p.stderr
sys.exit(0 if ok else 1)
