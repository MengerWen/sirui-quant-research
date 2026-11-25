#include "s4a_edge_capture.hpp"
#include "s2c_dynamic_workstealing_runner.cpp"

#include <fstream>

namespace {

std::vector<Event> small_window(int stock) {
    EventBuilder b{{}, opening - second, 0, 370 + stock};
    b.submit(true, 99'500, 1000);
    b.submit(false, 100'500, 1000);
    for (int wave = 0; wave < 3 + stock % 4; ++wave) {
        const auto start = opening + (5 + 4 * wave) * second;
        b.time = start;
        const int width = 36 + (stock % 5) * 11;
        std::array<std::vector<std::int64_t>, 2> old_orders;
        for (int i = 0; i < width; ++i) {
            old_orders[0].push_back(b.submit(true, 99'600, 120));
            old_orders[1].push_back(b.submit(false, 100'400, 120));
        }
        for (int step = 0; step < 7 + stock % 3; ++step) {
            b.time += 10 * ms;
            const auto bid = b.submit(true, 99'800 + (step % 2) * 100, 135);
            const auto ask = b.submit(false, 100'200 - (step % 2) * 100, 135);
            b.cancel(bid, 135);
            b.cancel(ask, 135);
        }
        b.time = start + 100 * ms;
        for (int i = 0; i < width; ++i) {
            b.submit(true, 99'700 + (i % 2) * 100, 75);
            b.submit(false, 100'300 - (i % 2) * 100, 75);
        }
        b.time += 4 * ms;
        for (const auto& side : old_orders) {
            for (const auto id : side) {
                b.cancel(id, 10);
                b.cancel(id, 10);
            }
        }
        b.time += 5 * ms;
        for (int i = 0; i < width; ++i) {
            b.submit(true, 99'800, 75);
            b.submit(false, 100'200, 75);
        }
        b.time += 50 * ms;
        for (const auto& side : old_orders) {
            for (const auto id : side) b.cancel(id, 100);
        }
    }
    keep_opening_events(b.events, 0);
    return b.events;
}

void ordinary(bool full, bool small_budget, int permits, bool verify, S2cRunResult& result) {
    const Signature sig{.3, 4000., .45, 3., 1., 1., 1., 1., .4, 2., 0, 2, 0};
    auto repost = std::array{sig, sig, sig};
    repost[0].quantity_source = 0;
    repost[1].quantity_source = repost[2].quantity_source = 1;
    repost[0].include_price = repost[1].include_price = 1;
    const auto residual = std::as_bytes(std::span(&repost[2], 1));
    std::counting_semaphore<16> slots(permits);
    auto options = make_options((small_budget ? 4LL : 160LL) << 20, &slots, sig, repost, 4000);
    options.parallel_iceberg = false;
    Capture capture{result};
    const int stock_count = small_budget ? 1 : 16;
    if (verify) capture.section("ordinary stock BBO matches and order scores");
    for (int stock = 0; stock < stock_count; ++stock) {
        const auto events = small_window(stock);
        const auto plan = make_replay_plan(events, 0);
        s4a::audit_stock = stock;
        if (full) {
            OpeningStockMatchingEvidence evidence{};
            S2cRunResult::Timing time;
            const auto rows = timed(time, [&] { return opening_scored_orders(events, plan, 0, options, nullptr, &evidence); });
            result.full.wall_seconds += time.wall_seconds;
            result.full.cpu_seconds += time.cpu_seconds;
            result.bbo.wall_seconds += 1e-9 * evidence.bbo_nanoseconds;
            result.bbo_edges += evidence.bbo_edges;
            result.bbo_matches += evidence.bbo_matches;
            result.orders += rows.size();
            if (verify) {
                capture.add(rows.size());
                for (const auto& row : rows) {
                    capture.row(row.id, row.side);
                    for (std::size_t i = 0; i < row.observed.size(); ++i) capture.row(row.observed[i], row.contributions[i]);
                }
            }
        } else {
            const auto tape = prepare_opening_prestate(events, plan, 0, true);
            const auto prepared = prepare_opening_candidate_stock(events, plan, 0, options.candidate, residual, tape.get());
            S2cRunResult::Timing time;
            const auto bbo = timed(time, [&] {
                return opening_bbo_matches(events, plan, 0, options.candidate, residual, options.impact_response,
                    options.bbo_penalty, options.chain.horizon_ns, {}, prepared.get(), &slots, tape.get());
            });
            result.bbo.wall_seconds += time.wall_seconds;
            result.bbo.cpu_seconds += time.cpu_seconds;
            result.bbo_enumerated += bbo.enumerated_candidates;
            result.bbo_scored += bbo.scored_candidates;
            result.bbo_edges += bbo.retained_edges[0] + bbo.retained_edges[1];
            result.bbo_matches += bbo.rows.size();
            if (verify) {
                capture.row(bbo.rows.size(), bbo.transitions, bbo.enumerated_candidates, bbo.scored_candidates);
                for (const auto& row : bbo.rows) {
                    capture.row(row.factor, row.event_sequence, row.side, row.old_id, row.new_id, row.action_time,
                        row.action_sequence, row.new_time, row.new_sequence, row.score);
                }
            }
        }
        check_permits(slots, permits);
    }
    if (result.bbo_matches == 0) throw std::logic_error("ordinary fixture produced no BBO matches");
}

std::int64_t peak_rss_kib() {
    std::ifstream status("/proc/self/status");
    for (std::string name; status >> name;) {
        if (name == "VmHWM:") {
            std::int64_t kib = 0;
            status >> kib;
            return kib;
        }
        std::getline(status, name);
    }
    throw std::runtime_error("process VmHWM unavailable");
}

}  // namespace

extern "C" __attribute__((visibility("default")))
void run_s4a_case(int shape, int permits, bool verify, S2cRunResult& result, std::vector<s4a::Edge>& edges) {
    result = {};
    const auto kib_reset = [&] {
        std::ofstream reset("/proc/self/clear_refs");
        reset << '5' << std::flush;
        if (!reset) throw std::runtime_error("process VmHWM reset failed");
    };
    if (!verify) kib_reset();
    s4a::audit = verify ? &edges : nullptr;
    s4a::audit_stock = 0;
    try {
        if (shape == 0) run_s2c_skewed_bbo(permits, (2LL << 30) + (64LL << 20), verify, result);
        else if (shape == 1) run_s2c_heavy_full(permits, verify, result);
        else ordinary(shape == 3, shape == 4, permits, verify, result);
    } catch (...) {
        s4a::audit = nullptr;
        throw;
    }
    s4a::audit = nullptr;
    if (!verify) result.max_rss_kib = peak_rss_kib();
    if (verify) std::sort(edges.begin(), edges.end());
}
