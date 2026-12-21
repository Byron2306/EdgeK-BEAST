import sys, pathlib, fcntl
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from identity_r24c import *

EXPECTED_SEALS = fcntl.F_SEAL_SEAL | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE

def run(w, lab, bootstrap):
    l = LinkR24C(sys.stdin.buffer, sys.stdout.buffer, w, 'acer')
    source = Path.home() / CACHE[lab]
    l.send('hello', [boot(l.sid), str(source), str(w)])
    records, seed, pin, m, enrollment = l.recv('plan')
    same(pin, PIN8[lab], 'ancestor')
    anchor = m['sha256']
    need(re.fullmatch('[a-f0-9]{32}', m['tag']) and m['profile'] == PROFILE, 'plan')
    store = Path.home() / ('PROBATIO-R23J6-store.' + m['tag'])
    start_ns = clock()
    gates = controls()
    tools = source / 'tools'; db = source / 'peer'
    need(not source.is_symlink() and not (source / 'state.json').is_symlink(), 'ancestor link')

    with contextlib.closing(Watch([source])) as watcher, tempfile.TemporaryDirectory(dir=w) as tmp, contextlib.ExitStack() as stack:
        tmp = Path(tmp)
        state = read(source / 'state.json')
        ctx = digest([TOOL, platform.platform(), sha(Path(sys.executable)), digest(records)])
        checkstate(state, lab, records, ctx)
        for side in ('*-wal', '*-journal', '*-shm'):
            need(not list(db.glob(side)), 'active database')
        need(not any(p.is_symlink() for p in db.rglob('*')), 'peer link')
        copy = shutil.copytree(db, tmp / 'peer', symlinks=True)
        rows = j.view(copy); scope(rows, records)
        same([len(rows), digest(rows)], [7, state['timeline']], 'sensor lineage')
        r = records[6]; c = j.bucket(copy)
        for rec in records:
            j.unpack(c, rec)
        checks = j.controls(copy, rows)
        root = verifytools(tools, TOOL)
        same(m, contract(lab, records, dict(sha256=anchor, size=m['size'], fsverity=dict(status='MEASURED', digest=m['verity'])), ctx, m['tag'], m['profile']), 'context')
        gates6 = life(rows, records)
        watcher.guard()
        raw = pack(j.guarded(copy, state['timeline'], 'A', r['root']), r, lab)
        same([H(raw), len(raw)], [anchor, m['size']], 'J3 bytes')
        same(enrollment[1], SEALS[lab][1], 'predecessor')
        need(re.fullmatch('[a-f0-9]{64}', enrollment[0]) is not None, 'enrollment')
        guard = stack.enter_context(contextlib.closing(Watch([store])))
        payload = disk(store, m)
        need(payload == raw, 'history')
        fd, man = j.extrusion.makefd(j.cap, payload, anchor); stack.callback(os.close, fd)
        same(mutation_checks(fd), [1] * 4, 'memory protection')

        store_dir_fd = os.open(store, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        stack.callback(os.close, store_dir_fd)
        proof_fd = os.open('A.proof', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=store_dir_fd)
        stack.callback(os.close, proof_fd)
        if not lab:
            same(measure(proof_fd), m['verity'], 'pinned proof verity')

        pool = stack.enter_context(concurrent.futures.ThreadPoolExecutor(max_workers=1))
        guard.guard(); watcher.guard()
        l.prepare(); stack.callback(l.close)
        pool.submit(lambda: None).result()
        frequency()
        codeguard = stack.enter_context(contextlib.closing(Watch([HOME24C])))
        runtime = Runtime(bootstrap, stack)
        runtime.info['code'] = source_tree()
        codeguard.guard()
        runtime.info['platform'] = platform.platform()
        check_runtime(runtime.info, m, records)
        ticket = digest(runtime.info)
        u = clock()
        projection = qualify(payload, anchor, r, lab)
        projection_ns = clock() - u

        def open_reader():
            db2 = j.wal21.connect(copy)
            db2.execute('PRAGMA query_only=ON')
            same(j.snapshot(db2), rows, 'thread snapshot')
            dv = db2.execute('PRAGMA data_version').fetchone()[0]
            return db2, dv
        threaded, pinned_dv = pool.submit(open_reader).result()
        stack.callback(lambda: pool.submit(threaded.close).result())

        # Direct read-only reader on main thread for 1-RTT lane (zero thread-handoff latency)
        main_reader = stack.enter_context(contextlib.closing(j.wal21.connect(copy)))
        main_reader.execute('PRAGMA query_only=ON')
        same(main_reader.execute('PRAGMA data_version').fetchone()[0], pinned_dv, 'main dv')

        arc = EvidenceArchive(w / 'events')
        arc_count = 0
        uni_count = 0
        uni_tip = '0' * 64

        # Fresh 256-bit session-pre-bound challenge salt for 1-RTT lane
        session_salt = secrets.token_hex(32)
        seen_1rtt_nonces = set()

        l.send('ready', dict(
            projection_ns=projection_ns, runtime=runtime.info, manifest=m,
            lifecycle=gates6, predecessor=enrollment, bpf=bpf_marker(),
            merkle=root, ctx=ctx, watches=watcher.count, setup_ns=clock() - start_ns,
            controls=gates, history=checks, checkpoint=digest(state),
            session_salt=session_salt
        ))
        ping(l, True)

        events = []; metrics = []
        state_stat0 = filekey(os.stat(source / 'state.json'))

        def validate_2rtt(d, lane):
            t = clock()
            if lane == 'r23j9_crystal':
                timed(d, 'checkpoint', lambda: checkstate(read(source / 'state.json'), lab, records, ctx))
                d['python_hash'] = 0
                if decide(lane, runtime.protected) == 'HASH':
                    timed(d, 'python_hash', runtime.hash)
                timed(d, 'runtime', runtime.guard)
                guard.guard()
                same(timed(d, 'history', j.snapshot, threaded), rows, 'history')
                d['measure'] = 0
                data = timed(d, 'disk', measured_read, store, m, d)
                need((d['measure'] == 0) == lab, 'measurement coverage')
                f = timed(d, 'extract', reuse, projection, data, anchor, r, lab)
            else:
                timed(d, 'checkpoint', lambda: need(filekey(os.stat(source / 'state.json')) == state_stat0, 'checkpoint stat'))
                d['python_hash'] = 0
                if decide(lane, runtime.protected) == 'HASH':
                    timed(d, 'python_hash', runtime.hash)
                timed(d, 'runtime', runtime.guard)
                guard.guard()
                timed(d, 'history', lambda: need(threaded.execute('PRAGMA data_version').fetchone()[0] == pinned_dv, 'dv'))
                d['measure'] = 0
                if not lab:
                    t_m = clock()
                    same(measure(proof_fd), m['verity'], 'proof verity')
                    d['measure'] = clock() - t_m
                d['disk'] = d['measure']
                f = timed(d, 'extract', reuse_sealed, projection, fd, EXPECTED_SEALS, anchor, r, lab)
            d['validation'] = clock() - t
            return f

        for block, lanes in enumerate(order(seed)):
            for lane in lanes:
                idx = len(events); label = [block, lane, idx]
                l.select(lane); l.reset()
                d = {}

                if lane == 'r24c_1rtt_unified':
                    # 1-RTT unified lane: ONE incoming signed lease_1rtt frame -> ONE atomic WAL commit -> ONE result frame!
                    l.defer_next_commit(True)
                    t = clock()
                    lease1 = timed(d, 'lease_wait_verify', l.recv, 'lease_1rtt')
                    try:
                        now = time.monotonic()
                        watcher.guard(); guard.guard(); codeguard.guard()
                        s_salt, s_nonce, cp_in, rroot_in, dm_in, enr_in, tkt_in, lbl_in, ttl_in = lease1
                        need(s_salt == session_salt, 'session salt')
                        need(type(s_nonce) is str and len(s_nonce) == 48 and s_nonce not in seen_1rtt_nonces, 'sender nonce')
                        seen_1rtt_nonces.add(s_nonce)
                        check_lease([cp_in, rroot_in, dm_in, enr_in, tkt_in, lbl_in, ttl_in],
                                    [CP[lab], r['root'], digest(m), enrollment, ticket, label, 5], now + 5)

                        tv = clock()
                        timed(d, 'checkpoint', lambda: need(filekey(os.stat(source / 'state.json')) == state_stat0, 'checkpoint stat'))
                        d['python_hash'] = 0
                        if decide(lane, runtime.protected) == 'HASH':
                            timed(d, 'python_hash', runtime.hash)
                        timed(d, 'runtime', runtime.guard)
                        timed(d, 'history', lambda: need(main_reader.execute('PRAGMA data_version').fetchone()[0] == pinned_dv, 'dv'))
                        d['measure'] = 0
                        if not lab:
                            t_m = clock()
                            same(measure(proof_fd), m['verity'], 'proof verity')
                            d['measure'] = clock() - t_m
                        d['disk'] = d['measure']
                        f = timed(d, 'extract', reuse_sealed, projection, fd, EXPECTED_SEALS, anchor, r, lab)
                        d['validation'] = clock() - tv
                        d['join_wait'] = 0

                        same(timed(d, 'gate', permit, rows, head(records), r, state['checked']['6'][1:3], now + 5), 'TEST_REUSE', 'gate')
                        u = clock(); ev = j.event(r); j.validate_event(ev, r); d['sensor'] = clock() - u

                        uni_count += 1
                        t_ap = clock()
                        uni_tip = l.commit_unified_archive(uni_count, uni_tip, dict(trial=idx, lane=lane, pack=anchor, sensor=ev))
                        d['append'] = clock() - t_ap
                        d['archive'] = 0
                        events.append(digest(ev))
                        timed(d, 'account', accounting, uni_count, uni_count)
                        d['runtime_final'] = 0  # runtime.guard() already ran serially inside this trial!
                        codeguard.guard(); guard.guard(); watcher.guard()
                        need(time.monotonic() < now + 5, 'expired')
                        l.send('result', dict(
                            label=label, ns=clock() - t, validation_ns=d['validation'],
                            pack=anchor, archive_tip=uni_tip, sensor=events[-1],
                            objects=digest(receipt(f)['objects']), status='TEST_REUSE'
                        ))
                        d.update(l.finish()); metrics.append(d)
                    except Exception:
                        if l.db.in_transaction:
                            l.db.rollback()
                        l.defer_next_commit(False)
                        raise
                else:
                    # 2-RTT lanes: r23j9_crystal (control) and r24b_unified
                    same(l.recv('begin'), label, 'trial')
                    t = clock(); watcher.guard(); guard.guard(); codeguard.guard()
                    nonce = secrets.token_hex(24); now = time.monotonic()
                    l.send('challenge', nonce)

                    if lane == 'r24b_unified':
                        l.defer_next_commit(True)

                    future = pool.submit(validate_2rtt, d, lane)
                    lease = timed(d, 'lease_wait_verify', l.recv, 'lease')
                    try:
                        check_lease(lease, [nonce, CP[lab], r['root'], digest(m), enrollment, ticket, label, 5], now + 5)
                        u = clock()
                        f = future.result()
                        d['join_wait'] = clock() - u
                        guard.guard(); watcher.guard(); need(time.monotonic() < now + 5, 'expired')
                        same(timed(d, 'gate', permit, rows, head(records), r, state['checked']['6'][1:3], now + 5), 'TEST_REUSE', 'gate')
                        u = clock(); ev = j.event(r); j.validate_event(ev, r); d['sensor'] = clock() - u

                        if lane == 'r23j9_crystal':
                            entry = timed(d, 'append', arc.append, dict(trial=idx, lane=lane, pack=anchor, sensor=ev))
                            arc_count += 1
                            events.append(digest(ev))
                            verified = timed(d, 'archive', verify_archive, w / 'events')
                            need(verified['ok'] and verified['last_entry_sha256'] == entry['entry_sha256'], 'archive')
                            timed(d, 'account', accounting, arc_count, verified['total_entries'])
                            tip_out = entry['entry_sha256']
                        else:  # r24b_unified
                            uni_count += 1
                            t_ap = clock()
                            uni_tip = l.commit_unified_archive(uni_count, uni_tip, dict(trial=idx, lane=lane, pack=anchor, sensor=ev))
                            d['append'] = clock() - t_ap
                            d['archive'] = 0
                            events.append(digest(ev))
                            timed(d, 'account', accounting, uni_count, uni_count)
                            tip_out = uni_tip
                    except Exception:
                        if l.db.in_transaction:
                            l.db.rollback()
                        l.defer_next_commit(False)
                        raise

                    timed(d, 'runtime_final', runtime.guard); codeguard.guard()
                    guard.guard(); watcher.guard(); need(time.monotonic() < now + 5, 'expired')
                    l.send('result', dict(
                        label=label, ns=clock() - t, validation_ns=d['validation'],
                        pack=anchor, archive_tip=tip_out, sensor=events[-1],
                        objects=digest(receipt(f)['objects']), status='TEST_REUSE'
                    ))
                    d.update(l.finish()); metrics.append(d)

        # Full end-of-session verification for BOTH archives + runtime + store
        same(verifytools(tools, TOOL), root, 'final rescan')
        same(read(source / 'state.json'), state, 'end checkpoint'); watcher.guard()
        guard.guard(); same(H(disk(store, m)), anchor, 'final pack')
        arc.seal(); z = verify_archive(w / 'events')
        need(z['ok'] and z['segments'] == z['sealed_segments'] and z['total_entries'] == arc_count, 'sealed archive')
        u_cnt, u_head = l.verify_unified_archive(uni_count, uni_tip)
        runtime.finish()
        same(source_tree(), runtime.info['code'], 'worker bundle drift')
        codeguard.guard()
        l.send('metrics', [ticket, metrics])
        l.send('end', [digest(events), z['last_entry_sha256'], u_head, accounting(len(events), z['total_entries'] + u_cnt), root])

if __name__ == '__main__':
    start()
    if len(sys.argv) == 3:
        sys.exit(stage(Path(sys.argv[1]), sys.argv[2]))
    run(Path(sys.argv[1]), sys.argv[2] == 'lab', json.loads(sys.argv[3]))
