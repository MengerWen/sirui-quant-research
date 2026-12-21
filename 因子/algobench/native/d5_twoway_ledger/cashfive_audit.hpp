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

void cashfive_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("cashfive_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    for (double cash_frac : {0.03, 0.05}) {
        const double cap = 100e6;
        const double target = cap * cash_frac;
        const double free_cash = target * 1.1;
        // Make each stock capacity large enough that budget < 5-stock requested so equal_5 dilutes head vs equal_2,
        // while head_cap (2 stocks) < target so priority2_5 protects head and spills surplus to tail!
        // With limit=10, old=120,000 -> each stock max ~1.2M -> 2 head stocks ~2.4M < 3M (3%) & < 5M (5%),
        // while 5 stocks ~6.0M > 3M & > 5M!
        std::vector<OpeningResources> b(N, {10.0, 2.0e6, 2.0e6, 120000.0, 0.0, false});
        b[10].gap = -200.0;
        b[11].repair = true;
        b[11].gap = -300.0;
        b[12].gap = 200.0;

        const auto base = reserve_orders(b, v, 5, false, free_cash, target, 0, nullptr, true);
        const auto eq2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false);
        const auto eq5 = reserve_orders(b, v, 5, false, free_cash, target, 0, nullptr, false);
        const auto p5 = reserve_orders(b, v, 5, true, free_cash, target, 0, nullptr, false);

        // 1. base_only has zero Active orders and bit-identical non-Active orders
        expect(base.active_cash == 0.0 && base.requested == 0.0 && base.budget == 0.0, "base_only zero active");
        std::vector<Reservation> non_active;
        for (const auto& o : p5.orders) if (o.kind != Reservation::Active) non_active.push_back(o);
        expect(base.orders == non_active, "base_only matches non-active orders");

        // 2. priority2_5 preserves exact equal_2 head orders on identical overnight state
        expect(p5.orders.size() > eq2.orders.size() &&
               std::equal(eq2.orders.begin(), eq2.orders.end(), p5.orders.begin()),
               "priority2_5 preserves equal_2 head orders");

        // 3. equal_5 dilutes head orders compared to equal_2/priority2_5 when 5-slot cap > target
        double head_raw_p5 = 0.0, head_raw_eq5 = 0.0;
        for (const auto& o : p5.orders) if (o.kind == Reservation::Active && o.head) head_raw_p5 += o.raw;
        for (const auto& o : eq5.orders) if (o.kind == Reservation::Active && o.head) head_raw_eq5 += o.raw;
        expect(head_raw_eq5 < head_raw_p5, "equal_5 dilutes head allocation vs priority2_5/equal_2");
    }

    std::cout << "Cashfive synthetic unit tests passed (3%/5% base_only, equal_2, equal_5 head dilution, priority2_5 head reservation)\n";
}

void cashfive_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                  const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                  const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 8 || full.days.size() != 308)
        throw std::runtime_error("Cashfive scope mismatch (expected 8 accounts and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        double stock;
        unsigned pct;
        bool priority2;
        bool inactive;
    };
    const std::array<ExpectedArm, 8> expected = {{
        {"base_only_c3",   0.97, 5, false, true},
        {"equal_2_c3",     0.97, 2, false, false},
        {"equal_5_c3",     0.97, 5, false, false},
        {"priority2_5_c3", 0.97, 5, true,  false},
        {"base_only_c5",   0.95, 5, false, true},
        {"equal_2_c5",     0.95, 2, false, false},
        {"equal_5_c5",     0.95, 5, false, false},
        {"priority2_5_c5", 0.95, 5, true,  false},
    }};

    for (unsigned j = 0; j < 8; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im ||
            a.audit_slots != (!e.inactive) || std::abs(a.capital - 1e8) > 1e-6 ||
            std::abs(a.stock - e.stock) > 1e-12 || a.priority2 != e.priority2 ||
            a.inactive != e.inactive || a.pct != e.pct || a.flow_mode != 0 ||
            a.kind != 0 || a.reverse_pct != 0 || a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen cashfive grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(8);
    std::vector<std::string> errors(8);
    std::atomic<unsigned> next{0};

    auto worker_fn = [&]() {
        for (unsigned j; (j = next.fetch_add(1)) < 8;) {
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

                    if (a.inactive) {
                        if (row.selected_top != 0 || row.pre_filter_top != 0 || row.traded_top != 0 ||
                            !row.slots.empty() || row.entry_buy != 0. || row.exit_sell != 0. ||
                            row.buy_spent != 0. || row.buy_budget != 0. || row.buy_requested != 0. ||
                            row.direct != 0. || row.carry != 0. || row.positive_direct != 0. ||
                            row.negative_direct != 0. || row.buy_carry != 0. || row.sell_carry != 0. ||
                            row.matched_long != 0. || row.remaining_names != 0 ||
                            row.carry_abs != 0. || row.carry_open_abs != 0.) {
                            throw std::runtime_error("Cashfive base_only had nonzero intraday/carry on " + day.date);
                        }
                        for (const auto& o : row.plan.orders) {
                            if (o.kind == Reservation::Active || o.kind == Reservation::Repair)
                                throw std::runtime_error("Cashfive base_only emitted Active/Repair order");
                        }
                    }

                    // 3-window price poison + capacity poison + prefix replay parity
                    auto compare = [&](const Row& trial) {
                        if (trial.plan != row.plan)
                            throw std::runtime_error("Cashfive submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Cashfive ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Cashfive zero capacity filled");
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
                        throw std::runtime_error("Cashfive prefix cash or NAV mismatch on " + day.date);

                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Cashfive prefix execution mismatch on " + day.date);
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

    const unsigned n_threads = std::max(1u, std::min({workers, 8u, 8u}));
    std::vector<std::thread> ts;
    for (unsigned k = 1; k < n_threads; ++k) ts.emplace_back(worker_fn);
    worker_fn();
    for (auto& th : ts) th.join();
    for (unsigned j = 0; j < 8; ++j) {
        if (!errors[j].empty())
            throw std::runtime_error(specs[j].name + ": " + errors[j]);
    }

    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17)
        << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";
    for (unsigned j = 0; j < 8; ++j) {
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

    std::cout << "Verified cashfive 3%/5% (base_only, equal_2, equal_5, priority2_5) opening plans, ranks, 3-window price/volume probes, prefix, and head reservation: "
              << count << " sessions x 8 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
