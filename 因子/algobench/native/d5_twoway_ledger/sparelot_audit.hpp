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

struct SpareDayRec {
    unsigned day_idx{};
    SpareLotTelemetry sp{};
};

void sparelot_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("sparelot_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    // 1. Cap-slack + round-robin priority ordering + affordability skip test:
    // Top 5% = slots 0..4 (head = 0,1; tail = 2,3,4).
    // Slot 0 (head): low cap old=100 -> cap ~1000.09 (strands huge cap_slack from equal head split!)
    // Slot 1 (head): high cap old=5000 -> has room for C!
    // Slot 2 (tail, highest tail D4b rank): limit=10, old=5000 -> room!
    // Slot 3 (tail, mid rank): limit=50 (expensive! 100 shares = 5000.45), old=5000
    // Slot 4 (tail, lowest rank): limit=10 (cheap! 100 shares = 1000.09), old=5000
    {
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 5000.0, 0.0, false});
        b[0].old = 100.0;   // head 0 capped at 100 shares
        b[3].limit = 50.0;  // tail 3 costs 5000.45 per lot
        const double target = 20000.0;
        const double free_cash = 25000.0;

        const auto a = reserve_orders(b, v, 5, true, free_cash, target, 0, nullptr, false, 0);
        const auto pb = reserve_orders(b, v, 5, true, free_cash, target, 0, nullptr, false, 1);
        const auto pc = reserve_orders(b, v, 5, true, free_cash, target, 0, nullptr, false, 2);

        expect(a.spare.total_slack > 5000.0 && a.spare.head_cap_slack > 5000.0, "positive head cap slack");
        expect(pb.spare.added_lots > 0 && pb.active_cash <= pb.budget + tiny, "Arm B adds tail lots within budget");
        expect(pc.spare.added_lots > 0 && pc.active_cash <= pc.budget + tiny, "Arm C adds head lots within budget");
        // B must NEVER alter head slots (0, 1) and must never reduce any slot
        for (size_t k = 0; k < a.orders.size(); ++k) {
            expect(pb.orders[k].raw >= a.orders[k].raw - tiny, "Arm B never reduces original raw");
            expect(pc.orders[k].raw >= a.orders[k].raw - tiny, "Arm C never reduces original raw");
            if (a.orders[k].head) {
                expect(pb.orders[k].raw == a.orders[k].raw && pb.orders[k].reserved == a.orders[k].reserved,
                       "Arm B head orders bit-identical to Arm A");
            } else {
                expect(pc.orders[k].raw == a.orders[k].raw && pc.orders[k].reserved == a.orders[k].reserved,
                       "Arm C tail orders bit-identical to Arm A");
            }
        }
        // Verify rank priority: slot 2 must have >= slot 4 extra lots (same unit price, higher rank!)
        double add2 = pb.orders[2].raw - a.orders[2].raw;
        double add4 = pb.orders[4].raw - a.orders[4].raw;
        expect(add2 >= add4 && add2 - add4 <= 100.0 + tiny, "Arm B round-robin rank ordering (+100 per round)");
        // Verify leftover slack in B cannot afford ANY tail slot's 100-share lot
        for (size_t j = 2; j < 5; ++j) {
            const double u = b[j].limit * (1. + buy_fee);
            const bool can_add = (pb.orders[j].raw + 100. <= b[j].old + tiny) && (100. * u <= pb.spare.remaining_slack + tiny);
            expect(!can_add, "Arm B terminates only when no eligible tail slot can take +100 shares");
        }
    }

    // 2. Zero-slack counterexample: exact multiple of lot_cost with zero cap slack => B == A and C == A!
    {
        const double u = 10.0 * (1. + buy_fee);
        const double target = 5.0 * 1000.0 * u; // exactly 1000 shares per each of 5 slots!
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 5000.0, 0.0, false});
        const auto a = reserve_orders(b, v, 5, true, target * 1.1, target, 0, nullptr, false, 0);
        const auto pb = reserve_orders(b, v, 5, true, target * 1.1, target, 0, nullptr, false, 1);
        const auto pc = reserve_orders(b, v, 5, true, target * 1.1, target, 0, nullptr, false, 2);
        expect(a.spare.total_slack < 1e-6, "zero slack setup");
        expect(pb.spare.added_lots == 0 && pc.spare.added_lots == 0, "zero slack adds zero lots");
        for (size_t k = 0; k < a.orders.size(); ++k) {
            expect(pb.orders[k].raw == a.orders[k].raw && pc.orders[k].raw == a.orders[k].raw,
                   "zero slack keeps all orders unchanged");
        }
    }

    // 3. Sub-one-lot slack counterexample (0 < slack < min lot cost) => B and C add 0 lots!
    {
        const double u = 10.0 * (1. + buy_fee);
        const double target = 5.0 * 1000.0 * u + 50.0 * u; // only 50 shares worth of slack (< 1 lot!)
        std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 5000.0, 0.0, false});
        const auto pb = reserve_orders(b, v, 5, true, target * 1.1, target, 0, nullptr, false, 1);
        const auto pc = reserve_orders(b, v, 5, true, target * 1.1, target, 0, nullptr, false, 2);
        expect(pb.spare.total_slack > 400.0 && pb.spare.added_lots == 0 && pc.spare.added_lots == 0,
               "sub-lot slack adds zero lots");
    }

    std::cout << "Sparelot synthetic unit tests passed (cap/round slack, B tail round-robin, C head control, head/tail non-squeeze, zero-slack & sub-lot counterexamples)\n";
}

void sparelot_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                  const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                  const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 3 || full.days.size() != 308)
        throw std::runtime_error("Sparelot scope mismatch (expected 3 accounts and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        int spare_mode;
    };
    const std::array<ExpectedArm, 3> expected = {{
        {"priority2_5_c3", 0},
        {"spareB_tail_c3", 1},
        {"spareC_head_c3", 2},
    }};
    for (unsigned j = 0; j < 3; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            std::abs(a.capital - 1e8) > 1e-6 || std::abs(a.stock - 0.97) > 1e-12 ||
            !a.priority2 || a.inactive || a.pct != 5 || a.flow_mode != 0 ||
            a.spare_mode != e.spare_mode || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen sparelot grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(3);
    std::vector<std::vector<SpareDayRec>> all_spare(3);
    std::vector<std::string> errors(3);
    std::atomic<unsigned> next{0};

    auto worker_fn = [&]() {
        for (unsigned j; (j = next.fetch_add(1)) < 3;) {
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
                            throw std::runtime_error("Sparelot submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Sparelot ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Sparelot zero capacity filled");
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
                        throw std::runtime_error("Sparelot prefix cash or NAV mismatch on " + day.date);

                    all_spare[j].push_back({t, row.plan.spare});
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Sparelot prefix execution mismatch on " + day.date);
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

    const unsigned n_threads = std::max(1u, std::min({workers, 3u}));
    std::vector<std::thread> ts;
    for (unsigned k = 1; k < n_threads; ++k) ts.emplace_back(worker_fn);
    worker_fn();
    for (auto& th : ts) th.join();
    for (unsigned j = 0; j < 3; ++j) {
        if (!errors[j].empty())
            throw std::runtime_error(specs[j].name + ": " + errors[j]);
    }

    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17)
        << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";
    for (unsigned j = 0; j < 3; ++j) {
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

    std::ofstream spf;
    spf.exceptions(std::ios::badbit | std::ios::failbit);
    spf.open(output.string() + ".spare.csv");
    spf << std::setprecision(17)
        << "date,arm,capital,budget,orig_active_reserved,orig_head_reserved,orig_tail_reserved,"
        << "total_slack,head_cap_slack,head_round_slack,tail_cap_slack,tail_round_slack,"
        << "added_lots,added_slots,new_slots_from_zero,rounds,added_reserved_yuan,remaining_slack,final_active_reserved\n";
    for (unsigned j = 0; j < 3; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_spare[j]) {
            const auto& s = r.sp;
            spf << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << s.budget << ',' << s.orig_active_reserved << ',' << s.orig_head_reserved << ',' << s.orig_tail_reserved << ','
                << s.total_slack << ',' << s.head_cap_slack << ',' << s.head_round_slack << ','
                << s.tail_cap_slack << ',' << s.tail_round_slack << ','
                << s.added_lots << ',' << s.added_slots << ',' << s.new_slots_from_zero << ',' << s.rounds << ','
                << s.added_reserved_yuan << ',' << s.remaining_slack << ',' << s.final_active_reserved << '\n';
        }
    }
    spf.close();

    std::cout << "Verified sparelot 3-arm (A baseline, B tail spare-lot, C head spare-lot) opening plans, ranks, 3-window price/volume probes, prefix, and same-overnight non-squeeze: "
              << count << " sessions x 3 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
