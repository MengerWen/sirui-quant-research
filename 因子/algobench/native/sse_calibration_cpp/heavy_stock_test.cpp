#include "calibration.hpp"
#include "f40_solve.hpp"
#include "stock_schedule.hpp"
#include "test_connected_assignment.hpp"
#include "../kernels/f40_assignment/f40_assignment_v1.hpp"
#include "../szse_calibration_cpp/graph_pool.hpp"
#include "../szse_calibration_cpp/stock_pipeline.hpp"

#include <arrow/api.h>

#include <chrono>
#include <barrier>
#include <ctime>
#include <iostream>
#include <latch>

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

    Fixture(Integer retreats, Integer replacements, Integer quotes, bool replacement_first = false)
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
            if (replacement_first && i >= retreats)
                life.submit_seq = quotes + i - retreats + 1;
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
                const auto sequence = replacement_first ? quotes + replacements + i + 1 : quotes + i;
                const auto delay = replacement_first ? replacements * 100 + 100 : 0;
                stock.retreats.push_back({static_cast<std::size_t>(i), sequence,
                    start + 100'000 * quotes + delay + i * 60, 100, 108, &state});
            } else stock.replacement_axes[0].push_back(i);
        }
        stock.children = day.replay.children;
    }
};

#ifndef SSE_CALIBRATION_BASELINE
void check_assignment_contention(int workers, int giants, int source_slots = 0) {
    using namespace std::chrono_literals;
    constexpr auto rows = 4096;
    const auto graph = f40_test::connected_graph(0, rows);
    const f40_assignment::CsrView view{graph.offsets, graph.indices, graph.weights};
    StockWorkerSlots slots(workers, source_slots, source_slots);
    const auto active = workers - source_slots;
    std::barrier saturated(active + 1);
    std::latch release_ordinary(1);
    std::vector<std::jthread> stocks;
    std::vector<int> counts(giants, 1);
    std::vector<std::vector<Integer>> selections(giants, std::vector<Integer>(rows, -1));
    std::vector<std::future<void>> solved;
    for (int i = 0; i < active - giants; ++i) {
        stocks.emplace_back([&] {
            slots.acquire();
            saturated.arrive_and_wait();
            release_ordinary.wait();
            slots.release();
        });
    }
    for (int i = 0; i < giants; ++i) {
        solved.push_back(std::async(std::launch::async, [&, i] {
            slots.acquire();
            saturated.arrive_and_wait();
            {
                const StockWorkerSlots::F40Lease lease(slots, f40_assignment::maximum_workers - 1);
                counts[i] = lease.count();
                f40_assignment::solve_v1(view, graph.columns, f40_test::penalty, selections[i], counts[i]);
            }
            slots.release();
        }));
    }
    saturated.arrive_and_wait();
    // 普通股只在求解开始等待保底工位后离场，测试无需假定线程启动耗时。
    const auto deadline = Clock::now() + 5s;
    while (!slots.collecting_f40_workers() && solved.front().wait_for(1ms) != std::future_status::ready
            && Clock::now() < deadline) {}
    const auto queued = slots.collecting_f40_workers();
    release_ordinary.count_down();
    for (auto& finished : solved) finished.get();
    stocks.clear();
    require(queued, "large F40 assignment did not wait for occupied worker slots");
    sse340::OpeningWorkerLease returned(&slots, active);
    require(returned.count() == active + 1, "F40 assignment leaked a worker slot");
    const auto expected = std::min(active, 1 + workers * 3 / 4);
    for (int i = 0; i < giants; ++i) {
        std::cout << "assignment contention workers=" << workers << " giants=" << giants
            << " maximum_assignment_workers=" << counts[i] << " sha256=" << hash(selections[i]) << std::endl;
        require(counts[i] >= expected, "large F40 assignment started without its worker floor");
    }
    require(selections.front() == selections.back(), "concurrent F40 assignments selected different columns");
}

void check_staged_assignment_contention() {
    using namespace sse340;
    using namespace std::chrono_literals;
    constexpr auto rows = 4096;
    std::vector<Lifecycle> lives(6500);
    std::vector<F40Episode> episodes;
    OpeningCandidateStock stock{Window(0), {}, {}, {}, {}, {}, {}, {}};
    for (std::size_t i = 0; i < lives.size(); ++i) {
        auto& life = lives[i];
        life.order_id = i + 1;
        life.submit_seq = 4 * i + 4;
        life.submit_ts = 100 * i + 100;
        life.price = 10'000;
        life.quantity = 100;
        life.count_eligible = true;
        stock.orders.push_back({&life, nullptr, nullptr, Side::buy, false});
        if (i < rows) episodes.push_back({i, life.price, life.submit_ts - 1, life.submit_seq - 1, 100.0});
    }
    const F40CandidateOptions options{second, 9200, 10, .15, 1e6, 2, 1, .5, 100.0, true};
    constexpr auto memory = 512ULL << 20;
    szse_calibration::GraphPool pool(memory, memory);
    StockWorkerSlots slots(16);
    slots.acquire();
    sse340::OpeningWorkerLease ordinary(&slots, 15);
    require(ordinary.count() == 16, "could not occupy every ordinary stock permit");
    auto matching = std::async(std::launch::async, [&] {
        return match_f40_staged(stock, episodes, options, pool, &slots, {}, nullptr, &slots);
    });
    const auto deadline = Clock::now() + 5s;
    while (!slots.collecting_f40_workers() && matching.wait_for(1ms) != std::future_status::ready
            && Clock::now() < deadline) {}
    const auto finished_without_drain = !slots.collecting_f40_workers()
        && matching.wait_for(0ms) == std::future_status::ready;
    ordinary.release();
    const auto result = matching.get();
    require(finished_without_drain && result.maximum_component_edges >= f40_assignment::parallel_priced_threshold
        && result.maximum_component_edges < f40_graph::giant_component_edges
        && result.maximum_assignment_workers == 1 && result.selected.size() == rows,
        "medium staged F40 did not finish while the other stock permits were occupied");
    const OpeningWorkerLease returned(&slots, 15);
    require(returned.count() == 16, "staged F40 leaked a helper permit");
}

void check_giant_graph_coexistence() {
    StockWorkerSlots slots(16);
    slots.acquire();
    {
        const auto giant = slots.try_lock_giant_graph();
        require(giant.owns_lock(), "first giant graph was not admitted");
        const StockWorkerSlots::F40Lease solver(slots, f40_graph::giant_solver_helpers);
        require(solver.count() > 1, "giant graph lost parallel pricing");
        auto ordinary = std::async(std::launch::async, [&] {
            const auto another_giant = slots.try_lock_giant_graph();
            int admitted = 0;
            while (slots.try_dispatch()) ++admitted;
            if (admitted) slots.release(admitted);
            require(!another_giant.owns_lock(), "two giant graphs were admitted concurrently");
            return admitted;
        });
        require(ordinary.get() >= 10, "giant solver drained the stock pipeline");
    }
    slots.release();
    const auto next = slots.try_lock_giant_graph();
    const opening_cpp::OpeningWorkerLease returned(&slots, 16);
    require(next.owns_lock() && returned.count() == 17, "giant graph did not return admission or worker permits");
}

Json observe(const Fixture& fixture, int workers, bool kernel, Integer memory = 512LL << 20) {
    sse340::OpeningWorkerSlots slots(workers - 1);
    const sse340::OpeningScoreResources resources{memory, &slots};
    const auto& day = fixture.day;
    const auto& eval = *fixture.eval;
    if (kernel) return kernel_observations(day, eval, resources);
    const Scales scales{.15, 7'000, .45, 2.0, 2.0, 1.0};
    const auto outputs = structural_observations(day, eval, scales, resources);
    for (const auto* name : {"lambda42.best_R", "lambda42_act"})
        require(std::ranges::count_if(outputs.at(name), [](double value) { return value > 0; }) > 32,
                "replacement-first fixture lacks positive BBO support across multiple tiles");
    return Json(outputs);
}
#endif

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

void graph_abba(unsigned days, unsigned workers) {
    using namespace sse340;
    constexpr auto capacity = 64ULL << 20;
    constexpr std::size_t count = 24'576;
    constexpr std::size_t stocks = 16;
    std::vector<Lifecycle> lives(count);
    std::vector<F40Episode> episodes;
    OpeningCandidateStock stock{Window(0), {}, {}, {}, {}, {}, {}, {}};
    for (std::size_t i = 0; i < count; ++i) {
        auto& life = lives[i];
        life.order_id = i + 1;
        life.submit_seq = 4 * i + 4;
        life.submit_ts = 100 * i + 100;
        life.price = 10'000;
        life.quantity = 100;
        life.count_eligible = true;
        stock.orders.push_back({&life, nullptr, nullptr, i < count / 2 ? Side::buy : Side::sell, false});
        episodes.push_back({i, life.price, life.submit_ts - 1, life.submit_seq - 1, 100.0});
    }
    const F40CandidateOptions options{second, 850, 10, .15, 100.0, 2, 1, .995, 100.0, true};
    const auto old_bytes = f40_graph_reservation(stock, episodes, options, capacity);
    require(old_bytes == Integer(capacity), "W8 estimate did not reproduce the whole-pool reservation");
    std::string expected;
    for (const bool candidate : {false, true, true, false}) {
        szse_calibration::GraphPool pool(capacity, capacity);
        const auto begin = Clock::now();
        const auto cpu = std::clock();
        std::vector<std::array<std::string, stocks>> bits(days);
        std::vector<std::array<F40GraphStages, stocks>> stages(days);
        using Interval = std::pair<Clock::time_point, Clock::time_point>;
        std::vector<std::array<Interval, stocks>> intervals(days);
        const auto work = [&](std::size_t day, std::size_t ordinal, auto* slots) {
            const auto matching = [&] {
                auto& [start, end] = intervals[day][ordinal];
                start = Clock::now();
                if (candidate) {
                    auto result = match_f40_staged(stock, episodes, options, pool, slots, {}, &stages[day][ordinal]);
                    end = Clock::now();
                    return result;
                }
                const auto bytes = f40_graph_reservation(stock, episodes, options, capacity);
                const auto lease = pool.acquire(bytes, slots);
                auto result = match_f40_opening_with_cost(stock, episodes, options, bytes, slots, {});
                end = Clock::now();
                return result;
            }();
            require(matching.selected.size() == count, "graph fixture lost F40 edges");
            std::string encoded;
            encoded.reserve(count * 3 * sizeof(std::uint64_t));
            for (const auto& edge : matching.selected) {
                const std::array value{std::uint64_t(edge.episode), std::uint64_t(edge.replacement),
                    std::bit_cast<std::uint64_t>(edge.weight)};
                encoded.append(reinterpret_cast<const char*>(value.data()), sizeof(value));
            }
            bits[day][ordinal] = feed::sha256(encoded);
        };
        CalibrationSchedule<std::size_t, decltype(work)> pipeline(workers, 0, 128, days, work);
        std::jthread producer([&] {
            try {
                for (std::size_t day = 0; day < days; ++day)
                    pipeline.read_day(day, [&](auto) {
                        for (std::size_t i = 0; i < stocks; ++i) pipeline.submit(day, i, 1, 1, i == 0);
                    });
            } catch (...) {
                pipeline.fail(std::current_exception());
            }
        });
        for (std::size_t day = 0; day < days; ++day) pipeline.reduce_day(day, [](auto&) {});
        producer.join();
        pipeline.finish();
        const auto graph_metrics = pool.metrics();
        // A completed graph batch must return the entire pool.
        const auto recycled = pool.acquire(capacity, nullptr);
        const auto wall = std::chrono::duration<double>(Clock::now() - begin).count();
        const auto core = static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC;
        std::vector<std::tuple<Clock::time_point, std::size_t, int>> endpoints;
        for (std::size_t day = 0; day < days; ++day)
            for (const auto& [start, end] : intervals[day]) {
                endpoints.emplace_back(start, day, 1);
                endpoints.emplace_back(end, day, -1);
            }
        std::ranges::sort(endpoints);
        std::vector<int> active(days);
        Clock::duration match_overlap{};
        auto previous = std::get<0>(endpoints.front());
        for (const auto& [at, day, change] : endpoints) {
            if (std::ranges::count_if(active, [](int count) { return count > 0; }) > 1)
                match_overlap += at - previous;
            previous = at;
            active[day] += change;
        }
        const auto digest = hash(bits);
        if (expected.empty()) expected = digest;
        require(expected == digest, "admission changed the selected F40 identities or binary64 weights");
        std::uint64_t solve_peak = 0;
        for (const auto& day : stages)
            for (const auto& phase : day) {
                if (candidate) require(phase.fill_peak < capacity / 2 && phase.returned_at_csr > 0
                        && phase.solve_peak > 0 && phase.returned_at_solve >= phase.solve_peak,
                    "counted graph did not return scan scratch after CSR or the lease after solving");
                solve_peak = std::max(solve_peak, phase.solve_peak);
            }
        std::cout << "graph days=" << days << " threads=" << workers << " arm=" << (candidate ? 'B' : 'A')
            << " wall=" << wall << " cpu=" << core << " effective=" << core / wall
            << " match_call_overlap=" << std::chrono::duration<double>(match_overlap).count()
            << " stock_overlap=" << pipeline.overlap_seconds()
            << " graph_bytes=" << graph_metrics.at("peak_admitted_bytes")
            << " stock_bytes=" << graph_metrics.at("largest_stock_reservation_bytes")
            << " solve_bytes=" << solve_peak << " sha256=" << digest << '\n';
    }
}

void check_input_order() {
    using namespace std::chrono;
    constexpr Integer rows = 520;
    const auto open = duration_cast<nanoseconds>((sys_days{year{2024}/7/22} + hours{9} + minutes{30})
        .time_since_epoch()).count();
    const Json phase{{"phase", "window"}, {"open", "09:30:00"}, {"window_seconds", 300}};
    const auto make_array = [](auto result) {
        if (!result.ok()) throw std::runtime_error(result.status().ToString());
        return std::move(result).ValueUnsafe();
    };
    const auto order_schema = feed::schema_for(
        {"seq", "channel_no", "code", "qty", "data_time", "side", "price", "order_id", "ord_type"});
    const auto orders = [&](bool swap_equal, bool reverse, bool conflict = false) {
        arrow::Int64Builder sequence, id;
        arrow::StringBuilder code;
        for (Integer i = 0; i <= rows; ++i) {
            const auto seq = reverse ? std::max<Integer>(1, rows - i) : std::max<Integer>(1, i);
            const bool suffix = i == (reverse ? rows : Integer{swap_equal});
            if (!sequence.Append(seq).ok() || !id.Append(conflict && suffix ? rows + 1 : seq).ok()
                    || !code.Append(suffix ? "600839.SH" : "600839").ok())
                throw std::runtime_error("cannot build input-order fixture");
        }
        const auto scalar = [&](const auto& value) { return make_array(arrow::MakeArrayFromScalar(value, rows + 1)); };
        return arrow::Table::Make(order_schema, std::vector<std::shared_ptr<arrow::Array>>{
            make_array(sequence.Finish()), scalar(arrow::Int32Scalar(1)), make_array(code.Finish()),
            scalar(arrow::Int64Scalar(100)), scalar(arrow::TimestampScalar(open, arrow::TimeUnit::NANO)),
            scalar(arrow::StringScalar("B")), scalar(arrow::DoubleScalar(10.0)),
            make_array(id.Finish()), scalar(arrow::StringScalar("L"))});
    };
    const auto empty = [&](const std::vector<std::string>& names) {
        auto schema = feed::schema_for(names);
        std::vector<std::shared_ptr<arrow::Array>> columns;
        for (const auto& field : schema->fields())
            columns.push_back(make_array(arrow::MakeArrayOfNull(field->type(), 0)));
        return feed::StockTable{arrow::Table::Make(schema, std::move(columns)), {}, true};
    };
    feed::Stock stock{"2024-07-22", "600839", {
        {"order", {orders(false, false), {}}},
        {"trade", empty({"seq", "channel_no", "code", "qty", "data_time", "side", "price", "bid_id", "ask_id"})},
        {"cancel", empty({"seq", "channel_no", "code", "qty", "data_time", "side", "order_id"})}}};
    ChannelClocks clocks;
    auto& axis = clocks[1].observed;
    axis.resize(rows);
    std::iota(axis.begin(), axis.end(), 1);
    const auto first = normalize(stock, phase, clocks, 100);
    require(first.replay.events.size() == rows, "equal native events did not collapse");
    for (const bool reverse : {false, true}) {
        stock.tables.at("order").table = orders(true, reverse);
        const auto reordered = normalize(stock, phase, clocks, 100);
        require(reordered.input_sha == feed::sse_input_sha256(stock, phase)
            && reordered.input_sha != first.input_sha, "input identity lost Arrow row order");
        require(std::ranges::equal(first.replay.events, reordered.replay.events,
            [](const auto& a, const auto& b) {
                return a.event == b.event && a.vendor_side == b.vendor_side
                    && a.source_pos == b.source_pos && a.logical_birth == b.logical_birth;
            }), "equal-key or unordered input changed the canonical replay");
    }
    stock.tables.at("order").table = orders(true, false, true);
    try {
        (void)normalize(stock, phase, clocks, 100);
    } catch (const std::invalid_argument& error) {
        require(std::string_view(error.what()) == "conflicting native source sequence",
                "unordered source rejected for the wrong reason");
        return;
    }
    throw std::runtime_error("conflicting equal-key event was admitted");
}

void check_date_lookahead() {
    using namespace std::chrono_literals;
    std::promise<void> first_date, third_date;
    auto started = first_date.get_future();
    auto reached = third_date.get_future();
    const auto work = [&](std::size_t date, std::size_t input, auto*) {
        require(input == date, "work was dispatched under the wrong date");
        if (date == 0) {
            first_date.set_value();
            require(reached.wait_for(5s) == std::future_status::ready, "third date starved behind the first stock");
        }
        if (date == 2) {
            require(started.wait_for(5s) == std::future_status::ready, "first date stock did not start");
            third_date.set_value();
        }
    };
    CalibrationSchedule<std::size_t, decltype(work)> pipeline(4, 1, 3, 4, work);
    std::jthread source([&] {
        try {
            for (std::size_t date = 0; date < 4; ++date) {
                pipeline.read_day(date, [&](auto) {
                    pipeline.submit(date, date, 1, 1, false);
                });
            }
        } catch (...) {
            pipeline.fail(std::current_exception());
        }
    });
    unsigned reduced = 0;
    try {
        for (std::size_t date = 0; date < 4; ++date) {
            pipeline.reduce_day(date, [&](auto&) {
                require(date == reduced++, "date reduction order differs");
            });
        }
    } catch (...) {
        pipeline.fail(std::current_exception());
        throw;
    }
    source.join();
    require(pipeline.finish() <= 3 && pipeline.overlap_seconds() > 0, "date overlap or input admission differs");
}

void check_third_date_prefetch() {
    using namespace std::chrono_literals;
    std::promise<void> third_read;
    const auto admitted = third_read.get_future().share();
    std::atomic_int resident{0};
    const auto work = [&](std::size_t date, int, auto*) {
        if (date < 2 && admitted.wait_for(5s) != std::future_status::ready)
            throw std::runtime_error("third day fetch waited for ordinary stocks to drain");
    };
    CalibrationSchedule<int, decltype(work)> pipeline(4, 0, 32, 4, work);
    std::jthread reader([&] {
        try {
            for (std::size_t date = 0; date < 4; ++date) {
                pipeline.read_day(date, [&](auto) {
                    require(++resident <= 3, "more than three days of supports were admitted");
                    if (date == 2) third_read.set_value();
                    for (int stock = 0; stock < 8; ++stock)
                        pipeline.submit(date, stock, 1, 1, false);
                });
            }
        } catch (...) {
            pipeline.fail(std::current_exception());
        }
    });
    for (std::size_t date = 0; date < 4; ++date)
        pipeline.reduce_day(date, [&](auto&) { --resident; });
    reader.join();
    require(pipeline.finish() <= 32 && resident == 0, "date admission did not return its budget");
}

void check_deferred_support() {
    using namespace std::chrono_literals;
    StockWorkerSlots slots(4, 0, 3);
    slots.acquire();
    std::promise<void> started;
    auto support = started.get_future();
    run_stock_tasks(&slots, StockTaskMode::deferred, [&] { started.set_value(); }, [&](const std::function<void()>& start) {
        start();
        start();
        slots.release(3);
        require(support.wait_for(5s) == std::future_status::ready,
            "large-stock support waited for matching after permits became free");
    });

    StockWorkerSlots full(2, 0, 1);
    full.acquire();
    bool ran = false;
    run_stock_tasks(&full, StockTaskMode::deferred, [&] { ran = true; }, [&](const std::function<void()>&) {
        require(!ran, "short matching launched a deferred support task");
    });
    require(ran, "short matching lost its support");
    ran = false;
    try {
        run_stock_tasks(&full, StockTaskMode::deferred, [&] { ran = true; }, [](const std::function<void()>& start) {
            start();
            throw std::range_error("matching failed");
        });
    } catch (const std::range_error&) {
        require(ran, "matching failure did not join the pending support task");
        return;
    }
    throw std::runtime_error("matching failure was not propagated");
}

f40_test::Graph handoff_graph(bool july) {
    using f40_test::Index;
    const Index rows = july ? 187'000 : 35'844;
    const Index columns = july ? 434'541 : 74'088;
    const Index width = july ? 1'070 : 1'102;
    constexpr Index group_size = 132;
    f40_test::Graph graph{columns, {0}, {}, {}};
    graph.indices.reserve(rows * width);
    graph.weights.reserve(rows * width);
    for (Index row = 0; row < rows; ++row) {
        const auto first = (row / group_size) * (columns - width) / ((rows - 1) / group_size + 1);
        const auto target = first + width / 2;
        const auto rank = row % group_size;
        for (auto column = first; column < first + width; ++column) {
            const auto delta = column - target;
            const auto primary = 2 * std::abs(delta) + (delta < 0);
            const auto secondary = (delta - rank) * (delta - rank);
            graph.edge(column, .875 - std::ldexp(static_cast<double>((primary << 15) + secondary), -29));
        }
        graph.end_row();
    }
    return graph;
}

void stock_handoff_shape(bool july, bool deferred) {
    constexpr unsigned workers = 16, source = 3, seeds = workers - source - 1;
    const std::size_t days = july ? 3 : 1, stocks = july ? 2275 : 2257, heavy_day = july ? 1 : 0;
    // 七月保留最大分量的真实行列数，缩窄每行以适配本地内存。
    const auto graph = handoff_graph(july);
    std::vector<f40_test::Index> selected(graph.offsets.size() - 1);
    std::vector<std::vector<std::uint64_t>> output(days, std::vector<std::uint64_t>(stocks));
    std::vector<std::uint64_t> supports(july ? 896 : 192);
    std::latch occupied(seeds), matching(1);
    std::atomic_bool solving{false};
    std::atomic_size_t ordinary_during_solve{0};
    const auto spin = [](std::uint64_t value, int count) {
        for (int i = 0; i < count; ++i) {
            value ^= value >> 9;
            value *= 0x9e3779b97f4a7c15ULL;
            value ^= value << 13;
        }
        return value;
    };
    Clock::time_point solve_start, solve_end, support_start, support_end;
    double solve_cores = 0;
    const auto work = [&](std::size_t day, std::size_t stock, StockWorkerSlots* slots) {
        if (day == heavy_day && stock < seeds) {
            occupied.count_down();
            matching.wait();
        }
        if (day != heavy_day || stock != seeds) {
            output[day][stock] = spin(1 + day * stocks + stock, july ? 2'500'000 : 1'500'000);
            if (solving.load(std::memory_order_relaxed)) ++ordinary_during_solve;
            return;
        }
        const auto support = [&] {
            support_start = Clock::now();
            opening_cpp::OpeningWorkerLease lease(slots, 0);
            opening_cpp::score_opening_blocks(supports.size(), lease, workers, [&](int, std::size_t block) {
                supports[block] = spin(block + 1, july ? 30'000'000 : 9'000'000);
            });
            support_end = Clock::now();
        };
        const auto match = [&](const std::function<void()>& before_long_assignment) {
            if (before_long_assignment) before_long_assignment();
            solve_start = Clock::now();
            const auto cpu = std::clock();
            solving.store(true, std::memory_order_relaxed);
            matching.count_down();
            const auto solve = [&](int count) {
                const auto method = f40_assignment::solve_v1({graph.offsets, graph.indices, graph.weights},
                    graph.columns, f40_test::penalty, selected, count);
                require(method == f40_assignment::SolveMethod::priced, "handoff fixture did not reach pricing");
            };
            if (july) {
                const auto graph_turn = slots->try_lock_giant_graph();
                require(graph_turn.owns_lock(), "handoff fixture did not admit the giant graph");
                const StockWorkerSlots::F40Lease lease(*slots, f40_graph::giant_solver_helpers);
                solve(lease.count());
            } else {
                solve(1);
            }
            solving.store(false, std::memory_order_relaxed);
            solve_end = Clock::now();
            solve_cores = static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC;
        };
        run_stock_tasks(slots, deferred ? StockTaskMode::deferred : StockTaskMode::opportunistic, support, match);
    };
    const auto start = Clock::now();
    const auto cpu = std::clock();
    CalibrationSchedule<std::size_t, decltype(work)> pipeline(workers, source, 12ULL << 30, days, work);
    std::jthread reader([&] {
        try {
            for (std::size_t day = 0; day < days; ++day) {
                pipeline.read_day(day, [&](auto) {
                    const auto submit = [&](std::size_t stock, bool first) {
                        pipeline.submit(day, stock, 1ULL << 20, first ? 1'000'000 : 4'000, first, 8ULL << 20);
                    };
                    std::size_t next = 0;
                    if (day == heavy_day) {
                        for (; next < seeds; ++next) submit(next, true);
                        occupied.wait();
                        submit(next++, true);
                        matching.wait();
                    }
                    for (; next < stocks; ++next) submit(next, false);
                });
            }
        } catch (...) {
            pipeline.fail(std::current_exception());
        }
    });
    for (std::size_t day = 0; day < days; ++day)
        pipeline.reduce_day(day, [](auto&) {});
    reader.join();
    const auto peak = pipeline.finish();
    const auto wall = std::chrono::duration<double>(Clock::now() - start).count();
    const auto cores = static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC;
    const auto solve = std::chrono::duration<double>(solve_end - solve_start).count();
    const auto overlap = std::max(Clock::duration::zero(),
        std::min(solve_end, support_end) - std::max(solve_start, support_start));
    std::cout << "handoff shape=" << (july ? "july3" : "p75") << " arm=" << (deferred ? 'B' : 'A')
        << " stocks=" << days * stocks << " graph_edges=" << graph.indices.size()
        << " wall=" << wall << " cpu=" << cores << " effective=" << cores / wall
        << " solver_wall=" << solve << " solver_window_effective=" << solve_cores / solve
        << " support_overlap=" << std::chrono::duration<double>(overlap).count()
        << " ordinary_during_solve=" << ordinary_during_solve.load()
        << " cross_day_overlap=" << pipeline.overlap_seconds() << " replay_peak=" << peak
        << " sha256=" << hash(Json::array({output, supports, selected})) << '\n';
}

void pipeline_abba(int tail_repeats, unsigned only_workers) {
    using namespace std::chrono_literals;
    constexpr std::size_t stocks = 16, days = 4;
    constexpr auto workspace = 512ULL << 20;
    constexpr auto capacity = 255ULL << 28;
    const Fixture ordinary(112, 224, 1024), heavy(1024, 2560, 4096);
    constexpr f40_test::Index tail_rows = 16'000;
    const auto tail = f40_test::connected_graph(0, tail_rows);
    const Scales scales{.15, 7'000, .45, 2.0, 2.0, 1.0};
    const StageParameters parameters{scales, 3.11, 3.11, 24.0, .55, INT32_MAX, INT32_MAX};
    {
        std::string expected;
        for (const unsigned workers : {1U, 4U, 16U}) {
            if (only_workers && workers != only_workers) continue;
            for (const bool parallel : {false, true, true, false}) {
                szse_calibration::GraphPool pool(capacity, capacity);
                std::vector<std::array<std::string, stocks>> output(days);
                std::atomic<sse340::OpeningWorkerSlots*> permits{nullptr};
                const auto started = Clock::now();
                double tail_seconds = 0;
                std::array<double, days> admitted{};
                const auto work = [&](std::size_t date, feed::Stock input, auto* slots) {
                    permits.store(slots, std::memory_order_relaxed);
                    const auto position = std::stoul(input.code);
                    const bool outlier = date == 0 && position == 0;
                    const auto& fixture = outlier ? heavy : ordinary;
                    const auto& eval = *fixture.eval;
                    const auto& day = fixture.day;
                    const sse340::OpeningScoreResources resources{workspace, slots};
                    Json kernel, match_audit, cost_audit;
                    Observations structure, match_output, maxima;
                    std::vector<f40_test::Index> tail_assignment;
                    const auto support = [&] {
                        kernel = kernel_observations(day, eval, resources);
                        structure = structural_observations(day, eval, scales, resources);
                    };
                    const auto match = [&](const std::function<void()>&) {
                        match_output = admitted_f40_observations(day, eval, parameters, pool, slots,
                            match_audit, true, &maxima, &cost_audit);
                        if (outlier) {
                            // 常规计分结束后，用重股自己的工位重放 F40 串行分量。
                            tail_assignment.resize(tail_rows);
                            const auto tail_started = Clock::now();
                            for (int repeat = 0; repeat < tail_repeats; ++repeat) {
                                const auto status = pair_sparse_assignment_borrowed64_32(tail_rows,
                                    tail.columns + tail_rows, std::ssize(tail.indices), tail.offsets.data(),
                                    tail.indices.data(), tail.weights.data(), tail_assignment.data(), 0, f40_test::penalty);
                                require(status == 0, "heavy pipeline assignment failed");
                            }
                            tail_seconds = std::chrono::duration<double>(Clock::now() - tail_started).count();
                        }
                    };
                    run_stock_tasks(slots, outlier ? StockTaskMode::opportunistic : StockTaskMode::serial,
                        support, match);
                    output[date][position] = hash(Json::array(
                        {kernel, structure, match_output, match_audit, maxima, cost_audit, tail_assignment}));
                    return std::uint64_t{0};
                };
                const auto cpu = std::clock();
                const auto exercise = [&](auto& pipeline, const auto& reduce) {
                    std::jthread source([&] {
                        try {
                            for (std::size_t date = 0; date < days; ++date) {
                                pipeline.read_day(date, [&](auto) {
                                    admitted[date] = std::chrono::duration<double>(Clock::now() - started).count();
                                    for (std::size_t i = 0; i < stocks; ++i) {
                                        const bool outlier = date == 0 && i == 0;
                                        feed::Stock input;
                                        input.code = std::to_string(i);
                                        pipeline.submit(date, std::move(input), 1, outlier ? 12 : 1, outlier);
                                        if (i % 8 == 7) std::this_thread::sleep_for(2ms);
                                    }
                                });
                            }
                        } catch (...) {
                            pipeline.fail(std::current_exception());
                        }
                    });
                    try {
                        for (std::size_t date = 0; date < days; ++date)
                            reduce(date, [] { std::this_thread::sleep_for(3ms); });
                    } catch (...) {
                        pipeline.fail(std::current_exception());
                        throw;
                    }
                    source.join();
                };
                double overlap = 0;
                const auto source_slots = workers > 1 ? 1 : 0;
                if (parallel) {
                    CalibrationSchedule<feed::Stock, decltype(work)> pipeline(workers, source_slots, 128, days, work);
                    exercise(pipeline, [&](auto date, const auto& consume) {
                        pipeline.reduce_day(date, [&](auto&) { consume(); });
                    });
                    pipeline.finish();
                    overlap = pipeline.overlap_seconds();
                } else {
                    szse_calibration::StockPipeline pipeline(workers, source_slots, 128, days, work);
                    exercise(pipeline, [&](auto date, const auto& consume) {
                        pipeline.drain(date);
                        overlap += pipeline.overlap_seconds(date);
                        auto* slots = permits.load(std::memory_order_relaxed);
                        slots->acquire();
                        const auto permit = std::unique_ptr<sse340::OpeningWorkerSlots, void(*)(sse340::OpeningWorkerSlots*)>(
                            slots, [](auto* value) { value->release(); });
                        pipeline.retire(date);
                        consume();
                    });
                }
                const auto wall = std::chrono::duration<double>(Clock::now() - started).count();
                const auto core = static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC;
                const auto digest = hash(output);
                if (expected.empty()) expected = digest;
                require(digest == expected, "pipeline stock output differs at binary64 precision");
                const auto peak = pool.metrics().at("peak_admitted_bytes").get<std::uint64_t>();
                require(peak > 0 && peak <= capacity, "pipeline graph admission differs");
                std::cout << "pipeline days=" << days << " threads=" << workers << " arm=" << (parallel ? 'B' : 'A')
                    << " wall=" << wall << " cpu=" << core << " effective=" << core / wall << " overlap=" << overlap
                    << " tail=" << tail_seconds << " third_admit=" << admitted[2]
                    << " admitted_bytes=" << peak << " sha256=" << digest << std::endl;
            }
        }
    }
}
#endif
}

int main(int argc, [[maybe_unused]] char** argv) {
    try {
#ifndef SSE_CALIBRATION_BASELINE
        if (argc == 4 && std::string_view(argv[1]) == "--stock-handoff-shape") {
            const std::string_view shape(argv[2]), arm(argv[3]);
            require(shape == "p75" || shape == "july3", "invalid stock handoff shape");
            require(arm == "A" || arm == "B", "invalid stock handoff arm");
            stock_handoff_shape(shape == "july3", arm == "B");
            return 0;
        }
        if (argc == 2 && std::string_view(argv[1]) == "--assignment-contention") {
            check_assignment_contention(16, 1);
            check_assignment_contention(16, 2);
            check_assignment_contention(16, 2, 3);
            check_assignment_contention(4, 2);
            check_staged_assignment_contention();
            check_giant_graph_coexistence();
            return 0;
        }
        if (argc == 4 && (std::string_view(argv[1]) == "--dense-bbo" || std::string_view(argv[1]) == "--wide-kernel")) {
            const auto workers = std::stoi(argv[2]);
            const auto orders = std::stoll(argv[3]);
            require(workers == 1 || workers == 4 || workers == 16, "invalid observation worker count");
            require(orders >= 128 && orders <= 8192, "invalid observation fixture size");
            const auto kernel = std::string_view(argv[1]) == "--wide-kernel";
            const Fixture fixture(orders, orders, kernel ? 128 : orders, true);
            measure(argv[1], workers, [&] { return observe(fixture, workers, kernel); });
            return 0;
        }
        if (argc > 1 && std::string_view(argv[1]) == "--graph-abba") {
            const auto days = argc > 2 ? std::stoul(argv[2]) : 1;
            const auto workers = argc > 3 ? std::stoul(argv[3]) : 16;
            require(days == 1 || days == 3, "invalid graph ABBA date count");
            require(workers == 1 || workers == 4 || workers == 16, "invalid graph ABBA worker count");
            graph_abba(days, workers);
            return 0;
        }
        if (argc > 1 && std::string_view(argv[1]) == "--pipeline-abba") {
            const auto tail_repeats = argc > 2 ? std::stoi(argv[2]) : 2;
            const auto workers = argc > 3 ? std::stoul(argv[3]) : 0;
            require(tail_repeats > 0 && tail_repeats <= 8, "invalid heavy pipeline tail length");
            require(workers == 0 || workers == 1 || workers == 4 || workers == 16, "invalid heavy pipeline worker count");
            pipeline_abba(tail_repeats, workers);
            return 0;
        }
        check_input_order();
        check_date_lookahead();
        check_third_date_prefetch();
        check_deferred_support();
#endif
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
        if (!heavy) {
            check_assignment_contention(16, 1);
            check_assignment_contention(16, 2, 3);
            check_assignment_contention(4, 2);
            check_staged_assignment_contention();
            const Fixture dense(640, 640, 640, true);
            const Fixture wide(640, 640, 128, true);
            constexpr std::string_view bbo = "9afe0ca9f35a670ab025938d4eca3750b8ba4854feebcc212e4a3b4b4eb9c875";
            constexpr std::string_view kernel = "0e64e076a210aa3992c54e07bba24a0352a31dc7af226e96b483deca065571af";
            require(hash(observe(dense, 1, false, 1LL << 20)) == bbo, "low-budget BBO support changed");
            for (const int workers : {1, 4, 16}) {
                require(hash(observe(dense, workers, false)) == bbo, "replacement-first BBO support changed");
                require(hash(observe(wide, workers, true)) == kernel, "wide kernel distances changed");
            }
        }
        graph_admission();
#endif
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
