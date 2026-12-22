#pragma once
#include "reader.hpp"

namespace t0 {

// Fixed-layout 48-byte binary record emitted per (stock, fixed cutoff slot 0..17) for Phase 2 L2 features.
// Non-covered wakeup rows NEVER receive cross-cutoff values; Python explicitly sets valid_mask=0 / NaN.
struct alignas(8) CutoffL2Row {
    std::int64_t decision_at_ns{};
    std::int64_t max_l2_available_at_ns{};
    std::uint32_t code_idx{};
    std::uint8_t slot_id{};    // 0..17 fixed cutoff index
    std::uint8_t valid_mask{}; // 1 if >=1 valid causal L2 event existed in pre-60s window, 0 otherwise
    std::uint16_t reserved_pad{};
    float l2_pre60s_parent_order_net_buy_ratio{};
    float l2_pre60s_parent_order_concentration_top5{};
    float l2_pre60s_cancel_age_lt1s_limit_spoof_share{};
    float l2_pre60s_cancel_age_gt10s_collapse_asym{};
    float l2_pre60s_active_sweep_minus_passive_asym{};
    std::uint32_t tail_pad{};
};
static_assert(sizeof(CutoffL2Row) == 48, "CutoffL2Row binary ABI size changed");

struct CutoffL2Diag {
    U raw_orders{};
    U raw_trades{};
    U raw_cancels{};
    U r_null_or_other_dropped{};
    U r_late_dropped{};
    U non_limit_orders_stripped{};
    U fak_or_market_cancels_stripped{};
    U matched_limit_cancels{};
    U lt1s_limit_spoof_cancels{};
    U matched_gt10s_cancels{};
    U prewindow_gt15s_cancels{};
    U active_sweeps_count{};
    U valid_slot_rows{};
    U empty_slot_rows{};
    I max_l2_e_ns{0};
};

void extract_stock_cutoff_l2(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                             const std::vector<CutoffL2Event>& orders,
                             const std::vector<CutoffL2Event>& trades,
                             const std::vector<CutoffL2Event>& cancels,
                             std::vector<CutoffL2Row>& out_rows,
                             CutoffL2Diag& diag);

} // namespace t0
