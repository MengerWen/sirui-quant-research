#pragma once
#include <array>
#include <cmath>
#include <iomanip>
#include <string>
#include <vector>

namespace d5 {

void cashbridge_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("cashbridge_test failed: ") + msg);
    };

    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    std::vector<OpeningResources> b(N, {10.0, 1.e6, 1.e6, 1000.0, 0.0, false});
    b[0].gap = -100.0;                 // Reduce
    b[1].repair = true; b[1].gap = -500.0; // Repair
    b[2].gap = 200.0;                  // Build
    b[3].gap = 300.0;                  // Build

    const auto on = reserve_orders(b, v, 5, true, 50000.0, 30000.0, 0, nullptr, false);
    const auto off = reserve_orders(b, v, 5, false, 50000.0, 30000.0, 0, nullptr, true);

    // 1. Inactive control must have ZERO Active orders, ZERO requested/budget/active_cash.
    expect(off.requested == 0.0 && off.budget == 0.0 && off.active_cash == 0.0, "inactive zero active");
    for (const auto& o : off.orders) {
        expect(o.kind != Reservation::Active, "inactive no Active reservation");
    }

    // 2. Non-Active orders (Repair, Reduce, Build), base_cash, and buffer MUST be bit-for-bit identical!
    std::vector<Reservation> on_non_active;
    for (const auto& o : on.orders) {
        if (o.kind != Reservation::Active) on_non_active.push_back(o);
    }
    expect(off.orders == on_non_active, "inactive Repair/Reduce/Build exact match with Active ON");
    expect(std::abs(off.base_cash - on.base_cash) < 1e-12, "inactive base_cash exact match");
    expect(std::abs(off.buffer - on.buffer) < 1e-12, "inactive buffer exact match");
    expect(on.orders.size() > off.orders.size() && on.active_cash > 0.0, "active ON placed active orders");

    // 3. Zero free cash => zero base_cash and zero active_cash.
    const auto empty_off = reserve_orders(b, v, 5, false, 0.0, 30000.0, 0, nullptr, true);
    expect(empty_off.base_cash == 0.0 && empty_off.active_cash == 0.0 && empty_off.buffer == 0.0,
           "inactive zero free cash");

    std::cout << "Cashbridge inactive control unit tests passed (zero Active orders, exact Repair/Reduce/Build parity, zero free-cash guard)\n";
}

void cashbridge_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                    const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                    const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 4 || full.days.size() != 308)
        throw std::runtime_error("Cashbridge scope");
    apply_membership(full);

    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17)
        << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";

    struct ExpectedSpec {
        std::string name;
        double stock;
        bool priority2;
        bool inactive;
    };
    const std::array<ExpectedSpec, 4> expected{{
        {"priority2_5_c2", 0.98, true, false},
        {"base_only_c2",   0.98, false, true},
        {"priority2_5_c3", 0.97, true, false},
        {"base_only_c3",   0.97, false, true},
    }};

    for (unsigned j = 0; j < specs.size(); ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel || !a.d5 || !a.sz_only || !a.pre_pool || !a.im ||
            a.audit_slots != (!e.inactive) || a.capital != 1e8 || std::abs(a.stock - e.stock) > 1e-12 ||
            a.priority2 != e.priority2 || a.inactive != e.inactive || a.pct != 5 || a.flow_mode != 0 ||
            a.kind || a.reverse_pct || a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen cashbridge accounts mismatch");

        Panel prefix;
        prefix.markets = full.markets;
        prefix.sz = full.sz;
        auto history = read_capacity_warmup(work, full.sz, full.days.front().date);
        w5::Account continuous(full, a, impact), past(prefix, a, impact);

        for (unsigned t = 0; t < count; ++t) {
            const auto& day = full.days[t];
            const auto& x = inputs[t];
            const auto buy = t ? ranks(full, x, t, a, true) : Venues{};
            auto row = continuous.run(t, x, buy, {}, index[t]);
            append_prefix(full, prefix, t, history);
            auto& current = prefix.days.back();

            // Strict zero intraday Active / carryover invariants on inactive base-only controls
            if (a.inactive) {
                if (row.selected_top != 0 || row.pre_filter_top != 0 || row.traded_top != 0 ||
                    !row.slots.empty() || row.entry_buy != 0. || row.exit_sell != 0. ||
                    row.buy_spent != 0. || row.buy_budget != 0. || row.buy_requested != 0. ||
                    row.direct != 0. || row.carry != 0. || row.positive_direct != 0. ||
                    row.negative_direct != 0. || row.buy_carry != 0. || row.sell_carry != 0. ||
                    row.matched_long != 0. || row.remaining_names != 0 ||
                    row.carry_abs != 0. || row.carry_open_abs != 0.) {
                    throw std::runtime_error("Cashbridge inactive control had nonzero intraday/carry activity on " + day.date);
                }
                for (const auto& o : row.plan.orders) {
                    if (o.kind == Reservation::Active || o.kind == Reservation::Repair)
                        throw std::runtime_error("Cashbridge inactive control emitted Active/Repair order");
                }
            }

            // Prefix replay + future quote & volume perturbation probes on EVERY account-day
            auto compare = [&](const Row& trial) {
                if (trial.plan != row.plan)
                    throw std::runtime_error("Cashbridge submission or priority depends on execution");
            };
            for (bool price : {true, false}) {
                auto clone = past;
                for (unsigned i : day.observed) {
                    auto& s = current.rows[i];
                    if (price) {
                        s[quote_start] = s[limit_down];
                        s[quote_start + 1] = s[limit_up];
                    } else {
                        current.support[i][0] = 0.;
                    }
                }
                const auto test = t ? ranks(prefix, x, t, a, true) : Venues{};
                if (test != buy) throw std::runtime_error("Cashbridge ranks changed under poison");
                const auto poisoned = clone.run(t, x, test, {}, index[t]);
                compare(poisoned);
                if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                    throw std::runtime_error("Cashbridge zero capacity filled");
                for (unsigned i : day.observed) {
                    current.rows[i][quote_start] = day.rows[i][quote_start];
                    current.rows[i][quote_start + 1] = day.rows[i][quote_start + 1];
                    current.support[i][0] = day.support[i][0];
                }
            }
            const auto check = past.run(t, x, buy, {}, index[t]);
            compare(check);
            if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                throw std::runtime_error("Cashbridge prefix cash or NAV");

            for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                const auto& o = row.plan.orders[k];
                const auto& f = row.fills.at(k);
                const auto& vf = check.fills.at(k);
                if (f.q != vf.q || f.flow != vf.flow)
                    throw std::runtime_error("Cashbridge prefix execution");
                log << day.date << ',' << a.name << ',' << a.capital << ',' << o.kind << ',' << o.id << ','
                    << o.head << ',' << o.raw << ',' << o.limit << ',' << o.reserved << ',' << o.available_old << ','
                    << o.history << ',' << o.depth << ',' << o.allocation << ','
                    << (f.q > 0 ? f.q * day.rows[o.id][factor] : 0.) << ',' << f.flow << '\n';
            }
            row.plan = FrozenPlan{};
            row.fills.clear();
            rows[j].push_back(std::move(row));
        }
    }
    log.close();
    std::cout << "Verified cashbridge 2%/3% ON vs OFF opening plans, ranks, price/volume probes, prefix and zero-intraday controls: "
              << count << " sessions x 4 accounts\n";
}

} // namespace d5
