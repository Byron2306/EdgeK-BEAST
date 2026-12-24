/* SPDX-License-Identifier: GPL-2.0 */
/* Shared Wave 2 ABI between Integritas-Mechanicus (arda_physical_lsm.foedus-gen18.c) and BEAST X6. */
#ifndef BEAST_ARDA_QUORUM_STATE_ABI_H
#define BEAST_ARDA_QUORUM_STATE_ABI_H

#define ARDA_QUORUM_ABI_VERSION          1U
#define ARDA_QUORUM_DEFAULT_MIN_DOMAINS  2U
#define ARDA_QUORUM_DEFAULT_MAX_AGE_S    300U

/* 56 bytes, little-endian, no padding. Pinned at /sys/fs/bpf/arda/arda_quorum_state_map */
struct arda_quorum_state_v1 {
    __u64 updated_boottime_ns;  /* monotonic timestamp of last quorum round */
    __u64 expires_boottime_ns;  /* fail-closed deadline if verifier stale */
    __u64 active_generation;    /* bound ARDA active generation */
    __u64 boot_id_lo;           /* lower 64 bits of kernel boot_id UUID */
    __u64 boot_id_hi;           /* upper 64 bits of kernel boot_id UUID */
    __u32 abi_version;          /* 1 */
    __u32 quorum_ok;            /* 1 = green (>=2 distinct domains), 0 = degraded/contested */
    __u32 approvals_count;      /* distinct domain approvals counted */
    __u32 max_vote_age_s;       /* freshness bound: max allowed vote age in seconds */
};
_Static_assert(sizeof(struct arda_quorum_state_v1) == 56, "arda_quorum_state_v1 ABI drift");

/* 16 bytes, little-endian. Host boot_id UUID bytes [0..8) = lo, [8..16) = hi (same <QQ order as
 * arda_quorum_state_v1.boot_id_lo/hi). Populated by the GEN18 loader (IMPERIUM CONCORDIAE) and
 * pinned at /sys/fs/bpf/arda/arda_boot_id_map. All-zero means "not bound" => fail closed. */
struct arda_boot_id_v1 {
    __u64 boot_id_lo;
    __u64 boot_id_hi;
};
_Static_assert(sizeof(struct arda_boot_id_v1) == 16, "arda_boot_id_v1 ABI drift");

/* 32 bytes, little-endian, no padding. Expected host boot_id and active_generation config for X6. */
struct beast_x6_quorum_expect_v1 {
    __u64 expected_boot_id_lo;
    __u64 expected_boot_id_hi;
    __u64 expected_active_generation;
    __u32 min_approvals_count;
    __u32 max_vote_age_s;
};
_Static_assert(sizeof(struct beast_x6_quorum_expect_v1) == 32, "beast_x6_quorum_expect_v1 ABI drift");

#endif /* BEAST_ARDA_QUORUM_STATE_ABI_H */
