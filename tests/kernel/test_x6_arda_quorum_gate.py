#!/usr/bin/env python3
"""Offline ABI parity, compile, ELF relocation, and fail-open unit tests for BEAST X6 ARDA Quorum Gate (Wave 2)."""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
QUORUM_STATE_STRUCT = struct.Struct("<5Q4I")
QUORUM_EXPECT_STRUCT = struct.Struct("<3Q2I")


def _evaluate_x6_quorum_gate(
    *,
    qstate: dict | None,
    qexp: dict | None,
    now_boot_ns: int,
    flow_generation: int,
) -> tuple[str, str]:
    """Reference model matching bpf/beast_x6_admitted_fastpath.bpf.c quorum gate semantics."""
    if qstate is None or qexp is None or qstate.get("abi_version") != 1:
        return ("XDP_PASS", "ST_QUORUM_MISSING")
    min_app = qexp.get("min_approvals_count") or 2
    if qstate.get("quorum_ok") != 1 or qstate.get("approvals_count", 0) < min_app:
        return ("XDP_PASS", "ST_QUORUM_CONTESTED")
    max_age_s = qstate.get("max_vote_age_s") or 300
    if qexp.get("max_vote_age_s") and qexp["max_vote_age_s"] < max_age_s:
        max_age_s = qexp["max_vote_age_s"]
    if now_boot_ns >= qstate["expires_boottime_ns"] or now_boot_ns < qstate["updated_boottime_ns"]:
        return ("XDP_PASS", "ST_QUORUM_STALE")
    if (now_boot_ns - qstate["updated_boottime_ns"]) > max_age_s * 1_000_000_000:
        return ("XDP_PASS", "ST_QUORUM_STALE")
    if (qexp["expected_boot_id_lo"] or qexp["expected_boot_id_hi"]) and (
        qstate["boot_id_lo"] != qexp["expected_boot_id_lo"]
        or qstate["boot_id_hi"] != qexp["expected_boot_id_hi"]
    ):
        return ("XDP_PASS", "ST_QUORUM_BOOT_MISMATCH")
    if qstate["active_generation"] == 0 or (
        qexp["expected_active_generation"] != 0
        and qstate["active_generation"] != qexp["expected_active_generation"]
    ):
        return ("XDP_PASS", "ST_QUORUM_GEN_MISMATCH")
    if flow_generation != qstate["active_generation"]:
        return ("XDP_PASS", "ST_QUORUM_GEN_MISMATCH")
    return ("XDP_REDIRECT", "ST_QUORUM_ADMITTED_FASTPATH")


class TestBeastX6ArdaQuorumGate(unittest.TestCase):
    def test_abi_parity_56_bytes_and_no_xdp_drop(self) -> None:
        abi_h = (REPO_ROOT / "bpf" / "arda_quorum_state_abi.h").read_text(encoding="utf-8")
        x6_c = (REPO_ROOT / "bpf" / "beast_x6_admitted_fastpath.bpf.c").read_text(encoding="utf-8")
        self.assertEqual(QUORUM_STATE_STRUCT.size, 56)
        self.assertEqual(QUORUM_EXPECT_STRUCT.size, 32)
        self.assertIn("_Static_assert(sizeof(struct arda_quorum_state_v1) == 56", abi_h)
        self.assertIn("_Static_assert(sizeof(struct beast_x6_quorum_expect_v1) == 32", abi_h)
        # Strict fail-open invariant: X6 must NEVER return XDP_DROP
        self.assertNotIn("return XDP_DROP", x6_c)
        code_only = "\n".join(line for line in x6_c.splitlines() if not line.lstrip().startswith("//"))
        self.assertNotIn("XDP_DROP", code_only)
        self.assertNotIn("XDP_ABORTED", code_only)

    def test_clang_bpf_compile_and_elf_relocations(self) -> None:
        bpftool = shutil.which("bpftool") or "/usr/sbin/bpftool"
        objdump = shutil.which("llvm-objdump-19") or shutil.which("llvm-objdump")
        self.assertIsNotNone(objdump, "llvm-objdump required")
        with tempfile.TemporaryDirectory() as td:
            vmlinux_h = Path(td) / "vmlinux.h"
            with vmlinux_h.open("w", encoding="utf-8") as fh:
                subprocess.run([bpftool, "btf", "dump", "file", "/sys/kernel/btf/vmlinux", "format", "c"], stdout=fh, check=True)
            out_o = Path(td) / "beast_x6_admitted_fastpath.bpf.o"
            proc = subprocess.run(
                [
                    "clang", "-O2", "-g", "-target", "bpf", "-D__TARGET_ARCH_x86",
                    "-Wall", "-Werror", f"-I{td}", f"-I{REPO_ROOT / 'bpf'}",
                    "-c", str(REPO_ROOT / "bpf" / "beast_x6_admitted_fastpath.bpf.c"), "-o", str(out_o),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"clang failed:\n{proc.stderr}")
            dis = subprocess.run(
                [objdump, "-d", "-r", "--no-show-raw-insn", "--section=xdp", str(out_o)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            for req_map in (
                "arda_quorum_state_map",
                "beast_x6_quorum_expect",
                "arda_lockdown_map",
                "arda_policy_state_map",
                "arda_active_generation_map",
                "beast_admitted_flows",
            ):
                self.assertIn(req_map, dis, f"missing relocation for {req_map}")

    def test_fail_open_matrix(self) -> None:
        boot_lo, boot_hi = struct.unpack("<QQ", uuid.UUID("82ca22e1-f55d-47fd-9453-5b3adf60b1c6").bytes)
        other_lo, other_hi = struct.unpack("<QQ", uuid.UUID("11111111-2222-3333-4444-555555555555").bytes)
        qexp = {
            "expected_boot_id_lo": boot_lo,
            "expected_boot_id_hi": boot_hi,
            "expected_active_generation": 16,
            "min_approvals_count": 2,
            "max_vote_age_s": 300,
        }
        green = {
            "abi_version": 1,
            "quorum_ok": 1,
            "approvals_count": 2,
            "updated_boottime_ns": 10_000_000_000,
            "expires_boottime_ns": 310_000_000_000,
            "active_generation": 16,
            "boot_id_lo": boot_lo,
            "boot_id_hi": boot_hi,
            "max_vote_age_s": 300,
        }
        self.assertEqual(_evaluate_x6_quorum_gate(qstate=green, qexp=qexp, now_boot_ns=20_000_000_000, flow_generation=16), ("XDP_REDIRECT", "ST_QUORUM_ADMITTED_FASTPATH"))
        self.assertEqual(_evaluate_x6_quorum_gate(qstate=None, qexp=qexp, now_boot_ns=20_000_000_000, flow_generation=16), ("XDP_PASS", "ST_QUORUM_MISSING"))
        self.assertEqual(_evaluate_x6_quorum_gate(qstate={**green, "quorum_ok": 0}, qexp=qexp, now_boot_ns=20_000_000_000, flow_generation=16), ("XDP_PASS", "ST_QUORUM_CONTESTED"))
        self.assertEqual(_evaluate_x6_quorum_gate(qstate={**green, "approvals_count": 1}, qexp=qexp, now_boot_ns=20_000_000_000, flow_generation=16), ("XDP_PASS", "ST_QUORUM_CONTESTED"))
        self.assertEqual(_evaluate_x6_quorum_gate(qstate=green, qexp=qexp, now_boot_ns=311_000_000_000, flow_generation=16), ("XDP_PASS", "ST_QUORUM_STALE"))
        self.assertEqual(_evaluate_x6_quorum_gate(qstate={**green, "boot_id_lo": other_lo, "boot_id_hi": other_hi}, qexp=qexp, now_boot_ns=20_000_000_000, flow_generation=16), ("XDP_PASS", "ST_QUORUM_BOOT_MISMATCH"))
        self.assertEqual(_evaluate_x6_quorum_gate(qstate={**green, "active_generation": 15}, qexp=qexp, now_boot_ns=20_000_000_000, flow_generation=16), ("XDP_PASS", "ST_QUORUM_GEN_MISMATCH"))
        self.assertEqual(_evaluate_x6_quorum_gate(qstate=green, qexp=qexp, now_boot_ns=20_000_000_000, flow_generation=15), ("XDP_PASS", "ST_QUORUM_GEN_MISMATCH"))


if __name__ == "__main__":
    unittest.main()
