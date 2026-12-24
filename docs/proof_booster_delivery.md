# Super BEAST Proof Booster — delivery report

## 1. Verdict (≤10 lines)

**Built as an additive, opt-in subsystem** alongside SourcePlan, Policy Gates, Evidence Bus, and AgentRun storage. Shadow is the default; enforcement and a kill switch are separate. The AgentRun history verifier now runs from the existing `verify_chain` method; create gates cover session, run, worktree-mission, and Zero Desktop Review allocation paths. The persisted trace verifier now uses a distinct, standard-library implementation, and promotion-ledger parsing fails closed on malformed or unknown values. The dedicated unittest module passes 22 tests; deterministic stress detected all 1,000 seeded mutations. The repository-wide suite is **NOT RUN** because pytest is unavailable. Do not enable enforce in production yet: critical deployment, producer-history, and Evidence Bus ledger rules remain ASSUMED/UNPROVED and intentionally block Capability promotion. No Rattle/SCTP/AnTT dependency or optional spike was added.

## 2. Repo Gate

- **PASS:** current branch `arena/660cbe06-edgek-beast`, based at the supplied `9ebb40f3c237d2e57f329b6b4d3de72cdd7aff57`.
- The checkout already contained the uncommitted Proof Booster transplant when this systems-review task began. This work extends that in-place worktree; no branch switch, commit, or push was performed.
- End-of-work `git diff --check`: exit 0. Exact edits are in [`proof_booster_modified.diff`](proof_booster_modified.diff).

## 3. Run-as-is baseline

- Pre-change baseline: **NOT RUN**. `python3 -m pytest --version` failed: `/usr/bin/python3: No module named pytest`.
- Post-change repository-wide `python3 -m pytest -q` via `scripts/proof_booster/run_all_tests.py`: **NOT RUN** for the same missing module; wrapper emitted a JSON failure receipt, exit 1. This is an environment/setup failure, not a claimed test failure or pass.
- Python 3.11 syntax compilation of Booster modules, modified routes, SkillTree, AgentRunStore, scripts, and tests: exit 0.
- The dedicated standard-library test module was run separately and passed (22/22). This does not replace the repo-wide suite.

## 4. Loophole register

| LOOP-ID | Loophole / attack surface | Fix and exact BEAST transplant | Regression test | State / residual boundary |
| --- | --- | --- | --- | --- |
| LOOP-01 | Event reordering, sequence gaps, bad predecessor links, or event hash tampering could be accepted by a consumer. | `app/kernel/proof_booster/history.py::verify_history`; wired into `app/kernel/agents/run_store.py::AgentRunStore.verify_chain`. | `tests/test_proof_booster.py::test_loophole_01_event_reordering_is_detected` | TESTED on generated histories; not a proof that every event producer invokes verification. |
| LOOP-02 | Payload mutation with an old digest, or conflicting reuse of an event ID. | Same verifier recomputes canonical digests and checks conflicting IDs; real AgentRun chain gets this check in `verify_chain`. | `test_loophole_02_event_tampering_is_detected` | TESTED for supplied histories; exact duplicate/id collision semantics are bounded by the verifier's input. |
| LOOP-03 | Forged or unsigned passport cookie. | HMAC-SHA256 issue/admit at `app/kernel/proof_booster/passport.py`; gate before allocation in the route files listed in LOOP-04. | `test_loophole_03_passport_forgery_is_rejected` | TESTED with independent keys; issuer identity/authentication is UNPROVED and external. |
| LOOP-04 | Valid token replayed against another audience or resource binding. | Signed `aud` and `bind` claims; per-route bindings and `HTTP 401` enforce response in `ide_routes/agent_sessions.py`, `agent_runs.py`, `worktrees.py`, `zero_desktop_review.py`, and `routes/agent_runs.py`. | `test_loophole_04_passport_audience_mismatch_is_rejected`; `test_passport_binding_mismatch_is_rejected` | TESTED at helper scope; HTTP/ASGI end-to-end behavior NOT RUN because FastAPI is absent. |
| LOOP-05 | Expired/not-yet-valid token or replay of an admitted `jti`. | Expiry bounds, clock leeway, SQLite unique nonce insert under `.beast/proof_booster/passport_replay.sqlite3`. | `test_cookie_signature_binding_freshness_replay`; `test_loophole_05_replayed_cookie_is_rejected` | TESTED against temporary SQLite; multi-host shared-DB behavior ASSUMED, not proven. |
| LOOP-06 | Promote a candidate while critical rules are merely ASSUMED/UNPROVED. | `app/kernel/proof_booster/ledger.py::evaluate_promotion` called at the real `app/kernel/capability/skill_tree.py::SkillTree.promote_candidate` path only in enforce mode. | `test_loophole_06_critical_ledger_gap_blocks_promotion`; `test_promotion_path_blocks_critical_ledger_gaps_only_in_enforce` | TESTED. Current ledger blocks enforce-mode promotions intentionally. |
| LOOP-07 | Seeded trace mutations or tail truncation look like valid replay. | `app/kernel/proof_booster/trace.py::fuzz_trace` pins event count and per-run head maps, reports first missed divergence and attempts greedy shrink; canonical traces are registered in Evidence Bus only after a persisted-artifact recheck. | `test_loophole_07_mutated_trace_is_divergent`; `test_trace_mutations_detected` | TESTED for five mutation classes; finite seeded campaign only, not exhaustive. |
| LOOP-08 | Emergency enforcement cannot be safely disabled, or shadow unexpectedly blocks existing clients. | `passport.py::admission_decision`: default shadow; `BEAST_PROOF_BOOSTER_KILL_SWITCH` forces non-blocking behavior. | `test_loophole_08_kill_switch_returns_enforcement_to_shadow` | TESTED at helper scope; live deployment flag propagation NOT RUN. |
| LOOP-09 | A canonical trace changes after generation, is truncated on write, or has a forged event/head map. | Atomic write and separate re-open/recheck through `scripts/proof_booster/verify_trace_bundle.py`, which calls `independent_verifier.py` rather than the producer verifier, before Evidence Bus registration. | `test_loophole_09_trace_artifact_tampering_is_rejected`; persisted-file tamper command receipt | TESTED for payload tampering and generator→rechecker flow; SHA-256 is not a signature and an attacker able to rewrite both bundle and index can recompute it. |
| LOOP-10 | Event IDs collide across distinct AgentRuns, defeating global event lookup/idempotency assumptions. | `trace.py::verify_event_histories` enforces global event-ID uniqueness across a multi-run bundle; the persisted checker independently repeats this constraint. | `test_loophole_10_duplicate_event_id_across_runs_is_rejected`; `test_independent_bundle_verifier_rejects_recomputed_duplicate_id` | TESTED on generated histories and a recomputed bundle; does not add durable event append idempotency. |
| LOOP-11 | Malformed/empty ledger, unknown confidence, duplicate IDs, or truthy string criticality may fail open. | `app/kernel/proof_booster/ledger.py::evaluate_promotion` strictly validates rules, requires an evidence reference for TESTED/PROVED labels, and blocks ambiguous policy input. | `test_ledger_fails_closed_on_unknown_confidence_and_malformed_rules` | TESTED. This is a policy validation check, not proof of evidence correctness; TESTED remains distinct from PROVED. |

## 5. LOOP-ID fix / improvement / transplant / regression matrix

| ID | Change type | Precise transplant location | Regression | Compatibility / gate |
| --- | --- | --- | --- | --- |
| LOOP-01 | Improve | `app/kernel/agents/run_store.py::AgentRunStore.verify_chain` calls `app.kernel.proof_booster.history.verify_history`. | `test_loophole_01_event_reordering_is_detected` | Existing hash-check response remains; additional invariant report is additive. |
| LOOP-02 | Fix | `app/kernel/proof_booster/history.py::event_digest`, `verify_history` | `test_loophole_02_event_tampering_is_detected` | Does not rewrite historical events. |
| LOOP-03 | Fix | `app/kernel/proof_booster/passport.py::_secret`, `issue_passport`, `admit_passport` | `test_loophole_03_passport_forgery_is_rejected` | Secret must be supplied by operator; no committed key/default. |
| LOOP-04 | Transplant | Route allocation handlers: session create, both durable run-create registrars, worktree mission create, Zero Desktop Review create. | `test_loophole_04_passport_audience_mismatch_is_rejected`; `test_passport_binding_mismatch_is_rejected` | Shadow default; enforce only by explicit mode. Route execution itself is UNTESTED here. |
| LOOP-05 | Fix | `passport.py::admit_passport` plus SQLite `jti` primary-key table | `test_cookie_signature_binding_freshness_replay`; `test_loophole_05_replayed_cookie_is_rejected` | Each create call needs a distinct token; request binding has to match exactly. |
| LOOP-06 | Transplant | `app/kernel/capability/skill_tree.py::SkillTree.promote_candidate` (not read-only CapabilityPlane) | `test_loophole_06_critical_ledger_gap_blocks_promotion`; `test_promotion_path_blocks_critical_ledger_gaps_only_in_enforce` | Enforce blocks on current ledger's unresolved critical rules. |
| LOOP-07 | Add | `trace.py::fuzz_trace`, `scripts/proof_booster/trace_replay_fuzzer.py`, `canonical_trace_generator.py` | `test_loophole_07_mutated_trace_is_divergent`; `test_trace_mutations_detected` | Mutations are synthetic transformations of actual/provided event arrays; no production replay mutation. |
| LOOP-08 | Add | `passport.py::admission_decision`, all guarded create handlers | `test_loophole_08_kill_switch_returns_enforcement_to_shadow` | Kill switch changes admission blocking only; other policy gates remain active. |
| LOOP-09 | Add (Rattle-inspired artifact recheck) | `trace.py::verify_canonical_trace`; atomic export and separate `verify_trace_bundle.py` process before Evidence Bus registration | `test_loophole_09_trace_artifact_tampering_is_rejected` | Detects artifact corruption and stale/partial persisted bytes, not an adversary able to rewrite the whole unauthenticated hash chain. |
| LOOP-10 | Fix | `trace.py::verify_event_histories` and `independent_verifier.py::verify_bundle` check event IDs across run groups in generation and persisted recheck | `test_loophole_10_duplicate_event_id_across_runs_is_rejected`; `test_independent_bundle_verifier_rejects_recomputed_duplicate_id` | Snapshot-level uniqueness only; does not change AgentRunStore's durable insert/idempotency semantics. |
| LOOP-11 | Fix | `app/kernel/proof_booster/ledger.py::evaluate_promotion` | `test_ledger_fails_closed_on_unknown_confidence_and_malformed_rules` | Unknown/malformed data blocks promotion; does not independently validate the evidence behind a confidence claim. |

## 6. Architecture, flows, trust boundaries, and states

**Placement:** Pure proof logic in `app/kernel/proof_booster/`; durable event history stays in AgentRunStore; route gates guard existing resource creation; promotion enforcement is called at SkillTree's mutating method; canonical trace receipts are indexed through existing Evidence Bus. SourcePlan and existing policy gates are unchanged. No standalone replacement plane.

**Flows**

1. **Event history:** AgentRunStore events → existing `verify_chain` hash/sequence check → Proof Booster verifier checks ordered sequence, canonical digest, predecessor, conflicting event IDs → stored run head compared → verified report. `OrderedHistory` provides a process-local deterministic generator and idempotent test appends; it is not the durable store.
2. **Passport admission:** operator provisions a ≥32-byte secret → issue short-lived token for a specific audience and binding → browser sends `beast_passport` cookie → route validates signature, version, audience, exact binding, issue/expiry → atomically inserts nonce → shadow records result/nonblocking decision, or enforce rejects invalid/missing cookie before create.
3. **Canonical evidence/replay:** load existing AgentRunStore SQLite events or explicit JSON → canonical order and stable trace hash → write trace → register pointer in Evidence Bus → seeded mutations (swap/drop/payload/predecessor/hash) compare to original count/head and chain invariants → report first missed mutation and greedy shrink attempt.
4. **Promotion:** `SkillTree.promote_candidate` → if mode is enforce and kill switch is off, parse ledger → block if any critical rule is not TESTED/PROVED or if ledger data is malformed → only then continue existing D6/validation/approval checks. Shadow retains previous promotion behavior.

**Rattle features scrutinized and adapted:** At upstream `anthropics/rattle` commit `3237c1496bb7566637d2bacf51c67d8c984d4e56`, `rattle/bootstrap/recheck/README.md` describes an independent AnTT recheck of proof artifacts, and `rattle/tests/programs/README.md` describes refusing stale proof artifacts when cited source/spec/interface inputs change (checksums detect damage, not forgery). BEAST now atomically writes trace bundles and launches a separate process to reopen/recheck the persisted artifact before Evidence Bus registration; its envelope binds event count, per-run heads and event digests. This is an integrity/reproducibility adaptation, **not** Rattle's independent formal proof kernel: the persisted rechecker has a separate implementation, but shares the format/hash specification, Python runtime and trust domain; hashes are unsigned. The detailed source-by-source review and limits are in [`proof_booster_rattle_review.md`](proof_booster_rattle_review.md).

**Trust boundaries:** HMAC key distribution and token issuance are trusted operator controls. Cookies require HTTPS and secure attributes. A nonce SQLite file is local workspace state, not a proven multi-host replay service. The ledger is review-controlled data. Evidence Bus stores pointers/metadata; it does not make artifacts immutable. Browser/API authentication and CSRF remain upstream responsibilities.

| State / flag | Default | Admission effect | Promotion effect |
| --- | --- | --- | --- |
| Mode unset or `shadow` | Yes | Report result, do not block resource creation. | Existing promotion flow; Booster ledger does not block. |
| `BEAST_PROOF_BOOSTER_MODE=enforce` | Explicit opt-in | Missing/invalid/replayed passport returns 401 at guarded creation handlers. | Critical confidence below TESTED, malformed ledger data, and missing evidence references block `SkillTree.promote_candidate`. |
| `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` (also true/yes/on) | Off | Overrides enforce to shadow/nonblocking. | Overrides Booster ledger enforcement only; other governance checks continue. |

## 7. Exact new/modified file tree

**New:**
```text
app/kernel/proof_booster/__init__.py
app/kernel/proof_booster/assumption_ledger.json
app/kernel/proof_booster/history.py
app/kernel/proof_booster/independent_verifier.py
app/kernel/proof_booster/ledger.py
app/kernel/proof_booster/passport.py
app/kernel/proof_booster/trace.py
docs/proof_booster.md
docs/proof_booster_delivery.md
docs/proof_booster_full_code.md
docs/proof_booster_modified.diff
docs/proof_booster_rattle_patch.diff
docs/proof_booster_rattle_review.md
docs/proof_booster_systems_review.md
docs/proof_booster_test_receipts.json
scripts/proof_booster/_runner.py
scripts/proof_booster/apply_patch.py
scripts/proof_booster/canonical_trace_generator.py
scripts/proof_booster/guard.py
scripts/proof_booster/issue_passport.py
scripts/proof_booster/rollback.py
scripts/proof_booster/run_all_tests.py
scripts/proof_booster/smoke.py
scripts/proof_booster/stress.py
scripts/proof_booster/trace_replay_fuzzer.py
scripts/proof_booster/verify_trace_bundle.py
tests/test_proof_booster.py
```

**Modified:**
```text
app/kernel/agents/run_store.py
app/kernel/capability/skill_tree.py
app/routes/agent_runs.py
app/routes/ide_routes/agent_runs.py
app/routes/ide_routes/agent_sessions.py
app/routes/ide_routes/worktrees.py
app/routes/ide_routes/zero_desktop_review.py
```

## 8. Full new code

The complete, unabridged source of all new Python modules, tests, utility scripts (including the shared CLI runner and persisted-trace verifier), ledger JSON, and Booster review documentation is in [`proof_booster_full_code.md`](proof_booster_full_code.md). The listed source paths are authoritative and editable. It includes every complete standalone script; no script body is elided. Exact new code is also present directly at the paths in section 7. The nine-system comparison and explicit remaining holes are in [`proof_booster_systems_review.md`](proof_booster_systems_review.md).

## 9. Precise diffs for modified files

The refreshed [`proof_booster_modified.diff`](proof_booster_modified.diff) is the complete working-tree patch against the current branch base, including every tracked modification and newly added source, test, receipt, and user-facing documentation file; the self-referential generated bundles and historical Rattle snapshot are excluded. It covers the original Booster transplant plus the independent-checker and fail-closed-ledger improvements. `proof_booster_rattle_patch.diff` remains a historical incremental snapshot, not the authoritative current patch.

## 10. Scripts table and complete scripts

All script bodies are included in `proof_booster_full_code.md` under their exact path headings. They are cross-platform Python and use the standard library first. `scripts/proof_booster/_runner.py` contains common receipt and workflow logic.

| Script | Exact invocation | Expected success / failure semantics |
| --- | --- | --- |
| Apply patch | `python3 scripts/proof_booster/apply_patch.py --patch change.patch` | JSON receipt; nonzero on missing patch, failed `git apply --check`, or failed apply. Preflight precedes modification. |
| All repository tests | `python3 scripts/proof_booster/run_all_tests.py` | Executes `python -m pytest -q`; nonzero if pytest missing or suite fails. Current environment: pytest missing. |
| Smoke | `python3 scripts/proof_booster/smoke.py --seed 17` | JSON receipt; nonzero for invalid supplied/generated history. |
| Stress | `python3 scripts/proof_booster/stress.py --seed 2026 --cases 1000 --count 64` | JSON receipt; nonzero on any injected mutation not detected; reports first missed divergence and shrink. |
| Guard | `python3 scripts/proof_booster/guard.py --seed 17` | JSON receipt; nonzero if history invalid or any critical ledger gap blocks promotion. Current checked-in ledger intentionally blocks. |
| Trace replay fuzzer | `python3 scripts/proof_booster/trace_replay_fuzzer.py --events trace.json --seed 17 --cases 1000 --output replay.json` (or `--root PATH --run-id ID`) | Nonzero for invalid baseline or first undetected mutation. Output includes seed, classes, count/head reference, divergence and shrink fields. |
| Canonical trace generator | `python3 scripts/proof_booster/canonical_trace_generator.py --root PATH --run-id ID` (or `--events events.json`) | Reads AgentRunStore SQLite event schema or a JSON array, atomically writes the bundle, invokes the persisted-byte rechecker, then registers Evidence Bus pointer; nonzero on input/recheck/storage errors. |
| Persisted trace verifier | `python3 scripts/proof_booster/verify_trace_bundle.py --events trace-bundle.json` | Reopens an existing trace and checks its envelope hash, event count/order, exact event schema, per-run chains and heads, globally unique event IDs, and digest integrity using a separate implementation from the producer verifier. Nonzero on any mismatch. |
| Rollback | `python3 scripts/proof_booster/rollback.py --root WORKSPACE --backup-dir BACKUP --paths relative/file.py relative/other.py` | Restores only explicit relative paths. Nonzero for missing backups/unsafe paths; backup is operator-created. |
| Passport issuer helper | `BEAST_PASSPORT_HMAC_KEY=<secret-from-secret-store> python3 scripts/proof_booster/issue_passport.py SUBJECT agent_run_create --bind SESSION_ID --ttl 180` | Emits a one-use cookie value; nonzero for absent/short secret or invalid arguments. Never put production secrets into shell history/logs. |

Every execution script receipt carries seed, check counts, pass/fail counts, duration, and exit code. Passport issuer emits issuance metadata rather than a test receipt.

## 11. Ordered integration commands, config/flags, migration, compatibility

1. Back up every file to be changed and retain the branch/worktree state. Do not deploy enforce while critical ledger blockers remain.
2. Provision `BEAST_PASSPORT_HMAC_KEY` from a secrets manager; minimum 32 bytes. Never commit it. Example local-only issuance syntax: `BEAST_PASSPORT_HMAC_KEY='local-test-secret-at-least-32-bytes' python3 scripts/proof_booster/issue_passport.py operator agent_session_create --bind 'My objective'`. For a run, issue a **different** token with audience `agent_run_create --bind SESSION_ID`.
3. Keep `BEAST_PROOF_BOOSTER_MODE=shadow` (or unset). Cookie name is `beast_passport`; use HTTPS and `HttpOnly; Secure; SameSite=Strict`. Session-create binding is `agent_id`, else objective/task/default objective; worktree create binds `agent_id` or objective; run creation binds exact session ID; Zero Review binds its run ID. The token must be sent as a cookie. Shadow is compatible with existing callers but records the failed admission result.
4. Run dedicated tests: `python3 -m unittest discover -s tests -p 'test_proof_booster.py' -v`; compile/import environment checks; smoke/stress; canonical trace; inspect JSON receipts. Run `python3 scripts/proof_booster/run_all_tests.py` in a project environment with its normal dependencies to execute the full pytest suite.
5. Review operational receipts and update the ledger only when evidence exists. The default ledger has `PB-OPS-001=ASSUMED`, `PB-EVENT-001=UNPROVED`, and `PB-EVID-001=UNPROVED`; no manual override flag bypasses these blockers.
6. After external auth/CSRF, secure cookie, secret rotation, replay storage and full suite are validated, opt in using `BEAST_PROOF_BOOSTER_MODE=enforce`. Monitor HTTP 401s, passport reason codes, replay database availability and promotion blocks.
7. Emergency rollback: set `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` or mode to `shadow`. Then restore backed-up modified files with the rollback script and rerun checks. Compatibility migration is additive; event schema is untouched, no database migration is required for existing AgentRuns, and replay nonce DB is created on first cookie use.

## 12. Full tests and expected results

| Test/check | Expected result | Actual result / scope |
| --- | --- | --- |
| Dedicated Booster unittest | 22 pass | **TESTED:** 22/22 pass. Includes history ordering/idempotency, HMAC signature/audience/binding/freshness/replay, fail-closed ledger parsing, promotion-path gate, multi-run canonicalization, independent persisted-artifact tamper/schema checks, mutation replay, and kill switch. |
| Smoke, seed 17 | 2 checks pass | **TESTED:** 2/2 pass. |
| Stress, seed 2026, 1,000 cases, 64 generated events | 1,001 checks pass; 1,000 mutations detected | **TESTED:** 1,001/1,001 pass, 1,000 detected; no missed divergence. This is finite, seeded coverage only. |
| Replay fuzzer, seed 17, 100 cases | 100 mutations detected | **TESTED:** exit 0; 100 detected. |
| Guard, seed 17 | History passes; promotion gate blocks due unresolved critical rules | **TESTED expected block:** exit 1, one check passes and one fails as intended. |
| Canonical trace + Evidence Bus + persisted-byte recheck | Trace emitted atomically, reopened verifier accepts, Evidence Bus pointer written only after successful recheck | **TESTED:** seven-event fixture generated and independently re-opened by a separate verifier process; post-write payload tampering caused verifier exit 1. A second five-event SQLite schema fixture exercised `--root/--run-id`; handcrafted, not a live AgentRun. |
| `compileall` affected files | exit 0 | **TESTED:** exit 0. |
| `git diff --check` | exit 0 | **TESTED:** exit 0. |
| Repository-wide pytest | Depends on installed pytest/dependencies | **NOT RUN:** Python reports `No module named pytest`. |
| FastAPI route construction / HTTP admission E2E | Expected route registration and 401/shadow behavior | **NOT RUN:** FastAPI is absent (`ModuleNotFoundError`); route files compile. |
| Direct live AgentRunStore/evidence package import | Expected with project deps | **NOT RUN:** `structlog` is absent in this environment; generator itself was tested through its SQLite input path. |

Actual captured JSON receipts and subprocess exit codes are in [`proof_booster_test_receipts.json`](proof_booster_test_receipts.json). `PROVED` is not claimed for production security or exhaustiveness. `TESTED` means only the exact scopes above. Ledger entries record `ASSUMED` / `UNPROVED` separately.

## 13. Actual receipts / exit codes / NOT RUN

- Booster unittest: **exit 0**, 22 tests passed.
- Smoke: **exit 0**, 2/2 passed.
- Stress: **exit 0**, seed 2026, 1,000 mutations detected, 1,001/1,001 checks passed.
- Replay fuzzer: **exit 0**, seed 17, 100 mutations detected.
- Canonical trace: **exit 0**, 7-event persisted bundle passed a separate-process recheck before Evidence Bus registration; intentional post-write tampering made the verifier exit 1. SQLite fixture read-path exit 0 with five events.
- Guard: **exit 1 expected**, because three critical ledger entries remain unresolved; this confirms promotion blocking rather than a test crash.
- Repository-wide pytest: **NOT RUN**, wrapper exit 1 due missing pytest module; no pytest test count was produced.
- FastAPI route E2E: **NOT RUN** due missing FastAPI. `structlog` also absent for imports through existing BEAST AgentRun/Evidence packages.
- Source compile and diff check: **exit 0** each.

See the receipt artifact for the verbatim JSON, command strings, stdout/stderr and recorded actual exits. There are no fabricated receipts or inferred full-suite outcomes.

## 14. Rollback procedure / script

1. Set `BEAST_PROOF_BOOSTER_KILL_SWITCH=1` immediately (or mode to `shadow`).
2. Restore only modified files from a known-good external backup; example: `python3 scripts/proof_booster/rollback.py --root /path/to/workspace --backup-dir /path/to/backup --paths app/kernel/agents/run_store.py app/kernel/capability/skill_tree.py app/routes/agent_runs.py app/routes/ide_routes/agent_runs.py app/routes/ide_routes/agent_sessions.py app/routes/ide_routes/worktrees.py app/routes/ide_routes/zero_desktop_review.py`.
3. Verify `git diff --check`, inspect `git status`, and run relevant checks before re-enabling traffic. The rollback script deliberately does not guess backups, delete evidence, or restore unlisted files. Its complete implementation is included in the full-code bundle.

## 15. Hostile remaining-holes assessment

- **Issuer trust is absent:** HMAC validates possession, not who issued the passport. Protect issuance behind actual operator authentication/authorization. No route issues tokens automatically.
- **CSRF/upstream auth are not solved:** secure cookie attributes reduce exposure but are not a complete origin/CSRF policy. Existing API auth must remain authoritative.
- **Replay storage boundary:** local SQLite atomic uniqueness is tested on one database; shared filesystem semantics, multi-process/host locking, failover, backup/restore, and clock skew are not proven. Enforce must fail closed on DB errors (it currently does, by returning invalid admission).
- **History coverage is incomplete:** only AgentRun `verify_chain` and explicit trace tools consume the new checker. It does not hook every Sensorium, SourcePlan, or Evidence Bus writer. `OrderedHistory` idempotency is process-local and cannot substitute for durable exactly-once writes. Tail omission requires an externally trusted expected head/count; the fuzzer only pins these for a campaign.
- **Fuzzer limits:** five deterministic mutation classes and finite seeds do not establish invariant completeness, concurrency safety, parser robustness, or event semantic correctness. Shrinking is greedy and only runs after an undetected mutation.
- **Evidence Bus is an index, not immutability:** artifact hashes and pointers can be altered by workspace operators; no signing, append-only store, or external verifier was added.
- **Ledger governance:** JSON edits are not signed. Reviewers could downgrade a rule without independent governance. The checked-in critical blockers intentionally prevent enforce-mode promotion until evidence review. Parsing now fails closed on malformed/unknown values but does not validate whether a TESTED/PROVED claim is true.
- **Lifecycle transition graph:** `app/kernel/agents/run_state.py` currently permits any transition between nonterminal states. Tightening it without a complete inventory/model of planner, direct-coder, resume, cancellation, and recovery paths could break legitimate flows; this task does not enforce a strict graph. Model it before narrowing.
- **Verifier independence:** persisted trace verification has a different implementation from trace generation, but shares the same Python process ecosystem, canonical JSON conventions, and unsigned hash format. It reduces correlated implementation errors but is not an independently verified kernel.
- **HTTP route integration:** syntax compiled, but no ASGI tests ran because FastAPI is unavailable. Client cookie flows and 401 handling need a full dependency environment and browser/security review before enforce.
- **All-repository regression risk:** pytest unavailable; the repository suite remains outstanding. No claim that the new route parameters preserve every external integration.
- **No transport spike:** Rattle, SCTP, and AnTT were not added; there is no measured need to justify a BEAST worker sidecar.

## 16. Before/after score per dimension; UNSETTLED

Scores are task-scope implementation coverage on a 0–5 engineering-readiness scale, **not probability of security** and not a proof. Baseline `0` means the requested Booster-specific mechanism was absent at task start; it does not discount existing BEAST hash chains, policy gates, or evidence code.

| Dimension | Before | After | Evidence / qualification |
| --- | ---: | ---: | --- |
| Ordered-history / idempotency assurance | 0 | 3 | Verifier integrated with AgentRun `verify_chain`, generated-history tests pass; process-local idempotency and broad producer coverage remain open. |
| Passport cookie admission | 0 | 3 | HMAC, audience/binding, expiry, one-use SQLite nonce, shadow/enforce/kill; route E2E and issuer trust unverified. |
| Deterministic trace replay | 0 | 3 | Seeded harness detected 1,000/1,000 mutations; finite model and live AgentRun source path not run against real runtime data. |
| Ledger / promotion control | 0 | 3 | Actual SkillTree promotion gate tested; evidence for remaining critical assumptions is absent by design. |
| Existing-system transplant / compatibility | 0 | 2 | Additive transplant at real mutating/allocating sites and no schema migration; full integration suite not run. |
| Operational readiness / rollback | 0 | 3 | Scripts, JSON receipts, shadow default, kill switch, explicit rollback are present; secure shared deployment operations are not validated. |

**UNSETTLED before enforce:** full pytest suite; FastAPI ASGI tests; real-browser secure-cookie/CSRF integration; key issuance and rotation; multi-host nonce-store strategy; end-to-end real AgentRun trace generation in a fully installed environment; coverage of every BEAST event producer; Evidence Bus immutability/authenticity; critical ledger evidence and independent review; stress/concurrency testing of durable event appends.
