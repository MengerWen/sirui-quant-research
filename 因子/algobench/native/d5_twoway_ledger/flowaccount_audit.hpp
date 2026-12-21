#pragma once
#include <cmath>
#include <cstdint>
#include <iomanip>
#include <limits>
#include <string>
#include <vector>

namespace d5 {

// Binary format written on wangly by dev_window_flowaccount_groups.py:
//   magic "FLWG0001" (8B), uint32 ndays, uint32 nsz, then for each day:
//   char[10] date, uint8[nsz] packed = (reason << 4) | quintile (quintile in 0..5, reason in 0..4).
void load_flow_groups(const Panel& p, std::vector<Input>& inputs, const Paths& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) throw std::runtime_error("Missing flowgroups binary file");
    char magic[8];
    read_exact(f, magic);
    if (std::string_view(magic, 8) != "FLWG0001") throw std::runtime_error("Invalid flowgroups magic");
    uint32_t nd = 0, nsz = 0;
    read_exact(f, nd);
    read_exact(f, nsz);
    if (nd != p.days.size() || nsz != p.sz) throw std::runtime_error("Flowgroups shape mismatch");
    for (uint32_t t = 0; t < nd; ++t) {
        char d[10];
        read_exact(f, d);
        if (std::string_view(d, 10) != p.days[t].date) throw std::runtime_error("Flowgroups date mismatch");
        auto& fg = inputs[t].flow_groups;
        fg.resize(nsz);
        f.read(reinterpret_cast<char*>(fg.data()), nsz);
        if (!f) throw std::runtime_error("Flowgroups truncated payload");
        for (unsigned char b : fg) {
            const unsigned q = b & 0x0Fu;
            const unsigned reason = (b >> 4) & 0x0Fu;
            if (q > 5u || reason > 4u) throw std::runtime_error("Invalid flowgroups packed byte");
        }
    }
    if (f.peek() != std::char_traits<char>::eof()) throw std::runtime_error("Trailing bytes in flowgroups file");
}

void flowaccount_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("flowaccount_test failed: ") + msg);
    };

    // 100-stock synthetic pool => head = 2 (ids 0,1), tail = 3 (ids 2,3,4) when pct=5.
    // Let's use 200 stocks => head = 4 (ids 0..3), tail = 6 (ids 4..9):
    //   id 4: Q1, orig_raw >= 200 (price 11.37 -> adversarial float rounding!)
    //   id 5: Q5, orig_raw == 100 (exactly 1 lot -> Arm D MUST NOT move it!)
    //   id 6: Q1, orig_raw == 0   (old == 0 -> Arm D MUST NOT move its orig_alloc!)
    //   id 7: Q3, large room      (receives transfer in B and D)
    //   id 8: Q2                  (untouched in all arms)
    //   id 9: unmapped (q=0, missing ordersize) -> untouched in all arms!
    const unsigned N = 200;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    std::vector<OpeningResources> res(N, {10.0, 1.e7, 1.e7, 5000.0, 0.0, false});
    // Head stocks 0..3: old=200 shares each @ limit=10 => head_cap ~ 8000.72
    for (unsigned i = 0; i < 4; ++i) res[i].old = 200.0;
    // Tail stocks:
    // Give budget = 68000.72 => tail budget = 60000 => orig_alloc = 10000 each across 6 tail slots!
    res[4].limit = 11.37; res[4].old = 2000.0; // unit=11.3710233, orig_raw = lots(10000/11.3710233) = 800 >= 200
    res[5].limit = 80.0;  res[5].old = 500.0;  // unit=80.0072, orig_raw = lots(10000/80.0072) = 100 == 1 lot!
    res[6].limit = 10.0;  res[6].old = 0.0;    // potential = 0 => orig_raw = 0!
    res[7].limit = 10.0;  res[7].old = 10000.0;
    res[8].limit = 10.0;  res[8].old = 5000.0;
    res[9].limit = 10.0;  res[9].old = 5000.0;

    std::vector<unsigned char> fg(N, static_cast<unsigned char>(1u << 4));
    for (unsigned i = 0; i < 4; ++i) fg[i] = static_cast<unsigned char>(2u << 4);
    fg[4] = 1u; // Q1
    fg[5] = 5u; // Q5
    fg[6] = 1u; // Q1
    fg[7] = 3u; // Q3
    fg[8] = 2u; // Q2
    fg[9] = static_cast<unsigned char>(3u << 4); // unmapped missing ordersize

    const double head_cap_exact = 4.0 * 200.0 * 10.0 * (1.0 + buy_fee);
    const double total_budget = head_cap_exact + 60000.0;
    const auto p_base = reserve_orders(res, v, 5, true, total_budget, total_budget);
    const auto p_a = reserve_orders(res, v, 5, true, total_budget, total_budget, 0, &fg);
    const auto p_b = reserve_orders(res, v, 5, true, total_budget, total_budget, 1, &fg);
    const auto p_c = reserve_orders(res, v, 5, true, total_budget, total_budget, 2, &fg);
    const auto p_d = reserve_orders(res, v, 5, true, total_budget, total_budget, 3, &fg);

    // 1. Arm A orders must match original prefund baseline bit-for-bit!
    expect(p_a.orders == p_base.orders, "Arm A == baseline orders");
    expect(std::abs(p_a.orders[4].allocation - 10000.0) < 1e-6, "orig tail alloc == 10000");
    expect(p_a.orders[4].raw == 800.0 && p_a.orders[5].raw == 100.0 && p_a.orders[6].raw == 0.0,
           "orig_raw setup (800, 100, 0)");

    // 2. Head orders (0..3) MUST be bit-for-bit identical across A, B, C, D!
    for (unsigned j = 0; j < 4; ++j) {
        expect(p_b.orders[j] == p_a.orders[j], "Arm B head identical");
        expect(p_c.orders[j] == p_a.orders[j], "Arm C head identical");
        expect(p_d.orders[j] == p_a.orders[j], "Arm D head identical");
    }

    // 3. Arm B: Q1/Q5 (ids 4,5,6) -> 0, Q3 (id 7) -> 10000 + 30000 = 40000, Q2 (id 8) & unmapped (id 9) -> 10000
    expect(p_b.orders[4].allocation == 0.0 && p_b.orders[4].raw == 0.0, "Arm B id 4 zeroed");
    expect(p_b.orders[5].allocation == 0.0 && p_b.orders[5].raw == 0.0, "Arm B id 5 zeroed");
    expect(p_b.orders[6].allocation == 0.0 && p_b.orders[6].raw == 0.0, "Arm B id 6 zeroed");
    expect(std::abs(p_b.orders[7].allocation - 40000.0) < 1e-6, "Arm B Q3 received 30000");
    expect(std::abs(p_b.orders[8].allocation - 10000.0) < 1e-6, "Arm B Q2 untouched");
    expect(std::abs(p_b.orders[9].allocation - 10000.0) < 1e-6, "Arm B unmapped untouched");
    expect(std::abs(p_b.flow.target_transfer_yuan - 30000.0) < 1e-6, "Arm B transfer telemetry");

    // 4. Arm C: Q1/Q5 -> 0, Q3 stays 10000, cash_released == 30000
    expect(p_c.orders[4].allocation == 0.0 && p_c.orders[5].allocation == 0.0 && p_c.orders[6].allocation == 0.0,
           "Arm C Q1/5 zeroed");
    expect(std::abs(p_c.orders[7].allocation - 10000.0) < 1e-6, "Arm C Q3 unchanged");
    expect(std::abs(p_c.flow.cash_released_yuan - 30000.0) < 1e-6, "Arm C cash released == 30000");

    // 5. Arm D: id 4 (orig_raw=800) keeps 1 lot safely (raw==100!), id 5 (orig_raw=100) untouched (alloc==10000, raw==100),
    //           id 6 (orig_raw=0) untouched (alloc==10000, raw==0), Q3 gets ONLY remainder from id 4!
    const double expected_keep_4 = 100.0 * 11.37 * (1.0 + buy_fee);
    expect(p_d.orders[4].raw == 100.0, "Arm D id 4 protected exactly 100 shares (not swallowed)");
    expect(std::abs(p_d.orders[4].allocation - expected_keep_4) < 1e-8, "Arm D id 4 kept 1-lot fee-inclusive alloc");
    expect(std::abs(p_d.orders[5].allocation - 10000.0) < 1e-6 && p_d.orders[5].raw == 100.0,
           "Arm D id 5 (orig 1 lot) untouched");
    expect(std::abs(p_d.orders[6].allocation - 10000.0) < 1e-6 && p_d.orders[6].raw == 0.0,
           "Arm D id 6 (orig 0 shares) untouched");
    expect(std::abs(p_d.orders[7].allocation - (10000.0 + (10000.0 - expected_keep_4))) < 1e-6,
           "Arm D Q3 received exact remainder from id 4 only");
    expect(std::abs(p_d.orders[8].allocation - 10000.0) < 1e-6 && std::abs(p_d.orders[9].allocation - 10000.0) < 1e-6,
           "Arm D Q2 and unmapped untouched");
    expect(p_d.flow.q15_protected_1lot == 2u, "Arm D protected count == 2 (ids 4 and 5)");

    // 6. Adversarial IEEE-754 price sweep for Arm D 1-lot rounding guard
    for (double px : {0.3, 1.07, 3.14, 7.11, 11.37, 13.29, 19.99, 33.33, 47.77, 99.99}) {
        auto r2 = res;
        r2[4].limit = px;
        r2[4].old = 5000.0;
        const auto pd2 = reserve_orders(r2, v, 5, true, total_budget, total_budget, 3, &fg);
        if (pd2.orders[4].raw != 100.0) {
            throw std::runtime_error("Arm D adversarial price rounding failed");
        }
    }

    // 7. Empty Q3 -> ALL of B, C, D must be exact NO-OP (identical to A)!
    auto fg_no_q3 = fg;
    fg_no_q3[7] = 4u; // Q4 instead of Q3
    const auto pa_no3 = reserve_orders(res, v, 5, true, total_budget, total_budget, 0, &fg_no_q3);
    const auto pb_no3 = reserve_orders(res, v, 5, true, total_budget, total_budget, 1, &fg_no_q3);
    const auto pc_no3 = reserve_orders(res, v, 5, true, total_budget, total_budget, 2, &fg_no_q3);
    const auto pd_no3 = reserve_orders(res, v, 5, true, total_budget, total_budget, 3, &fg_no_q3);
    expect(!pa_no3.flow.active_day, "no Q3 => inactive");
    expect(pb_no3.orders == pa_no3.orders && pc_no3.orders == pa_no3.orders && pd_no3.orders == pa_no3.orders,
           "no Q3 => B/C/D exact NO-OP");

    // 8. Empty Q1/Q5 -> ALL of B, C, D must be exact NO-OP!
    auto fg_no_q15 = fg;
    fg_no_q15[4] = 2u; fg_no_q15[5] = 4u; fg_no_q15[6] = 2u;
    const auto pa_no15 = reserve_orders(res, v, 5, true, total_budget, total_budget, 0, &fg_no_q15);
    const auto pb_no15 = reserve_orders(res, v, 5, true, total_budget, total_budget, 1, &fg_no_q15);
    const auto pc_no15 = reserve_orders(res, v, 5, true, total_budget, total_budget, 2, &fg_no_q15);
    const auto pd_no15 = reserve_orders(res, v, 5, true, total_budget, total_budget, 3, &fg_no_q15);
    expect(!pa_no15.flow.active_day, "no Q1/Q5 => inactive");
    expect(pb_no15.orders == pa_no15.orders && pc_no15.orders == pa_no15.orders && pd_no15.orders == pa_no15.orders,
           "no Q1/Q5 => B/C/D exact NO-OP");

    std::cout << "Flowaccount A/B/C/D synthetic unit tests passed (baseline parity, head invariance, B transfer, C cash drop, D 1-lot rounding guard, empty-group no-op, unmapped guard)\n";
}

void flowaccount_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                     const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                     const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 4 || full.days.size() != 308)
        throw std::runtime_error("Flowaccount scope");
    apply_membership(full);

    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17)
        << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";

    std::ofstream fa;
    fa.exceptions(std::ios::badbit | std::ios::failbit);
    fa.open(output.string() + ".flow_audit.csv");
    fa << std::setprecision(17)
       << "date,arm,capital,flow_mode,active_day,tail_n,tail_q1,tail_q2,tail_q3,tail_q4,tail_q5,tail_unmapped,"
       << "unmapped_not_in_quote_pool,unmapped_in_quote_head,unmapped_missing_ordersize,unmapped_other,"
       << "q15_orig_zero,q15_orig_1lot,q15_orig_ge2lot,q15_protected_1lot,"
       << "tail_clipped_slots,q15_clipped_slots,q3_clipped_slots,"
       << "tail_orig_alloc_yuan,tail_new_alloc_yuan,target_transfer_yuan,cash_released_yuan,"
       << "q15_orig_alloc_yuan,q15_new_alloc_yuan,q3_orig_alloc_yuan,q3_new_alloc_yuan,"
       << "tail_clipped_yuan,q15_clipped_yuan,q3_clipped_yuan,"
       << "tail_submitted_yuan,q15_submitted_yuan,q3_submitted_yuan,"
       << "tail_filled_yuan,q15_filled_yuan,q3_filled_yuan,"
       << "q15_orders,q15_fills,q3_orders,q3_fills,"
       << "same_overnight_head_ok,poison_invariance_ok\n";

    const std::array<std::string, 4> expected_names{
        "priority2_5_c3_A", "priority2_5_c3_B", "priority2_5_c3_C", "priority2_5_c3_D"
    };
    for (unsigned j = 0; j < specs.size(); ++j) {
        const auto& a = specs[j];
        if (a.name != expected_names[j] || a.flow_mode != int(j) || a.channel || !a.d5 || !a.sz_only ||
            !a.pre_pool || !a.im || !a.audit_slots || a.capital != 1e8 || a.stock != .97 || !a.priority2 ||
            a.pct != 5 || a.kind || a.reverse_pct || a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen flowaccount accounts");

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

            auto compare = [&](const Row& trial) {
                if (trial.plan != row.plan)
                    throw std::runtime_error("Flowaccount submission or priority depends on execution");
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
                if (test != buy) throw std::runtime_error("Flowaccount ranks changed under poison");
                const auto poisoned = clone.run(t, x, test, {}, index[t]);
                compare(poisoned);
                if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                    throw std::runtime_error("Flowaccount zero capacity filled");
                for (unsigned i : day.observed) {
                    current.rows[i][quote_start] = day.rows[i][quote_start];
                    current.rows[i][quote_start + 1] = day.rows[i][quote_start + 1];
                    current.support[i][0] = day.support[i][0];
                }
            }
            const auto check = past.run(t, x, buy, {}, index[t]);
            compare(check);
            if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                throw std::runtime_error("Flowaccount prefix cash or NAV");

            double tail_sub_y = 0., q15_sub_y = 0., q3_sub_y = 0.;
            double tail_fill_y = 0., q15_fill_y = 0., q3_fill_y = 0.;
            unsigned q15_ord = 0, q15_fil = 0, q3_ord = 0, q3_fil = 0;

            for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                const auto& o = row.plan.orders[k];
                const auto& f = row.fills.at(k);
                const auto& verify_f = check.fills.at(k);
                if (f.q != verify_f.q || f.flow != verify_f.flow)
                    throw std::runtime_error("Flowaccount prefix execution");
                const double filled_shares = f.q > 0 ? f.q * day.rows[o.id][factor] : 0.;
                log << day.date << ',' << a.name << ',' << a.capital << ',' << o.kind << ',' << o.id << ','
                    << o.head << ',' << o.raw << ',' << o.limit << ',' << o.reserved << ',' << o.available_old << ','
                    << o.history << ',' << o.depth << ',' << o.allocation << ',' << filled_shares << ',' << f.flow << '\n';
                if (o.kind == Reservation::Active && !o.head) {
                    const unsigned q = x.flow_groups.at(o.id) & 0x0Fu;
                    tail_sub_y += o.reserved;
                    tail_fill_y += (-f.flow);
                    if (q == 1 || q == 5) {
                        q15_sub_y += o.reserved;
                        q15_fill_y += (-f.flow);
                        if (o.raw > 0.) ++q15_ord;
                        if (f.q > 0.) ++q15_fil;
                    } else if (q == 3) {
                        q3_sub_y += o.reserved;
                        q3_fill_y += (-f.flow);
                        if (o.raw > 0.) ++q3_ord;
                        if (f.q > 0.) ++q3_fil;
                    }
                }
            }

            const auto& ft = row.plan.flow;
            fa << day.date << ',' << a.name << ',' << a.capital << ',' << a.flow_mode << ',' << (ft.active_day ? 1 : 0) << ','
               << ft.tail_n << ',' << ft.tail_q1 << ',' << ft.tail_q2 << ',' << ft.tail_q3 << ',' << ft.tail_q4 << ','
               << ft.tail_q5 << ',' << ft.tail_unmapped << ','
               << ft.unmapped_not_in_quote_pool << ',' << ft.unmapped_in_quote_head << ','
               << ft.unmapped_missing_ordersize << ',' << ft.unmapped_other << ','
               << ft.q15_orig_zero << ',' << ft.q15_orig_1lot << ',' << ft.q15_orig_ge2lot << ',' << ft.q15_protected_1lot << ','
               << ft.tail_clipped_slots << ',' << ft.q15_clipped_slots << ',' << ft.q3_clipped_slots << ','
               << ft.tail_orig_alloc_yuan << ',' << ft.tail_new_alloc_yuan << ',' << ft.target_transfer_yuan << ',' << ft.cash_released_yuan << ','
               << ft.q15_orig_alloc_yuan << ',' << ft.q15_new_alloc_yuan << ',' << ft.q3_orig_alloc_yuan << ',' << ft.q3_new_alloc_yuan << ','
               << ft.tail_clipped_yuan << ',' << ft.q15_clipped_yuan << ',' << ft.q3_clipped_yuan << ','
               << tail_sub_y << ',' << q15_sub_y << ',' << q3_sub_y << ','
               << tail_fill_y << ',' << q15_fill_y << ',' << q3_fill_y << ','
               << q15_ord << ',' << q15_fil << ',' << q3_ord << ',' << q3_fil << ",1,1\n";

            row.plan = FrozenPlan{};
            row.fills.clear();
            rows[j].push_back(std::move(row));
        }
    }
    log.close();
    fa.close();
    std::cout << "Verified flowaccount A/B/C/D opening plans, ranks, price/volume probes, prefix and head reservation: "
              << count << " sessions x 4 accounts\n";
}

} // namespace d5
