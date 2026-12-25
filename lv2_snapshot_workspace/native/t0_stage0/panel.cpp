#include "panel.hpp"
#include <algorithm>
#include <cmath>
#include <deque>
#include <limits>

namespace t0 {
namespace {

constexpr float qnan_f() { return std::numeric_limits<float>::quiet_NaN(); }

constexpr std::size_t max_wakeups_per_stock_day = 12;
constexpr I wake_cooldown_ns = 180 * sec;
constexpr std::size_t max_def_wakeups_per_stock_day = 5;
constexpr I def_cooldown_ns = 180 * sec;
constexpr I def_urgent_cooldown_ns = 15 * sec;
constexpr std::size_t v4_max_wakeups_per_stock_day = 64;
constexpr std::size_t v4_max_def_wakeups_per_stock_day = 32;
constexpr I v4_debounce_ns = 15 * sec;
constexpr I v4_turnover_debounce_ns = 30 * sec;
constexpr I v4_pm_wake_max_ns = 895 * minute; // 14:55:00
constexpr I v3_pm_wake_max_ns = 894 * minute; // 14:54:00 (legacy v2/v3)
constexpr double v4_wake_rate_mult = 15.0;
constexpr double v4_wake_base_floor_rmb = 5'000.0;
constexpr double v4_wake_abs_floor_rmb = 100'000.0;
constexpr double v4_wake_prior_t3m_frac = 1.00;
constexpr double v4_price_pulse_10pct_bp = 65.0;
constexpr double v4_price_pulse_20pct_bp = 95.0;
constexpr double v4_sweep_25k_rmb = 25'000.0;
constexpr double v4_turn_surge_base_floor_5m_rmb = 50'000.0;
constexpr I open5m_end_ns = 575 * minute; // 09:35:00
constexpr double def_near_limit_bp = 300.0;
constexpr double def_near_limit_reset_bp = 450.0;
constexpr double def_near_limit_30s_worsen_bp = 20.0;
constexpr double def_near_limit_ring_step_bp = 60.0;
constexpr double def_urgent_limit_bp = 120.0;
constexpr double def_adverse_30s_bp_10pct = 110.0;
constexpr double def_adverse_30s_bp_20pct = 160.0;
constexpr double def_depth_collapse_floor_rmb = 300'000.0;
constexpr double def_depth_collapse_ratio = 0.25;
constexpr double def_depth_collapse_abs_ceiling_rmb = 120'000.0;
constexpr double def_depth_collapse_ret_pressure_bp = 40.0;
constexpr double def_depth_collapse_near_limit_bp = 350.0;
constexpr double wake_money_floor_rmb = 600'000.0;
constexpr double wake_rate_mult = 10.0;
constexpr double wake_base_floor_rmb = 15'000.0;
constexpr double limit_price_eps = 1e-4;
constexpr I next_snap_max_wait_e_ns = 15 * sec;
constexpr I next_snap_max_wait_r_ns = 60 * sec;

enum class SideState : std::uint8_t { present, empty, unknown };

SideState check_ladder(const Ladder& levels, bool is_ask, I total_side_qty) {
    I last = 0;
    bool ended = false;
    for (const auto& [p, q] : levels) {
        if (p == missing || q == missing) {
            if (p == missing && q == missing && ended) continue;
            return SideState::unknown;
        }
        if (!p && !q) {
            ended = true;
            continue;
        }
        if (ended || p <= 0 || q <= 0 || (last && (is_ask ? p <= last : p >= last))) {
            return SideState::unknown;
        }
        last = p;
    }
    if (!last) {
        return (total_side_qty > 0) ? SideState::unknown : SideState::empty;
    }
    return SideState::present;
}

bool level1_present(const Level& lv, I total_side_qty) {
    if (lv.price == missing || lv.qty == missing) return false;
    if (lv.price <= 0 || lv.qty <= 0) return false;
    if (total_side_qty != missing && total_side_qty >= 0 && total_side_qty < lv.qty) return false;
    return true;
}

bool is_virtual_opening_auction_frame(const PanelSnapshot& s) {
    if (s.e < auc_seg1_start_ns || s.e >= auc_seg2_end_ns) return false;
    if (s.r == missing || s.r < 0 || s.r >= 86400 * sec) return false;
    if (std::max(s.e, s.r) >= am_open_ns) return false;
    const I ap1 = s.levels[0][0].price;
    const I bp1 = s.levels[1][0].price;
    const I ap2 = s.levels[0][1].price;
    const I bp2 = s.levels[1][1].price;
    if (ap1 <= 0 || bp1 <= 0 || ap1 != bp1) return false;
    const bool ap2_zero = (ap2 == 0 || ap2 == missing);
    const bool bp2_zero = (bp2 == 0 || bp2 == missing);
    return ap2_zero && bp2_zero;
}

struct AuctionFeatures {
    float seg1_drift_bp{qnan_f()};
    float seg2_drift_bp{qnan_f()};
    float two_seg_div_bp{qnan_f()};
    float unmatched_imb_ratio{qnan_f()};
    I max_avail_ns{0};
    bool any_valid{false};
};

AuctionFeatures extract_opening_auction(const std::vector<PanelSnapshot>& raw_rows, PanelDiag& diag) {
    struct AucPt {
        I eff;
        I e;
        std::size_t idx;
    };
    std::vector<AucPt> pts;
    for (std::size_t i = 0; i < raw_rows.size(); ++i) {
        const auto& s = raw_rows[i];
        if (!is_virtual_opening_auction_frame(s)) continue;
        pts.push_back(AucPt{std::max(s.e, s.r), s.e, i});
    }
    AuctionFeatures out{};
    if (pts.empty()) return out;

    std::sort(pts.begin(), pts.end(), [](const AucPt& a, const AucPt& b) {
        return std::tie(a.eff, a.e) < std::tie(b.eff, b.e);
    });

    double seg1_first = 0.0, seg1_last = 0.0;
    double seg2_first = 0.0, seg2_last = 0.0;
    double last_matched_q = 0.0, last_unmatched_b = 0.0, last_unmatched_a = 0.0;
    bool has_last_frame = false;
    I frontier_e = missing;

    for (std::size_t i = 0; i < pts.size();) {
        const I cur_eff = pts[i].eff;
        std::size_t j = i + 1;
        while (j < pts.size() && pts[j].eff == cur_eff) ++j;
        const I best_e = pts[j - 1].e;
        if (frontier_e != missing && best_e < frontier_e) {
            i = j;
            continue;
        }
        std::size_t first_best = j - 1;
        while (first_best > i && pts[first_best - 1].e == best_e) --first_best;
        const auto& s = raw_rows[pts[first_best].idx];
        frontier_e = best_e;
        i = j;

        const double iev = static_cast<double>(s.levels[0][0].price) / scale;
        if (!(iev > 0.0)) continue;
        ++diag.auc_virtual_frames_used;
        out.max_avail_ns = std::max(out.max_avail_ns, cur_eff);
        if (best_e < auc_seg1_end_ns) {
            if (seg1_first <= 0.0) seg1_first = iev;
            seg1_last = iev;
        } else {
            if (seg2_first <= 0.0) seg2_first = iev;
            seg2_last = iev;
        }
        const double mq = (s.levels[1][0].qty > 0) ? static_cast<double>(s.levels[1][0].qty) / scale : 0.0;
        const double ub = (s.levels[1][1].qty > 0) ? static_cast<double>(s.levels[1][1].qty) / scale : 0.0;
        const double ua = (s.levels[0][1].qty > 0) ? static_cast<double>(s.levels[0][1].qty) / scale : 0.0;
        last_matched_q = mq;
        last_unmatched_b = ub;
        last_unmatched_a = ua;
        has_last_frame = true;
    }

    if (seg1_first > 0.0 && seg1_last > 0.0) {
        out.seg1_drift_bp = static_cast<float>((seg1_last / seg1_first - 1.0) * 1e4);
        out.any_valid = true;
    }
    const double seg2_anchor = (seg1_last > 0.0) ? seg1_last : seg2_first;
    if (seg2_anchor > 0.0 && seg2_last > 0.0) {
        out.seg2_drift_bp = static_cast<float>((seg2_last / seg2_anchor - 1.0) * 1e4);
        out.any_valid = true;
    }
    if (std::isfinite(out.seg1_drift_bp) && std::isfinite(out.seg2_drift_bp)) {
        out.two_seg_div_bp = out.seg2_drift_bp - out.seg1_drift_bp;
    }
    if (has_last_frame) {
        const double denom = last_matched_q + last_unmatched_b + last_unmatched_a + 1.0;
        out.unmatched_imb_ratio = static_cast<float>((last_unmatched_b - last_unmatched_a) / denom);
        out.any_valid = true;
    }
    return out;
}

struct EventPoint {
    I e{};
    I r{};
    std::uint32_t raw_idx{};
    double turnover{};
    double volume{};
    std::uint32_t epoch{};
    bool ask1_ok{};
    bool bid1_ok{};
    double ask1_px{};
    double bid1_px{};
};

struct CausalPoint {
    I eff{};
    I e{};
    I r{};
    std::uint32_t raw_idx{};
    double bid1{};
    double ask1{};
    double mid{};
    double open_px{};
    double last_px{};
    float l10_imb{qnan_f()};
    bool two_sided{};
    bool book_valid{};
    bool bid1_ok{};
    bool ask1_ok{};
    bool r_conflict{};
    double d10_ask_rmb{0.0};
    double d10_bid_rmb{0.0};
};

double compute_side_l10_notional_rmb(const Ladder& side_levels, bool is_ask, I total_side_qty) {
    if (check_ladder(side_levels, is_ask, total_side_qty) != SideState::present) return 0.0;
    double sum = 0.0;
    for (std::size_t k = 0; k < 10; ++k) {
        const I p_i = side_levels[k].price;
        const I q_i = side_levels[k].qty;
        if (p_i <= 0 || q_i <= 0) break;
        sum += (static_cast<double>(p_i) / scale) * (static_cast<double>(q_i) / scale);
    }
    return sum;
}

float compute_book_slope(const Ladder& side_levels, double mid_px, bool is_ask) {
    if (!(mid_px > 0.0)) return qnan_f();
    double acc = 0.0;
    for (std::size_t k = 0; k < 10; ++k) {
        const I p_i = side_levels[k].price;
        const I q_i = side_levels[k].qty;
        if (p_i <= 0 || q_i <= 0) break;
        const double px = static_cast<double>(p_i) / static_cast<double>(scale);
        const double qty = static_cast<double>(q_i) / static_cast<double>(scale);
        const double dist_bp = (is_ask ? (px - mid_px) : (mid_px - px)) / mid_px * 1e4;
        if (dist_bp < -1e-6) break;
        const double notional_rmb = px * qty;
        acc += std::log1p(notional_rmb / 10'000.0) / (std::max(0.0, dist_bp) + 1.0);
    }
    return static_cast<float>(acc * 0.1);
}

double compute_top_k_notional(const Ladder& ask_lv, const Ladder& bid_lv, std::size_t k_max) {
    double sum = 0.0;
    for (std::size_t k = 0; k < k_max; ++k) {
        if (ask_lv[k].price > 0 && ask_lv[k].qty > 0) {
            sum += (static_cast<double>(ask_lv[k].price) / scale) *
                   (static_cast<double>(ask_lv[k].qty) / scale);
        }
        if (bid_lv[k].price > 0 && bid_lv[k].qty > 0) {
            sum += (static_cast<double>(bid_lv[k].price) / scale) *
                   (static_cast<double>(bid_lv[k].qty) / scale);
        }
    }
    return sum;
}

float compute_k_imb(const Ladder& ask_lv, const Ladder& bid_lv, std::size_t k_max) {
    double b_sum = 0.0, a_sum = 0.0;
    for (std::size_t k = 0; k < k_max; ++k) {
        if (bid_lv[k].price > 0 && bid_lv[k].qty > 0)
            b_sum += static_cast<double>(bid_lv[k].qty) / scale;
        if (ask_lv[k].price > 0 && ask_lv[k].qty > 0)
            a_sum += static_cast<double>(ask_lv[k].qty) / scale;
    }
    const double tot = b_sum + a_sum;
    return tot > 0.0 ? static_cast<float>((b_sum - a_sum) / tot) : 0.0f;
}

struct ExecWindow1m {
    float vwap{};
    float volume{};
    bool buy_locked{};
    bool sell_locked{};
};

// Strictly enforces continuous-auction upper bound e < pm_auction_ns (14:57:00.000).
ExecWindow1m query_exec_1m(const std::vector<EventPoint>& e_stream, I t_dec,
                           double lim_up, double lim_dn, bool has_limits,
                           PanelDiag& diag) {
    ExecWindow1m out{};
    if (e_stream.empty()) {
        out.buy_locked = true;
        out.sell_locked = true;
        return out;
    }
    const I t_end = std::min(t_dec + 60 * sec, pm_auction_ns - 1);
    const auto it0 = std::upper_bound(
        e_stream.begin(), e_stream.end(), t_dec,
        [](I t, const EventPoint& p) { return t < p.e; });
    const auto it1 = std::upper_bound(
        e_stream.begin(), e_stream.end(), t_end,
        [](I t, const EventPoint& p) { return t < p.e; });

    if (it1 == it0) {
        if (it0 == e_stream.begin()) {
            out.buy_locked = true;
            out.sell_locked = true;
        } else {
            const auto& p0 = *(it0 - 1);
            out.buy_locked = !p0.ask1_ok;
            out.sell_locked = !p0.bid1_ok;
        }
        return out;
    }

    bool any_ask = false;
    bool any_bid = false;
    bool all_snap_bid_at_up = true;
    bool any_snap_bid_seen = false;
    bool all_snap_ask_at_dn = true;
    bool any_snap_ask_seen = false;
    for (auto it = it0; it != it1; ++it) {
        require(it->e < pm_auction_ns, "closing auction frame entered continuous 1m exec window");
        diag.max_cont_exec_e_ns = std::max(diag.max_cont_exec_e_ns, it->e);
        any_ask = any_ask || it->ask1_ok;
        any_bid = any_bid || it->bid1_ok;
        if (it->bid1_ok) {
            any_snap_bid_seen = true;
            if (it->bid1_px < lim_up - limit_price_eps) all_snap_bid_at_up = false;
        }
        if (it->ask1_ok) {
            any_snap_ask_seen = true;
            if (it->ask1_px > lim_dn + limit_price_eps) all_snap_ask_at_dn = false;
        }
    }
    out.buy_locked = !any_ask;
    out.sell_locked = !any_bid;

    double vwap_d = 0.0;
    bool has_vwap = false;
    if (it0 != e_stream.begin()) {
        const auto& p0 = *(it0 - 1);
        const auto& p1 = *(it1 - 1);
        if (p1.e > t_dec && p1.epoch == p0.epoch) {
            const double dv = p1.volume - p0.volume;
            const double dt = p1.turnover - p0.turnover;
            if (dv > 0.0 && dt > 0.0 && std::isfinite(dv) && std::isfinite(dt)) {
                const double vw = dt / dv;
                if (std::isfinite(vw) && vw > 0.0) {
                    vwap_d = vw;
                    has_vwap = true;
                    out.vwap = static_cast<float>(vw);
                    out.volume = static_cast<float>(dv);
                }
            }
        }
    }

    if (has_limits) {
        const auto& last_p = *(it1 - 1);
        if (!last_p.ask1_ok) {
            const bool pinned_up =
                has_vwap ? (vwap_d >= lim_up - limit_price_eps)
                         : (any_snap_bid_seen && all_snap_bid_at_up);
            if (pinned_up) out.buy_locked = true;
        }
        if (!last_p.bid1_ok) {
            const bool pinned_dn =
                has_vwap ? (vwap_d <= lim_dn + limit_price_eps)
                         : (any_snap_ask_seen && all_snap_ask_at_dn);
            if (pinned_dn) out.sell_locked = true;
        }
    }
    return out;
}

struct NextSnapTaker {
    I avail_ns{0};
    float bid1{0.0f};
    float ask1{0.0f};
    float buy_sweep_extra_bp{0.0f};
    float sell_sweep_extra_bp{0.0f};
    float next_d10_ask_rmb{0.0f};
    float next_d10_bid_rmb{0.0f};
    bool buy_locked{true};
    bool sell_locked{true};
};

// Sweep a 10-level order book side for target_notional_rmb.
// Physical lock is strictly decoupled from <100k RMB thin-book depth:
// locked iff L1 invalid or ladder corrupted. When 0 < d10_side_rmb < target_notional_rmb
// on a valid ladder, returns locked=false and exact VWAP extra_bp over min(target, d10_side_rmb).
std::pair<bool, float> sweep_ten_levels(const Ladder& levels, I total_side_qty,
                                        bool is_ask, double target_notional_rmb) {
    if (!level1_present(levels[0], total_side_qty)) return {true, 0.0f};
    if (check_ladder(levels, is_ask, total_side_qty) != SideState::present) return {true, 0.0f};
    const double l1_px = static_cast<double>(levels[0].price) / scale;
    if (!(l1_px > 0.0)) return {true, 0.0f};

    double remaining = target_notional_rmb;
    double filled_shares = 0.0;
    double filled_notional = 0.0;
    for (std::size_t k = 0; k < 10 && remaining > 1e-6; ++k) {
        const I p_i = levels[k].price;
        const I q_i = levels[k].qty;
        if (p_i <= 0 || q_i <= 0) break;
        const double px = static_cast<double>(p_i) / scale;
        const double qty = static_cast<double>(q_i) / scale;
        const double notional = px * qty;
        if (!(notional > 0.0)) continue;
        const double take = std::min(remaining, notional);
        filled_shares += take / px;
        filled_notional += take;
        remaining -= take;
    }
    if (!(filled_shares > 0.0) || !(filled_notional > 0.0)) {
        return {true, 0.0f};
    }
    const double vwap = filled_notional / filled_shares;
    const double extra_bp = is_ask ? ((vwap / l1_px - 1.0) * 1e4) : ((1.0 - vwap / l1_px) * 1e4);
    return {false, static_cast<float>(std::max(0.0, extra_bp))};
}

// Strict dual-clock (e_next > t_req && r_next > t_req) t0+3s taker execution frame lookup.
// Rejects delayed old-book packets (e <= t_req < r), closing auction frames (e >= 14:57:00.000),
// and frames with e - t_req > 15s or r > t_req + 60s.
NextSnapTaker query_next_snap_taker(const std::vector<EventPoint>& e_stream,
                                    const std::vector<PanelSnapshot>& raw_rows,
                                    I t_req, PanelDiag& diag, bool record_entry_diag) {
    NextSnapTaker out{};
    if (e_stream.empty()) {
        if (record_entry_diag) ++diag.next_snap_locked_count;
        return out;
    }
    // Check if any delayed packet with e <= t_req had r > t_req (diagnostic proof of A7 rejection).
    const auto it_gt = std::upper_bound(
        e_stream.begin(), e_stream.end(), t_req,
        [](I t, const EventPoint& p) { return t < p.e; });
    if (record_entry_diag && it_gt != e_stream.begin()) {
        auto it_back = it_gt;
        for (int back = 0; back < 8 && it_back != e_stream.begin(); ++back) {
            --it_back;
            if (it_back->e < t_req - 15 * sec) break;
            if (it_back->r != missing && it_back->r > t_req) {
                ++diag.next_snap_e_le_tdec_skipped;
            }
        }
    }

    const I max_e = std::min(t_req + next_snap_max_wait_e_ns, pm_auction_ns - 1);
    const I max_r = t_req + next_snap_max_wait_r_ns;
    bool skipped_future_delayed = false;
    for (auto it = it_gt; it != e_stream.end(); ++it) {
        if (it->e > max_e) break;
        require(it->e > t_req && it->e < pm_auction_ns, "next_snap event-time bound violated");
        if (it->r == missing || it->r < 0 || it->r >= 86400 * sec) continue;
        if (it->r <= t_req) {
            if (record_entry_diag) ++diag.next_snap_r_le_tdec_skipped;
            continue;
        }
        if (it->r > max_r) {
            skipped_future_delayed = true;
            continue;
        }

        const auto& snap = raw_rows[it->raw_idx];
        out.avail_ns = std::max(it->e, it->r);
        out.ask1 = it->ask1_ok ? static_cast<float>(it->ask1_px) : 0.0f;
        out.bid1 = it->bid1_ok ? static_cast<float>(it->bid1_px) : 0.0f;
        const auto [buy_lock, buy_extra] =
            sweep_ten_levels(snap.levels[0], snap.total_qty[0], true, taker_sweep_notional_rmb);
        const auto [sell_lock, sell_extra] =
            sweep_ten_levels(snap.levels[1], snap.total_qty[1], false, taker_sweep_notional_rmb);
        out.buy_locked = buy_lock;
        out.sell_locked = sell_lock;
        out.buy_sweep_extra_bp = buy_extra;
        out.sell_sweep_extra_bp = sell_extra;
        out.next_d10_ask_rmb =
            static_cast<float>(compute_side_l10_notional_rmb(snap.levels[0], true, snap.total_qty[0]));
        out.next_d10_bid_rmb =
            static_cast<float>(compute_side_l10_notional_rmb(snap.levels[1], false, snap.total_qty[1]));

        diag.max_next_snap_e_ns = std::max(diag.max_next_snap_e_ns, it->e);
        if (record_entry_diag) {
            ++diag.next_snap_found_count;
            if (!out.buy_locked && out.next_d10_ask_rmb > 0.0f &&
                out.next_d10_ask_rmb < static_cast<float>(taker_sweep_notional_rmb)) {
                ++diag.thin_book_unlocked_buy_entries;
                if (out.buy_sweep_extra_bp > 0.0f) ++diag.thin_book_unlocked_nonzero_extra_bp;
            }
            if (!out.sell_locked && out.next_d10_bid_rmb > 0.0f &&
                out.next_d10_bid_rmb < static_cast<float>(taker_sweep_notional_rmb)) {
                ++diag.thin_book_unlocked_sell_entries;
                if (out.sell_sweep_extra_bp > 0.0f) ++diag.thin_book_unlocked_nonzero_extra_bp;
            }
            diag.next_snap_min_e_minus_tdec_ns =
                std::min(diag.next_snap_min_e_minus_tdec_ns, it->e - t_req);
            diag.next_snap_min_r_minus_tdec_ns =
                std::min(diag.next_snap_min_r_minus_tdec_ns, it->r - t_req);
        }
        return out;
    }

    // Fallback to causal resting L10 book (LOCF) when no new snapshot arrives within 15s
    // during continuous auction (a quiet book is NOT limit-locked or halted).
    // Strictly require e <= t_req && r <= t_req, no newer delayed packet skipped, and <= 120s staleness.
    if (!skipped_future_delayed && t_req < pm_auction_ns) {
        constexpr I max_locf_staleness_ns = 120 * sec;
        const I sess_open_ns = (t_req < am_close_ns) ? am_open_ns : pm_open_ns;
        const I min_locf_e_ns = std::max(sess_open_ns, t_req - max_locf_staleness_ns);
        auto it_locf = std::upper_bound(
            e_stream.begin(), e_stream.end(), t_req,
            [](I t, const EventPoint& p) { return t < p.e; });
        while (it_locf != e_stream.begin()) {
            --it_locf;
            if (it_locf->e < min_locf_e_ns) break;
            if (it_locf->r == missing || it_locf->r < 0 || it_locf->r > t_req) continue;
            if (it_locf->e >= pm_auction_ns) continue;

            const auto& snap = raw_rows[it_locf->raw_idx];
            out.avail_ns = std::max(it_locf->e, it_locf->r);
            out.ask1 = it_locf->ask1_ok ? static_cast<float>(it_locf->ask1_px) : 0.0f;
            out.bid1 = it_locf->bid1_ok ? static_cast<float>(it_locf->bid1_px) : 0.0f;
            const auto [buy_lock, buy_extra] =
                sweep_ten_levels(snap.levels[0], snap.total_qty[0], true, taker_sweep_notional_rmb);
            const auto [sell_lock, sell_extra] =
                sweep_ten_levels(snap.levels[1], snap.total_qty[1], false, taker_sweep_notional_rmb);
            out.buy_locked = buy_lock;
            out.sell_locked = sell_lock;
            out.buy_sweep_extra_bp = buy_extra;
            out.sell_sweep_extra_bp = sell_extra;
            out.next_d10_ask_rmb =
                static_cast<float>(compute_side_l10_notional_rmb(snap.levels[0], true, snap.total_qty[0]));
            out.next_d10_bid_rmb =
                static_cast<float>(compute_side_l10_notional_rmb(snap.levels[1], false, snap.total_qty[1]));
            if (record_entry_diag) ++diag.next_snap_locf_count;
            return out;
        }
    }

    if (record_entry_diag) ++diag.next_snap_locked_count;
    return out;
}

std::ptrdiff_t last_causal_le(const std::vector<CausalPoint>& r_stream, I t) {
    const auto it = std::upper_bound(
        r_stream.begin(), r_stream.end(), t,
        [](I val, const CausalPoint& p) { return val < p.eff; });
    if (it == r_stream.begin()) return -1;
    return (it - r_stream.begin()) - 1;
}

std::pair<bool, std::pair<double, I>> query_etf_ret_bp(const EtfRefSeries& s, I t_dec, I lookback_ns) {
    if (s.points.empty()) return {false, {0.0, 0}};
    const auto it_now = std::upper_bound(
        s.points.begin(), s.points.end(), t_dec,
        [](I val, const EtfCausalPoint& p) { return val < p.eff; });
    if (it_now == s.points.begin()) return {false, {0.0, 0}};
    const auto& p_now = *(it_now - 1);
    const auto it_old = std::upper_bound(
        s.points.begin(), s.points.end(), t_dec - lookback_ns,
        [](I val, const EtfCausalPoint& p) { return val < p.eff; });
    if (it_old == s.points.begin()) return {false, {0.0, 0}};
    const auto& p_old = *(it_old - 1);
    if (!(p_now.mid > 0.0) || !(p_old.mid > 0.0)) return {false, {0.0, 0}};
    return {true, {(p_now.mid / p_old.mid - 1.0) * 1e4, p_now.eff}};
}

std::pair<float, I> query_etf_basket_ret_bp(const std::vector<EtfRefSeries>& basket,
                                            I t_dec, I lookback_ns) {
    double sum = 0.0;
    int cnt = 0;
    I max_avail = 0;
    for (const auto& s : basket) {
        const auto [ok, val] = query_etf_ret_bp(s, t_dec, lookback_ns);
        if (ok) {
            sum += val.first;
            max_avail = std::max(max_avail, val.second);
            ++cnt;
        }
    }
    if (cnt == 0) return {qnan_f(), 0};
    return {static_cast<float>(sum / static_cast<double>(cnt)), max_avail};
}

} // namespace

std::uint8_t encode_market_board(View code) {
    if (code.starts_with("60")) return 0;
    if (code.starts_with("688")) return 1;
    if (code.starts_with("00")) return 2;
    if (code.starts_with("30")) return 3;
    throw std::runtime_error("unsupported code prefix for dual-market panel");
}

EtfRefSeries build_etf_ref_series(const std::string& code, const std::vector<EtfSnapshot>& raw_rows) {
    struct RowKey {
        I eff;
        I e;
        std::size_t idx;
    };
    std::vector<RowKey> keys;
    keys.reserve(raw_rows.size());
    for (std::size_t i = 0; i < raw_rows.size(); ++i) {
        const auto& s = raw_rows[i];
        if (s.e < auc_seg2_end_ns || s.e >= pm_auction_ns) continue;
        if (s.r == missing || s.r < 0 || s.r >= 86400 * sec) continue;
        if (s.ask1 <= 0 || s.bid1 <= 0 || s.ask1 < s.bid1) continue;
        if (s.ask1_qty <= 0 || s.bid1_qty <= 0) continue;
        keys.push_back(RowKey{std::max(s.e, s.r), s.e, i});
    }
    std::sort(keys.begin(), keys.end(), [](const RowKey& a, const RowKey& b) {
        return std::tie(a.eff, a.e) < std::tie(b.eff, b.e);
    });

    EtfRefSeries out;
    out.code = code;
    out.points.reserve(keys.size());
    I frontier_e = missing;
    for (std::size_t i = 0; i < keys.size();) {
        const I cur_eff = keys[i].eff;
        std::size_t j = i + 1;
        while (j < keys.size() && keys[j].eff == cur_eff) ++j;
        const I best_e = keys[j - 1].e;
        if (frontier_e != missing && best_e < frontier_e) {
            i = j;
            continue;
        }
        std::size_t first_best = j - 1;
        while (first_best > i && keys[first_best - 1].e == best_e) --first_best;
        const auto& ref = raw_rows[keys[first_best].idx];
        bool conflict = false;
        for (std::size_t m = first_best + 1; m < j; ++m) {
            const auto& other = raw_rows[keys[m].idx];
            if (other.ask1 != ref.ask1 || other.bid1 != ref.bid1) {
                conflict = true;
                break;
            }
        }
        frontier_e = best_e;
        i = j;
        if (conflict) continue;
        const double mid = 0.5 * (static_cast<double>(ref.ask1) + static_cast<double>(ref.bid1)) / scale;
        if (mid > 0.0) out.points.push_back(EtfCausalPoint{cur_eff, best_e, mid});
    }
    return out;
}

namespace {
template <typename RowT, int Version>
void extract_stock_panel_impl(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                              const std::vector<PanelSnapshot>& raw_rows,
                              std::vector<RowT>& out_rows, PanelDiag& diag,
                              const EtfRefContext* etf_ctx, View sector_etf_code,
                              const PanelV4StockPriors* priors = nullptr) {
    constexpr bool EnableDefensive = (Version >= 3);
    constexpr bool IsV4 = (Version >= 4);
    constexpr bool UseV5Grid = (Version >= 5);
    constexpr std::size_t eff_max_off_wakes = IsV4 ? v4_max_wakeups_per_stock_day : max_wakeups_per_stock_day;
    constexpr std::size_t eff_max_def_wakes = IsV4 ? v4_max_def_wakeups_per_stock_day : max_def_wakeups_per_stock_day;
    constexpr I eff_off_cd_ns = IsV4 ? v4_debounce_ns : wake_cooldown_ns;
    constexpr I eff_pm_wake_max_ns = IsV4 ? v4_pm_wake_max_ns : v3_pm_wake_max_ns;

    const double prior_t3m_rmb =
        (IsV4 && priors && std::isfinite(priors->prior_t3m_rmb) && priors->prior_t3m_rmb > 0.0)
            ? priors->prior_t3m_rmb
            : 0.0;
    const double prev_close_px =
        (IsV4 && priors && std::isfinite(priors->prev_close_px) && priors->prev_close_px > 0.0)
            ? priors->prev_close_px
            : 0.0;

    const std::uint8_t board_id = encode_market_board(stock.code);
    const double lim_up = stock.up > 0 ? static_cast<double>(stock.up) / scale : 0.0;
    const double lim_dn = stock.down > 0 ? static_cast<double>(stock.down) / scale : 0.0;
    const bool has_limits = (lim_up > 0.0 && lim_dn > 0.0 && lim_up >= lim_dn);

    diag.raw_rows += raw_rows.size();

    // 0. Extract strictly isolated 09:15-09:25 virtual opening call auction two-segment features.
    const AuctionFeatures auc_feat = extract_opening_auction(raw_rows, diag);

    // 1. Clean E_stream strictly for >= 09:25:00 and < 14:57:00.000 (closing auction hard-excluded!).
    std::vector<std::size_t> e_order;
    e_order.reserve(raw_rows.size());
    for (std::size_t i = 0; i < raw_rows.size(); ++i) {
        const auto& s = raw_rows[i];
        if (s.e >= pm_auction_ns) {
            ++diag.closing_auction_frames_excluded;
            continue;
        }
        if (s.e < auc_seg2_end_ns) continue;
        e_order.push_back(i);
    }
    std::sort(e_order.begin(), e_order.end(), [&](std::size_t a, std::size_t b) {
        return std::tie(raw_rows[a].e, raw_rows[a].r) < std::tie(raw_rows[b].e, raw_rows[b].r);
    });

    std::vector<EventPoint> e_stream;
    e_stream.reserve(e_order.size());
    std::uint32_t cur_epoch = 0;
    for (std::size_t idx = 0; idx < e_order.size();) {
        const auto first_raw_idx = e_order[idx];
        const auto& first = raw_rows[first_raw_idx];
        bool conflict = false;
        std::size_t j = idx + 1;
        // Prefer earliest valid received_time among identical-e duplicates with identical payload.
        I chosen_r = first.r;
        std::size_t chosen_raw_idx = first_raw_idx;
        while (j < e_order.size() && raw_rows[e_order[j]].e == first.e) {
            const auto& other = raw_rows[e_order[j]];
            conflict = conflict || (other.turnover != first.turnover) ||
                       (other.volume != first.volume) ||
                       (other.levels[0][0] != first.levels[0][0]) ||
                       (other.levels[1][0] != first.levels[1][0]);
            if (chosen_r == missing && other.r != missing) {
                chosen_r = other.r;
                chosen_raw_idx = e_order[j];
            }
            ++j;
        }
        idx = j;
        if (conflict) {
            ++diag.e_conflicts;
            ++cur_epoch;
            continue;
        }
        if (first.turnover < 0 || first.volume < 0) continue;
        const auto& chosen = raw_rows[chosen_raw_idx];
        const bool ask_ok = level1_present(chosen.levels[0][0], chosen.total_qty[0]);
        const bool bid_ok = level1_present(chosen.levels[1][0], chosen.total_qty[1]);
        const double ask_px = ask_ok ? static_cast<double>(chosen.levels[0][0].price) / scale : 0.0;
        const double bid_px = bid_ok ? static_cast<double>(chosen.levels[1][0].price) / scale : 0.0;
        const double tv = static_cast<double>(chosen.turnover) / scale;
        const double vl = static_cast<double>(chosen.volume) / scale;
        if (!e_stream.empty() &&
            (vl < e_stream.back().volume || tv < e_stream.back().turnover)) {
            ++diag.volume_resets;
            ++cur_epoch;
        }
        e_stream.push_back(EventPoint{
            chosen.e, chosen_r, static_cast<std::uint32_t>(chosen_raw_idx),
            tv, vl, cur_epoch, ask_ok, bid_ok, ask_px, bid_px
        });
    }
    diag.e_clean_rows += e_stream.size();

    // 2. Zero-copy strictly causal R-clock frontier for real ten-level frames (09:25 <= e < 14:57).
    struct ValidIdx {
        I eff;
        I e;
        std::uint32_t idx;
    };
    std::vector<ValidIdx> r_candidates;
    r_candidates.reserve(e_order.size());
    bool open5m_had_r_drop = false;
    for (const auto i : e_order) {
        const auto& r_row = raw_rows[i];
        const bool in_open5m = (r_row.e >= am_open_ns && r_row.e <= open5m_end_ns);
        if (r_row.r == missing) {
            ++diag.r_null_dropped;
            if (in_open5m) open5m_had_r_drop = true;
            continue;
        }
        if (r_row.r < 0 || r_row.r >= 86400 * sec) {
            ++diag.r_other_day_dropped;
            if (in_open5m) open5m_had_r_drop = true;
            continue;
        }
        r_candidates.push_back(ValidIdx{std::max(r_row.e, r_row.r), r_row.e, static_cast<std::uint32_t>(i)});
    }
    std::sort(r_candidates.begin(), r_candidates.end(), [](const ValidIdx& a, const ValidIdx& b) {
        return std::tie(a.eff, a.e) < std::tie(b.eff, b.e);
    });

    std::vector<CausalPoint> r_stream;
    r_stream.reserve(r_candidates.size());
    I frontier_max_e = missing;
    double known_open_px = 0.0;
    double known_last_px = 0.0;
    bool open5m_has_timely_r = false;

    for (std::size_t i = 0; i < r_candidates.size();) {
        const I cur_eff = r_candidates[i].eff;
        std::size_t j = i + 1;
        while (j < r_candidates.size() && r_candidates[j].eff == cur_eff) ++j;

        const I best_e = r_candidates[j - 1].e;
        if (frontier_max_e != missing && best_e < frontier_max_e) {
            diag.stale_oop_dropped += (j - i);
            i = j;
            continue;
        }
        std::size_t first_best = j - 1;
        while (first_best > i && r_candidates[first_best - 1].e == best_e) --first_best;
        diag.stale_oop_dropped += (first_best - i);

        const std::uint32_t ref_idx = r_candidates[first_best].idx;
        const auto& ref_row = raw_rows[ref_idx];
        bool r_conflict = false;
        for (std::size_t m = first_best + 1; m < j; ++m) {
            const auto& other = raw_rows[r_candidates[m].idx];
            if (other.levels != ref_row.levels ||
                other.total_qty != ref_row.total_qty ||
                other.turnover != ref_row.turnover ||
                other.volume != ref_row.volume) {
                r_conflict = true;
            }
        }
        frontier_max_e = best_e;
        i = j;

        if (r_conflict) ++diag.r_conflicts;

        if (!r_conflict && best_e >= am_open_ns && best_e <= open5m_end_ns &&
            cur_eff <= open5m_timely_cutoff_ns) {
            open5m_has_timely_r = true;
        }

        if (!r_conflict && ref_row.open > 0) {
            known_open_px = static_cast<double>(ref_row.open) / scale;
        }
        if (!r_conflict && ref_row.last > 0) {
            known_last_px = static_cast<double>(ref_row.last) / scale;
        }

        const bool ask_ok = !r_conflict && level1_present(ref_row.levels[0][0], ref_row.total_qty[0]);
        const bool bid_ok = !r_conflict && level1_present(ref_row.levels[1][0], ref_row.total_qty[1]);
        const double ask1 = ask_ok ? static_cast<double>(ref_row.levels[0][0].price) / scale : 0.0;
        const double bid1 = bid_ok ? static_cast<double>(ref_row.levels[1][0].price) / scale : 0.0;
        const bool two_ok = ask_ok && bid_ok && (bid1 > 0.0) && (ask1 >= bid1);
        const double mid = two_ok ? 0.5 * (bid1 + ask1) : std::numeric_limits<double>::quiet_NaN();
        if (known_open_px <= 0.0 && best_e >= am_open_ns && two_ok) {
            known_open_px = mid;
        }

        bool book_valid = false;
        float l10_imb = qnan_f();
        if (two_ok) {
            const auto ask_st = check_ladder(ref_row.levels[0], true, ref_row.total_qty[0]);
            const auto bid_st = check_ladder(ref_row.levels[1], false, ref_row.total_qty[1]);
            if (ask_st == SideState::present && bid_st == SideState::present) {
                book_valid = true;
                l10_imb = compute_k_imb(ref_row.levels[0], ref_row.levels[1], 10);
            }
        }
        const double d10_ask_rmb =
            r_conflict ? 0.0 : compute_side_l10_notional_rmb(ref_row.levels[0], true, ref_row.total_qty[0]);
        const double d10_bid_rmb =
            r_conflict ? 0.0 : compute_side_l10_notional_rmb(ref_row.levels[1], false, ref_row.total_qty[1]);

        r_stream.push_back(CausalPoint{
            cur_eff, best_e, ref_row.r, ref_idx,
            bid_ok ? bid1 : 0.0,
            ask_ok ? ask1 : 0.0,
            mid, known_open_px, known_last_px,
            l10_imb,
            two_ok, book_valid, bid_ok, ask_ok, r_conflict,
            d10_ask_rmb, d10_bid_rmb
        });
    }
    diag.r_frontier_rows += r_stream.size();

    const bool open5m_timely = !l1_halted && open5m_has_timely_r && !open5m_had_r_drop;
    if constexpr (IsV4) {
        if (open5m_timely) ++diag.open5m_timely_stocks;
        else ++diag.open5m_untimely_stocks;
    }

    // 3. Prefix sums along R_stream referencing raw_rows in-place.
    const std::size_t m_len = r_stream.size();
    std::vector<double> pref_ut(m_len, 0.0);
    std::vector<double> pref_vol(m_len, 0.0);
    std::vector<double> pref_st(m_len, 0.0);

    for (std::size_t k = 1; k < m_len; ++k) {
        const auto& cur = r_stream[k];
        const auto& prv = r_stream[k - 1];
        const auto& cur_raw = raw_rows[cur.raw_idx];
        const auto& prv_raw = raw_rows[prv.raw_idx];
        double dt = 0.0, dv = 0.0, w = 0.0;
        if (cur_raw.turnover >= 0 && prv_raw.turnover >= 0 &&
            cur_raw.volume >= 0 && prv_raw.volume >= 0 &&
            cur_raw.turnover >= prv_raw.turnover &&
            cur_raw.volume >= prv_raw.volume) {
            dt = static_cast<double>(cur_raw.turnover - prv_raw.turnover) / scale;
            dv = static_cast<double>(cur_raw.volume - prv_raw.volume) / scale;
            if (dt > 0.0 && dv > 0.0) {
                const double vwap_step = dt / dv;
                if (prv.two_sided && prv.ask1 > prv.bid1) {
                    const double hs = 0.5 * (prv.ask1 - prv.bid1);
                    w = std::clamp((vwap_step - prv.mid) / hs, -1.0, 1.0);
                } else if (prv.two_sided) {
                    w = (vwap_step > prv.mid) ? 1.0 : (vwap_step < prv.mid ? -1.0 : 0.0);
                } else if (cur.last_px > 0.0 && prv.last_px > 0.0) {
                    w = (cur.last_px > prv.last_px) ? 1.0 : (cur.last_px < prv.last_px ? -1.0 : 0.0);
                }
            }
        }
        pref_ut[k] = pref_ut[k - 1] + dt;
        pref_vol[k] = pref_vol[k - 1] + dv;
        pref_st[k] = pref_st[k - 1] + w * dt;
    }

    // 4. Collect fixed 18 grid targets + strictly causal R-clock wakeup targets.
    // Snapshot-level wakeup_cancel is permanently disabled (100% NULL in Doris l2.snapshot);
    // v4 reuses bit 1 (0x02) for board-stratified 3s price pulse (trig_wake_price_pulse).
    struct DecisionTarget {
        I t_dec;
        std::uint8_t trig;
        std::uint8_t slot;
    };
    std::vector<DecisionTarget> targets;
    constexpr std::size_t eff_n_cutoffs = UseV5Grid ? n_decision_cutoffs_v5 : n_decision_cutoffs;
    targets.reserve(eff_n_cutoffs + eff_max_off_wakes +
                    (EnableDefensive ? eff_max_def_wakes : 0));
    if constexpr (UseV5Grid) {
        for (std::size_t s = 0; s < n_decision_cutoffs_v5; ++s) {
            targets.push_back(DecisionTarget{decision_cutoffs_v5[s], trig_grid, static_cast<std::uint8_t>(s)});
        }
    } else {
        for (std::size_t s = 0; s < n_decision_cutoffs; ++s) {
            targets.push_back(DecisionTarget{decision_cutoffs[s], trig_grid, static_cast<std::uint8_t>(s)});
        }
    }

    if (!l1_halted && m_len >= 2) {
        const std::ptrdiff_t k_am_sess =
            std::lower_bound(r_stream.begin(), r_stream.end(), am_open_ns,
                             [](const CausalPoint& p, I t) { return p.eff < t; }) -
            r_stream.begin();
        const std::ptrdiff_t k_pm_sess =
            std::lower_bound(r_stream.begin(), r_stream.end(), pm_open_ns,
                             [](const CausalPoint& p, I t) { return p.eff < t; }) -
            r_stream.begin();

        I last_wake_eff = missing;
        [[maybe_unused]] I last_turn_wake_eff = missing;
        std::size_t wake_count = 0;
        [[maybe_unused]] I last_def_wake_eff = missing;
        [[maybe_unused]] std::size_t def_wake_count = 0;
        [[maybe_unused]] double best_min_limit_dist_triggered = def_near_limit_bp;

        for (std::size_t k = 1;
             k < m_len && (wake_count < eff_max_off_wakes ||
                           (EnableDefensive && def_wake_count < eff_max_def_wakes));
             ++k) {
            const auto& cp = r_stream[k];
            const I eff_k = cp.eff;
            const bool in_am = (eff_k >= am_wake_min_ns && eff_k <= am_wake_max_ns);
            const bool in_pm = (eff_k >= pm_wake_min_ns && eff_k <= eff_pm_wake_max_ns);
            if (!in_am && !in_pm) continue;
            if constexpr (UseV5Grid) {
                if (std::find(decision_cutoffs_v5.begin(), decision_cutoffs_v5.end(), eff_k) != decision_cutoffs_v5.end())
                    continue;
            } else {
                if (std::find(decision_cutoffs.begin(), decision_cutoffs.end(), eff_k) != decision_cutoffs.end())
                    continue;
            }

            std::uint8_t off_mask = 0;
            bool c_turn = false;
            bool c_pulse = false;
            bool c_imb = false;
            if (wake_count < eff_max_off_wakes && cp.two_sided) {
                const I sess_open_ns = in_am ? am_open_ns : pm_open_ns;
                if constexpr (IsV4) {
                    const bool turn_cd_ok =
                        (last_turn_wake_eff == missing || eff_k - last_turn_wake_eff >= v4_turnover_debounce_ns);
                    const bool fast_off_cd_ok =
                        (last_wake_eff == missing || eff_k - last_wake_eff >= eff_off_cd_ns);
                    if (turn_cd_ok || fast_off_cd_ok) {
                        const auto k_3s = last_causal_le(r_stream, eff_k - 3 * sec);
                        if (k_3s >= 0 && r_stream[static_cast<std::size_t>(k_3s)].eff >= sess_open_ns) {
                            const auto& cp_3s = r_stream[static_cast<std::size_t>(k_3s)];
                            if (turn_cd_ok) {
                                const auto k_300s = last_causal_le(r_stream, eff_k - 300 * sec);
                                const double dt_s = std::max(
                                    3.0,
                                    static_cast<double>(eff_k - cp_3s.eff) / static_cast<double>(sec));
                                const double dt_turn_3s_equiv =
                                    std::max(0.0, pref_ut[k] - pref_ut[static_cast<std::size_t>(k_3s)]) *
                                    (3.0 / dt_s);
                                double base_turn_3s = 0.0;
                                if (k_300s >= 0 && k_3s > k_300s &&
                                    r_stream[static_cast<std::size_t>(k_300s)].eff >= sess_open_ns) {
                                    base_turn_3s =
                                        (pref_ut[static_cast<std::size_t>(k_3s)] -
                                         pref_ut[static_cast<std::size_t>(k_300s)]) / 99.0;
                                } else {
                                    const auto k_sess = in_am ? k_am_sess : k_pm_sess;
                                    if (k_sess >= 0 && k_3s > k_sess) {
                                        const double span_ticks = std::max(
                                            1.0,
                                            static_cast<double>(cp_3s.eff -
                                                                r_stream[static_cast<std::size_t>(k_sess)].eff) /
                                                (3.0 * sec));
                                        base_turn_3s =
                                            (pref_ut[static_cast<std::size_t>(k_3s)] -
                                             pref_ut[static_cast<std::size_t>(k_sess)]) / span_ticks;
                                    }
                                }
                                const double rate_floor =
                                    std::max({prior_t3m_rmb / 60.0, base_turn_3s, v4_wake_base_floor_rmb});
                                const double abs_floor =
                                    std::max(v4_wake_abs_floor_rmb, v4_wake_prior_t3m_frac * prior_t3m_rmb);
                                c_turn = (dt_turn_3s_equiv >= v4_wake_rate_mult * rate_floor) &&
                                         (dt_turn_3s_equiv >= abs_floor);
                            }
                            if (fast_off_cd_ok) {
                                const bool is_20pct_board = (board_id == 1 || board_id == 3);
                                const double pulse_thresh =
                                    is_20pct_board ? v4_price_pulse_20pct_bp : v4_price_pulse_10pct_bp;
                                c_pulse = cp.mid > 0.0 && cp_3s.two_sided && cp_3s.mid > 0.0 &&
                                          (std::abs((cp.mid / cp_3s.mid - 1.0) * 1e4) >= pulse_thresh);
                                c_imb = cp.book_valid && cp_3s.book_valid &&
                                        (std::abs(cp.l10_imb - cp_3s.l10_imb) >= 0.55f) &&
                                        (std::abs(cp.l10_imb) >= 0.75f);
                            }

                            if (c_turn) off_mask |= trig_wake_turnover;
                            if (c_pulse) off_mask |= trig_wake_price_pulse;
                            if (c_imb) off_mask |= trig_wake_l10_imb;
                        }
                    }
                } else {
                    if (last_wake_eff == missing || eff_k - last_wake_eff >= eff_off_cd_ns) {
                        const auto k_3s = last_causal_le(r_stream, eff_k - 3 * sec);
                        const auto k_300s = last_causal_le(r_stream, eff_k - 300 * sec);
                        if (k_3s >= 0 && k_300s >= 0 && k_3s > k_300s) {
                            const double dt_turn_3s = pref_ut[k] - pref_ut[static_cast<std::size_t>(k_3s)];
                            const double base_turn_3s =
                                (pref_ut[static_cast<std::size_t>(k_3s)] - pref_ut[static_cast<std::size_t>(k_300s)]) / 99.0;
                            c_turn = (dt_turn_3s >= wake_money_floor_rmb) &&
                                     (dt_turn_3s >= wake_rate_mult * std::max(base_turn_3s, wake_base_floor_rmb));

                            const auto& cp_3s = r_stream[static_cast<std::size_t>(k_3s)];
                            c_imb = cp.book_valid && cp_3s.book_valid &&
                                    (std::abs(cp.l10_imb - cp_3s.l10_imb) >= 0.55f) &&
                                    (std::abs(cp.l10_imb) >= 0.75f);

                            if (c_turn) off_mask |= trig_wake_turnover;
                            if (c_imb) off_mask |= trig_wake_l10_imb;
                        }
                    }
                }
            }

            std::uint8_t def_mask = 0;
            bool c_def_lim = false;
            bool c_def_adv = false;
            bool c_def_dep = false;
            [[maybe_unused]] double min_limit_dist = std::numeric_limits<double>::infinity();
            if constexpr (EnableDefensive) {
                if (def_wake_count < eff_max_def_wakes && !cp.r_conflict &&
                    (cp.two_sided || cp.bid1_ok || cp.ask1_ok)) {
                    const bool has_two_sided_limits = has_limits && cp.two_sided && (cp.mid > 0.0);
                    double d_up = std::numeric_limits<double>::infinity();
                    double d_dn = std::numeric_limits<double>::infinity();
                    if (has_two_sided_limits) {
                        d_up = (lim_up - cp.mid) / cp.mid * 1e4;
                        d_dn = (cp.mid - lim_dn) / cp.mid * 1e4;
                        min_limit_dist = std::min(d_up, d_dn);
                        // Reset danger-ring anchor whenever price exits > 450bp, even during cooldown.
                        if (min_limit_dist > def_near_limit_reset_bp) {
                            best_min_limit_dist_triggered = def_near_limit_bp;
                        }
                    }
                    const I req_def_cd = IsV4
                        ? v4_debounce_ns
                        : ((has_two_sided_limits && min_limit_dist < def_urgent_limit_bp)
                               ? def_urgent_cooldown_ns
                               : def_cooldown_ns);
                    if (last_def_wake_eff == missing || eff_k - last_def_wake_eff >= req_def_cd) {
                        const I sess_open_ns = in_am ? am_open_ns : pm_open_ns;
                        const auto k_30s = last_causal_le(r_stream, eff_k - 30 * sec);
                        const bool valid_k30s =
                            (k_30s >= 0 && r_stream[static_cast<std::size_t>(k_30s)].eff >= sess_open_ns);
                        if (valid_k30s) {
                            const auto& cp_30s = r_stream[static_cast<std::size_t>(k_30s)];
                            const bool has_ret_30s =
                                cp.two_sided && cp.mid > 0.0 && cp_30s.two_sided && cp_30s.mid > 0.0;
                            const double ret_30s_bp =
                                has_ret_30s ? ((cp.mid / cp_30s.mid - 1.0) * 1e4) : 0.0;

                            // 1) Edge + worsening danger-ring near-limit trigger
                            if (has_two_sided_limits && min_limit_dist < def_near_limit_bp &&
                                cp_30s.two_sided && cp_30s.mid > 0.0) {
                                const double prev_d_up = (lim_up - cp_30s.mid) / cp_30s.mid * 1e4;
                                const double prev_d_dn = (cp_30s.mid - lim_dn) / cp_30s.mid * 1e4;
                                const double prev_30s_min_limit_dist = std::min(prev_d_up, prev_d_dn);
                                const bool worsening_30s =
                                    (min_limit_dist <= prev_30s_min_limit_dist - def_near_limit_30s_worsen_bp);
                                const bool ring_ok =
                                    (best_min_limit_dist_triggered >= def_near_limit_bp) ||
                                    (min_limit_dist <= best_min_limit_dist_triggered - def_near_limit_ring_step_bp);
                                c_def_lim = worsening_30s && ring_ok;
                            }

                            // 2) Board-heterogeneous 30s sharp move (10% boards: 110bp, 20% boards: 160bp)
                            const bool is_20pct_board = (board_id == 1 || board_id == 3);
                            const double adv_thresh =
                                is_20pct_board ? def_adverse_30s_bp_20pct : def_adverse_30s_bp_10pct;
                            c_def_adv = has_ret_30s && (std::abs(ret_30s_bp) > adv_thresh);

                            // 3) Directional protective-cushion vacuum collapse
                            if (!cp_30s.r_conflict) {
                                const bool ask_col =
                                    (cp_30s.d10_ask_rmb >= def_depth_collapse_floor_rmb) &&
                                    (cp.d10_ask_rmb < def_depth_collapse_ratio * cp_30s.d10_ask_rmb) &&
                                    (cp.d10_ask_rmb < def_depth_collapse_abs_ceiling_rmb);
                                const bool bid_col =
                                    (cp_30s.d10_bid_rmb >= def_depth_collapse_floor_rmb) &&
                                    (cp.d10_bid_rmb < def_depth_collapse_ratio * cp_30s.d10_bid_rmb) &&
                                    (cp.d10_bid_rmb < def_depth_collapse_abs_ceiling_rmb);
                                const bool ask_pressure =
                                    (has_ret_30s && ret_30s_bp >= def_depth_collapse_ret_pressure_bp) ||
                                    (has_two_sided_limits && d_up < def_depth_collapse_near_limit_bp);
                                const bool bid_pressure =
                                    (has_ret_30s && ret_30s_bp <= -def_depth_collapse_ret_pressure_bp) ||
                                    (has_two_sided_limits && d_dn < def_depth_collapse_near_limit_bp);
                                c_def_dep = (ask_col && ask_pressure) || (bid_col && bid_pressure);
                            }
                        }

                        if (c_def_lim) def_mask |= trig_def_near_limit;
                        if (c_def_adv) def_mask |= trig_def_adverse_30s;
                        if (c_def_dep) def_mask |= trig_def_depth_collapse;
                    }
                }
            }

            const std::uint8_t combined_mask = static_cast<std::uint8_t>(off_mask | def_mask);
            if (combined_mask != 0) {
                targets.push_back(DecisionTarget{
                    eff_k, combined_mask, UseV5Grid ? nearest_diurnal_slot_v5(eff_k) : nearest_diurnal_slot(eff_k)});
                if (off_mask != 0) {
                    if constexpr (IsV4) {
                        if (c_turn) last_turn_wake_eff = eff_k;
                        if (c_pulse || c_imb) last_wake_eff = eff_k;
                    } else {
                        last_wake_eff = eff_k;
                    }
                    ++wake_count;
                    ++diag.wakeup_off_rows;
                    if (c_turn) ++diag.wakeup_turnover;
                    if (c_pulse) ++diag.wakeup_price_pulse;
                    if (c_imb) ++diag.wakeup_l10_imb;
                }
                if constexpr (EnableDefensive) {
                    if (def_mask != 0) {
                        last_def_wake_eff = eff_k;
                        ++def_wake_count;
                        ++diag.wakeup_def_rows;
                        if (off_mask == 0) ++diag.wakeup_def_only_rows;
                        else ++diag.wakeup_merged_off_def_rows;
                        if (c_def_lim) {
                            ++diag.wakeup_def_near_limit;
                            best_min_limit_dist_triggered =
                                std::min(best_min_limit_dist_triggered, min_limit_dist);
                        }
                        if (c_def_adv) ++diag.wakeup_def_adverse_30s;
                        if (c_def_dep) ++diag.wakeup_def_depth_collapse;
                    }
                }
            }
        }
    }

    std::sort(targets.begin(), targets.end(), [](const DecisionTarget& a, const DecisionTarget& b) {
        return std::tie(a.t_dec, a.trig) < std::tie(b.t_dec, b.trig);
    });
    for (std::size_t ti = 1; ti < targets.size(); ++ti) {
        require(targets[ti].t_dec > targets[ti - 1].t_dec,
                "duplicate decision_at_ns target emitted for stock");
    }

    const auto idx_1456 = last_causal_le(r_stream, pm_exit_sess_ns);
    const float close_1456_b1 =
        (idx_1456 >= 0) ? static_cast<float>(r_stream[static_cast<std::size_t>(idx_1456)].bid1) : 0.0f;
    const float close_1456_a1 =
        (idx_1456 >= 0) ? static_cast<float>(r_stream[static_cast<std::size_t>(idx_1456)].ask1) : 0.0f;
    const auto exec_1456 = query_exec_1m(e_stream, pm_exit_sess_ns, lim_up, lim_dn, has_limits, diag);
    const auto next_1456 = query_next_snap_taker(e_stream, raw_rows, pm_exit_sess_ns, diag, false);

    auto prefix_delta = [&](const std::vector<double>& pref, std::ptrdiff_t k_now, I t_past) -> double {
        if (k_now < 0) return 0.0;
        const auto k_old = last_causal_le(r_stream, t_past);
        const double base = (k_old >= 0) ? pref[static_cast<std::size_t>(k_old)] : 0.0;
        return std::max(0.0, pref[static_cast<std::size_t>(k_now)] - base);
    };

    auto mid_ret_bp = [&](double mid_now, I t_past) -> float {
        if (!(mid_now > 0.0)) return qnan_f();
        const auto k_old = last_causal_le(r_stream, t_past);
        if (k_old < 0) return qnan_f();
        const double mid_old = r_stream[static_cast<std::size_t>(k_old)].mid;
        if (!(mid_old > 0.0)) return qnan_f();
        return static_cast<float>((mid_now / mid_old - 1.0) * 1e4);
    };

    auto set_all_nan_base_features = [](RowT& row) {
        row.snap_l1_imb = qnan_f();
        row.snap_l3_imb = qnan_f();
        row.snap_l5_imb = qnan_f();
        row.snap_l10_imb = qnan_f();
        row.snap_book_slope_buy = qnan_f();
        row.snap_book_slope_sell = qnan_f();
        row.snap_total_qty_overhang = qnan_f();
        row.snap_microprice_dev_bp = qnan_f();
        row.snap_spread_bp = qnan_f();
        row.snap_flow_signed_15s = qnan_f();
        row.snap_flow_signed_60s = qnan_f();
        row.snap_flow_signed_300s = qnan_f();
        row.dist_to_limit_up_bp = qnan_f();
        row.dist_to_limit_down_bp = qnan_f();
        row.ret_1m_bp = qnan_f();
        row.ret_3m_bp = qnan_f();
        row.ret_5m_bp = qnan_f();
        row.ret_15m_bp = qnan_f();
        row.ret_from_open_bp = qnan_f();
        row.vwap_dev_1m_bp = qnan_f();
    };

    const EtfRefSeries* sector_etf_ptr = nullptr;
    if (etf_ctx && !sector_etf_code.empty()) {
        auto it = etf_ctx->by_code.find(std::string(sector_etf_code));
        if (it != etf_ctx->by_code.end()) sector_etf_ptr = &it->second;
    }

    std::deque<std::pair<std::size_t, double>> dq_valid, dq_max, dq_min;
    std::size_t dq_push_idx = 0;
    bool cur_dq_is_am = true;

    for (const auto& tgt : targets) {
        RowT row{};
        row.decision_at_ns = tgt.t_dec;
        row.code_idx = code_idx;
        row.market_board = board_id;
        row.trigger_kind = tgt.trig;
        row.slot_id = tgt.slot;
        if (stock.st) row.state_flags |= flag_is_st;
        if (l1_halted) row.state_flags |= flag_l1_halted;
        if constexpr (IsV4) {
            if (tgt.t_dec >= open5m_timely_cutoff_ns && open5m_timely) {
                row.state_flags |= flag_open5m_rclock_timely;
            }
            row.pre_buy_sweep_25k_bp = qnan_f();
            row.pre_buy_sweep_100k_bp = qnan_f();
            row.pre_sell_sweep_25k_bp = qnan_f();
            row.pre_sell_sweep_100k_bp = qnan_f();
            row.open_gap_rclock_bp = qnan_f();
            row.rclock_5m_upper_wick_ratio = qnan_f();
            row.rclock_5m_lower_wick_ratio = qnan_f();
            row.rclock_5m_turn_surge_ratio = qnan_f();
        }

        // Auction two-segment features (strictly causal <= 09:25:00 <= tgt.t_dec)
        if (auc_feat.any_valid && auc_feat.max_avail_ns <= tgt.t_dec) {
            row.auc_0915_0920_virtual_drift_bp = auc_feat.seg1_drift_bp;
            row.auc_0920_0925_irrevocable_drift_bp = auc_feat.seg2_drift_bp;
            row.auc_two_seg_divergence_bp = auc_feat.two_seg_div_bp;
            row.auc_0925_unmatched_imbalance_ratio = auc_feat.unmatched_imb_ratio;
            row.max_feature_available_at_ns = std::max(row.max_feature_available_at_ns, auc_feat.max_avail_ns);
        } else {
            row.auc_0915_0920_virtual_drift_bp = qnan_f();
            row.auc_0920_0925_irrevocable_drift_bp = qnan_f();
            row.auc_two_seg_divergence_bp = qnan_f();
            row.auc_0925_unmatched_imbalance_ratio = qnan_f();
        }

        // 159xxx ETF strictly causal R-clock lead-lag features
        if (etf_ctx) {
            const auto& broad_vec = (board_id == 3) ? etf_ctx->broad_chinext : etf_ctx->broad_main;
            const auto [b15, av15] = query_etf_basket_ret_bp(broad_vec, tgt.t_dec, 15 * sec);
            const auto [b60, av60] = query_etf_basket_ret_bp(broad_vec, tgt.t_dec, 60 * sec);
            row.etf_159_broad_rclock_lead_15s_bp = b15;
            row.etf_159_broad_rclock_lead_60s_bp = b60;
            row.max_feature_available_at_ns = std::max(row.max_feature_available_at_ns, std::max(av15, av60));
            if (sector_etf_ptr) {
                const auto [ok_s, val_s] = query_etf_ret_bp(*sector_etf_ptr, tgt.t_dec, 60 * sec);
                if (ok_s) {
                    row.etf_159_sector_rclock_lead_60s_bp = static_cast<float>(val_s.first);
                    row.max_feature_available_at_ns = std::max(row.max_feature_available_at_ns, val_s.second);
                } else {
                    row.etf_159_sector_rclock_lead_60s_bp = b60;
                }
            } else {
                row.etf_159_sector_rclock_lead_60s_bp = b60;
            }
        } else {
            row.etf_159_broad_rclock_lead_15s_bp = qnan_f();
            row.etf_159_broad_rclock_lead_60s_bp = qnan_f();
            row.etf_159_sector_rclock_lead_60s_bp = qnan_f();
        }

        const auto k_now = last_causal_le(r_stream, tgt.t_dec);
        if (k_now < 0) {
            set_all_nan_base_features(row);
        } else {
            const auto& cp = r_stream[static_cast<std::size_t>(k_now)];
            const auto& raw = raw_rows[cp.raw_idx];
            row.max_feature_available_at_ns = std::max(row.max_feature_available_at_ns, cp.eff);
            if constexpr (Version >= 3) {
                row.pre_d10_ask_rmb = cp.r_conflict ? 0.0f : static_cast<float>(cp.d10_ask_rmb);
                row.pre_d10_bid_rmb = cp.r_conflict ? 0.0f : static_cast<float>(cp.d10_bid_rmb);
            }
            if constexpr (IsV4) {
                if (!cp.r_conflict) {
                    const auto [pb25_lock, pb25_bp] =
                        sweep_ten_levels(raw.levels[0], raw.total_qty[0], true, v4_sweep_25k_rmb);
                    const auto [pb100_lock, pb100_bp] =
                        sweep_ten_levels(raw.levels[0], raw.total_qty[0], true, taker_sweep_notional_rmb);
                    const auto [ps25_lock, ps25_bp] =
                        sweep_ten_levels(raw.levels[1], raw.total_qty[1], false, v4_sweep_25k_rmb);
                    const auto [ps100_lock, ps100_bp] =
                        sweep_ten_levels(raw.levels[1], raw.total_qty[1], false, taker_sweep_notional_rmb);
                    row.pre_buy_sweep_25k_bp = pb25_lock ? qnan_f() : pb25_bp;
                    row.pre_buy_sweep_100k_bp = pb100_lock ? qnan_f() : pb100_bp;
                    row.pre_sell_sweep_25k_bp = ps25_lock ? qnan_f() : ps25_bp;
                    row.pre_sell_sweep_100k_bp = ps100_lock ? qnan_f() : ps100_bp;
                }
                if (!l1_halted && cp.open_px > 0.0 && prev_close_px > 0.0) {
                    row.open_gap_rclock_bp = static_cast<float>((cp.open_px / prev_close_px - 1.0) * 1e4);
                }
            }
            row.pre_bid1 = static_cast<float>(cp.bid1);
            row.pre_ask1 = static_cast<float>(cp.ask1);
            row.last_price = static_cast<float>(cp.last_px);
            const double turn_1m = prefix_delta(pref_ut, k_now, tgt.t_dec - 60 * sec);
            const double vol_1m = prefix_delta(pref_vol, k_now, tgt.t_dec - 60 * sec);
            const double turn_3m = prefix_delta(pref_ut, k_now, tgt.t_dec - 180 * sec);
            row.turnover_1m_rmb = static_cast<float>(turn_1m);
            row.turnover_3m_rmb = static_cast<float>(turn_3m);

            if (cp.book_valid) {
                row.state_flags |= flag_book_valid;
                const auto& ask_lv = raw.levels[0];
                const auto& bid_lv = raw.levels[1];
                row.snap_l1_imb = compute_k_imb(ask_lv, bid_lv, 1);
                row.snap_l3_imb = compute_k_imb(ask_lv, bid_lv, 3);
                row.snap_l5_imb = compute_k_imb(ask_lv, bid_lv, 5);
                row.snap_l10_imb = cp.l10_imb;
                row.snap_book_slope_buy = compute_book_slope(bid_lv, cp.mid, false);
                row.snap_book_slope_sell = compute_book_slope(ask_lv, cp.mid, true);

                if (raw.total_qty[0] >= 0 && raw.total_qty[1] >= 0) {
                    const double a_tot = static_cast<double>(raw.total_qty[0]) / scale;
                    const double b_tot = static_cast<double>(raw.total_qty[1]) / scale;
                    const double s_tot = b_tot + a_tot;
                    row.snap_total_qty_overhang = s_tot > 0.0 ? static_cast<float>((b_tot - a_tot) / s_tot) : 0.0f;
                } else {
                    row.snap_total_qty_overhang = qnan_f();
                }

                const double bq1 = static_cast<double>(bid_lv[0].qty) / scale;
                const double aq1 = static_cast<double>(ask_lv[0].qty) / scale;
                const double micro = (cp.bid1 * aq1 + cp.ask1 * bq1) / (bq1 + aq1);
                row.snap_microprice_dev_bp = static_cast<float>((micro - cp.mid) / cp.mid * 1e4);
                row.snap_spread_bp = static_cast<float>((cp.ask1 - cp.bid1) / cp.mid * 1e4);

                const double d5_notional = compute_top_k_notional(ask_lv, bid_lv, 5);
                auto signed_flow = [&](I win_ns) -> float {
                    const auto k_old = last_causal_le(r_stream, tgt.t_dec - win_ns);
                    const double st_d = pref_st[static_cast<std::size_t>(k_now)] -
                                        (k_old >= 0 ? pref_st[static_cast<std::size_t>(k_old)] : 0.0);
                    const double ut_d = std::max(
                        0.0, pref_ut[static_cast<std::size_t>(k_now)] -
                                 (k_old >= 0 ? pref_ut[static_cast<std::size_t>(k_old)] : 0.0));
                    return static_cast<float>(st_d / (ut_d + 0.5 * d5_notional + 10'000.0));
                };
                row.snap_flow_signed_15s = signed_flow(15 * sec);
                row.snap_flow_signed_60s = signed_flow(60 * sec);
                row.snap_flow_signed_300s = signed_flow(300 * sec);

                if (has_limits) {
                    row.dist_to_limit_up_bp = static_cast<float>((lim_up - cp.mid) / cp.mid * 1e4);
                    row.dist_to_limit_down_bp = static_cast<float>((cp.mid - lim_dn) / cp.mid * 1e4);
                } else {
                    row.dist_to_limit_up_bp = no_limit_dist_bp;
                    row.dist_to_limit_down_bp = no_limit_dist_bp;
                }

                row.ret_1m_bp = mid_ret_bp(cp.mid, tgt.t_dec - 60 * sec);
                row.ret_3m_bp = mid_ret_bp(cp.mid, tgt.t_dec - 180 * sec);
                row.ret_5m_bp = mid_ret_bp(cp.mid, tgt.t_dec - 300 * sec);
                row.ret_15m_bp = mid_ret_bp(cp.mid, tgt.t_dec - 900 * sec);
                row.ret_from_open_bp = (cp.open_px > 0.0)
                                           ? static_cast<float>((cp.mid / cp.open_px - 1.0) * 1e4)
                                           : qnan_f();
                if (vol_1m > 0.0 && turn_1m > 0.0) {
                    const double vwap_past = turn_1m / vol_1m;
                    row.vwap_dev_1m_bp = static_cast<float>((cp.mid / vwap_past - 1.0) * 1e4);
                } else {
                    row.vwap_dev_1m_bp = 0.0f;
                }
            } else {
                set_all_nan_base_features(row);
            }
        }
        if constexpr (IsV4) {
            const bool is_am_t = (tgt.t_dec < am_close_ns);
            const I sess_open_t = is_am_t ? am_open_ns : pm_open_ns;
            if (is_am_t != cur_dq_is_am) {
                dq_valid.clear();
                dq_max.clear();
                dq_min.clear();
                cur_dq_is_am = is_am_t;
            }
            const I win_start = std::max(tgt.t_dec - 300 * sec, sess_open_t);
            while (dq_push_idx < m_len && r_stream[dq_push_idx].eff <= tgt.t_dec) {
                const auto& pt = r_stream[dq_push_idx];
                if (pt.eff >= sess_open_t && !pt.r_conflict) {
                    const double px_pt = (pt.two_sided && pt.mid > 0.0)
                                             ? pt.mid
                                             : (pt.last_px > 0.0 ? pt.last_px : 0.0);
                    if (px_pt > 0.0) {
                        dq_valid.emplace_back(dq_push_idx, px_pt);
                        while (!dq_max.empty() && dq_max.back().second <= px_pt) dq_max.pop_back();
                        dq_max.emplace_back(dq_push_idx, px_pt);
                        while (!dq_min.empty() && dq_min.back().second >= px_pt) dq_min.pop_back();
                        dq_min.emplace_back(dq_push_idx, px_pt);
                    }
                }
                ++dq_push_idx;
            }
            while (!dq_valid.empty() && r_stream[dq_valid.front().first].eff < win_start) dq_valid.pop_front();
            while (!dq_max.empty() && r_stream[dq_max.front().first].eff < win_start) dq_max.pop_front();
            while (!dq_min.empty() && r_stream[dq_min.front().first].eff < win_start) dq_min.pop_front();

            if (!l1_halted && !dq_valid.empty()) {
                const double o_px = dq_valid.front().second;
                const double c_px = dq_valid.back().second;
                const double hi_px = dq_max.front().second;
                const double lo_px = dq_min.front().second;
                const double rng = hi_px - lo_px;
                if (rng <= 1e-9) {
                    row.rclock_5m_upper_wick_ratio = 0.0f;
                    row.rclock_5m_lower_wick_ratio = 0.0f;
                } else {
                    row.rclock_5m_upper_wick_ratio =
                        static_cast<float>(std::clamp((hi_px - std::max(o_px, c_px)) / rng, 0.0, 1.0));
                    row.rclock_5m_lower_wick_ratio =
                        static_cast<float>(std::clamp((std::min(o_px, c_px) - lo_px) / rng, 0.0, 1.0));
                }
            }
            if (!l1_halted && k_now >= 0) {
                const double dt_s = std::max(1.0, static_cast<double>(tgt.t_dec - win_start) / static_cast<double>(sec));
                const double turn_5m_rate = prefix_delta(pref_ut, k_now, win_start) * (300.0 / dt_s);
                const double elapsed_cont_min =
                    is_am_t ? (static_cast<double>(tgt.t_dec - am_open_ns) / static_cast<double>(minute))
                            : (120.0 + static_cast<double>(tgt.t_dec - pm_open_ns) / static_cast<double>(minute));
                const double base_5m =
                    (prior_t3m_rmb > 0.0)
                        ? (prior_t3m_rmb * (5.0 / 3.0))
                        : (pref_ut[static_cast<std::size_t>(k_now)] * (5.0 / std::max(elapsed_cont_min, 5.0)));
                row.rclock_5m_turn_surge_ratio =
                    static_cast<float>(turn_5m_rate / std::max(base_5m, v4_turn_surge_base_floor_5m_rmb));
            }
        }
        require(row.max_feature_available_at_ns <= row.decision_at_ns,
                "max_feature_available_at_ns exceeded decision_at_ns");

        // Post-decision entry anchors: next-1m VWAP + t0+3s causal_next_snap_taker (e>t_dec && r>t_dec)
        const auto ex_in = query_exec_1m(e_stream, tgt.t_dec, lim_up, lim_dn, has_limits, diag);
        row.entry_1m_vwap = ex_in.vwap;
        row.entry_1m_volume = ex_in.volume;
        if (ex_in.buy_locked) row.state_flags |= flag_entry_1m_buy_locked;
        if (ex_in.sell_locked) row.state_flags |= flag_entry_1m_sell_locked;

        const auto nx_in = query_next_snap_taker(e_stream, raw_rows, tgt.t_dec, diag, true);
        row.entry_next_snap_avail_ns = nx_in.avail_ns;
        row.entry_next_snap_bid1 = nx_in.bid1;
        row.entry_next_snap_ask1 = nx_in.ask1;
        row.entry_buy_sweep_extra_bp = nx_in.buy_sweep_extra_bp;
        row.entry_sell_sweep_extra_bp = nx_in.sell_sweep_extra_bp;
        if constexpr (Version >= 3) {
            row.entry_next_d10_ask_rmb = nx_in.next_d10_ask_rmb;
            row.entry_next_d10_bid_rmb = nx_in.next_d10_bid_rmb;
        }
        if (nx_in.buy_locked) row.state_flags |= flag_entry_next_buy_locked;
        if (nx_in.sell_locked) row.state_flags |= flag_entry_next_sell_locked;

        // 6 exit horizons (+3m, +5m, +15m, +30m, +60m, session_end)
        for (std::size_t h = 0; h < n_exit_horizons; ++h) {
            const I t_exit = exit_decision_ns(tgt.t_dec, h);
            const auto k_ex = last_causal_le(r_stream, t_exit);
            if (k_ex >= 0) {
                row.exit_bid1[h] = static_cast<float>(r_stream[static_cast<std::size_t>(k_ex)].bid1);
                row.exit_ask1[h] = static_cast<float>(r_stream[static_cast<std::size_t>(k_ex)].ask1);
            }
            const auto ex_out = query_exec_1m(e_stream, t_exit, lim_up, lim_dn, has_limits, diag);
            row.exit_vwap_1m[h] = ex_out.vwap;
            row.exit_vol_1m[h] = ex_out.volume;
            if (ex_out.buy_locked) row.exit_lock_flags |= exit_1m_buy_bit(h);
            if (ex_out.sell_locked) row.exit_lock_flags |= exit_1m_sell_bit(h);

            const auto nx_out = query_next_snap_taker(e_stream, raw_rows, t_exit, diag, false);
            row.exit_next_bid1[h] = nx_out.bid1;
            row.exit_next_ask1[h] = nx_out.ask1;
            row.exit_next_buy_sweep_extra_bp[h] = nx_out.buy_sweep_extra_bp;
            row.exit_next_sell_sweep_extra_bp[h] = nx_out.sell_sweep_extra_bp;
            if (nx_out.buy_locked) row.exit_lock_flags |= exit_next_buy_bit(h);
            if (nx_out.sell_locked) row.exit_lock_flags |= exit_next_sell_bit(h);
        }

        row.close_1456_bid1 = close_1456_b1;
        row.close_1456_ask1 = close_1456_a1;
        row.close_1456_next_bid1 = next_1456.bid1;
        row.close_1456_next_ask1 = next_1456.ask1;
        if (exec_1456.buy_locked) row.exit_lock_flags |= close_1456_1m_buy_bit;
        if (exec_1456.sell_locked) row.exit_lock_flags |= close_1456_1m_sell_bit;
        if (next_1456.buy_locked) row.exit_lock_flags |= close_1456_next_buy_bit;
        if (next_1456.sell_locked) row.exit_lock_flags |= close_1456_next_sell_bit;

        if (tgt.trig == trig_grid) ++diag.grid_rows;
        else ++diag.wakeup_rows;
        out_rows.push_back(row);
    }
}

} // namespace

void extract_stock_panel(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                         const std::vector<PanelSnapshot>& raw_rows,
                         std::vector<PanelRow>& out_rows, PanelDiag& diag,
                         const EtfRefContext* etf_ctx, View sector_etf_code) {
    extract_stock_panel_impl<PanelRow, 2>(
        stock, code_idx, l1_halted, raw_rows, out_rows, diag, etf_ctx, sector_etf_code);
}

void extract_stock_panel_v3(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                            const std::vector<PanelSnapshot>& raw_rows,
                            std::vector<PanelRowV3>& out_rows, PanelDiag& diag,
                            const EtfRefContext* etf_ctx, View sector_etf_code) {
    extract_stock_panel_impl<PanelRowV3, 3>(
        stock, code_idx, l1_halted, raw_rows, out_rows, diag, etf_ctx, sector_etf_code);
}

void extract_stock_panel_v4(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                            const std::vector<PanelSnapshot>& raw_rows,
                            std::vector<PanelRowV4>& out_rows, PanelDiag& diag,
                            const EtfRefContext* etf_ctx, View sector_etf_code,
                            const PanelV4StockPriors* priors) {
    extract_stock_panel_impl<PanelRowV4, 4>(
        stock, code_idx, l1_halted, raw_rows, out_rows, diag, etf_ctx, sector_etf_code, priors);
}

void extract_stock_panel_v5(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                            const std::vector<PanelSnapshot>& raw_rows,
                            std::vector<PanelRowV4>& out_rows, PanelDiag& diag,
                            const EtfRefContext* etf_ctx, View sector_etf_code,
                            const PanelV4StockPriors* priors) {
    extract_stock_panel_impl<PanelRowV4, 5>(
        stock, code_idx, l1_halted, raw_rows, out_rows, diag, etf_ctx, sector_etf_code, priors);
}

} // namespace t0
