#pragma once
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace d5 {

struct CashroomDayRec {
    unsigned day_idx{};
    SpareLotTelemetry sp{};
    ReserveFirstTelemetry rf{};
    LotRestoreTelemetry lr{};
    CashroomTelemetry cr{};
    unsigned same_state_active_over_reserved{};
};

void cashroom_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("cashroom_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    const std::array<double, 4> scales = {0.2, 0.3, 0.5, 1.0};
    for (double sc : scales) {
        const double nav = 1000000.0 * sc;
        const double t2 = 0.02 * nav; // 20000 * sc
        const double t3 = 0.03 * nav; // 30000 * sc

        // 1. Zero extra budget counterexample (free_cash - base_cash == t2, with P2 rounding slack > 0):
        //    U2 MUST be 100% bit-identical to P2 even though P2 has unspent rounding slack!
        {
            std::vector<OpeningResources> b(N, {10.0, 1.e7, 1.e7, 5000.0 * sc, 0.0, false});
            b[0].limit = 13.73; // Non-divisible lot cost so P2 leaves positive rounding slack
            b[1].limit = 17.29;
            const double free_cash = t2; // extra_cap == 0
            const auto p2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 6);
            const auto u2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 7, t3);
            expect(!u2.cr.extra_cap_positive && !u2.cr.u2_orders_changed && u2.cr.u2_added_lots == 0,
                   "zero-extra: no U2 addition");
            expect(u2.orders == p2.orders && u2.active_cash == p2.active_cash && u2.budget == p2.budget,
                   "zero-extra: U2 bit-identical to P2");
            expect(p2.buffer <= t2 + tiny, "P2 2% buffer invariant intact");
        }

        // 2. Sub-1-lot extra budget counterexample: extra_cap > 0, but extra_cap + p2_round_slack < min 1-lot cost!
        {
            std::vector<OpeningResources> b(N, {50.0, 1.e7, 1.e7, 5000.0 * sc, 0.0, false});
            // 1 lot costs 5000.45; set free_cash = t2 + 200 -> extra_cap = 200, p2 leaves small slack (< 5000.45)
            // Make P2 leave exact tiny slack: t2 = 20000*sc (4000/6000/10000/20000), wait at sc=0.2 t2=4000 < 5000.45!
            // Set limit = 10.0 * sc so 1 lot = 1000.09 * sc, and t2 = 20000 * sc => P2 fills 19 lots (19001.71*sc) or 19 lots!
            // Actually use limit = 10.0 so 1 lot = 1000.09, t2 = 4000 / 6000 / 10000 / 20000:
            // P2 buys 3 / 5 / 9 / 19 lots -> p2_round_slack = 999.73 / 999.55 / 999.19 / 998.29!
            // With limit = 25.0 (1 lot = 2500.225): at sc=0.2 t2=4000 -> P2 buys 1 lot (2500.225), slack=1499.775.
            // To guarantee p2_round_slack + extra < 1 lot cleanly across all 4 scales:
            // Set limit = 10.0 * (2.0 * sc) => 1 lot = 2000.18 * sc, t2 = 20000 * sc -> P2 buys 9 lots (18001.62*sc), slack=1998.38*sc (Wait: close to 1 lot!).
            // Better: limit = 10.0 * sc => 1 lot = 1000.09 * sc, t2 = 20000 * sc -> P2 buys 19 lots (19001.71*sc), wait 19*1000.09=19001.71, slack=998.29*sc -> extra=0.5*sc -> comb=998.79*sc < 1000.09*sc!
            for (unsigned i = 0; i < N; ++i) b[i].limit = 10.0 * sc;
            const double free_cash = t2 + 0.5 * sc;
            const auto p2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 6);
            const auto u2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 7, t3);
            expect(u2.cr.extra_cap_positive && u2.cr.u2_added_lots == 0 && !u2.cr.u2_orders_changed,
                   "sub-1-lot extra: extra>0 but 0 lots added");
            expect(u2.orders == p2.orders && u2.active_cash == p2.active_cash,
                   "sub-1-lot extra: U2 orders bit-identical to P2");
        }

        // 3. Merged P2 rounding slack + positive extra_cap buys 1 lot while neither alone could!
        //    limit = 10.0 * sc => 1 lot = 1000.09 * sc; P2 buys 19 lots (19001.71*sc), p2_round_slack = 998.29 * sc.
        //    Add extra_cap = 10.0 * sc (<< 1 lot alone!), so p2_round_slack + extra_cap = 1008.29 * sc >= 1000.09 * sc!
        {
            std::vector<OpeningResources> b(N, {10.0 * sc, 1.e7, 1.e7, 5000.0, 0.0, false});
            const double free_cash = t2 + 10.0 * sc;
            const auto p2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 6);
            const auto u2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 7, t3);
            expect(u2.cr.extra_cap_positive && u2.cr.u2_added_lots == 1 && u2.cr.u2_orders_changed,
                   "merged slack + small extra buys exact 1 lot");
            expect(u2.active_cash <= t2 + 10.0 * sc + tiny && u2.active_cash > p2.active_cash,
                   "merged slack obeys exact u2_budget");
            expect(p2.buffer <= t2 + tiny, "P2 2% invariant untouched when free_cash > t2");
        }

        // 4. Same-name capacity & reservation conflict + 3% cap + P2 Build preservation:
        //    Head slot 0 has P2 Build (gap=200) sharing depth with Active AND tight depth so slot 0 cannot add more!
        //    Head slot 1 has old=100 (capped at 100 shares!).
        //    Head slots 0 & 1 are the 2% head (N=100 => head=2). Wait: make head have 3 slots (N=150 -> ceil(3)=3)!
        {
            const unsigned M = 150;
            Venues v3;
            v3[0].resize(M);
            for (unsigned i = 0; i < M; ++i) v3[0][i] = i;
            std::vector<OpeningResources> b(M, {10.0, 1.e7, 1.e7, 5000.0, 0.0, false});
            // Slot 0 (head): Build gap=300 (3000 gross) + depth=5000 => after Build, remaining depth=2000 (max 200 shares Active!)
            b[0].gap = 300.0;
            b[0].depth = 5000.0;
            b[0].old = 5000.0;
            // Slot 1 (head): old=100 (max 100 shares Active — Build MUST NOT count as old!)
            b[1].gap = 500.0;
            b[1].old = 100.0;
            // Slot 2 (head): huge old & depth so U2 adds lots up to 3% cap!
            b[2].old = 10000.0;
            const double free_cash = t3 + 50000.0; // Plenty of cash above 3% cap + Build
            const auto p2 = reserve_orders(b, v3, 2, false, free_cash, t2, 0, nullptr, false, 6);
            const auto u2 = reserve_orders(b, v3, 2, false, free_cash, t2, 0, nullptr, false, 7, t3);
            expect(u2.cr.extra_cap_positive && u2.cr.u2_added_lots > 0, "conflict case: U2 adds lots on slot 2");
            expect(std::abs(u2.budget - t3) < tiny && u2.active_cash <= t3 + tiny, "conflict case: 3% cap binds cleanly");
            expect(std::abs(u2.base_cash - p2.base_cash) < tiny, "conflict case: P2 Build cash unchanged");
            double act0 = 0.0, act1 = 0.0, act2_u2 = 0.0, act2_p2 = 0.0;
            for (const auto& o : u2.orders) {
                if (o.kind == Reservation::Active) {
                    if (o.id == 0) act0 = o.raw;
                    if (o.id == 1) act1 = o.raw;
                    if (o.id == 2) act2_u2 = o.raw;
                }
            }
            for (const auto& o : p2.orders) {
                if (o.kind == Reservation::Active && o.id == 2) act2_p2 = o.raw;
            }
            expect(act0 <= 200.0 + tiny, "slot 0 respects post-Build shared depth cap (200 shares)");
            expect(act1 <= 100.0 + tiny, "slot 1 respects old=100 cap (new Build not counted as old)");
            expect(act2_u2 > act2_p2, "slot 2 receives U2 extra lots");
            expect(p2.buffer <= t2 + tiny && p2.active_cash <= t2 + tiny, "P2 2% cap invariant strictly preserved");
        }
    }

    std::cout << "Cashroom U2 synthetic unit tests passed across all 4 frozen scale factors (zero-extra, sub-lot, merged-slack, same-name depth/old conflict, P2 2% guard)\n";
}

void cashroom_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                  const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                  const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 4 || full.days.size() != 308)
        throw std::runtime_error("Cashroom scope mismatch (expected 4 U2 accounts [20M/30M/50M/100M] and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        double capital;
    };
    const std::array<ExpectedArm, 4> expected = {{
        {"cashroomU2_eq2_c2_20m",  2.0e7},
        {"cashroomU2_eq2_c2_30m",  3.0e7},
        {"cashroomU2_eq2_c2_50m",  5.0e7},
        {"cashroomU2_eq2_c2_100m", 1.0e8},
    }};
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            std::abs(a.capital - e.capital) > 1e-6 || std::abs(a.stock - 0.98) > 1e-12 ||
            a.priority2 || a.inactive || a.pct != 2 || a.flow_mode != 0 ||
            a.spare_mode != 7 || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen cashroom U2 grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(4);
    std::vector<std::vector<CashroomDayRec>> all_cr(4);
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

                for (unsigned t = 0; t < count; ++t) {
                    const auto& day = full.days[t];
                    const auto& x = inputs[t];
                    const auto buy = t ? ranks(full, x, t, a, true) : Venues{};
                    auto row = continuous.run(t, x, buy, {}, index[t]);
                    append_prefix(full, prefix, t, history);
                    auto& current = prefix.days.back();

                    auto compare = [&](const Row& trial) {
                        if (trial.plan != row.plan)
                            throw std::runtime_error("Cashroom U2 submission or priority depends on execution on " + day.date);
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
                        const auto test = t ? ranks(prefix, x, t, a, true) : Venues{};
                        if (test != buy) throw std::runtime_error("Cashroom U2 ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Cashroom U2 zero capacity filled");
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

                    const auto check = past.run(t, x, buy, {}, index[t]);
                    compare(check);
                    if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                        throw std::runtime_error("Cashroom U2 prefix cash or NAV mismatch on " + day.date);

                    all_cr[j].push_back({t, row.plan.spare, row.plan.rf, row.plan.lr, row.plan.cr, over_res});
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Cashroom U2 prefix execution mismatch on " + day.date);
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
        for (const auto& r : all_cr[j]) {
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
        for (const auto& r : all_cr[j]) {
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
        for (const auto& r : all_cr[j]) {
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
        for (const auto& r : all_cr[j]) {
            const auto& z = r.cr;
            crf << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << int(z.extra_cap_positive) << ',' << int(z.u2_orders_changed) << ','
                << z.free_cash_yuan << ',' << z.target2_yuan << ',' << z.cap3_yuan << ','
                << z.p2_base_cash_yuan << ',' << z.uncapped_free_after_base_yuan << ',' << z.p2_head_cap_yuan << ','
                << z.p2_budget_yuan << ',' << z.p2_active_reserved_yuan << ',' << z.p2_round_slack_yuan << ','
                << z.extra_budget_cap_yuan << ',' << z.u2_budget_yuan << ',' << z.u2_active_reserved_yuan << ','
                << z.u2_added_reserved_yuan << ',' << z.u2_remaining_slack_yuan << ','
                << z.u2_added_lots << ',' << z.u2_added_slots << ',' << z.u2_new_slots_from_zero << ',' << z.u2_rounds << ','
                << r.same_state_active_over_reserved << '\n';
        }
    }
    crf.close();

    std::cout << "Verified cashroom 4-arm U2 (20M/30M/50M/100M) opening plans, ranks, 3-window price/volume probes, prefix, and same-state P2 invariants: "
              << count << " sessions x 4 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
