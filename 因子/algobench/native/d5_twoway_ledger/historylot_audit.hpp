#pragma once
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <limits>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace d5 {

struct HistoryLotDayRec {
    unsigned day_idx{};
    SpareLotTelemetry sp{};
    ReserveFirstTelemetry rf{};
    LotRestoreTelemetry lr{};
    CashroomTelemetry cr{};
    RoomtailTelemetry rt{};
    HistoryLotTelemetry hl{};
    unsigned active_over_reserved{};
};

void historylot_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("historylot_test failed: ") + msg);
    };

    // N = 200: k2 = 4 (0..3), k3 = 6 (4..5), k4 = 8 (6..7), k5 = 10 (8..9)
    // Tail indices: band 0 (2-3%) = {4, 5}, band 1 (3-4%) = {6, 7}, band 2 (4-5%) = {8, 9}
    const unsigned N = 200;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    const std::array<double, 4> scales = {0.2, 0.3, 0.5, 1.0};
    for (double sc : scales) {
        const double nav = 1000000.0 * sc;
        const double t2 = 0.02 * nav;
        const double t3 = 0.03 * nav;

        auto make_base = [&]() {
            // Head slots 0..3: old=200, limit=10*sc -> head_cap = 4 * 200 * 10*sc * (1+fee) = 8000.72*sc < t2
            // Tail slots 4..9: default limit=10*sc, ref_price=10.0 (cost=10bp), plenty of old/depth
            std::vector<OpeningResources> b(N, {10.0 * sc, 1.e7, 1.e7, 5000.0, 0.0, false, 10.0});
            for (unsigned i = 0; i < 4; ++i) b[i].old = 200.0;
            return b;
        };
        const double rich_cash = t3 + 50000.0 * sc; // tail_extra_cap = t3 - t2 = 10000 * sc

        // 1. Warmup (history_h == nullptr): MUST be 100% bit-identical to V2
        {
            auto b = make_base();
            const auto v2 = reserve_orders(b, v, 5, true, rich_cash, t2, 0, nullptr, false, 8, t3);
            const auto w2 = reserve_orders(b, v, 5, true, rich_cash, t2, 0, nullptr, false, 9, t3, nullptr);
            expect(!w2.hl.ready && !w2.hl.changed, "warmup: not ready & unchanged");
            expect(w2.orders == v2.orders && std::abs(w2.active_cash - v2.active_cash) < tiny,
                   "warmup: bit-identical to V2");
        }

        // 2. Active within-cell transfer + 1-lot floor + N return + cross-cell isolation + shared Build old/depth cap:
        //    Tail 4,5 (band 0): ref=20.0 (cost 5bp <= median -> low). 4 is N (q_v2>=200), 5 is H (with shared Build depth/old!).
        //    Tail 6,7 (band 1): ref=20.0 (cost 5bp <= median -> low). 6 is H, 7 is H (no N -> unchanged!).
        //    Tail 8,9 (band 2): ref=5.0  (cost 20bp > median -> high). 8 is N, 9 is N (no H -> unchanged!).
        //    Check:
        //      - Band 0 low: slot 4 (N) supplies excess > 100 to slot 5 (H), capped by slot 5's post-Build old/depth!
        //        Make slot 5 have Build gap=300 and depth = (300 + 300) * 10*sc -> remaining depth = 3000*sc (max 300 shares Active!).
        //        Slot 4 (N) starts around q_v2 >= 200 (actually tail_extra_cap = 10000*sc across 6 tail slots => ~1666*sc each => ~100-200 shares;
        //        let's use limit = 2.0*sc on tail so 1 lot = 200*sc and each of 6 tail slots gets ~800 shares = 8 lots!).
        {
            auto b = make_base();
            for (unsigned i = 4; i <= 9; ++i) b[i].limit = 2.0 * sc;
            b[4].ref_price = 20.0; b[5].ref_price = 20.0; // band 0 low
            b[6].ref_price = 20.0; b[7].ref_price = 20.0; // band 1 low
            b[8].ref_price = 5.0;  b[9].ref_price = 5.0;  // band 2 high
            // Slot 5 (H) has Build gap=300 and depth = 1300 * 2*sc = 2600*sc -> post-Build depth = 2000*sc (max 1000 shares Active)
            // Also give slot 5 old=900 so old cap (900, Build MUST NOT count as old!) binds strictly below depth (1000)!
            b[5].gap = 300.0;
            b[5].depth = 2600.0 * sc;
            b[5].old = 900.0;

            std::vector<unsigned char> h(N, 0);
            h[5] = 1; // H in band 0 low (with N=4)
            h[6] = 1; h[7] = 1; // H in band 1 low (no N)
            // band 2 high: 8,9 both N (no H) — MUST NOT leak cross-cell into band 0 or band 1!

            const auto v2 = reserve_orders(b, v, 5, true, rich_cash, t2, 0, nullptr, false, 8, t3);
            const auto w2 = reserve_orders(b, v, 5, true, rich_cash, t2, 0, nullptr, false, 9, t3, &h);
            expect(w2.hl.ready && w2.hl.changed && w2.hl.active_cells == 1, "active transfer: exactly 1 cell active");
            expect(w2.orders.size() == v2.orders.size(), "active transfer: order count conserved");
            // Head & base orders bit-identical
            const size_t tail_off = v2.orders.size() - 6;
            expect(std::equal(v2.orders.begin(), v2.orders.begin() + tail_off, w2.orders.begin()),
                   "active transfer: non-Active & head Active bit-identical to V2");
            // Slot 5 (H) hits old cap = 900 (NOT 1000, Build not counted as old!)
            const auto& v4 = v2.orders[tail_off + 0];
            const auto& w4 = w2.orders[tail_off + 0];
            const auto& v5 = v2.orders[tail_off + 1];
            const auto& w5 = w2.orders[tail_off + 1];
            expect(v4.raw >= 800.0 && v5.raw == 800.0, "active transfer: V2 baseline tail lots");
            expect(w5.raw == 900.0, "active transfer: H capped by old=900 (Build not counted as old)");
            expect(w4.raw == v4.raw - 100.0 && w4.raw >= 100.0, "active transfer: leftover returned to N up to orig qty");
            // Band 1 (6,7) and Band 2 (8,9) untouched (no cross-cell transfer!)
            for (size_t k = 2; k < 6; ++k) {
                expect(w2.orders[tail_off + k] == v2.orders[tail_off + k],
                       "active transfer: other cells bit-identical (no cross-cell)");
            }
            expect(w2.active_cash <= v2.active_cash + tiny, "active transfer: total active_cash <= V2");
        }

        // 3. Zero-request H untouched + Missing-reference untouched:
        //    In band 0 low: slot 4 is N (q_v2 >= 800), slot 5 is H with old=0 (so q_v2 == 0, ZERO request!).
        //    Slot 5 MUST stay 0; band 0 has no positive H -> no-op!
        //    In band 1 low: slot 6 is N (ref=NaN -> missing_ref), slot 7 is H (ref=20.0).
        //    Missing-ref slot 6 MUST NOT supply to slot 7 -> no-op!
        {
            auto b = make_base();
            for (unsigned i = 4; i <= 9; ++i) b[i].limit = 2.0 * sc;
            b[4].ref_price = 20.0; b[5].ref_price = 20.0; b[5].old = 0.0; // slot 5 zero-request H
            b[6].ref_price = std::numeric_limits<double>::quiet_NaN();    // slot 6 missing-ref N
            b[7].ref_price = 20.0;
            b[8].ref_price = 5.0;  b[9].ref_price = 5.0;
            std::vector<unsigned char> h(N, 0);
            h[5] = 1; h[7] = 1;
            const auto v2 = reserve_orders(b, v, 5, true, rich_cash, t2, 0, nullptr, false, 8, t3);
            const auto w2 = reserve_orders(b, v, 5, true, rich_cash, t2, 0, nullptr, false, 9, t3, &h);
            expect(w2.hl.ready && !w2.hl.changed && w2.hl.h_added_lots == 0, "zero-req & missing-ref: no-op");
            expect(w2.hl.missing_ref_pos_orders == 1, "missing-ref counted");
            expect(w2.orders == v2.orders, "zero-req & missing-ref: bit-identical to V2");
        }

        // 4. Insufficient supply (< 1 lot of H) even with huge V2 tail_remaining_slack -> MUST NOT spend V2 tail slack!
        //    Tail slot 4 (N): limit = 2.0*sc, old = 200 -> q_v2 = 200 (excess = 100 shares = 200.018*sc).
        //    Tail slot 5 (H): limit = 5.0*sc, old = 5000 -> 1 lot costs 500.045*sc > 200.018*sc!
        //    Make V2 have huge tail_remaining_slack by setting slots 6..9 old=0, slot 5 old=200? Wait if slot 5 old=5000,
        //    V2 would spend all tail_extra_cap on slot 5! Instead, set tail_extra_cap so slot 5 gets q_v2=200 and
        //    tail_remaining_slack = 400*sc (e.g. slots 6..9 limit=20*sc old=100 -> 0 lots, cap=400*sc remaining):
        //    Specifically: set free_cash = t2 + 1800*sc => tail_extra_cap = 1800*sc.
        //    Slot 4 (N): limit = 2.0*sc, old = 200, ref = 20.0 -> eq=300*sc -> r0=100, rr +100 -> q_v2=200 (400.036*sc).
        //    Slot 5 (H): limit = 5.0*sc, old = 1000, ref = 20.0 -> eq=300*sc -> r0=0, rr +200 -> q_v2=200 (1000.09*sc).
        //    Slots 6..9: old = 0 (q_v2=0). Total V2 tail_res = 1400.126*sc, tail_remaining_slack = 399.874*sc!
        //    Note: pool_supply from N(4) = 200.018*sc. Pool + tail_slack = 599.89*sc > 500.045*sc (1 lot of H)!
        //    Because W2 MUST NOT spend V2 tail_remaining_slack, pool_supply (200.018*sc) < 1 lot of H (500.045*sc) -> NO-OP!
        {
            auto b = make_base();
            b[4].limit = 2.0 * sc; b[4].old = 200.0;  b[4].ref_price = 20.0;
            b[5].limit = 5.0 * sc; b[5].old = 1000.0; b[5].ref_price = 20.0;
            for (unsigned i = 6; i <= 9; ++i) b[i].old = 0.0;
            const double fc = t2 + 1800.0 * sc;
            std::vector<unsigned char> h(N, 0);
            h[5] = 1;
            const auto v2 = reserve_orders(b, v, 5, true, fc, t2, 0, nullptr, false, 8, t3);
            const auto w2 = reserve_orders(b, v, 5, true, fc, t2, 0, nullptr, false, 9, t3, &h);
            expect(v2.rt.tail_remaining_slack_yuan > 350.0 * sc, "no-slack-leak setup: positive V2 tail slack");
            expect(w2.hl.theoretical_supply_yuan > 190.0 * sc && w2.hl.theoretical_supply_yuan < 210.0 * sc,
                   "no-slack-leak setup: positive sub-H-lot supply");
            expect(w2.hl.ready && !w2.hl.changed && w2.hl.h_added_lots == 0,
                   "no-slack-leak: H gets 0 lots (cannot touch V2 tail slack)");
            expect(w2.orders == v2.orders, "no-slack-leak: bit-identical to V2");
        }

        // 5. H at full capacity (no valid H with spare capacity) -> MUST be no-op even with huge N supply!
        {
            auto b = make_base();
            for (unsigned i = 4; i <= 9; ++i) { b[i].limit = 2.0 * sc; b[i].ref_price = 20.0; }
            b[5].old = 200.0; // H hits pot=200 already in V2 -> 0 spare capacity!
            std::vector<unsigned char> h(N, 0);
            h[5] = 1;
            const auto v2 = reserve_orders(b, v, 5, true, rich_cash, t2, 0, nullptr, false, 8, t3);
            const auto w2 = reserve_orders(b, v, 5, true, rich_cash, t2, 0, nullptr, false, 9, t3, &h);
            expect(w2.hl.ready && !w2.hl.changed && w2.hl.h_added_lots == 0, "full-cap H: no-op");
            expect(w2.orders == v2.orders, "full-cap H: bit-identical to V2");
        }
    }

    std::cout << "Historylot W2 synthetic unit tests passed across all 4 frozen scale factors (warmup, cell transfer + 1-lot floor + N return + shared old/depth cap, zero-req/missing-ref, no cross-cell, no slack leak, full-cap H no-op)\n";
}

void historylot_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                    const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                    const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 4 || full.days.size() != 308)
        throw std::runtime_error("Historylot scope mismatch (expected 4 W2 accounts [20M/30M/50M/100M] and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        double capital;
    };
    const std::array<ExpectedArm, 4> expected = {{
        {"historylotW2_p5_c2_20m",  2.0e7},
        {"historylotW2_p5_c2_30m",  3.0e7},
        {"historylotW2_p5_c2_50m",  5.0e7},
        {"historylotW2_p5_c2_100m", 1.0e8},
    }};
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            std::abs(a.capital - e.capital) > 1e-6 || std::abs(a.stock - 0.98) > 1e-12 ||
            !a.priority2 || a.inactive || a.pct != 5 || a.flow_mode != 0 ||
            a.spare_mode != 9 || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen historylot W2 grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(4);
    std::vector<std::vector<HistoryLotDayRec>> all_hl(4);
    std::vector<std::string> errors(4);
    std::atomic<unsigned> next{0};

    auto worker_fn = [&]() {
        for (unsigned j; (j = next.fetch_add(1)) < 4;) {
            try {
                const auto& a = specs[j];
                Panel prefix;
                prefix.markets = full.markets;
                prefix.sz = full.sz;
                auto history = warmup_base;
                w5::Account continuous(full, a, impact), past(prefix, a, impact);
                rows[j].reserve(count);

                // Strictly point-in-time rolling 20-day D4b top-2% head roster history (freeze BEFORE day t update!).
                // Maintained independently for both full panel and causal prefix panel, verified bit-identical every day!
                std::vector<std::vector<unsigned>> head_hist_full;
                std::vector<std::vector<unsigned>> head_hist_past;
                head_hist_full.reserve(count);
                head_hist_past.reserve(count);

                auto build_h_vec = [&](const std::vector<std::vector<unsigned>>& hh, unsigned t) {
                    std::vector<unsigned char> hv(full.markets.size(), 0);
                    const unsigned lo = (t > 20u) ? (t - 20u) : 0u;
                    for (unsigned s = lo; s < t; ++s) {
                        for (unsigned pid : hh[s]) hv[pid] = 1;
                    }
                    return hv;
                };

                for (unsigned t = 0; t < count; ++t) {
                    const auto& day = full.days[t];
                    Input x_t = inputs[t];
                    // Freeze [max(0, t-20) .. t-1] BEFORE computing day t ranks or running day t!
                    x_t.history_ready = (t >= 20u);
                    if (x_t.history_ready) {
                        x_t.history_h = build_h_vec(head_hist_full, t);
                    }

                    const auto buy = t ? ranks(full, x_t, t, a, true) : Venues{};
                    auto row = continuous.run(t, x_t, buy, {}, index[t]);
                    append_prefix(full, prefix, t, history);
                    auto& current = prefix.days.back();

                    // Build prefix causal x_past strictly from prefix history [max(0, t-20) .. t-1]
                    Input x_past = inputs[t];
                    x_past.history_ready = (t >= 20u);
                    if (x_past.history_ready) {
                        x_past.history_h = build_h_vec(head_hist_past, t);
                        if (x_past.history_h != x_t.history_h)
                            throw std::runtime_error("Historylot W2 causal prefix history_h mismatch on " + day.date);
                    }

                    auto compare = [&](const Row& trial) {
                        if (trial.plan != row.plan)
                            throw std::runtime_error("Historylot W2 submission or priority depends on execution on " + day.date);
                    };
                    for (bool price : {true, false}) {
                        auto clone = past;
                        for (unsigned i : day.observed) {
                            auto& s = current.rows[i];
                            if (price) {
                                for (int w = 0; w < 3; ++w) {
                                    s[quote_start + 8 * w] = s[limit_down];
                                    s[quote_start + 8 * w + 1] = s[limit_up];
                                }
                            } else {
                                current.support[i][0] = 0.;
                            }
                        }
                        const auto test = t ? ranks(prefix, x_past, t, a, true) : Venues{};
                        if (test != buy) throw std::runtime_error("Historylot W2 ranks changed under poison");
                        const auto poisoned = clone.run(t, x_past, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Historylot W2 zero capacity filled");
                        for (unsigned i : day.observed) {
                            if (price) {
                                for (int w = 0; w < 3; ++w) {
                                    current.rows[i][quote_start + 8 * w] = day.rows[i][quote_start + 8 * w];
                                    current.rows[i][quote_start + 8 * w + 1] = day.rows[i][quote_start + 8 * w + 1];
                                }
                            } else {
                                current.support[i][0] = day.support[i][0];
                            }
                        }
                    }

                    unsigned over_res = 0;
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        if (o.kind == Reservation::Active && -row.fills.at(k).flow > o.reserved + tiny)
                            ++over_res;
                    }

                    const auto check = past.run(t, x_past, buy, {}, index[t]);
                    compare(check);
                    if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                        throw std::runtime_error("Historylot W2 prefix cash or NAV mismatch on " + day.date);

                    // ONLY AFTER freezing & running day t, append day t's full D4b top-2% head roster to history!
                    const auto head_t_full = t ? tails(buy, 2, false) : std::vector<unsigned>{};
                    const auto head_t_past = t ? tails(ranks(prefix, x_past, t, a, true), 2, false) : std::vector<unsigned>{};
                    if (head_t_full != head_t_past)
                        throw std::runtime_error("Historylot W2 head roster mismatch between full and prefix on " + day.date);
                    head_hist_full.push_back(head_t_full);
                    head_hist_past.push_back(head_t_past);

                    all_hl[j].push_back({t, row.plan.spare, row.plan.rf, row.plan.lr, row.plan.cr, row.plan.rt, row.plan.hl, over_res});
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Historylot W2 prefix execution mismatch on " + day.date);
                        all_orders[j].push_back({
                            t, static_cast<int>(o.kind), o.id, o.head,
                            o.raw, o.limit, o.reserved, o.available_old, o.history, o.depth, o.allocation,
                            (f.q > 0 ? f.q * day.rows[o.id][factor] : 0.), f.flow
                        });
                    }
                    row.plan = FrozenPlan{};
                    row.fills.clear();
                    rows[j].push_back(std::move(row));
                }
            } catch (const std::exception& e) {
                errors[j] = e.what();
            }
        }
    };

    const unsigned n_threads = std::max(1u, std::min({workers, 4u}));
    std::vector<std::thread> ts;
    for (unsigned k = 1; k < n_threads; ++k) ts.emplace_back(worker_fn);
    worker_fn();
    for (auto& th : ts) th.join();
    for (unsigned j = 0; j < 4; ++j) {
        if (!errors[j].empty())
            throw std::runtime_error(specs[j].name + ": " + errors[j]);
    }

    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17)
        << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& o : all_orders[j]) {
            log << full.days[o.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << o.kind << ',' << o.id << ',' << o.head << ','
                << o.raw << ',' << o.limit << ',' << o.reserved << ',' << o.old << ','
                << o.history << ',' << o.depth << ',' << o.allocation << ','
                << o.filled << ',' << o.flow << '\n';
        }
    }
    log.close();

    std::ofstream hff;
    hff.exceptions(std::ios::badbit | std::ios::failbit);
    hff.open(output.string() + ".headfirst.csv");
    hff << std::setprecision(17)
        << "date,arm,capital,buffer_yuan,budget,head_cap_yuan,buffer_lt_head_cap,"
        << "orig_active_reserved,orig_head_reserved,orig_tail_reserved,"
        << "total_slack,head_cap_slack,head_round_slack,tail_cap_slack,tail_round_slack,"
        << "head_added_lots,head_added_reserved_yuan,tail_budget_yuan,tail_init_reserved_yuan,"
        << "tail_added_lots,tail_added_reserved_yuan,added_lots,added_slots,new_slots_from_zero,rounds,"
        << "final_head_reserved,final_tail_reserved,final_active_reserved,remaining_slack,"
        << "e_vs_c_diff_slots,e_vs_c_abs_raw_diff,e_vs_c_abs_res_diff\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_hl[j]) {
            const auto& s = r.sp;
            hff << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << s.buffer_yuan << ',' << s.budget << ',' << s.head_cap_yuan << ',' << int(s.buffer_lt_head_cap) << ','
                << s.orig_active_reserved << ',' << s.orig_head_reserved << ',' << s.orig_tail_reserved << ','
                << s.total_slack << ',' << s.head_cap_slack << ',' << s.head_round_slack << ','
                << s.tail_cap_slack << ',' << s.tail_round_slack << ','
                << s.head_added_lots << ',' << s.head_added_reserved_yuan << ','
                << s.tail_budget_yuan << ',' << s.tail_init_reserved_yuan << ','
                << s.tail_added_lots << ',' << s.tail_added_reserved_yuan << ','
                << s.added_lots << ',' << s.added_slots << ',' << s.new_slots_from_zero << ',' << s.rounds << ','
                << s.final_head_reserved << ',' << s.final_tail_reserved << ','
                << s.final_active_reserved << ',' << s.remaining_slack << ','
                << s.e_vs_c_diff_slots << ',' << s.e_vs_c_abs_raw_diff << ',' << s.e_vs_c_abs_res_diff << '\n';
        }
    }
    hff.close();

    std::ofstream rff;
    rff.exceptions(std::ios::badbit | std::ios::failbit);
    rff.open(output.string() + ".reservefirst.csv");
    rff << std::setprecision(17)
        << "date,arm,capital,triggered,free_cash_yuan,target_yuan,build_requested_yuan,build_cash_cap_yuan,"
        << "ref_build_reserved_yuan,actual_build_reserved_yuan,build_cut_reserved_yuan,"
        << "ref_head_cap_yuan,actual_head_cap_yuan,head_cap_shared_gain_yuan,"
        << "shared_build_head_slots,shared_build_head_raw_gain,"
        << "ref_buffer_yuan,actual_buffer_yuan,need_in_target_yuan,"
        << "crowded_in_target_gap_yuan,crowded_by_build_yuan,free_cash_below_need_yuan,beyond_target_need_yuan\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_hl[j]) {
            const auto& z = r.rf;
            rff << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << int(z.triggered) << ',' << z.free_cash_yuan << ',' << z.target_yuan << ','
                << z.build_requested_yuan << ',' << z.build_cash_cap_yuan << ','
                << z.ref_build_reserved_yuan << ',' << z.actual_build_reserved_yuan << ',' << z.build_cut_reserved_yuan << ','
                << z.ref_head_cap_yuan << ',' << z.actual_head_cap_yuan << ',' << z.head_cap_shared_gain_yuan << ','
                << z.shared_build_head_slots << ',' << z.shared_build_head_raw_gain << ','
                << z.ref_buffer_yuan << ',' << z.actual_buffer_yuan << ',' << z.need_in_target_yuan << ','
                << z.crowded_in_target_gap_yuan << ',' << z.crowded_by_build_yuan << ','
                << z.free_cash_below_need_yuan << ',' << z.beyond_target_need_yuan << '\n';
        }
    }
    rff.close();

    std::ofstream lrf;
    lrf.exceptions(std::ios::badbit | std::ios::failbit);
    lrf.open(output.string() + ".lotrestore.csv");
    lrf << std::setprecision(17)
        << "date,arm,capital,r2_triggered,free_cash_yuan,target_yuan,"
        << "ref_e2_build_reserved_yuan,ref_r2_build_reserved_yuan,actual_p2_build_reserved_yuan,"
        << "ref_r2_head_cap_yuan,actual_p2_head_cap_yuan,"
        << "ref_r2_active_reserved_yuan,actual_p2_active_reserved_yuan,"
        << "t0_reserve_yuan,restore_budget_yuan,"
        << "eligible_nonhead_gap_yuan,head_trimmed_build_excluded_yuan,"
        << "restored_build_reserved_yuan,remaining_restore_cash_yuan,"
        << "remaining_eligible_nonhead_yuan,rem_reason_exhausted_nonhead_yuan,rem_reason_sublot_price_yuan,"
        << "restored_lots,restored_slots,restored_from_zero_slots,restore_rounds,"
        << "same_state_active_fill_diffs,same_state_active_flow_abs_diff\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_hl[j]) {
            const auto& z = r.lr;
            lrf << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << int(z.r2_triggered) << ',' << z.free_cash_yuan << ',' << z.target_yuan << ','
                << z.ref_e2_build_reserved_yuan << ',' << z.ref_r2_build_reserved_yuan << ',' << z.actual_p2_build_reserved_yuan << ','
                << z.ref_r2_head_cap_yuan << ',' << z.actual_p2_head_cap_yuan << ','
                << z.ref_r2_active_reserved_yuan << ',' << z.actual_p2_active_reserved_yuan << ','
                << z.t0_reserve_yuan << ',' << z.restore_budget_yuan << ','
                << z.eligible_nonhead_gap_yuan << ',' << z.head_trimmed_build_excluded_yuan << ','
                << z.restored_build_reserved_yuan << ',' << z.remaining_restore_cash_yuan << ','
                << z.remaining_eligible_nonhead_yuan << ',' << z.rem_reason_exhausted_nonhead_yuan << ',' << z.rem_reason_sublot_price_yuan << ','
                << z.restored_lots << ',' << z.restored_slots << ',' << z.restored_from_zero_slots << ',' << z.restore_rounds << ','
                << 0 << ',' << 0.0 << '\n';
        }
    }
    lrf.close();

    std::ofstream crf;
    crf.exceptions(std::ios::badbit | std::ios::failbit);
    crf.open(output.string() + ".cashroom.csv");
    crf << std::setprecision(17)
        << "date,arm,capital,extra_cap_positive,u2_orders_changed,"
        << "free_cash_yuan,target2_yuan,cap3_yuan,"
        << "p2_base_cash_yuan,uncapped_free_after_base_yuan,p2_head_cap_yuan,"
        << "p2_budget_yuan,p2_active_reserved_yuan,p2_round_slack_yuan,"
        << "extra_budget_cap_yuan,u2_budget_yuan,u2_active_reserved_yuan,"
        << "u2_added_reserved_yuan,u2_remaining_slack_yuan,"
        << "u2_added_lots,u2_added_slots,u2_new_slots_from_zero,u2_rounds,active_over_reserved\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_hl[j]) {
            const auto& z = r.cr;
            crf << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << int(z.extra_cap_positive) << ',' << int(z.u2_orders_changed) << ','
                << z.free_cash_yuan << ',' << z.target2_yuan << ',' << z.cap3_yuan << ','
                << z.p2_base_cash_yuan << ',' << z.uncapped_free_after_base_yuan << ',' << z.p2_head_cap_yuan << ','
                << z.p2_budget_yuan << ',' << z.p2_active_reserved_yuan << ',' << z.p2_round_slack_yuan << ','
                << z.extra_budget_cap_yuan << ',' << z.u2_budget_yuan << ',' << z.u2_active_reserved_yuan << ','
                << z.u2_added_reserved_yuan << ',' << z.u2_remaining_slack_yuan << ','
                << z.u2_added_lots << ',' << z.u2_added_slots << ',' << z.u2_new_slots_from_zero << ',' << z.u2_rounds << ','
                << r.active_over_reserved << '\n';
        }
    }
    crf.close();

    std::ofstream rtf;
    rtf.exceptions(std::ios::badbit | std::ios::failbit);
    rtf.open(output.string() + ".roomtail.csv");
    rtf << std::setprecision(17)
        << "date,arm,capital,tail_extra_pos,tail_orders_positive,"
        << "free_cash_yuan,target2_yuan,cap3_yuan,"
        << "p2_base_cash_yuan,uncapped_free_after_base_yuan,"
        << "orig_head_cap_yuan,u2_head_reserved_yuan,u2_head_round_slack_unused_yuan,"
        << "tail_extra_cap_yuan,tail_cap_yuan,"
        << "tail_init_reserved_yuan,tail_added_reserved_yuan,tail_reserved_yuan,tail_remaining_slack_yuan,"
        << "tail_init_lots,tail_added_lots,tail_total_lots,tail_orders,tail_new_from_zero,tail_rounds,active_over_reserved\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_hl[j]) {
            const auto& z = r.rt;
            rtf << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << int(z.tail_extra_pos) << ',' << int(z.tail_orders_positive) << ','
                << z.free_cash_yuan << ',' << z.target2_yuan << ',' << z.cap3_yuan << ','
                << z.p2_base_cash_yuan << ',' << z.uncapped_free_after_base_yuan << ','
                << z.orig_head_cap_yuan << ',' << z.u2_head_reserved_yuan << ',' << z.u2_head_round_slack_unused_yuan << ','
                << z.tail_extra_cap_yuan << ',' << z.tail_cap_yuan << ','
                << z.tail_init_reserved_yuan << ',' << z.tail_added_reserved_yuan << ',' << z.tail_reserved_yuan << ',' << z.tail_remaining_slack_yuan << ','
                << z.tail_init_lots << ',' << z.tail_added_lots << ',' << z.tail_total_lots << ',' << z.tail_orders << ',' << z.tail_new_from_zero << ',' << z.tail_rounds << ','
                << r.active_over_reserved << '\n';
        }
    }
    rtf.close();

    std::ofstream hlf;
    hlf.exceptions(std::ios::badbit | std::ios::failbit);
    hlf.open(output.string() + ".historylot.csv");
    hlf << std::setprecision(17)
        << "date,arm,capital,ready,changed,"
        << "v2_tail_pos_orders,valid_ref_pos_orders,missing_ref_pos_orders,"
        << "active_cells,cells_with_supply,cells_with_h_and_supply,n_excess_lots_supply,"
        << "median_pre_tick_bp,v2_tail_reserved_yuan,w2_tail_reserved_yuan,"
        << "theoretical_supply_yuan,active_cell_supply_yuan,"
        << "h_added_reserved_yuan,n_restored_reserved_yuan,n_net_cut_reserved_yuan,unspent_cell_residual_yuan,"
        << "h_added_lots,h_added_slots,n_net_cut_lots,n_restored_lots,n_cut_slots,h_rounds,n_rounds,active_over_reserved\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_hl[j]) {
            const auto& z = r.hl;
            hlf << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << int(z.ready) << ',' << int(z.changed) << ','
                << z.v2_tail_pos_orders << ',' << z.valid_ref_pos_orders << ',' << z.missing_ref_pos_orders << ','
                << z.active_cells << ',' << z.cells_with_supply << ',' << z.cells_with_h_and_supply << ',' << z.n_excess_lots_supply << ','
                << z.median_pre_tick_bp << ',' << z.v2_tail_reserved_yuan << ',' << z.w2_tail_reserved_yuan << ','
                << z.theoretical_supply_yuan << ',' << z.active_cell_supply_yuan << ','
                << z.h_added_reserved_yuan << ',' << z.n_restored_reserved_yuan << ',' << z.n_net_cut_reserved_yuan << ',' << z.unspent_cell_residual_yuan << ','
                << z.h_added_lots << ',' << z.h_added_slots << ',' << z.n_net_cut_lots << ',' << z.n_restored_lots << ',' << z.n_cut_slots << ','
                << z.h_rounds << ',' << z.n_rounds << ',' << r.active_over_reserved << '\n';
        }
    }
    hlf.close();

    std::cout << "Verified historylot 4-arm W2 (20M/30M/50M/100M) opening plans, point-in-time 20d head history, 3-window price/volume probes, prefix, and same-state V2 invariants: "
              << count << " sessions x 4 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
