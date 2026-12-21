import sys, pathlib, io, zipfile, statistics, random, os
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from identity_r24c import *
sys.path.insert(0, str(HOME24C / 'prior'))
import review8 as old
sys.path.insert(0, str(HOME24C))

def bundle():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', 8) as z, zipfile.ZipFile(io.BytesIO(old.bundle())) as b:
        for n in b.namelist():
            z.writestr('prior/' + n, b.read(n))
        for n in ['worker_r24c.py', 'identity_r24c.py']:
            z.write(HOME24C / n, n)
    return buf.getvalue()

def code_root(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return digest([[n, H(z.read(n))] for n in sorted(z.namelist()) if not n.endswith('/')])

BOOT = old.BOOT.replace('R23J8', 'R24C').replace('worker8', 'worker_r24c')

def run_session(target, records, m, enrollment):
    seed = secrets.randbits(63)
    raw = bundle()
    code = 'size,pin,mode=' + repr((len(raw), H(raw), 'ssh')) + '\n' + BOOT
    launch = "exec(__import__('base64').b64decode('" + base64.b64encode(code.encode()).decode() + "'))"
    cmd = ['ssh', '-T', '-o', 'ControlPath=none', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'ClearAllForwardings=yes', '-o', 'ForwardAgent=no',
           '-o', 'ConnectTimeout=15', '-o', 'ServerAliveInterval=15',
           target, '/usr/bin/python3 -IB -c "' + launch + '"']
    t0 = clock()
    peer_dir = None
    with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        need(proc.stdout.readline() == b'READY\n', 'preflight')
        proc.stdin.write(raw); proc.stdin.flush()
        need(proc.stdout.readline() == b'STAGED\n', 'bootstrap')
        l = LinkR24C(proc.stdout, proc.stdin, Path(tmp), 'valinor')
        hello = l.recv('hello')
        need(hello[0] != boot(l.sid) and Path(hello[1]).name == CACHE[0], 'peer two-boot-ids')
        peer_dir = hello[2]
        print('PEER', hello[1:], flush=True)
        l.send('plan', [records, seed, PIN8[0], m, enrollment])
        ready = l.recv('ready'); same(ready['checkpoint'], CP[0], 'head')
        session_salt = ready['session_salt']
        setup = clock() - t0
        print('INHERITED', ready['watches'], 'watches | verity=', ready['runtime']['ctx']['verity']['status'], flush=True)
        same(ready['runtime']['code'], code_root(raw), 'code')
        check_runtime(ready['runtime'], m, records)
        ticket = digest(ready['runtime'])
        l.prepare(); rtt = ping(l, False); samples = []; times = []; lanes_seq = []
        for b, lanes in enumerate(order(seed)):
            for lane in lanes:
                l.select(lane); l.reset(); t = clock()
                if lane == 'r24c_1rtt_unified':
                    s_nonce = secrets.token_hex(24)
                    l.send('lease_1rtt', [session_salt, s_nonce, CP[0], records[6]['root'], digest(m), enrollment, ticket, [b, lane, len(times)], 5])
                    row = l.recv('result')
                else:
                    l.send('begin', [b, lane, len(times)])
                    nonce = l.recv('challenge')
                    l.send('lease', [nonce, CP[0], records[6]['root'], digest(m), enrollment, ticket, [b, lane, len(times)], 5])
                    row = l.recv('result')
                times.append(clock() - t); samples.append(l.finish()); lanes_seq.append((b, lane))
        binding, peer = l.recv('metrics'); same(binding, ticket, 'ticket')
        end_msg = l.recv('end')
        need(proc.wait(timeout=45) == 0, 'peer exit')
        l.close()
    if peer_dir and Path(peer_dir).name.startswith('PROBATIO-R24C-peer.'):
        subprocess.run(['ssh', '-n', '-o', 'BatchMode=yes', target, 'rm', '-rf', '--', peer_dir], check=False)
    return dict(
        local=boot(l.sid), peer_boot=hello[0], seed=seed, target='<peer>',
        setup_ms=round(setup / 1e6, 3), echo_ms=round(statistics.median(rtt) / 1e6, 3),
        watches=ready['watches'], runtime_files=ready['runtime']['files'],
        interpreter_verity=ready['runtime']['ctx']['verity'],
        lanes_seq=lanes_seq, wall=times, samples=samples, peer=peer,
        end=end_msg, total_ms=round((clock() - t0) / 1e6, 3)
    )

def nearest_rank_p95(vals):
    s = sorted(vals)
    k = max(1, (95 * len(s) + 99) // 100)
    return s[k - 1]

def paired_bootstrap(a, b, n_boot=2000, seed=24901):
    rng = random.Random(seed)
    n = len(a)
    ratios = []
    for _ in range(n_boot):
        idxs = [rng.randrange(n) for _ in range(n)]
        ratios.append(statistics.median(a[i] for i in idxs) / statistics.median(b[i] for i in idxs))
    ratios.sort()
    return dict(
        median=round(statistics.median(a) / statistics.median(b), 3),
        paired_bootstrap_95=[round(ratios[int(0.025 * n_boot)], 3), round(ratios[int(0.975 * n_boot)], 3)],
        second_faster=sum(1 for x, y in zip(a, b) if y < x),
        pairs=n,
    )

def main():
    start()
    inputs = old.ancestry(False)
    records, obj, m, enrollment, target = inputs
    target = os.environ.get('PROBATIO_PEER_HOST', target)
    w = Path(tempfile.mkdtemp(prefix='PROBATIO-R24C.', dir=j.D))
    print('EVIDENCE_ROOT=' + str(w), flush=True)
    sessions = []
    for i in range(4):
        print(f'CAMPAIGN {i//2 + 1} SESSION {i+1}/4', flush=True)
        x = run_session(target, records, m, enrollment)
        sessions.append(x)
        by_l = {ln: [x['wall'][k] / 1e6 for k, (_, ll) in enumerate(x['lanes_seq']) if ll == ln] for ln in LANES}
        print('  ' + ' | '.join(f'{ln}={statistics.median(by_l[ln]):.3f}ms' for ln in LANES), flush=True)

    campaigns = []
    for ci, pair in enumerate(((0, 1), (2, 3))):
        paired = {ln: [] for ln in LANES}
        for si in pair:
            s = sessions[si]
            for b in range(12):
                row = {ll: s['wall'][k] / 1e6 for k, (bb, ll) in enumerate(s['lanes_seq']) if bb == b}
                for ln in LANES:
                    paired[ln].append(row[ln])
        med = {ln: round(statistics.median(paired[ln]), 3) for ln in LANES}
        p95 = {ln: round(nearest_rank_p95(paired[ln]), 3) for ln in LANES}
        campaigns.append(dict(
            campaign=ci + 1,
            median_ms=med,
            p95_ms=p95,
            r24b_unified_under_15=med['r24b_unified'] < 15.0,
            r24b_unified_under_10=med['r24b_unified'] < 10.0,
            r24b_unified_p95_under_29=p95['r24b_unified'] < 29.0,
            r24c_1rtt_under_15=med['r24c_1rtt_unified'] < 15.0,
            r24c_1rtt_under_10=med['r24c_1rtt_unified'] < 10.0,
            r24c_1rtt_p95_under_29=p95['r24c_1rtt_unified'] < 29.0,
            crystal_over_r24b_unified=paired_bootstrap(paired['r23j9_crystal'], paired['r24b_unified'], seed=24910 + ci),
            crystal_over_r24c_1rtt=paired_bootstrap(paired['r23j9_crystal'], paired['r24c_1rtt_unified'], seed=24920 + ci),
            r24b_unified_over_r24c_1rtt=paired_bootstrap(paired['r24b_unified'], paired['r24c_1rtt_unified'], seed=24930 + ci),
        ))

    phase_medians = {}
    for ln in LANES:
        walls = []; peers = []; senders = []
        for s in sessions:
            for k, (_, ll) in enumerate(s['lanes_seq']):
                if ll == ln:
                    walls.append(s['wall'][k] / 1e6)
                    peers.append(s['peer'][k])
                    senders.append(s['samples'][k])
        pm = dict(wall=round(statistics.median(walls), 3), p95_wall=round(nearest_rank_p95(walls), 3))
        for key in ['checkpoint', 'runtime', 'history', 'measure', 'disk', 'extract', 'validation',
                    'lease_wait_verify', 'join_wait', 'gate', 'sensor', 'append', 'archive',
                    'account', 'runtime_final', 'ledger', 'sign', 'verify_ex_ledger', 'cpu']:
            vals = [p.get(key, 0) / 1e6 for p in peers]
            pm[key] = round(statistics.median(vals), 3)
        for key in ['ledger', 'sign', 'verify_ex_ledger', 'cpu']:
            vals = [sd.get(key, 0) / 1e6 for sd in senders]
            pm['sender_' + key] = round(statistics.median(vals), 3)
        phase_medians[ln] = pm

    passport = dict(
        schema='PROBATIO/R24C/1',
        mode='SSH_TWO_BOOT_IDS_FULL_R23J9_ENVELOPE_1RTT',
        r23j9_ancestor_seal='830c2c0f7e9cf3af2e19c1d1fedd77868d4d9aab439dc5446d39451c5000bcda',
        r24b_ancestor_seal='534da21fe2d62a01803017bc903abeae32bcc17abb272e18526cbcbb328619db',
        local_boot_id=sessions[0]['local'],
        peer_boot_id=sessions[0]['peer_boot'],
        interpreter_measured=all(s['interpreter_verity']['status'] == 'MEASURED' for s in sessions),
        watches_per_session=[s['watches'] for s in sessions],
        runtime_files_per_session=[s['runtime_files'] for s in sessions],
        echo_ms_by_session=[s['echo_ms'] for s in sessions],
        trials_total=144,
        campaigns=campaigns,
        phase_medians_ms=phase_medians,
        r24c_1rtt_under_15_both=all(c['r24c_1rtt_under_15'] for c in campaigns),
        r24c_1rtt_under_10_both=all(c['r24c_1rtt_under_10'] for c in campaigns),
        r24c_1rtt_p95_under_29_both=all(c['r24c_1rtt_p95_under_29'] for c in campaigns),
        execution_authority='NONE',
        production_changes=False,
        hardware_attestation=False,
        bpf_enforcement='UNKNOWN',
        live_spend=0,
    )
    save(w / 'SESSIONS.json', sessions)
    save(w / 'PASSPORT.json', passport)
    sums = ''.join(sha(p) + '  ' + p.name + '\n' for p in sorted(w.iterdir()) if p.is_file() and p.name != 'SHA256SUMS')
    (w / 'SHA256SUMS').write_text(sums)
    seal = sha(w / 'SHA256SUMS')
    print(json.dumps(passport, indent=2))
    print('R24C_SEAL=' + seal)
    print('R24C_1RTT_FULL_ENVELOPE_PASS')

if __name__ == '__main__':
    main()
