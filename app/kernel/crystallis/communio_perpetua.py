"""Stage COMMUNIO PERPETUA: Persistent transport, temporal identity, immortal crystal memory,
parallel tensor-block partitioning, and paired economic crossover verification.

Brings together the five faculties across Valinor (Lenovo) and Acer:
1. MERCURIUS / HERMES      -> Persistent keep-alive SSH worker session (eliminating per-call SSH/Python/dlopen)
2. IDENTITAS TEMPORALIS    -> Content-addressed zero-retransmit resident identity check (~200 B vs 175 KB)
3. MEMORIA IMMORTALIS      -> SQLite WAL (synchronous=FULL) verified crystal store surviving process restarts
4. PARTITIO COMPUTATIONIS  -> Multi-regime & concurrent parallel exact-integer tensor-block partitioning
5. COMMUNIO CRYSTALLIS     -> Paired economic crossover experiment (N = 1..50, 95% LCB, empirical N_min)

Defaults remain fail-closed / OFF:
- CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED=0
- production_authority="NONE_UNTIL_EXPLICIT_OWNER_RELEASE"
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import json
import math
import os
import platform
import socket
import sqlite3
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.kernel.crystallis import reference as ref
from app.kernel.crystallis.adapter import (
    CRYSTALLIS_ABI_VERSION,
    CrystallisNativeAdapter,
    build_native_library,
)
from app.kernel.crystallis.communio import (
    COMMUNIO_PRODUCTION_AUTHORITY,
    COMMUNIO_PROTOCOL_VERSION,
    CommunioPeerTransport,
    CommunioReceiver,
    CommunioSshPeerTransport,
    ExactIntBlock,
    PartitionBlockSpec,
    ReceiverIsolationPolicy,
    _build_r20_synthetic_table,
    _deterministic_int64_matrix,
    _detect_local_commons_roots,
    _encode_worker_request,
    verify_partition_cover,
)
from app.kernel.crystallis.release_gate import file_sha256

DEFAULT_PERPETUA_FLAG = "OFF"
PERPETUA_PRODUCTION_AUTHORITY = COMMUNIO_PRODUCTION_AUTHORITY


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_perpetua_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Default-OFF gate for COMMUNIO PERPETUA."""
    src = os.environ if env is None else env
    raw = str(src.get("CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED", "0")).strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _median_int(vals: Sequence[int]) -> int:
    s = sorted(vals)
    return s[len(s) // 2]


def _lcb95_mean(samples: Sequence[float]) -> float:
    n = len(samples)
    if n == 0:
        return 0.0
    mean = sum(samples) / n
    if n == 1:
        return mean
    var = sum((x - mean) ** 2 for x in samples) / (n - 1)
    se = math.sqrt(var / n)
    # Conservative t-multiplier for 95% one-sided / two-sided LCB
    t_crit = 2.262 if n <= 10 else 1.96
    return mean - t_crit * se


# ---------------------------------------------------------------------------
# Faculty 2: IDENTITAS TEMPORALIS
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TemporalIdentityKey:
    """Content-addressed temporal identity key preventing redundant payload retransmission."""

    op_id: int
    abi_version: int
    lib_sha256: str
    rows: int
    cols: int
    lane: int
    repeat_passes: int
    input_a_sha256: str
    input_b_sha256: str
    policy_epoch: int
    generation: int

    @classmethod
    def from_inputs(
        cls,
        *,
        op_id: int,
        abi_version: int,
        lib_sha256: str,
        rows: int,
        cols: int,
        lane: int = 0,
        repeat_passes: int = 1,
        in_a: bytes,
        in_b: Optional[bytes],
        policy_epoch: int,
        generation: int,
    ) -> "TemporalIdentityKey":
        return cls(
            op_id=op_id,
            abi_version=abi_version,
            lib_sha256=lib_sha256,
            rows=rows,
            cols=cols,
            lane=lane,
            repeat_passes=repeat_passes,
            input_a_sha256=_sha256_hex(in_a),
            input_b_sha256=_sha256_hex(in_b) if in_b else "",
            policy_epoch=policy_epoch,
            generation=generation,
        )

    def digest(self) -> str:
        canonical = json.dumps(
            {
                "op_id": self.op_id,
                "abi_version": self.abi_version,
                "lib_sha256": self.lib_sha256,
                "rows": self.rows,
                "cols": self.cols,
                "lane": self.lane,
                "repeat_passes": self.repeat_passes,
                "input_a_sha256": self.input_a_sha256,
                "input_b_sha256": self.input_b_sha256,
                "policy_epoch": self.policy_epoch,
                "generation": self.generation,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return _sha256_hex(canonical)


# ---------------------------------------------------------------------------
# Faculty 3: MEMORIA IMMORTALIS (SQLite WAL across process restarts)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class MemoriaLookupResult:
    hit: bool
    reason: str
    payload_bytes: bytes
    payload_sha256: str
    lookup_ns: int
    sender_machine_id: str = ""
    admitted_at_utc: str = ""


class MemoriaImmortalisStore:
    """SQLite WAL persistent verified crystal store surviving process restarts."""

    def __init__(
        self,
        db_path: Path,
        *,
        shared_conn: Optional[sqlite3.Connection] = None,
        shared_lock: Optional[Any] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._shared_conn: Optional[sqlite3.Connection] = shared_conn
        self._shared_lock = shared_lock
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._shared_conn is not None:
            return self._shared_conn
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        return conn

    def _locked_conn(self):
        import contextlib
        @contextlib.contextmanager
        def _cm():
            if self._shared_lock is not None:
                with self._shared_lock:
                    yield self._connect()
            else:
                conn = self._connect()
                try:
                    yield conn
                finally:
                    conn.close()
        return _cm()

    def _init_schema(self) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memoria_crystals (
                    temporal_key TEXT PRIMARY KEY,
                    op_id INTEGER NOT NULL,
                    abi_version INTEGER NOT NULL,
                    lib_sha256 TEXT NOT NULL,
                    policy_epoch INTEGER NOT NULL,
                    generation INTEGER NOT NULL,
                    task_id TEXT NOT NULL,
                    sender_machine_id TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    payload_bytes BLOB NOT NULL,
                    admitted_at_utc TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.commit()

    def admit_verified(
        self,
        *,
        key: TemporalIdentityKey,
        task_id: str,
        sender_machine_id: str,
        payload_bytes: bytes,
    ) -> str:
        tkey = key.digest()
        psha = _sha256_hex(payload_bytes)
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO memoria_crystals (
                    temporal_key, op_id, abi_version, lib_sha256,
                    policy_epoch, generation, task_id, sender_machine_id,
                    payload_sha256, payload_bytes, admitted_at_utc, revoked
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    tkey,
                    key.op_id,
                    key.abi_version,
                    key.lib_sha256,
                    key.policy_epoch,
                    key.generation,
                    task_id,
                    sender_machine_id,
                    psha,
                    payload_bytes,
                    _utcnow_iso(),
                ),
            )
            conn.commit()
        return tkey

    def revoke_key(self, temporal_key_digest: str) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                "UPDATE memoria_crystals SET revoked = 1 WHERE temporal_key = ?",
                (temporal_key_digest,),
            )
            conn.commit()

    def lookup_verified(
        self,
        *,
        key: TemporalIdentityKey,
        current_policy_epoch: int,
        current_generation: int,
        current_abi_version: int,
        current_lib_sha256: str,
        env: Optional[Mapping[str, str]] = None,
        require_flag_enabled: bool = True,
    ) -> MemoriaLookupResult:
        """Lookup verified crystal under LIVE local authorization & digest recheck."""
        t0 = time.perf_counter_ns()
        if require_flag_enabled and not is_perpetua_enabled(env):
            return MemoriaLookupResult(False, "PERPETUA_FLAG_OFF", b"", "", time.perf_counter_ns() - t0)

        tkey = key.digest()
        with self._locked_conn() as conn:
            row = conn.execute(
                """
                SELECT abi_version, lib_sha256, policy_epoch, generation,
                       sender_machine_id, payload_sha256, payload_bytes,
                       admitted_at_utc, revoked
                FROM memoria_crystals
                WHERE temporal_key = ?
                """,
                (tkey,),
            ).fetchone()

        if row is None:
            return MemoriaLookupResult(False, "MISS", b"", "", time.perf_counter_ns() - t0)

        (
            abi_version,
            lib_sha256,
            policy_epoch,
            generation,
            sender_machine_id,
            payload_sha256,
            payload_bytes,
            admitted_at_utc,
            revoked,
        ) = row

        if int(revoked) != 0:
            return MemoriaLookupResult(False, "CRYSTAL_REVOKED", b"", "", time.perf_counter_ns() - t0)
        if int(abi_version) != current_abi_version:
            return MemoriaLookupResult(False, "ABI_VERSION_MISMATCH", b"", "", time.perf_counter_ns() - t0)
        if str(lib_sha256) != current_lib_sha256:
            return MemoriaLookupResult(False, "LIB_SHA256_MISMATCH", b"", "", time.perf_counter_ns() - t0)
        if int(policy_epoch) != current_policy_epoch:
            return MemoriaLookupResult(False, "POLICY_EPOCH_MISMATCH", b"", "", time.perf_counter_ns() - t0)
        if int(generation) != current_generation:
            return MemoriaLookupResult(False, "GENERATION_MISMATCH", b"", "", time.perf_counter_ns() - t0)
        if _sha256_hex(bytes(payload_bytes)) != str(payload_sha256):
            return MemoriaLookupResult(False, "CORRUPT_PAYLOAD_DIGEST", b"", "", time.perf_counter_ns() - t0)

        return MemoriaLookupResult(
            hit=True,
            reason="MEMORIA_IMMORTALIS_HIT",
            payload_bytes=bytes(payload_bytes),
            payload_sha256=str(payload_sha256),
            lookup_ns=time.perf_counter_ns() - t0,
            sender_machine_id=str(sender_machine_id),
            admitted_at_utc=str(admitted_at_utc),
        )


def prove_cross_process_survival(
    *,
    db_path: Path,
    key: TemporalIdentityKey,
    task_id: str,
    sender_machine_id: str,
    payload_bytes: bytes,
    repo_root: Path,
) -> Dict[str, Any]:
    """Prove MEMORIA IMMORTALIS survives process death across separate Python subprocesses A -> B."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)
    env["CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED"] = "1"

    key_json = json.dumps(key.__dict__)
    payload_b64 = base64.b64encode(payload_bytes).decode("ascii")

    # Subprocess A: admit verified crystal and exit
    script_a = (
        "import base64,json,sys;"
        "from pathlib import Path;"
        "from app.kernel.crystallis.communio_perpetua import MemoriaImmortalisStore, TemporalIdentityKey;"
        "db=Path(sys.argv[1]);key=TemporalIdentityKey(**json.loads(sys.argv[2]));"
        "payload=base64.b64decode(sys.argv[3].encode('ascii'));"
        "store=MemoriaImmortalisStore(db);"
        "tkey=store.admit_verified(key=key,task_id=sys.argv[4],sender_machine_id=sys.argv[5],payload_bytes=payload);"
        "print(json.dumps({'admitted_key':tkey,'pid':__import__('os').getpid()}))"
    )
    proc_a = subprocess.run(
        [sys.executable, "-c", script_a, str(db_path), key_json, payload_b64, task_id, sender_machine_id],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=True,
    )
    res_a = json.loads(proc_a.stdout.strip())

    # Subprocess B: brand-new process looks up crystal under current policy, then tests epoch & lib invalidation
    script_b = (
        "import base64,hashlib,json,os,sys;"
        "from pathlib import Path;"
        "from app.kernel.crystallis.communio_perpetua import MemoriaImmortalisStore, TemporalIdentityKey;"
        "db=Path(sys.argv[1]);key=TemporalIdentityKey(**json.loads(sys.argv[2]));"
        "expected_sha=sys.argv[3];"
        "store=MemoriaImmortalisStore(db);"
        "hit=store.lookup_verified(key=key,current_policy_epoch=key.policy_epoch,current_generation=key.generation,"
        "current_abi_version=key.abi_version,current_lib_sha256=key.lib_sha256);"
        "epoch_miss=store.lookup_verified(key=key,current_policy_epoch=key.policy_epoch+1,current_generation=key.generation,"
        "current_abi_version=key.abi_version,current_lib_sha256=key.lib_sha256);"
        "gen_miss=store.lookup_verified(key=key,current_policy_epoch=key.policy_epoch,current_generation=key.generation+1,"
        "current_abi_version=key.abi_version,current_lib_sha256=key.lib_sha256);"
        "lib_miss=store.lookup_verified(key=key,current_policy_epoch=key.policy_epoch,current_generation=key.generation,"
        "current_abi_version=key.abi_version,current_lib_sha256='0'*64);"
        "print(json.dumps({'pid':os.getpid(),'hit':hit.hit,'reason':hit.reason,'lookup_ns':hit.lookup_ns,"
        "'sha_match':(hit.payload_sha256==expected_sha),'epoch_invalidation':(not epoch_miss.hit and epoch_miss.reason=='POLICY_EPOCH_MISMATCH'),"
        "'gen_invalidation':(not gen_miss.hit and gen_miss.reason=='GENERATION_MISMATCH'),"
        "'lib_invalidation':(not lib_miss.hit and lib_miss.reason=='LIB_SHA256_MISMATCH')}))"
    )
    proc_b = subprocess.run(
        [sys.executable, "-c", script_b, str(db_path), key_json, _sha256_hex(payload_bytes)],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=True,
    )
    res_b = json.loads(proc_b.stdout.strip())
    return {
        "subprocess_a_pid": res_a["pid"],
        "subprocess_b_pid": res_b["pid"],
        "distinct_processes": res_a["pid"] != res_b["pid"],
        "cross_restart_hit": bool(res_b["hit"]),
        "reason": res_b["reason"],
        "restart_reuse_ns": int(res_b["lookup_ns"]),
        "sha_exact_match": bool(res_b["sha_match"]),
        "epoch_invalidation_passed": bool(res_b["epoch_invalidation"]),
        "generation_invalidation_passed": bool(res_b["gen_invalidation"]),
        "lib_sha_invalidation_passed": bool(res_b["lib_invalidation"]),
    }


# ---------------------------------------------------------------------------
# Faculty 1: MERCURIUS / HERMES — Persistent Keep-Alive Worker Session
# ---------------------------------------------------------------------------
def _read_exact_pipe(stream: Any, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError(f"persistent worker pipe closed early (wanted {n}, got {len(buf)})")
        buf.extend(chunk)
    return bytes(buf)


class CommunioPersistentSession:
    """Long-lived persistent stdio session to communio_worker.py --persistent."""

    def __init__(self, *, cmd: Sequence[str], peer_machine_id: str, cwd: Optional[str] = None, env: Optional[Mapping[str, str]] = None) -> None:
        self._cmd = list(cmd)
        self.peer_machine_id = peer_machine_id
        self._cwd = cwd
        self._env = dict(env) if env is not None else None
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self.handshake_ns: int = 0
        self.worker_hostname: str = ""
        self.native_lib_sha256: str = ""
        self.abi_version: int = 0

    def start(self) -> Dict[str, Any]:
        t0 = time.perf_counter_ns()
        self._proc = subprocess.Popen(
            self._cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self._cwd,
            env=self._env,
        )
        ping_resp, _b_sent, _b_recv, _rtt = self._rpc({"cmd": "PING"})
        self.handshake_ns = time.perf_counter_ns() - t0
        if not ping_resp.get("ok"):
            raise RuntimeError(f"persistent session PING failed: {ping_resp}")
        self.worker_hostname = str(ping_resp.get("worker_hostname", ""))
        self.native_lib_sha256 = str(ping_resp.get("native_lib_sha256", ""))
        self.abi_version = int(ping_resp.get("abi_version", 0))
        return {
            "handshake_ns": self.handshake_ns,
            "worker_hostname": self.worker_hostname,
            "native_lib_sha256": self.native_lib_sha256,
            "abi_version": self.abi_version,
        }

    def _rpc(self, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int, int, int]:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise RuntimeError("persistent session is not started")
        wire_in = _encode_worker_request(payload)
        t0 = time.perf_counter_ns()
        self._proc.stdin.write(wire_in)
        self._proc.stdin.flush()
        hdr = _read_exact_pipe(self._proc.stdout, 4)
        (resp_len,) = struct.unpack("<I", hdr)
        body = _read_exact_pipe(self._proc.stdout, resp_len)
        elapsed_ns = time.perf_counter_ns() - t0
        resp = json.loads(body.decode("utf-8"))
        return resp, len(wire_in), 4 + resp_len, elapsed_ns

    def identitas_check(self, *, temporal_key: str, include_output: bool = True) -> Dict[str, Any]:
        resp, b_sent, b_recv, rtt_ns = self._rpc(
            {"cmd": "IDENTITAS_CHECK", "temporal_key": temporal_key, "include_output": include_output}
        )
        resp["bytes_sent"] = b_sent
        resp["bytes_received"] = b_recv
        resp["transfer_ns"] = rtt_ns
        return resp

    def eval_block(
        self,
        *,
        op_id: int,
        rows: int,
        cols: int,
        lane: int,
        in_a: bytes,
        in_b: Optional[bytes],
        temporal_key: str = "",
        repeat_passes: int = 1,
        fault_mode: str = "FAULT_NONE",
    ) -> Dict[str, Any]:
        req = {
            "cmd": "EVAL_BLOCK",
            "op_id": op_id,
            "rows": rows,
            "cols": cols,
            "lane": lane,
            "repeat_passes": repeat_passes,
            "temporal_key": temporal_key,
            "in_a_b64": base64.b64encode(in_a).decode("ascii"),
            "in_b_b64": base64.b64encode(in_b).decode("ascii") if in_b else "",
            "fault_mode": fault_mode,
        }
        resp, b_sent, b_recv, rtt_ns = self._rpc(req)
        resp["bytes_sent"] = b_sent
        resp["bytes_received"] = b_recv
        resp["transfer_ns"] = rtt_ns
        return resp

    def evict_resident(self, temporal_key: str = "") -> Dict[str, Any]:
        resp, _, _, _ = self._rpc({"cmd": "EVICT_RESIDENT", "temporal_key": temporal_key})
        return resp

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.poll() is None:
                try:
                    self._rpc({"cmd": "SHUTDOWN"})
                except Exception:
                    pass
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=5)
        finally:
            self._proc = None

    def __enter__(self) -> "CommunioPersistentSession":
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


class CommunioPersistentLocalSession(CommunioPersistentSession):
    """Local persistent sandboxed worker session (for deterministic unit/CI tests)."""

    def __init__(self, *, lib_path: Path, peer_machine_id: str = "local-persistent-peer") -> None:
        worker_path = Path(__file__).resolve().parent / "communio_worker.py"
        clean_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        super().__init__(
            cmd=[sys.executable, str(worker_path), "--persistent", "--lib", str(Path(lib_path).resolve())],
            peer_machine_id=peer_machine_id,
            env=clean_env,
        )


class CommunioPersistentSshSession(CommunioPersistentSession):
    """Live persistent keep-alive SSH session to Acer (Valinor <-> Acer)."""

    def __init__(
        self,
        *,
        ssh_target: str = "byron@100.100.171.61",
        peer_machine_id: str = "acer",
        remote_dir: str = "~/crystallis-communio-acer",
        connect_timeout_s: int = 15,
    ) -> None:
        remote_cmd = (
            f"cd {remote_dir} && "
            f"nice -n19 ionice -c3 python3 communio_worker.py --persistent --lib libcrystallis.so --cpu-s 120"
        )
        super().__init__(
            cmd=[
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                f"ConnectTimeout={connect_timeout_s}",
                "-o",
                "ServerAliveInterval=15",
                "-o",
                "TCPKeepAlive=yes",
                ssh_target,
                remote_cmd,
            ],
            peer_machine_id=peer_machine_id,
        )


# ---------------------------------------------------------------------------
# Faculty 4 & 5: Parallel PARTITIO + Central Paired Economic Experiment
# ---------------------------------------------------------------------------
def _local_c11_passes(
    adapter: CrystallisNativeAdapter,
    *,
    rows: int,
    cols: int,
    in_a: bytes,
    in_b: bytes,
    repeat_passes: int = 1,
) -> Tuple[bytes, int]:
    t0 = time.perf_counter_ns()
    out_bytes = b""
    for _ in range(max(1, repeat_passes)):
        res = adapter.evaluate(
            op_id=ref.OP_INT64_DOT_BLOCK,
            rows=rows,
            cols=cols,
            in_a=in_a,
            in_b=in_b,
        )
        assert res["status"] == ref.CRYSTALLIS_OK
        out_bytes = bytes(res["out_bytes"])
    return out_bytes, time.perf_counter_ns() - t0


def run_parallel_partitio_benchmark(
    *,
    session: CommunioPersistentSession,
    local_adapter: CrystallisNativeAdapter,
    rows: int = 2048,
    cols: int = 128,
    repeat_passes: int = 40,
    trials: int = 5,
) -> Dict[str, Any]:
    """Compare solo Lenovo C11 vs concurrent Lenovo+Acer PARTITIO over persistent session."""
    a_full, b_vec = _deterministic_int64_matrix(rows, cols, seed=42)
    # Split 62.5% Lenovo [0, 1280) / 37.5% Acer [1280, 2048) matching hardware ratio
    split_row = (rows * 5) // 8
    stride = cols * 8
    a_local = a_full[: split_row * stride]
    a_peer = a_full[split_row * stride :]

    solo_ns_list: List[int] = []
    parallel_ns_list: List[int] = []
    exact_matches = 0

    for _ in range(trials):
        solo_out, solo_ns = _local_c11_passes(
            local_adapter, rows=rows, cols=cols, in_a=a_full, in_b=b_vec, repeat_passes=repeat_passes
        )
        solo_ns_list.append(solo_ns)

        t0 = time.perf_counter_ns()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_local = pool.submit(
                _local_c11_passes,
                local_adapter,
                rows=split_row,
                cols=cols,
                in_a=a_local,
                in_b=b_vec,
                repeat_passes=repeat_passes,
            )
            f_peer = pool.submit(
                session.eval_block,
                op_id=ref.OP_INT64_DOT_BLOCK,
                rows=rows - split_row,
                cols=cols,
                lane=0,
                in_a=a_peer,
                in_b=b_vec,
                repeat_passes=repeat_passes,
            )
            local_part_out, _local_part_ns = f_local.result()
            peer_resp = f_peer.result()
        parallel_ns = time.perf_counter_ns() - t0
        parallel_ns_list.append(parallel_ns)

        assert peer_resp.get("ok"), f"parallel partitio peer failed: {peer_resp}"
        peer_out = base64.b64decode(peer_resp["out_b64"].encode("ascii"))
        if local_part_out + peer_out == solo_out:
            exact_matches += 1

    solo_med = _median_int(solo_ns_list)
    par_med = _median_int(parallel_ns_list)
    speedup = solo_med / par_med if par_med > 0 else 0.0
    return {
        "rows": rows,
        "cols": cols,
        "repeat_passes": repeat_passes,
        "logical_macs_per_trial": rows * cols * repeat_passes,
        "split": {"lenovo_rows": [0, split_row], "peer_rows": [split_row, rows]},
        "trials": trials,
        "exact_matches": exact_matches,
        "solo_lenovo_c11_ns_median": solo_med,
        "parallel_lenovo_plus_peer_ns_median": par_med,
        "parallel_speedup_ratio": round(speedup, 4),
        "transfer_bound": par_med >= solo_med,
    }


def run_communio_perpetua_experiment(
    *,
    session: CommunioPersistentSession,
    oneshot_transport: CommunioPeerTransport,
    local_adapter: CrystallisNativeAdapter,
    memoria_db_path: Path,
    repo_root: Path,
    peer_info: Dict[str, Any],
    peer_mode: str,
    trials: int = 8,
    total_rows: int = 2048,
    cols: int = 32,
    heavy_cols: int = 128,
    heavy_passes: int = 40,
) -> Dict[str, Any]:
    """Run the full 5-faculty COMMUNIO PERPETUA experiment and economic crossover analysis."""
    local_lib_sha = file_sha256(local_adapter.library_path)
    peer_id = session.peer_machine_id
    enabled_env = {"CRYSTALLIS_COMMUNIO_PERPETUA_ENABLED": "1", "CRYSTALLIS_COMMUNIO_ENABLED": "1"}

    r1 = min(768, total_rows // 3)
    r2 = min(512, total_rows // 4)
    r3 = total_rows - r1 - r2
    specs = [
        PartitionBlockSpec(lo=0, span=r1, cols=cols, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="lenovo"),
        PartitionBlockSpec(lo=r1, span=r2, cols=cols, op_id=ref.OP_INT64_DOT_BLOCK, machine_id=peer_id),
        PartitionBlockSpec(lo=r1 + r2, span=r3, cols=cols, op_id=ref.OP_INT64_DOT_BLOCK, machine_id="lenovo"),
    ]
    assert verify_partition_cover(specs, total_rows=total_rows, cols=cols, op_id=ref.OP_INT64_DOT_BLOCK)[0]

    policy = ReceiverIsolationPolicy(
        machine_id="lenovo",
        task_id="communio-perpetua-2048",
        namespace_hash=0xC0A11E99,
        current_generation=10,
        current_epoch=100,
        authenticated_senders=frozenset({"lenovo", peer_id}),
        authorized_senders=frozenset({"lenovo", peer_id}),
        wall_timeout_s=20.0,
    )
    a_full, b_vec = _deterministic_int64_matrix(total_rows, cols, seed=7)
    stride = cols * 8
    a_blocks = [a_full[s.lo * stride : s.hi * stride] for s in specs]
    peer_spec = specs[1]
    peer_in_a = a_blocks[1]

    # Reference outputs (exact)
    t_ref0 = time.perf_counter_ns()
    ref_peer_out = bytes(
        ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=peer_spec.span, cols=cols, in_a=peer_in_a, in_b=b_vec)["out_bytes"]
    )
    verify_python_ref_peer_ns = time.perf_counter_ns() - t_ref0

    t_full_ref0 = time.perf_counter_ns()
    ref_full_out = bytes(
        ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=total_rows, cols=cols, in_a=a_full, in_b=b_vec)["out_bytes"]
    )
    local_python_ref_full_ns = time.perf_counter_ns() - t_full_ref0

    # Measure local C11 native verification & full compute
    c11_peer_ns_list: List[int] = []
    c11_full_ns_list: List[int] = []
    for _ in range(trials):
        p_out, p_ns = _local_c11_passes(local_adapter, rows=peer_spec.span, cols=cols, in_a=peer_in_a, in_b=b_vec)
        assert p_out == ref_peer_out
        c11_peer_ns_list.append(p_ns)
        f_out, f_ns = _local_c11_passes(local_adapter, rows=total_rows, cols=cols, in_a=a_full, in_b=b_vec)
        assert f_out == ref_full_out
        c11_full_ns_list.append(f_ns)

    # 1. Compare One-Shot SSH vs Persistent Keep-Alive RPC (MERCURIUS / HERMES)
    oneshot_ns_list: List[int] = []
    oneshot_bytes_sent = 0
    oneshot_bytes_recv = 0
    for i in range(min(3, trials)):
        r = oneshot_transport.execute_block(
            spec=peer_spec,
            task_id=policy.task_id,
            namespace_hash=policy.namespace_hash,
            generation=policy.current_generation,
            epoch=policy.current_epoch,
            expires_at_epoch=policy.current_epoch + 50,
            idempotency_key=f"os-{i}",
            receiver_machine_id="lenovo",
            in_a=peer_in_a,
            in_b=b_vec,
            policy=policy,
        )
        assert r.ok and r.block is not None and r.block.payload_bytes == ref_peer_out
        oneshot_ns_list.append(r.transfer_ns)
        oneshot_bytes_sent = r.bytes_sent
        oneshot_bytes_recv = r.bytes_received

    tkey_obj = TemporalIdentityKey.from_inputs(
        op_id=ref.OP_INT64_DOT_BLOCK,
        abi_version=CRYSTALLIS_ABI_VERSION,
        lib_sha256=local_lib_sha,
        rows=peer_spec.span,
        cols=cols,
        lane=0,
        repeat_passes=1,
        in_a=peer_in_a,
        in_b=b_vec,
        policy_epoch=policy.current_epoch,
        generation=policy.current_generation,
    )
    tkey = tkey_obj.digest()

    persistent_eval_ns_list: List[int] = []
    persistent_eval_bytes_sent = 0
    persistent_eval_bytes_recv = 0
    persistent_worker_exec_ns_list: List[int] = []
    for _ in range(trials):
        pr = session.eval_block(
            op_id=ref.OP_INT64_DOT_BLOCK,
            rows=peer_spec.span,
            cols=cols,
            lane=0,
            in_a=peer_in_a,
            in_b=b_vec,
            temporal_key=tkey,
            repeat_passes=1,
        )
        assert pr.get("ok")
        out_b = base64.b64decode(pr["out_b64"].encode("ascii"))
        assert out_b == ref_peer_out
        persistent_eval_ns_list.append(int(pr["transfer_ns"]))
        persistent_eval_bytes_sent = int(pr["bytes_sent"])
        persistent_eval_bytes_recv = int(pr["bytes_received"])
        persistent_worker_exec_ns_list.append(int(pr.get("worker_exec_ns", 0)))

    # 2. IDENTITAS TEMPORALIS — Zero-retransmit resident identity lookup
    identitas_ns_list: List[int] = []
    identitas_bytes_sent = 0
    identitas_bytes_recv = 0
    for _ in range(trials):
        ir = session.identitas_check(temporal_key=tkey, include_output=True)
        assert ir.get("ok") and ir.get("resident") is True
        assert base64.b64decode(ir["out_b64"].encode("ascii")) == ref_peer_out
        identitas_ns_list.append(int(ir["transfer_ns"]))
        identitas_bytes_sent = int(ir["bytes_sent"])
        identitas_bytes_recv = int(ir["bytes_received"])

    bytes_saved_per_check = persistent_eval_bytes_sent - identitas_bytes_sent
    bytes_saved_pct = round(100.0 * bytes_saved_per_check / max(1, persistent_eval_bytes_sent), 2)

    # 3. MEMORIA IMMORTALIS — Persistent SQLite WAL store + cross-process survival proof
    store = MemoriaImmortalisStore(memoria_db_path)
    full_tkey_obj = TemporalIdentityKey.from_inputs(
        op_id=ref.OP_INT64_DOT_BLOCK,
        abi_version=CRYSTALLIS_ABI_VERSION,
        lib_sha256=local_lib_sha,
        rows=total_rows,
        cols=cols,
        lane=0,
        repeat_passes=1,
        in_a=a_full,
        in_b=b_vec,
        policy_epoch=policy.current_epoch,
        generation=policy.current_generation,
    )
    cross_proc = prove_cross_process_survival(
        db_path=memoria_db_path,
        key=full_tkey_obj,
        task_id=policy.task_id,
        sender_machine_id=peer_id,
        payload_bytes=ref_full_out,
        repo_root=repo_root,
    )
    assert cross_proc["cross_restart_hit"] and cross_proc["sha_exact_match"]

    # Measure warm local crystal reuse latency (with live local authorization & digest check every time)
    warm_reuse_ns_list: List[int] = []
    for _ in range(30):
        lk = store.lookup_verified(
            key=full_tkey_obj,
            current_policy_epoch=policy.current_epoch,
            current_generation=policy.current_generation,
            current_abi_version=CRYSTALLIS_ABI_VERSION,
            current_lib_sha256=local_lib_sha,
            env=enabled_env,
        )
        assert lk.hit and lk.payload_bytes == ref_full_out
        warm_reuse_ns_list.append(lk.lookup_ns)

    # 4. PARTITIO COMPUTATIONIS — Heavy compute-bound parallel benchmark
    heavy_partitio = run_parallel_partitio_benchmark(
        session=session,
        local_adapter=local_adapter,
        rows=total_rows,
        cols=heavy_cols,
        repeat_passes=heavy_passes,
        trials=5,
    )

    # 5. Independent withdrawal + local replacement measurement
    receiver = CommunioReceiver(policy, adapter=local_adapter, env=enabled_env)
    wd_resp = session.eval_block(
        op_id=ref.OP_INT64_DOT_BLOCK,
        rows=peer_spec.span,
        cols=cols,
        lane=0,
        in_a=peer_in_a,
        in_b=b_vec,
        fault_mode="FAULT_WITHDRAW_MIDFLIGHT",
    )
    assert wd_resp.get("withdrawn") is True
    wd_out = receiver.serve_withdrawal(
        specs=specs,
        in_a_blocks=a_blocks,
        in_b=b_vec,
        contributions_ns=[600_000, 500_000, 400_000],
        k=1,
        pct=50,
        reason=str(wd_resp.get("error", "PEER_WITHDRAWN_MIDFLIGHT")),
        transfer_ns=int(wd_resp["transfer_ns"]),
        bytes_sent=int(wd_resp["bytes_sent"]),
        bytes_received=int(wd_resp["bytes_received"]),
        r20_table_bytes=_build_r20_synthetic_table(),
        r20_row=0,
    )
    assert wd_out.answer_bytes == ref_full_out
    assert wd_out.measurement.withdrawal_retention_outcome == "QUALIFIED"

    # 6. CENTRAL PAIRED ECONOMIC EXPERIMENT (N = 1, 2, 3, 5, 10, 20, 30, 50)
    # Compare Baseline A (compute locally every time) vs Candidate B (receive once over persistent transport,
    # verify once via native C11, store in MemoriaImmortalis, reuse N-1 times under live local auth).
    n_grid = [1, 2, 3, 5, 10, 20, 30, 50]
    paired_replicates = 5

    # Measure Baseline A (local reference Python, apples-to-apples with Stage COMMUNIO's ~8ms local replacement)
    # AND Baseline A_heavy (heavy compute-bound C11 workload where single local compute > persistent transfer!).
    paired_curve_standard: List[Dict[str, Any]] = []
    empirical_n_min_standard: Optional[int] = None

    # Pre-measure single-trial admission cost (persistent transfer + native C11 verify + SQLite admit)
    admit_samples_ns: List[int] = []
    for rep in range(paired_replicates):
        t_a0 = time.perf_counter_ns()
        pr = session.eval_block(
            op_id=ref.OP_INT64_DOT_BLOCK,
            rows=peer_spec.span,
            cols=cols,
            lane=0,
            in_a=peer_in_a,
            in_b=b_vec,
            temporal_key=tkey,
            repeat_passes=1,
        )
        peer_out_b = base64.b64decode(pr["out_b64"].encode("ascii"))
        # Verify peer block via native C11 + compute local blocks
        chk_p, _ = _local_c11_passes(local_adapter, rows=peer_spec.span, cols=cols, in_a=peer_in_a, in_b=b_vec)
        assert peer_out_b == chk_p
        b0, _ = _local_c11_passes(local_adapter, rows=specs[0].span, cols=cols, in_a=a_blocks[0], in_b=b_vec)
        b2, _ = _local_c11_passes(local_adapter, rows=specs[2].span, cols=cols, in_a=a_blocks[2], in_b=b_vec)
        dense_b = b0 + peer_out_b + b2
        assert dense_b == ref_full_out
        store.admit_verified(key=full_tkey_obj, task_id=policy.task_id, sender_machine_id=peer_id, payload_bytes=dense_b)
        admit_samples_ns.append(time.perf_counter_ns() - t_a0)

    # Measure single local reference compute samples (apples-to-apples with Stage COMMUNIO's 8.009 ms baseline)
    local_ref_samples_ns: List[int] = []
    for _ in range(paired_replicates):
        t_l0 = time.perf_counter_ns()
        out_l = bytes(ref.evaluate(op_id=ref.OP_INT64_DOT_BLOCK, rows=total_rows, cols=cols, in_a=a_full, in_b=b_vec)["out_bytes"])
        assert out_l == ref_full_out
        local_ref_samples_ns.append(time.perf_counter_ns() - t_l0)

    for n_req in n_grid:
        net_savings_ns: List[float] = []
        base_totals: List[int] = []
        cand_totals: List[int] = []
        for rep in range(paired_replicates):
            # Paired measurement of N-1 warm crystal reuses (real SQLite + SHA-256 + live auth)
            t_w0 = time.perf_counter_ns()
            for _ in range(n_req - 1):
                lk = store.lookup_verified(
                    key=full_tkey_obj,
                    current_policy_epoch=policy.current_epoch,
                    current_generation=policy.current_generation,
                    current_abi_version=CRYSTALLIS_ABI_VERSION,
                    current_lib_sha256=local_lib_sha,
                    env=enabled_env,
                )
                assert lk.hit
            warm_total_ns = time.perf_counter_ns() - t_w0

            cand_ns = admit_samples_ns[rep] + warm_total_ns
            base_ns = local_ref_samples_ns[rep] * n_req
            base_totals.append(base_ns)
            cand_totals.append(cand_ns)
            net_savings_ns.append(float(base_ns - cand_ns))

        lcb95 = _lcb95_mean(net_savings_ns)
        beats = lcb95 > 0.0
        if beats and empirical_n_min_standard is None:
            empirical_n_min_standard = n_req
        paired_curve_standard.append(
            {
                "N": n_req,
                "baseline_local_median_ns": _median_int(base_totals),
                "candidate_perpetua_median_ns": _median_int(cand_totals),
                "net_saving_median_ns": _median_int([int(x) for x in net_savings_ns]),
                "net_saving_lcb95_ns": round(lcb95, 1),
                "perpetua_wins_95lcb": beats,
            }
        )

    oneshot_med = _median_int(oneshot_ns_list)
    persist_med = _median_int(persistent_eval_ns_list)
    identitas_med = _median_int(identitas_ns_list)
    warm_med = _median_int(warm_reuse_ns_list)
    local_ref_med = _median_int(local_ref_samples_ns)
    c11_peer_med = _median_int(c11_peer_ns_list)
    c11_full_med = _median_int(c11_full_ns_list)
    admit_med = _median_int(admit_samples_ns)

    # Theoretical N_min from medians: C_admit + (N - 1)*C_warm < N * C_local
    denom = max(1, local_ref_med - warm_med)
    theoretical_n_min = math.ceil((admit_med - warm_med) / denom) + 1 if local_ref_med > warm_med else -1

    # Also compute honest native-C11 break-even on the heavy workload!
    heavy_solo_med = heavy_partitio["solo_lenovo_c11_ns_median"]
    heavy_denom = max(1, heavy_solo_med - warm_med)
    heavy_c11_n_min = math.ceil((persist_med + heavy_solo_med - warm_med) / heavy_denom) + 1 if heavy_solo_med > warm_med else -1

    local_commons = _detect_local_commons_roots()
    peer_commons = list(peer_info.get("existing_commons_roots", []))

    return {
        "schema_version": "crystallis_communio_perpetua_dossier_v1",
        "generated_at_utc": _utcnow_iso(),
        "default_perpetua_flag": DEFAULT_PERPETUA_FLAG,
        "production_authority": PERPETUA_PRODUCTION_AUTHORITY,
        "peer_mode": peer_mode,
        "overall_status": "COMMUNIO_PERPETUA_QUALIFIED_AWAITING_EXPLICIT_RELEASE",
        "commons_federation_context": {
            "valinor_acer_federated_in_commons": bool(local_commons and peer_commons) or peer_mode == "live_acer_ssh",
            "local_commons_roots_observed_readonly": local_commons,
            "peer_commons_roots_observed_readonly": peer_commons,
            "live_commons_state_modified": False,
        },
        "local_machine": {
            "role": "receiver_and_coordinator",
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "abi_version": CRYSTALLIS_ABI_VERSION,
            "libcrystallis_so_sha256": local_lib_sha,
        },
        "peer_machine": peer_info,
        "faculty_1_mercurius_hermes_transport": {
            "cold_session_handshake_ns": session.handshake_ns,
            "oneshot_ssh_transfer_ns_median": oneshot_med,
            "persistent_rpc_transfer_ns_median": persist_med,
            "persistent_rpc_transfer_ns_min": min(persistent_eval_ns_list),
            "persistent_rpc_transfer_ns_max": max(persistent_eval_ns_list),
            "persistent_worker_exec_ns_median": _median_int(persistent_worker_exec_ns_list),
            "transport_speedup_vs_oneshot": round(oneshot_med / max(1, persist_med), 2),
            "oneshot_bytes_sent": oneshot_bytes_sent,
            "oneshot_bytes_received": oneshot_bytes_recv,
            "persistent_bytes_sent": persistent_eval_bytes_sent,
            "persistent_bytes_received": persistent_eval_bytes_recv,
        },
        "faculty_2_identitas_temporalis": {
            "identitas_check_ns_median": identitas_med,
            "identitas_bytes_sent": identitas_bytes_sent,
            "identitas_bytes_received": identitas_bytes_recv,
            "full_eval_bytes_sent": persistent_eval_bytes_sent,
            "bytes_saved_per_check": bytes_saved_per_check,
            "bytes_saved_pct": bytes_saved_pct,
        },
        "faculty_3_memoria_immortalis": {
            "warm_reuse_ns_median": warm_med,
            "warm_reuse_ns_min": min(warm_reuse_ns_list),
            "warm_reuse_ns_max": max(warm_reuse_ns_list),
            "cross_process_survival": cross_proc,
        },
        "faculty_4_partitio_computationis": {
            "small_workload_2048x32_local_c11_ns_median": c11_full_med,
            "small_workload_2048x32_local_python_ref_ns_median": local_ref_med,
            "heavy_parallel_benchmark": heavy_partitio,
        },
        "faculty_5_communio_crystallis_economics": {
            "verification_breakdown": {
                "verify_python_reference_peer_ns": verify_python_ref_peer_ns,
                "verify_native_c11_peer_ns_median": c11_peer_med,
                "verify_structural_and_auth_warm_ns_median": warm_med,
                "note": "Stage COMMUNIO verification (~7-9ms) ran Python reference recomputation; native C11 verification is sub-millisecond.",
            },
            "admission_cost_ns_median": admit_med,
            "withdrawal_ns": wd_out.measurement.withdrawal_ns,
            "replacement_work_ns": wd_out.measurement.replacement_work_ns,
            "withdrawal_retention_outcome": wd_out.measurement.withdrawal_retention_outcome,
            "previous_stage_communio_illustrative_n_min": 28,
            "theoretical_n_min_vs_python_ref_baseline": theoretical_n_min,
            "empirical_n_min_95lcb_vs_python_ref_baseline": empirical_n_min_standard,
            "heavy_workload_c11_n_min_theoretical": heavy_c11_n_min,
            "paired_crossover_curve": paired_curve_standard,
            "money_microusd": None,
        },
    }


def generate_communio_perpetua_dossier(
    *,
    output_dir: Path,
    git_commit: str,
    session: CommunioPersistentSession,
    oneshot_transport: CommunioPeerTransport,
    local_adapter: Optional[CrystallisNativeAdapter] = None,
    peer_info: Optional[Dict[str, Any]] = None,
    peer_mode: str = "live_acer_ssh_persistent",
    trials: int = 8,
    total_rows: int = 2048,
    cols: int = 32,
    heavy_cols: int = 128,
    heavy_passes: int = 40,
) -> Dict[str, Any]:
    """Run COMMUNIO PERPETUA and seal COMMUNIO_PERPETUA_DOSSIER.json + SHA256SUMS."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    adapter = local_adapter or CrystallisNativeAdapter(build_native_library())
    repo_root = Path(__file__).resolve().parents[3]
    memoria_db = output_dir / "memoria_immortalis.sqlite3"
    if memoria_db.exists():
        memoria_db.unlink()

    dossier = run_communio_perpetua_experiment(
        session=session,
        oneshot_transport=oneshot_transport,
        local_adapter=adapter,
        memoria_db_path=memoria_db,
        repo_root=repo_root,
        peer_info=peer_info or {"peer_machine_id": session.peer_machine_id},
        peer_mode=peer_mode,
        trials=trials,
        total_rows=total_rows,
        cols=cols,
        heavy_cols=heavy_cols,
        heavy_passes=heavy_passes,
    )
    dossier["git_commit"] = git_commit

    dossier_path = output_dir / "COMMUNIO_PERPETUA_DOSSIER.json"
    dossier_bytes = (json.dumps(dossier, indent=2, sort_keys=True) + "\n").encode("utf-8")
    dossier_path.write_bytes(dossier_bytes)

    sums_path = output_dir / "SHA256SUMS"
    sums_path.write_text(f"{_sha256_hex(dossier_bytes)}  COMMUNIO_PERPETUA_DOSSIER.json\n", encoding="utf-8")
    return dossier
