#include "crystallis_abi.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

static int checked_mul_u64(uint64_t a, uint64_t b, uint64_t *out) {
    if (a != 0 && b > UINT64_MAX / a) {
        return 0;
    }
    *out = a * b;
    return 1;
}

static int i128_fits_i64(__int128 v) {
    return v >= (__int128)INT64_MIN && v <= (__int128)INT64_MAX;
}

uint32_t crystallis_abi_version(void) {
    return CRYSTALLIS_ABI_VERSION;
}

int32_t crystallis_validate_snapshot(const crystallis_snapshot_t *snap) {
    if (!snap) return CRYSTALLIS_ERR_NULL;
    if (snap->abi_version != CRYSTALLIS_ABI_VERSION) return CRYSTALLIS_ERR_VERSION;
    if (snap->struct_size != sizeof(crystallis_snapshot_t)) return CRYSTALLIS_ERR_SIZE;
    if ((snap->flags & 1u) == 0u) return CRYSTALLIS_ERR_PARTIAL_RECORD;
    if (snap->op_id != CRYSTALLIS_OP_BYTE_LANE_PROJECT &&
        snap->op_id != CRYSTALLIS_OP_BYTE_GRAPH_OP &&
        snap->op_id != CRYSTALLIS_OP_INT64_DOT_BLOCK) {
        return CRYSTALLIS_ERR_OP_NOT_ALLOWLISTED;
    }
    if (snap->namespace_hash == 0u) return CRYSTALLIS_ERR_PARTIAL_RECORD;
    if (snap->generation == 0u || snap->current_generation == 0u) {
        return CRYSTALLIS_ERR_INVALID_ARG;
    }
    if (snap->generation != snap->current_generation) {
        return CRYSTALLIS_ERR_STALE_GENERATION;
    }
    if (snap->epoch == 0u || snap->current_epoch == 0u) {
        return CRYSTALLIS_ERR_INVALID_ARG;
    }
    if (snap->epoch != snap->current_epoch) {
        return CRYSTALLIS_ERR_STALE_GENERATION;
    }
    if (snap->revoked != 0u) return CRYSTALLIS_ERR_REVOKED;
    if (snap->rows == 0u || snap->cols == 0u) return CRYSTALLIS_ERR_INVALID_ARG;

    uint64_t elems = 0;
    if (!checked_mul_u64(snap->rows, snap->cols, &elems)) {
        return CRYSTALLIS_ERR_OVERFLOW;
    }
    if (snap->max_byte_len == 0u || snap->byte_len == 0u || snap->byte_len > snap->max_byte_len) {
        return CRYSTALLIS_ERR_INVALID_ARG;
    }
    if (snap->op_id == CRYSTALLIS_OP_BYTE_LANE_PROJECT ||
        snap->op_id == CRYSTALLIS_OP_BYTE_GRAPH_OP) {
        if (snap->lane >= 8u) return CRYSTALLIS_ERR_INVALID_ARG;
        if (snap->byte_len != elems) return CRYSTALLIS_ERR_INVALID_ARG;
    } else if (snap->op_id == CRYSTALLIS_OP_INT64_DOT_BLOCK) {
        uint64_t expected_bytes = 0;
        if (!checked_mul_u64(elems, sizeof(int64_t), &expected_bytes)) {
            return CRYSTALLIS_ERR_OVERFLOW;
        }
        if (snap->byte_len != expected_bytes) return CRYSTALLIS_ERR_INVALID_ARG;
    }
    return CRYSTALLIS_OK;
}

int32_t crystallis_screen(
    const crystallis_screen_in_t *in,
    crystallis_screen_out_t *out
) {
    if (!in || !out) return CRYSTALLIS_ERR_NULL;
    if (in->abi_version != CRYSTALLIS_ABI_VERSION ||
        out->abi_version != CRYSTALLIS_ABI_VERSION) {
        return CRYSTALLIS_ERR_VERSION;
    }
    if (in->struct_size != sizeof(crystallis_screen_in_t) ||
        out->struct_size != sizeof(crystallis_screen_out_t)) {
        return CRYSTALLIS_ERR_SIZE;
    }
    if (in->generation == 0u || in->current_generation == 0u) {
        return CRYSTALLIS_ERR_INVALID_ARG;
    }
    if (in->generation != in->current_generation) {
        return CRYSTALLIS_ERR_STALE_GENERATION;
    }
    if (in->global_revoked != 0u) {
        out->eligible_count = 0u;
        out->reason_mask = CRYSTALLIS_REASON_REVOKED;
        out->generation_read = in->generation;
        return CRYSTALLIS_ERR_REVOKED;
    }
    if (in->candidate_count == 0u) {
        out->eligible_count = 0u;
        out->reason_mask = CRYSTALLIS_REASON_OK;
        out->generation_read = in->generation;
        return CRYSTALLIS_OK;
    }
    uint32_t expected_words = (in->candidate_count + 63u) / 64u;
    if (in->word_count != expected_words) return CRYSTALLIS_ERR_INVALID_ARG;
    if (!in->required || !in->resident || !in->verified ||
        !in->compatible || !in->authorized || !in->revoked || !out->out_mask) {
        return CRYSTALLIS_ERR_NULL;
    }
    if (out->out_mask_words < expected_words) {
        return CRYSTALLIS_ERR_BUFFER_TOO_SMALL;
    }

    uint32_t total_eligible = 0u;
    uint32_t reasons = 0u;

    for (uint32_t w = 0; w < expected_words; ++w) {
        uint64_t valid_bits = UINT64_MAX;
        if (w == expected_words - 1u) {
            uint32_t rem = in->candidate_count % 64u;
            if (rem != 0u) {
                valid_bits = (UINT64_C(1) << rem) - UINT64_C(1);
            }
        }
        uint64_t req = in->required[w] & valid_bits;
        uint64_t res = in->resident[w] & valid_bits;
        uint64_t ver = in->verified[w] & valid_bits;
        uint64_t cmp = in->compatible[w] & valid_bits;
        uint64_t aut = in->authorized[w] & valid_bits;
        uint64_t rev = in->revoked[w] & valid_bits;

        if ((~req & valid_bits) != 0u) reasons |= CRYSTALLIS_REASON_NOT_REQUIRED;
        if ((req & ~res) != 0u) reasons |= CRYSTALLIS_REASON_NOT_RESIDENT;
        if ((req & ~ver) != 0u) reasons |= CRYSTALLIS_REASON_NOT_VERIFIED;
        if ((req & ~cmp) != 0u) reasons |= CRYSTALLIS_REASON_NOT_COMPATIBLE;
        if ((req & ~aut) != 0u) reasons |= CRYSTALLIS_REASON_NOT_AUTHORIZED;
        if ((req & rev) != 0u)  reasons |= CRYSTALLIS_REASON_REVOKED;

        uint64_t elig = req & res & ver & cmp & aut & (~rev & valid_bits);
        out->out_mask[w] = elig;
        total_eligible += (uint32_t)__builtin_popcountll(elig);
    }

    out->eligible_count = total_eligible;
    out->reason_mask = reasons;
    out->generation_read = in->generation;
    return CRYSTALLIS_OK;
}

int32_t crystallis_evaluate(
    const crystallis_eval_in_t *in,
    crystallis_eval_out_t *out
) {
    if (!in || !out) return CRYSTALLIS_ERR_NULL;
    if (in->abi_version != CRYSTALLIS_ABI_VERSION ||
        out->abi_version != CRYSTALLIS_ABI_VERSION) {
        return CRYSTALLIS_ERR_VERSION;
    }
    if (in->struct_size != sizeof(crystallis_eval_in_t) ||
        out->struct_size != sizeof(crystallis_eval_out_t)) {
        return CRYSTALLIS_ERR_SIZE;
    }
    if (!in->in_a || !out->out_buf) return CRYSTALLIS_ERR_NULL;

    out->out_bytes_written = 0u;
    out->missing_count = 0u;

    if (in->op_id == CRYSTALLIS_OP_BYTE_LANE_PROJECT) {
        if (in->lane >= 8u || in->rows == 0u || in->in_a_bytes != in->rows) {
            return CRYSTALLIS_ERR_INVALID_ARG;
        }
        if (out->out_buf_cap < in->rows) {
            return CRYSTALLIS_ERR_BUFFER_TOO_SMALL;
        }
        uint64_t missing = 0u;
        for (uint64_t i = 0; i < in->rows; ++i) {
            if (in->present_a && in->present_a[i] == 0u) {
                out->out_buf[i] = CRYSTALLIS_BYTE_MISSING;
                missing++;
            } else {
                out->out_buf[i] = (uint8_t)((in->in_a[i] >> in->lane) & 1u);
            }
        }
        out->out_bytes_written = in->rows;
        out->missing_count = missing;
        return CRYSTALLIS_OK;
    }

    if (in->op_id == CRYSTALLIS_OP_BYTE_GRAPH_OP) {
        if (!in->in_b || in->lane >= 8u || in->rows == 0u ||
            in->in_a_bytes != in->rows || in->in_b_bytes != in->rows) {
            return CRYSTALLIS_ERR_INVALID_ARG;
        }
        if (in->sub_op != CRYSTALLIS_GRAPH_AND &&
            in->sub_op != CRYSTALLIS_GRAPH_OR &&
            in->sub_op != CRYSTALLIS_GRAPH_XOR) {
            return CRYSTALLIS_ERR_INVALID_ARG;
        }
        if (out->out_buf_cap < in->rows) {
            return CRYSTALLIS_ERR_BUFFER_TOO_SMALL;
        }
        uint64_t missing = 0u;
        for (uint64_t i = 0; i < in->rows; ++i) {
            uint8_t pa = in->present_a ? in->present_a[i] : 1u;
            uint8_t pb = in->present_b ? in->present_b[i] : 1u;
            if (pa == 0u || pb == 0u) {
                out->out_buf[i] = CRYSTALLIS_BYTE_MISSING;
                missing++;
            } else {
                uint8_t v = 0u;
                if (in->sub_op == CRYSTALLIS_GRAPH_AND) {
                    v = (uint8_t)(in->in_a[i] & in->in_b[i]);
                } else if (in->sub_op == CRYSTALLIS_GRAPH_OR) {
                    v = (uint8_t)(in->in_a[i] | in->in_b[i]);
                } else {
                    v = (uint8_t)(in->in_a[i] ^ in->in_b[i]);
                }
                out->out_buf[i] = (uint8_t)((v >> in->lane) & 1u);
            }
        }
        out->out_bytes_written = in->rows;
        out->missing_count = missing;
        return CRYSTALLIS_OK;
    }

    if (in->op_id == CRYSTALLIS_OP_INT64_DOT_BLOCK) {
        if (!in->in_b || in->rows == 0u || in->cols == 0u) {
            return CRYSTALLIS_ERR_INVALID_ARG;
        }
        uint64_t elems = 0u, a_bytes = 0u, b_bytes = 0u, out_bytes = 0u;
        if (!checked_mul_u64(in->rows, in->cols, &elems) ||
            !checked_mul_u64(elems, sizeof(int64_t), &a_bytes) ||
            !checked_mul_u64(in->cols, sizeof(int64_t), &b_bytes) ||
            !checked_mul_u64(in->rows, sizeof(int64_t), &out_bytes)) {
            return CRYSTALLIS_ERR_OVERFLOW;
        }
        if (in->in_a_bytes != a_bytes || in->in_b_bytes != b_bytes) {
            return CRYSTALLIS_ERR_INVALID_ARG;
        }
        if (out->out_buf_cap < out_bytes) {
            return CRYSTALLIS_ERR_BUFFER_TOO_SMALL;
        }
        for (uint64_t r = 0; r < in->rows; ++r) {
            __int128 acc = 0;
            for (uint64_t c = 0; c < in->cols; ++c) {
                int64_t av = 0, bv = 0;
                memcpy(&av, in->in_a + (r * in->cols + c) * sizeof(int64_t), sizeof(int64_t));
                memcpy(&bv, in->in_b + c * sizeof(int64_t), sizeof(int64_t));
                acc += (__int128)av * (__int128)bv;
            }
            if (!i128_fits_i64(acc)) {
                return CRYSTALLIS_ERR_OVERFLOW;
            }
            int64_t res = (int64_t)acc;
            memcpy(out->out_buf + r * sizeof(int64_t), &res, sizeof(int64_t));
        }
        out->out_bytes_written = out_bytes;
        out->missing_count = 0u;
        return CRYSTALLIS_OK;
    }

    return CRYSTALLIS_ERR_OP_NOT_ALLOWLISTED;
}

int32_t crystallis_quote(
    const crystallis_quote_in_t *in,
    crystallis_quote_out_t *out
) {
    if (!in || !out) return CRYSTALLIS_ERR_NULL;
    if (in->abi_version != CRYSTALLIS_ABI_VERSION ||
        out->abi_version != CRYSTALLIS_ABI_VERSION) {
        return CRYSTALLIS_ERR_VERSION;
    }
    if (in->struct_size != sizeof(crystallis_quote_in_t) ||
        out->struct_size != sizeof(crystallis_quote_out_t)) {
        return CRYSTALLIS_ERR_SIZE;
    }
    if (in->tariff_version == 0u) return CRYSTALLIS_ERR_INVALID_ARG;
    if (in->probe_cost_ns < 0 || in->migration_cost_ns < 0 ||
        in->margin_ns < 0 || in->uncertainty_ns < 0 ||
        in->setup_ns < 0 || in->extra_ns < 0 ||
        in->hit_cost_ns < 0 || in->check_cost_ns < 0) {
        return CRYSTALLIS_ERR_INVALID_ARG;
    }

    memset(out, 0, sizeof(*out));
    out->abi_version = CRYSTALLIS_ABI_VERSION;
    out->struct_size = sizeof(*out);
    out->tariff_version_used = in->tariff_version;

    if (!in->has_committed_history) {
        out->advice = CRYSTALLIS_ADVICE_UNAVAILABLE;
        return CRYSTALLIS_OK;
    }

    /* Theorem E: setup + n * (extra + saved * hitCost) < n * saved * checkCost */
    __int128 n = (__int128)in->repetitions;
    __int128 saved = (__int128)in->saved_checks;
    __int128 lhs = (__int128)in->setup_ns + n * ((__int128)in->extra_ns + saved * (__int128)in->hit_cost_ns);
    __int128 rhs = n * saved * (__int128)in->check_cost_ns;
    __int128 net = rhs - lhs;
    if (!i128_fits_i64(net)) return CRYSTALLIS_ERR_OVERFLOW;

    /* R13 + Theorem F: min(d1, d2) > P + M + margin + uncertainty and !veto */
    int64_t paired_floor = in->paired_d1_ns < in->paired_d2_ns ? in->paired_d1_ns : in->paired_d2_ns;
    __int128 overhead = (__int128)in->probe_cost_ns + (__int128)in->migration_cost_ns +
                        (__int128)in->margin_ns + (__int128)in->uncertainty_ns;
    if (!i128_fits_i64(overhead)) return CRYSTALLIS_ERR_OVERFLOW;

    uint8_t e_win = (lhs < rhs) ? 1u : 0u;
    uint8_t r13_ok = (in->veto_active == 0u && (__int128)paired_floor > overhead) ? 1u : 0u;

    out->theorem_e_strict_win = e_win;
    out->r13_paired_pass = r13_ok;
    out->paired_floor_ns = paired_floor;
    out->overhead_total_ns = (int64_t)overhead;
    out->net_advantage_ns = (int64_t)net;
    out->max_extra_setup_ns = (net > 0) ? (int64_t)(net - 1) : 0;
    out->advice = (e_win && r13_ok) ? CRYSTALLIS_ADVICE_SWITCH : CRYSTALLIS_ADVICE_STAY;

    /* Separate ledgers — never conflated */
    out->ledger_time_ns = (int64_t)net;
    out->ledger_tokens = in->tokens_avoided;
    out->ledger_storage_bytes = in->storage_bytes_delta;
    out->ledger_money_observed = in->money_observed ? 1u : 0u;
    out->ledger_money_microusd = in->money_observed ? in->money_microusd : 0;
    return CRYSTALLIS_OK;
}

int32_t crystallis_resilience_gate(
    const crystallis_resilience_in_t *in,
    crystallis_resilience_out_t *out
) {
    if (!in || !out) return CRYSTALLIS_ERR_NULL;
    if (in->abi_version != CRYSTALLIS_ABI_VERSION ||
        out->abi_version != CRYSTALLIS_ABI_VERSION) {
        return CRYSTALLIS_ERR_VERSION;
    }
    if (in->struct_size != sizeof(crystallis_resilience_in_t) ||
        out->struct_size != sizeof(crystallis_resilience_out_t)) {
        return CRYSTALLIS_ERR_SIZE;
    }
    if (in->probe_cost_ns < 0 || in->migration_cost_ns < 0) {
        return CRYSTALLIS_ERR_INVALID_ARG;
    }

    /* R16/R17 Resilience.v: active_count >= 2 && N > 0 && N + P + M - W > 0 */
    __int128 rem = (__int128)in->net_ns + (__int128)in->probe_cost_ns +
                   (__int128)in->migration_cost_ns - (__int128)in->max_active_gross_ns;
    if (!i128_fits_i64(rem)) return CRYSTALLIS_ERR_OVERFLOW;

    out->worst_single_deletion_ns = (int64_t)rem;
    out->resilient = (in->active_count >= 2u && in->net_ns > 0 && rem > 0) ? 1u : 0u;
    return CRYSTALLIS_OK;
}

int32_t crystallis_withdrawal_retention(
    const crystallis_withdrawal_in_t *in,
    crystallis_withdrawal_out_t *out
) {
    if (!in || !out) return CRYSTALLIS_ERR_NULL;
    if (in->abi_version != CRYSTALLIS_ABI_VERSION ||
        out->abi_version != CRYSTALLIS_ABI_VERSION) {
        return CRYSTALLIS_ERR_VERSION;
    }
    if (in->struct_size != sizeof(crystallis_withdrawal_in_t) ||
        out->struct_size != sizeof(crystallis_withdrawal_out_t)) {
        return CRYSTALLIS_ERR_SIZE;
    }
    if (in->pct == 0u || in->pct > 100u) return CRYSTALLIS_ERR_INVALID_ARG;
    if (in->k > in->count) return CRYSTALLIS_ERR_INVALID_ARG;
    if (in->count > 0u && !in->contributions_ns) return CRYSTALLIS_ERR_NULL;

    __int128 net128 = 0;
    for (uint32_t i = 0; i < in->count; ++i) {
        net128 += (__int128)in->contributions_ns[i];
    }
    if (!i128_fits_i64(net128)) return CRYSTALLIS_ERR_OVERFLOW;

    /* Exact Withdrawal.v DP recurrence:
       dp[j] = max removable signed advantage using at most j withdrawals.
       Skipping negative contributions is always optimal (dp[0] = 0). */
    size_t n = (size_t)in->count;
    __int128 *dp = (__int128 *)calloc(n + 1u, sizeof(__int128));
    if (!dp) return CRYSTALLIS_ERR_OVERFLOW;

    for (size_t i = 0; i < n; ++i) {
        __int128 x = (__int128)in->contributions_ns[i];
        if (x <= 0) continue; /* skipping negative/zero never reduces max removable */
        size_t lim = i + 1u;
        for (size_t j = lim; j >= 1u; --j) {
            __int128 take = dp[j - 1u] + x;
            if (take > dp[j]) dp[j] = take;
        }
    }

    __int128 worst_k = dp[in->k];
    __int128 rem_k = net128 - worst_k;
    if (!i128_fits_i64(worst_k) || !i128_fits_i64(rem_k)) {
        free(dp);
        return CRYSTALLIS_ERR_OVERFLOW;
    }

    out->net_ns = (int64_t)net128;
    out->worst_removable_ns = (int64_t)worst_k;
    out->worst_remaining_ns = (int64_t)rem_k;

    if (net128 <= 0) {
        out->available = 0u;
        out->qualified = 0u;
        out->max_safe_k = -1;
    } else {
        out->available = 1u;
        __int128 lhs = (__int128)in->pct * net128;
        out->qualified = (lhs <= (__int128)100 * rem_k) ? 1u : 0u;
        int32_t max_k = -1;
        for (size_t j = 0; j <= n; ++j) {
            __int128 rem_j = net128 - dp[j];
            if (lhs <= (__int128)100 * rem_j) {
                max_k = (int32_t)j;
            } else {
                break;
            }
        }
        out->max_safe_k = max_k;
    }

    free(dp);
    return CRYSTALLIS_OK;
}

int32_t crystallis_retention_lookup(
    const uint8_t *data,
    uint64_t size,
    uint64_t row,
    uint64_t pct,
    uint64_t k,
    uint64_t epoch,
    uint64_t current,
    uint64_t revoked
) {
    /* Exact Machina-R20 semantics:
       0 byte = unavailable (-2), positive byte = max_k + 1.
       Returns 1 qualified, 0 insufficient, -1 invalid, -2 unavailable. */
    if (!data || size != CRYSTALLIS_R20_TABLE_BYTES ||
        row >= CRYSTALLIS_R20_ROWS || pct == 0u || pct > 100u ||
        epoch == 0u || epoch != current || revoked != 0u) {
        return CRYSTALLIS_R20_INVALID;
    }
    uint64_t n = (row < 21u) ? 180u : 128u;
    if (k > n) return CRYSTALLIS_R20_INVALID;
    uint8_t code = data[100u * row + pct - 1u];
    if (code > n) return CRYSTALLIS_R20_INVALID;
    if (code == 0u) return CRYSTALLIS_R20_UNAVAILABLE;
    return (k < code) ? CRYSTALLIS_R20_QUALIFIED : CRYSTALLIS_R20_INSUFFICIENT;
}
