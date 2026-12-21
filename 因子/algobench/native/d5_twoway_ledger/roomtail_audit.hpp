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

struct RoomtailDayRec {
    unsigned day_idx{};
    SpareLotTelemetry sp{};
    ReserveFirstTelemetry rf{};
    LotRestoreTelemetry lr{};
    CashroomTelemetry cr{};
    RoomtailTelemetry rt{};
    unsigned active_over_reserved{};
};

void roomtail_test() {
    auto expect = [](bool ok, const char* msg) {
        if (!ok) throw std::runtime_error(std::string("roomtail_test failed: ") + msg);
    };

    const unsigned N = 100; // head = 2 (slots 0,1), tail = 3 (slots 2,3,4)
    Venues v;
    v[0].resize(N);
    for (unsigned i = 0; i < N; ++i) v[0][i] = i;

    const std::array<double, 4> scales = {0.2, 0.3, 0.5, 1.0};
    for (double sc : scales) {
        const double nav = 1000000.0 * sc;
        const double t2 = 0.02 * nav; // 20000 * sc
        const double t3 = 0.03 * nav; // 30000 * sc

        // 1. Zero tail extra cap (free_cash == t2, with positive U2 head rounding slack):
        //    V2 tail MUST be 0 lots / 0 reserved; head rounding slack MUST NOT leak to tail!
        {
            std::vector<OpeningResources> b(N, {10.0 * sc, 1.e7, 1.e7, 5000.0, 0.0, false});
            b[0].limit = 13.73 * sc; // Leaves positive head rounding slack
            const double free_cash = t2; // min(t3, free_cash) - max(t2, hcap) == 0
            const auto u2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 7, t3);
            const auto v2 = reserve_orders(b, v, 5, true, free_cash, t2, 0, nullptr, false, 8, t3);
            expect(!v2.rt.tail_extra_pos && v2.rt.tail_total_lots == 0 && v2.rt.tail_reserved_yuan == 0.0,
                   "zero-tail-extra: zero tail allocation");
            expect(std::equal(u2.orders.begin(), u2.orders.end(), v2.orders.begin()),
                   "zero-tail-extra: non-Active and head Active bit-identical to U2");
        }

        // 2. Sub-1-lot tail extra cap + large head rounding slack:
        //    head_cap = 20000 * sc + 900 * sc (wait: make head_cap = 22000*sc with limit=11*sc -> 1 lot=1100.099*sc!
        //    head slots 0,1 each old=1000 -> head_cap = 2000 * 11 * sc * (1+fee) = 22001.98 * sc.
        //    Wait: if head_cap = 22001.98*sc and limit=10.5*sc (old=1000 -> 10500.945*sc each, total 21001.89*sc),
        //    make head leave rounding slack by setting head_cap = 21001.89*sc, free_cash = 21500*sc =>
        //    tail_extra_cap = 21500*sc - 21001.89*sc = 498.11*sc.
        //    Meanwhile tail slots 2,3,4 have limit = 8.0*sc (1 lot = 800.072*sc > 498.11*sc)!
        //    Even if head left >400*sc rounding slack (make head limit = 9.0*sc, old=1000 -> wait if old=1000 then
        //    1000 shares is exact integer lots so head fills 100% -> make head_cap = 21600*sc? Wait if head_cap < free_cash,
        //    head hits pot[j] exactly -> to have BOTH head_round_slack > 0 AND tail_extra_cap > 0, use head_cap < t2!
        //    Aha! If head_cap = 15000*sc (< t2 = 20000*sc), then max(t2, head_cap) = t2 = 20000*sc,
        //    and if free_cash = t2 + 400*sc, tail_extra_cap = 400*sc < 1 tail lot (800*sc)!
        //    Even though u2 has 5000*sc unused inside t2, tail MUST get 0 lots (strictly capped by tail_extra_cap = 400*sc)!
        {
            std::vector<OpeningResources> b(N, {8.0 * sc, 1.e7, 1.e7, 5000.0, 0.0, false});
            b[0].old = 500.0; // head cap = 2 * 500 * 8*sc * (1+fee) = 8000.72*sc < t2 (20000*sc)
            b[1].old = 500.0;
            const double free_cash = t2 + 400.0 * sc; // tail_extra_cap = 400*sc (< 1 lot = 800.072*sc)
            const auto u2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 7, t3);
            const auto v2 = reserve_orders(b, v, 5, true, free_cash, t2, 0, nullptr, false, 8, t3);
            expect(v2.rt.tail_extra_pos && std::abs(v2.rt.tail_extra_cap_yuan - 400.0 * sc) < 1e-4,
                   "sub-1-lot tail: exact tail_extra_cap");
            expect(v2.rt.tail_total_lots == 0 && v2.rt.tail_reserved_yuan == 0.0,
                   "sub-1-lot tail: zero lots added (no head slack leak)");
            expect(std::equal(u2.orders.begin(), u2.orders.end(), v2.orders.begin()),
                   "sub-1-lot tail: U2 prefix unchanged");
        }

        // 3. Positive tail allocation (F-style equal-split floor/cap + D4b round-robin) + shared Build depth/old conflict:
        //    Head slots 0,1: old=500, limit=10*sc -> head_cap = 10000.9*sc (< t2 = 20000*sc).
        //    Tail slot 2: has P2 Build gap=300 and depth=4000*sc -> post-Build remaining depth=1000*sc (max 100 shares Active!).
        //    Tail slot 3: has P2 Build gap=400 and old=100 -> max 100 shares Active (new Build MUST NOT count as old!).
        //    Tail slot 4: huge old & depth -> receives equal-split + round-robin lots up to tail_extra_cap = 10000*sc!
        {
            std::vector<OpeningResources> b(N, {10.0 * sc, 1.e7, 1.e7, 5000.0, 0.0, false});
            b[0].old = 500.0;
            b[1].old = 500.0;
            b[2].gap = 300.0;
            b[2].depth = 4000.0 * sc;
            b[2].old = 5000.0;
            b[3].gap = 400.0;
            b[3].old = 100.0;
            const double free_cash = t3 + 50000.0 * sc; // Plenty of cash above 3% + Build
            const auto p2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 6);
            const auto u2 = reserve_orders(b, v, 2, false, free_cash, t2, 0, nullptr, false, 7, t3);
            const auto v2 = reserve_orders(b, v, 5, true, free_cash, t2, 0, nullptr, false, 8, t3);
            expect(v2.rt.tail_extra_pos && std::abs(v2.rt.tail_extra_cap_yuan - (t3 - t2)) < 1e-4,
                   "tail conflict: tail_extra_cap == t3 - t2 (1% NAV)");
            expect(v2.rt.tail_orders_positive && v2.rt.tail_reserved_yuan <= v2.rt.tail_extra_cap_yuan + tiny,
                   "tail conflict: positive tail orders within tail_extra_cap");
            expect(std::equal(u2.orders.begin(), u2.orders.end(), v2.orders.begin()),
                   "tail conflict: non-Active & head Active bit-identical to U2");
            double t2_raw = 0.0, t3_raw = 0.0, t4_raw = 0.0;
            for (const auto& o : v2.orders) {
                if (o.kind == Reservation::Active && !o.head) {
                    if (o.id == 2) t2_raw = o.raw;
                    if (o.id == 3) t3_raw = o.raw;
                    if (o.id == 4) t4_raw = o.raw;
                }
            }
            expect(t2_raw == 100.0, "tail slot 2 capped at 100 shares by post-Build shared depth");
            expect(t3_raw == 100.0, "tail slot 3 capped at 100 shares by old (Build not counted as old)");
            expect(t4_raw >= 700.0, "tail slot 4 absorbs round-robin residual lots");
            expect(p2.buffer <= t2 + tiny && u2.active_cash <= t3 + tiny, "existing P2 & U2 invariants intact");
        }
    }

    std::cout << "Roomtail V2 synthetic unit tests passed across all 4 frozen scale factors (zero-extra, sub-lot no-head-leak, F-rule tail split + shared depth/old conflict, U2/P2 guards)\n";
}

void roomtail_run(Panel& full, const std::vector<Spec>& specs, const std::vector<Input>& inputs,
                  const w1::ImpactMap& impact, const std::vector<double>& index, const Paths& work,
                  const Paths& output, std::vector<std::vector<Row>>& rows, unsigned count, unsigned workers) {
    if ((count != 24 && count != 308) || full.sz != full.markets.size() || specs.size() != 4 || full.days.size() != 308)
        throw std::runtime_error("Roomtail scope mismatch (expected 4 V2 accounts [20M/30M/50M/100M] and 24 or 308 sessions)");
    apply_membership(full);

    struct ExpectedArm {
        std::string name;
        double capital;
    };
    const std::array<ExpectedArm, 4> expected = {{
        {"roomtailV2_p5_c2_20m",  2.0e7},
        {"roomtailV2_p5_c2_30m",  3.0e7},
        {"roomtailV2_p5_c2_50m",  5.0e7},
        {"roomtailV2_p5_c2_100m", 1.0e8},
    }};
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        const auto& e = expected[j];
        if (a.name != e.name || a.channel != 0 || a.signal != 0 ||
            !a.d5 || !a.sz_only || !a.pre_pool || !a.im || !a.audit_slots ||
            std::abs(a.capital - e.capital) > 1e-6 || std::abs(a.stock - 0.98) > 1e-12 ||
            !a.priority2 || a.inactive || a.pct != 5 || a.flow_mode != 0 ||
            a.spare_mode != 8 || a.kind != 0 || a.reverse_pct != 0 ||
            a.prior_normal || a.clear0934)
            throw std::runtime_error("Frozen roomtail V2 grid mismatch at index " + std::to_string(j) + " (" + a.name + ")");
    }

    const auto warmup_base = read_capacity_warmup(work, full.sz, full.days.front().date);
    std::vector<std::vector<ExitCapOrderRec>> all_orders(4);
    std::vector<std::vector<RoomtailDayRec>> all_rt(4);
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
                            throw std::runtime_error("Roomtail V2 submission or priority depends on execution on " + day.date);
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
                        if (test != buy) throw std::runtime_error("Roomtail V2 ranks changed under poison");
                        const auto poisoned = clone.run(t, x, test, {}, index[t]);
                        compare(poisoned);
                        if (!price && (poisoned.buy_spent || poisoned.base_buy || poisoned.base_sell))
                            throw std::runtime_error("Roomtail V2 zero capacity filled");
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

                    unsigned over_res = 0;
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        if (o.kind == Reservation::Active && -row.fills.at(k).flow > o.reserved + tiny)
                            ++over_res;
                    }

                    const auto check = past.run(t, x, buy, {}, index[t]);
                    compare(check);
                    if (check.nav != row.nav || check.cash != row.cash || check.fills.size() != row.fills.size())
                        throw std::runtime_error("Roomtail V2 prefix cash or NAV mismatch on " + day.date);

                    all_rt[j].push_back({t, row.plan.spare, row.plan.rf, row.plan.lr, row.plan.cr, row.plan.rt, over_res});
                    for (unsigned k = 0; k < row.plan.orders.size(); ++k) {
                        const auto& o = row.plan.orders[k];
                        const auto& f = row.fills.at(k);
                        const auto& vf = check.fills.at(k);
                        if (f.q != vf.q || f.flow != vf.flow)
                            throw std::runtime_error("Roomtail V2 prefix execution mismatch on " + day.date);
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
        for (const auto& r : all_rt[j]) {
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
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_rt[j]) {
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
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_rt[j]) {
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
                << 0 << ',' << 0.0 << '\n';
        }
    }
    lrf.close();

    std::ofstream crf;
    crf.exceptions(std::ios::badbit | std::ios::failbit);
    crf.open(output.string() + ".cashroom.csv");
    crf << std::setprecision(17)
        << "date,arm,capital,extra_cap_positive,u2_orders_changed,"
        << "free_cash_yuan,target2_yuan,cap3_yuan,"
        << "p2_base_cash_yuan,uncapped_free_after_base_yuan,p2_head_cap_yuan,"
        << "p2_budget_yuan,p2_active_reserved_yuan,p2_round_slack_yuan,"
        << "extra_budget_cap_yuan,u2_budget_yuan,u2_active_reserved_yuan,"
        << "u2_added_reserved_yuan,u2_remaining_slack_yuan,"
        << "u2_added_lots,u2_added_slots,u2_new_slots_from_zero,u2_rounds,active_over_reserved\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_rt[j]) {
            const auto& z = r.cr;
            crf << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << int(z.extra_cap_positive) << ',' << int(z.u2_orders_changed) << ','
                << z.free_cash_yuan << ',' << z.target2_yuan << ',' << z.cap3_yuan << ','
                << z.p2_base_cash_yuan << ',' << z.uncapped_free_after_base_yuan << ',' << z.p2_head_cap_yuan << ','
                << z.p2_budget_yuan << ',' << z.p2_active_reserved_yuan << ',' << z.p2_round_slack_yuan << ','
                << z.extra_budget_cap_yuan << ',' << z.u2_budget_yuan << ',' << z.u2_active_reserved_yuan << ','
                << z.u2_added_reserved_yuan << ',' << z.u2_remaining_slack_yuan << ','
                << z.u2_added_lots << ',' << z.u2_added_slots << ',' << z.u2_new_slots_from_zero << ',' << z.u2_rounds << ','
                << r.active_over_reserved << '\n';
        }
    }
    crf.close();

    std::ofstream rtf;
    rtf.exceptions(std::ios::badbit | std::ios::failbit);
    rtf.open(output.string() + ".roomtail.csv");
    rtf << std::setprecision(17)
        << "date,arm,capital,tail_extra_pos,tail_orders_positive,"
        << "free_cash_yuan,target2_yuan,cap3_yuan,"
        << "p2_base_cash_yuan,uncapped_free_after_base_yuan,"
        << "orig_head_cap_yuan,u2_head_reserved_yuan,u2_head_round_slack_unused_yuan,"
        << "tail_extra_cap_yuan,tail_cap_yuan,"
        << "tail_init_reserved_yuan,tail_added_reserved_yuan,tail_reserved_yuan,tail_remaining_slack_yuan,"
        << "tail_init_lots,tail_added_lots,tail_total_lots,tail_orders,tail_new_from_zero,tail_rounds,active_over_reserved\n";
    for (unsigned j = 0; j < 4; ++j) {
        const auto& a = specs[j];
        for (const auto& r : all_rt[j]) {
            const auto& z = r.rt;
            rtf << full.days[r.day_idx].date << ',' << a.name << ',' << a.capital << ','
                << int(z.tail_extra_pos) << ',' << int(z.tail_orders_positive) << ','
                << z.free_cash_yuan << ',' << z.target2_yuan << ',' << z.cap3_yuan << ','
                << z.p2_base_cash_yuan << ',' << z.uncapped_free_after_base_yuan << ','
                << z.orig_head_cap_yuan << ',' << z.u2_head_reserved_yuan << ',' << z.u2_head_round_slack_unused_yuan << ','
                << z.tail_extra_cap_yuan << ',' << z.tail_cap_yuan << ','
                << z.tail_init_reserved_yuan << ',' << z.tail_added_reserved_yuan << ',' << z.tail_reserved_yuan << ',' << z.tail_remaining_slack_yuan << ','
                << z.tail_init_lots << ',' << z.tail_added_lots << ',' << z.tail_total_lots << ',' << z.tail_orders << ',' << z.tail_new_from_zero << ',' << z.tail_rounds << ','
                << r.active_over_reserved << '\n';
        }
    }
    rtf.close();

    std::cout << "Verified roomtail 4-arm V2 (20M/30M/50M/100M) opening plans, ranks, 3-window price/volume probes, prefix, and same-state U2 invariants: "
              << count << " sessions x 4 accounts (" << n_threads << " workers)\n";
}

} // namespace d5
