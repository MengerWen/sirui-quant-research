#pragma once
#include "physics.hpp"
#include <cstring>

namespace t0 {

// Full-day causal snapshot row decoded directly from Doris binary wire output.
struct PanelSnapshot {
    I e{}, r{};
    I last = missing, open = missing;
    std::array<I, 2> cancel{missing, missing};    // [0]=cancel_buy_money, [1]=cancel_sell_money
    std::array<I, 2> total_qty{missing, missing}; // [0]=ask_total_qty, [1]=bid_total_qty
    I turnover = missing, volume = missing;
    std::array<Ladder, 2> levels{};               // [0]=ask 1..10, [1]=bid 1..10
    bool operator==(const PanelSnapshot&) const = default;
};

// Compact 15-column full-day flow & top-of-book row for columnar Doris streaming.
struct PanelFlowRow {
    I e{}, r{};
    I last = missing, open = missing;
    std::array<I, 2> cancel{missing, missing};
    std::array<I, 2> total_qty{missing, missing};
    I turnover = missing, volume = missing;
    Level ask1{}, bid1{};
    bool operator==(const PanelFlowRow&) const = default;
};

// 10-level order-book ladder row fetched only at target causal event-time seconds.
struct PanelBookRow {
    I e{}, r{};
    std::array<I, 2> total_qty{missing, missing};
    std::array<Ladder, 2> levels{};
    bool operator==(const PanelBookRow&) const = default;
};

inline constexpr I panel_fetch_start = 564 * minute; // 09:24:00 covers 09:25 auction + 300s pre-09:31
inline constexpr I am_open_ns = 570 * minute;        // 09:30:00
inline constexpr I am_wake_min_ns = 571 * minute;    // 09:31:00
inline constexpr I am_wake_max_ns = 685 * minute;    // 11:25:00
inline constexpr I am_exit_sess_ns = 689 * minute;   // 11:29:00
inline constexpr I am_close_ns = 690 * minute;       // 11:30:00
inline constexpr I pm_open_ns = 780 * minute;        // 13:00:00
inline constexpr I pm_wake_min_ns = 781 * minute;    // 13:01:00
inline constexpr I pm_wake_max_ns = 890 * minute;    // 14:50:00
inline constexpr I pm_exit_sess_ns = 896 * minute;   // 14:56:00
inline constexpr I pm_auction_ns = 897 * minute;     // 14:57:00

inline constexpr std::size_t n_decision_cutoffs = 16;
inline constexpr std::array<I, n_decision_cutoffs> decision_cutoffs{
    (9 * 60 + 31) * minute,  (9 * 60 + 35) * minute,  (9 * 60 + 40) * minute,
    (9 * 60 + 45) * minute,  (9 * 60 + 55) * minute,  (10 * 60 + 5) * minute,
    (10 * 60 + 20) * minute, (10 * 60 + 35) * minute, (10 * 60 + 50) * minute,
    (11 * 60 + 5) * minute,  (11 * 60 + 20) * minute, (13 * 60 + 5) * minute,
    (13 * 60 + 25) * minute, (13 * 60 + 50) * minute, (14 * 60 + 15) * minute,
    (14 * 60 + 35) * minute
};

inline constexpr std::size_t n_exit_horizons = 4; // 0:+15m, 1:+30m, 2:+60m, 3:session(11:29/14:56)
inline constexpr std::array<I, 3> horizon_deltas_ns{15 * minute, 30 * minute, 60 * minute};

// Deterministic continuous-trading exit decision clock for any decision time t_dec.
// Guarantees t_dec + 60s < exit_decision_ns(t_dec, h) and (exit, exit+60s] inside continuous trading.
inline I exit_decision_ns(I t_dec, std::size_t h) {
    require(h < n_exit_horizons, "invalid exit horizon index");
    const bool is_am = t_dec < am_close_ns;
    require((is_am && t_dec >= am_open_ns && t_dec <= am_wake_max_ns) ||
            (!is_am && t_dec >= pm_open_ns && t_dec <= pm_wake_max_ns),
            "decision timestamp outside admissible continuous-auction bounds");
    if (h == 3) return is_am ? am_exit_sess_ns : pm_exit_sess_ns;
    const I delta = horizon_deltas_ns[h];
    if (is_am) {
        const I raw = t_dec + delta;
        if (raw <= am_exit_sess_ns) return raw;
        if (raw <= am_close_ns) return am_exit_sess_ns;
        return std::min(pm_exit_sess_ns, pm_open_ns + (raw - am_close_ns));
    }
    return std::min(pm_exit_sess_ns, t_dec + delta);
}

inline std::uint8_t nearest_diurnal_slot(I t_dec) {
    const bool is_am = t_dec < am_close_ns;
    const std::size_t first = is_am ? 0 : 11;
    const std::size_t last = is_am ? 11 : n_decision_cutoffs;
    std::size_t best = first;
    I best_dist = std::abs(t_dec - decision_cutoffs[first]);
    for (std::size_t k = first + 1; k < last; ++k) {
        const I d = std::abs(t_dec - decision_cutoffs[k]);
        if (d < best_dist) {
            best_dist = d;
            best = k;
        }
    }
    return static_cast<std::uint8_t>(best);
}

// State bitmasks for PanelRow::state_flags
inline constexpr std::uint8_t flag_book_valid = 1u << 0;
inline constexpr std::uint8_t flag_is_st = 1u << 1;
inline constexpr std::uint8_t flag_l1_halted = 1u << 2;
inline constexpr std::uint8_t flag_entry_1m_buy_locked = 1u << 3;
inline constexpr std::uint8_t flag_entry_1m_sell_locked = 1u << 4;

// Trigger bitmasks for PanelRow::trigger_kind (0 = fixed grid cutoff)
inline constexpr std::uint8_t trig_grid = 0u;
inline constexpr std::uint8_t trig_wake_turnover = 1u << 0;
inline constexpr std::uint8_t trig_wake_cancel = 1u << 1;
inline constexpr std::uint8_t trig_wake_l10_imb = 1u << 2;

// Fixed-layout 224-byte binary record emitted per (stock, decision_point).
// Zero raw 3s snapshot rows ever leave memory; only decision/wakeup & exit points are emitted.
struct alignas(8) PanelRow {
    std::int64_t decision_at_ns{};
    std::int64_t max_feature_available_at_ns{};
    std::uint32_t code_idx{};
    std::uint8_t market_board{}; // 0="60", 1="688", 2="00", 3="300"
    std::uint8_t trigger_kind{}; // 0=grid, >0=R-clock wakeup bitmask
    std::uint8_t slot_id{};      // 0..15 diurnal slot index
    std::uint8_t state_flags{};  // flag_* bitmask
    std::uint16_t exit_lock_flags{}; // bits [2*h, 2*h+1] = (buy_locked, sell_locked) for h=0..3, bits [8,9] = 14:56
    std::uint16_t reserved_pad{};
    std::uint32_t reserved_pad2{};

    // Pre-decision causal state (<= decision_at_ns)
    float pre_bid1{};
    float pre_ask1{};
    float turnover_1m_rmb{};
    float turnover_3m_rmb{};
    float last_price{};

    // 22 causal snapshot features (<= decision_at_ns)
    float snap_l1_imb{};
    float snap_l3_imb{};
    float snap_l5_imb{};
    float snap_l10_imb{};
    float snap_book_slope_buy{};
    float snap_book_slope_sell{};
    float snap_total_qty_overhang{};
    float snap_microprice_dev_bp{};
    float snap_spread_bp{};
    float snap_flow_signed_15s{};
    float snap_flow_signed_60s{};
    float snap_flow_signed_300s{};
    float snap_cancel_asym_15s{};
    float snap_cancel_asym_60s{};
    float dist_to_limit_up_bp{};
    float dist_to_limit_down_bp{};
    float ret_1m_bp{};
    float ret_3m_bp{};
    float ret_5m_bp{};
    float ret_15m_bp{};
    float ret_from_open_bp{};
    float vwap_dev_1m_bp{};

    // Post-decision next-1m execution window (decision_at_ns, decision_at_ns + 60s]
    float entry_1m_vwap{};
    float entry_1m_volume{};

    // 4 exit horizons (+15m, +30m, +60m, session 11:29/14:56): causal exit book & next-1m VWAP/vol
    std::array<float, n_exit_horizons> exit_bid1{};
    std::array<float, n_exit_horizons> exit_ask1{};
    std::array<float, n_exit_horizons> exit_vwap_1m{};
    std::array<float, n_exit_horizons> exit_vol_1m{};

    // Full-day 14:56 close causal quote for same-day afternoon F5 unsealing & mark
    float close_1456_bid1{};
    float close_1456_ask1{};
};
static_assert(sizeof(PanelRow) == 224, "PanelRow binary ABI size changed");

struct PanelDiag {
    U raw_rows{};
    U r_null_dropped{};
    U r_other_day_dropped{};
    U stale_oop_dropped{};
    U r_frontier_rows{};
    U e_clean_rows{};
    U e_conflicts{};
    U r_conflicts{};
    U volume_resets{};
    U grid_rows{};
    U wakeup_rows{};
    U wakeup_turnover{};
    U wakeup_cancel{};
    U wakeup_l10_imb{};
};

std::uint8_t encode_market_board(View code);

std::vector<std::pair<int, int>> fixed_grid_book_windows();

bool in_book_intervals(int sec_e, std::span<const std::pair<int, int>> intervals);

std::vector<std::pair<int, int>> exact_second_intervals(std::vector<int> seconds);

void collect_needed_book_seconds(const Stock& stock, bool l1_halted,
                                 const std::vector<PanelFlowRow>& flow_rows,
                                 std::span<const std::pair<int, int>> covered_windows,
                                 std::vector<int>& out_extra_seconds);

void extract_stock_panel_split(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                               const std::vector<PanelFlowRow>& flow_rows,
                               const std::vector<PanelBookRow>& book_rows,
                               std::vector<PanelRow>& out_rows, PanelDiag& diag);

void extract_stock_panel(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                         std::vector<PanelSnapshot>& raw_rows,
                         std::vector<PanelRow>& out_rows, PanelDiag& diag);

} // namespace t0
