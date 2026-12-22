"""Isolated COMMUNIO receiver worker executed on participating machines.

Zero third-party dependencies (Python 3 stdlib + ctypes only) so the exact same
worker runs identically on Lenovo/Valinor (AMD) and Acer (Intel) inside a
disposable sandbox with strict memory/CPU limits and zero access to host BEAST
or live Commons federation state.

Supports two modes:
- One-shot mode (default): reads one length-prefixed request frame, executes, exits.
- Persistent keep-alive mode (--persistent): loads libcrystallis.so ONCE, maintains
  a bounded resident TemporalIdentity cache, and serves back-to-back length-prefixed
  frames (PING, IDENTITAS_CHECK, EVAL_BLOCK, EVICT_RESIDENT, SHUTDOWN) with zero
  SSH/Python/dlopen startup per request.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import resource
import signal
import socket
import struct
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional

CRYSTALLIS_ABI_VERSION = 1
CRYSTALLIS_OK = 0
OP_BYTE_LANE_PROJECT = 1
OP_INT64_DOT_BLOCK = 3
ALLOWLISTED_OPS = {OP_BYTE_LANE_PROJECT, OP_INT64_DOT_BLOCK}

DEFAULT_MAX_PAYLOAD_BYTES = 16 * 1024 * 1024
MAX_RESIDENT_ENTRIES = 64


class _EvalIn(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("struct_size", ctypes.c_uint32),
        ("op_id", ctypes.c_uint32),
        ("sub_op", ctypes.c_uint32),
        ("rows", ctypes.c_uint64),
        ("cols", ctypes.c_uint64),
        ("lane", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 7),
        ("in_a", ctypes.c_void_p),
        ("in_b", ctypes.c_void_p),
        ("present_a", ctypes.c_void_p),
        ("present_b", ctypes.c_void_p),
        ("in_a_bytes", ctypes.c_uint64),
        ("in_b_bytes", ctypes.c_uint64),
    ]


class _EvalOut(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("struct_size", ctypes.c_uint32),
        ("out_bytes_written", ctypes.c_uint64),
        ("missing_count", ctypes.c_uint64),
        ("out_buf", ctypes.c_void_p),
        ("out_buf_cap", ctypes.c_uint64),
    ]


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _apply_sandbox_limits(memory_limit_bytes: int, cpu_limit_s: int) -> None:
    if cpu_limit_s > 0:
        try:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit_s, cpu_limit_s))
        except (ValueError, OSError):
            pass
    if memory_limit_bytes > 0:
        try:
            _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
            target = memory_limit_bytes
            if hard != resource.RLIM_INFINITY and target > hard:
                target = hard
            resource.setrlimit(resource.RLIMIT_AS, (target, hard))
        except (ValueError, OSError):
            pass


def _read_exact(stream: Any, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError(f"unexpected EOF: wanted {n} bytes, got {len(buf)}")
        buf.extend(chunk)
    return bytes(buf)


def _write_frame(stream: Any, payload: Dict[str, Any]) -> None:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    stream.write(struct.pack("<I", len(raw)))
    stream.write(raw)
    stream.flush()


class _LoadedNative:
    def __init__(self, lib_path: Path) -> None:
        self.lib_path = lib_path.resolve()
        self.lib_sha256 = _file_sha256(self.lib_path)
        self.lib = ctypes.CDLL(str(self.lib_path))
        self.lib.crystallis_abi_version.restype = ctypes.c_uint32
        self.abi_version = int(self.lib.crystallis_abi_version())
        self.lib.crystallis_evaluate.argtypes = [ctypes.POINTER(_EvalIn), ctypes.POINTER(_EvalOut)]
        self.lib.crystallis_evaluate.restype = ctypes.c_int32

    def evaluate(
        self,
        *,
        op_id: int,
        rows: int,
        cols: int,
        lane: int,
        in_a: bytes,
        in_b: bytes,
        repeat_passes: int = 1,
    ) -> tuple[int, bytes, int]:
        if self.abi_version != CRYSTALLIS_ABI_VERSION:
            return -2, b"", 0
        if op_id == OP_BYTE_LANE_PROJECT:
            out_cap = rows
        elif op_id == OP_INT64_DOT_BLOCK:
            out_cap = rows * 8
        else:
            return -10, b"", 0

        buf_a = ctypes.create_string_buffer(in_a, len(in_a)) if in_a else None
        buf_b = ctypes.create_string_buffer(in_b, len(in_b)) if in_b else None
        out_buf = ctypes.create_string_buffer(max(1, out_cap))

        ev_in = _EvalIn(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=ctypes.sizeof(_EvalIn),
            op_id=op_id,
            sub_op=0,
            rows=rows,
            cols=cols,
            lane=lane,
            in_a=ctypes.addressof(buf_a) if buf_a is not None else 0,
            in_b=ctypes.addressof(buf_b) if buf_b is not None else 0,
            present_a=0,
            present_b=0,
            in_a_bytes=len(in_a),
            in_b_bytes=len(in_b),
        )
        ev_out = _EvalOut(
            abi_version=CRYSTALLIS_ABI_VERSION,
            struct_size=ctypes.sizeof(_EvalOut),
            out_bytes_written=0,
            missing_count=0,
            out_buf=ctypes.addressof(out_buf),
            out_buf_cap=out_cap,
        )

        passes = max(1, int(repeat_passes))
        rc = CRYSTALLIS_OK
        for _ in range(passes):
            rc = int(self.lib.crystallis_evaluate(ctypes.byref(ev_in), ctypes.byref(ev_out)))
            if rc != CRYSTALLIS_OK:
                return rc, b"", 0

        out_bytes = out_buf.raw[: int(ev_out.out_bytes_written)]
        return rc, out_bytes, int(ev_out.missing_count)


def _handle_eval_request(
    req: Dict[str, Any],
    *,
    loaded: Optional[_LoadedNative],
    resident_outputs: Optional[Dict[str, bytes]] = None,
) -> Dict[str, Any]:
    max_payload_bytes = int(req.get("max_payload_bytes", DEFAULT_MAX_PAYLOAD_BYTES))
    fault_mode = str(req.get("fault_mode", "FAULT_NONE"))
    hostname = socket.gethostname()

    if fault_mode == "FAULT_CRASH_SIGKILL":
        os.kill(os.getpid(), signal.SIGKILL)
    if fault_mode == "FAULT_TIMEOUT_SLEEP":
        time.sleep(float(req.get("fault_sleep_s", 5.0)))
    if fault_mode == "FAULT_WITHDRAW_MIDFLIGHT":
        return {
            "ok": False,
            "withdrawn": True,
            "error": "PEER_WITHDRAWN_MIDFLIGHT",
            "worker_hostname": hostname,
        }

    op_id = int(req.get("op_id", 0))
    if fault_mode == "FAULT_DISALLOWED_OP":
        op_id = 999
    if op_id not in ALLOWLISTED_OPS:
        return {
            "ok": False,
            "error": "OP_NOT_ALLOWLISTED",
            "op_id": op_id,
            "worker_hostname": hostname,
        }

    in_a = base64.b64decode(req["in_a_b64"].encode("ascii"))
    in_b = base64.b64decode(req.get("in_b_b64", "").encode("ascii")) if req.get("in_b_b64") else b""
    if len(in_a) > max_payload_bytes or len(in_b) > max_payload_bytes:
        return {
            "ok": False,
            "error": "PAYLOAD_EXCEEDS_LIMIT",
            "worker_hostname": hostname,
        }

    if loaded is None:
        lib_path = Path(req["lib_path"]).resolve()
        if not lib_path.exists():
            return {
                "ok": False,
                "error": f"NATIVE_LIB_NOT_FOUND:{lib_path}",
                "worker_hostname": hostname,
            }
        loaded = _LoadedNative(lib_path)

    rows = int(req["rows"])
    cols = int(req.get("cols", 1))
    lane = int(req.get("lane", 0))
    repeat_passes = int(req.get("repeat_passes", 1))

    t0 = time.perf_counter_ns()
    rc, out_bytes, missing_count = loaded.evaluate(
        op_id=op_id,
        rows=rows,
        cols=cols,
        lane=lane,
        in_a=in_a,
        in_b=in_b,
        repeat_passes=repeat_passes,
    )
    exec_ns = time.perf_counter_ns() - t0

    abi_version = loaded.abi_version
    if rc != CRYSTALLIS_OK:
        return {
            "ok": False,
            "error": f"NATIVE_EVAL_ERROR:{rc}",
            "native_rc": rc,
            "abi_version": abi_version,
            "native_lib_sha256": loaded.lib_sha256,
            "worker_hostname": hostname,
        }

    if fault_mode == "FAULT_TAMPER_PAYLOAD" and len(out_bytes) > 0:
        mut = bytearray(out_bytes)
        mut[0] ^= 0x01
        out_bytes = bytes(mut)
    if fault_mode == "FAULT_BAD_ABI":
        abi_version = 99
    if fault_mode == "FAULT_OVERSIZED_RESPONSE":
        out_bytes = b"\x00" * (max_payload_bytes + 64)

    temporal_key = str(req.get("temporal_key", ""))
    if resident_outputs is not None and temporal_key and fault_mode == "FAULT_NONE":
        if len(resident_outputs) >= MAX_RESIDENT_ENTRIES:
            resident_outputs.pop(next(iter(resident_outputs)))
        resident_outputs[temporal_key] = out_bytes

    return {
        "ok": True,
        "withdrawn": False,
        "native_rc": rc,
        "abi_version": abi_version,
        "native_lib_sha256": loaded.lib_sha256,
        "worker_hostname": hostname,
        "worker_exec_ns": exec_ns,
        "missing_count": missing_count,
        "out_b64": base64.b64encode(out_bytes).decode("ascii"),
        "out_bytes_len": len(out_bytes),
        "resident_cached": bool(temporal_key and fault_mode == "FAULT_NONE"),
    }


def _run_persistent(lib_path_arg: str, memory_limit_bytes: int, cpu_limit_s: int) -> int:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    hostname = socket.gethostname()

    lib_path = Path(lib_path_arg).resolve()
    if not lib_path.exists():
        _write_frame(stdout, {"ok": False, "error": f"NATIVE_LIB_NOT_FOUND:{lib_path}"})
        return 1

    _apply_sandbox_limits(memory_limit_bytes, cpu_limit_s)
    loaded = _LoadedNative(lib_path)
    resident_outputs: Dict[str, bytes] = {}

    with tempfile.TemporaryDirectory(prefix="crystallis_comm_persist_") as tmpdir:
        os.chdir(tmpdir)
        while True:
            try:
                len_hdr = _read_exact(stdin, 4)
            except EOFError:
                return 0
            (frame_len,) = struct.unpack("<I", len_hdr)
            if frame_len == 0 or frame_len > 32 * 1024 * 1024:
                _write_frame(stdout, {"ok": False, "error": "INVALID_FRAME_LENGTH"})
                return 0

            req = json.loads(_read_exact(stdin, frame_len).decode("utf-8"))
            cmd = str(req.get("cmd", "EVAL_BLOCK"))

            if cmd == "SHUTDOWN":
                _write_frame(stdout, {"ok": True, "cmd": "SHUTDOWN", "worker_hostname": hostname})
                return 0

            if cmd == "PING":
                _write_frame(
                    stdout,
                    {
                        "ok": True,
                        "cmd": "PING",
                        "abi_version": loaded.abi_version,
                        "native_lib_sha256": loaded.lib_sha256,
                        "worker_hostname": hostname,
                        "resident_count": len(resident_outputs),
                    },
                )
                continue

            if cmd == "IDENTITAS_CHECK":
                tkey = str(req.get("temporal_key", ""))
                include_output = bool(req.get("include_output", True))
                if tkey in resident_outputs:
                    out_bytes = resident_outputs[tkey]
                    resp: Dict[str, Any] = {
                        "ok": True,
                        "cmd": "IDENTITAS_CHECK",
                        "resident": True,
                        "abi_version": loaded.abi_version,
                        "native_lib_sha256": loaded.lib_sha256,
                        "worker_hostname": hostname,
                        "out_bytes_len": len(out_bytes),
                        "out_sha256": hashlib.sha256(out_bytes).hexdigest(),
                    }
                    if include_output:
                        resp["out_b64"] = base64.b64encode(out_bytes).decode("ascii")
                    _write_frame(stdout, resp)
                else:
                    _write_frame(
                        stdout,
                        {
                            "ok": True,
                            "cmd": "IDENTITAS_CHECK",
                            "resident": False,
                            "abi_version": loaded.abi_version,
                            "native_lib_sha256": loaded.lib_sha256,
                            "worker_hostname": hostname,
                        },
                    )
                continue

            if cmd == "EVICT_RESIDENT":
                tkey = str(req.get("temporal_key", ""))
                if tkey:
                    resident_outputs.pop(tkey, None)
                else:
                    resident_outputs.clear()
                _write_frame(
                    stdout,
                    {"ok": True, "cmd": "EVICT_RESIDENT", "resident_count": len(resident_outputs)},
                )
                continue

            if cmd == "EVAL_BLOCK":
                resp = _handle_eval_request(req, loaded=loaded, resident_outputs=resident_outputs)
                resp["cmd"] = "EVAL_BLOCK"
                _write_frame(stdout, resp)
                continue

            _write_frame(stdout, {"ok": False, "error": f"UNKNOWN_CMD:{cmd}"})


def main() -> int:
    if "--persistent" in sys.argv:
        lib_arg = "libcrystallis.so"
        mem_limit = 512 * 1024 * 1024
        cpu_limit = 120
        args = sys.argv[1:]
        for idx, tok in enumerate(args):
            if tok == "--lib" and idx + 1 < len(args):
                lib_arg = args[idx + 1]
            elif tok == "--mem-bytes" and idx + 1 < len(args):
                mem_limit = int(args[idx + 1])
            elif tok == "--cpu-s" and idx + 1 < len(args):
                cpu_limit = int(args[idx + 1])
        return _run_persistent(lib_arg, mem_limit, cpu_limit)

    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    try:
        len_hdr = _read_exact(stdin, 4)
    except EOFError:
        return 2
    (frame_len,) = struct.unpack("<I", len_hdr)
    if frame_len == 0 or frame_len > 32 * 1024 * 1024:
        _write_frame(stdout, {"ok": False, "error": "INVALID_FRAME_LENGTH"})
        return 0

    req = json.loads(_read_exact(stdin, frame_len).decode("utf-8"))
    memory_limit_bytes = int(req.get("memory_limit_bytes", 512 * 1024 * 1024))
    cpu_limit_s = int(req.get("cpu_limit_s", 10))
    _apply_sandbox_limits(memory_limit_bytes, cpu_limit_s)

    if "lib_path" in req:
        req["lib_path"] = str(Path(req["lib_path"]).resolve())
    with tempfile.TemporaryDirectory(prefix="crystallis_comm_sandbox_") as tmpdir:
        os.chdir(tmpdir)
        resp = _handle_eval_request(req, loaded=None, resident_outputs=None)
    _write_frame(stdout, resp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
