#include "panel.hpp"
#include <algorithm>
#include <cmath>
#include <limits>

namespace t0 {
namespace {

constexpr float qnan_f() { return std::numeric_limits<float>::quiet_NaN(); }

constexpr std::size_t max_wakeups_per_stock_day = 2;
constexpr I wake_cooldown_ns = 600 * sec;
constexpr double wake_money_floor_rmb = 600'000.0;
constexpr double wake_rate_mult = 10.0;
constexpr double wake_base_floor_rmb = 15'000.0;
constexpr double limit_price_eps = 1e-4;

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

struct EventPoint {
    I e{};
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
};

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

ExecWindow1m query_exec_1m(const std::vector<EventPoint>& e_stream, I t_dec,
                           double lim_up, double lim_dn, bool has_limits) {
    ExecWindow1m out{};
    if (e_stream.empty()) {
        out.buy_locked = true;
        out.sell_locked = true;
        return out;
    }
    const I t_end = t_dec + 60 * sec;
    const auto it0 = std::upper_bound(
        e_stream.begin(), e_stream.end(), t_dec,
        [](I t, const EventPoint& p) { return t < p.e; });
    const auto it1 = std::upper_bound(
        e_stream.begin(), e_stream.end(), t_end,
        [](I t, const EventPoint& p) { return t < p.e; });

    // No new snapshots inside (t_dec, t_dec + 60s]: inherit book lock state from latest <= t_dec snapshot.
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

std::ptrdiff_t last_causal_le(const std::vector<CausalPoint>& r_stream, I t) {
    const auto it = std::upper_bound(
        r_stream.begin(), r_stream.end(), t,
        [](I val, const CausalPoint& p) { return val < p.eff; });
    if (it == r_stream.begin()) return -1;
    return (it - r_stream.begin()) - 1;
}

} // namespace

std::uint8_t encode_market_board(View code) {
    if (code.starts_with("60")) return 0;
    if (code.starts_with("688")) return 1;
    if (code.starts_with("00")) return 2;
    if (code.starts_with("300")) return 3;
    throw std::runtime_error("unsupported code prefix for dual-market panel");
}

void extract_stock_panel(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                         const std::vector<PanelSnapshot>& raw_rows,
                         std::vector<PanelRow>& out_rows, PanelDiag& diag) {
    const std::uint8_t board_id = encode_market_board(stock.code);
    const double lim_up = stock.up > 0 ? static_cast<double>(stock.up) / scale : 0.0;
    const double lim_dn = stock.down > 0 ? static_cast<double>(stock.down) / scale : 0.0;
    const bool has_limits = (lim_up > 0.0 && lim_dn > 0.0 && lim_up >= lim_dn);

    diag.raw_rows += raw_rows.size();

    // 1. Clean E_stream for post-decision (t, t+60s] incremental VWAP, volume & lock checks.
    std::vector<std::size_t> e_order(raw_rows.size());
    for (std::size_t i = 0; i < raw_rows.size(); ++i) e_order[i] = i;
    std::sort(e_order.begin(), e_order.end(), [&](std::size_t a, std::size_t b) {
        return std::tie(raw_rows[a].e, raw_rows[a].r) < std::tie(raw_rows[b].e, raw_rows[b].r);
    });

    std::vector<EventPoint> e_stream;
    e_stream.reserve(raw_rows.size());
    std::uint32_t cur_epoch = 0;
    for (std::size_t idx = 0; idx < e_order.size();) {
        const auto& first = raw_rows[e_order[idx]];
        bool conflict = false;
        std::size_t j = idx + 1;
        while (j < e_order.size() && raw_rows[e_order[j]].e == first.e) {
            const auto& other = raw_rows[e_order[j]];
            conflict = conflict || (other.turnover != first.turnover) ||
                       (other.volume != first.volume) ||
                       (other.levels[0][0] != first.levels[0][0]) ||
                       (other.levels[1][0] != first.levels[1][0]);
            ++j;
        }
        idx = j;
        if (conflict) {
            ++diag.e_conflicts;
            ++cur_epoch;
            continue;
        }
        if (first.turnover < 0 || first.volume < 0) continue;
        const bool ask_ok = level1_present(first.levels[0][0], first.total_qty[0]);
        const bool bid_ok = level1_present(first.levels[1][0], first.total_qty[1]);
        const double ask_px = ask_ok ? static_cast<double>(first.levels[0][0].price) / scale : 0.0;
        const double bid_px = bid_ok ? static_cast<double>(first.levels[1][0].price) / scale : 0.0;
        const double tv = static_cast<double>(first.turnover) / scale;
        const double vl = static_cast<double>(first.volume) / scale;
        if (!e_stream.empty() &&
            (vl < e_stream.back().volume || tv < e_stream.back().turnover)) {
            ++diag.volume_resets;
            ++cur_epoch;
        }
        e_stream.push_back(EventPoint{first.e, tv, vl, cur_epoch, ask_ok, bid_ok, ask_px, bid_px});
    }
    diag.e_clean_rows += e_stream.size();

    // 2. Zero-copy strictly causal R-clock frontier: eff = max(E, R) <= t, dropping R=null/other-day/stale.
    struct ValidIdx {
        I eff;
        I e;
        std::uint32_t idx;
    };
    std::vector<ValidIdx> r_candidates;
    r_candidates.reserve(raw_rows.size());
    for (std::size_t i = 0; i < raw_rows.size(); ++i) {
        const auto& r_row = raw_rows[i];
        if (r_row.r == missing) {
            ++diag.r_null_dropped;
            continue;
        }
        if (r_row.r < 0 || r_row.r >= 86400 * sec) {
            ++diag.r_other_day_dropped;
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
                other.cancel != ref_row.cancel ||
                other.turnover != ref_row.turnover ||
                other.volume != ref_row.volume) {
                r_conflict = true;
            }
        }
        frontier_max_e = best_e;
        i = j;

        if (r_conflict) ++diag.r_conflicts;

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

        r_stream.push_back(CausalPoint{
            cur_eff, best_e, ref_row.r, ref_idx,
            bid_ok ? bid1 : 0.0,
            ask_ok ? ask1 : 0.0,
            mid, known_open_px, known_last_px,
            l10_imb,
            two_ok, book_valid, bid_ok, ask_ok, r_conflict
        });
    }
    diag.r_frontier_rows += r_stream.size();

    // 3. Prefix sums along R_stream referencing raw_rows in-place.
    const std::size_t m_len = r_stream.size();
    std::vector<double> pref_ut(m_len, 0.0);
    std::vector<double> pref_vol(m_len, 0.0);
    std::vector<double> pref_st(m_len, 0.0);
    std::vector<double> pref_cbuy(m_len, 0.0);
    std::vector<double> pref_csell(m_len, 0.0);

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

        double dcb = 0.0, dcs = 0.0;
        if (cur_raw.cancel[0] >= 0 && prv_raw.cancel[0] >= 0 && cur_raw.cancel[0] >= prv_raw.cancel[0])
            dcb = static_cast<double>(cur_raw.cancel[0] - prv_raw.cancel[0]) / scale;
        if (cur_raw.cancel[1] >= 0 && prv_raw.cancel[1] >= 0 && cur_raw.cancel[1] >= prv_raw.cancel[1])
            dcs = static_cast<double>(cur_raw.cancel[1] - prv_raw.cancel[1]) / scale;
        pref_cbuy[k] = pref_cbuy[k - 1] + dcb;
        pref_csell[k] = pref_csell[k - 1] + dcs;
    }

    // 4. Collect fixed 16 grid targets + strictly causal R-clock wakeup targets (with exact L10 imbalance).
    struct DecisionTarget {
        I t_dec;
        std::uint8_t trig;
        std::uint8_t slot;
    };
    std::vector<DecisionTarget> targets;
    targets.reserve(n_decision_cutoffs + max_wakeups_per_stock_day);
    for (std::size_t s = 0; s < n_decision_cutoffs; ++s) {
        targets.push_back(DecisionTarget{decision_cutoffs[s], trig_grid, static_cast<std::uint8_t>(s)});
    }

    if (!l1_halted && m_len >= 2) {
        I last_wake_eff = missing;
        std::size_t wake_count = 0;

        for (std::size_t k = 1; k < m_len && wake_count < max_wakeups_per_stock_day; ++k) {
            const auto& cp = r_stream[k];
            const I eff_k = cp.eff;
            const bool in_am = (eff_k >= am_wake_min_ns && eff_k <= am_wake_max_ns);
            const bool in_pm = (eff_k >= pm_wake_min_ns && eff_k <= pm_wake_max_ns);
            if ((!in_am && !in_pm) || !cp.two_sided) continue;
            if (last_wake_eff != missing && eff_k - last_wake_eff < wake_cooldown_ns) continue;
            if (std::find(decision_cutoffs.begin(), decision_cutoffs.end(), eff_k) != decision_cutoffs.end())
                continue;

            const auto k_3s = last_causal_le(r_stream, eff_k - 3 * sec);
            const auto k_300s = last_causal_le(r_stream, eff_k - 300 * sec);
            if (k_3s < 0 || k_300s < 0 || k_3s <= k_300s) continue;

            const double dt_turn_3s = pref_ut[k] - pref_ut[static_cast<std::size_t>(k_3s)];
            const double base_turn_3s =
                (pref_ut[static_cast<std::size_t>(k_3s)] - pref_ut[static_cast<std::size_t>(k_300s)]) / 99.0;
            const bool c_turn = (dt_turn_3s >= wake_money_floor_rmb) &&
                                (dt_turn_3s >= wake_rate_mult * std::max(base_turn_3s, wake_base_floor_rmb));

            const double dcb_3s = pref_cbuy[k] - pref_cbuy[static_cast<std::size_t>(k_3s)];
            const double dcs_3s = pref_csell[k] - pref_csell[static_cast<std::size_t>(k_3s)];
            const double dt_canc_3s = dcb_3s + dcs_3s;
            const double base_canc_3s =
                ((pref_cbuy[static_cast<std::size_t>(k_3s)] - pref_cbuy[static_cast<std::size_t>(k_300s)]) +
                 (pref_csell[static_cast<std::size_t>(k_3s)] - pref_csell[static_cast<std::size_t>(k_300s)])) / 99.0;
            const double canc_asym = std::abs(dcs_3s - dcb_3s) / (dt_canc_3s + 1.0);
            const bool c_canc = (dt_canc_3s >= wake_money_floor_rmb) &&
                                (dt_canc_3s >= wake_rate_mult * std::max(base_canc_3s, wake_base_floor_rmb)) &&
                                (canc_asym >= 0.55);

            const auto& cp_3s = r_stream[static_cast<std::size_t>(k_3s)];
            const bool c_imb = cp.book_valid && cp_3s.book_valid &&
                               (std::abs(cp.l10_imb - cp_3s.l10_imb) >= 0.55f) &&
                               (std::abs(cp.l10_imb) >= 0.75f);

            std::uint8_t mask = 0;
            if (c_turn) mask |= trig_wake_turnover;
            if (c_canc) mask |= trig_wake_cancel;
            if (c_imb) mask |= trig_wake_l10_imb;
            if (mask != 0) {
                targets.push_back(DecisionTarget{eff_k, mask, nearest_diurnal_slot(eff_k)});
                last_wake_eff = eff_k;
                ++wake_count;
                if (c_turn) ++diag.wakeup_turnover;
                if (c_canc) ++diag.wakeup_cancel;
                if (c_imb) ++diag.wakeup_l10_imb;
            }
        }
    }

    std::sort(targets.begin(), targets.end(), [](const DecisionTarget& a, const DecisionTarget& b) {
        return std::tie(a.t_dec, a.trig) < std::tie(b.t_dec, b.trig);
    });

    const auto idx_1456 = last_causal_le(r_stream, pm_exit_sess_ns);
    const float close_1456_b1 =
        (idx_1456 >= 0) ? static_cast<float>(r_stream[static_cast<std::size_t>(idx_1456)].bid1) : 0.0f;
    const float close_1456_a1 =
        (idx_1456 >= 0) ? static_cast<float>(r_stream[static_cast<std::size_t>(idx_1456)].ask1) : 0.0f;
    const auto exec_1456 = query_exec_1m(e_stream, pm_exit_sess_ns, lim_up, lim_dn, has_limits);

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

    auto set_all_nan_features = [](PanelRow& row) {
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
        row.snap_cancel_asym_15s = qnan_f();
        row.snap_cancel_asym_60s = qnan_f();
        row.dist_to_limit_up_bp = qnan_f();
        row.dist_to_limit_down_bp = qnan_f();
        row.ret_1m_bp = qnan_f();
        row.ret_3m_bp = qnan_f();
        row.ret_5m_bp = qnan_f();
        row.ret_15m_bp = qnan_f();
        row.ret_from_open_bp = qnan_f();
        row.vwap_dev_1m_bp = qnan_f();
    };

    for (const auto& tgt : targets) {
        PanelRow row{};
        row.decision_at_ns = tgt.t_dec;
        row.code_idx = code_idx;
        row.market_board = board_id;
        row.trigger_kind = tgt.trig;
        row.slot_id = tgt.slot;
        if (stock.st) row.state_flags |= flag_is_st;
        if (l1_halted) row.state_flags |= flag_l1_halted;

        const auto k_now = last_causal_le(r_stream, tgt.t_dec);
        if (k_now < 0) {
            row.max_feature_available_at_ns = 0;
            set_all_nan_features(row);
        } else {
            const auto& cp = r_stream[static_cast<std::size_t>(k_now)];
            const auto& raw = raw_rows[cp.raw_idx];
            row.max_feature_available_at_ns = cp.eff;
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

                auto cancel_asym = [&](I win_ns) -> float {
                    const double dcb = prefix_delta(pref_cbuy, k_now, tgt.t_dec - win_ns);
                    const double dcs = prefix_delta(pref_csell, k_now, tgt.t_dec - win_ns);
                    return static_cast<float>((dcs - dcb) / (dcs + dcb + 10'000.0));
                };
                row.snap_cancel_asym_15s = cancel_asym(15 * sec);
                row.snap_cancel_asym_60s = cancel_asym(60 * sec);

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
                set_all_nan_features(row);
            }
        }

        const auto ex_in = query_exec_1m(e_stream, tgt.t_dec, lim_up, lim_dn, has_limits);
        row.entry_1m_vwap = ex_in.vwap;
        row.entry_1m_volume = ex_in.volume;
        if (ex_in.buy_locked) row.state_flags |= flag_entry_1m_buy_locked;
        if (ex_in.sell_locked) row.state_flags |= flag_entry_1m_sell_locked;

        for (std::size_t h = 0; h < n_exit_horizons; ++h) {
            const I t_exit = exit_decision_ns(tgt.t_dec, h);
            const auto k_ex = last_causal_le(r_stream, t_exit);
            if (k_ex >= 0) {
                row.exit_bid1[h] = static_cast<float>(r_stream[static_cast<std::size_t>(k_ex)].bid1);
                row.exit_ask1[h] = static_cast<float>(r_stream[static_cast<std::size_t>(k_ex)].ask1);
            }
            const auto ex_out = query_exec_1m(e_stream, t_exit, lim_up, lim_dn, has_limits);
            row.exit_vwap_1m[h] = ex_out.vwap;
            row.exit_vol_1m[h] = ex_out.volume;
            if (ex_out.buy_locked) row.exit_lock_flags |= static_cast<std::uint16_t>(1u << (2 * h));
            if (ex_out.sell_locked) row.exit_lock_flags |= static_cast<std::uint16_t>(1u << (2 * h + 1));
        }

        row.close_1456_bid1 = close_1456_b1;
        row.close_1456_ask1 = close_1456_a1;
        if (exec_1456.buy_locked) row.exit_lock_flags |= static_cast<std::uint16_t>(1u << 8);
        if (exec_1456.sell_locked) row.exit_lock_flags |= static_cast<std::uint16_t>(1u << 9);

        if (tgt.trig == trig_grid) ++diag.grid_rows;
        else ++diag.wakeup_rows;
        out_rows.push_back(row);
    }
}

} // namespace t0
