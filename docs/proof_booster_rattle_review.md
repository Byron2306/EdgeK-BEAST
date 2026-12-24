# Rattle review and selected BEAST adaptations

## Source inspected

Reviewed `anthropics/rattle` at commit `3237c1496bb7566637d2bacf51c67d8c984d4e56` (shallow clone, GitHub `main` at inspection). This is Rattle the formally verified Rust-dialect compiler and proof toolchain—not a BEAST agent runtime or transport library. No Rattle, AnTT, SCTP, or Rattle source code was copied into BEAST or made a runtime/build dependency.

Files most relevant to this transplant:

- `rattle/bootstrap/recheck/README.md`: Rattle rechecks a verdict with AnTT and then compiles the proved MIR; documents `KERNEL=both`, fresh checkout/sandbox boundaries, and the fact that a checker can otherwise share risk with the producer.
- `rattle/tests/programs/README.md` (trusted-base section): theorem artifacts bind source/spec/interface inputs; stale artifacts are refused when those inputs change; checksums catch damage but explicitly do not prevent forgery.
- `rattle/docs/THREAT_MODEL.md` and `rattle/docs/THREAT_MODEL_DETAILS.md`: separate claims, specifications, trusted components, and known gaps instead of treating a successful verifier exit as universal proof.
- `rattle/tools/tracer/README.md`: exports trace data for inspection but warns that an instrumented executable is outside the theorem. This supported keeping BEAST trace tooling explicitly evidentiary rather than calling the traces a proof of runtime correctness.

## What is now adapted in BEAST

1. **Recheck generated proof artifacts after persistence.** `scripts/proof_booster/canonical_trace_generator.py` writes the canonical trace atomically, starts `scripts/proof_booster/verify_trace_bundle.py` as a separate process to reopen and validate the bytes from disk, and registers the Evidence Bus pointer only after that check succeeds. The verifier is a distinct stdlib-only implementation that checks the outer digest, event count, exact event schema, canonical ordering, each run's ordered event hashes, globally unique event IDs, and the head map. This reduces reliance on the serializer/producer's in-memory object and catches on-disk mutation or partial writes.
2. **Bind evidence to what was checked.** The trace envelope records `event_count`, a per-run `history_heads` map, and `trace_hash`; the Evidence Bus pointer carries the same digest and `rechecked` status. Multi-run traces validate each run independently. This is analogous to Rattle's freshness/content-binding discipline, adapted to BEAST event artifacts rather than theorem caches.
3. **Keep claims scoped.** The assumption/coverage ledger continues to label critical gaps ASSUMED or UNPROVED, and `SkillTree.promote_candidate` blocks them in enforce mode. The docs explicitly say what the checker did not establish.

## Important non-equivalence / remaining limitation

Rattle's recheck path has a separately implemented proof kernel (AnTT) checking formal proof terms against a theorem. BEAST's persisted-trace verifier is a separately implemented second checker and process, but shares the trace format/hash convention, Python runtime and deployment trust domain; it is **not** an independently verified formal kernel or proof that the agent's actions were correct. The SHA-256 envelope detects accidental or partial-write changes only if the trusted hash reference is not rewritten; it is not signed or authenticated. An attacker able to rewrite both the trace and Evidence Bus index can recompute hashes. The ledger and producer remain in the trust boundary. The added feature therefore improves reproducibility, artifact integrity checks, and auditability, but should not be described as Rattle-grade formal verification.

Rattle's tracer also has detailed performance/timeline reporting. That is useful for its multithreaded compiler, but BEAST does not yet have measured BEAST-to-BEAST worker traffic or an instrumentation need that justifies importing Rattle's toolchain or a transport sidecar. No Rattle-SCTP spike was added.
