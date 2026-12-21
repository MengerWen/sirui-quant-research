#pragma once
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <set>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace d5 {

struct ExitCapOrderRec {
    unsigned day_idx{};
    int kind{};
    unsigned id{};
    bool head{};
    double raw{}, limit{}, reserved{}, old{}, history{}, depth{}, allocation{}, filled{}, flow{};
};

struct SameStateProbeRec {
    unsigned day_idx{};
    double prev_nav{};
    double am_nav{}, am_direct{}, am_carry{}, am_base_pnl{}, am_future_pnl{}, am_future_basis{};
    double am_entry_buy{}, am_exit_sell{}, am_matched_long{}, am_carry_abs{};
    unsigned am_traded_top{}, am_remaining_names{};
    double am_t0_tick1_fee_yuan{}, am_t0_bp1_fee_yuan{};

    double p1_nav{}, p1_direct{}, p1_carry{}, p1_base_pnl{}, p1_future_pnl{}, p1_future_basis{};
    double p1_entry_buy{}, p1_exit_sell{}, p1_matched_long{}, p1_carry_abs{};
    unsigned p1_traded_top{}, p1_remaining_names{};
    double p1_t0_tick1_fee_yuan{}, p1_t0_bp1_fee_yuan{};

    double p2_nav{}, p2_direct{}, p2_carry{}, p2_base_pnl{}, p2_future_pnl{}, p2_future_basis{};
    double p2_entry_buy{}, p2_exit_sell{}, p2_matched_long{}, p2_carry_abs{};
    unsigned p2_traded_top{}, p2_remaining_names{};
    double p2_t0_tick1_fee_yuan{}, p2_t0_bp1_fee_yuan{};

    unsigned n_cand_am{}, n_cand_pm{}, n_cand_overlap{};
    unsigned n_head_am{}, n_head_pm{}, n_head_overlap{};
    unsigned n_filled_am{}, n_filled_p2{}, n_filled_overlap{};
};

inline std::pair<double, double> t0_stress_yuan_from_row(const Day& day, const Row& row) {
    // Identify w=0 T0 vs Base events via exact 1-to-1 match with nonzero plan.orders fills.
    // Every w=1 and w=2 event in cash_audit is T0 (same-day exit or carried Repair/restore).
    std::vector<bool> w0_is_t0;
    w0_is_t0.reserve(row.plan.orders.size());
    for (size_t k = 0; k < row.plan.orders.size(); ++k) {
        if (row.fills.at(k).q > tiny) {
            const auto kind = row.plan.orders[k].kind;
            w0_is_t0.push_back(kind == Reservation::Active || kind == Reservation::Repair);
        }
    }
    size_t w0_idx = 0;
    double tick1_fee = 0.0;
    double bp1_fee = 0.0;
    for (const auto& e : row.cash_audit) {
        bool is_t0 = true;
        if (e.window == 0) {
            if (w0_idx >= w0_is_t0.size())
                throw std::runtime_error("exitcapacity cash_audit w=0 count mismatch");
            is_t0 = w0_is_t0[w0_idx++];
        }
        if (!is_t0) continue;
        const double factor_t = day.rows[e.id][factor];
        const double raw_shares = e.qty * factor_t;
        const double mult = e.buy ? (1.0 + buy_fee) : (1.0 - sell_fee);
        tick1_fee += raw_shares * 0.01 * mult;
        bp1_fee += e.value * 1.0e-4 * mult;
    }
    if (w0_idx != w0_is_t0.size())
        throw std::runtime_error("exitcapacity cash_audit w=0 trailing mismatch");
    return {tick1_fee, bp1_fee};
}

void exitcapacity_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("exitcapacity_test failed: ") + msg);
    };

    // 1. Multi-scale head reservation parity (20M/30M/50M/100M) on identical overnight state.
    const unsigned N = 100;
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    for (double cap : {20e6, 30e6, 50e6, 100e6}) {
        const double target = cap * 0.03;
        const double free_cash = target * 1.1;
        std::vector<OpeningResources> b(N, {10.0, cap * 0.01, cap * 0.01, cap / 2000.0, 0.0, false});
        b[0].gap = -200.0;
        b[1].repair = true;
        b[1].gap = -300.0;
        b[2].gap = 200.0;
        const auto eq2 = reserve_orders(b, v, 2, false, free_cash, target, 0, nullptr, false);
        const auto p5 = reserve_orders(b, v, 5, true, free_cash, target, 0, nullptr, false);
        const auto base = reserve_orders(b, v, 5, false, free_cash, target, 0, nullptr, true);

        expect(p5.orders.size() >= eq2.orders.size() &&
               std::equal(eq2.orders.begin(), eq2.orders.end(), p5.orders.begin()),
               "priority2_5 preserves equal_2 head orders across all scales");
        expect(base.active_cash == 0.0 && base.requested == 0.0 && base.budget == 0.0,
               "base_only zero active across all scales");
        std::vector<Reservation> non_active;
        for (const auto& o : p5.orders) {
            if (o.kind != Reservation::Active) non_active.push_back(o);
        }
        expect(base.orders == non_active, "base_only non-active orders identical to active ON");
    }

    // 2. Synthetic AM vs PM exit channel + carry + base_only channel invariance test on a 2-day synthetic Panel.
    Panel p;
    p.markets = {Market::szse, Market::szse};
    p.sz = 2;
    p.days.resize(2);
    p.extra.resize(2);
    const std::array<std::string, 2> dates = {"2024-07-01", "2024-07-02"};
    for (unsigned t = 0; t < 2; ++t) {
        auto& d = p.days[t];
        d.date = dates[t];
        d.observed = {0, 1};
        d.rows.assign(2, Stock{});
        d.support.assign(2, std::array<double, 12>{});
        d.aligned.assign(2, std::array<double, 4>{});
        d.lagged.assign(2, std::array<double, 4>{});
        d.benchmark_return[0] = 0.0;
        d.benchmark_coverage[0] = 1.0;
        d.multiplier = 200.0;
        d.margin_rate = 0.12;
        d.settle = 5000.0;
        d.old_settle = 5000.0;
        d.roll = false;
        d.roll_bp = 0.0;
        auto& ex = p.extra[t];
        ex.im_reference = 5000.0;
        ex.im_close = 5000.0;
        ex.im_old_close = 5000.0;
        ex.csi1000_ret = 0.0;
        ex.liquidity.assign(2, {1e8, 0.5});
        for (unsigned i = 0; i < 2; ++i) {
            auto& s = d.rows[i];
            s[factor] = 1.0;
            s[reference] = 10.0;
            s[open_mark] = 10.0;
            s[close_mark] = 10.0;
            s[limit_up] = 11.0;
            s[limit_down] = 9.0;
            s[volume] = 1e7;
            s[retired] = 0.0;
            s[executable] = 1.0;
            s[weight_index] = 1.0;
            // w=0 entry: ask=10.00, bid=9.99, mid=10.00
            // w=1 AM exit: bid=10.20, ask=10.21, mid=10.205
            // w=2 PM exit: bid=10.50, ask=10.51, mid=10.505 (higher exit price in PM!)
            const std::array<double, 3> bids = {9.99, 10.20, 10.50};
            const std::array<double, 3> asks = {10.00, 10.21, 10.51};
            for (int w = 0; w < 3; ++w) {
                const int k = quote_start + 8 * w;
                s[k] = bids[w];
                s[k + 1] = asks[w];
                s[k + 2] = 0.5 * (bids[w] + asks[w]);
                s[k + 3] = 0.0;
                s[k + 4] = 0.0;
                s[k + 5] = 0.0;
                s[k + 6] = 0.0;
                s[k + 7] = 0.0;
                d.support[i][3 + 3 * w] = 0.0;
                d.support[i][3 + 3 * w + 1] = 1e6;
                d.support[i][3 + 3 * w + 2] = 1e6;
            }
            d.support[i][0] = 1e7;
            d.support[i][1] = 9.90;
            d.support[i][2] = 10.10;
            d.aligned[i] = {1e7, 10.30, 1e7, 10.60};
            d.lagged[i] = {1e7, 1e7, 1e7, 1e7};
        }
    }
    w1::ImpactMap impact{};
    for (auto& w_arr : impact)
        for (auto& g_arr : w_arr)
            for (auto& im : g_arr)
                im = {-20.0, 0.0, 0.0, 0.0, 500000.0, 0.0, 0.0};
    std::vector<Input> inputs(2);
    for (unsigned t = 0; t < 2; ++t) {
        inputs[t].score[0] = {1.0, 0.0};
        inputs[t].score[1] = {1.0, 0.0};
        inputs[t].buy_scores[0] = {1.0, 0.0};
        inputs[t].buy_scores[1] = {1.0, 0.0};
        inputs[t].pre_bid.assign(2, w1::nan);
        inputs[t].pre_ask.assign(2, w1::nan);
    }

    auto make_spec = [](const std::string& name, int ch, bool inactive) {
        Spec sp;
        sp.name = name;
        sp.capital = 800000.0; // 2 stocks x 388k base < 500k per-stock depth ceiling, leaving clean room on day 1
        sp.stock = 0.97;
        sp.pct = 2;
        sp.d5 = true;
        sp.sz_only = true;
        sp.pre_pool = true;
        sp.im = true;
        sp.channel = ch;
        sp.signal = ch;
        sp.inactive = inactive;
        sp.audit_slots = !inactive;
        return sp;
    };

    const Spec sp_am = make_spec("eq2_am", 0, false);
    const Spec sp_pm = make_spec("eq2_pm", 1, false);
    const Spec sp_base_am = make_spec("base_am", 0, true);
    const Spec sp_base_pm = make_spec("base_pm", 1, true);

    Venues rank0;
    rank0[0] = {0, 1};
    // Day 0 builds base inventory; Day 1 executes T0 (stock 0 bought at 10.00).
    w5::Account acc_am(p, sp_am, impact), acc_pm(p, sp_pm, impact);
    w5::Account acc_bam(p, sp_base_am, impact), acc_bpm(p, sp_base_pm, impact);
    acc_am.run(0, inputs[0], {}, {}, 0.0);
    acc_pm.run(0, inputs[0], {}, {}, 0.0);
    acc_bam.run(0, inputs[0], {}, {}, 0.0);
    acc_bpm.run(0, inputs[0], {}, {}, 0.0);

    // Clone acc_am before day 1 to test exit_channel_override = 1!
    auto acc_probe = acc_am;
    const auto r_am = acc_am.run(1, inputs[1], rank0, {}, 0.0);
    const auto r_pm = acc_pm.run(1, inputs[1], rank0, {}, 0.0);
    const auto r_probe = acc_probe.run(1, inputs[1], rank0, {}, 0.0, {}, 1);
    const auto r_bam = acc_bam.run(1, inputs[1], rank0, {}, 0.0);
    const auto r_bpm = acc_bpm.run(1, inputs[1], rank0, {}, 0.0);

    expect(r_am.entry_buy > 0.0 && r_pm.entry_buy == r_am.entry_buy, "AM/PM identical entry on identical day-1 state");
    expect(r_pm.direct > r_am.direct + 100.0, "PM exits at higher w=2 bid (10.50 vs 10.20)");
    expect(r_probe.plan == r_am.plan && std::abs(r_probe.entry_buy - r_am.entry_buy) < 1e-9,
           "exit_channel_override=1 preserves exact w=0 plan & entry");
    expect(std::abs(r_probe.nav - r_pm.nav) < 1e-9 && std::abs(r_probe.direct - r_pm.direct) < 1e-9,
           "exit_channel_override=1 matches PM exit exactly");
    expect(r_bam.nav == r_bpm.nav && r_bam.cash == r_bpm.cash && r_bam.direct == 0.0 && r_bpm.direct == 0.0,
           "base_only is bit-identical across AM and PM channels");

    // 3. Verify carry triggers when w=2 PM exit bid is empty (absent == 1800).
    Panel p_carry = p;
    p_carry.days[1].rows[0][quote_start + 16 + 3] = 1800.0; // empty w=2 bid for stock 0
    w5::Account acc_pm_carry(p_carry, sp_pm, impact);
    acc_pm_carry.run(0, inputs[0], {}, {}, 0.0);
    const auto r_carry = acc_pm_carry.run(1, inputs[1], rank0, {}, 0.0);
    expect(r_carry.entry_buy > 0.0 && r_carry.exit_sell == 0.0 && r_carry.remaining_names == 1 && r_carry.carry_abs > 0.0,
           "PM empty w=2 bid carries position overnight without fake fill");

    std::cout << "Exitcapacity synthetic unit tests passed (4-scale priority2/base_only, AM vs PM exit window, exit_channel_override parity, base_only channel invariance, PM carry guard)\n";
}

void exitcapacity_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                      const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                      const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 20 || full.days.size() != 308)
        throw std::runtime_error("Exitcapacity scope mismatch (expected 20 accounts and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        int channel;
        unsigned pct;
        bool priority2;
        bool inactive;
    };
    const std::array<double, 4> caps = {20e6, 30e6, 50e6, 100e6};
    const std::array<ExpectedArm, 5> arms = {{
        {"equal_2_am_c3",     0, 2, false, false},
        {"priority2_5_am_c3", 0, 5, true,  false},
        {"equal_2_pm_c3",     1, 2, false, false},
        {"priority2_5_pm_c3", 1, 5, true,  false},
        {"base_only_c3",      0, 5, false, true},
    }};

    for (unsigned j = 0; j < 20; ++j) {
        const auto& a = specs[j];
        const double exp_cap = caps[j / 5];
        const auto& e = arms[j % 5];
        if (a.name != e.name || a.channel != e.channel || a.signal != e.channel ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im ||
            a.audit_slots != (!e.inactive) || std::abs(a.capital - exp_cap) > 1e-6 ||
            std::abs(a.stock - 0.97) > 1e-12 || a.priority2 != e.priority2 ||
            a.inactive != e.inactive || a.pct != e.pct || a.flow_mode != 0 ||
            a.kind != 0 || a.reverse_pct != 0 || a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen exitcapacity grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(20);
    std::vector<std::vector<SameStateProbeRec>> all_probes(20);
    std::vector<std::string> errors(20);
    std::atomic<unsigned> next{0};

    auto worker_fn = [&]() {
        for (unsigned j; (j = next.fetch_add(1)) < 20;) {
            try {
                const auto& a = specs[j];
                Panel prefix;
                prefix.markets = full.markets;
                prefix.sz = full.sz;
                auto history = warmup_base;
                w5::Account continuous(full, a, impact), past(prefix, a, impact);
                rows[j].reserve(count);
                double prev_nav = a.capital;

                Spec pm_spec = a;
                pm_spec.channel = 1;
                pm_spec.signal = 1;

                for (unsigned t = 0; t < count; ++t) {
                    const auto& day = full.days[t];
                    const auto& x = inputs[t];
                    const auto buy = t ? ranks(full, x, t, a, true) : Venues{};
                    auto row = continuous.run(t, x, buy, {}, index[t]);
                    append_prefix(full, prefix, t, history);
                    auto& current = prefix.days.back();

                    // Strict zero intraday Active/carry invariants on base_only_c3
                    if (a.inactive) {
                        if (row.selected_top != 0 || row.pre_filter_top != 0 || row.traded_top != 0 ||
                            !row.slots.empty() || row.entry_buy != 0. || row.exit_sell != 0. ||
                            row.buy_spent != 0. || row.buy_budget != 0. || row.buy_requested != 0. ||
                            row.direct != 0. || row.carry != 0. || row.positive_direct != 0. ||
                            row.negative_direct != 0. || row.buy_carry != 0. || row.sell_carry != 0. ||
                            row.matched_long != 0. || row.remaining_names != 0 ||
                            row.carry_abs != 0. || row.carry_open_abs != 0.) {
                            throw std::runtime_error("Exitcapacity base_only had nonzero intraday/carry on " + day.date);
                        }
                        for (const auto& o : row.plan.orders) {
                            if (o.kind == Reservation::Active || o.kind == Reservation::Repair)
                                throw std::runtime_error("Exitcapacity base_only emitted Active/Repair order");
                        }
                        // Verify base_only_c3 is bit-identical when exit channel is PM (1) vs AM (0)
                        auto clone_pm = past;
                        const auto row_pm = clone_pm.run(t, x, buy, {}, index[t], {}, 1);
                        if (row_pm.nav != row.nav || row_pm.cash != row.cash || row_pm.plan != row.plan ||
                            row_pm.fills.size() != row.fills.size())
                            throw std::runtime_error("Exitcapacity base_only AM vs PM invariance violated on " + day.date);
                    }

                    // Prefix price & volume perturbation probes (poison ALL 3 quote windows w=0,1,2!)
                    auto compare = [&](const Row& trial) {
                        if (trial.plan != row.plan)
                            throw std::runtime_error("Exitcapacity submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Exitcapacity ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Exitcapacity zero capacity filled");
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

                    // Single-day same-overnight-state static probes on AM active accounts (equal_2_am_c3, priority2_5_am_c3)
                    if (!a.inactive && a.channel == 0) {
                        auto clone1 = past;
                        const auto p1 = clone1.run(t, x, buy, {}, index[t], {}, 1);
                        if (p1.plan != row.plan ||
                            std::abs(p1.entry_buy - row.entry_buy) > 1e-8 ||
                            std::abs(p1.base_buy - row.base_buy) > 1e-8 ||
                            std::abs(p1.base_sell - row.base_sell) > 1e-8) {
                            throw std::runtime_error("Exitcapacity Probe 1 (same_entry_pm_exit) altered w=0 plan/entry on " + day.date);
                        }

                        const auto buy_pm = t ? ranks(prefix, x, t, pm_spec, true) : Venues{};
                        auto clone2 = past;
                        const auto p2 = clone2.run(t, x, buy_pm, {}, index[t], {}, 1);

                        const auto cand_am = t ? tails(buy, a.pct, false) : std::vector<unsigned>{};
                        const auto cand_pm = t ? tails(buy_pm, a.pct, false) : std::vector<unsigned>{};
                        const auto head_am = t ? tails(buy, 2, false) : std::vector<unsigned>{};
                        const auto head_pm = t ? tails(buy_pm, 2, false) : std::vector<unsigned>{};
                        std::set<unsigned> set_cam(cand_am.begin(), cand_am.end());
                        std::set<unsigned> set_ham(head_am.begin(), head_am.end());
                        unsigned ov_cand = 0, ov_head = 0;
                        for (unsigned id : cand_pm) ov_cand += set_cam.count(id) ? 1u : 0u;
                        for (unsigned id : head_pm) ov_head += set_ham.count(id) ? 1u : 0u;

                        std::set<unsigned> fill_am, fill_p2;
                        for (const auto& sl : row.slots) if (sl.spent > 0.) fill_am.insert(sl.id);
                        for (const auto& sl : p2.slots) if (sl.spent > 0.) fill_p2.insert(sl.id);
                        unsigned ov_fill = 0;
                        for (unsigned id : fill_p2) ov_fill += fill_am.count(id) ? 1u : 0u;

                        const auto [am_t1, am_b1] = t0_stress_yuan_from_row(day, row);
                        const auto [p1_t1, p1_b1] = t0_stress_yuan_from_row(day, p1);
                        const auto [p2_t1, p2_b1] = t0_stress_yuan_from_row(day, p2);

                        all_probes[j].push_back({
                            t, prev_nav,
                            row.nav, row.positive_direct, row.buy_carry, row.base_pnl, row.future_pnl, row.future_basis,
                            row.entry_buy, row.exit_sell, row.matched_long, row.carry_abs,
                            static_cast<unsigned>(row.traded_top), static_cast<unsigned>(row.remaining_names),
                            am_t1, am_b1,
                            p1.nav, p1.positive_direct, p1.buy_carry, p1.base_pnl, p1.future_pnl, p1.future_basis,
                            p1.entry_buy, p1.exit_sell, p1.matched_long, p1.carry_abs,
                            static_cast<unsigned>(p1.traded_top), static_cast<unsigned>(p1.remaining_names),
                            p1_t1, p1_b1,
                            p2.nav, p2.positive_direct, p2.buy_carry, p2.base_pnl, p2.future_pnl, p2.future_basis,
                            p2.entry_buy, p2.exit_sell, p2.matched_long, p2.carry_abs,
                            static_cast<unsigned>(p2.traded_top), static_cast<unsigned>(p2.remaining_names),
                            p2_t1, p2_b1,
                            static_cast<unsigned>(cand_am.size()), static_cast<unsigned>(cand_pm.size()), ov_cand,
                            static_cast<unsigned>(head_am.size()), static_cast<unsigned>(head_pm.size()), ov_head,
                            static_cast<unsigned>(fill_am.size()), static_cast<unsigned>(fill_p2.size()), ov_fill,
                        });
                    }

                    const auto check = past.run(t, x, buy, {}, index[t]);
                    compare(check);
                    if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                        throw std::runtime_error("Exitcapacity prefix cash or NAV mismatch on " + day.date);

                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Exitcapacity prefix execution mismatch on " + day.date);
                        all_orders[j].push_back({
                            t, static_cast<int>(o.kind), o.id, o.head,
                            o.raw, o.limit, o.reserved, o.available_old, o.history, o.depth, o.allocation,
                            (f.q > 0 ? f.q * day.rows[o.id][factor] : 0.), f.flow
                        });
                    }
                    prev_nav = row.nav;
                    row.plan = FrozenPlan{};
                    row.fills.clear();
                    rows[j].push_back(std::move(row));
                }
            } catch (const std::exception& e) {
                errors[j] = e.what();
            }
        }
    };

    const unsigned n_threads = std::max(1u, std::min({workers, 8u, 20u}));
    std::vector<std::thread> ts;
    for (unsigned k = 1; k < n_threads; ++k) ts.emplace_back(worker_fn);
    worker_fn();
    for (auto& th : ts) th.join();
    for (unsigned j = 0; j < 20; ++j) {
        if (!errors[j].empty())
            throw std::runtime_error(specs[j].name + " (" + std::to_string(static_cast<long long>(specs[j].capital)) + "): " + errors[j]);
    }

    // Write deterministic .orders.csv and anonymous .same_state.csv
    std::ofstream log;
    log.exceptions(std::ios::badbit | std::ios::failbit);
    log.open(output.string() + ".orders.csv");
    log << std::setprecision(17)
        << "date,arm,capital,kind,id,head,raw,limit,reserved,old,history,depth,allocation,filled,flow\n";
    for (unsigned j = 0; j < 20; ++j) {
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

    std::ofstream ss;
    ss.exceptions(std::ios::badbit | std::ios::failbit);
    ss.open(output.string() + ".same_state.csv");
    ss << std::setprecision(17)
       << "date,arm,capital,prev_nav,"
       << "am_nav,am_direct,am_carry,am_base_pnl,am_future_pnl,am_future_basis,am_entry_buy,am_exit_sell,am_matched_long,am_carry_abs,am_traded_top,am_remaining_names,am_t0_tick1_fee_yuan,am_t0_bp1_fee_yuan,"
       << "p1_nav,p1_direct,p1_carry,p1_base_pnl,p1_future_pnl,p1_future_basis,p1_entry_buy,p1_exit_sell,p1_matched_long,p1_carry_abs,p1_traded_top,p1_remaining_names,p1_t0_tick1_fee_yuan,p1_t0_bp1_fee_yuan,"
       << "p2_nav,p2_direct,p2_carry,p2_base_pnl,p2_future_pnl,p2_future_basis,p2_entry_buy,p2_exit_sell,p2_matched_long,p2_carry_abs,p2_traded_top,p2_remaining_names,p2_t0_tick1_fee_yuan,p2_t0_bp1_fee_yuan,"
       << "n_cand_am,n_cand_pm,n_cand_overlap,n_head_am,n_head_pm,n_head_overlap,n_filled_am,n_filled_p2,n_filled_overlap\n";
    for (unsigned j = 0; j < 20; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_probes[j]) {
            ss << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ',' << r.prev_nav << ','
               << r.am_nav << ',' << r.am_direct << ',' << r.am_carry << ',' << r.am_base_pnl << ','
               << r.am_future_pnl << ',' << r.am_future_basis << ',' << r.am_entry_buy << ',' << r.am_exit_sell << ','
               << r.am_matched_long << ',' << r.am_carry_abs << ',' << r.am_traded_top << ',' << r.am_remaining_names << ','
               << r.am_t0_tick1_fee_yuan << ',' << r.am_t0_bp1_fee_yuan << ','
               << r.p1_nav << ',' << r.p1_direct << ',' << r.p1_carry << ',' << r.p1_base_pnl << ','
               << r.p1_future_pnl << ',' << r.p1_future_basis << ',' << r.p1_entry_buy << ',' << r.p1_exit_sell << ','
               << r.p1_matched_long << ',' << r.p1_carry_abs << ',' << r.p1_traded_top << ',' << r.p1_remaining_names << ','
               << r.p1_t0_tick1_fee_yuan << ',' << r.p1_t0_bp1_fee_yuan << ','
               << r.p2_nav << ',' << r.p2_direct << ',' << r.p2_carry << ',' << r.p2_base_pnl << ','
               << r.p2_future_pnl << ',' << r.p2_future_basis << ',' << r.p2_entry_buy << ',' << r.p2_exit_sell << ','
               << r.p2_matched_long << ',' << r.p2_carry_abs << ',' << r.p2_traded_top << ',' << r.p2_remaining_names << ','
               << r.p2_t0_tick1_fee_yuan << ',' << r.p2_t0_bp1_fee_yuan << ','
               << r.n_cand_am << ',' << r.n_cand_pm << ',' << r.n_cand_overlap << ','
               << r.n_head_am << ',' << r.n_head_pm << ',' << r.n_head_overlap << ','
               << r.n_filled_am << ',' << r.n_filled_p2 << ',' << r.n_filled_overlap << '\n';
        }
    }
    ss.close();

    std::cout << "Verified exitcapacity 4-scale x 5-arm (AM/PM x equal_2/priority2_5 + base_only) opening plans, ranks, 3-window price/volume probes, prefix, base_only AM/PM invariance, and same-state static probes: "
              << count << " sessions x 20 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
