#pragma once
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

void offscale_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("offscale_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    // Verify exact v8 inactive B2 (98% base / 2% cash) semantics across all 4 frozen scale factors (0.2x, 0.3x, 0.5x, 1.0x)
    const std::array<double, 4> scales = {0.2, 0.3, 0.5, 1.0};
    for (double sc : scales) {
        const double nav = 1000000.0 * sc;
        const double t2 = 0.02 * nav;
        std::vector<OpeningResources> b(N, {10.0 * sc, 1.e7, 1.e7, 1000.0, 0.0, false, 10.0 * sc});
        b[0].gap = -100.0;                 // Reduce
        b[1].repair = true; b[1].gap = -500.0; // Repair
        b[2].gap = 200.0;                  // Build
        b[3].gap = 300.0;                  // Build

        const double fc = 50000.0 * sc;
        const auto on = reserve_orders(b, v, 5, true, fc, t2, 0, nullptr, false);
        const auto off = reserve_orders(b, v, 5, false, fc, t2, 0, nullptr, true);

        expect(off.requested == 0.0 && off.budget == 0.0 && off.active_cash == 0.0, "offscale B2 zero active");
        for (const auto& o : off.orders) {
            expect(o.kind != Reservation::Active, "offscale B2 no Active order");
        }
        std::vector<Reservation> on_non_active;
        for (const auto& o : on.orders) {
            if (o.kind != Reservation::Active) on_non_active.push_back(o);
        }
        expect(off.orders == on_non_active, "offscale B2 Repair/Reduce/Build bit-identical to Active ON");
        expect(std::abs(off.base_cash - on.base_cash) < 1e-10, "offscale B2 base_cash match");
        expect(std::abs(off.buffer - on.buffer) < 1e-10, "offscale B2 buffer match");

        const auto empty_off = reserve_orders(b, v, 5, false, 0.0, t2, 0, nullptr, true);
        expect(empty_off.base_cash == 0.0 && empty_off.active_cash == 0.0 && empty_off.buffer == 0.0,
               "offscale B2 zero free cash");
    }

    std::cout << "Offscale B2 (20M/30M/50M/100M) inactive control synthetic unit tests passed (zero Active, exact non-Active parity, zero free-cash guard)\n";
}

void offscale_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                  const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                  const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    // Strictly simulate ONLY the 3 missing B2 scales (20M/30M/50M); 100M B2 is reused read-only from v8 cashbridge!
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 3 || full.days.size() != 308)
        throw std::runtime_error("Offscale scope mismatch (expected 3 missing B2 accounts [20M/30M/50M] and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        double capital;
    };
    const std::array<ExpectedArm, 3> expected = {{
        {"base_only_c2_20m", 2.0e7},
        {"base_only_c2_30m", 3.0e7},
        {"base_only_c2_50m", 5.0e7},
    }};
    for (unsigned j = 0; j < 3; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || a.audit_slots ||
            std::abs(a.capital - e.capital) > 1e-6 || std::abs(a.stock - 0.98) > 1e-12 ||
            a.priority2 || !a.inactive || a.pct != 5 || a.flow_mode != 0 ||
            a.spare_mode != 0 || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen offscale B2 grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(3);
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

                    // Strict zero Active / zero T0 / zero carry / zero Repair invariants (identical to v8 cashbridge!)
                    if (row.selected_top != 0 || row.pre_filter_top != 0 || row.traded_top != 0 ||
                        !row.slots.empty() || row.entry_buy != 0. || row.exit_sell != 0. ||
                        row.buy_spent != 0. || row.buy_budget != 0. || row.buy_requested != 0. ||
                        row.direct != 0. || row.carry != 0. || row.positive_direct != 0. ||
                        row.negative_direct != 0. || row.buy_carry != 0. || row.sell_carry != 0. ||
                        row.matched_long != 0. || row.remaining_names != 0 ||
                        row.carry_abs != 0. || row.carry_open_abs != 0.) {
                        throw std::runtime_error("Offscale B2 control had nonzero intraday/carry activity on " + day.date);
                    }
                    for (const auto& o : row.plan.orders) {
                        if (o.kind == Reservation::Active || o.kind == Reservation::Repair)
                            throw std::runtime_error("Offscale B2 control emitted Active or Repair order on " + day.date);
                    }

                    // 3-window future quote & volume perturbation probes + causal prefix replay
                    auto compare = [&](const Row& trial) {
                        if (trial.plan != row.plan)
                            throw std::runtime_error("Offscale B2 submission depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Offscale B2 ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Offscale B2 zero capacity filled");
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
                        throw std::runtime_error("Offscale B2 prefix cash or NAV mismatch on " + day.date);

                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Offscale B2 prefix execution mismatch on " + day.date);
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

    std::cout << "Verified offscale 3-arm missing B2 (20M/30M/50M) opening plans, 3-window price/volume probes, prefix, and zero-Active invariants: "
              << count << " sessions x 3 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
