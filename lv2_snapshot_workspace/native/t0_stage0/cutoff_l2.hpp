#pragma once
#include "reader.hpp"
#include <cstddef>

namespace t0 {

// Fixed-layout 48-byte binary record emitted per (stock, decision_at_ns).
// Preserves exact 48B ABI; trigger_kind occupies byte 22 (0=grid, >0=Snap v4 wakeup bitmask).
// Non-covered windows NEVER receive cross-window values; valid_mask=0 / NaN.
struct alignas(8) CutoffL2Row {
    std::int64_t decision_at_ns{};
    std::int64_t max_l2_available_at_ns{};
    std::uint32_t code_idx{};
    std::uint8_t slot_id{};      // 0..17 causal diurnal slot index
    std::uint8_t valid_mask{};   // 1 if >=1 valid causal L2 event existed in pre-60s/75s window, 0 otherwise
    std::uint8_t trigger_kind{}; // 0=grid, >0=Snap v4 wakeup bitmask (v2 leaves 0)
    std::uint8_t reserved_pad{};
    float l2_pre60s_parent_order_net_buy_ratio{};
    float l2_pre60s_parent_order_concentration_top5{};
    float l2_pre60s_cancel_age_lt1s_limit_spoof_share{};
    float l2_pre60s_cancel_age_gt10s_collapse_asym{};
    float l2_pre60s_active_sweep_minus_passive_asym{};
    std::uint32_t tail_pad{};
};
static_assert(sizeof(CutoffL2Row) == 48, "CutoffL2Row binary ABI size changed");
static_assert(offsetof(CutoffL2Row, trigger_kind) == 22, "CutoffL2Row trigger_kind offset mismatch");

struct L2DecisionTarget {
    I decision_at_ns{};
    std::uint8_t slot_id{};
    std::uint8_t trigger_kind{};
};

struct CutoffL2Diag {
    U raw_orders{};
    U raw_trades{};
    U raw_cancels{};
    U r_null_or_other_dropped{};
    U r_late_dropped{};
    U xshg_cushion_dropped{};
    U xshg_active_parents_reconstructed{};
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

void extract_stock_l2_windows(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                              std::span<const L2DecisionTarget> targets,
                              const std::vector<CutoffL2Event>& orders,
                              const std::vector<CutoffL2Event>& trades,
                              const std::vector<CutoffL2Event>& cancels,
                              std::vector<CutoffL2Row>& out_rows,
                              CutoffL2Diag& diag);

void extract_stock_cutoff_l2(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                             const std::vector<CutoffL2Event>& orders,
                             const std::vector<CutoffL2Event>& trades,
                             const std::vector<CutoffL2Event>& cancels,
                             std::vector<CutoffL2Row>& out_rows,
                             CutoffL2Diag& diag);

} // namespace t0
