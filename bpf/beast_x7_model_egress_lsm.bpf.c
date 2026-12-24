// SPDX-License-Identifier: GPL-2.0
// BEAST X7: ARDA-measured + FOEDUS-coupled model-egress LSM (Wave 3; offline compile only; NEVER loaded by BEAST).
//
// Hook: lsm/socket_connect. Reuses ARDA live ring-0 maps read-only:
//   - arda_active_generation_map
//   - arda_policy_state_map
//   - arda_lockdown_map
//   - foedus_task_identity_map (checks FOEDUS_EFFECT_NET_EGRESS_MODEL = bit 18 + expiry)
//   - arda_quorum_state_map    (56B ABI, Amendment #3 freshness + active_generation check)
// Default beast_x7_mode[0] == 0 (audit): counts & allows; mode == 1 returns -EPERM.
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_endian.h>
#include "arda_quorum_state_abi.h"

#define ARDA_LOCKDOWN_DENY_ALL 1
#define AF_INET 2
#define AF_INET6 10
#define EPERM 1
#define FOEDUS_TASK_MAGIC 0x464f454455533031ULL
#define FOEDUS_EFFECT_NET_EGRESS_MODEL (1ULL << 18)
#define ARDA_QUORUM_ABI_VERSION 1U
#define NS_PER_SEC 1000000000ULL

struct arda_policy_state {
    __u64 generation_hash_prefix;
    __u32 redline_rule_count;
    __u32 projection_flags;
};

struct foedus_task_identity_v1 {
    __u64 magic;
    __u64 principal_id;
    __u64 cgroup_id;
    __u64 generation;
    __u64 expires_boottime_ns;
    __u64 allow_mask;
    __u64 deny_mask;
    __u64 absolute_deny_mask;
    __u8 covenant_sha256[32];
    __u8 policy_sha256[32];
    __u8 principal_exec_sha256[32];
    __u8 projection_sha256[32];
};
_Static_assert(sizeof(struct foedus_task_identity_v1) == 192, "foedus_task_identity_v1 ABI drift");

/* struct arda_quorum_state_v1 (56B) and struct arda_boot_id_v1 (16B) come from arda_quorum_state_abi.h */

// --- ARDA maps (read-only; byte-identical definitions for pinned map reuse) ---
struct { __uint(type, BPF_MAP_TYPE_HASH); __uint(max_entries, 1024); __type(key, __u64); __type(value, __u64); } arda_active_generation_map SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, struct arda_policy_state); } arda_policy_state_map SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, __u32); } arda_lockdown_map SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_TASK_STORAGE); __uint(map_flags, BPF_F_NO_PREALLOC); __type(key, int); __type(value, struct foedus_task_identity_v1); } foedus_task_identity_map SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, struct arda_quorum_state_v1); } arda_quorum_state_map SEC(".maps");
/* IMPERIUM CONCORDIAE: loader-populated host boot_id (16B). Byte-identical definition for pinned map reuse. */
struct { __uint(type, BPF_MAP_TYPE_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, struct arda_boot_id_v1); } arda_boot_id_map SEC(".maps");

// --- BEAST X7 maps ---
struct beast_dst {
    __u8 addr[16];
    __u16 port;
    __u16 family;
};
struct beast_admit_key { __u32 tgid; __u32 pad; struct beast_dst dst; };
struct beast_admit_token {
    __u64 arda_generation;
    __u64 generation_hash_prefix;
    __u64 governor_receipt_prefix;
    __u64 expires_ns;
};
struct { __uint(type, BPF_MAP_TYPE_HASH); __uint(max_entries, 4096); __type(key, struct beast_dst); __type(value, __u8); } beast_model_egress_dst SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_LRU_HASH); __uint(max_entries, 16384); __type(key, struct beast_admit_key); __type(value, struct beast_admit_token); } beast_admit_tokens SEC(".maps");
struct { __uint(type, BPF_MAP_TYPE_ARRAY); __uint(max_entries, 1); __type(key, __u32); __type(value, __u32); } beast_x7_mode SEC(".maps");

enum {
    ST_SEEN, ST_UNMEASURED, ST_NOT_MODEL, ST_ALLOW, ST_LOCKDOWN, ST_NO_TOKEN, ST_EXPIRED,
    ST_GEN, ST_PREFIX, ST_DENIED, ST_AUDITED, ST_FOEDUS_NO_BIT18, ST_QUORUM_FAIL, ST_MAX
};
struct { __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY); __uint(max_entries, ST_MAX); __type(key, __u32); __type(value, __u64); } beast_x7_stats SEC(".maps");

static __always_inline void bump(__u32 k) {
    __u64 *v = bpf_map_lookup_elem(&beast_x7_stats, &k);
    if (v) __sync_fetch_and_add(v, 1);
}

static __always_inline int verdict(__u32 reason) {
    __u32 zero = 0;
    __u32 *mode = bpf_map_lookup_elem(&beast_x7_mode, &zero);
    bump(reason);
    if (mode && *mode == 1) { bump(ST_DENIED); return -EPERM; }
    bump(ST_AUDITED);
    return 0;
}

SEC("lsm/socket_connect")
int BPF_PROG(beast_x7_model_egress, struct socket *sock, struct sockaddr *address, int addrlen, int ret)
{
    if (ret != 0) return ret;
    bump(ST_SEEN);
    __u64 cg = bpf_get_current_cgroup_id();
    __u64 *gen = bpf_map_lookup_elem(&arda_active_generation_map, &cg);
    if (!gen || *gen == 0) { bump(ST_UNMEASURED); return 0; }

    struct beast_dst dst = {};
    __u16 family = 0;
    bpf_probe_read_kernel(&family, sizeof(family), &address->sa_family);
    if (family == AF_INET && addrlen >= (int)sizeof(struct sockaddr_in)) {
        struct sockaddr_in *in4 = (struct sockaddr_in *)address;
        dst.addr[10] = 0xff; dst.addr[11] = 0xff;
        bpf_probe_read_kernel(&dst.addr[12], 4, &in4->sin_addr.s_addr);
        bpf_probe_read_kernel(&dst.port, 2, &in4->sin_port);
    } else if (family == AF_INET6 && addrlen >= (int)sizeof(struct sockaddr_in6)) {
        struct sockaddr_in6 *in6 = (struct sockaddr_in6 *)address;
        bpf_probe_read_kernel(&dst.addr[0], 16, &in6->sin6_addr);
        bpf_probe_read_kernel(&dst.port, 2, &in6->sin6_port);
    } else {
        bump(ST_NOT_MODEL); return 0;
    }
    dst.family = AF_INET6;
    if (!bpf_map_lookup_elem(&beast_model_egress_dst, &dst)) { bump(ST_NOT_MODEL); return 0; }

    __u32 zero = 0;
    __u32 *lockdown = bpf_map_lookup_elem(&arda_lockdown_map, &zero);
    if (lockdown && *lockdown == ARDA_LOCKDOWN_DENY_ALL) return verdict(ST_LOCKDOWN);

    // Wave 3 FOEDUS task-identity check: if task carries FOEDUS identity, require bit 18 (NET_EGRESS_MODEL) + valid TTL.
    struct task_struct *task = bpf_get_current_task_btf();
    struct foedus_task_identity_v1 *tid = task ? bpf_task_storage_get(&foedus_task_identity_map, task, 0, 0) : 0;
    if (tid && tid->magic == FOEDUS_TASK_MAGIC) {
        if (tid->expires_boottime_ns <= bpf_ktime_get_boot_ns()) return verdict(ST_EXPIRED);
        if (!(tid->allow_mask & FOEDUS_EFFECT_NET_EGRESS_MODEL) || (tid->deny_mask & FOEDUS_EFFECT_NET_EGRESS_MODEL))
            return verdict(ST_FOEDUS_NO_BIT18);
    }

    // IMPERIUM CONCORDIAE: fail-closed quorum + boot_id binding (Amendment #3 hardened).
    // Reached only for ARDA-measured cgroups connecting to a configured model-egress destination
    // (scope unchanged). ARRAY slots always resolve, so an unpublished/zeroed slot is detected by
    // content (abi_version == 0 / all-zero boot_id), never treated as "not populated => allow".
    // The verdict still goes through verdict(): -EPERM only when beast_x7_mode[0] == 1 (enforce),
    // counted as ST_QUORUM_FAIL + ST_AUDITED in the default audit mode (0).
    {
        struct arda_boot_id_v1 *bid = bpf_map_lookup_elem(&arda_boot_id_map, &zero);
        struct arda_quorum_state_v1 *qs = bpf_map_lookup_elem(&arda_quorum_state_map, &zero);
        __u64 now_boot = bpf_ktime_get_boot_ns();
        int qfail = 0;

        if (!bid || (bid->boot_id_lo == 0 && bid->boot_id_hi == 0))
            qfail = 1;
        if (!qs)
            qfail = 1;
        else {
            __u32 max_age_s = qs->max_vote_age_s ? qs->max_vote_age_s : ARDA_QUORUM_DEFAULT_MAX_AGE_S;
            if (qs->abi_version != ARDA_QUORUM_ABI_VERSION)
                qfail = 1;
            if (qs->quorum_ok != 1U)
                qfail = 1;
            if (qs->approvals_count < ARDA_QUORUM_DEFAULT_MIN_DOMAINS)
                qfail = 1;
            if (qs->active_generation == 0 || qs->active_generation != *gen)
                qfail = 1;
            if (bid && (qs->boot_id_lo != bid->boot_id_lo || qs->boot_id_hi != bid->boot_id_hi))
                qfail = 1;
            if (qs->updated_boottime_ns == 0 || qs->updated_boottime_ns > now_boot)
                qfail = 1;
            if (now_boot >= qs->expires_boottime_ns)
                qfail = 1;
            else if (now_boot >= qs->updated_boottime_ns &&
                     (now_boot - qs->updated_boottime_ns) > ((__u64)max_age_s * NS_PER_SEC))
                qfail = 1;
        }
        if (qfail)
            return verdict(ST_QUORUM_FAIL);
    }

    struct beast_admit_key key = { .tgid = (__u32)(bpf_get_current_pid_tgid() >> 32) };
    key.dst = dst;
    struct beast_admit_token *tok = bpf_map_lookup_elem(&beast_admit_tokens, &key);
    if (!tok) return verdict(ST_NO_TOKEN);
    if (bpf_ktime_get_ns() > tok->expires_ns) return verdict(ST_EXPIRED);
    if (tok->arda_generation != *gen) return verdict(ST_GEN);
    struct arda_policy_state *policy = bpf_map_lookup_elem(&arda_policy_state_map, &zero);
    if (!policy || policy->generation_hash_prefix != tok->generation_hash_prefix) return verdict(ST_PREFIX);
    bump(ST_ALLOW);
    return 0;
}

char LICENSE[] SEC("license") = "GPL";
