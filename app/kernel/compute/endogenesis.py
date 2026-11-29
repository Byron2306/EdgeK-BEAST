"""G5 experimental in-runtime, candidate-only synthesis; default off.

Scope: trusted two-file Python unittest research workspaces. No OS sandbox.
A proposal is not execution authority. New candidates require external admission.
"""
from __future__ import annotations

from itertools import permutations
from pathlib import Path
import hashlib
import json
import os
import re
import resource
import shutil
import signal
import sqlite3
import subprocess
import sys
import time

from app.kernel.compute import family_crystals as fc

ENV = 'BEAST_ENDOGENESIS'
ALLOWED = frozenset({'fix-config-constant', 'fix-logic-operator',
                     'fix-off-by-one', 'fix-unhandled-exception'})
MAX_ATTEMPTS = 120
MAX_VERIFY = 1000
TIMEOUT = 60


def enabled(env):
    return str(env.get(ENV, '')).lower() in {'1', 'true', 'yes', 'on'}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, obj):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, sort_keys=True, indent=2, default=str) + '\n')
    tmp.replace(path)


def supported(root, target, command, tests):
    if not isinstance(tests, list) or len(tests) != 1:
        return False
    test = tests[0]
    if not isinstance(test, str) or not re.fullmatch(r'test_[A-Za-z0-9_]+\.py', test):
        return False
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*\.py', target) or target == test or target.startswith('test_'):
        return False
    if list(command) != ['python3', '-m', 'unittest', 'discover', '-p', test, '-q']:
        return False
    ignored = {'.git', '.beast', '__pycache__', '.pytest_cache'}
    try:
        if {p.name for p in root.iterdir() if p.name not in ignored} != {target, test}:
            return False
        for name in (target, test):
            p = root / name
            if p.is_symlink() or not p.is_file() or p.stat().st_size > 65536:
                return False
    except OSError:
        return False
    return True


def file_hashes(root, target, test):
    return {name: sha(root / name) for name in (target, test)}


def backup(src, dst):
    with sqlite3.connect(Path(src).resolve().as_uri() + '?mode=ro', uri=True) as source:
        with sqlite3.connect(dst) as dest:
            source.backup(dest)
            if dest.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('registry integrity failed')


def replay_checked(crystal, root, scratch, target, test, command, baseline=None):
    before = fc.tree_digest(root)
    baseline = baseline or fc.run_verify(command, root)
    result = fc.replay_family(crystal, {'implementation_target': target,
                                      'verify_command': command}, root, scratch)
    verification = [r for r in result['trace'] if r['opcode'] == 'worktree.verify']
    progression = [r['failures'] for r in verification]
    after = fc.run_verify(command, scratch) if result['ok'] else None
    after_tree = fc.tree_digest(scratch) if scratch.is_dir() else {}
    changed = sorted(k for k in set(before) | set(after_tree) if before.get(k) != after_tree.get(k))
    source_ok = fc.tree_digest(root) == before
    test_ok = before.get(test) == after_tree.get(test) and test in before
    passed = bool(result['ok'] and source_ok and test_ok and changed == [target]
                  and baseline['returncode'] == 1 and baseline['tests_run'] > 0
                  and baseline['failures'] == crystal.expected_failures
                  and progression == list(range(crystal.expected_failures, -1, -1))
                  and all(r['tests_run'] == baseline['tests_run'] for r in verification)
                  and after and after['returncode'] == 0 and after['tests_run'] == baseline['tests_run']
                  and result['model_calls'] == 0)
    return {'passed': passed, 'progression': progression, 'baseline': baseline,
            'after': after, 'source_preserved': source_ok, 'test_preserved': test_ok,
            'changed': changed, 'replay': result}


def failed_prefix(trace, families):
    """Only prune a directly refused native recipe prefix, not audit failures."""
    if not trace or not trace[-1].get('refused'):
        return ()
    index = trace[-1].get('index', -1)
    if not isinstance(index, int) or index < 3:
        return ()
    length = (index - 3) // 3 + 1
    if length > len(families):
        return ()
    return tuple(families[:length])


def _families(c):
    return tuple(c.component_families or (c.task_family,))


def _worker(job):
    job = Path(job)
    q = json.loads((job / 'request.json').read_text())
    root = job / 'snapshot'
    target, test, command = q['target'], q['test'], q['command']
    start = time.perf_counter()
    real_verify = fc.run_verify
    calls = 0
    verify_ms = 0.0

    def counted(*args, **kwargs):
        nonlocal calls, verify_ms
        if calls >= MAX_VERIFY:
            raise TimeoutError('verifier-call budget exhausted')
        calls += 1
        t = time.perf_counter()
        try:
            return real_verify(*args, **kwargs)
        finally:
            verify_ms += (time.perf_counter() - t) * 1000

    # Worker-local instrumentation includes nested resolver probes.
    fc.run_verify = counted
    rows = []
    counters = {'attempts': 0, 'pruned': 0, 'existing_preflights': 0}

    def finish(status, **extra):
        save(job / 'search-receipts.json', rows)
        self_cpu = resource.getrusage(resource.RUSAGE_SELF)
        child_cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
        report = {'status': status, 'run_id': q['run_id'], 'target': target, 'test': test,
                  'command': command, 'snapshot_hashes': q['snapshot_hashes'], **counters,
                  'verification_invocations': calls, 'verification_wall_ms': round(verify_ms, 3),
                  'worker_wall_ms': round((time.perf_counter() - start) * 1000, 3),
                  'worker_and_waited_children_cpu_ms': round(1000 * (self_cpu.ru_utime + self_cpu.ru_stime + child_cpu.ru_utime + child_cpu.ru_stime), 3),
                  'search_receipts_sha256': sha(job / 'search-receipts.json'), **extra}
        save(job / 'report.json', report)
        return report

    try:
        baseline = fc.run_verify(command, root)
        depth = baseline['failures']
        if (baseline['returncode'] != 1 or not 2 <= depth <= len(ALLOWED)
                or depth != q['observed_failures'] or baseline['tests_run'] != q['observed_tests']):
            return finish('refused', reason='snapshot baseline differs from bound observation')
        if file_hashes(root, target, test) != q['snapshot_hashes']:
            return finish('refused', reason='snapshot integrity changed')

        registries = []
        all_compositions = set()
        exact = []
        seen = set()
        for number, raw in enumerate(q['registry_paths']):
            snapshot_db = job / f'registry-{number:03d}.sqlite3'
            backup(raw, snapshot_db)
            reg = fc.FamilyRegistry(snapshot_db)
            crystals = reg.promoted()
            registries.append((reg, crystals, raw))
            for crystal in crystals:
                families = _families(crystal)
                if crystal.component_ids:
                    all_compositions.add(tuple(sorted(families)))
                if crystal.crystal_id in seen or not set(families) <= ALLOWED or crystal.expected_failures != depth:
                    continue
                try:
                    if crystal.component_ids:
                        fc.lattice_topology(reg, crystal)
                except (LookupError, PermissionError, ValueError):
                    continue
                seen.add(crystal.crystal_id)
                row = fc.applicability(crystal, root, {'target': target, 'verify': command}, baseline)
                row.update(task_family=crystal.task_family, composite=bool(crystal.component_ids),
                           children=list(crystal.component_ids), expected_failures=depth, storage_path=raw)
                if row['similarity'] >= .95 and row['features']['resolver_plan']:
                    exact.append((row, crystal, reg))
        exact.sort(key=lambda x: (-x[0]['similarity'], x[1].crystal_id))
        for row, crystal, reg in exact:
            counters['existing_preflights'] += 1
            replay = replay_checked(crystal, root, job / f'existing-{counters["existing_preflights"]}', target, test, command, baseline)
            rows.append({'kind': 'existing', 'crystal_id': crystal.crystal_id, **replay})
            if replay['passed']:
                return finish('existing', row=row, candidate_id=crystal.crystal_id)

        # Keep each candidate's children inside one validated registry.
        # Prefer the largest distinct eligible pool; do not import or merge authorities.
        pools = []
        for reg, crystals, raw in registries:
            by_family = {}
            for c in sorted(crystals, key=lambda c: c.crystal_id):
                if not c.component_ids and c.expected_failures == 1 and c.task_family in ALLOWED:
                    by_family.setdefault(c.task_family, c)
            pools.append((reg, tuple(by_family[k] for k in sorted(by_family)), raw))
        pools.sort(key=lambda x: (-len(x[1]), x[2]))
        if not pools or len(pools[0][1]) < depth:
            return finish('no_solution', reason='insufficient eligible promoted leaves')
        reg, pool, original_registry = pools[0]
        refused_prefixes = set()
        for children in permutations(pool, depth):
            families = tuple(c.task_family for c in children)
            if tuple(sorted(families)) in all_compositions:
                continue
            if any(families[:len(p)] == p for p in refused_prefixes):
                counters['pruned'] += 1
                continue
            if counters['attempts'] >= MAX_ATTEMPTS:
                return finish('no_solution', reason='composition budget exhausted')
            counters['attempts'] += 1
            crystal = fc.compose(children, source_run_id=q['run_id'])
            replay = replay_checked(crystal, root, job / f'proposal-{counters["attempts"]}', target, test, command, baseline)
            rows.append({'kind': 'proposal', 'crystal_id': crystal.crystal_id, 'families': families, **replay})
            if not replay['passed']:
                prefix = failed_prefix(replay['replay']['trace'], families)
                if prefix:
                    refused_prefixes.add(prefix)
                continue
            # Persist only as a candidate. Keep original registry untouched.
            out = job / 'candidate.sqlite3'
            backup(reg.path, out)
            local = fc.FamilyRegistry(out)
            save(job / 'search-receipts.json', rows)
            record = local.add_candidate(crystal, provenance={
                'campaign': 'G5-ENDOGENESIS', 'run_id': q['run_id'],
                'snapshot_hashes': q['snapshot_hashes'],
                'source_registry': original_registry,
                'search_receipts_sha256': sha(job / 'search-receipts.json'),
                'source_episode_binding': 'pending; no completed live episode at synthesis',
            })
            if record['status'] != 'candidate':
                raise ValueError('new proposal is not candidate-only')
            topology = fc.lattice_topology(local, crystal)
            return finish('candidate', candidate_id=crystal.crystal_id,
                          families=families, topology=topology, registry=str(out),
                          refused_prefixes=sorted(refused_prefixes), baseline=baseline)
        return finish('no_solution', reason='no novel verified composition in bounded pool')
    except Exception as exc:
        return finish('refused', reason=f'{type(exc).__name__}: {exc}'[:1000])
    finally:
        fc.run_verify = real_verify


def submit(run_id, root, target, command, test, observed, env):
    """Called synchronously from the coder, with bounded isolated worker lifetime."""
    if not re.fullmatch(r'agent-[A-Za-z0-9-]+', run_id):
        raise ValueError('invalid run identity')
    match = re.search(r'^Ran ([1-9][0-9]*) tests?\b', observed['output'], re.M)
    if not match or observed['returncode'] != 1:
        return {'status': 'refused', 'reason': 'no canonical failing test count'}
    job = Path.home() / '.local/state/beast/endogenesis' / run_id
    job.mkdir(parents=True, exist_ok=False, mode=0o700)
    snapshot = job / 'snapshot'
    snapshot.mkdir()
    hashes = file_hashes(root, target, test)
    for name in (target, test):
        shutil.copyfile(root / name, snapshot / name)
    if file_hashes(snapshot, target, test) != hashes:
        raise ValueError('snapshot race')
    q = {'run_id': run_id, 'target': target, 'test': test, 'command': command,
         'observed_failures': observed['failures'], 'observed_tests': int(match.group(1)),
         'snapshot_hashes': hashes, 'registry_paths': [str(p) for p in fc.family_crystal_db_paths(env)]}
    save(job / 'request.json', q)
    with (job / 'worker.log').open('wb') as log:
        proc = subprocess.Popen([sys.executable, '-m', 'app.kernel.compute.endogenesis', str(job)],
                                cwd=Path(__file__).resolve().parents[3], stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
        timed_out = False
        try:
            rc = proc.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            rc = proc.wait()
            timed_out = True
    # Do not fall back if the live source changed while we were probing.
    if file_hashes(root, target, test) != hashes:
        raise ValueError('bound worktree changed during synthesis')
    if timed_out:
        return {'status': 'refused', 'reason': 'worker timeout', 'job': str(job)}
    if rc or not (job / 'report.json').is_file():
        return {'status': 'refused', 'reason': f'worker exit {rc}', 'job': str(job)}
    result = json.loads((job / 'report.json').read_text())
    result.update(job=str(job), report_sha256=sha(job / 'report.json'))
    if result.get('run_id') != run_id or result.get('snapshot_hashes') != hashes:
        raise ValueError('worker result identity mismatch')
    return result


if __name__ == '__main__':
    _worker(Path(sys.argv[1]))
