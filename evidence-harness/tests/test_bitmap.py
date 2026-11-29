"""GB-21 #7: Bitmap lattice query. Receipt 16.68x + recompile and re-run bitmap.c on the runner."""
import csv, collections, statistics, subprocess, shutil, os, json
from pathlib import Path
import pytest
from _util import FX

def medians(rows):
    g = collections.defaultdict(list)
    for r in rows: g[(int(r["positions"]), int(r["density"]), r["lane"])].append(int(r["query_ns"]))
    return {k: statistics.median(v) for k, v in g.items()}

@pytest.mark.receipt
def test_receipt_16_68x_records_scalar_vs_bitmap_avx2_16M_d99():
    m = medians(csv.DictReader(open(FX / "bitmap/trials.csv")))
    sp = m[(16777216, 99, "records_scalar")] / m[(16777216, 99, "bitmap_avx2")]
    assert round(sp, 2) == 16.68

@pytest.mark.receipt
def test_receipt_16_68x_is_the_best_cell_not_typical():
    m = medians(csv.DictReader(open(FX / "bitmap/trials.csv")))
    sps = [m[(n, d, "records_auto")] / m[(n, d, "bitmap_avx2")] for n in (16777216,) for d in (1, 50, 99)]
    assert min(sps) < 16.68  # the headline is a peak, other 16M cells are lower

@pytest.mark.rerun
@pytest.mark.skipif(shutil.which("gcc") is None, reason="needs gcc")
def test_rerun_bitmap_exact_and_speedup_band(tmp_path):
    exe = tmp_path / "bitmap"
    subprocess.run(["gcc", "-O3", "-Wall", "-Wextra", "-Werror", str(FX / "bitmap/bitmap.c"), "-o", str(exe)], check=True)
    n = os.environ.get("BITMAP_MAX", "1048576")
    p = subprocess.run([str(exe), n], capture_output=True, text=True, check=True, timeout=300)
    assert "BITMAP_EXACT=PASS" in p.stderr
    m = medians(csv.DictReader(p.stdout.splitlines()))
    best = "bitmap_avx2" if "AVX2=1" in p.stderr else "bitmap_scalar"
    top = int(n)
    sp = statistics.median(m[(top, d, "records_scalar")] / m[(top, d, best)] for d in (1, 50, 99))
    out = Path(os.environ.get("BENCH_OUT", tmp_path)); out.mkdir(parents=True, exist_ok=True)
    (out / "bitmap_rerun.json").write_text(json.dumps({"positions": top, "lane": best, "median_speedup": sp, "stderr": p.stderr}))
    # Tolerance band: Lenovo got ~42-46x at 1M. Shared runners are noisy -> require a clear >=5x win.
    assert sp >= 5.0, sp
