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

void headcash_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("headcash_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    // 1. 2% cash (buffer < head_cap) vs 3% cash (buffer >= head_cap) on same overnight state:
    // Head slots 0,1: slot 0 capped at 100 shares (1000.09), slot 1 has 5000 shares (50004.5). head_cap = 51004.59.
    // Tail slots 2,3,4: limit=10, 5000 shares each.
    // 2% target=30000 (< head_cap): E2 is buffer-constrained (buffer_lt_head_cap=true), F2 copies E2 head bit-for-bit,
    //   F2 leaves tail at 0 (no spare cash beyond head_budget);
    // 3% target=70000 (> head_cap): E3 saturates head_cap (buffer_lt_head_cap=false), F3 copies E3 head bit-for-bit
    //   and allocates residual (~18995.41) to tail!
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 5000.0, 0.0, false});
        b[0].old = 100.0;

        const double target2 = 30000.0;
        const double free2   = 35000.0;
        const auto q2 = reserve_orders(b, v, 2, false, free2, target2, 0, nullptr, false, 0);
        const auto e2 = reserve_orders(b, v, 2, false, free2, target2, 0, nullptr, false, 3);
        const auto f2 = reserve_orders(b, v, 5, true,  free2, target2, 0, nullptr, false, 4);

        expect(e2.spare.buffer_lt_head_cap, "2% cash tier buffer < head_cap flag");
        expect(e2.spare.final_head_reserved < e2.spare.head_cap_yuan - 10000.0, "2% E2 head constrained by buffer");
        expect(e2.spare.final_head_reserved > q2.active_cash + 10000.0, "2% E2 still recovers slot 0 cap slack into slot 1");
        expect(std::equal(e2.orders.begin(), e2.orders.end(), f2.orders.begin()),
               "2% F2 head orders bit-identical to E2");
        expect(f2.spare.final_tail_reserved == 0.0, "2% F2 gets zero tail when buffer < head_cap and unit=1000.09");

        const double target3 = 70000.0;
        const double free3   = 80000.0;
        const auto e3 = reserve_orders(b, v, 2, false, free3, target3, 0, nullptr, false, 3);
        const auto f3 = reserve_orders(b, v, 5, true,  free3, target3, 0, nullptr, false, 4);

        expect(!e3.spare.buffer_lt_head_cap, "3% cash tier buffer >= head_cap flag");
        expect(std::abs(e3.spare.final_head_reserved - e3.spare.head_cap_yuan) < tiny,
               "3% E3 fully saturates head_cap");
        expect(e3.spare.final_head_reserved > e2.spare.final_head_reserved + 15000.0,
               "3% E3 reserves more head than 2% E2 when 2% is buffer-constrained");
        expect(std::equal(e3.orders.begin(), e3.orders.end(), f3.orders.begin()),
               "3% F3 head orders bit-identical to E3");
        expect(f3.spare.final_tail_reserved > 15000.0, "3% F3 deploys surplus above head_cap to tail");
    }

    // 2. 2% zero-slack and sub-1-lot counterexamples
    {
        const double u = 10.0 * (1. + buy_fee);
        const double target = 2.0 * 500.0 * u; // exact zero slack
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 5000.0, 0.0, false});
        const auto e2 = reserve_orders(b, v, 2, false, target * 1.1, target, 0, nullptr, false, 3);
        const auto f2 = reserve_orders(b, v, 5, true,  target * 1.1, target, 0, nullptr, false, 4);
        expect(e2.spare.head_added_lots == 0 && f2.spare.head_added_lots == 0 && f2.spare.final_tail_reserved == 0.0,
               "2% zero-slack counterexample");

        const double target_sub = target + 40.0 * u;
        const auto e2s = reserve_orders(b, v, 2, false, target_sub * 1.1, target_sub, 0, nullptr, false, 3);
        const auto f2s = reserve_orders(b, v, 5, true,  target_sub * 1.1, target_sub, 0, nullptr, false, 4);
        expect(e2s.spare.head_added_lots == 0 && f2s.spare.final_tail_reserved == 0.0,
               "2% sub-1-lot counterexample");
    }

    std::cout << "Headcash synthetic unit tests passed (2% buffer<head_cap vs 3% saturated head, F2==E2/F3==E3 bit-parity, 2% zero-slack & sub-lot counterexamples)\n";
}

void headcash_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                  const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                  const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 4 || full.days.size() != 308)
        throw std::runtime_error("Headcash scope mismatch (expected 4 accounts and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        double stock;
        unsigned pct;
        bool priority2;
        int spare_mode;
    };
    const std::array<ExpectedArm, 4> expected = {{
        {"headfirstE_eq2_c2", 0.98, 2, false, 3},
        {"headfirstF_p5_c2",  0.98, 5, true,  4},
        {"headfirstE_eq2_c3", 0.97, 2, false, 3},
        {"headfirstF_p5_c3",  0.97, 5, true,  4},
    }};
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            std::abs(a.capital - 1e8) > 1e-6 || std::abs(a.stock - e.stock) > 1e-12 ||
            a.priority2 != e.priority2 || a.inactive || a.pct != e.pct || a.flow_mode != 0 ||
            a.spare_mode != e.spare_mode || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen headcash grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(4);
    std::vector<std::vector<SpareDayRec>> all_hf(4);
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
                            throw std::runtime_error("Headcash submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Headcash ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Headcash zero capacity filled");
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
                        throw std::runtime_error("Headcash prefix cash or NAV mismatch on " + day.date);

                    all_hf[j].push_back({t, row.plan.spare});
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Headcash prefix execution mismatch on " + day.date);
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
        for (const auto& r : all_hf[j]) {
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

    std::cout << "Verified headcash 4-arm (E2/F2 new 2% cash + E3/F3 3% v15 reproduction) opening plans, ranks, 3-window price/volume probes, prefix, F2==E2 & F3==E3 head parity: "
              << count << " sessions x 4 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
