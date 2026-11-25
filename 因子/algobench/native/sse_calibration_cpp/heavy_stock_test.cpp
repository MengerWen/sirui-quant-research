#include "calibration.hpp"
#include "../szse_calibration_cpp/graph_pool.hpp"

#include <chrono>
#include <ctime>
#include <iostream>

#ifdef SSE_CALIBRATION_BASELINE
namespace sse_calibration {
Json kernel_observations(const StockDay&, const Evaluation&);
}
#endif

namespace {
using namespace sse_calibration;
using Clock = std::chrono::steady_clock;
using sse340::second;

void require(bool good, const char* message) {
    if (!good) throw std::runtime_error(message);
}

template<class Run>
Json measure(const char* name, int workers, const Run& run) {
    const auto started = Clock::now();
    const auto cpu = std::clock();
    auto result = run();
    const auto core = static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC;
    const auto wall = std::chrono::duration<double>(Clock::now() - started).count();
    std::cout << name << " threads=" << workers << " wall=" << wall << " core=" << core
        << " sha256=" << hash(result) << std::endl;
    return result;
}

struct Fixture {
    StockDay day{"2025-07-16", "600930", {}, 100, sse340::Window(0), {}};
    std::vector<sse340::PublicOrder> orders;
    std::vector<sse340::Lifecycle> lives;
    sse340::ActionState state{};
    std::optional<Evaluation> eval;

    Fixture(Integer retreats, Integer replacements, Integer quotes)
        : orders(retreats + replacements), lives(retreats + replacements) {
        using namespace sse340;
        const auto start = day.window.start;
        day.replay.events.resize(quotes);
        day.replay.states.resize(2 * quotes);
        day.replay.children.resize(retreats);
        state.qty_ahead = 25;
        state.reference_complete = true;
        state.before.sides[0].levels[0] = {99'500, 100};
        state.before.sides[1].levels[0] = {100'900, 120};
        for (Integer i = 0; i < quotes; ++i) {
            auto& item = day.replay.events[i];
            item.event.kind = Kind::trade;
            item.event.seq = i + 1;
            item.event.ts = start + 100'000 * (i + 1);
            item.event.price = 100'000 + (i % 5) * 100;
            item.event.qty = 100 + i % 5;
            item.event.bid = 500'000 + i;
            item.event.ask = 600'000 + i;
            item.vendor_side = i % 2 ? Side::sell : Side::buy;
            auto& action = day.replay.states[2 * i];
            action = state;
            action.event_pos = i;
            action.ts = item.event.ts;
            action.before.sides[1].levels[0].price += i % 2 ? 100 : 0;
            action.after = action.before;
            day.replay.states[2 * i + 1] = action;
        }
        for (Integer i = 0; i < retreats; ++i)
            day.replay.children[i] = {quotes / 2 + i % (quotes / 4), 110, 10, Leg::trade_bid};
        eval.emplace(day);
        auto& stock = eval->candidates;
        for (Integer i = 0; i < retreats + replacements; ++i) {
            auto& life = lives[i];
            life.order_id = i + 1;
            life.submit_ts = start + (i < retreats ? i * 10 : 100'000 * quotes + (i - retreats) * 100);
            life.submit_seq = i < retreats ? 1 : quotes + i;
            life.price = i < retreats ? 99'800 + i % 3 * 100 : 99'800 + i % 13 * 100;
            life.quantity = 100 + i % 5;
            life.count_eligible = true;
            life.terminal_ts = day.window.end;
            const bool visible = i < retreats || i % 4 != 0;
            life.visible_has_add = visible;
            life.visible_initial_quantity = life.quantity;
            orders[i].add_source = visible ? 1 : absent;
            stock.orders.push_back({&life, &orders[i], &state, Side::buy, false});
            if (i < retreats) {
                life.child_begin = i;
                life.child_end = i + 1;
                stock.retreats.push_back({static_cast<std::size_t>(i), quotes + i,
                    start + 100'000 * quotes + i * 60, 100, 108, &state});
            } else stock.replacement_axes[0].push_back(i);
        }
        stock.children = day.replay.children;
    }
};

std::array<Json, 3> run(const Fixture& fixture, int workers) {
    constexpr auto memory = 512LL << 20;
    sse340::OpeningWorkerSlots slots(workers - 1);
    const sse340::OpeningScoreResources resources{memory, &slots};
    const auto& d = fixture.day;
    const auto& eval = *fixture.eval;
    const Scales scales{.15, 7'000, .45, 2.0, 2.0, 1.0};
    const StageParameters params{scales, 3.11, 3.11, 24.0, .55, INT32_MAX, INT32_MAX};
    std::array<Json, 3> values{
        measure("kernel", workers, [&] {
#ifdef SSE_CALIBRATION_BASELINE
            return kernel_observations(d, eval);
#else
            return kernel_observations(d, eval, resources);
#endif
        }),
        measure("structural", workers, [&] {
            const auto outputs = structural_observations(d, eval, scales, resources);
            const auto& bbo = outputs.at("lambda42.best_R");
            require(!bbo.empty() && std::ranges::any_of(bbo, [](double x) { return x > 0; }),
                "structural fixture lacks positive BBO observations");
            return Json(outputs);
        }),
        measure("cost_and_match", workers, [&] {
            Json cost_audit, match_audit;
            Observations cost, match;
#ifdef SSE_CALIBRATION_BASELINE
            cost = f40_observations(d, eval, params, 2, resources, cost_audit, true);
            match = f40_observations(d, eval, params, 3, resources, match_audit, true);
#else
            szse_calibration::GraphPool pool(memory, memory);
            match = admitted_f40_observations(d, eval, params, pool, &slots, match_audit, true, &cost, &cost_audit);
#endif
            require(cost_audit.at("candidates").get<Integer>() > 0 && match_audit.at("matches").get<Integer>() > 0,
                "F40 fixture lacks candidate or matched edges");
            return Json::array({cost, match, cost_audit, match_audit});
        })
    };
    sse340::OpeningWorkerLease returned(&slots, workers - 1);
    require(returned.count() == workers, "stock observations leaked worker slots");
    return values;
}

#ifndef SSE_CALIBRATION_BASELINE
void graph_admission() {
    constexpr std::uint64_t gib = 1ULL << 30;
    szse_calibration::GraphPool pool(66 * gib, 66 * gib);
    const auto bytes = szse_calibration::f40_reservation(pool, 150'000, 2'000'000'000);
    require(bytes > 40 * gib && bytes <= 66 * gib, "heavy F40 reservation did not expand");
    for (int pass = 0; pass < 2; ++pass) {
        const auto lease = pool.acquire(bytes, nullptr);
        require(pool.metrics()["largest_stock_reservation_bytes"] == bytes, "heavy F40 reservation did not fit");
    }
}
#endif
}

int main(int argc, char**) {
    try {
        const bool heavy = argc > 1;
        const Fixture fixture(heavy ? 1024 : 512, heavy ? 1536 : 640, heavy ? 2048 : 1024);
        const auto one = run(fixture, 1);
#ifdef SSE_CALIBRATION_BASELINE
        run(fixture, 16);
        (void)one;
#else
        const std::array baseline{
            "40d18a1ea6942f16fca4307a8b9cda9299e9bfbbd270cc01700a5c93ee9d9503",
            "1e9964f9d86ee278c06de963bc5129177897c6eaecbb329533d99e8348853e2f",
            "dd9bcb9a88fcb3b47ef494df477f8277898ad269482db25bffadafb7f6fe3e4f"};
        if (!heavy)
            for (std::size_t i = 0; i < baseline.size(); ++i)
                require(hash(one[i]) == baseline[i], "stock observations differ from the frozen baseline");
        for (const int workers : {4, 16}) {
            const auto actual = run(fixture, workers);
            for (std::size_t i = 0; i < actual.size(); ++i)
                require(hash(actual[i]) == hash(one[i]), "parallel stock observations differ at binary64 precision");
        }
        graph_admission();
#endif
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
