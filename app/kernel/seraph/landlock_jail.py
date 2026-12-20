"""Read-only Landlock confinement descriptor for Seraph sentinel (Wave 3, P6).

Seraph holds ZERO write handles, ZERO BPF map update permissions, and ZERO kernel mutation rights.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

# Linux Landlock ABI v1+ filesystem access bitmasks (uapi/linux/landlock.h)
LANDLOCK_ACCESS_FS_EXECUTE = 1 << 0
LANDLOCK_ACCESS_FS_WRITE_FILE = 1 << 1
LANDLOCK_ACCESS_FS_READ_FILE = 1 << 2
LANDLOCK_ACCESS_FS_READ_DIR = 1 << 3
LANDLOCK_ACCESS_FS_REMOVE_DIR = 1 << 4
LANDLOCK_ACCESS_FS_REMOVE_FILE = 1 << 5
LANDLOCK_ACCESS_FS_MAKE_CHAR = 1 << 6
LANDLOCK_ACCESS_FS_MAKE_DIR = 1 << 7
LANDLOCK_ACCESS_FS_MAKE_REG = 1 << 8
LANDLOCK_ACCESS_FS_MAKE_SOCK = 1 << 9
LANDLOCK_ACCESS_FS_MAKE_FIFO = 1 << 10
LANDLOCK_ACCESS_FS_MAKE_BLOCK = 1 << 11
LANDLOCK_ACCESS_FS_MAKE_SYM = 1 << 12

READ_ONLY_ACCESS = LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR
WRITE_AND_MUTATE_MASK = (
    LANDLOCK_ACCESS_FS_WRITE_FILE
    | LANDLOCK_ACCESS_FS_REMOVE_DIR
    | LANDLOCK_ACCESS_FS_REMOVE_FILE
    | LANDLOCK_ACCESS_FS_MAKE_DIR
    | LANDLOCK_ACCESS_FS_MAKE_REG
    | LANDLOCK_ACCESS_FS_MAKE_SYM
)


@dataclass(frozen=True)
class SeraphLandlockProfile:
    read_only_paths: Tuple[str, ...] = ("/var/lib/arda/foedus/archive", "/sys/fs/bpf/arda/arda_audit_ringbuf")
    allowed_fs_access: int = READ_ONLY_ACCESS
    allow_bpf_write: bool = False
    allow_network_egress: bool = False

    def verify_readonly_invariant(self) -> bool:
        return (
            (self.allowed_fs_access & WRITE_AND_MUTATE_MASK) == 0
            and not self.allow_bpf_write
            and not self.allow_network_egress
        )
