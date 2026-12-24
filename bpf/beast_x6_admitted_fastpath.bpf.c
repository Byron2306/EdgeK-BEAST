// SPDX-License-Identifier: GPL-2.0
// BEAST X6: ARDA-admitted XDP fast path with Wave 2 ARDA Quorum State Gate (offline compile only; NEVER loaded by BEAST).
//
// Reuses ARDA live ring-0 maps (read-only):
//   - arda_active_generation_map
//   - arda_policy_state_map
//   - arda_lockdown_map
//   - arda_quorum_state_map (Wave 2: 56B struct arda_quorum_state_v1, Amendment #3 freshness/boot_id/generation-bound)
//
// Decision (strictly fail-open to XDP_PASS on the normal kernel stack, NEVER XDP_DROP):
//   not UDP/IPv4                                    -> XDP_PASS
//   ARDA lockdown (DENY_ALL)                        -> XDP_PASS (ST_LOCKDOWN)
//   ARDA redline triggered                          -> XDP_PASS (ST_REDLINE)
//   quorum state missing or bad ABI                 -> XDP_PASS (ST_QUORUM_MISSING)
//   quorum not green or approvals < min_domains     -> XDP_PASS (ST_QUORUM_CONTESTED)
//   quorum stale (expired or age > max_vote_age_s)  -> XDP_PASS (ST_QUORUM_STALE)
//   quorum boot_id != expected host boot_id         -> XDP_PASS (ST_QUORUM_BOOT_MISMATCH)
//   quorum active_generation != expected/flow gen   -> XDP_PASS (ST_QUORUM_GEN_MISMATCH)
//   no beast_admitted_flows / expired / prefix miss -> XDP_PASS
//   no AF_XDP socket on this queue                  -> XDP_PASS (ST_NOXSK)
//   otherwise                                       -> bpf_redirect_map(xsks, queue, XDP_PASS)
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include "arda_quorum_state_abi.h"

#define ARDA_LOCKDOWN_DENY_ALL 1
#define ARDA_POLICY_FLAG_REDLINE_TRIGGERED 2
#define NS_PER_SEC 1000000000ULL

struct arda_policy_state {
    __u64 generation_hash_prefix;
    __u32 redline_rule_count;
    __u32 projection_flags;
};

// --- ARDA maps (read-only here; byte-identical definitions for pinned map reuse) ---
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 1024);
    __type(key, __u64);
    __type(value, __u64);
} arda_active_generation_map SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, struct arda_policy_state);
} arda_policy_state_map SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, __u32);
} arda_lockdown_map SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, struct arda_quorum_state_v1);
} arda_quorum_state_map SEC(".maps");

// --- BEAST maps ---
struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, struct beast_x6_quorum_expect_v1);
} beast_x6_quorum_expect SEC(".maps");

struct beast_flow_key {
    __u32 saddr;
    __u32 daddr;
    __u16 sport;
    __u16 dport;
    __u8 proto;
    __u8 pad[3];
};

struct beast_flow_admission {
    __u64 cgroup_id;
    __u64 arda_generation;
    __u64 generation_hash_prefix;
    __u64 guardian_lease_generation;
    __u64 governor_receipt_prefix;
    __u64 expires_ns;
};

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 4096);
    __type(key, struct beast_flow_key);
    __type(value, struct beast_flow_admission);
} beast_admitted_flows SEC(".maps");

struct { __uint(type, BPF_MAP_TYPE_XSKMAP); __uint(max_entries, 64); __type(key, __u32); __type(value, __u32); } xsks SEC(".maps");

enum {
    ST_SEEN,
    ST_REDIRECT,
    ST_LOCKDOWN,
    ST_REDLINE,
    ST_MISS,
    ST_EXPIRED,
    ST_GEN,
    ST_PREFIX,
    ST_NOXSK,
    ST_QUORUM_MISSING,
    ST_QUORUM_CONTESTED,
    ST_QUORUM_STALE,
    ST_QUORUM_BOOT_MISMATCH,
    ST_QUORUM_GEN_MISMATCH,
    ST_QUORUM_ADMITTED_FASTPATH,
    ST_MAX
};
struct { __uint(type, BPF_MAP_TYPE_PERCPU_ARRAY); __uint(max_entries, ST_MAX); __type(key, __u32); __type(value, __u64); } stats SEC(".maps");

static __always_inline int count(__u32 k, int action) {
    __u64 *v = bpf_map_lookup_elem(&stats, &k);
    if (v) __sync_fetch_and_add(v, 1);
    return action;
}

SEC("xdp") int beast_x6_admitted_fastpath(struct xdp_md *ctx) {
    unsigned char *p = (void *)(long)ctx->data;
    unsigned char *end = (void *)(long)ctx->data_end;
    if (p + 14 > end || p[12] != 0x08 || p[13] != 0x00) return XDP_PASS;
    unsigned char *ip = p + 14;
    if (ip + 20 > end) return XDP_PASS;
    __u32 ihl = (ip[0] & 0x0f) * 4;
    if (ihl < 20 || ip + ihl + 8 > end || ip[9] != 17) return XDP_PASS;
    unsigned char *udp = ip + ihl;
    count(ST_SEEN, 0);

    __u32 zero = 0;
    __u32 *lockdown = bpf_map_lookup_elem(&arda_lockdown_map, &zero);
    if (!lockdown || *lockdown == ARDA_LOCKDOWN_DENY_ALL) return count(ST_LOCKDOWN, XDP_PASS);
    struct arda_policy_state *policy = bpf_map_lookup_elem(&arda_policy_state_map, &zero);
    if (!policy || (policy->projection_flags & ARDA_POLICY_FLAG_REDLINE_TRIGGERED)) return count(ST_REDLINE, XDP_PASS);

    // Wave 2 ARDA Quorum State Gate (Amendment #3: freshness, boot_id, active_generation).
    // Strictly fails open to XDP_PASS (normal kernel stack) on any missing, stale, or mismatched state.
    struct arda_quorum_state_v1 *qstate = bpf_map_lookup_elem(&arda_quorum_state_map, &zero);
    struct beast_x6_quorum_expect_v1 *qexp = bpf_map_lookup_elem(&beast_x6_quorum_expect, &zero);
    if (!qstate || !qexp || qstate->abi_version != ARDA_QUORUM_ABI_VERSION) return count(ST_QUORUM_MISSING, XDP_PASS);

    __u32 min_approvals = qexp->min_approvals_count ? qexp->min_approvals_count : ARDA_QUORUM_DEFAULT_MIN_DOMAINS;
    if (qstate->quorum_ok != 1U || qstate->approvals_count < min_approvals) return count(ST_QUORUM_CONTESTED, XDP_PASS);

    __u64 now_boot = bpf_ktime_get_boot_ns();
    __u32 max_age_s = qstate->max_vote_age_s ? qstate->max_vote_age_s : ARDA_QUORUM_DEFAULT_MAX_AGE_S;
    if (qexp->max_vote_age_s && qexp->max_vote_age_s < max_age_s) max_age_s = qexp->max_vote_age_s;
    if (now_boot >= qstate->expires_boottime_ns || now_boot < qstate->updated_boottime_ns) return count(ST_QUORUM_STALE, XDP_PASS);
    if ((now_boot - qstate->updated_boottime_ns) > ((__u64)max_age_s * NS_PER_SEC)) return count(ST_QUORUM_STALE, XDP_PASS);

    if ((qexp->expected_boot_id_lo != 0 || qexp->expected_boot_id_hi != 0) &&
        (qstate->boot_id_lo != qexp->expected_boot_id_lo || qstate->boot_id_hi != qexp->expected_boot_id_hi))
        return count(ST_QUORUM_BOOT_MISMATCH, XDP_PASS);

    if (qstate->active_generation == 0 ||
        (qexp->expected_active_generation != 0 && qstate->active_generation != qexp->expected_active_generation))
        return count(ST_QUORUM_GEN_MISMATCH, XDP_PASS);

    struct beast_flow_key key = {};
    __builtin_memcpy(&key.saddr, ip + 12, 4);
    __builtin_memcpy(&key.daddr, ip + 16, 4);
    __builtin_memcpy(&key.sport, udp, 2);
    __builtin_memcpy(&key.dport, udp + 2, 2);
    key.proto = 17;
    struct beast_flow_admission *flow = bpf_map_lookup_elem(&beast_admitted_flows, &key);
    if (!flow) return count(ST_MISS, XDP_PASS);
    if (bpf_ktime_get_ns() > flow->expires_ns) return count(ST_EXPIRED, XDP_PASS);
    __u64 cg = flow->cgroup_id;
    __u64 *generation = bpf_map_lookup_elem(&arda_active_generation_map, &cg);
    if (!generation || *generation == 0 || *generation != flow->arda_generation) return count(ST_GEN, XDP_PASS);
    if (flow->arda_generation != qstate->active_generation) return count(ST_QUORUM_GEN_MISMATCH, XDP_PASS);
    if (policy->generation_hash_prefix != flow->generation_hash_prefix) return count(ST_PREFIX, XDP_PASS);

    __u32 q = ctx->rx_queue_index;
    if (!bpf_map_lookup_elem(&xsks, &q)) return count(ST_NOXSK, XDP_PASS);
    count(ST_QUORUM_ADMITTED_FASTPATH, 0);
    count(ST_REDIRECT, 0);
    return bpf_redirect_map(&xsks, q, XDP_PASS);
}

char LICENSE[] SEC("license") = "GPL";
