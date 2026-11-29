from app.kernel.compute import endogenesis as eg


def test_default_off_and_scope(tmp_path):
    assert not eg.enabled({})
    assert eg.enabled({'BEAST_ENDOGENESIS': '1'})
    (tmp_path / 'billing.py').write_text('A = 3\n')
    (tmp_path / 'test_billing.py').write_text('import unittest\n')
    cmd = ['python3','-m','unittest','discover','-p','test_billing.py','-q']
    assert eg.supported(tmp_path, 'billing.py', cmd, ['test_billing.py'])
    assert not eg.supported(tmp_path, 'billing.py', ['bash'], ['test_billing.py'])
    (tmp_path / 'extra.py').touch()
    assert not eg.supported(tmp_path, 'billing.py', cmd, ['test_billing.py'])


def test_prefix_pruning_only_explicit_recipe_refusal():
    families = ('a','b','c')
    assert eg.failed_prefix([{'index': 3, 'refused': 'resolver not applicable'}], families) == ('a',)
    assert eg.failed_prefix([{'index': 8, 'refused': 'expectation failed'}], families) == ('a','b')
    assert eg.failed_prefix([{'index': 2, 'refused': 'baseline failed'}], families) == ()
    assert eg.failed_prefix([{'index': 8}], families) == ()


def test_checked_replay_rejects_test_mutation(monkeypatch, tmp_path):
    from types import SimpleNamespace
    root = tmp_path / 'root'; root.mkdir()
    (root / 'billing.py').write_text('A = 3\n')
    (root / 'test_billing.py').write_text('original\n')
    base = {'returncode': 1, 'tests_run': 2, 'failures': 2}
    def fake_replay(crystal, params, root, scratch):
        import shutil
        shutil.copytree(root, scratch)
        (scratch / 'billing.py').write_text('A = 7\n')
        (scratch / 'test_billing.py').write_text('tampered\n')
        return {'ok': True, 'model_calls': 0, 'trace': [
            {'opcode':'worktree.verify','tests_run':2,'failures':i} for i in (2,1,0)]}
    monkeypatch.setattr(eg.fc, 'replay_family', fake_replay)
    monkeypatch.setattr(eg.fc, 'run_verify', lambda *a: {'returncode':0,'tests_run':2,'failures':0})
    out = eg.replay_checked(SimpleNamespace(expected_failures=2), root, tmp_path/'scratch', 'billing.py','test_billing.py',[],base)
    assert not out['passed'] and not out['test_preserved']


def test_worker_rejects_partial_match_and_persists_novel_candidate(tmp_path):
    """Real family interpreter/registry integration, using test-only admissions."""
    from app.kernel.compute.heldout_replay import HeldOutReplayGate
    fc = eg.fc
    target, test = 'billing.py', 'test_billing.py'
    cmd = ['python3','-m','unittest','discover','-p',test,'-q']
    def fixture(path, defects, seed):
        path.mkdir()
        value = 40 + seed if 'constant' in defects else 80 + seed
        op = '+' if 'operator' in defects else '*'
        bound = 'range(n)' if 'boundary' in defects else 'range(n + 1)'
        (path / target).write_text(f'''QUOTA = {value}
def quota():
    return QUOTA
def amount(a, b):
    return a {op} b
def slots(n):
    return list({bound})
''')
        (path / test).write_text(f'''import unittest
from billing import quota, amount, slots
class T(unittest.TestCase):
    def test_quota(self): self.assertEqual(quota(), {80 + seed})
    def test_amount(self): self.assertEqual(amount(3, 8), 24)
    def test_slots(self): self.assertEqual(slots(4), [0, 1, 2, 3, 4])
''')
    reg = fc.FamilyRegistry(tmp_path/'original.sqlite3')
    def promote_test_crystal(c, defects, label):
        reg.add_candidate(c, provenance={'unit_test_only': True})
        def replay(seed):
            source = tmp_path/f'{label}-{seed}'
            fixture(source, defects, seed)
            return eg.replay_checked(c, source, tmp_path/f'{label}-{seed}-replay', target, test, cmd)['passed']
        receipt = HeldOutReplayGate().evaluate(c.crystal_id, [1,2,3], replay)
        assert receipt.promoted
        reg.promote(c.crystal_id, receipt, approved_by='unit-test-only')
        return c
    atomic = {}
    for family, defect in [('fix-config-constant','constant'),('fix-logic-operator','operator'),('fix-off-by-one','boundary')]:
        c = fc.FamilyCrystal(crystal_id='', task_family=family, steps=fc.recipe([family]),
                             catalog_digest=fc.catalog_digest(), source_run_id='unit-test-only',
                             source_envelope_digest='sha256:'+'0'*64).sealed()
        atomic[family] = promote_test_crystal(c, {defect}, defect)
    wrong = fc.compose([atomic['fix-logic-operator'], atomic['fix-off-by-one']], source_run_id='unit-test-only')
    promote_test_crystal(wrong, {'operator','boundary'}, 'wrong-composite')
    job = tmp_path/'job'; job.mkdir()
    root = job/'snapshot'
    fixture(root, {'constant','operator'}, 17)
    before = eg.file_hashes(root,target,test)
    eg.save(job/'request.json', {'run_id':'agent-unit-test','target':target,'test':test,'command':cmd,
        'observed_failures':2,'observed_tests':3,'snapshot_hashes':before,'registry_paths':[str(reg.path)]})
    report = eg._worker(job)
    assert report['status'] == 'candidate', report
    assert report['existing_preflights'] == 1
    assert set(report['families']) == {'fix-config-constant','fix-logic-operator'}
    assert report['verification_invocations'] > report['attempts']
    assert eg.file_hashes(root,target,test) == before
    local = fc.FamilyRegistry(job/'candidate.sqlite3')
    assert local.get(report['candidate_id'])['status'] == 'candidate'
    import pytest
    with pytest.raises(LookupError):
        reg.get(report['candidate_id'])
