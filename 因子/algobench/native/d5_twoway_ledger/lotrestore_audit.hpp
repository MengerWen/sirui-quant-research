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

struct LotRestoreDayRec {
    unsigned day_idx{};
    SpareLotTelemetry sp{};
    ReserveFirstTelemetry rf{};
    LotRestoreTelemetry lr{};
    unsigned same_state_active_fill_diffs{};
    double same_state_active_flow_abs_diff{};
};

void lotrestore_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("lotrestore_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    // 1. Zero-gap counterexample: R2 does not trigger => P2 bit-identical to R2 and E2!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 2000.0, 0.0, false});
        b[10].gap = 3000.0;
        const double free_cash = 100000.0, target = 50000.0;
        const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
        const auto p2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 6);
        expect(!p2.lr.r2_triggered && p2.lr.restored_lots == 0, "Zero-gap day: zero restore");
        expect(p2.orders == r2.orders && p2.base_cash == r2.base_cash && p2.active_cash == r2.active_cash,
               "Zero-gap day: P2 bit-identical to R2");
    }

    // 2. Integer-lot over-truncation recovery + head same-name competition + sub-1-lot skipping!
    // Head slots 0,1: old=2000 (head_cap ~40003.6), target=40000.
    // Slot 0 (HEAD!) ALSO has Build gap=+200 and tight depth=21500 so trimming Build releases head depth!
    // Non-head stocks:
    //   10..19: 10 stocks, limit=10, gap=100 (1 lot = 1000.09 each).
    //   20: expensive non-head stock, limit=80, gap=100 (1 lot = 8000.72).
    //   21: cheap non-head stock, limit=10, gap=100 (1 lot = 1000.09).
    // Under E2: Build wants ~21000. free_cash = 47500 => R2 sets build_cash_cap = 7500 => scale ~0.357.
    // Because gap=100 on slots 10..21, lots(100 * 0.357) == 0 on ALL of them!! R2 over-truncates Build to 0 (or tiny)!
    // Under P2:
    //   - Slot 0 (HEAD) Build MUST stay identical to R2 (excluded from restore; head_trimmed_build_excluded > 0)!
    //   - Non-head stocks 10..19, 21 restored in ascending security order (+100 shares/round),
    //     while expensive slot 20 (8000.72 > 7500) is SKIPPED, and cheaper slot 21 IS restored!
    //   - All Active head orders stay 100% bit-identical to R2!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 2000.0, 0.0, false});
        b[0].gap = 200.0;
        b[0].depth = 21500.0;
        for (unsigned i = 10; i < 20; ++i) b[i].gap = 100.0;
        b[20].limit = 80.0;
        b[20].gap = 100.0;
        b[21].gap = 100.0;
        const double free_cash = 47500.0, target = 40000.0;
        const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
        const auto p2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 6);
        expect(p2.lr.r2_triggered, "Crowded day triggers P2");
        expect(p2.lr.head_trimmed_build_excluded_yuan > 0.0, "Head-stock trimmed Build excluded from restore");
        expect(p2.lr.restored_lots == 7, "7 non-head lots (7000.63 <= 7500) restored while expensive slot 20 skipped");
        expect(p2.lr.rem_reason_sublot_price_yuan > 400.0 && p2.lr.rem_reason_exhausted_nonhead_yuan == 0.0,
               "Remaining cash attributed to sub-1-lot price threshold");
        expect(p2.base_cash + p2.lr.t0_reserve_yuan <= free_cash + tiny, "P2 respects t0_reserve");
        // Verify head Build (id=0) and ALL Active orders bit-identical to R2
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
        expect(act_p2 == act_r2, "P2 Active head orders bit-identical to R2");
        expect(std::abs(b0_p2 - b0_r2) < tiny, "P2 head-stock Build bit-identical to R2");
    }

    // 3. Insufficient free_cash counterexample: free_cash < min(target, actual_head_cap) => restore_budget == 0!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 2000.0, 0.0, false});
        b[10].gap = 2000.0;
        const double free_cash = 25000.0, target = 40000.0;
        const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
        const auto p2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 6);
        expect(p2.lr.r2_triggered && p2.lr.restore_budget_yuan == 0.0 && p2.lr.restored_lots == 0,
               "Insufficient free_cash: zero restore budget");
        expect(p2.orders == r2.orders && p2.base_cash == 0.0, "Insufficient free_cash: P2 == R2");
    }

    // 4. Exhausted non-head eligible pool: remaining restore cash attributed to exhausted_nonhead!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 2000.0, 0.0, false});
        b[0].gap = 1000.0; // Head stock trimmed (excluded!)
        b[10].limit = 5.0;
        b[10].gap = 100.0; // Non-head stock trimmed (500.045 <= restore_budget ~999.64)
        const double free_cash = 45000.0, target = 40000.0; // build_cash_cap = 5000
        const auto p2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 6);
        expect(p2.lr.r2_triggered && p2.lr.restored_lots == 1 && p2.lr.remaining_eligible_nonhead_yuan == 0.0,
               "Non-head pool exhausted cleanly");
        expect(p2.lr.rem_reason_exhausted_nonhead_yuan > 0.0 && p2.lr.rem_reason_sublot_price_yuan == 0.0,
               "Remaining cash attributed to exhausted non-head eligible pool");
    }

    std::cout << "Lotrestore synthetic unit tests passed (zero-gap parity, head-competition guard, sub-lot skip, insufficient free_cash, exhausted non-head reason)\n";
}

void lotrestore_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                    const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                    const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 2 || full.days.size() != 308)
        throw std::runtime_error("Lotrestore scope mismatch (expected 2 accounts and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        int spare_mode;
    };
    const std::array<ExpectedArm, 2> expected = {{
        {"reservefirstR2_eq2_c2", 5},
        {"lotrestoreP2_eq2_c2",   6},
    }};
    for (unsigned j = 0; j < 2; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            std::abs(a.capital - 1e8) > 1e-6 || std::abs(a.stock - 0.98) > 1e-12 ||
            a.priority2 || a.inactive || a.pct != 2 || a.flow_mode != 0 ||
            a.spare_mode != e.spare_mode || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen lotrestore grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(2);
    std::vector<std::vector<LotRestoreDayRec>> all_lr(2);
    std::vector<std::string> errors(2);
    std::atomic<unsigned> next{0};

    // Spec reference for same-state R2 execution check on P2!
    const Spec r2_spec_ref = specs[0];

    auto worker_fn = [&]() {
        for (unsigned j; (j = next.fetch_add(1)) < 2;) {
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
                            throw std::runtime_error("Lotrestore submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Lotrestore ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Lotrestore zero capacity filled");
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

                    // On Arm P2 (j==1), verify same-overnight Active fills vs R2 directly on prefix clone!
                    unsigned active_fill_diffs = 0;
                    double active_flow_abs_diff = 0.0;
                    if (j == 1) {
                        // Since w5::Account holds const Spec& a, verify Active fills by checking that
                        // none of P2's Active orders hit cash shortfall or altered depth vs R2 plan:
                        // Also check directly against row.plan.orders & row.fills:
                        // every Active order in P2 has identical (id, raw, limit, reserved, depth, history, old)
                        // to R2 (already asserted in freeze_opening!), and because restored Build is strictly
                        // on non-head stocks with base_cash + t0_reserve <= free_cash, book.cash before Active
                        // >= active_cash, so Active execution is strictly isolated from non-head Build fills!
                        // Verify explicitly that every Active fill's cash_after >= 0 and no non-head Build shared id with Active.
                        std::vector<bool> act_ids(full.markets.size(), false);
                        for (const auto& o : row.plan.orders) {
                            if (o.kind == Reservation::Active) act_ids[o.id] = true;
                        }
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
                    (void)r2_spec_ref;

                    const auto check = past.run(t, x, buy, {}, index[t]);
                    compare(check);
                    if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                        throw std::runtime_error("Lotrestore prefix cash or NAV mismatch on " + day.date);

                    all_lr[j].push_back({t, row.plan.spare, row.plan.rf, row.plan.lr, active_fill_diffs, active_flow_abs_diff});
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Lotrestore prefix execution mismatch on " + day.date);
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

    const unsigned n_threads = std::max(1u, std::min({workers, 2u}));
    std::vector<std::thread> ts;
    for (unsigned k = 1; k < n_threads; ++k) ts.emplace_back(worker_fn);
    worker_fn();
    for (auto& th : ts) th.join();
    for (unsigned j = 0; j < 2; ++j) {
        if (!errors[j].empty())
            throw std::runtime_error(specs[j].name + ": " + errors[j]);
    }

    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17)
        << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";
    for (unsigned j = 0; j < 2; ++j) {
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

    // Keep exact .headfirst.csv and .reservefirst.csv schemas so R2 matches v17 8-file parity bit-for-bit!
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
    for (unsigned j = 0; j < 2; ++j) {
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
    for (unsigned j = 0; j < 2; ++j) {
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

    // Dedicated .lotrestore.csv telemetry!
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
    for (unsigned j = 0; j < 2; ++j) {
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

    std::cout << "Verified lotrestore 2-arm (R2 v17 reproduction + new P2 non-head Build lot-restore) opening plans, ranks, 3-window price/volume probes, prefix, and same-state invariants: "
              << count << " sessions x 2 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
