#include "cutoff_l2.hpp"
#include <algorithm>
#include <cmath>
#include <limits>
#include <unordered_map>
#include <unordered_set>

namespace t0 {
namespace {

constexpr float qnan_f() { return std::numeric_limits<float>::quiet_NaN(); }
constexpr I order_lookback_ns = 75 * sec;
constexpr I event_lookback_ns = 60 * sec;
constexpr I xshg_causal_cushion_ns = 300 * ms;
constexpr double large_parent_threshold_rmb = 50'000.0;

struct OrderKey {
    I channel{};
    I id{};
    bool operator==(const OrderKey& o) const = default;
};

struct OrderKeyHash {
    std::size_t operator()(const OrderKey& k) const noexcept {
        const std::uint64_t a = static_cast<std::uint64_t>(k.channel) * 0x9e3779b97f4a7c15ULL;
        const std::uint64_t b = static_cast<std::uint64_t>(k.id) ^ (a >> 27);
        return static_cast<std::size_t>(b * 0xbf58476d1ce4e5b9ULL);
    }
};

struct AggParentKey {
    I channel{};
    I id{};
    std::uint8_t side{};
    bool operator==(const AggParentKey& o) const = default;
};

struct AggParentKeyHash {
    std::size_t operator()(const AggParentKey& k) const noexcept {
        std::uint64_t h = static_cast<std::uint64_t>(k.channel) * 0x9e3779b97f4a7c15ULL;
        h ^= static_cast<std::uint64_t>(k.id) + 0x517cc1b727220a95ULL + (h << 6) + (h >> 2);
        h ^= static_cast<std::uint64_t>(k.side);
        return static_cast<std::size_t>(h);
    }
};

struct AggParentAcc {
    double traded_rmb{};
    I first_trade_e{std::numeric_limits<I>::max()};
    I first_trade_price{};
};

struct OrderMeta {
    I e{};
    I price{};
    I qty{};
    std::uint8_t side{};
    bool is_pure_limit{};
    I earliest_trade_e{std::numeric_limits<I>::max()};
    I traded_qty{};
};

struct ParentBucketKey {
    I sec_bucket{};
    I price{};
    std::uint8_t side{};
    bool operator==(const ParentBucketKey& o) const = default;
};

struct ParentBucketHash {
    std::size_t operator()(const ParentBucketKey& k) const noexcept {
        std::uint64_t h = static_cast<std::uint64_t>(k.sec_bucket) * 0x9e3779b97f4a7c15ULL;
        h ^= static_cast<std::uint64_t>(k.price) + 0x517cc1b727220a95ULL + (h << 6) + (h >> 2);
        h ^= static_cast<std::uint64_t>(k.side);
        return static_cast<std::size_t>(h);
    }
};

struct AggSweepAcc {
    double notional_rmb{};
    I min_price{std::numeric_limits<I>::max()};
    I max_price{0};
    std::uint32_t fills{};
    std::uint8_t side{}; // 0=B, 1=S
};

struct IndexedL2Event {
    I e{};
    I avail{};
    I raw_eff{};
    const CutoffL2Event* ptr{};
};

std::vector<IndexedL2Event> prepare_sorted_events(const std::vector<CutoffL2Event>& src,
                                                  I cushion_ns,
                                                  CutoffL2Diag& diag) {
    std::vector<IndexedL2Event> out;
    out.reserve(src.size());
    for (const auto& ev : src) {
        if (ev.e >= pm_auction_ns) continue;
        if (ev.r == missing || ev.r < 0 || ev.r >= 86400 * sec) {
            ++diag.r_null_or_other_dropped;
            continue;
        }
        const I raw_eff = std::max(ev.e, ev.r);
        const I avail = std::max(ev.e + cushion_ns, ev.r);
        out.push_back(IndexedL2Event{ev.e, avail, raw_eff, &ev});
    }
    std::sort(out.begin(), out.end(), [](const IndexedL2Event& a, const IndexedL2Event& b) {
        return a.e < b.e;
    });
    return out;
}

} // namespace

void extract_stock_l2_windows(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                              std::span<const L2DecisionTarget> targets,
                              const std::vector<CutoffL2Event>& orders,
                              const std::vector<CutoffL2Event>& trades,
                              const std::vector<CutoffL2Event>& cancels,
                              std::vector<CutoffL2Row>& out_rows,
                              CutoffL2Diag& diag) {
    const std::uint8_t board_id = encode_market_board(stock.code); // Enforce A4: reject ETF / unsupported prefixes.
    const bool is_xshg = (board_id == 0 || board_id == 1);
    const I cushion_ns = is_xshg ? xshg_causal_cushion_ns : 0;

    for (std::size_t i = 0; i < targets.size(); ++i) {
        require(targets[i].decision_at_ns <= pm_wake_max_ns && targets[i].decision_at_ns < pm_auction_ns,
                "L2 decision timestamp exceeds 14:55:00 bound");
        if (i > 0) {
            require(targets[i].decision_at_ns > targets[i - 1].decision_at_ns,
                    "L2 decision targets must be strictly ascending");
        }
    }

    diag.raw_orders += orders.size();
    diag.raw_trades += trades.size();
    diag.raw_cancels += cancels.size();

    std::vector<IndexedL2Event> ord_sorted;
    std::vector<IndexedL2Event> trd_sorted;
    std::vector<IndexedL2Event> can_sorted;
    if (!l1_halted) {
        ord_sorted = prepare_sorted_events(orders, cushion_ns, diag);
        trd_sorted = prepare_sorted_events(trades, cushion_ns, diag);
        can_sorted = prepare_sorted_events(cancels, cushion_ns, diag);
    }

    std::size_t ord_l = 0, ord_r = 0;
    std::size_t trd_l = 0, trd_r = 0;
    std::size_t can_l = 0, can_r = 0;

    std::vector<const CutoffL2Event*> s_ord;
    std::vector<const CutoffL2Event*> s_trd;
    std::vector<const CutoffL2Event*> s_can;

    auto collect_window = [&](const std::vector<IndexedL2Event>& sorted,
                              std::size_t& ptr_l, std::size_t& ptr_r,
                              I win_start, I t_dec,
                              std::vector<const CutoffL2Event*>& dst) {
        dst.clear();
        while (ptr_l < sorted.size() && sorted[ptr_l].e < win_start) ++ptr_l;
        if (ptr_r < ptr_l) ptr_r = ptr_l;
        while (ptr_r < sorted.size() && sorted[ptr_r].e < t_dec) ++ptr_r;
        dst.reserve(ptr_r - ptr_l);
        for (std::size_t i = ptr_l; i < ptr_r; ++i) {
            const auto& item = sorted[i];
            if (item.avail > t_dec) {
                ++diag.r_late_dropped;
                if (is_xshg && item.raw_eff <= t_dec) ++diag.xshg_cushion_dropped;
                continue;
            }
            diag.max_l2_e_ns = std::max(diag.max_l2_e_ns, item.e);
            dst.push_back(item.ptr);
        }
    };

    for (const auto& tgt : targets) {
        const I t_cut = tgt.decision_at_ns;
        const I t_75_start = t_cut - order_lookback_ns;
        const I t_60_start = t_cut - event_lookback_ns;

        CutoffL2Row row{};
        row.decision_at_ns = t_cut;
        row.code_idx = code_idx;
        row.slot_id = tgt.slot_id;
        row.trigger_kind = tgt.trigger_kind;

        if (!l1_halted) {
            collect_window(ord_sorted, ord_l, ord_r, t_75_start, t_cut, s_ord);
            collect_window(trd_sorted, trd_l, trd_r, t_60_start, t_cut, s_trd);
            collect_window(can_sorted, can_l, can_r, t_60_start, t_cut, s_can);
        } else {
            s_ord.clear();
            s_trd.clear();
            s_can.clear();
        }

        if (l1_halted || (s_ord.empty() && s_trd.empty() && s_can.empty())) {
            row.valid_mask = 0;
            row.max_l2_available_at_ns = 0;
            row.l2_pre60s_parent_order_net_buy_ratio = qnan_f();
            row.l2_pre60s_parent_order_concentration_top5 = qnan_f();
            row.l2_pre60s_cancel_age_lt1s_limit_spoof_share = qnan_f();
            row.l2_pre60s_cancel_age_gt10s_collapse_asym = qnan_f();
            row.l2_pre60s_active_sweep_minus_passive_asym = qnan_f();
            ++diag.empty_slot_rows;
            out_rows.push_back(row);
            continue;
        }

        I max_avail = 0;
        // 1. Per-stock, per-window isolated (channel_no, order_id) table across [t_cut - 75s, t_cut).
        std::unordered_map<OrderKey, OrderMeta, OrderKeyHash> order_map;
        order_map.reserve(s_ord.size() + 16);

        // Parent order reconstruction in [t_cut - 60s, t_cut).
        std::unordered_map<ParentBucketKey, double, ParentBucketHash> parent_buckets;
        parent_buckets.reserve(s_ord.size() + s_trd.size() + 16);
        double total_limit_order_rmb = 0.0;

        for (const auto* ev : s_ord) {
            max_avail = std::max(max_avail, std::max(ev->e + cushion_ns, ev->r));
            const bool pure_limit = (ev->ord_type == 'L' && ev->price > 0 && ev->qty > 0);
            if (!pure_limit) ++diag.non_limit_orders_stripped;

            OrderKey ok{ev->channel, ev->id};
            auto [it, inserted] = order_map.emplace(
                ok, OrderMeta{ev->e, ev->price, ev->qty, ev->side, pure_limit, std::numeric_limits<I>::max(), 0});
            if (!inserted && ev->e < it->second.e) {
                it->second.e = ev->e;
                it->second.price = ev->price;
                it->second.qty = ev->qty;
                it->second.side = ev->side;
                it->second.is_pure_limit = pure_limit;
            }

            if (!is_xshg && pure_limit && ev->e >= t_60_start && (ev->side == 0 || ev->side == 1)) {
                const double notional = (static_cast<double>(ev->price) / scale) * static_cast<double>(ev->qty);
                if (notional > 0.0 && std::isfinite(notional)) {
                    total_limit_order_rmb += notional;
                    ParentBucketKey pk{ev->e / sec, ev->price, ev->side};
                    parent_buckets[pk] += notional;
                }
            }
        }

        // 2. Process trades in [t_cut - 60s, t_cut): mark partially traded orders (FAK guard),
        //    track active sweeps, and for XSHG accumulate active parent initiators by (channel, agg_id, agg_side).
        std::unordered_map<OrderKey, AggSweepAcc, OrderKeyHash> agg_sweeps;
        agg_sweeps.reserve(s_trd.size() + 16);
        std::unordered_map<AggParentKey, AggParentAcc, AggParentKeyHash> xshg_agg_parents;
        if (is_xshg) xshg_agg_parents.reserve(s_trd.size() + 16);
        double total_trade_rmb = 0.0;
        double active_buy_rmb = 0.0;
        double active_sell_rmb = 0.0;

        for (const auto* ev : s_trd) {
            max_avail = std::max(max_avail, std::max(ev->e + cushion_ns, ev->r));
            if (ev->price <= 0 || ev->qty <= 0) continue;
            const double notional = (static_cast<double>(ev->price) / scale) * static_cast<double>(ev->qty);
            if (!(notional > 0.0) || !std::isfinite(notional)) continue;
            total_trade_rmb += notional;

            // Mark bid_id & ask_id as having traded so residual FAK cancels are never miscounted as <1s spoofing.
            if (ev->id > 0) {
                auto it = order_map.find(OrderKey{ev->channel, ev->id});
                if (it != order_map.end()) {
                    it->second.traded_qty += ev->qty;
                    it->second.earliest_trade_e = std::min(it->second.earliest_trade_e, ev->e);
                }
            }
            if (ev->ask > 0) {
                auto it = order_map.find(OrderKey{ev->channel, ev->ask});
                if (it != order_map.end()) {
                    it->second.traded_qty += ev->qty;
                    it->second.earliest_trade_e = std::min(it->second.earliest_trade_e, ev->e);
                }
            }

            // Aggressive initiator side: prefer bid_id vs ask_id ordering, fallback to explicit side.
            int agg_side = -1;
            I agg_id = 0;
            if (ev->id > 0 && ev->ask > 0 && ev->id != ev->ask) {
                if (ev->id > ev->ask) {
                    agg_side = 0;
                    agg_id = ev->id;
                } else {
                    agg_side = 1;
                    agg_id = ev->ask;
                }
            } else if (ev->side == 0 || ev->side == 1) {
                agg_side = ev->side;
                agg_id = (ev->side == 0) ? ev->id : ev->ask;
            }
            if (agg_side == 0) active_buy_rmb += notional;
            else if (agg_side == 1) active_sell_rmb += notional;

            if (agg_side >= 0 && agg_id > 0) {
                auto& acc = agg_sweeps[OrderKey{ev->channel, agg_id}];
                acc.notional_rmb += notional;
                acc.min_price = std::min(acc.min_price, ev->price);
                acc.max_price = std::max(acc.max_price, ev->price);
                ++acc.fills;
                acc.side = static_cast<std::uint8_t>(agg_side);

                if (is_xshg) {
                    auto& p_acc = xshg_agg_parents[AggParentKey{ev->channel, agg_id, static_cast<std::uint8_t>(agg_side)}];
                    p_acc.traded_rmb += notional;
                    if (ev->e < p_acc.first_trade_e) {
                        p_acc.first_trade_e = ev->e;
                        p_acc.first_trade_price = ev->price;
                    }
                }
            }
        }

        // 2b. XSHG 60/688 continuous-auction parent reconstruction (trading-rules §8):
        //     causal_traded_rmb + residual pure-limit l2.order once per (channel, agg_id, agg_side).
        if (is_xshg) {
            std::unordered_set<OrderKey, OrderKeyHash> consumed_orders;
            consumed_orders.reserve(xshg_agg_parents.size() + 16);
            for (const auto& [apk, p_acc] : xshg_agg_parents) {
                double total_rmb = p_acc.traded_rmb;
                I e_first = p_acc.first_trade_e;
                I bucket_px = p_acc.first_trade_price;
                const OrderKey ok{apk.channel, apk.id};
                const auto it_om = order_map.find(ok);
                if (it_om != order_map.end() && it_om->second.is_pure_limit && it_om->second.side == apk.side) {
                    const double res_rmb =
                        (static_cast<double>(it_om->second.price) / scale) * static_cast<double>(it_om->second.qty);
                    if (res_rmb > 0.0 && std::isfinite(res_rmb)) {
                        total_rmb += res_rmb;
                    }
                    e_first = std::min(e_first, it_om->second.e);
                    bucket_px = it_om->second.price;
                    consumed_orders.insert(ok);
                }
                if (e_first >= t_60_start && e_first < t_cut && total_rmb > 0.0 && std::isfinite(total_rmb)) {
                    total_limit_order_rmb += total_rmb;
                    ParentBucketKey pk{e_first / sec, bucket_px, apk.side};
                    parent_buckets[pk] += total_rmb;
                    ++diag.xshg_active_parents_reconstructed;
                }
            }
            for (const auto& [ok, om] : order_map) {
                if (consumed_orders.find(ok) != consumed_orders.end()) continue;
                if (om.is_pure_limit && om.e >= t_60_start && om.e < t_cut && (om.side == 0 || om.side == 1)) {
                    const double notional = (static_cast<double>(om.price) / scale) * static_cast<double>(om.qty);
                    if (notional > 0.0 && std::isfinite(notional)) {
                        total_limit_order_rmb += notional;
                        ParentBucketKey pk{om.e / sec, om.price, om.side};
                        parent_buckets[pk] += notional;
                    }
                }
            }
        }

        double sweep_buy_rmb = 0.0;
        double sweep_sell_rmb = 0.0;
        for (const auto& [_, acc] : agg_sweeps) {
            if (acc.fills >= 2 && acc.max_price > acc.min_price) {
                ++diag.active_sweeps_count;
                if (acc.side == 0) sweep_buy_rmb += acc.notional_rmb;
                else sweep_sell_rmb += acc.notional_rmb;
            }
        }

        // 3. Process cancels in [t_cut - 60s, t_cut): strict limit-only <1s spoof & >10s old-wall collapse.
        double lt1s_spoof_rmb = 0.0;
        double gt10s_buy_qty = 0.0;
        double gt10s_sell_qty = 0.0;

        for (const auto* ev : s_can) {
            max_avail = std::max(max_avail, std::max(ev->e + cushion_ns, ev->r));
            if (ev->qty <= 0) continue;
            const auto it = order_map.find(OrderKey{ev->channel, ev->id});
            if (it != order_map.end()) {
                const auto& om = it->second;
                if (!om.is_pure_limit) {
                    ++diag.fak_or_market_cancels_stripped;
                    continue;
                }
                ++diag.matched_limit_cancels;
                const I age_ns = ev->e - om.e;
                const bool had_trade_before = (om.traded_qty > 0 && om.earliest_trade_e <= ev->e);
                if (age_ns >= 0 && age_ns < 1 * sec) {
                    if (had_trade_before) {
                        // FAK/IOC partial-fill residual auto-cancel: strip from <1s limit spoof!
                        ++diag.fak_or_market_cancels_stripped;
                    } else {
                        ++diag.lt1s_limit_spoof_cancels;
                        lt1s_spoof_rmb += (static_cast<double>(om.price) / scale) * static_cast<double>(ev->qty);
                    }
                } else if (age_ns >= 10 * sec) {
                    ++diag.matched_gt10s_cancels;
                    const std::uint8_t sd = (ev->side == 0 || ev->side == 1) ? ev->side : om.side;
                    if (sd == 0) gt10s_buy_qty += static_cast<double>(ev->qty);
                    else if (sd == 1) gt10s_sell_qty += static_cast<double>(ev->qty);
                }
            } else {
                // Order not present in [t_cut - 75s, t_cut): strictly placed before t_cut - 75s,
                // therefore resting limit order with true age strictly > 15s (> 10s)!
                ++diag.prewindow_gt15s_cancels;
                if (ev->side == 0) gt10s_buy_qty += static_cast<double>(ev->qty);
                else if (ev->side == 1) gt10s_sell_qty += static_cast<double>(ev->qty);
            }
        }

        // 4. Finalize the 5 Phase 2 features cleanly.
        double large_buy_rmb = 0.0, large_sell_rmb = 0.0;
        std::vector<double> all_parents;
        all_parents.reserve(parent_buckets.size());
        for (const auto& [pk, notional] : parent_buckets) {
            all_parents.push_back(notional);
            if (notional >= large_parent_threshold_rmb) {
                if (pk.side == 0) large_buy_rmb += notional;
                else if (pk.side == 1) large_sell_rmb += notional;
            }
        }

        float top5_conc = 0.0f;
        if (!all_parents.empty() && total_limit_order_rmb > 0.0) {
            const std::size_t k_top = std::min<std::size_t>(5, all_parents.size());
            std::nth_element(all_parents.begin(), all_parents.begin() + static_cast<std::ptrdiff_t>(k_top),
                             all_parents.end(), std::greater<double>{});
            double top5_sum = 0.0;
            for (std::size_t k = 0; k < k_top; ++k) top5_sum += all_parents[k];
            top5_conc = static_cast<float>(std::clamp(top5_sum / total_limit_order_rmb, 0.0, 1.0));
        }

        require(max_avail <= t_cut, "cutoff L2 max_l2_available_at_ns exceeded decision_at_ns");
        row.valid_mask = 1;
        row.max_l2_available_at_ns = max_avail;
        row.l2_pre60s_parent_order_net_buy_ratio = static_cast<float>(
            (large_buy_rmb - large_sell_rmb) / (large_buy_rmb + large_sell_rmb + 10'000.0));
        row.l2_pre60s_parent_order_concentration_top5 = top5_conc;
        row.l2_pre60s_cancel_age_lt1s_limit_spoof_share = static_cast<float>(
            std::clamp(lt1s_spoof_rmb / (total_limit_order_rmb + 10'000.0), 0.0, 1.0));
        row.l2_pre60s_cancel_age_gt10s_collapse_asym = static_cast<float>(
            (gt10s_sell_qty - gt10s_buy_qty) / (gt10s_sell_qty + gt10s_buy_qty + 100.0));
        const double active_imb = (active_buy_rmb - active_sell_rmb) / (total_trade_rmb + 10'000.0);
        const double sweep_imb = (sweep_buy_rmb - sweep_sell_rmb) / (total_trade_rmb + 10'000.0);
        row.l2_pre60s_active_sweep_minus_passive_asym = static_cast<float>(0.5 * active_imb + 0.5 * sweep_imb);

        ++diag.valid_slot_rows;
        out_rows.push_back(row);
    }
}

void extract_stock_cutoff_l2(const Stock& stock, std::uint32_t code_idx, bool l1_halted,
                             const std::vector<CutoffL2Event>& orders,
                             const std::vector<CutoffL2Event>& trades,
                             const std::vector<CutoffL2Event>& cancels,
                             std::vector<CutoffL2Row>& out_rows,
                             CutoffL2Diag& diag) {
    std::array<L2DecisionTarget, n_decision_cutoffs> targets{};
    for (std::size_t s = 0; s < n_decision_cutoffs; ++s) {
        targets[s] = L2DecisionTarget{decision_cutoffs[s], static_cast<std::uint8_t>(s), 0u};
    }
    extract_stock_l2_windows(stock, code_idx, l1_halted, targets, orders, trades, cancels, out_rows, diag);
}

} // namespace t0
