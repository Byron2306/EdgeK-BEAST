#!/usr/bin/env python3
"""Offline clang -target bpf compile & ELF relocation test for BEAST X7 FOEDUS/quorum egress LSM (Wave 3)."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestBeastX7FoedusEgressGate(unittest.TestCase):
    def test_clang_bpf_compile_and_relocations(self) -> None:
        bpftool = shutil.which("bpftool") or "/usr/sbin/bpftool"
        objdump = shutil.which("llvm-objdump-19") or shutil.which("llvm-objdump")
        self.assertIsNotNone(objdump)
        with tempfile.TemporaryDirectory() as td:
            vmlinux_h = Path(td) / "vmlinux.h"
            with vmlinux_h.open("w", encoding="utf-8") as fh:
                subprocess.run([bpftool, "btf", "dump", "file", "/sys/kernel/btf/vmlinux", "format", "c"], stdout=fh, check=True)
            out_o = Path(td) / "beast_x7_model_egress_lsm.bpf.o"
            proc = subprocess.run(
                [
                    "clang", "-O2", "-g", "-target", "bpf", "-D__TARGET_ARCH_x86",
                    "-Wall", "-Werror", f"-I{td}",
                    "-c", str(REPO_ROOT / "bpf" / "beast_x7_model_egress_lsm.bpf.c"), "-o", str(out_o),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"clang failed:\n{proc.stderr}")
            dis = subprocess.run(
                [objdump, "-d", "-r", "--no-show-raw-insn", "--section=lsm/socket_connect", str(out_o)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            for req in (
                "foedus_task_identity_map",
                "arda_quorum_state_map",
                "arda_active_generation_map",
                "arda_policy_state_map",
                "arda_lockdown_map",
                "beast_x7_mode",
            ):
                self.assertIn(req, dis, f"missing relocation for {req}")


if __name__ == "__main__":
    unittest.main()
