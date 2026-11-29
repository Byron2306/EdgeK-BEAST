# BEAST evidence harness (CI "next best thing" to native runs)

Built 2026-11-29 from the Lenovo's known-good tree (commit 2d084b04) and receipt dirs, read-only.
Runs on stock GitHub `ubuntu-latest`: no GPU, no BPF, no root, no secrets, no paid calls.

| GB-21 item | What CI does | Status |
|---|---|---|
| 1 crystal_tongue c2_delta | receipt check + re-runs the original `compressio.py` (bytes must match Lenovo exactly) | pass |
| 2 HOMEOSTASIS CANTOPEN | original harness not found -> skip; generic 24-opener WAL probe only | skip + generic pass |
| 3 crystal through COMMONS | needs live node lattice + provider keys | skip |
| 4 Anima fd handoff | real worker->supervisor->replacement SCM_RIGHTS handoff of 6 fds, worker death, same TCP conn | pass |
| 5 Mycelium policy | 415/845 recomputed from raw cells; original Eval class vs oracle; corruption guard exercised | pass |
| 6 Endogenesis on/off | no receipt located | skip |
| 7 Bitmap lattice | 16.68x recomputed from trials.csv; bitmap.c recompiled + re-run (>=5x band) | pass |
| LOCK-GENESIS | 100/100 receipt + userspace SQLite terminal arbitration re-run (2/8/32 racers x5) | pass |
| Claims | G6 91 events / zero-token: strict xfail (refuted). HERMES R1 failed, R2 passed. SAPIENTIA 1.3837x artifact exists | xfail / pass |

`bench/run_bench.py` re-runs Compressio (full 324 trials) and Bitmap (16M) and uploads JSON as an artifact.
Fixtures are trimmed copies (see FIXTURES.md). Original code is under `beast_src/` (same LICENSE).
