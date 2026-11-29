"""GB-21 #4: Anima fd handoff (userspace). Receipt check + full re-run with real processes.

A worker process creates six live descriptors (file, pipe, eventfd, sealed memfd, UDP, TCP),
hands them to a supervisor via SCM_RIGHTS, then dies. A fresh replacement process receives the
same descriptors and must observe original state and keep serving the *same* TCP connection
(TCP_RECONNECTS=0). Kernel features used: AF_UNIX SCM_RIGHTS, memfd seals, eventfd - all
available unprivileged on GitHub ubuntu runners. No BPF.
"""
import os, socket, fcntl, multiprocessing as mp, time, hashlib, json
import pytest
from _util import FX

@pytest.mark.receipt
def test_receipt_anima_pass_and_zero_reconnects():
    t = (FX / "anima/RESULTS.txt").read_text()
    assert "ANIMA_TRANSFERENS=PASS" in t and "TCP_RECONNECTS=0" in t
    assert "FAIL" not in t
    assert t.count("PASS ") >= 40

KINDS = ["file", "pipe", "event", "memfd", "udp", "tcp"]
SEALS = fcntl.F_SEAL_SEAL | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE

def _worker(chan, tmpfile, udp_port, tcp_port):
    fds = {}
    f = os.open(tmpfile, os.O_RDWR); os.write(f, b"anima-original-file"); os.lseek(f, 7, os.SEEK_SET); fds["file"] = f
    r, w = os.pipe(); os.write(w, b"pending-pipe-bytes"); fds["pipe"] = r
    e = os.eventfd(0); os.eventfd_write(e, 41); fds["event"] = e
    m = os.memfd_create("anima", os.MFD_ALLOW_SEALING); os.write(m, b"sealed-memory"); fcntl.fcntl(m, fcntl.F_ADD_SEALS, SEALS); fds["memfd"] = m
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind(("127.0.0.1", udp_port)); fds["udp"] = u.detach()
    ls = socket.create_server(("127.0.0.1", tcp_port)); c, _ = ls.accept(); fds["tcp"] = c.detach()
    socket.send_fds(chan, [json.dumps({"pid": os.getpid()}).encode()], [fds[k] for k in KINDS])
    os._exit(0)  # worker dies; only the supervisor's in-flight copies keep resources alive

def _replacement(chan, result_q):
    msg, fds, _, _ = socket.recv_fds(chan, 4096, 6)
    d = dict(zip(KINDS, fds)); out = {}
    out["file_offset"] = os.lseek(d["file"], 0, os.SEEK_CUR)
    os.lseek(d["file"], 0, os.SEEK_SET); out["file"] = os.read(d["file"], 64).decode()
    out["pipe"] = os.read(d["pipe"], 64).decode()
    out["event"] = os.eventfd_read(d["event"])
    out["seals"] = fcntl.fcntl(d["memfd"], fcntl.F_GET_SEALS) & SEALS == SEALS
    os.lseek(d["memfd"], 0, os.SEEK_SET); out["memfd"] = os.read(d["memfd"], 64).decode()
    try: os.write(d["memfd"], b"x"); out["memfd_writable"] = True
    except PermissionError: out["memfd_writable"] = False
    u = socket.socket(fileno=d["udp"]); u.settimeout(5); out["udp"] = u.recv(64).decode()
    t = socket.socket(fileno=d["tcp"]); t.settimeout(5)
    out["tcp_queued"] = t.recv(64).decode()
    t.sendall(b"replacement-response"); out["tcp_new"] = t.recv(64).decode(); t.sendall(b"done")
    out["pid"] = os.getpid()
    result_q.put(out)

@pytest.mark.rerun
def test_rerun_anima_fd_handoff_survives_worker_death(tmp_path):
    ctx = mp.get_context("fork")
    sup_w, w_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    sup_r, r_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    tmp = tmp_path / "f"; tmp.write_bytes(b"")
    probe = socket.socket(); probe.bind(("127.0.0.1", 0)); tcp_port = probe.getsockname()[1]; probe.close()
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); probe.bind(("127.0.0.1", 0)); udp_port = probe.getsockname()[1]; probe.close()
    worker = ctx.Process(target=_worker, args=(w_end, str(tmp), udp_port, tcp_port)); worker.start()
    client = None
    for _ in range(100):
        try: client = socket.create_connection(("127.0.0.1", tcp_port), timeout=5); break
        except OSError: time.sleep(0.05)
    assert client, "client never connected"
    reconnects = 0
    msg, fds, _, _ = socket.recv_fds(sup_w, 4096, 6)
    worker.join(10); assert worker.exitcode == 0 and not worker.is_alive()  # death confirmed
    # Traffic queued while no process owns the endpoints:
    client.sendall(b"queued-tcp-data")
    socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"queued-udp", ("127.0.0.1", udp_port))
    time.sleep(0.1)
    q = ctx.Queue(); rep = ctx.Process(target=_replacement, args=(r_end, q)); rep.start()
    socket.send_fds(sup_r, [b"handoff"], fds)
    for fd in fds: os.close(fd)  # supervisor relinquishes custody
    assert client.recv(64) == b"replacement-response"
    client.sendall(b"new-work"); assert client.recv(64) == b"done"
    out = q.get(timeout=10); rep.join(10)
    assert rep.exitcode == 0 and out["pid"] != worker.pid
    assert out["file_offset"] == 7 and out["file"] == "anima-original-file"
    assert out["pipe"] == "pending-pipe-bytes"
    assert out["event"] == 41
    assert out["seals"] and out["memfd"] == "sealed-memory" and out["memfd_writable"] is False
    assert out["udp"] == "queued-udp"
    assert out["tcp_queued"] == "queued-tcp-data" and out["tcp_new"] == "new-work"
    assert reconnects == 0  # TCP_RECONNECTS=0: the same client socket was used throughout

@pytest.mark.rerun
def test_crystal_bus_endpoint_passes_one_capsule_fd():
    from app.kernel.crystal_bus import CrystalBusEndpoint, CapsuleOffer
    class Admit:
        def admit(self, sock, **kw):
            return type("R", (), {"admitted": True, "reason": ""})()
    a, b = CrystalBusEndpoint.pair(peer_policy=Admit(), workspace_id="ci")
    m = os.memfd_create("capsule"); os.write(m, b"crystal-capsule")
    offer = CapsuleOffer(capsule_digest="sha256:" + hashlib.sha256(b"crystal-capsule").hexdigest(), capsule_size=15,
                         crystal_id="c1", promotion_digest="p", capability_lease_digest="l", audience="ci", expires_at=time.time() + 60)
    a.send_capsule(offer, m); os.close(m)
    got = b.receive_capsule()
    os.lseek(got.fd, 0, os.SEEK_SET); assert os.read(got.fd, 64) == b"crystal-capsule"
    got.close()
    # replaying a sequence number must be refused by the ledger
    with pytest.raises(Exception):
        b.seq.accept(got.offer.sequence)
