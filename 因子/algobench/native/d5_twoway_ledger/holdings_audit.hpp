#pragma once
#include <cstdint>
#include <iomanip>
#include <map>
#include <set>
#include <unordered_map>

namespace d5 {

struct RosterDay {
    std::string date;
    bool local_ok{};
    bool prewarm_ok{};
    std::vector<unsigned> local_ids;
    std::vector<unsigned> prewarm_ids;
};

// Binary format written on wangly by holdings_rosters.py (panel integer IDs only):
//   magic "HROS0001" (8B), uint32 ndays, then for each day:
//   char[10] date, uint8 local_ok, uint32 local_n, uint32[local_n],
//   uint8 prewarm_ok, uint32 prewarm_n, uint32[prewarm_n].
std::vector<RosterDay> read_opening_rosters(const Paths& path, const Panel& p) {
    if (path.empty()) return {};
    std::ifstream f(path, std::ios::binary);
    if (!f) throw std::runtime_error("Missing opening rosters file");
    char magic[8];
    read_exact(f, magic);
    if (std::string_view(magic, 8) != "HROS0001") throw std::runtime_error("Invalid rosters magic");
    uint32_t nd = 0;
    read_exact(f, nd);
    if (nd != p.days.size()) throw std::runtime_error("Rosters calendar length mismatch");
    std::vector<RosterDay> out(nd);
    for (uint32_t t = 0; t < nd; ++t) {
        char d[10];
        uint8_t lok = 0, pok = 0;
        uint32_t ln = 0, pn = 0;
        read_exact(f, d);
        if (std::string_view(d, 10) != p.days[t].date) throw std::runtime_error("Rosters date mismatch");
        out[t].date.assign(d, 10);
        read_exact(f, lok);
        read_exact(f, ln);
        if (lok > 1 || ln > 50) throw std::runtime_error("Invalid local roster header");
        out[t].local_ok = lok != 0;
        out[t].local_ids.resize(ln);
        for (uint32_t k = 0; k < ln; ++k) {
            read_exact(f, out[t].local_ids[k]);
            if (out[t].local_ids[k] >= p.sz) throw std::runtime_error("Local roster panel ID out of range");
        }
        read_exact(f, pok);
        read_exact(f, pn);
        if (pok > 1 || pn > 50) throw std::runtime_error("Invalid prewarm roster header");
        out[t].prewarm_ok = pok != 0;
        out[t].prewarm_ids.resize(pn);
        for (uint32_t k = 0; k < pn; ++k) {
            read_exact(f, out[t].prewarm_ids[k]);
            if (out[t].prewarm_ids[k] >= p.sz) throw std::runtime_error("Prewarm roster panel ID out of range");
        }
    }
    if (f.peek() != std::char_traits<char>::eof()) throw std::runtime_error("Trailing bytes in rosters file");
    return out;
}

struct HoldingsMetrics {
    // Denominators
    unsigned observed_szse{}, finite_d4b_szse{}, raw_prior_members{}, elig_prior_members{}, tradable_rank_pool{};
    unsigned roster_n{}, in_raw_prior_member{}, in_elig_prior_member{}, in_tradable_rank{};

    // Mutually exclusive pre-friction inventory waterfall (sum == roster_n)
    unsigned no_old_non_member{};
    unsigned no_old_prior_member{};
    unsigned old_missing_factor{};
    unsigned old_repair_blocked{};
    unsigned old_reduce_exhausted{};
    unsigned old_net_odd_lot_only{};
    unsigned old_net_sellable_lot{};

    // Downstream friction waterfall on old_net_sellable_lot (sum == old_net_sellable_lot)
    unsigned lost_data_or_limit{};
    unsigned lost_depth_zero{};
    unsigned lost_history_zero{};
    unsigned surviving_pre_cash{};
    // Sub-partition of surviving_pre_cash when prefund allocation exists (else 0)
    unsigned lost_cash_alloc_zero{};
    unsigned submitted_active{};
    // Order-independent marginal friction counts on old_net_sellable_lot
    unsigned marginal_depth_zero{}, marginal_hist_zero{}, marginal_depth_clips{}, marginal_hist_clips{};

    // Physical share quantities & losses
    double owned_raw_shares{}, repair_blocked_shares{}, reduce_reserved_shares{};
    double net_old_raw_shares{}, odd_lot_lost_shares{}, net_old_lots_shares{};
    double data_limit_lost_shares{}, depth_lost_shares{}, history_lost_shares{};
    double pre_cash_lots_shares{}, cash_alloc_lost_shares{}, submitted_raw_shares{};

    // 100k notional coverage @ pre-decision reference price (4-way sum == roster_n)
    unsigned ref100k_demand_zero{}, ref100k_pos_zero_old{}, ref100k_pos_partial{}, ref100k_pos_full{};
    unsigned ref100k_pos_full_after_caps{};
    double ref100k_target_yuan{}, ref100k_covered_yuan{};
    double owned_val_ref_yuan{}, net_old_raw_val_ref_yuan{}, net_old_lots_val_ref_yuan{};

    // 100k notional coverage @ pre-decision limit price (4-way sum == roster_n)
    unsigned lim100k_demand_zero{}, lim100k_pos_zero_old{}, lim100k_pos_partial{}, lim100k_pos_full{};
    unsigned lim100k_pos_full_after_caps{};
    double lim100k_target_yuan{}, lim100k_covered_yuan{}, net_old_lots_val_lim_yuan{};

    // Prefund account allocation coverage (4-way sum == roster_n; for non-D4b-tradable rosters all demand_zero)
    unsigned alloc_demand_zero{}, alloc_pos_zero_old{}, alloc_pos_partial{}, alloc_pos_full_by_old{};
    unsigned alloc_pos_full_by_submitted{};
    double alloc_target_yuan{}, alloc_covered_by_old_yuan{}, alloc_submitted_yuan{};

    bool operator==(const HoldingsMetrics&) const = default;
};

struct UniqueTracker {
    std::set<unsigned> roster, has_old, net_gt0, net_lot, ref100k_full, lim100k_full, alloc_full, submitted;
};

struct PreDecisionContext {
    std::vector<uint8_t> is_observed;
    std::vector<uint8_t> is_raw_prior_member;
    std::vector<uint8_t> is_tradable_rank;
    std::vector<double> reduce_reserved;
    std::vector<double> pre_active_gross; // gross consumed by Repair/Reduce/Build on stock i
    std::unordered_map<unsigned, Reservation> active_orders;
    unsigned observed_szse{}, finite_d4b_szse{}, raw_prior_members{}, elig_prior_members{}, tradable_rank_pool{};
};

PreDecisionContext build_pre_decision_context(
    const Day& day,
    const Input& x,
    const Spec& spec,
    const std::vector<uint8_t>& raw_prior_member_day,
    const Venues& tradable_ranks,
    const FrozenPlan& plan,
    unsigned n_sz) {
    PreDecisionContext ctx;
    ctx.is_observed.assign(n_sz, 0);
    ctx.is_raw_prior_member = raw_prior_member_day;
    ctx.is_tradable_rank.assign(n_sz, 0);
    ctx.reduce_reserved.assign(n_sz, 0.0);
    ctx.pre_active_gross.assign(n_sz, 0.0);

    for (unsigned i : day.observed) {
        if (i >= n_sz) continue;
        ctx.is_observed[i] = 1;
        ++ctx.observed_szse;
        if (std::isfinite(x.buy_scores[spec.channel][i])) ++ctx.finite_d4b_szse;
        if (positive(day.rows[i][weight_index])) ++ctx.elig_prior_members;
    }
    for (unsigned i = 0; i < n_sz; ++i) {
        if (ctx.is_raw_prior_member[i]) ++ctx.raw_prior_members;
    }
    for (unsigned i : tradable_ranks[0]) {
        ctx.is_tradable_rank[i] = 1;
    }
    ctx.tradable_rank_pool = unsigned(tradable_ranks[0].size());

    for (const auto& o : plan.orders) {
        if (o.kind == Reservation::Reduce) ctx.reduce_reserved[o.id] += o.raw;
        if (o.kind != Reservation::Active) {
            ctx.pre_active_gross[o.id] += o.raw * o.limit;
        } else {
            auto [it, inserted] = ctx.active_orders.emplace(o.id, o);
            if (!inserted) throw std::runtime_error("Duplicate active reservation for stock");
        }
    }
    return ctx;
}

HoldingsMetrics evaluate_roster_holdings(
    const Day& day,
    const Extra& extra,
    const PriceMap& prices,
    const Config& cfg,
    const std::vector<double>& opening_old,
    const std::vector<double>& opening_delta,
    const PreDecisionContext& ctx,
    const std::vector<unsigned>& roster,
    bool has_prefund_alloc,
    std::vector<UniqueTracker*> trackers = {}) {
    HoldingsMetrics m;
    m.observed_szse = ctx.observed_szse;
    m.finite_d4b_szse = ctx.finite_d4b_szse;
    m.raw_prior_members = ctx.raw_prior_members;
    m.elig_prior_members = ctx.elig_prior_members;
    m.tradable_rank_pool = ctx.tradable_rank_pool;
    m.roster_n = unsigned(roster.size());

    constexpr double fixed_notional = 100000.0;
    for (unsigned i : roster) {
        for (auto* tr : trackers) tr->roster.insert(i);
        const bool obs = ctx.is_observed[i] != 0;
        const bool raw_mem = ctx.is_raw_prior_member[i] != 0;
        const bool elig_mem = obs && positive(day.rows[i][weight_index]);
        const bool tradable = ctx.is_tradable_rank[i] != 0;
        m.in_raw_prior_member += raw_mem;
        m.in_elig_prior_member += elig_mem;
        m.in_tradable_rank += tradable;

        const Stock& row = day.rows[i];
        const bool has_adj_old = opening_old[i] > tiny;
        const bool factor_ok = obs && positive(row[factor]);
        const bool ref_ok = obs && positive(row[reference]);
        const bool exec_ok = obs && positive(row[executable]);
        const bool lim_up_ok = obs && positive(row[limit_up]);
        const bool price_ok = obs && prices.usable(extra, i);
        const double limit_px = (lim_up_ok && ref_ok) ? (std::max(row[limit_up], row[reference]) + tiny)
                                                      : std::numeric_limits<double>::quiet_NaN();
        const bool data_limit_ok = obs && ref_ok && factor_ok && exec_ok && lim_up_ok && price_ok && std::isfinite(limit_px);

        const double owned_raw = (has_adj_old && factor_ok) ? (opening_old[i] * row[factor]) : 0.0;
        const bool repair_blocked = opening_delta[i] > tiny;
        const double red_res = ctx.reduce_reserved[i];
        const double net_old_raw = (has_adj_old && factor_ok && !repair_blocked)
                                       ? std::max(0.0, owned_raw - red_res)
                                       : 0.0;
        const double net_old_lots = lots(net_old_raw);

        if (has_adj_old) {
            for (auto* tr : trackers) tr->has_old.insert(i);
            if (factor_ok) {
                m.owned_raw_shares += owned_raw;
                if (ref_ok) m.owned_val_ref_yuan += owned_raw * row[reference];
            }
        }

        // Part 1: Mutually exclusive pre-friction inventory waterfall
        if (!has_adj_old) {
            if (raw_mem) ++m.no_old_prior_member;
            else ++m.no_old_non_member;
        } else if (!factor_ok) {
            ++m.old_missing_factor;
        } else if (repair_blocked) {
            ++m.old_repair_blocked;
            m.repair_blocked_shares += owned_raw;
        } else if (net_old_raw <= tiny) {
            ++m.old_reduce_exhausted;
            m.reduce_reserved_shares += std::min(owned_raw, red_res);
        } else if (net_old_lots < 100.0) {
            ++m.old_net_odd_lot_only;
            m.reduce_reserved_shares += std::min(owned_raw, red_res);
            m.net_old_raw_shares += net_old_raw;
            m.odd_lot_lost_shares += net_old_raw;
            if (ref_ok) m.net_old_raw_val_ref_yuan += net_old_raw * row[reference];
            for (auto* tr : trackers) tr->net_gt0.insert(i);
        } else {
            ++m.old_net_sellable_lot;
            m.reduce_reserved_shares += std::min(owned_raw, red_res);
            m.net_old_raw_shares += net_old_raw;
            m.odd_lot_lost_shares += (net_old_raw - net_old_lots);
            m.net_old_lots_shares += net_old_lots;
            if (ref_ok) {
                m.net_old_raw_val_ref_yuan += net_old_raw * row[reference];
                m.net_old_lots_val_ref_yuan += net_old_lots * row[reference];
            }
            if (std::isfinite(limit_px)) m.net_old_lots_val_lim_yuan += net_old_lots * limit_px;
            for (auto* tr : trackers) {
                tr->net_gt0.insert(i);
                tr->net_lot.insert(i);
            }
        }

        // Part 2: Downstream execution/sizing frictions on old_net_sellable_lot
        double after_hist_lots = 0.0;
        double final_submitted_lots = 0.0;
        double alloc_lots = 0.0;
        double alloc_unit = 0.0;
        bool in_active_map = false;
        if (has_prefund_alloc) {
            auto it = ctx.active_orders.find(i);
            if (it != ctx.active_orders.end()) {
                in_active_map = true;
                const auto& o = it->second;
                alloc_unit = o.limit * (1.0 + buy_fee);
                alloc_lots = alloc_unit > 0.0 ? lots(o.allocation / alloc_unit) : 0.0;
                final_submitted_lots = o.raw;
            }
        }

        if (has_adj_old && factor_ok && !repair_blocked && net_old_lots >= 100.0) {
            if (!data_limit_ok) {
                ++m.lost_data_or_limit;
                m.data_limit_lost_shares += net_old_lots;
            } else {
                const double base_depth = std::min(prices.ceiling(extra, i, 0, false), prices.ceiling(extra, i, 0, true));
                const double base_hist = std::max(0.0, nz(day.lagged[i][3]) * cfg.participation);
                const double rem_depth = positive(base_depth) ? std::max(0.0, base_depth - ctx.pre_active_gross[i]) : 0.0;
                const double rem_hist = std::max(0.0, base_hist - ctx.pre_active_gross[i]);
                const double depth_lots = rem_depth > 0.0 ? lots(rem_depth / limit_px) : 0.0;
                const double hist_lots = rem_hist > 0.0 ? lots(rem_hist / limit_px) : 0.0;

                if (depth_lots < 100.0) ++m.marginal_depth_zero;
                if (hist_lots < 100.0) ++m.marginal_hist_zero;
                if (depth_lots < net_old_lots) ++m.marginal_depth_clips;
                if (hist_lots < net_old_lots) ++m.marginal_hist_clips;

                const double after_depth_lots = std::min(net_old_lots, depth_lots);
                after_hist_lots = std::min(after_depth_lots, hist_lots);
                m.depth_lost_shares += (net_old_lots - after_depth_lots);
                m.history_lost_shares += (after_depth_lots - after_hist_lots);
                m.pre_cash_lots_shares += after_hist_lots;

                if (after_depth_lots < 100.0) {
                    if (has_prefund_alloc && in_active_map && final_submitted_lots > tiny)
                        throw std::runtime_error("Submitted active order disagreed with lost_depth_zero");
                    ++m.lost_depth_zero;
                } else if (after_hist_lots < 100.0) {
                    if (has_prefund_alloc && in_active_map && final_submitted_lots > tiny)
                        throw std::runtime_error("Submitted active order disagreed with lost_history_zero");
                    ++m.lost_history_zero;
                } else {
                    ++m.surviving_pre_cash;
                    if (has_prefund_alloc) {
                        if (!in_active_map) throw std::runtime_error("Tradable D4b stock missing from FrozenPlan active orders");
                        const double expected_sub = std::min(after_hist_lots, alloc_lots);
                        if (std::abs(expected_sub - final_submitted_lots) > tiny)
                            throw std::runtime_error("Submitted order mismatch against audited waterfall");
                        m.cash_alloc_lost_shares += (after_hist_lots - final_submitted_lots);
                        m.submitted_raw_shares += final_submitted_lots;
                        if (final_submitted_lots < 100.0) {
                            ++m.lost_cash_alloc_zero;
                        } else {
                            ++m.submitted_active;
                            for (auto* tr : trackers) tr->submitted.insert(i);
                        }
                    }
                }
            }
        } else if (has_prefund_alloc && in_active_map) {
            if (final_submitted_lots > tiny) throw std::runtime_error("Submitted active order without sellable lot");
        }
        if (has_adj_old && factor_ok && !repair_blocked && net_old_lots >= 100.0 && !data_limit_ok &&
            has_prefund_alloc && in_active_map && final_submitted_lots > tiny) {
            throw std::runtime_error("Submitted active order disagreed with lost_data_or_limit");
        }

        // Part 3A: 100k nominal coverage @ pre-decision reference price (zero-demand guarded!)
        const double req_ref = ref_ok ? lots(fixed_notional / row[reference]) : 0.0;
        if (req_ref < 100.0) {
            ++m.ref100k_demand_zero;
        } else {
            m.ref100k_target_yuan += req_ref * row[reference];
            m.ref100k_covered_yuan += std::min(net_old_lots, req_ref) * row[reference];
            if (net_old_lots < 100.0) {
                ++m.ref100k_pos_zero_old;
            } else if (net_old_lots < req_ref) {
                ++m.ref100k_pos_partial;
            } else {
                ++m.ref100k_pos_full;
                for (auto* tr : trackers) tr->ref100k_full.insert(i);
                if (after_hist_lots >= req_ref) ++m.ref100k_pos_full_after_caps;
            }
        }

        // Part 3B: 100k cash-reserved coverage @ pre-decision limit price * (1+buy_fee) (zero-demand guarded!)
        const double req_lim = std::isfinite(limit_px) ? lots(fixed_notional / (limit_px * (1.0 + buy_fee))) : 0.0;
        if (req_lim < 100.0) {
            ++m.lim100k_demand_zero;
        } else {
            m.lim100k_target_yuan += req_lim * limit_px;
            m.lim100k_covered_yuan += std::min(net_old_lots, req_lim) * limit_px;
            if (net_old_lots < 100.0) {
                ++m.lim100k_pos_zero_old;
            } else if (net_old_lots < req_lim) {
                ++m.lim100k_pos_partial;
            } else {
                ++m.lim100k_pos_full;
                for (auto* tr : trackers) tr->lim100k_full.insert(i);
                if (after_hist_lots >= req_lim) ++m.lim100k_pos_full_after_caps;
            }
        }

        // Part 3C: Prefund account allocation coverage (zero-demand guarded!)
        if (!has_prefund_alloc || !in_active_map || alloc_lots < 100.0) {
            ++m.alloc_demand_zero;
        } else {
            m.alloc_target_yuan += alloc_lots * alloc_unit;
            m.alloc_covered_by_old_yuan += std::min(net_old_lots, alloc_lots) * alloc_unit;
            m.alloc_submitted_yuan += final_submitted_lots * alloc_unit;
            if (net_old_lots < 100.0) {
                ++m.alloc_pos_zero_old;
            } else if (net_old_lots < alloc_lots) {
                ++m.alloc_pos_partial;
            } else {
                ++m.alloc_pos_full_by_old;
                for (auto* tr : trackers) tr->alloc_full.insert(i);
            }
            if (final_submitted_lots >= alloc_lots) ++m.alloc_pos_full_by_submitted;
        }
    }

    // Strict mutually exclusive denominator conservation checks on EVERY day
    const unsigned sum_inv = m.no_old_non_member + m.no_old_prior_member + m.old_missing_factor +
                             m.old_repair_blocked + m.old_reduce_exhausted + m.old_net_odd_lot_only +
                             m.old_net_sellable_lot;
    if (sum_inv != m.roster_n) throw std::runtime_error("Inventory waterfall denominator violation");
    const unsigned sum_fric = m.lost_data_or_limit + m.lost_depth_zero + m.lost_history_zero + m.surviving_pre_cash;
    if (sum_fric != m.old_net_sellable_lot) throw std::runtime_error("Friction waterfall denominator violation");
    if (has_prefund_alloc && (m.lost_cash_alloc_zero + m.submitted_active != m.surviving_pre_cash))
        throw std::runtime_error("Cash allocation sub-partition violation");
    if (m.ref100k_demand_zero + m.ref100k_pos_zero_old + m.ref100k_pos_partial + m.ref100k_pos_full != m.roster_n)
        throw std::runtime_error("Ref100k denominator violation");
    if (m.lim100k_demand_zero + m.lim100k_pos_zero_old + m.lim100k_pos_partial + m.lim100k_pos_full != m.roster_n)
        throw std::runtime_error("Lim100k denominator violation");
    if (m.alloc_demand_zero + m.alloc_pos_zero_old + m.alloc_pos_partial + m.alloc_pos_full_by_old != m.roster_n)
        throw std::runtime_error("Prefund alloc denominator violation");
    return m;
}

std::vector<unsigned> fullpool_d4b_rank(const Day& day, const Input& x, const Spec& a, unsigned n_sz) {
    const auto& s = x.buy_scores[a.channel];
    std::vector<unsigned> ids;
    ids.reserve(day.observed.size());
    for (unsigned i : day.observed) {
        if (i >= n_sz) continue;
        if (std::isfinite(s[i])) ids.push_back(i);
    }
    std::sort(ids.begin(), ids.end(), [&](unsigned i, unsigned j) {
        return s[i] != s[j] ? s[i] > s[j] : i < j;
    });
    return ids;
}

void write_holdings_header(std::ofstream& out) {
    out << "date,arm,capital,roster,roster_verified,"
        << "observed_szse,finite_d4b_szse,raw_prior_members,elig_prior_members,tradable_rank_pool,"
        << "roster_n,in_raw_prior_member,in_elig_prior_member,in_tradable_rank,"
        << "no_old_non_member,no_old_prior_member,old_missing_factor,old_repair_blocked,"
        << "old_reduce_exhausted,old_net_odd_lot_only,old_net_sellable_lot,"
        << "has_actual_old,net_old_gt0,net_old_lot_ge100,"
        << "lost_data_or_limit,lost_depth_zero,lost_history_zero,surviving_pre_cash,"
        << "lost_cash_alloc_zero,submitted_active,"
        << "marginal_depth_zero,marginal_hist_zero,marginal_depth_clips,marginal_hist_clips,"
        << "owned_raw_shares,repair_blocked_shares,reduce_reserved_shares,"
        << "net_old_raw_shares,odd_lot_lost_shares,net_old_lots_shares,"
        << "data_limit_lost_shares,depth_lost_shares,history_lost_shares,"
        << "pre_cash_lots_shares,cash_alloc_lost_shares,submitted_raw_shares,"
        << "ref100k_demand_zero,ref100k_pos_zero_old,ref100k_pos_partial,ref100k_pos_full,ref100k_pos_full_after_caps,"
        << "ref100k_target_yuan,ref100k_covered_yuan,owned_val_ref_yuan,net_old_raw_val_ref_yuan,net_old_lots_val_ref_yuan,"
        << "lim100k_demand_zero,lim100k_pos_zero_old,lim100k_pos_partial,lim100k_pos_full,lim100k_pos_full_after_caps,"
        << "lim100k_target_yuan,lim100k_covered_yuan,net_old_lots_val_lim_yuan,"
        << "alloc_demand_zero,alloc_pos_zero_old,alloc_pos_partial,alloc_pos_full_by_old,alloc_pos_full_by_submitted,"
        << "alloc_target_yuan,alloc_covered_by_old_yuan,alloc_submitted_yuan\n";
}

void write_holdings_row(std::ofstream& out, const std::string& date, const Spec& a,
                        const std::string& roster_name, bool verified, const HoldingsMetrics& m) {
    const unsigned has_old = m.old_missing_factor + m.old_repair_blocked + m.old_reduce_exhausted +
                             m.old_net_odd_lot_only + m.old_net_sellable_lot;
    const unsigned net_gt0 = m.old_net_odd_lot_only + m.old_net_sellable_lot;
    out << date << ',' << a.name << ',' << a.capital << ',' << roster_name << ',' << (verified ? 1 : 0) << ','
        << m.observed_szse << ',' << m.finite_d4b_szse << ',' << m.raw_prior_members << ','
        << m.elig_prior_members << ',' << m.tradable_rank_pool << ','
        << m.roster_n << ',' << m.in_raw_prior_member << ',' << m.in_elig_prior_member << ',' << m.in_tradable_rank << ','
        << m.no_old_non_member << ',' << m.no_old_prior_member << ',' << m.old_missing_factor << ',' << m.old_repair_blocked << ','
        << m.old_reduce_exhausted << ',' << m.old_net_odd_lot_only << ',' << m.old_net_sellable_lot << ','
        << has_old << ',' << net_gt0 << ',' << m.old_net_sellable_lot << ','
        << m.lost_data_or_limit << ',' << m.lost_depth_zero << ',' << m.lost_history_zero << ',' << m.surviving_pre_cash << ','
        << m.lost_cash_alloc_zero << ',' << m.submitted_active << ','
        << m.marginal_depth_zero << ',' << m.marginal_hist_zero << ',' << m.marginal_depth_clips << ',' << m.marginal_hist_clips << ','
        << m.owned_raw_shares << ',' << m.repair_blocked_shares << ',' << m.reduce_reserved_shares << ','
        << m.net_old_raw_shares << ',' << m.odd_lot_lost_shares << ',' << m.net_old_lots_shares << ','
        << m.data_limit_lost_shares << ',' << m.depth_lost_shares << ',' << m.history_lost_shares << ','
        << m.pre_cash_lots_shares << ',' << m.cash_alloc_lost_shares << ',' << m.submitted_raw_shares << ','
        << m.ref100k_demand_zero << ',' << m.ref100k_pos_zero_old << ',' << m.ref100k_pos_partial << ','
        << m.ref100k_pos_full << ',' << m.ref100k_pos_full_after_caps << ','
        << m.ref100k_target_yuan << ',' << m.ref100k_covered_yuan << ',' << m.owned_val_ref_yuan << ','
        << m.net_old_raw_val_ref_yuan << ',' << m.net_old_lots_val_ref_yuan << ','
        << m.lim100k_demand_zero << ',' << m.lim100k_pos_zero_old << ',' << m.lim100k_pos_partial << ','
        << m.lim100k_pos_full << ',' << m.lim100k_pos_full_after_caps << ','
        << m.lim100k_target_yuan << ',' << m.lim100k_covered_yuan << ',' << m.net_old_lots_val_lim_yuan << ','
        << m.alloc_demand_zero << ',' << m.alloc_pos_zero_old << ',' << m.alloc_pos_partial << ','
        << m.alloc_pos_full_by_old << ',' << m.alloc_pos_full_by_submitted << ','
        << m.alloc_target_yuan << ',' << m.alloc_covered_by_old_yuan << ',' << m.alloc_submitted_yuan << '\n';
}

void holdings_test() {
    // Construct a synthetic 10-stock universe exercising EVERY edge case:
    //   0: normal held prior member, full coverage (owned_raw=12000, ref=10, lim=11)
    //   1: held prior member with MISSING limit_up (freeze_opening skips -> resources[1].old==0! Must NOT be zero inventory!)
    //   2: held prior member with odd-lot physical shares only (opening_old=40, factor=2 -> 80 shares < 100)
    //   3: held prior member blocked by overnight Repair (delta=100)
    //   4: held prior member exhausted by Reduce reservation (owned_raw=500, reduce=500)
    //   5: held prior member with ZERO depth (group 0 depth=0 -> lost_depth_zero)
    //   6: held prior member with ZERO lagged history (lagged=0 -> lost_history_zero)
    //   7: high-price stock (ref=1200 -> 100k demand < 1 lot => demand_zero, NEVER 0/0 full!)
    //   8: non-member with 0 holdings (no_old_non_member)
    //   9: held prior member with MISSING factor (factor=NaN while opening_old>0 -> old_missing_factor, NEVER zero inventory!)
    const unsigned N = 10;
    Day day;
    day.date = "2024-08-01";
    day.observed = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9};
    Stock nan_s{};
    nan_s.fill(std::numeric_limits<double>::quiet_NaN());
    day.rows.assign(N, nan_s);
    day.lagged.assign(N, {1e7, 1e7, 1e7, 1e7});

    Extra extra;
    extra.liquidity.assign(N, {1e7, 0.9}); // group 2 by default
    w1::ImpactMap impact{};
    for (unsigned w = 0; w < 3; ++w) {
        for (unsigned g = 0; g < 3; ++g) {
            for (unsigned b = 0; b < 2; ++b) {
                impact[w][g][b] = {0.0, 0.0, 0.0, 0.0, 500000.0, 0.0, 0.0};
            }
        }
    }
    // Group 0 has zero depth so stock 5 exercises lost_depth_zero
    impact[0][0][0].depth = 0.0;
    impact[0][0][1].depth = 0.0;
    extra.liquidity[5] = {1e7, 0.2}; // <= 1/3 => group 0

    PriceMap prices{impact};
    Config cfg = clean_config();
    if (std::abs(cfg.participation - 0.1) > 1e-12)
        throw std::runtime_error("holdings_test unexpected clean_config participation");

    for (unsigned i = 0; i < N; ++i) {
        auto& r = day.rows[i];
        r[factor] = 2.0;
        r[reference] = 10.0;
        r[limit_up] = 11.0;
        r[executable] = 1.0;
        r[retired] = 0.0;
        r[weight_index] = (i != 8) ? 1.0 : 0.0;
    }
    day.rows[1][limit_up] = std::numeric_limits<double>::quiet_NaN(); // triggers resources default 0!
    day.lagged[6][3] = 0.0;                                           // triggers lost_history_zero!
    day.rows[7][reference] = 1200.0;
    day.rows[7][limit_up] = 1320.0;
    day.rows[9][factor] = std::numeric_limits<double>::quiet_NaN();   // triggers old_missing_factor!

    Input x;
    x.buy_scores[0].assign(N, 1.0);
    Spec a;
    a.name = "priority2_5_c3";
    a.capital = 1e8;
    a.channel = 0;
    a.stock = 0.97;
    a.pct = 5;
    a.priority2 = true;

    std::vector<uint8_t> raw_prior(N, 1);
    raw_prior[8] = 0;
    // Adjusted shares; *factor(2) => physical {12000,1000,80,600,500,1000,1000,300,0,NaN}
    std::vector<double> opening_old{6000.0, 500.0, 40.0, 300.0, 250.0, 500.0, 500.0, 150.0, 0.0, 100.0};
    std::vector<double> opening_delta{0.0, 0.0, 0.0, 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0};

    FrozenPlan plan;
    // Stock 4 has Reduce of 500 physical shares -> exhausts its 500 owned_raw!
    plan.orders.push_back({Reservation::Reduce, 4, 500.0, 11.0, 0.0, 500.0, 1e6, 5e5, 0.0, 0.0, false});
    // Active orders for tradable test: stock 0 has alloc 200k (partial vs 18100 needed), stock 7 has alloc 0 (demand_zero!)
    plan.orders.push_back({Reservation::Active, 0, 12000.0, 11.0, 132011.88, 12000.0, 1e6, 5e5, 132011.88, 200000.0, true});
    plan.orders.push_back({Reservation::Active, 7, 0.0, 1320.0, 0.0, 300.0, 1e6, 5e5, 0.0, 0.0, false});

    Venues tr;
    tr[0] = {0, 7};
    auto ctx = build_pre_decision_context(day, x, a, raw_prior, tr, plan, N);

    // 1. Test full 10-stock roster (counterfactual, no prefund alloc)
    std::vector<unsigned> all10{0, 1, 2, 3, 4, 5, 6, 7, 8, 9};
    UniqueTracker ut;
    auto m = evaluate_roster_holdings(day, extra, prices, cfg, opening_old, opening_delta, ctx, all10, false, {&ut});
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("holdings_test failed: ") + msg);
    };
    expect(m.roster_n == 10, "roster_n");
    expect(m.no_old_non_member == 1 && m.no_old_prior_member == 0, "no_old split");
    expect(m.old_missing_factor == 1 && m.old_repair_blocked == 1 && m.old_reduce_exhausted == 1, "factor, repair & reduce");
    expect(m.old_net_odd_lot_only == 1 && std::abs(m.odd_lot_lost_shares - 80.0) < 1e-6, "odd lot 80 shares");
    expect(m.old_net_sellable_lot == 5, "stocks 0,1,5,6,7 have >=100 net sellable physical shares");
    // CRITICAL CHECK: Stock 1 (missing limit_up) -> lost_data_or_limit; Stock 5 -> lost_depth_zero; Stock 6 -> lost_history_zero!
    expect(m.lost_data_or_limit == 1 && std::abs(m.data_limit_lost_shares - 1000.0) < 1e-6, "missing limit_up != zero inventory");
    expect(m.lost_depth_zero == 1 && std::abs(m.depth_lost_shares - 1000.0) < 1e-6, "depth zero");
    expect(m.lost_history_zero == 1 && std::abs(m.history_lost_shares - 1000.0) < 1e-6, "history zero");
    expect(m.surviving_pre_cash == 2, "stocks 0 and 7 survive pre-cash");
    // CRITICAL CHECK: Stock 7 has ref=1200 => 100k demand is 0 lots => demand_zero==1, NOT full!
    expect(m.ref100k_demand_zero == 1 && m.ref100k_pos_full == 1 && m.ref100k_pos_partial == 3 && m.ref100k_pos_zero_old == 5,
           "ref100k zero-demand guard");
    expect(m.lim100k_demand_zero == 2, "stock 1 (no limit) + stock 7 (high price) are lim100k demand_zero");
    expect(ut.has_old.size() == 9 && ut.net_gt0.size() == 6 && ut.net_lot.size() == 5, "unique counts");

    // 2. Test prefund alloc zero-demand guard on stocks {0, 7}
    auto m2 = evaluate_roster_holdings(day, extra, prices, cfg, opening_old, opening_delta, ctx, {0, 7}, true);
    expect(m2.alloc_demand_zero == 1 && m2.alloc_pos_partial == 1 && m2.alloc_pos_full_by_old == 0,
           "stock 7 alloc=0 is demand_zero (not full), stock 0 alloc=200k needs 18100 lots > 12000 owned => partial");
    expect(m2.submitted_active == 1 && m2.lost_cash_alloc_zero == 1, "cash alloc zero on stock 7");
    std::cout << "Holdings audit unit tests passed (resources-default-0, missing-factor, factor-conversion, repair/reduce, odd-lot, depth/history, zero-demand guard)\n";
}

void holdings_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                  const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                  const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count,
                  const Paths& rosters_path) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 6 || full.days.size() != 308)
        throw std::runtime_error("Prefund holdings scope");

    // Preserve raw T-1 CSI2000 membership BEFORE apply_membership() filters by executable/retired/ref/factor
    std::vector<std::vector<uint8_t>> raw_prior_members(full.days.size(), std::vector<uint8_t>(full.sz, 0));
    {
        std::vector<uint8_t> prev(full.sz, 0);
        for (size_t t = 0; t < full.days.size(); ++t) {
            raw_prior_members[t] = prev;
            std::vector<uint8_t> cur(full.sz, 0);
            for (unsigned i : full.days[t].observed) {
                if (positive(full.days[t].rows[i][weight_index])) cur[i] = 1;
            }
            prev.swap(cur);
        }
    }

    const auto opening_rosters = read_opening_rosters(rosters_path, full);
    apply_membership(full);

    // Preserve exact prefund orders.csv output (bit-for-bit identical to prefund_run!)
    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17) << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";

    // New anonymous portfolio-level daily holdings coverage table (ZERO stock codes!)
    std::ofstream hdaily;
    hdaily.exceptions(std::ios::badbit | std::ios::failbit);
    hdaily.open(output.string() + ".holdings_daily.csv");
    hdaily << std::setprecision(17);
    write_holdings_header(hdaily);

    // Account-level daily opening_old checksums (for independent verification against cash.csv!)
    std::ofstream hchk;
    hchk.exceptions(std::ios::badbit | std::ios::failbit);
    hchk.open(output.string() + ".holdings_check.csv");
    hchk << std::setprecision(17) << "date,arm,capital,held_count,sum_opening_old_adj,sum_opening_old_raw,sum_opening_delta_adj,poison_invariance_ok\n";

    // Unique-stock cardinality trackers per (arm, roster, slice) — integer sizes only exported!
    const std::vector<std::string> slices{"cold_start_2d", "dev_308", "dev_ex20", "dev_ex20_ex924",
                                          "no_signal_10", "short_history_10", "full_history_288"};
    std::map<std::tuple<std::string, std::string, std::string>, UniqueTracker> unique_map;

    PriceMap prices{impact};
    auto slice_names_for = [&](unsigned t, const std::string& date) {
        std::vector<std::string> s{"dev_308"};
        if (t < 2) s.push_back("cold_start_2d");
        if (t >= 20) s.push_back("dev_ex20");
        if (t >= 20 && !(date >= "2024-09-24" && date <= "2024-10-08")) s.push_back("dev_ex20_ex924");
        if (t < 10) s.push_back("no_signal_10");
        else if (t < 20) s.push_back("short_history_10");
        else s.push_back("full_history_288");
        return s;
    };

    for (unsigned j = 0; j < specs.size(); ++j) {
        const auto& a = specs[j];
        const auto expected = std::string(j % 3 == 0 ? "equal_2_c" : j % 3 == 1 ? "equal_5_c" : "priority2_5_c") + (j < 3 ? "2" : "3");
        if (a.name != expected || a.channel || !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            a.capital != 1e8 || a.stock != (j < 3 ? .98 : .97) || a.priority2 != (j % 3 == 2) || a.pct != (j % 3 == 0 ? 2 : 5) ||
            a.kind || a.reverse_pct || a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen prefund accounts");

        Config cfg = clean_config();
        cfg.channel = a.channel;
        Panel prefix;
        prefix.markets = full.markets;
        prefix.sz = full.sz;
        auto history = read_capacity_warmup(work, full.sz, full.days.front().date);
        w5::Account continuous(full, a, impact), past(prefix, a, impact);

        for (unsigned t = 0; t < count; ++t) {
            const auto& day = full.days[t];
            const auto& extra = full.extra[t];
            const auto& x = inputs[t];
            const auto buy = t ? ranks(full, x, t, a, true) : Venues{};
            auto row = continuous.run(t, x, buy, {}, index[t]);
            append_prefix(full, prefix, t, history);
            auto& current = prefix.days.back();

            // Build all rosters for day t
            const auto trad_top5 = tails(buy, 5, false);
            const auto trad_top2 = tails(buy, 2, false);
            const std::vector<unsigned> trad_2_to_5(trad_top5.begin() + std::min(trad_top2.size(), trad_top5.size()), trad_top5.end());

            Venues fp_v;
            fp_v[0] = fullpool_d4b_rank(day, x, a, full.sz);
            const auto fp_top5 = tails(fp_v, 5, false);
            const auto fp_top2 = tails(fp_v, 2, false);
            const std::vector<unsigned> fp_2_to_5(fp_top5.begin() + std::min(fp_top2.size(), fp_top5.size()), fp_top5.end());

            std::vector<unsigned> all_held;
            double sum_adj = 0.0, sum_raw = 0.0, sum_delta = 0.0;
            for (unsigned i = 0; i < full.sz; ++i) {
                if (row.opening_old_snapshot[i] > tiny) {
                    all_held.push_back(i);
                    sum_adj += row.opening_old_snapshot[i];
                    if (positive(day.rows[i][factor])) sum_raw += row.opening_old_snapshot[i] * day.rows[i][factor];
                }
                sum_delta += row.opening_delta_snapshot[i];
            }

            // Evaluate holdings audit on the primary continuous run
            const auto ctx = build_pre_decision_context(day, x, a, raw_prior_members[t], buy, row.plan, full.sz);
            const auto day_slices = slice_names_for(t, day.date);

            struct RosterEval {
                std::string name;
                const std::vector<unsigned>* ids;
                bool has_alloc;
                bool verified;
            };
            std::vector<unsigned> empty_ids;
            std::vector<RosterEval> evals{
                {"d4b_tradable_top2", &trad_top2, true, true},
                {"d4b_tradable_2_to_5", &trad_2_to_5, a.pct == 5, true},
                {"d4b_tradable_top5", &trad_top5, a.pct == 5, true},
                {"d4b_fullpool_top2", &fp_top2, false, true},
                {"d4b_fullpool_2_to_5", &fp_2_to_5, false, true},
                {"d4b_fullpool_top5", &fp_top5, false, true},
                {"account_all_held", &all_held, false, true},
            };
            if (!opening_rosters.empty()) {
                const auto& oros = opening_rosters[t];
                evals.push_back({"opening_0931_local", oros.local_ok ? &oros.local_ids : &empty_ids, false, oros.local_ok});
                evals.push_back({"opening_0931_prewarm20", oros.prewarm_ok ? &oros.prewarm_ids : &empty_ids, false, oros.prewarm_ok});
            }

            std::vector<HoldingsMetrics> primary_metrics;
            primary_metrics.reserve(evals.size());
            for (const auto& ev : evals) {
                std::vector<UniqueTracker*> trs;
                if (ev.verified) {
                    for (const auto& sl : day_slices) trs.push_back(&unique_map[{a.name, ev.name, sl}]);
                }
                auto hm = evaluate_roster_holdings(day, extra, prices, cfg, row.opening_old_snapshot,
                                                   row.opening_delta_snapshot, ctx, *ev.ids, ev.has_alloc, trs);
                primary_metrics.push_back(hm);
            }

            // Same-window quote & volume perturbation invariance + prefix check (identical to prefund_probe.hpp!)
            auto compare = [&](const Row& trial) {
                if (trial.plan != row.plan) throw std::runtime_error("Submission or priority depends on execution");
                if (trial.opening_old_snapshot != row.opening_old_snapshot ||
                    trial.opening_delta_snapshot != row.opening_delta_snapshot)
                    throw std::runtime_error("Pre-decision inventory depends on same-window execution");
            };
            for (bool price : {true, false}) {
                auto clone = past;
                for (unsigned i : day.observed) {
                    auto& s = current.rows[i];
                    if (price) {
                        s[quote_start] = s[limit_down];
                        s[quote_start + 1] = s[limit_up];
                    } else {
                        current.support[i][0] = 0.0;
                    }
                }
                const auto test = t ? ranks(prefix, x, t, a, true) : Venues{};
                if (test != buy) throw std::runtime_error("Ranks changed");
                const auto poisoned = clone.run(t, x, test, {}, index[t]);
                compare(poisoned);
                if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                    throw std::runtime_error("Zero capacity filled");

                // Verify EVERY audited holdings metric is bit-for-bit invariant under same-window poisoning!
                const auto pctx = build_pre_decision_context(current, x, a, raw_prior_members[t], test, poisoned.plan, full.sz);
                for (size_t k = 0; k < evals.size(); ++k) {
                    const auto pm = evaluate_roster_holdings(current, prefix.extra.back(), prices, cfg,
                                                             poisoned.opening_old_snapshot,
                                                             poisoned.opening_delta_snapshot,
                                                             pctx, *evals[k].ids, evals[k].has_alloc);
                    if (!(pm == primary_metrics[k]))
                        throw std::runtime_error("Holdings coverage changed under same-window quote/volume perturbation");
                }

                for (unsigned i : day.observed) {
                    current.rows[i][quote_start] = day.rows[i][quote_start];
                    current.rows[i][quote_start + 1] = day.rows[i][quote_start + 1];
                    current.support[i][0] = day.support[i][0];
                }
            }
            const auto check = past.run(t, x, buy, {}, index[t]);
            compare(check);
            if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                throw std::runtime_error("Prefix cash or NAV");

            for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                const auto& o = row.plan.orders[k];
                const auto& f = row.fills.at(k);
                const auto& verify = check.fills.at(k);
                if (f.q != verify.q || f.flow != verify.flow) throw std::runtime_error("Prefix execution");
                log << day.date << ',' << a.name << ',' << a.capital << ',' << o.kind << ',' << o.id << ',' << o.head << ','
                    << o.raw << ',' << o.limit << ',' << o.reserved << ',' << o.available_old << ',' << o.history << ','
                    << o.depth << ',' << o.allocation << ',' << (f.q > 0 ? f.q * day.rows[o.id][factor] : 0.) << ',' << f.flow << '\n';
            }

            // Write verified daily anonymous holdings rows and account checksum row
            for (size_t k = 0; k < evals.size(); ++k) {
                write_holdings_row(hdaily, day.date, a, evals[k].name, evals[k].verified, primary_metrics[k]);
            }
            hchk << day.date << ',' << a.name << ',' << a.capital << ',' << all_held.size() << ','
                 << sum_adj << ',' << sum_raw << ',' << sum_delta << ",1\n";

            row.plan = FrozenPlan{};
            row.fills.clear();
            row.opening_old_snapshot.clear();
            row.opening_delta_snapshot.clear();
            rows[j].push_back(std::move(row));
        }
    }
    log.close();
    hdaily.close();
    hchk.close();

    // Write unique-stock cardinalities JSON (counts only, ZERO stock codes!)
    std::ofstream uout;
    uout.exceptions(std::ios::badbit | std::ios::failbit);
    uout.open(output.string() + ".holdings_unique.json");
    uout << "{\n";
    bool first_key = true;
    for (const auto& [key, tr] : unique_map) {
        if (!first_key) uout << ",\n";
        first_key = false;
        const auto& [arm, ros, sl] = key;
        uout << "  \"" << arm << "|" << ros << "|" << sl << "\": {"
             << "\"unique_roster\":" << tr.roster.size()
             << ",\"unique_has_old\":" << tr.has_old.size()
             << ",\"unique_net_old_gt0\":" << tr.net_gt0.size()
             << ",\"unique_net_old_lot\":" << tr.net_lot.size()
             << ",\"unique_ref100k_full\":" << tr.ref100k_full.size()
             << ",\"unique_lim100k_full\":" << tr.lim100k_full.size()
             << ",\"unique_alloc_full\":" << tr.alloc_full.size()
             << ",\"unique_submitted\":" << tr.submitted.size() << "}";
    }
    uout << "\n}\n";
    uout.close();

    std::cout << "Verified holdings coverage, opening plans, ranks, price/volume probes, prefix and head reservation: "
              << count << " sessions x 6 accounts\n";
}

}  // namespace d5
