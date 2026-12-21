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

void replacebase_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("replacebase_test failed: ") + msg);
    };

    const unsigned N = 100; // head = 2 (slots 0,1), tail = 3 (slots 2,3,4)
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    // Verify original prefund priority2_5_c2 (A2: 98% base, 2% target cash, spare_mode==0) across all 4 scale factors:
    // 1. Same-overnight head orders MUST be bit-identical to standalone equal_2_c2 (priority2 head protection).
    // 2. Active reservation MUST stay strictly <= min(2% NAV, free_cash - base_cash) and NEVER use new-arm slack/3% cap.
    const std::array<double, 4> scales = {0.2, 0.3, 0.5, 1.0};
    for (double sc : scales) {
        const double nav = 1000000.0 * sc;
        const double t2 = 0.02 * nav;
        std::vector<OpeningResources> b(N, {10.0 * sc, 1.e7, 1.e7, 5000.0, 0.0, false, 10.0 * sc});
        b[0].old = 500.0; // head_cap = 2 * 500 * 10*sc * (1+fee) = 10000.9*sc < t2 (20000*sc) -> positive tail budget
        b[1].old = 500.0;
        b[2].gap = 200.0; // Build on tail stock

        const double fc = 100000.0 * sc;
        const auto eq2 = reserve_orders(b, v, 2, false, fc, t2, 0, nullptr, false, 0);
        const auto a2 = reserve_orders(b, v, 5, true, fc, t2, 0, nullptr, false, 0);

        expect(a2.orders.size() == eq2.orders.size() + 3, "A2 emits exactly 3 tail orders after eq2 prefix");
        expect(std::equal(eq2.orders.begin(), eq2.orders.end(), a2.orders.begin()),
               "A2 non-Active & top-2% head orders bit-identical to equal_2_c2");
        expect(a2.buffer <= t2 + tiny && a2.budget <= t2 + tiny && a2.active_cash <= t2 + tiny,
               "A2 strictly capped at 2% cash target (no 3% expansion or spare_mode redistribution)");
        expect(a2.spare.added_lots == 0 && a2.hl.h_added_lots == 0 && !a2.rt.tail_extra_pos,
               "A2 uses pure original prefund priority2 path (spare_mode==0)");
    }

    std::cout << "Replacebase A2 (priority2_5_c2) original prefund synthetic unit tests passed across all 4 frozen scale factors\n";
}

void replacebase_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                     const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                     const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    // Strictly simulate ONLY the 3 truly missing accounts: A2 (priority2_5_c2) at 20M/30M/50M!
    // All other 17 accounts (100M A2/A3/B3/B2, 20M/30M/50M A3/B3/B2, and all 4 W2) are reused read-only with SHA verification!
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 3 || full.days.size() != 308)
        throw std::runtime_error("Replacebase scope mismatch (expected 3 missing A2 accounts [20M/30M/50M] and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        double capital;
    };
    const std::array<ExpectedArm, 3> expected = {{
        {"priority2_5_c2_20m", 2.0e7},
        {"priority2_5_c2_30m", 3.0e7},
        {"priority2_5_c2_50m", 5.0e7},
    }};
    for (unsigned j = 0; j < 3; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            std::abs(a.capital - e.capital) > 1e-6 || std::abs(a.stock - 0.98) > 1e-12 ||
            !a.priority2 || a.inactive || a.pct != 5 || a.flow_mode != 0 ||
            a.spare_mode != 0 || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen replacebase A2 grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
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

                    // 3-window future quote & volume perturbation probes + causal prefix replay
                    auto compare = [&](const Row& trial) {
                        if (trial.plan != row.plan)
                            throw std::runtime_error("Replacebase A2 submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Replacebase A2 ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Replacebase A2 zero capacity filled");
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
                        throw std::runtime_error("Replacebase A2 prefix cash or NAV mismatch on " + day.date);

                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Replacebase A2 prefix execution mismatch on " + day.date);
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

    std::cout << "Verified replacebase 3-arm missing A2 (priority2_5_c2 20M/30M/50M) opening plans, 3-window price/volume probes, prefix, and original prefund head-protection invariants: "
              << count << " sessions x 3 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
