#!/usr/bin/env python3
"""Offline tests for BEAST X7 IMPERIUM CONCORDIAE fail-closed quorum + boot_id hardening.

Compiles beast_x7_model_egress_lsm.bpf.c with clang -target bpf (never loads it),
checks real ELF code relocations for arda_boot_id_map and arda_quorum_state_map,
checks the fail-closed source contract, checks ABI layout/parity, and runs a
userspace reference model of the X7 quorum decision over adversarial vectors.
"""
from __future__ import annotations

import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
X7_SRC = REPO_ROOT / "bpf" / "beast_x7_model_egress_lsm.bpf.c"
ABI_HDR = REPO_ROOT / "bpf" / "arda_quorum_state_abi.h"
NS = 1_000_000_000


def _sections(readelf_out: str) -> dict[str, str]:
    blocks: dict[str, str] = {}
    cur = None
    for line in readelf_out.splitlines():
        m = re.match(r"^Relocation section '([^']+)'", line)
        if m:
            cur = m.group(1)
            blocks[cur] = ""
        elif cur is not None:
            blocks[cur] += line + "\n"
    return blocks


class OfflineBuild(unittest.TestCase):
    tmp: tempfile.TemporaryDirectory
    obj: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="x7-quorum-test-")
        td = Path(cls.tmp.name)
        bpftool = shutil.which("bpftool") or "/usr/sbin/bpftool"
        with (td / "vmlinux.h").open("w", encoding="utf-8") as fh:
            subprocess.run([bpftool, "btf", "dump", "file", "/sys/kernel/btf/vmlinux", "format", "c"], stdout=fh, check=True)
        cls.obj = td / "beast_x7_model_egress_lsm.bpf.o"
        cls.clang = subprocess.run(
            ["clang", "-O2", "-g", "-target", "bpf", "-D__TARGET_ARCH_x86", "-Wall", "-Werror",
             f"-I{td}", f"-I{REPO_ROOT / 'bpf'}", "-c", str(X7_SRC), "-o", str(cls.obj)],
            capture_output=True, text=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_offline_compile_zero_warnings(self) -> None:
        self.assertEqual(self.clang.returncode, 0, self.clang.stderr)
        self.assertEqual(self.clang.stderr.strip(), "", self.clang.stderr)
        self.assertTrue(self.obj.exists())

    def test_code_relocations_for_both_quorum_maps(self) -> None:
        out = subprocess.run(["readelf", "-r", str(self.obj)], capture_output=True, text=True, check=True).stdout
        sec = _sections(out).get(".rellsm/socket_connect", "")
        self.assertRegex(sec, r"R_BPF_64_64\s+\S+\s+arda_boot_id_map")
        self.assertRegex(sec, r"R_BPF_64_64\s+\S+\s+arda_quorum_state_map")

    def test_objdump_shows_both_map_references_in_hook(self) -> None:
        objdump = shutil.which("llvm-objdump-19") or shutil.which("llvm-objdump")
        self.assertIsNotNone(objdump)
        dis = subprocess.run([objdump, "-d", "-r", "--no-show-raw-insn", "--section=lsm/socket_connect", str(self.obj)],
                             capture_output=True, text=True, check=True).stdout
        self.assertIn("arda_boot_id_map", dis)
        self.assertIn("arda_quorum_state_map", dis)

    def test_map_definitions_match_imperium_concordiae(self) -> None:
        bpftool = shutil.which("bpftool") or "/usr/sbin/bpftool"
        dump = subprocess.run([bpftool, "btf", "dump", "file", str(self.obj)], capture_output=True, text=True)
        # bpftool may be unprivileged-readable for object files; fall back to readelf symbols if unavailable
        syms = subprocess.run(["readelf", "-s", str(self.obj)], capture_output=True, text=True, check=True).stdout
        self.assertIn("arda_boot_id_map", syms)
        self.assertIn("arda_quorum_state_map", syms)
        if dump.returncode == 0:
            self.assertRegex(dump.stdout, r"STRUCT 'arda_boot_id_v1' size=16")
            self.assertRegex(dump.stdout, r"STRUCT 'arda_quorum_state_v1' size=56")


class SourceContract(unittest.TestCase):
    def setUp(self) -> None:
        self.src = X7_SRC.read_text()
        self.hdr = ABI_HDR.read_text()

    def test_includes_shared_abi_header(self) -> None:
        self.assertIn('#include "arda_quorum_state_abi.h"', self.src)
        self.assertEqual(self.src.count("struct arda_quorum_state_v1 {"), 0)

    def test_boot_id_struct_in_shared_header(self) -> None:
        self.assertRegex(self.hdr, r"struct arda_boot_id_v1 \{\s*__u64 boot_id_lo;\s*__u64 boot_id_hi;\s*\};")
        self.assertIn('sizeof(struct arda_boot_id_v1) == 16', self.hdr)
        self.assertIn('sizeof(struct arda_quorum_state_v1) == 56', self.hdr)

    def test_old_fail_open_guard_removed(self) -> None:
        self.assertNotRegex(self.src, r"if \(qs && qs->abi_version == ARDA_QUORUM_ABI_VERSION\)")

    def test_fail_closed_checks_present(self) -> None:
        for pat in (
            r"!bid \|\| \(bid->boot_id_lo == 0 && bid->boot_id_hi == 0\)",
            r"if \(!qs\)",
            r"qs->abi_version != ARDA_QUORUM_ABI_VERSION",
            r"qs->quorum_ok != 1U",
            r"qs->approvals_count < ARDA_QUORUM_DEFAULT_MIN_DOMAINS",
            r"qs->active_generation == 0 \|\| qs->active_generation != \*gen",
            r"qs->boot_id_lo != bid->boot_id_lo \|\| qs->boot_id_hi != bid->boot_id_hi",
            r"qs->updated_boottime_ns == 0 \|\| qs->updated_boottime_ns > now_boot",
            r"now_boot >= qs->expires_boottime_ns",
            r"if \(qfail\)\s*return verdict\(ST_QUORUM_FAIL\);",
        ):
            self.assertRegex(self.src, pat)

    def test_scope_preserved(self) -> None:
        # Unmeasured cgroups and non-model destinations still return 0 before any quorum lookup.
        i_unmeasured = self.src.index("bump(ST_UNMEASURED); return 0;")
        i_not_model = self.src.index("if (!bpf_map_lookup_elem(&beast_model_egress_dst, &dst)) { bump(ST_NOT_MODEL); return 0; }")
        i_quorum = self.src.index("bpf_map_lookup_elem(&arda_boot_id_map, &zero)")
        self.assertLess(i_unmeasured, i_quorum)
        self.assertLess(i_not_model, i_quorum)
        # Mode semantics unchanged: -EPERM only when beast_x7_mode[0] == 1.
        self.assertIn("if (mode && *mode == 1) { bump(ST_DENIED); return -EPERM; }", self.src)


# ---- userspace reference model of the hardened X7 quorum decision ----

@dataclass(frozen=True)
class Q:
    updated: int
    expires: int
    gen: int
    lo: int
    hi: int
    abi: int = 1
    ok: int = 1
    approvals: int = 2
    max_age_s: int = 300

    def pack(self) -> bytes:
        return struct.pack("<QQQQQIIII", self.updated, self.expires, self.gen, self.lo, self.hi,
                           self.abi, self.ok, self.approvals, self.max_age_s)


def boot_pair(u: str) -> tuple[int, int]:
    return struct.unpack("<QQ", uuid.UUID(u).bytes)


def x7_quorum_fail(qs: bytes | None, bid: bytes | None, gen: int, now: int) -> bool:
    qfail = False
    b = struct.unpack("<QQ", bid) if bid is not None and len(bid) == 16 else None
    if b is None or (b[0] == 0 and b[1] == 0):
        qfail = True
    if qs is None or len(qs) != 56:
        return True
    upd, exp, qgen, lo, hi, abi, ok, appr, max_age = struct.unpack("<QQQQQIIII", qs)
    max_age = max_age or 300
    if abi != 1 or ok != 1 or appr < 2:
        qfail = True
    if qgen == 0 or qgen != gen:
        qfail = True
    if b is not None and (lo != b[0] or hi != b[1]):
        qfail = True
    if upd == 0 or upd > now:
        qfail = True
    if now >= exp:
        qfail = True
    elif now >= upd and (now - upd) > max_age * NS:
        qfail = True
    return qfail


class ReferenceModel(unittest.TestCase):
    BOOT = "91a90967-2e13-4de2-a505-3167495375d4"

    def setUp(self) -> None:
        self.lo, self.hi = boot_pair(self.BOOT)
        self.now = 1_000 * NS
        self.good = Q(updated=self.now - 10 * NS, expires=self.now + 290 * NS, gen=16, lo=self.lo, hi=self.hi)
        self.bid = struct.pack("<QQ", self.lo, self.hi)

    def fail(self, q: Q | None = None, bid: bytes | None = b"", gen: int = 16, now: int | None = None, raw: bytes | None = None) -> bool:
        qs = raw if raw is not None else (q or self.good).pack()
        b = self.bid if bid == b"" else bid
        return x7_quorum_fail(qs, b, gen, self.now if now is None else now)

    def test_fresh_admitted_passes(self) -> None:
        self.assertFalse(self.fail())

    def test_zeroed_quorum_slot_fails_closed(self) -> None:
        self.assertTrue(self.fail(raw=bytes(56)))

    def test_missing_quorum_fails_closed(self) -> None:
        self.assertTrue(x7_quorum_fail(None, self.bid, 16, self.now))

    def test_boot_id_map_missing_or_zero_fails_closed(self) -> None:
        self.assertTrue(self.fail(bid=None))
        self.assertTrue(self.fail(bid=bytes(16)))

    def test_boot_id_mismatch_fails_closed(self) -> None:
        self.assertTrue(self.fail(replace(self.good, lo=self.lo ^ 1)))
        self.assertTrue(self.fail(replace(self.good, hi=self.hi ^ 1)))

    def test_abi_quorum_approvals_fail_closed(self) -> None:
        self.assertTrue(self.fail(replace(self.good, abi=2)))
        self.assertTrue(self.fail(replace(self.good, ok=0)))
        self.assertTrue(self.fail(replace(self.good, approvals=1)))

    def test_generation_fail_closed(self) -> None:
        self.assertTrue(self.fail(replace(self.good, gen=15)))
        self.assertTrue(self.fail(replace(self.good, gen=0), gen=0))

    def test_expiry_boundary_fail_closed(self) -> None:
        self.assertFalse(self.fail(now=self.good.expires - 1))
        self.assertTrue(self.fail(now=self.good.expires))
        self.assertTrue(self.fail(now=self.good.expires + 1))

    def test_future_or_zero_updated_fail_closed(self) -> None:
        self.assertTrue(self.fail(replace(self.good, updated=self.now + 1)))
        self.assertTrue(self.fail(replace(self.good, updated=0)))

    def test_max_vote_age_fail_closed(self) -> None:
        old = replace(self.good, updated=self.now - 301 * NS, expires=self.now + 1000 * NS, max_age_s=300)
        self.assertTrue(self.fail(old))

    def test_boot_id_byte_order_parity(self) -> None:
        for u in (self.BOOT, "01234567-89ab-cdef-fedc-ba9876543210",
                  Path("/proc/sys/kernel/random/boot_id").read_text().strip()):
            lo, hi = boot_pair(u)
            raw = uuid.UUID(u).bytes
            self.assertEqual(lo, int.from_bytes(raw[0:8], "little"))
            self.assertEqual(hi, int.from_bytes(raw[8:16], "little"))
            packed = Q(1, 2, 16, lo, hi).pack()
            self.assertEqual(packed[24:40], raw)


if __name__ == "__main__":
    unittest.main()
