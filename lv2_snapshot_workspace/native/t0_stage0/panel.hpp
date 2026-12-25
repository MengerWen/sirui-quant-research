#pragma once
#include "physics.hpp"
#include <cstddef>
#include <cstring>
#include <limits>
#include <type_traits>
#include <unordered_map>

namespace t0 {

// Full-day causal snapshot row decoded directly from Doris wire output.
struct PanelSnapshot {
    I e{}, r{};
    I last = missing, open = missing;
    std::array<I, 2> total_qty{missing, missing}; // [0]=ask_total_qty, [1]=bid_total_qty
    I turnover = missing, volume = missing;
    std::array<Ladder, 2> levels{};               // [0]=ask 1..10, [1]=bid 1..10
    bool operator==(const PanelSnapshot&) const = default;
};

// Lightweight causal snapshot row for 159xxx reference ETFs (strictly is_reference_etf=true; never candidate rows).
struct EtfSnapshot {
    I e{}, r{};
    I ask1 = missing, bid1 = missing;
    I ask1_qty = missing, bid1_qty = missing;
    bool operator==(const EtfSnapshot&) const = default;
};

struct EtfCausalPoint {
    I eff{};
    I e{};
    double mid{};
};

struct EtfRefSeries {
    std::string code;
    std::vector<EtfCausalPoint> points;
};

// Strictly causal reference-only ETF container (159xxx SZSE ETFs).
// Every ETF lookup enforces eff = max(e_etf, r_etf) <= t_dec.
struct EtfRefContext {
    std::vector<EtfRefSeries> broad_main;     // liquid broad 159xxx ETFs for Main board ("00")
    std::vector<EtfRefSeries> broad_chinext;  // liquid broad 159xxx ETFs for ChiNext board ("300")
    std::unordered_map<std::string, EtfRefSeries> by_code;
};

inline constexpr I panel_fetch_start = 555 * minute; // 09:15:00 captures 09:15-09:25 virtual opening call auction
inline constexpr I auc_seg1_start_ns = 555 * minute; // 09:15:00 revocable opening auction start
inline constexpr I auc_seg1_end_ns = 560 * minute;   // 09:20:00 revocable -> irrevocable boundary
inline constexpr I auc_seg2_end_ns = 565 * minute;   // 09:25:00 opening auction clearing boundary
inline constexpr I am_open_ns = 570 * minute;        // 09:30:00 continuous auction start
inline constexpr I am_wake_min_ns = 571 * minute;    // 09:31:00
inline constexpr I am_wake_max_ns = 685 * minute;    // 11:25:00
inline constexpr I am_exit_sess_ns = 689 * minute;   // 11:29:00
inline constexpr I am_close_ns = 690 * minute;       // 11:30:00
inline constexpr I pm_open_ns = 780 * minute;        // 13:00:00
inline constexpr I pm_wake_min_ns = 781 * minute;    // 13:01:00
inline constexpr I pm_wake_max_ns = 895 * minute;    // 14:55:00 (53_700_000_000_000 ns; continuous exit <= 14:56:00)
inline constexpr I open5m_timely_cutoff_ns = 575 * minute + 5 * sec; // 09:35:05 R-clock timeliness cutoff
inline constexpr I pm_exit_sess_ns = 896 * minute;   // 14:56:00
inline constexpr I pm_auction_ns = 897 * minute;     // 14:57:00 strict exclusive upper bound for continuous trading

inline constexpr std::size_t n_decision_cutoffs = 18;
inline constexpr std::array<I, n_decision_cutoffs> decision_cutoffs{
    (9 * 60 + 31) * minute,  (9 * 60 + 35) * minute,  (9 * 60 + 40) * minute,
    (9 * 60 + 45) * minute,  (9 * 60 + 55) * minute,  (10 * 60 + 5) * minute,
    (10 * 60 + 20) * minute, (10 * 60 + 35) * minute, (10 * 60 + 50) * minute,
    (11 * 60 + 5) * minute,  (11 * 60 + 20) * minute, (13 * 60 + 5) * minute,
    (13 * 60 + 25) * minute, (13 * 60 + 50) * minute, (14 * 60 + 15) * minute,
    (14 * 60 + 35) * minute, (14 * 60 + 45) * minute, (14 * 60 + 50) * minute
};

// v5 19-slot decision grid: inserts the 09:35:05 R-clock opening anchor slot between 09:35:00 and 09:40:00.
inline constexpr std::size_t n_decision_cutoffs_v5 = 19;
inline constexpr std::uint8_t opening_anchor_slot_v5_id = 2;
inline constexpr std::array<I, n_decision_cutoffs_v5> decision_cutoffs_v5{
    (9 * 60 + 31) * minute,  (9 * 60 + 35) * minute,  open5m_timely_cutoff_ns,
    (9 * 60 + 40) * minute,  (9 * 60 + 45) * minute,  (9 * 60 + 55) * minute,
    (10 * 60 + 5) * minute,  (10 * 60 + 20) * minute, (10 * 60 + 35) * minute,
    (10 * 60 + 50) * minute, (11 * 60 + 5) * minute,  (11 * 60 + 20) * minute,
    (13 * 60 + 5) * minute,  (13 * 60 + 25) * minute, (13 * 60 + 50) * minute,
    (14 * 60 + 15) * minute, (14 * 60 + 35) * minute, (14 * 60 + 45) * minute,
    (14 * 60 + 50) * minute
};

// 6 exit horizons: 0:+3m, 1:+5m, 2:+15m, 3:+30m, 4:+60m, 5:session_end(11:29/14:56)
inline constexpr std::size_t n_exit_horizons = 6;
inline constexpr std::array<I, 5> horizon_deltas_ns{
    3 * minute, 5 * minute, 15 * minute, 30 * minute, 60 * minute
};

// Deterministic continuous-trading exit decision clock for any decision time t_dec.
// Guarantees t_dec + 60s <= exit_decision_ns(t_dec, h) (strict < for t_dec < 14:55:00; non-overlapping at 14:55:00)
// and continuous exit window strictly < 14:57:00.000.
inline I exit_decision_ns(I t_dec, std::size_t h) {
    require(h < n_exit_horizons, "invalid exit horizon index");
    const bool is_am = t_dec < am_close_ns;
    require((is_am && t_dec >= am_open_ns && t_dec <= am_wake_max_ns) ||
            (!is_am && t_dec >= pm_open_ns && t_dec <= pm_wake_max_ns),
            "decision timestamp outside admissible continuous-auction bounds");
    if (h == 5) return is_am ? am_exit_sess_ns : pm_exit_sess_ns;
    const I delta = horizon_deltas_ns[h];
    if (is_am) {
        const I raw = t_dec + delta;
        if (raw <= am_exit_sess_ns) return raw;
        if (raw <= am_close_ns) return am_exit_sess_ns;
        return std::min(pm_exit_sess_ns, pm_open_ns + (raw - am_close_ns));
    }
    return std::min(pm_exit_sess_ns, t_dec + delta);
}

// Strictly causal backward diurnal slot lookup for v5 19-slot grid (incl. 09:35:05 at slot 2).
inline std::uint8_t nearest_diurnal_slot_v5(I t_dec) {
    std::size_t best = 0;
    for (std::size_t k = 1; k < n_decision_cutoffs_v5; ++k) {
        if (decision_cutoffs_v5[k] <= t_dec) {
            best = k;
        } else {
            break;
        }
    }
    return static_cast<std::uint8_t>(best);
}

// Strictly causal backward diurnal slot lookup: largest cutoff <= t_dec (09:30..09:31 clamped to 0).
inline std::uint8_t nearest_diurnal_slot(I t_dec) {
    std::size_t best = 0;
    for (std::size_t k = 1; k < n_decision_cutoffs; ++k) {
        if (decision_cutoffs[k] <= t_dec) {
            best = k;
        } else {
            break;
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
inline constexpr std::uint8_t flag_entry_next_buy_locked = 1u << 5;
inline constexpr std::uint8_t flag_entry_next_sell_locked = 1u << 6;
inline constexpr std::uint8_t flag_open5m_rclock_timely = 1u << 7; // 0x80: >=09:35:05 & timely [09:30,09:35] R-clock

// Exit lock bit shifts inside uint32_t PanelRow::exit_lock_flags (28 bits used, zero 16-bit overflow):
//   bits [0..11]  : 1m-exec (buy_locked, sell_locked) for horizons h=0..5
//   bits [12..13] : 14:56 close 1m-exec (buy_locked, sell_locked)
//   bits [14..25] : causal_next_snap_taker (buy_locked, sell_locked) for horizons h=0..5
//   bits [26..27] : 14:56 close causal_next_snap_taker (buy_locked, sell_locked)
inline constexpr std::uint32_t exit_1m_buy_bit(std::size_t h) { return 1u << (2u * h); }
inline constexpr std::uint32_t exit_1m_sell_bit(std::size_t h) { return 1u << (2u * h + 1u); }
inline constexpr std::uint32_t close_1456_1m_buy_bit = 1u << 12u;
inline constexpr std::uint32_t close_1456_1m_sell_bit = 1u << 13u;
inline constexpr std::uint32_t exit_next_buy_bit(std::size_t h) { return 1u << (14u + 2u * h); }
inline constexpr std::uint32_t exit_next_sell_bit(std::size_t h) { return 1u << (14u + 2u * h + 1u); }
inline constexpr std::uint32_t close_1456_next_buy_bit = 1u << 26u;
inline constexpr std::uint32_t close_1456_next_sell_bit = 1u << 27u;

// Trigger bitmasks for PanelRow::trigger_kind (0 = fixed grid cutoff)
inline constexpr std::uint8_t trig_grid = 0u;
inline constexpr std::uint8_t trig_wake_turnover = 1u << 0;
inline constexpr std::uint8_t trig_wake_cancel = 1u << 1;      // Legacy v2/v3 alias
inline constexpr std::uint8_t trig_wake_price_pulse = 1u << 1; // v4: board-stratified 3s mid price pulse
inline constexpr std::uint8_t trig_wake_l10_imb = 1u << 2;
inline constexpr std::uint8_t trig_offensive_mask = 0x07u;

// Independent defensive 3s risk wakeup bitmasks (PanelRowV3 only; uint8 mask 0x38)
inline constexpr std::uint8_t trig_def_near_limit = 1u << 3;
inline constexpr std::uint8_t trig_def_adverse_30s = 1u << 4;
inline constexpr std::uint8_t trig_def_depth_collapse = 1u << 5;
inline constexpr std::uint8_t trig_defensive_mask = 0x38u;

// Sentinel distance (bp) for stocks without daily price limits (e.g. first 5 trading days of IPO).
inline constexpr float no_limit_dist_bp = 20000.0f;

// Standard taker sweep notional for causal_next_snap_taker 10-level order-book sweep (RMB).
inline constexpr double taker_sweep_notional_rmb = 100'000.0;

// Fixed-layout 400-byte binary record emitted per (stock, decision_point).
// Zero raw 3s snapshot rows ever leave memory; only decision/wakeup & exit points are emitted.
struct alignas(8) PanelRow {
    std::int64_t decision_at_ns{};
    std::int64_t max_feature_available_at_ns{};
    std::int64_t entry_next_snap_avail_ns{};
    std::uint32_t code_idx{};
    std::uint32_t exit_lock_flags{};
    std::uint8_t market_board{}; // 0="60", 1="688", 2="00", 3="300"
    std::uint8_t trigger_kind{}; // 0=grid, >0=R-clock wakeup bitmask
    std::uint8_t slot_id{};      // 0..17 causal diurnal slot index
    std::uint8_t state_flags{};  // flag_* bitmask
    std::uint32_t reserved_pad{};

    // Pre-decision causal state (<= decision_at_ns)
    float pre_bid1{};
    float pre_ask1{};
    float turnover_1m_rmb{};
    float turnover_3m_rmb{};
    float last_price{};

    // 20 base causal snapshot features (<= decision_at_ns; dead 100%-NULL snap_cancel_* removed)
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
    float dist_to_limit_up_bp{};
    float dist_to_limit_down_bp{};
    float ret_1m_bp{};
    float ret_3m_bp{};
    float ret_5m_bp{};
    float ret_15m_bp{};
    float ret_from_open_bp{};
    float vwap_dev_1m_bp{};

    // 4 opening auction two-segment virtual frame features (09:15-09:25, strictly isolated from >=09:25 L2)
    float auc_0915_0920_virtual_drift_bp{};
    float auc_0920_0925_irrevocable_drift_bp{};
    float auc_two_seg_divergence_bp{};
    float auc_0925_unmatched_imbalance_ratio{};

    // 3 strictly causal 159xxx ETF R-clock lead-lag features (max(e_etf, r_etf) <= decision_at_ns)
    float etf_159_broad_rclock_lead_15s_bp{};
    float etf_159_broad_rclock_lead_60s_bp{};
    float etf_159_sector_rclock_lead_60s_bp{};

    // Post-decision execution anchors: next-1m VWAP/vol + t0+3s causal_next_snap_taker (e>t_dec && r>t_dec)
    float entry_1m_vwap{};
    float entry_1m_volume{};
    float entry_next_snap_bid1{};
    float entry_next_snap_ask1{};
    float entry_buy_sweep_extra_bp{};
    float entry_sell_sweep_extra_bp{};

    // 6 exit horizons (+3m, +5m, +15m, +30m, +60m, session_end):
    // causal pre-exit quotes, next-1m VWAP/vol, and causal_next_snap_taker L1 + 10-level sweep extra bp
    std::array<float, n_exit_horizons> exit_bid1{};
    std::array<float, n_exit_horizons> exit_ask1{};
    std::array<float, n_exit_horizons> exit_vwap_1m{};
    std::array<float, n_exit_horizons> exit_vol_1m{};
    std::array<float, n_exit_horizons> exit_next_bid1{};
    std::array<float, n_exit_horizons> exit_next_ask1{};
    std::array<float, n_exit_horizons> exit_next_buy_sweep_extra_bp{};
    std::array<float, n_exit_horizons> exit_next_sell_sweep_extra_bp{};

    // Full-day 14:56 close causal quotes (pre-exit & next-snap) for same-day afternoon F5 unsealing & mark
    float close_1456_bid1{};
    float close_1456_ask1{};
    float close_1456_next_bid1{};
    float close_1456_next_ask1{};
};
static_assert(sizeof(PanelRow) == 400, "PanelRow v2 binary ABI size changed");

// Fixed-layout 416-byte binary record for Snap v3 (preserves exact 400B PanelRow prefix + 4 float32 L10 depth columns).
struct alignas(8) PanelRowV3 {
    std::int64_t decision_at_ns{};
    std::int64_t max_feature_available_at_ns{};
    std::int64_t entry_next_snap_avail_ns{};
    std::uint32_t code_idx{};
    std::uint32_t exit_lock_flags{};
    std::uint8_t market_board{};
    std::uint8_t trigger_kind{};
    std::uint8_t slot_id{};
    std::uint8_t state_flags{};
    std::uint32_t reserved_pad{};

    float pre_bid1{};
    float pre_ask1{};
    float turnover_1m_rmb{};
    float turnover_3m_rmb{};
    float last_price{};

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
    float dist_to_limit_up_bp{};
    float dist_to_limit_down_bp{};
    float ret_1m_bp{};
    float ret_3m_bp{};
    float ret_5m_bp{};
    float ret_15m_bp{};
    float ret_from_open_bp{};
    float vwap_dev_1m_bp{};

    float auc_0915_0920_virtual_drift_bp{};
    float auc_0920_0925_irrevocable_drift_bp{};
    float auc_two_seg_divergence_bp{};
    float auc_0925_unmatched_imbalance_ratio{};

    float etf_159_broad_rclock_lead_15s_bp{};
    float etf_159_broad_rclock_lead_60s_bp{};
    float etf_159_sector_rclock_lead_60s_bp{};

    float entry_1m_vwap{};
    float entry_1m_volume{};
    float entry_next_snap_bid1{};
    float entry_next_snap_ask1{};
    float entry_buy_sweep_extra_bp{};
    float entry_sell_sweep_extra_bp{};

    std::array<float, n_exit_horizons> exit_bid1{};
    std::array<float, n_exit_horizons> exit_ask1{};
    std::array<float, n_exit_horizons> exit_vwap_1m{};
    std::array<float, n_exit_horizons> exit_vol_1m{};
    std::array<float, n_exit_horizons> exit_next_bid1{};
    std::array<float, n_exit_horizons> exit_next_ask1{};
    std::array<float, n_exit_horizons> exit_next_buy_sweep_extra_bp{};
    std::array<float, n_exit_horizons> exit_next_sell_sweep_extra_bp{};

    float close_1456_bid1{};
    float close_1456_ask1{};
    float close_1456_next_bid1{};
    float close_1456_next_ask1{};

    // Appended Snap v3 10-level RMB notional depths (bytes 400..415)
    float pre_d10_ask_rmb{};        // <= decision_at_ns causal R-clock ask L10 depth (0.0 if invalid/empty)
    float pre_d10_bid_rmb{};        // <= decision_at_ns causal R-clock bid L10 depth (0.0 if invalid/empty)
    float entry_next_d10_ask_rmb{}; // strictly post (e>t_dec && r>t_dec) calibration/diagnostic only
    float entry_next_d10_bid_rmb{}; // strictly post (e>t_dec && r>t_dec) calibration/diagnostic only
};
static_assert(sizeof(PanelRowV3) == 416, "PanelRowV3 binary ABI size must be 416 bytes");
static_assert(offsetof(PanelRowV3, pre_d10_ask_rmb) == sizeof(PanelRow), "PanelRowV3 prefix drifted from PanelRow");
static_assert(offsetof(PanelRowV3, pre_d10_bid_rmb) == 404, "PanelRowV3 pre_d10_bid_rmb offset mismatch");
static_assert(offsetof(PanelRowV3, entry_next_d10_ask_rmb) == 408, "PanelRowV3 entry_next_d10_ask_rmb offset mismatch");
static_assert(offsetof(PanelRowV3, entry_next_d10_bid_rmb) == 412, "PanelRowV3 entry_next_d10_bid_rmb offset mismatch");
static_assert(std::is_trivially_copyable_v<PanelRowV3> && std::is_standard_layout_v<PanelRowV3>,
              "PanelRowV3 must remain standard-layout trivially copyable");

// Per-stock causal <= T-1 priors supplied via daily request JSON for PanelRowV4.
struct PanelV4StockPriors {
    double prev_close_px{0.0};
    double prior_t3m_rmb{0.0};
};

// Fixed-layout 448-byte binary record for Snap v4 (exact 416B PanelRowV3 prefix + 8 float32 columns).
struct alignas(8) PanelRowV4 {
    std::int64_t decision_at_ns{};
    std::int64_t max_feature_available_at_ns{};
    std::int64_t entry_next_snap_avail_ns{};
    std::uint32_t code_idx{};
    std::uint32_t exit_lock_flags{};
    std::uint8_t market_board{};
    std::uint8_t trigger_kind{};
    std::uint8_t slot_id{};
    std::uint8_t state_flags{};
    std::uint32_t reserved_pad{};

    float pre_bid1{};
    float pre_ask1{};
    float turnover_1m_rmb{};
    float turnover_3m_rmb{};
    float last_price{};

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
    float dist_to_limit_up_bp{};
    float dist_to_limit_down_bp{};
    float ret_1m_bp{};
    float ret_3m_bp{};
    float ret_5m_bp{};
    float ret_15m_bp{};
    float ret_from_open_bp{};
    float vwap_dev_1m_bp{};

    float auc_0915_0920_virtual_drift_bp{};
    float auc_0920_0925_irrevocable_drift_bp{};
    float auc_two_seg_divergence_bp{};
    float auc_0925_unmatched_imbalance_ratio{};

    float etf_159_broad_rclock_lead_15s_bp{};
    float etf_159_broad_rclock_lead_60s_bp{};
    float etf_159_sector_rclock_lead_60s_bp{};

    float entry_1m_vwap{};
    float entry_1m_volume{};
    float entry_next_snap_bid1{};
    float entry_next_snap_ask1{};
    float entry_buy_sweep_extra_bp{};
    float entry_sell_sweep_extra_bp{};

    std::array<float, n_exit_horizons> exit_bid1{};
    std::array<float, n_exit_horizons> exit_ask1{};
    std::array<float, n_exit_horizons> exit_vwap_1m{};
    std::array<float, n_exit_horizons> exit_vol_1m{};
    std::array<float, n_exit_horizons> exit_next_bid1{};
    std::array<float, n_exit_horizons> exit_next_ask1{};
    std::array<float, n_exit_horizons> exit_next_buy_sweep_extra_bp{};
    std::array<float, n_exit_horizons> exit_next_sell_sweep_extra_bp{};

    float close_1456_bid1{};
    float close_1456_ask1{};
    float close_1456_next_bid1{};
    float close_1456_next_ask1{};

    float pre_d10_ask_rmb{};
    float pre_d10_bid_rmb{};
    float entry_next_d10_ask_rmb{};
    float entry_next_d10_bid_rmb{};

    // Appended Snap v4 fields (bytes 416..447, 8-byte aligned)
    float pre_buy_sweep_25k_bp{};
    float pre_buy_sweep_100k_bp{};
    float pre_sell_sweep_25k_bp{};
    float pre_sell_sweep_100k_bp{};
    float open_gap_rclock_bp{};
    float rclock_5m_upper_wick_ratio{};
    float rclock_5m_lower_wick_ratio{};
    float rclock_5m_turn_surge_ratio{};
};
static_assert(sizeof(PanelRowV4) == 448, "PanelRowV4 binary ABI size must be 448 bytes");
static_assert(offsetof(PanelRowV4, pre_d10_ask_rmb) == 400, "PanelRowV4 prefix drifted from PanelRowV3");
static_assert(offsetof(PanelRowV4, pre_buy_sweep_25k_bp) == 416, "PanelRowV4 pre_buy_sweep_25k_bp offset mismatch");
static_assert(offsetof(PanelRowV4, pre_buy_sweep_100k_bp) == 420, "PanelRowV4 pre_buy_sweep_100k_bp offset mismatch");
static_assert(offsetof(PanelRowV4, pre_sell_sweep_25k_bp) == 424, "PanelRowV4 pre_sell_sweep_25k_bp offset mismatch");
static_assert(offsetof(PanelRowV4, pre_sell_sweep_100k_bp) == 428, "PanelRowV4 pre_sell_sweep_100k_bp offset mismatch");
static_assert(offsetof(PanelRowV4, open_gap_rclock_bp) == 432, "PanelRowV4 open_gap_rclock_bp offset mismatch");
static_assert(offsetof(PanelRowV4, rclock_5m_upper_wick_ratio) == 436, "PanelRowV4 rclock_5m_upper_wick_ratio offset mismatch");
static_assert(offsetof(PanelRowV4, rclock_5m_lower_wick_ratio) == 440, "PanelRowV4 rclock_5m_lower_wick_ratio offset mismatch");
static_assert(offsetof(PanelRowV4, rclock_5m_turn_surge_ratio) == 444, "PanelRowV4 rclock_5m_turn_surge_ratio offset mismatch");
static_assert(std::is_trivially_copyable_v<PanelRowV4> && std::is_standard_layout_v<PanelRowV4>,
              "PanelRowV4 must remain standard-layout trivially copyable");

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
    U wakeup_price_pulse{};
    U wakeup_l10_imb{};
    U wakeup_off_rows{};
    U wakeup_def_rows{};
    U wakeup_def_only_rows{};
    U wakeup_merged_off_def_rows{};
    U wakeup_def_near_limit{};
    U wakeup_def_adverse_30s{};
    U wakeup_def_depth_collapse{};
    U open5m_timely_stocks{};
    U open5m_untimely_stocks{};
    U thin_book_unlocked_buy_entries{};
    U thin_book_unlocked_sell_entries{};
    U thin_book_unlocked_nonzero_extra_bp{};
    U closing_auction_frames_excluded{};
    U auc_virtual_frames_used{};
    U next_snap_found_count{};
    U next_snap_locf_count{};
    U next_snap_locked_count{};
    U next_snap_e_le_tdec_skipped{};
    U next_snap_r_le_tdec_skipped{};
    U missing_snapshot_positive_l1_stocks{};
    I max_cont_exec_e_ns{0};
    I max_next_snap_e_ns{0};
    I next_snap_min_e_minus_tdec_ns{std::numeric_limits<I>::max()};
    I next_snap_min_r_minus_tdec_ns{std::numeric_limits<I>::max()};
};

std::uint8_t encode_market_board(View code);

// Build strictly causal R-clock mid-price series from raw 159xxx ETF snapshots (e in [09:25, 14:57)).
EtfRefSeries build_etf_ref_series(const std::string& code, const std::vector<EtfSnapshot>& raw_rows);

void extract_stock_panel(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                         const std::vector<PanelSnapshot>& raw_rows,
                         std::vector<PanelRow>& out_rows, PanelDiag& diag,
                         const EtfRefContext* etf_ctx = nullptr,
                         View sector_etf_code = {});

void extract_stock_panel_v3(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                            const std::vector<PanelSnapshot>& raw_rows,
                            std::vector<PanelRowV3>& out_rows, PanelDiag& diag,
                            const EtfRefContext* etf_ctx = nullptr,
                            View sector_etf_code = {});

void extract_stock_panel_v4(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                            const std::vector<PanelSnapshot>& raw_rows,
                            std::vector<PanelRowV4>& out_rows, PanelDiag& diag,
                            const EtfRefContext* etf_ctx = nullptr,
                            View sector_etf_code = {},
                            const PanelV4StockPriors* priors = nullptr);

// v5 19-slot extractor: preserves PanelRowV4 ABI while emitting 09:35:05 at slot 2.
void extract_stock_panel_v5(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                            const std::vector<PanelSnapshot>& raw_rows,
                            std::vector<PanelRowV4>& out_rows, PanelDiag& diag,
                            const EtfRefContext* etf_ctx = nullptr,
                            View sector_etf_code = {},
                            const PanelV4StockPriors* priors = nullptr);

} // namespace t0
