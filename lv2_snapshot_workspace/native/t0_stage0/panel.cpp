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
};

struct CausalFlowPoint {
    I eff{};
    I e{};
    I r{};
    double bid1{};
    double ask1{};
    double mid{};
    double open_px{};
    double last_px{};
    double l1_imb{};
    double tot_imb{};
    bool two_sided{};
    bool bid1_ok{};
    bool ask1_ok{};
    bool r_conflict{};
    PanelFlowRow flow{};
};

struct FlowPrepared {
    std::vector<EventPoint> e_stream;
    std::vector<CausalFlowPoint> r_stream;
    std::vector<double> pref_ut;
    std::vector<double> pref_vol;
    std::vector<double> pref_st;
    std::vector<double> pref_cbuy;
    std::vector<double> pref_csell;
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

ExecWindow1m query_exec_1m(const std::vector<EventPoint>& e_stream, I t_dec) {
    ExecWindow1m out{};
    if (e_stream.empty()) return out;
    const I t_end = t_dec + 60 * sec;
    const auto it0 = std::upper_bound(
        e_stream.begin(), e_stream.end(), t_dec,
        [](I t, const EventPoint& p) { return t < p.e; });
    const auto it1 = std::upper_bound(
        e_stream.begin(), e_stream.end(), t_end,
        [](I t, const EventPoint& p) { return t < p.e; });

    if (it1 != it0) {
        bool any_ask = false, any_bid = false;
        for (auto it = it0; it != it1; ++it) {
            any_ask = any_ask || it->ask1_ok;
            any_bid = any_bid || it->bid1_ok;
        }
        out.buy_locked = !any_ask;
        out.sell_locked = !any_bid;
    }

    if (it0 == e_stream.begin() || it1 == it0) return out;
    const auto& p0 = *(it0 - 1);
    const auto& p1 = *(it1 - 1);
    if (p1.e <= t_dec || p1.epoch != p0.epoch) return out;
    const double dv = p1.volume - p0.volume;
    const double dt = p1.turnover - p0.turnover;
    if (dv > 0.0 && dt > 0.0 && std::isfinite(dv) && std::isfinite(dt)) {
        const double vwap = dt / dv;
        if (std::isfinite(vwap) && vwap > 0.0) {
            out.vwap = static_cast<float>(vwap);
            out.volume = static_cast<float>(dv);
        }
    }
    return out;
}

std::ptrdiff_t last_causal_le(const std::vector<CausalFlowPoint>& r_stream, I t) {
    const auto it = std::upper_bound(
        r_stream.begin(), r_stream.end(), t,
        [](I val, const CausalFlowPoint& p) { return val < p.eff; });
    if (it == r_stream.begin()) return -1;
    return (it - r_stream.begin()) - 1;
}

bool imb_shock_precondition(const CausalFlowPoint& cur, const CausalFlowPoint& prev3s) {
    if (!cur.two_sided || !prev3s.two_sided) return false;
    return (std::abs(cur.l1_imb - prev3s.l1_imb) >= 0.65) && (std::abs(cur.l1_imb) >= 0.80);
}

FlowPrepared prepare_flow_streams(const std::vector<PanelFlowRow>& flow_rows, PanelDiag* diag) {
    FlowPrepared prep;
    if (diag) diag->raw_rows += flow_rows.size();

    // 1. Clean E_stream for post-decision (t, t+60s] incremental VWAP & volume.
    std::vector<std::size_t> e_order(flow_rows.size());
    for (std::size_t i = 0; i < flow_rows.size(); ++i) e_order[i] = i;
    std::sort(e_order.begin(), e_order.end(), [&](std::size_t a, std::size_t b) {
        return std::tie(flow_rows[a].e, flow_rows[a].r) < std::tie(flow_rows[b].e, flow_rows[b].r);
    });

    prep.e_stream.reserve(flow_rows.size());
    std::uint32_t cur_epoch = 0;
    for (std::size_t idx = 0; idx < e_order.size();) {
        const auto& first = flow_rows[e_order[idx]];
        bool conflict = false;
        std::size_t j = idx + 1;
        while (j < e_order.size() && flow_rows[e_order[j]].e == first.e) {
            const auto& other = flow_rows[e_order[j]];
            conflict = conflict || (other.turnover != first.turnover) ||
                       (other.volume != first.volume) ||
                       (other.ask1 != first.ask1) || (other.bid1 != first.bid1);
            ++j;
        }
        idx = j;
        if (conflict) {
            if (diag) ++diag->e_conflicts;
            ++cur_epoch;
            continue;
        }
        if (first.turnover < 0 || first.volume < 0) continue;
        const bool ask_ok = level1_present(first.ask1, first.total_qty[0]);
        const bool bid_ok = level1_present(first.bid1, first.total_qty[1]);
        const double tv = static_cast<double>(first.turnover) / scale;
        const double vl = static_cast<double>(first.volume) / scale;
        if (!prep.e_stream.empty() &&
            (vl < prep.e_stream.back().volume || tv < prep.e_stream.back().turnover)) {
            if (diag) ++diag->volume_resets;
            ++cur_epoch;
        }
        prep.e_stream.push_back(EventPoint{first.e, tv, vl, cur_epoch, ask_ok, bid_ok});
    }
    if (diag) diag->e_clean_rows += prep.e_stream.size();

    // 2. Strictly causal R-clock frontier: effective_time = max(E, R) <= t, dropping R is null / other-day.
    struct ValidIdx {
        I eff;
        I e;
        std::size_t idx;
    };
    std::vector<ValidIdx> r_candidates;
    r_candidates.reserve(flow_rows.size());
    for (std::size_t i = 0; i < flow_rows.size(); ++i) {
        const auto& r_row = flow_rows[i];
        if (r_row.r == missing) {
            if (diag) ++diag->r_null_dropped;
            continue;
        }
        if (r_row.r < 0 || r_row.r >= 86400 * sec) {
            if (diag) ++diag->r_other_day_dropped;
            continue;
        }
        r_candidates.push_back(ValidIdx{std::max(r_row.e, r_row.r), r_row.e, i});
    }
    std::sort(r_candidates.begin(), r_candidates.end(), [](const ValidIdx& a, const ValidIdx& b) {
        return std::tie(a.eff, a.e) < std::tie(b.eff, b.e);
    });

    prep.r_stream.reserve(r_candidates.size());
    I frontier_max_e = missing;
    double known_open_px = 0.0;
    double known_last_px = 0.0;

    for (std::size_t i = 0; i < r_candidates.size();) {
        const I cur_eff = r_candidates[i].eff;
        std::size_t j = i + 1;
        while (j < r_candidates.size() && r_candidates[j].eff == cur_eff) ++j;

        const I best_e = r_candidates[j - 1].e;
        if (frontier_max_e != missing && best_e < frontier_max_e) {
            if (diag) diag->stale_oop_dropped += (j - i);
            i = j;
            continue;
        }
        std::size_t first_best = j - 1;
        while (first_best > i && r_candidates[first_best - 1].e == best_e) --first_best;
        if (diag) diag->stale_oop_dropped += (first_best - i);

        const auto& ref_row = flow_rows[r_candidates[first_best].idx];
        bool r_conflict = false;
        for (std::size_t m = first_best + 1; m < j; ++m) {
            const auto& other = flow_rows[r_candidates[m].idx];
            if (other.ask1 != ref_row.ask1 || other.bid1 != ref_row.bid1 ||
                other.total_qty != ref_row.total_qty || other.cancel != ref_row.cancel ||
                other.turnover != ref_row.turnover || other.volume != ref_row.volume) {
                r_conflict = true;
            }
        }
        frontier_max_e = best_e;
        i = j;

        if (r_conflict && diag) ++diag->r_conflicts;

        if (!r_conflict && ref_row.open > 0) {
            known_open_px = static_cast<double>(ref_row.open) / scale;
        }
        if (!r_conflict && ref_row.last > 0) {
            known_last_px = static_cast<double>(ref_row.last) / scale;
        }

        const bool ask_ok = !r_conflict && level1_present(ref_row.ask1, ref_row.total_qty[0]);
        const bool bid_ok = !r_conflict && level1_present(ref_row.bid1, ref_row.total_qty[1]);
        const double ask1 = ask_ok ? static_cast<double>(ref_row.ask1.price) / scale : 0.0;
        const double bid1 = bid_ok ? static_cast<double>(ref_row.bid1.price) / scale : 0.0;
        const bool two_ok = ask_ok && bid_ok && (bid1 > 0.0) && (ask1 >= bid1);
        const double mid = two_ok ? 0.5 * (bid1 + ask1) : std::numeric_limits<double>::quiet_NaN();
        if (known_open_px <= 0.0 && best_e >= am_open_ns && two_ok) {
            known_open_px = mid;
        }

        double l1_imb = 0.0;
        if (two_ok) {
            const double aq = static_cast<double>(ref_row.ask1.qty) / scale;
            const double bq = static_cast<double>(ref_row.bid1.qty) / scale;
            l1_imb = (bq + aq > 0.0) ? ((bq - aq) / (bq + aq)) : 0.0;
        }
        double tot_imb = 0.0;
        if (ref_row.total_qty[0] >= 0 && ref_row.total_qty[1] >= 0) {
            const double at = static_cast<double>(ref_row.total_qty[0]) / scale;
            const double bt = static_cast<double>(ref_row.total_qty[1]) / scale;
            tot_imb = (bt + at > 0.0) ? ((bt - at) / (bt + at)) : 0.0;
        }

        prep.r_stream.push_back(CausalFlowPoint{
            cur_eff, best_e, ref_row.r,
            two_ok ? bid1 : (bid_ok ? bid1 : 0.0),
            two_ok ? ask1 : (ask_ok ? ask1 : 0.0),
            mid, known_open_px, known_last_px,
            l1_imb, tot_imb,
            two_ok, bid_ok, ask_ok, r_conflict,
            ref_row
        });
    }
    if (diag) diag->r_frontier_rows += prep.r_stream.size();

    // 3. Prefix sums along R_stream.
    const std::size_t m_len = prep.r_stream.size();
    prep.pref_ut.assign(m_len, 0.0);
    prep.pref_vol.assign(m_len, 0.0);
    prep.pref_st.assign(m_len, 0.0);
    prep.pref_cbuy.assign(m_len, 0.0);
    prep.pref_csell.assign(m_len, 0.0);

    for (std::size_t k = 1; k < m_len; ++k) {
        const auto& cur = prep.r_stream[k];
        const auto& prv = prep.r_stream[k - 1];
        double dt = 0.0, dv = 0.0, w = 0.0;
        if (cur.flow.turnover >= 0 && prv.flow.turnover >= 0 &&
            cur.flow.volume >= 0 && prv.flow.volume >= 0 &&
            cur.flow.turnover >= prv.flow.turnover &&
            cur.flow.volume >= prv.flow.volume) {
            dt = static_cast<double>(cur.flow.turnover - prv.flow.turnover) / scale;
            dv = static_cast<double>(cur.flow.volume - prv.flow.volume) / scale;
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
        prep.pref_ut[k] = prep.pref_ut[k - 1] + dt;
        prep.pref_vol[k] = prep.pref_vol[k - 1] + dv;
        prep.pref_st[k] = prep.pref_st[k - 1] + w * dt;

        double dcb = 0.0, dcs = 0.0;
        if (cur.flow.cancel[0] >= 0 && prv.flow.cancel[0] >= 0 && cur.flow.cancel[0] >= prv.flow.cancel[0])
            dcb = static_cast<double>(cur.flow.cancel[0] - prv.flow.cancel[0]) / scale;
        if (cur.flow.cancel[1] >= 0 && prv.flow.cancel[1] >= 0 && cur.flow.cancel[1] >= prv.flow.cancel[1])
            dcs = static_cast<double>(cur.flow.cancel[1] - prv.flow.cancel[1]) / scale;
        prep.pref_cbuy[k] = prep.pref_cbuy[k - 1] + dcb;
        prep.pref_csell[k] = prep.pref_csell[k - 1] + dcs;
    }
    return prep;
}

struct BookLookupResult {
    const PanelBookRow* row{};
    bool valid_two_sided{};
    float l10_imb{qnan_f()};
};

struct SortedBookIndex {
    std::vector<PanelBookRow> sorted;

    explicit SortedBookIndex(const std::vector<PanelBookRow>& raw_books) : sorted(raw_books) {
        std::sort(sorted.begin(), sorted.end(), [](const PanelBookRow& a, const PanelBookRow& b) {
            return std::tie(a.e, a.r) < std::tie(b.e, b.r);
        });
    }

    BookLookupResult lookup(I target_e, I target_eff) const {
        BookLookupResult res{};
        if (sorted.empty()) return res;
        auto it = std::lower_bound(sorted.begin(), sorted.end(), target_e,
                                   [](const PanelBookRow& r, I val_e) { return r.e < val_e; });
        const PanelBookRow* match = nullptr;
        bool conflict = false;
        for (; it != sorted.end() && it->e == target_e; ++it) {
            if (it->r == missing || it->r < 0 || it->r >= 86400 * sec) continue;
            if (std::max(it->e, it->r) != target_eff) continue;
            if (!match) {
                match = &(*it);
            } else if (it->levels != match->levels || it->total_qty != match->total_qty) {
                conflict = true;
            }
        }
        if (!match || conflict) return res;
        const auto ask_st = check_ladder(match->levels[0], true, match->total_qty[0]);
        const auto bid_st = check_ladder(match->levels[1], false, match->total_qty[1]);
        if (ask_st != SideState::present || bid_st != SideState::present) return res;
        if (match->levels[1][0].price <= 0 || match->levels[0][0].price < match->levels[1][0].price) return res;
        res.row = match;
        res.valid_two_sided = true;
        res.l10_imb = compute_k_imb(match->levels[0], match->levels[1], 10);
        return res;
    }
};

} // namespace

std::uint8_t encode_market_board(View code) {
    if (code.starts_with("60")) return 0;
    if (code.starts_with("688")) return 1;
    if (code.starts_with("00")) return 2;
    if (code.starts_with("300")) return 3;
    throw std::runtime_error("unsupported code prefix for dual-market panel");
}

std::vector<std::pair<int, int>> fixed_grid_book_windows() {
    std::vector<std::pair<int, int>> out;
    out.reserve(n_decision_cutoffs);
    for (I cut : decision_cutoffs) {
        const int end_s = static_cast<int>(cut / sec) + 1;
        const int start_s = std::max(static_cast<int>(start / sec), end_s - 16);
        if (!out.empty() && start_s <= out.back().second) {
            out.back().second = std::max(out.back().second, end_s);
        } else {
            out.emplace_back(start_s, end_s);
        }
    }
    return out;
}

bool in_book_intervals(int sec_e, std::span<const std::pair<int, int>> intervals) {
    for (const auto& [a, b] : intervals) {
        if (sec_e >= a && sec_e < b) return true;
    }
    return false;
}

std::vector<std::pair<int, int>> exact_second_intervals(std::vector<int> seconds) {
    std::vector<std::pair<int, int>> out;
    if (seconds.empty()) return out;
    const int min_s = static_cast<int>(start / sec);
    const int max_s = static_cast<int>(close / sec);
    std::sort(seconds.begin(), seconds.end());
    seconds.erase(std::unique(seconds.begin(), seconds.end()), seconds.end());
    for (int s : seconds) {
        if (s < min_s || s > max_s) continue;
        if (!out.empty() && s <= out.back().second) {
            out.back().second = std::max(out.back().second, s + 1);
        } else {
            out.emplace_back(s, s + 1);
        }
    }
    return out;
}

void collect_needed_book_seconds(const Stock& /*stock*/, bool l1_halted,
                                 const std::vector<PanelFlowRow>& flow_rows,
                                 std::span<const std::pair<int, int>> covered_windows,
                                 std::vector<int>& out_extra_seconds) {
    if (flow_rows.empty()) return;
    const auto prep = prepare_flow_streams(flow_rows, nullptr);
    const auto& r_stream = prep.r_stream;
    if (r_stream.empty()) return;

    auto add_if_uncovered = [&](I ts_e) {
        const int s = static_cast<int>(ts_e / sec);
        if (!in_book_intervals(s, covered_windows)) {
            out_extra_seconds.push_back(s);
        }
    };

    for (std::size_t s = 0; s < n_decision_cutoffs; ++s) {
        const auto k_now = last_causal_le(r_stream, decision_cutoffs[s]);
        if (k_now >= 0 && r_stream[static_cast<std::size_t>(k_now)].two_sided) {
            add_if_uncovered(r_stream[static_cast<std::size_t>(k_now)].e);
        }
    }

    if (l1_halted || r_stream.size() < 2) return;
    const std::size_t m_len = r_stream.size();
    for (std::size_t k = 1; k < m_len; ++k) {
        const auto& cp = r_stream[k];
        const I eff_k = cp.eff;
        const bool in_am = (eff_k >= am_wake_min_ns && eff_k <= am_wake_max_ns);
        const bool in_pm = (eff_k >= pm_wake_min_ns && eff_k <= pm_wake_max_ns);
        if ((!in_am && !in_pm) || !cp.two_sided) continue;
        if (std::find(decision_cutoffs.begin(), decision_cutoffs.end(), eff_k) != decision_cutoffs.end())
            continue;

        const auto k_3s = last_causal_le(r_stream, eff_k - 3 * sec);
        const auto k_300s = last_causal_le(r_stream, eff_k - 300 * sec);
        if (k_3s < 0 || k_300s < 0 || k_3s <= k_300s) continue;

        const double dt_turn_3s = prep.pref_ut[k] - prep.pref_ut[static_cast<std::size_t>(k_3s)];
        const double base_turn_3s =
            (prep.pref_ut[static_cast<std::size_t>(k_3s)] - prep.pref_ut[static_cast<std::size_t>(k_300s)]) / 99.0;
        const bool c_turn = (dt_turn_3s >= wake_money_floor_rmb) &&
                            (dt_turn_3s >= wake_rate_mult * std::max(base_turn_3s, wake_base_floor_rmb));

        const double dcb_3s = prep.pref_cbuy[k] - prep.pref_cbuy[static_cast<std::size_t>(k_3s)];
        const double dcs_3s = prep.pref_csell[k] - prep.pref_csell[static_cast<std::size_t>(k_3s)];
        const double dt_canc_3s = dcb_3s + dcs_3s;
        const double base_canc_3s =
            ((prep.pref_cbuy[static_cast<std::size_t>(k_3s)] - prep.pref_cbuy[static_cast<std::size_t>(k_300s)]) +
             (prep.pref_csell[static_cast<std::size_t>(k_3s)] - prep.pref_csell[static_cast<std::size_t>(k_300s)])) / 99.0;
        const double canc_asym = std::abs(dcs_3s - dcb_3s) / (dt_canc_3s + 1.0);
        const bool c_canc = (dt_canc_3s >= wake_money_floor_rmb) &&
                            (dt_canc_3s >= wake_rate_mult * std::max(base_canc_3s, wake_base_floor_rmb)) &&
                            (canc_asym >= 0.55);

        const auto& cp_3s = r_stream[static_cast<std::size_t>(k_3s)];
        const bool c_imb_pre = imb_shock_precondition(cp, cp_3s);
        if (c_turn || c_canc || c_imb_pre) {
            add_if_uncovered(cp.e);
            if (c_imb_pre) {
                add_if_uncovered(cp_3s.e);
            }
        }
    }
    std::sort(out_extra_seconds.begin(), out_extra_seconds.end());
    out_extra_seconds.erase(std::unique(out_extra_seconds.begin(), out_extra_seconds.end()),
                            out_extra_seconds.end());
}

void extract_stock_panel_split(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                               const std::vector<PanelFlowRow>& flow_rows,
                               const std::vector<PanelBookRow>& book_rows,
                               std::vector<PanelRow>& out_rows, PanelDiag& diag) {
    const std::uint8_t board_id = encode_market_board(stock.code);
    const double lim_up = stock.up > 0 ? static_cast<double>(stock.up) / scale : 0.0;
    const double lim_dn = stock.down > 0 ? static_cast<double>(stock.down) / scale : 0.0;
    const bool has_limits = (lim_up > 0.0 && lim_dn > 0.0 && lim_up >= lim_dn);

    const auto prep = prepare_flow_streams(flow_rows, &diag);
    const auto& e_stream = prep.e_stream;
    const auto& r_stream = prep.r_stream;
    const SortedBookIndex book_idx(book_rows);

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

    const std::size_t m_len = r_stream.size();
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

            const double dt_turn_3s = prep.pref_ut[k] - prep.pref_ut[static_cast<std::size_t>(k_3s)];
            const double base_turn_3s =
                (prep.pref_ut[static_cast<std::size_t>(k_3s)] - prep.pref_ut[static_cast<std::size_t>(k_300s)]) / 99.0;
            const bool c_turn = (dt_turn_3s >= wake_money_floor_rmb) &&
                                (dt_turn_3s >= wake_rate_mult * std::max(base_turn_3s, wake_base_floor_rmb));

            const double dcb_3s = prep.pref_cbuy[k] - prep.pref_cbuy[static_cast<std::size_t>(k_3s)];
            const double dcs_3s = prep.pref_csell[k] - prep.pref_csell[static_cast<std::size_t>(k_3s)];
            const double dt_canc_3s = dcb_3s + dcs_3s;
            const double base_canc_3s =
                ((prep.pref_cbuy[static_cast<std::size_t>(k_3s)] - prep.pref_cbuy[static_cast<std::size_t>(k_300s)]) +
                 (prep.pref_csell[static_cast<std::size_t>(k_3s)] - prep.pref_csell[static_cast<std::size_t>(k_300s)])) / 99.0;
            const double canc_asym = std::abs(dcs_3s - dcb_3s) / (dt_canc_3s + 1.0);
            const bool c_canc = (dt_canc_3s >= wake_money_floor_rmb) &&
                                (dt_canc_3s >= wake_rate_mult * std::max(base_canc_3s, wake_base_floor_rmb)) &&
                                (canc_asym >= 0.55);

            const auto& cp_3s = r_stream[static_cast<std::size_t>(k_3s)];
            bool c_imb = false;
            if (imb_shock_precondition(cp, cp_3s)) {
                const auto b_cur = book_idx.lookup(cp.e, cp.eff);
                const auto b_prv = book_idx.lookup(cp_3s.e, cp_3s.eff);
                if (b_cur.valid_two_sided && b_prv.valid_two_sided) {
                    c_imb = (std::abs(b_cur.l10_imb - b_prv.l10_imb) >= 0.55f) &&
                            (std::abs(b_cur.l10_imb) >= 0.75f);
                }
            }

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
    const auto exec_1456 = query_exec_1m(e_stream, pm_exit_sess_ns);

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
            row.max_feature_available_at_ns = cp.eff;
            row.pre_bid1 = static_cast<float>(cp.bid1);
            row.pre_ask1 = static_cast<float>(cp.ask1);
            row.last_price = static_cast<float>(cp.last_px);
            const double turn_1m = prefix_delta(prep.pref_ut, k_now, tgt.t_dec - 60 * sec);
            const double vol_1m = prefix_delta(prep.pref_vol, k_now, tgt.t_dec - 60 * sec);
            const double turn_3m = prefix_delta(prep.pref_ut, k_now, tgt.t_dec - 180 * sec);
            row.turnover_1m_rmb = static_cast<float>(turn_1m);
            row.turnover_3m_rmb = static_cast<float>(turn_3m);

            const auto bk = cp.two_sided ? book_idx.lookup(cp.e, cp.eff) : BookLookupResult{};
            if (cp.two_sided && bk.valid_two_sided && bk.row != nullptr) {
                row.state_flags |= flag_book_valid;
                const auto& ask_lv = bk.row->levels[0];
                const auto& bid_lv = bk.row->levels[1];
                row.snap_l1_imb = compute_k_imb(ask_lv, bid_lv, 1);
                row.snap_l3_imb = compute_k_imb(ask_lv, bid_lv, 3);
                row.snap_l5_imb = compute_k_imb(ask_lv, bid_lv, 5);
                row.snap_l10_imb = bk.l10_imb;
                row.snap_book_slope_buy = compute_book_slope(bid_lv, cp.mid, false);
                row.snap_book_slope_sell = compute_book_slope(ask_lv, cp.mid, true);

                if (cp.flow.total_qty[0] >= 0 && cp.flow.total_qty[1] >= 0) {
                    const double a_tot = static_cast<double>(cp.flow.total_qty[0]) / scale;
                    const double b_tot = static_cast<double>(cp.flow.total_qty[1]) / scale;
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
                    const double st_d = prep.pref_st[static_cast<std::size_t>(k_now)] -
                                        (k_old >= 0 ? prep.pref_st[static_cast<std::size_t>(k_old)] : 0.0);
                    const double ut_d = std::max(
                        0.0, prep.pref_ut[static_cast<std::size_t>(k_now)] -
                                 (k_old >= 0 ? prep.pref_ut[static_cast<std::size_t>(k_old)] : 0.0));
                    return static_cast<float>(st_d / (ut_d + 0.5 * d5_notional + 10'000.0));
                };
                row.snap_flow_signed_15s = signed_flow(15 * sec);
                row.snap_flow_signed_60s = signed_flow(60 * sec);
                row.snap_flow_signed_300s = signed_flow(300 * sec);

                auto cancel_asym = [&](I win_ns) -> float {
                    const double dcb = prefix_delta(prep.pref_cbuy, k_now, tgt.t_dec - win_ns);
                    const double dcs = prefix_delta(prep.pref_csell, k_now, tgt.t_dec - win_ns);
                    return static_cast<float>((dcs - dcb) / (dcs + dcb + 10'000.0));
                };
                row.snap_cancel_asym_15s = cancel_asym(15 * sec);
                row.snap_cancel_asym_60s = cancel_asym(60 * sec);

                if (has_limits) {
                    row.dist_to_limit_up_bp = static_cast<float>((lim_up - cp.mid) / cp.mid * 1e4);
                    row.dist_to_limit_down_bp = static_cast<float>((cp.mid - lim_dn) / cp.mid * 1e4);
                } else {
                    row.dist_to_limit_up_bp = qnan_f();
                    row.dist_to_limit_down_bp = qnan_f();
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

        const auto ex_in = query_exec_1m(e_stream, tgt.t_dec);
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
            const auto ex_out = query_exec_1m(e_stream, t_exit);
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

void extract_stock_panel(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                         std::vector<PanelSnapshot>& raw_rows,
                         std::vector<PanelRow>& out_rows, PanelDiag& diag) {
    std::vector<PanelFlowRow> flow_rows;
    std::vector<PanelBookRow> book_rows;
    flow_rows.reserve(raw_rows.size());
    book_rows.reserve(raw_rows.size());
    for (const auto& s : raw_rows) {
        flow_rows.push_back(PanelFlowRow{
            s.e, s.r, s.last, s.open, s.cancel, s.total_qty,
            s.turnover, s.volume, s.levels[0][0], s.levels[1][0]
        });
        book_rows.push_back(PanelBookRow{
            s.e, s.r, s.total_qty, s.levels
        });
    }
    extract_stock_panel_split(stock, code_idx, l1_halted, flow_rows, book_rows, out_rows, diag);
}

} // namespace t0
