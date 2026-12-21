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

void restorescale_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("restorescale_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    // Verify exact scale invariance & P2 same-state invariants across all 4 frozen capital tiers
    // scaled proportionally (20M/30M/50M/100M -> factor 0.2, 0.3, 0.5, 1.0 of a synthetic base).
    const std::array<double, 4> scales = {0.2, 0.3, 0.5, 1.0};
    for (double sc : scales) {
        // 1. Zero-gap day: R2 does not trigger => P2 == R2 == E2 bit-identical!
        {
            std::vector<OpeningResources> b(N, {10.0, 1.e7, 1.e7, 2000.0 * sc, 0.0, false});
            b[10].gap = 1000.0 * sc;
            const double free_cash = 100000.0 * sc, target = 50000.0 * sc;
            const auto e2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 3);
            const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
            const auto p2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 6);
            expect(!p2.lr.r2_triggered && p2.lr.restored_lots == 0, "scale zero-gap: zero restore");
            expect(p2.orders == r2.orders && r2.orders == e2.orders, "scale zero-gap: P2 == R2 == E2");
            expect(p2.base_cash == r2.base_cash && p2.active_cash == r2.active_cash, "scale zero-gap: cash parity");
        }

        // 2. Crowded day across all 4 scales (0.2x, 0.3x, 0.5x, 1.0x):
        //    E2 Build crowds free_cash -> R2 trims Build (including head slot 0) -> P2 restores
        //    non-head Build lots in ascending security order while keeping Active head orders &
        //    head-stock Build 100% bit-identical to R2!
        {
            std::vector<OpeningResources> b(N, {10.0, 1.e7, 1.e7, 2000.0 * sc, 0.0, false});
            b[0].gap = 400.0; // Head stock Build (positive in E2, trimmed to 0 in R2, MUST stay excluded in P2!)
            for (unsigned i = 10; i < 15; ++i) b[i].gap = 100.0;
            b[15].gap = 2000.0; // Large non-head Build so E2 always crowds buffer < target across all 4 scales
            b[20].limit = 90.0; // Expensive 1-lot = 9000.81
            b[20].gap = 100.0;
            b[21].gap = 100.0;
            const double target = 40000.0 * sc;
            const double free_cash = target + 5500.0; // Leaves 5500 for Build across all scales
            const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
            const auto p2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 6);
            expect(p2.lr.r2_triggered, "scale crowded day triggers R2/P2");
            expect(p2.lr.head_trimmed_build_excluded_yuan > 0.0, "scale head Build excluded");
            expect(p2.lr.restored_lots == 3, "scale P2 restores 3 non-head lots (3000.27 <= 3499.82)");
            expect(p2.base_cash + p2.lr.t0_reserve_yuan <= free_cash + tiny, "scale P2 respects t0_reserve");
            std::vector<Reservation> act_r2, act_p2;
            double b0_r2 = 0.0, b0_p2 = 0.0;
            for (const auto& o : r2.orders) {
                if (o.kind == Reservation::Active) act_r2.push_back(o);
                if (o.kind == Reservation::Build && o.id == 0) b0_r2 += o.raw;
            }
            for (const auto& o : p2.orders) {
                if (o.kind == Reservation::Active) act_p2.push_back(o);
                if (o.kind == Reservation::Build && o.id == 0) b0_p2 += o.raw;
            }
            expect(act_p2 == act_r2, "scale P2 Active bit-identical to R2");
            expect(std::abs(b0_p2 - b0_r2) < tiny, "scale P2 head Build bit-identical to R2");
        }

        // 3. Insufficient free_cash: free_cash < min(target, head_cap) => restore_budget == 0 & P2 == R2!
        {
            std::vector<OpeningResources> b(N, {10.0, 1.e7, 1.e7, 2000.0 * sc, 0.0, false});
            b[10].gap = 1000.0;
            const double target = 40000.0 * sc;
            const double free_cash = 20000.0 * sc;
            const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
            const auto p2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 6);
            expect(p2.lr.r2_triggered && p2.lr.restore_budget_yuan == 0.0 && p2.lr.restored_lots == 0,
                   "scale insufficient free_cash: zero restore");
            expect(p2.orders == r2.orders && p2.base_cash == 0.0, "scale insufficient free_cash: P2 == R2");
        }
    }

    std::cout << "Restorescale synthetic unit tests passed across all 4 frozen scale factors (0.2x, 0.3x, 0.5x, 1.0x)\n";
}

void restorescale_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                      const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                      const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 9 || full.days.size() != 308)
        throw std::runtime_error("Restorescale scope mismatch (expected 9 accounts [20M/30M/50M x E2/R2/P2] and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        double capital;
        int spare_mode;
    };
    const std::array<ExpectedArm, 9> expected = {{
        {"headfirstE_eq2_c2_20m",     2.0e7, 3},
        {"reservefirstR2_eq2_c2_20m", 2.0e7, 5},
        {"lotrestoreP2_eq2_c2_20m",   2.0e7, 6},
        {"headfirstE_eq2_c2_30m",     3.0e7, 3},
        {"reservefirstR2_eq2_c2_30m", 3.0e7, 5},
        {"lotrestoreP2_eq2_c2_30m",   3.0e7, 6},
        {"headfirstE_eq2_c2_50m",     5.0e7, 3},
        {"reservefirstR2_eq2_c2_50m", 5.0e7, 5},
        {"lotrestoreP2_eq2_c2_50m",   5.0e7, 6},
    }};
    for (unsigned j = 0; j < 9; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            std::abs(a.capital - e.capital) > 1e-6 || std::abs(a.stock - 0.98) > 1e-12 ||
            a.priority2 || a.inactive || a.pct != 2 || a.flow_mode != 0 ||
            a.spare_mode != e.spare_mode || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen restorescale grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(9);
    std::vector<std::vector<LotRestoreDayRec>> all_lr(9);
    std::vector<std::string> errors(9);
    std::atomic<unsigned> next{0};

    auto worker_fn = [&]() {
        for (unsigned j; (j = next.fetch_add(1)) < 9;) {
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
                            throw std::runtime_error("Restorescale submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Restorescale ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Restorescale zero capacity filled");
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

                    // On P2 arms (spare_mode == 6), verify Active fills strictly respect reserved cash
                    unsigned active_fill_diffs = 0;
                    double active_flow_abs_diff = 0.0;
                    if (a.spare_mode == 6) {
                        for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                            const auto& o = row.plan.orders[k];
                            if (o.kind == Reservation::Active) {
                                const auto& f = row.fills.at(k);
                                if (-f.flow > o.reserved + tiny) {
                                    ++active_fill_diffs;
                                    active_flow_abs_diff += std::abs(-f.flow - o.reserved);
                                }
                            }
                        }
                    }

                    const auto check = past.run(t, x, buy, {}, index[t]);
                    compare(check);
                    if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                        throw std::runtime_error("Restorescale prefix cash or NAV mismatch on " + day.date);

                    all_lr[j].push_back({t, row.plan.spare, row.plan.rf, row.plan.lr, active_fill_diffs, active_flow_abs_diff});
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Restorescale prefix execution mismatch on " + day.date);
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

    const unsigned n_threads = std::max(1u, std::min({workers, 9u}));
    std::vector<std::thread> ts;
    for (unsigned k = 1; k < n_threads; ++k) ts.emplace_back(worker_fn);
    worker_fn();
    for (auto& th : ts) th.join();
    for (unsigned j = 0; j < 9; ++j) {
        if (!errors[j].empty())
            throw std::runtime_error(specs[j].name + ": " + errors[j]);
    }

    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17)
        << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";
    for (unsigned j = 0; j < 9; ++j) {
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
    for (unsigned j = 0; j < 9; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_lr[j]) {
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
    for (unsigned j = 0; j < 9; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_lr[j]) {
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
    for (unsigned j = 0; j < 9; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_lr[j]) {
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
                << r.same_state_active_fill_diffs << ',' << r.same_state_active_flow_abs_diff << '\n';
        }
    }
    lrf.close();

    std::cout << "Verified restorescale 9-arm (20M/30M/50M x E2/R2/P2) opening plans, ranks, 3-window price/volume probes, prefix, and same-state invariants: "
              << count << " sessions x 9 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
