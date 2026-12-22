#ifndef CRYSTALLIS_ABI_H
#define CRYSTALLIS_ABI_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define CRYSTALLIS_ABI_VERSION 1u

/* Typed error / status codes (all negative values fail closed) */
#define CRYSTALLIS_OK                     0
#define CRYSTALLIS_ERR_NULL              -1
#define CRYSTALLIS_ERR_VERSION           -2
#define CRYSTALLIS_ERR_SIZE              -3
#define CRYSTALLIS_ERR_OVERFLOW          -4
#define CRYSTALLIS_ERR_INVALID_ARG       -5
#define CRYSTALLIS_ERR_PARTIAL_RECORD    -6
#define CRYSTALLIS_ERR_STALE_GENERATION  -7
#define CRYSTALLIS_ERR_REVOKED           -8
#define CRYSTALLIS_ERR_UNAVAILABLE       -9
#define CRYSTALLIS_ERR_OP_NOT_ALLOWLISTED -10
#define CRYSTALLIS_ERR_BUFFER_TOO_SMALL  -11

/* Allowlisted pure deterministic kernel IDs */
#define CRYSTALLIS_OP_BYTE_LANE_PROJECT  1u
#define CRYSTALLIS_OP_BYTE_GRAPH_OP      2u
#define CRYSTALLIS_OP_INT64_DOT_BLOCK    3u

/* Byte-graph sub-operations for CRYSTALLIS_OP_BYTE_GRAPH_OP */
#define CRYSTALLIS_GRAPH_AND             1u
#define CRYSTALLIS_GRAPH_OR              2u
#define CRYSTALLIS_GRAPH_XOR             3u

/* Missing-vs-present-zero sentinel for byte-lane outputs (Theorem D) */
#define CRYSTALLIS_BYTE_MISSING          0xFFu

/* Advisory quote decisions (production authority is always NONE) */
#define CRYSTALLIS_ADVICE_STAY           0u
#define CRYSTALLIS_ADVICE_SWITCH         1u
#define CRYSTALLIS_ADVICE_UNAVAILABLE    2u

/* Screening reason bitmask */
#define CRYSTALLIS_REASON_OK                 0u
#define CRYSTALLIS_REASON_NOT_REQUIRED       (1u << 0)
#define CRYSTALLIS_REASON_NOT_RESIDENT       (1u << 1)
#define CRYSTALLIS_REASON_NOT_VERIFIED       (1u << 2)
#define CRYSTALLIS_REASON_NOT_COMPATIBLE     (1u << 3)
#define CRYSTALLIS_REASON_NOT_AUTHORIZED     (1u << 4)
#define CRYSTALLIS_REASON_REVOKED            (1u << 5)

/* R20 retention table lookup outcomes (exact Machina-R20 parity) */
#define CRYSTALLIS_R20_QUALIFIED          1
#define CRYSTALLIS_R20_INSUFFICIENT       0
#define CRYSTALLIS_R20_INVALID           -1
#define CRYSTALLIS_R20_UNAVAILABLE       -2
#define CRYSTALLIS_R20_TABLE_BYTES       4200u
#define CRYSTALLIS_R20_ROWS              42u

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t op_id;
    uint32_t flags;             /* bit 0: record_complete (must be 1) */
    uint64_t namespace_hash;    /* non-zero canonical namespace hash */
    uint64_t generation;        /* non-zero snapshot generation */
    uint64_t current_generation;/* non-zero current generation */
    uint64_t epoch;             /* non-zero snapshot epoch */
    uint64_t current_epoch;     /* non-zero current epoch */
    uint64_t rows;              /* bounded dimension */
    uint64_t cols;              /* bounded dimension */
    uint64_t byte_len;          /* explicit input byte count */
    uint64_t max_byte_len;      /* explicit upper bound */
    uint8_t  lane;              /* must be < 8 for lane ops */
    uint8_t  revoked;           /* 0 = active, non-zero = revoked */
    uint8_t  reserved[6];
} crystallis_snapshot_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t candidate_count;
    uint32_t word_count;        /* must equal (candidate_count + 63) / 64 */
    uint64_t generation;
    uint64_t current_generation;
    uint8_t  global_revoked;
    uint8_t  reserved[7];
    const uint64_t *required;
    const uint64_t *resident;
    const uint64_t *verified;
    const uint64_t *compatible;
    const uint64_t *authorized;
    const uint64_t *revoked;
} crystallis_screen_in_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t eligible_count;
    uint32_t reason_mask;
    uint64_t generation_read;
    uint64_t *out_mask;         /* caller-owned, length >= word_count */
    uint32_t out_mask_words;
    uint32_t reserved;
} crystallis_screen_out_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t op_id;
    uint32_t sub_op;            /* graph op for BYTE_GRAPH_OP */
    uint64_t rows;              /* length for byte ops; rows for DOT_BLOCK */
    uint64_t cols;              /* cols for DOT_BLOCK */
    uint8_t  lane;              /* 0..7 */
    uint8_t  reserved[7];
    const uint8_t *in_a;
    const uint8_t *in_b;        /* optional for LANE_PROJECT */
    const uint8_t *present_a;   /* 1=present, 0=missing; NULL => all present */
    const uint8_t *present_b;   /* 1=present, 0=missing; NULL => all present */
    uint64_t in_a_bytes;
    uint64_t in_b_bytes;
} crystallis_eval_in_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint64_t out_bytes_written;
    uint64_t missing_count;
    uint8_t *out_buf;           /* caller-owned output buffer */
    uint64_t out_buf_cap;
} crystallis_eval_out_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t tariff_version;
    uint32_t veto_active;       /* non-zero => contextual veto blocks switch */
    uint64_t repetitions;       /* n */
    uint64_t saved_checks;      /* saved */
    int64_t  setup_ns;
    int64_t  extra_ns;
    int64_t  hit_cost_ns;
    int64_t  check_cost_ns;
    int64_t  paired_d1_ns;      /* R13 paired advantage 1 */
    int64_t  paired_d2_ns;      /* R13 paired advantage 2 */
    int64_t  probe_cost_ns;     /* P */
    int64_t  migration_cost_ns; /* M */
    int64_t  margin_ns;         /* F safety margin */
    int64_t  uncertainty_ns;    /* F uncertainty budget */
    int64_t  tokens_avoided;    /* separate ledger */
    int64_t  storage_bytes_delta; /* separate ledger */
    int64_t  money_microusd;    /* separate ledger (only if observed) */
    uint8_t  money_observed;    /* 0 = unmeasured, 1 = observed */
    uint8_t  has_committed_history; /* must be 1 for advisory switch */
    uint8_t  reserved[6];
} crystallis_quote_in_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t advice;            /* STAY / SWITCH / UNAVAILABLE */
    uint32_t tariff_version_used;
    uint8_t  theorem_e_strict_win;
    uint8_t  r13_paired_pass;
    uint8_t  reserved[6];
    int64_t  paired_floor_ns;   /* min(d1, d2) */
    int64_t  overhead_total_ns; /* P + M + margin + uncertainty */
    int64_t  net_advantage_ns;  /* n*saved*check - (setup + n*(extra + saved*hit)) */
    int64_t  max_extra_setup_ns;/* net_advantage_ns - 1 if > 0 else 0 */
    int64_t  ledger_time_ns;
    int64_t  ledger_tokens;
    int64_t  ledger_storage_bytes;
    int64_t  ledger_money_microusd;
    uint8_t  ledger_money_observed;
    uint8_t  reserved2[7];
} crystallis_quote_out_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t active_count;
    uint32_t reserved;
    int64_t  net_ns;            /* N */
    int64_t  probe_cost_ns;     /* P */
    int64_t  migration_cost_ns; /* M */
    int64_t  max_active_gross_ns;/* W */
} crystallis_resilience_in_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint8_t  resilient;         /* 1 if active>=2 && N>0 && N+P+M-W>0 */
    uint8_t  reserved[7];
    int64_t  worst_single_deletion_ns; /* N + P + M - W */
} crystallis_resilience_out_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t count;             /* number of signed contributions */
    uint32_t k;                 /* max withdrawals */
    uint32_t pct;               /* retention percentage 1..100 */
    uint32_t reserved;
    const int64_t *contributions_ns; /* length = count */
} crystallis_withdrawal_in_t;

typedef struct {
    uint32_t abi_version;
    uint32_t struct_size;
    uint8_t  qualified;         /* 1 if net>0 && pct*net <= 100*(net - worst) */
    uint8_t  available;         /* 1 if net>0 else 0 */
    uint8_t  reserved[6];
    int64_t  net_ns;
    int64_t  worst_removable_ns;
    int64_t  worst_remaining_ns;
    int32_t  max_safe_k;        /* -1 if unavailable */
    int32_t  reserved2;
} crystallis_withdrawal_out_t;

uint32_t crystallis_abi_version(void);

int32_t crystallis_validate_snapshot(const crystallis_snapshot_t *snap);

int32_t crystallis_screen(
    const crystallis_screen_in_t *in,
    crystallis_screen_out_t *out
);

int32_t crystallis_evaluate(
    const crystallis_eval_in_t *in,
    crystallis_eval_out_t *out
);

int32_t crystallis_quote(
    const crystallis_quote_in_t *in,
    crystallis_quote_out_t *out
);

int32_t crystallis_resilience_gate(
    const crystallis_resilience_in_t *in,
    crystallis_resilience_out_t *out
);

int32_t crystallis_withdrawal_retention(
    const crystallis_withdrawal_in_t *in,
    crystallis_withdrawal_out_t *out
);

/* Exact R20 4,200-byte retention table lookup (Machina-R20 bit-for-bit parity) */
int32_t crystallis_retention_lookup(
    const uint8_t *data,
    uint64_t size,
    uint64_t row,
    uint64_t pct,
    uint64_t k,
    uint64_t epoch,
    uint64_t current,
    uint64_t revoked
);

#ifdef __cplusplus
}
#endif

#endif /* CRYSTALLIS_ABI_H */
