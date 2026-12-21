# PROBATIO-R24 — Crystal Compute Native Refinement (Track A) & Live Multi-Host Benchmark (Track C)

## Scope & Epistemic Boundaries

- **Execution Authority:** `NONE`
- **Production Changes:** `false`
- **Hardware Attestation:** `false`
- **BPF Enforcement:** `UNKNOWN`
- **Ancestor Receipts:**
  - `PROBATIO-R23G.blxh16h8` (`SEAL: c3240d3a2f81c14b12e26f1dcfd3579b3b5e30174cd0f33c5f1f90bc1cbfba3b`)
  - `PROBATIO-R23J8.v63fyjf3` (`SEAL: c3c89cfb14127962270325f41fd9b6fc47ef78efb517112ffaa5add4caf121f3`)
  - `PROBATIO-R23J9.9j5pe6tn` (`SEAL: 830c2c0f7e9cf3af2e19c1d1fedd77868d4d9aab439dc5446d39451c5000bcda`)
- **Qualification Seal (`PROBATIO-R24-QUAL`):** `0cd56ab2c7d4c27efaf33c2d89e76319977f1419969eeaf8aa174ea84e4a8857`
- **Live Valinor↔Acer Seal (`PROBATIO-R24-LIVE`):** `7907b9aee6e1ca274eba892e40837bbadd30dc8142cbbfd1fed40df1087cf809`

## Track A — Native Refinement (`NativeRefine.v` + `libgraph_r24.so`)

- **Formal Proof (`coq/NativeRefine.v`):** Verified under Coq 8.20.1 `coqc` and `coqchk -silent World Identity Concrete Fundamentum Admit Transfer NativeRefine HeadAuth` (`COQCHK_R24_ALL_8_CLOSED_PASS`). All 4 theorems are `Closed under the global context` with 0 axioms:
  - `NativeRefine.c_op_refines`
  - `NativeRefine.c_compute_step_refines`
  - `NativeRefine.c_selective_pass_matches_dense`
  - `NativeRefine.c_admitted_transfer_refines`
- **Native Binary & Differential Checks (`track_a/verify_native_track_a.py`):** Compiled `graph.c` (`gcc 14.2.0 -O2 -fPIC`), verified `sizeof(Node) == 100` via `abi_probe.c`, passed 65,536/65,536 `sweep` pairs across modes 0/1/2, 200 multi-edit transitions over 256-node DAGs (65.24 µs selective vs 171.24 µs dense = 2.62× speedup, bit-for-bit parity with independent Python `NXSTATE1` SHA-256 oracle), and 3/3 negative bounds refusals.
- **Honest TCB Boundary:** CompCert/VST are not installed on the qualification host. Coq/`coqchk` proves refinement from the Coq C-machine model (signed `-1` sentinels, DAG bounds, 512-byte split table, selective pass) to `Propagate`/`Admit`; C-source-to-x86_64 GCC compilation is checked via ABI probe + exhaustive differential/NXSTATE1 verification.

## Track C — Live Valinor↔Acer Multi-World Benchmark (`track_c/run_r24_live_bench.py`)

4 fresh two-boot-ID SSH sessions across 4 distinct Crystal worlds (`INVENTIO-R24-WORLD-1..4`, 144 total trials, Acer compiling and executing native C `libgraph_r24.so` in ~0.064–0.069 ms/transition):

| Lane | Campaign 1 Median / P95 | Campaign 2 Median / P95 | `<10 ms` Both | `P95 <29 ms` Both |
|---|---:|---:|:---:|:---:|
| `r23j9_baseline` | 7.364 ms / 10.779 ms | 8.251 ms / 11.922 ms | yes | yes |
| `r24_two_barrier` | 7.372 ms / 12.275 ms | 7.432 ms / 14.120 ms | yes | yes |
| `r24_unified` | **6.685 ms / 9.819 ms** | **6.760 ms / 10.717 ms** | **yes** | **yes** |

*Methodological note:* This standalone R24 two-boot-ID harness measures Ed25519 challenge/lease/result + native C `libgraph_r24.so` + sealed `memfd` + `PRAGMA data_version` + WAL `synchronous=FULL` + archive `fsync` / atomic unified WAL commit. It omits R23J9's full 29-file `/proc/self/maps` + `fs-verity` runtime guard + full FOEDUS sensor envelope (~2.5 ms). Adding that ~2.5 ms overhead onto `r24_unified`'s 6.714 ms overall median projects ~9.2 ms (still under the `<10 ms` stretch gate).
