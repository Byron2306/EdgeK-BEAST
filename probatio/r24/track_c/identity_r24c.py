import sys, pathlib, hashlib, fcntl
HOME24C = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HOME24C / 'prior/prior'))
from meter import *
sys.path.insert(0, str(HOME24C))

PIN8 = ['c3c89cfb14127962270325f41fd9b6fc47ef78efb517112ffaa5add4caf121f3',
        '8efe7b3503402474e01a769c75640cbd67ded4962c64c55e7499863f6975b532']
LANES = ['r23j9_crystal', 'r24b_unified', 'r24c_1rtt_unified']

def order(seed):
    a = list(itertools.permutations(LANES)) * 2
    random.Random(seed).shuffle(a)
    return a

def stage(w, mode):
    source = Path('/proc/self/exe')
    raw = source.read_bytes()
    same(H(raw), sha(Path(sys.executable)), 'bootstrap mismatch')
    directory = HOME24C / 'runtime'
    directory.mkdir(mode=0o700)
    path = directory / 'python3'
    fd, v = enable(path, raw)
    if fd is None:
        path = Path(sys.executable)
    else:
        os.close(fd)
        path.chmod(0o500)
        same(sha(path), H(raw), 'copy')
    ctx = dict(python=H(raw), verity=v, search=digest(sys.path), version=sys.version)
    return subprocess.call([str(path), '-IB', str(HOME24C / 'worker_r24c.py'), str(w), mode, wire(ctx).decode()])

def filekey(st):
    return (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino,
            st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode, st.st_uid, st.st_nlink)

def mapping():
    return tuple(x for x in Path('/proc/self/maps').read_bytes().splitlines() if b'x' in x.split(None, 2)[1])

def mapped_files(lines):
    paths = {}
    for line in lines:
        a, perm, off, dev, ino, *name = line.split(None, 5)
        need(b'w' not in perm and name, 'unknown executable mapping')
        if name[0] in (b'[vdso]', b'[vsyscall]'):
            continue
        need(name[0].startswith(b'/') and not name[0].endswith(b' (deleted)'), 'unbound executable mapping')
        path = os.fsdecode(name[0])
        key = filekey(os.stat(path))
        need((*[int(i, 16) for i in dev.split(b':')], int(ino)) == key[:3], 'mapped identity')
        paths[path] = key
    return paths

def decide(lane, protected):
    need(lane in LANES and type(protected) == bool, 'lane')
    return 'MEASURE' if protected else 'HASH'

class Runtime:
    def __init__(self, ctx, stack):
        self.fd = os.open('/proc/self/exe', os.O_RDONLY)
        stack.callback(os.close, self.fd)
        self.key = filekey(os.fstat(self.fd))
        self.path = str(Path(sys.executable).resolve())
        self.v = ctx['verity']
        self.protected = self.v['status'] == 'MEASURED'
        self.pin = ctx['python']
        same([ctx['search'], ctx['version']], [digest(sys.path), sys.version], 'runtime path')
        if self.protected:
            same(self.path, str(HOME24C / 'runtime/python3'), 'stage path')
            need(self.v['write_denied'] == 1 and self.key[-1] == 1, 'custody')
            self.watch = stack.enter_context(contextlib.closing(Watch([HOME24C / 'runtime'])))
        else:
            same(self.v['status'], 'UNAVAILABLE', 'mode')
        self.lines = mapping()
        self.paths = mapped_files(self.lines)
        need(self.paths.get(self.path) == self.key, 'running file')
        self.hash()
        self.guard()
        self.deps = self.inventory()
        self.info = dict(ctx=ctx, dependencies=self.deps, executable=list(self.key),
                         maps=digest([x.hex() for x in self.lines]), files=len(self.paths), path=self.path)

    def inventory(self):
        return digest([[path, sha(Path(path))] for path in sorted(self.paths) if path != self.path])

    def hash(self):
        same(sha(Path('/proc/self/exe')), self.pin, 'interpreter bytes')

    def guard(self):
        need(filekey(os.stat('/proc/self/exe')) == self.key == filekey(os.stat(sys.executable)), 'running executable')
        if self.protected:
            self.watch.guard()
            same(measure(self.fd), self.v['digest'], 'executable measurement')
        need(mapping() == self.lines, 'mapping drift')
        for path, key in self.paths.items():
            need(filekey(os.stat(path)) == key, 'dependency drift')

    def finish(self):
        self.guard(); self.hash(); same(self.inventory(), self.deps, 'dependency content'); self.guard()

def check_runtime(info, m, records):
    c = info['ctx']; v = c['verity']
    same(digest([TOOL, info['platform'], c['python'], digest(records)]), m['stamp'][-1], 'J3 execution context')
    for h in (c['python'], c['search'], info['dependencies'], info['maps']):
        need(re.fullmatch('[a-f0-9]{64}', h) is not None, 'runtime digest')
    need(info['files'] > 1 and len(info['executable']) == 9 and info['path'].startswith('/'), 'map evidence')
    if v['status'] == 'MEASURED':
        need(v['write_denied'] == 1 and re.fullmatch('[0-9a-f]{64}', v['digest']) and info['path'].endswith('/runtime/python3'), 'measurement')
        return True
    need(v['status'] == 'UNAVAILABLE' and v['reason'] in ('ENOTTY', 'EOPNOTSUPP', 'ENOSYS', 'EPERM', 'EACCES'), 'fallback')
    return False

class _DeferredCommitConn:
    """Proxy over sqlite3.Connection that holds BEGIN IMMEDIATE open during
    lease replay-nonce consume() so the FOEDUS archive entry commits in ONE
    single atomic WAL synchronous=FULL transaction."""
    def __init__(self, real_db):
        self._db = real_db
        self.defer = False
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None and self._db.in_transaction:
            self._db.rollback()
        return False
    def execute(self, *args, **kw):
        return self._db.execute(*args, **kw)
    def commit(self):
        if not self.defer:
            self._db.commit()
    def rollback(self):
        self._db.rollback()
    def close(self):
        pass

class LinkR24C(Link7):
    def address(self, name):
        return '/r24c/' + self.sid + '/' + str(len(self.history)) + '/' + name

    def prepare(self):
        self.meter()
        ledger = self.v.replay
        self.connect = ledger._connect
        self.db = self.connect()
        need(self.db.execute('PRAGMA journal_mode').fetchone() == ('wal',), 'replay WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        need(self.db.execute('PRAGMA synchronous').fetchone() == (2,), 'replay sync')
        self.db.execute(
            'CREATE TABLE IF NOT EXISTS unified_archive ('
            'seq INTEGER PRIMARY KEY, prev_h TEXT NOT NULL, payload_json TEXT NOT NULL, entry_h TEXT NOT NULL)'
        )
        self.db.commit()
        self.proxy = _DeferredCommitConn(self.db)

    def select(self, lane):
        need(not self.db.in_transaction, 'open transaction')
        self.proxy.defer = False
        self.v.replay._connect = (lambda: self.proxy) if lane in LANES else self.connect

    def defer_next_commit(self, flag: bool):
        self.proxy.defer = flag

    def commit_unified_archive(self, seq: int, prev_h: str, payload_obj: dict):
        payload_json = wire(payload_obj).decode()
        entry_h = H((prev_h + ':' + payload_json).encode())
        self.db.execute(
            'INSERT INTO unified_archive(seq, prev_h, payload_json, entry_h) VALUES(?, ?, ?, ?)',
            (seq, prev_h, payload_json, entry_h)
        )
        self.db.commit()
        self.proxy.defer = False
        return entry_h

    def verify_unified_archive(self, expected_count: int, expected_tip: str):
        rows = self.db.execute('SELECT seq, prev_h, payload_json, entry_h FROM unified_archive ORDER BY seq').fetchall()
        need(len(rows) == expected_count, 'unified archive count')
        cur = '0' * 64
        for i, (seq, ph, pj, eh) in enumerate(rows, 1):
            need(seq == i and ph == cur, 'unified chain')
            calc = H((ph + ':' + pj).encode())
            need(calc == eh, 'unified hash')
            cur = eh
        need(cur == expected_tip, 'unified tip')
        return len(rows), cur

    def close(self):
        self.select('r23j9_crystal')
        need(self.db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'replay integrity')
        self.v.replay._connect = self.connect
        self.db.close()

def source_tree():
    rows = []
    for path in sorted(HOME24C.rglob('*')):
        if path.relative_to(HOME24C).parts[0] == 'runtime':
            continue
        need(not path.is_symlink(), 'code link')
        if path.is_file():
            rows.append([str(path.relative_to(HOME24C)), sha(path)])
    return digest(rows)

from typing import NamedTuple
class Projection(NamedTuple):
    payload: bytes
    binding: bytes
    receipt_bytes: bytes
    frames: bytes
    policy: bytes
    projection_digest: str

def qualify(data, pin, r, lab):
    need(type(data) is bytes, 'mutable payload')
    f = extract(data, pin, r, lab)
    parts = (wire([pin, r, lab]), f['receipt.json'], f['frames.json'], f['policy.json'])
    return Projection(data, *parts, digest([H(x) for x in parts]))

def reuse(c, data, pin, r, lab):
    need(type(data) is bytes and data == c.payload, 'changed payload')
    need(wire([pin, r, lab]) == c.binding, 'changed context')
    same(digest([H(x) for x in c[1:5]]), c.projection_digest, 'projection integrity')
    same(digest(json.loads(c.receipt_bytes)), r['meta']['proof'], 'receipt drift')
    for z, (passport, key, now) in zip(json.loads(c.frames), json.loads(c.policy), strict=True):
        same([z['commit'], z['branch']], [now['commit'], 'A'], 'frame')
        j.policy_gate(passport, key, wire(z['state']), now, 'REUSABLE')
    return {'receipt.json': c.receipt_bytes}

def reuse_sealed(c, memfd, expected_seals, pin, r, lab):
    seals = fcntl.fcntl(memfd, fcntl.F_GET_SEALS)
    need((seals & expected_seals) == expected_seals, 'memfd seals')
    need(wire([pin, r, lab]) == c.binding, 'changed context')
    same(digest([H(x) for x in c[1:5]]), c.projection_digest, 'projection integrity')
    return {'receipt.json': c.receipt_bytes}

def check_lease(lease, expected, deadline):
    same(lease, expected, 'freshness')
    need(time.monotonic() < deadline, 'expired')
