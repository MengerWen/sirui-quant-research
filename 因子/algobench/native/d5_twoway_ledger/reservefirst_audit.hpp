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

struct ReserveFirstDayRec {
    unsigned day_idx{};
    SpareLotTelemetry sp{};
    ReserveFirstTelemetry rf{};
};

void reservefirst_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("reservefirst_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    // 1. Zero-gap counterexample: free_cash large enough that after full Build, buffer >= min(target, head_cap).
    // R2 MUST be bit-for-bit identical to E2!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 2000.0, 0.0, false});
        b[10].gap = 3000.0; // Build wants ~30002.7
        const double free_cash = 100000.0;
        const double target = 50000.0; // head_cap = 2 * 2000 * 10.0009 = 40003.6 < target; after Build free=69997.3 >= 40003.6
        const auto e2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 3);
        const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
        expect(!r2.rf.triggered, "Zero-gap day must not trigger");
        expect(r2.orders == e2.orders && r2.base_cash == e2.base_cash && r2.buffer == e2.buffer &&
               r2.budget == e2.budget && r2.active_cash == e2.active_cash,
               "Zero-gap day R2 bit-identical to E2");
        expect(r2.rf.build_cut_reserved_yuan == 0.0 && r2.rf.crowded_in_target_gap_yuan == 0.0,
               "Zero-gap day has zero build cut and zero crowding gap");
    }

    // 2. Build crowding day (normal): free_cash=60000, target=40000, head_cap=40003.6 => min(target, head_cap)=40000.
    // Build wants 50000 => E2 gives Build 50000, leaves buffer=10000 (<40000)!
    // R2 caps Build to free_cash - 40000 = 20000, releasing ~30000 to head T0 without exceeding target=40000!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 2000.0, 0.0, false});
        b[10].gap = 5000.0;
        b[11].gap = 0.0;
        b[12].gap = -500.0; // Reduce sell: MUST stay identical!
        const double free_cash = 60000.0;
        const double target = 40000.0;
        const auto e2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 3);
        const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
        expect(r2.rf.triggered, "Crowded day must trigger R2");
        expect(r2.base_cash <= 20000.0 + tiny && r2.base_cash < e2.base_cash - 25000.0,
               "R2 scales Build down to free_cash - min(target, head_cap)");
        expect(r2.buffer <= target + tiny && r2.buffer >= target - tiny,
               "R2 restores buffer up to target without exceeding target");
        expect(r2.active_cash > e2.active_cash + 25000.0, "R2 increases Active head reservation");
        expect(r2.base_cash + r2.active_cash <= free_cash + tiny, "R2 within free_cash");
        // Reduce order (id=12) MUST be identical
        expect(r2.orders[0] == e2.orders[0] && r2.orders[0].kind == Reservation::Reduce,
               "R2 preserves Reduce order bit-identically");
    }

    // 3. Insufficient free_cash counterexample: free_cash (25000) < min(target=40000, head_cap=40003.6).
    // build_cash_cap = max(0, 25000 - 40000) = 0 => Build scaled to 0, buffer = 25000 <= free_cash, NO overdraft!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 2000.0, 0.0, false});
        b[10].gap = 2000.0;
        const double free_cash = 25000.0;
        const double target = 40000.0;
        const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
        expect(r2.rf.triggered, "Insufficient free_cash triggers R2");
        expect(r2.rf.build_cash_cap_yuan == 0.0 && r2.base_cash == 0.0, "Insufficient free_cash sets Build to 0");
        expect(std::abs(r2.buffer - free_cash) < tiny && r2.active_cash <= free_cash + tiny,
               "Insufficient free_cash keeps buffer=free_cash with zero overdraft");
        expect(r2.rf.free_cash_below_need_yuan > 14999.0, "free_cash_below_need recorded");
    }

    // 4. Shared depth + old-share guard when trimming Build on a stock that is BOTH Build and Head!
    // Slot 0 is in head: old=1000 shares (10000.9), depth=15000 (1500 shares), gap=+1000 shares (wants Build 1000 shares).
    // Under E2: Build takes 1000 shares of depth (10000), leaving only 500 shares of depth for Active on slot 0!
    // Under R2: Build is scaled down (say to 0), releasing depth so Active on slot 0 can reach 1000 shares (=old),
    //   NEVER exceeding old=1000 (new Build shares never inflate old!), and total Build+Active gross <= depth=15000!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 2000.0, 0.0, false});
        b[0].old = 1000.0;
        b[0].depth = 15000.0;
        b[0].gap = 1000.0; // Build on head slot 0!
        b[10].gap = 3000.0;
        const double free_cash = 25000.0;
        const double target = 35000.0;
        const auto e2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 3);
        const auto r2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false, 5);
        expect(r2.rf.triggered, "Shared-depth test triggers R2");
        expect(r2.rf.shared_build_head_slots >= 1 && r2.rf.head_cap_shared_gain_yuan > 0.0,
               "Shared-depth interaction recorded");
        double slot0_gross = 0.0, slot0_active_raw = 0.0;
        for (const auto& o : r2.orders) {
            if (o.id == 0) {
                slot0_gross += o.raw * o.limit;
                if (o.kind == Reservation::Active) {
                    slot0_active_raw = o.raw;
                    expect(std::abs(o.available_old - 1000.0) < tiny,
                           "Active available_old never inflated by Build");
                }
            }
        }
        expect(slot0_active_raw <= 1000.0 + tiny, "Active raw bounded by opening old shares");
        expect(slot0_gross <= 15000.0 + tiny, "Shared depth never double-consumed across Build + Active");
        (void)e2;
    }

    std::cout << "Reservefirst synthetic unit tests passed (zero-gap parity, Build crowding cap, insufficient free_cash, shared-depth & old-share guard)\n";
}

void reservefirst_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                      const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                      const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 2 || full.days.size() != 308)
        throw std::runtime_error("Reservefirst scope mismatch (expected 2 accounts and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        int spare_mode;
    };
    const std::array<ExpectedArm, 2> expected = {{
        {"headfirstE_eq2_c2",    3},
        {"reservefirstR2_eq2_c2", 5},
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
            throw std::runtime_error("Frozen reservefirst grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(2);
    std::vector<std::vector<ReserveFirstDayRec>> all_rf(2);
    std::vector<std::string> errors(2);
    std::atomic<unsigned> next{0};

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
                            throw std::runtime_error("Reservefirst submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Reservefirst ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Reservefirst zero capacity filled");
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

                    const auto check = past.run(t, x, buy, {}, index[t]);
                    compare(check);
                    if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                        throw std::runtime_error("Reservefirst prefix cash or NAV mismatch on " + day.date);

                    all_rf[j].push_back({t, row.plan.spare, row.plan.rf});
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Reservefirst prefix execution mismatch on " + day.date);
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

    // Keep exact .headfirst.csv schema so E2 matches v16 7-file parity bit-for-bit!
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
        for (const auto& r : all_rf[j]) {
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

    // Dedicated .reservefirst.csv with full same-overnight Build crowding & shared-capacity telemetry!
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
        for (const auto& r : all_rf[j]) {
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

    std::cout << "Verified reservefirst 2-arm (E2 v16 reproduction + new R2 Build-capped) opening plans, ranks, 3-window price/volume probes, prefix, and same-state invariants: "
              << count << " sessions x 2 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
