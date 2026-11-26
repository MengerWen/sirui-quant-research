#include "graph_pool.hpp"
#include "stock_pipeline.hpp"
#include "stream_reductions.hpp"
#include "opening_f40.hpp"

#include <array>
#include <atomic>
#include <bit>
#include <chrono>
#include <iostream>
#include <latch>
#include <numeric>
#include <sys/resource.h>

namespace {
using namespace szse_calibration;
using Clock = std::chrono::steady_clock;

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

template<class Job>
void abba(std::string_view label, const Job& job) {
    std::optional<Json> expected;
    for (const bool optimized : {false, true, true, false}) {
        const auto begin = Clock::now();
        auto result = job(optimized);
        const auto wall = std::chrono::duration<double>(Clock::now() - begin).count();
        if (!expected) expected = result;
        require(*expected == result, "ABBA scientific result changed");
        std::cout << label << ' ' << (optimized ? 'B' : 'A') << ' ' << wall << " s\n";
    }
}

Json pipeline(bool optimized, unsigned workers) {
    constexpr unsigned count = 24;
    constexpr auto source_delay = std::chrono::milliseconds(2);
    constexpr auto score_delay = std::chrono::milliseconds(12);
    std::array<unsigned, count> rows{};
    std::atomic_bool reading = true, overlapped = false;
    const auto score = [&](std::size_t, source::Stock stock, WorkerSlots*) {
        if (reading) overlapped = true;
        const auto i = std::stoul(stock.code);
        std::this_thread::sleep_for(score_delay);
        rows.at(i) = static_cast<unsigned>(i * (i + 1));
        return std::uint64_t{0};
    };
    StockPipeline pool(workers, 1, count * 64, 1, score);
    pool.read_day(0, [&](std::stop_token) {
        std::vector<source::Stock> collected;
        for (unsigned i = 0; i < count; ++i) {
            std::this_thread::sleep_for(source_delay);
            source::Stock stock{"2026-04-21", std::to_string(i), {}};
            if (optimized) pool.submit(0, std::move(stock), 64, i);
            else collected.push_back(std::move(stock));
        }
        reading = false;
        for (auto& stock : collected) pool.submit(0, std::move(stock), 64, 0);
    });
    pool.drain(0);
    require(pool.peak_bytes() <= count * 64, "input queue exceeded byte budget");
    require(overlapped == optimized, "source and scoring overlap differs");
    return rows;
}

Json cross_day(unsigned workers) {
    std::latch tail_started(1), later_started(1);
    std::array<double, 3> observations{};
    StockPipeline pipe(workers, 0, 256, 2, [&](std::size_t day, source::Stock stock, WorkerSlots*) -> std::uint64_t {
        const auto index = std::stoul(stock.code);
        require(day == (index != 0), "stock dispatched to the wrong day");
        if (day == 0) {
            tail_started.count_down();
            if (workers > 1) later_started.wait();
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        } else {
            if (index == 1) later_started.count_down();
        }
        observations.at(index) = static_cast<double>(1 + index) / 7;
        return index == 0 ? 32 : 0;
    });
    std::jthread reader([&] {
        try {
            pipe.read_day(0, [&](std::stop_token) {
                pipe.submit(0, {"2026-04-21", "0", {}}, 128, 1);
                tail_started.wait();
            });
            pipe.read_day(1, [&](std::stop_token) {
                pipe.submit(1, {"2026-04-22", "1", {}}, 64, 10);
                pipe.submit(1, {"2026-04-22", "2", {}}, 64, 100);
            });
        } catch (...) {
            pipe.fail(std::current_exception());
        }
    });
    pipe.drain(0);
    pipe.retire(0);
    pipe.drain(1);
    require(pipe.peak_bytes() <= 256 && pipe.retained_bytes() == 32, "cross-day admission accounting changed");
    require((pipe.overlap_seconds(1) > 0.) == (workers > 1), "cross-day compute overlap differs");
    return {observations.at(0), observations.at(1), observations.at(2)};
}

void fetch_backlog(unsigned workers) {
    constexpr std::size_t day_count = 5, stock_count = 256;
    constexpr std::uint64_t stock_bytes = 32 * 1024;
    constexpr auto input_budget = 2 * stock_count * stock_bytes;
    source::Codes codes;
    for (std::size_t stock = 0; stock < stock_count; ++stock)
        codes.push_back(std::to_string(300001 + stock));
    std::array<std::array<std::uint64_t, stock_count>, day_count> output{};
    std::array<double, day_count> seconds{};
    std::array<std::uint64_t, day_count> queries{};
    std::atomic_bool source_overlapped = false;
    const auto started = Clock::now();
    auto running_day = std::array<std::atomic_uint, day_count>{};
    const source::Fetch fetch = [](const source::Query&, const source::Options&, source::Metrics& m) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
        ++m.queries;
        return source::ReadResult{};
    };
    StockPipeline pipeline(workers, 3, input_budget, day_count,
        [&](std::size_t day, source::Stock stock, WorkerSlots*) {
            ++running_day[day];
            const auto index = std::stoul(stock.code) - 300001;
            std::this_thread::sleep_for(std::chrono::milliseconds(index == 0 ? 65 : 4));
            output[day][index] = (day + 1) * (index + 1);
            --running_day[day];
            return std::uint64_t{0};
        });
    std::jthread reader([&] {
        try {
            for (std::size_t day = 0; day < day_count; ++day) {
                pipeline.read_day(day, [&](std::stop_token stop) {
                    const auto plan = source::Plan::from_json({
                        {"date", "2026-04-" + std::to_string(20 + day)}, {"codes", codes},
                        {"code_range_page_size", 80}, {"adaptive_page_size", false}
                    });
                    source::Options options;
                    options.stop = stop;
                    const auto metrics = source::stream(plan, fetch, [&](source::Stock stock) {
                        if (day && running_day[day - 1]) source_overlapped = true;
                        pipeline.submit(day, std::move(stock), stock_bytes, 1);
                    }, options);
                    seconds[day] = metrics.wall_seconds;
                    queries[day] = metrics.queries;
                });
            }
        } catch (...) {
            pipeline.fail(std::current_exception());
        }
    });
    for (std::size_t day = 0; day < day_count; ++day) {
        pipeline.drain(day);
        pipeline.retire(day);
    }
    reader.join();
    require(pipeline.peak_bytes() <= input_budget, "backlog exceeded its two-day input budget");
    require(std::all_of(queries.begin(), queries.end(), [](auto n) { return n == 12; }),
            "backlog delivery changed the synthetic query coverage");
    for (std::size_t day = 0; day < day_count; ++day)
        for (std::size_t stock = 0; stock < stock_count; ++stock)
            require(output[day][stock] == (day + 1) * (stock + 1), "backlog lost or reordered stock results");
    const auto total = std::accumulate(seconds.begin(), seconds.end(), 0.);
    std::size_t waits = 0;
    for (std::size_t day = 0; day < day_count; ++day) waits += pipeline.input_waits(day);
    std::cout << "fetch backlog " << workers << "T: source " << total << " s / 5 days, overlap "
              << source_overlapped << ", byte waits " << waits << ", wall "
              << std::chrono::duration<double>(Clock::now() - started).count()
              << " s, digest " << hash(Json(output)) << '\n';
    require(source_overlapped, "second source day did not overlap the first day's score tail");
    require(waits == 0, "source waited despite having room for both full days");
}

void graph_budget() {
    GraphPool pool(32 * gib, 24 * gib);
    constexpr std::uint64_t edges = 570'171'361, nodes = 500'000;
    const auto heavy = f40_reservation(pool, nodes, edges);
    require(heavy == 32 * edges + 256 * nodes && heavy > 16 * gib, "extreme F40 reservation differs");
    {
        const auto main = pool.acquire(heavy, nullptr);
        const auto small = pool.acquire(minimum_graph_bytes, nullptr);
        require(pool.metrics().at("peak_admitted_bytes") == heavy + minimum_graph_bytes,
                "shared pool did not fit the heavy and small stocks");
    }
    WorkerSlots slots(1);
    std::latch waiting(1);
    std::atomic_bool admitted = false;
    std::jthread contender;
    {
        const auto all = pool.acquire(24 * gib, nullptr);
        contender = std::jthread([&] {
            slots.acquire();
            waiting.count_down();
            const auto lease = pool.acquire(24 * gib, &slots);
            admitted = true;
            slots.release();
        });
        waiting.wait();
        slots.acquire();
        const bool premature = admitted;
        slots.release();
        require(!premature, "concurrent graphs exceeded the shared pool");
    }
    contender.join();
    require(admitted && pool.metrics().at("peak_admitted_bytes") == 24 * gib, "released graph bytes were not reusable");

    GraphPool staged(4 * minimum_graph_bytes, 3 * minimum_graph_bytes);
    auto graph = staged.acquire(minimum_graph_bytes, nullptr);
    {
        const auto other = staged.acquire(2 * minimum_graph_bytes, nullptr);
        require(!graph.try_grow(3 * minimum_graph_bytes), "growth exceeded the graph pool");
        require(graph.try_grow(2 * minimum_graph_bytes), "growth did not use available bytes");
        graph.shrink(minimum_graph_bytes);
        const auto next = staged.acquire(minimum_graph_bytes, nullptr);
    }
    require(graph.try_grow(3 * minimum_graph_bytes), "growth did not reuse returned bytes");
    require(!graph.try_grow(4 * minimum_graph_bytes), "growth exceeded the per-stock limit");
}

Support sample(std::size_t day) {
    Values values;
    for (std::size_t i = 0; i < 4096; ++i) {
        const auto value = i % 3 == 0 ? static_cast<double>(i + 1) :
            static_cast<double>(1 + i + day * 8192) / 65536;
        values.push_back(value);
        if ((i + day) % 11 == 0) values.push_back(value);
    }
    return stock_support(std::move(values));
}

Json support(bool spill, std::size_t days = 683) {
    constexpr std::array probabilities{0., .01, .05, .5, .75, .99, .999, 1.};
    if (spill) {
        // 空间只能容纳逐日支持，无法同时暂存等大的归并输出。
        const auto disk = days * 4096 * 2 * sizeof(double);
        SupportBudget budget(4096 * 2 * sizeof(double), disk);
        DailySupportRuns runs(budget);
        for (std::size_t i = 0; i < days; ++i) runs.append("support", sample(i));
        auto [values, stats] = runs.finish("support", probabilities);
        require(stats.at("support_count").get<std::size_t>() > days * 2000,
                "exact reduction fixture lost high-cardinality support");
        const auto peak = runs.metrics().at("daily_support_spill_peak_bytes").get<std::uint64_t>();
        require(peak > 0 && peak <= disk, "exact reduction did not stay within the spill budget");
        return {values, stats};
    }
    std::vector<Support> stock_days;
    stock_days.reserve(days);
    for (std::size_t i = 0; i < days; ++i) stock_days.push_back(sample(i));
    std::vector<const Support*> runs;
    for (const auto& day : stock_days) runs.push_back(&day);
    const auto merged = merge_support(runs);
    return {quantiles(merged, probabilities), quality(merged)};
}

void resident_support() {
    constexpr std::size_t days = 683;
    constexpr std::array probabilities{0., .01, .05, .5, .75, .99, .999, 1.};
    SupportBudget budget(gib, 0);
    DailySupportRuns runs(budget);
    for (std::size_t day = 0; day < days; ++day) runs.append("support", sample(day));
    const auto [values, stats] = runs.finish("support", probabilities);
    const auto signature = Json{values, stats};
    require(signature.dump() == support(false, days).dump(), "resident exact support digest changed");
    require(runs.metrics().at("daily_support_spill_peak_bytes") == 0,
            "683-day support exceeded the default resident allowance");
    std::cout << "683-day 1 GiB resident support: zero spill, digest " << hash(signature) << '\n';
}

void shared_support_budget() {
    constexpr auto sample_bytes = 4096 * 2 * sizeof(double);
    SupportBudget budget(sample_bytes, sample_bytes);
    auto first = std::make_unique<DailySupportRuns>(budget);
    DailySupportRuns second(budget);
    first->append("support", sample(0));
    second.append("support", sample(1));
    require(second.metrics().at("daily_support_spill_peak_bytes") > 0,
            "the second reducer did not share the resident limit");
    bool rejected = false;
    try {
        first->append("support", sample(2));
    } catch (const std::length_error&) {
        rejected = true;
    }
    require(rejected, "the first reducer did not share the spill limit");
    first.reset();
    second.append("support", sample(3));
    require(second.metrics().at("daily_support_resident_bytes") > 0,
            "retired reducer did not return its resident reservation");
}

Json f40(unsigned workers) {
    using namespace szse344;
    constexpr std::int64_t orders = 2800;
    std::vector<Event> events;
    events.reserve(orders * 2);
    for (std::int64_t i = 0; i < orders * 2; ++i)
        events.push_back({Kind::order, i + 1, 1, opening + i * 10'000, 100, 100'000 + i % 3,
                          i + 1, 0, 0, "B", "L"});
    const auto plan = make_replay_plan(events, 0);
    std::vector<F40Episode> episodes;
    for (std::int64_t i = 0; i < orders; ++i)
        episodes.push_back({i + 1, events[i].price, events[i].timestamp, events[i].sequence, Side::buy,
                            100., static_cast<std::size_t>(i)});
    const F40CandidateOptions options{horizon, INT32_MAX, 1, INT32_MAX, .5, 8'000, 5., 1.,
                                       std::numeric_limits<double>::denorm_min()};
    Values best(episodes.size());
    std::size_t leased = 0;
    WorkerSlots slots(workers - 1);
    const auto scans = visit_f40_scored_tiles(events, plan, 0, episodes, options, workers > 1 ? &slots : nullptr,
        [&](std::size_t count, std::size_t) { leased = count; },
        [&](std::size_t, std::size_t, Side, const F40ScoredTile& tile) {
            tile.visit_positive([&](std::size_t episode, std::size_t, double weight) {
                best[episode] = std::max(best[episode], weight);
            });
        });
    require(scans[0].positive > 4'000'000, "F40 fixture did not cross the parallel-work threshold");
    require(leased == workers, "F40 scan did not borrow the available workers");
    if (workers == 1) {
        StockDay day{"2024-12-30", "001391", 0, 1, {}, {}, std::move(events), plan};
        GraphPool restricted(minimum_graph_bytes, minimum_graph_bytes);
        try {
            match_f40_admitted(day, episodes, options, restricted, nullptr);
            throw std::logic_error("over-budget F40 graph was admitted");
        } catch (const std::runtime_error& failure) {
            const std::string_view message(failure.what());
            require(message.starts_with("2024-12-30/001391 F40 estimated_edge_upper_bound=11758600"),
                    "F40 failure does not identify stock and estimated edge count");
            require(message.find("graph_budget_bytes=67108864") != message.npos &&
                    message.find("F40 graph exceeds the recorded edge budget") != message.npos,
                    "F40 failure lacks graph budget and native error");
        }
        // The sequence gate removes most of the time-window upper bound.
        // Keep the scientific oracle independent of the admission estimate.
        auto short_gap = options;
        short_gap.maximum_event_gap = 32;
        GraphPool room(gib, gib);
        const auto admitted = match_f40_admitted(day, episodes, short_gap, room, nullptr);
        const auto expected = match_f40_opening(day.events, day.replay, day.midnight, episodes, short_gap, gib);
        require(admitted.scans[0].eligible == expected.scans[0].eligible &&
                admitted.selected.size() == expected.selected.size(), "sequence admission changed the F40 axes");
        for (std::size_t i = 0; i < expected.selected.size(); ++i) {
            const auto& a = admitted.selected[i];
            const auto& b = expected.selected[i];
            require(a.episode_id == b.episode_id && a.episode_end_seq == b.episode_end_seq &&
                    a.replacement_order_id == b.replacement_order_id &&
                    a.replacement_submit_seq == b.replacement_submit_seq && a.replacement_slot == b.replacement_slot &&
                    std::bit_cast<std::uint64_t>(a.weight) == std::bit_cast<std::uint64_t>(b.weight),
                    "sequence admission changed an F40 match");
        }
        require(room.metrics().at("largest_stock_reservation_bytes") == minimum_graph_bytes,
                "sequence-gated graph did not fit the minimum reservation");
    }
    return {scans[0].eligible, scans[0].positive, quality(stock_support(std::move(best)))};
}

Json fixed_f40(unsigned workers = 0, bool sparse = false, std::uint64_t* peak_reservation = nullptr) {
    using namespace szse344;
    StockDay day{"2026-04-21", "001391", 0, 1, {}, {}, {}, {}};
    std::int64_t sequence = 0;
    const auto order = [&](std::int64_t price, std::string_view side) {
        ++sequence;
        day.events.push_back({Kind::order, sequence, 1, opening + sequence * 1000,
                              100, price, sequence, 0, 0, side, "L"});
        return sequence;
    };
    const std::int64_t orders = workers ? 4200 : 1600;
    for (std::int64_t i = 0; i < orders; ++i) {
        const auto price = 100'000 + i;
        std::int64_t bid, ask;
        if (workers && i % 2) {
            ask = order(price, "S");
            bid = order(price, "B");
        } else {
            bid = order(price, "B");
            ask = order(price, "S");
        }
        ++sequence;
        day.events.push_back({Kind::trade, sequence, 1, opening + sequence * 1000,
                              100, price, 0, bid, ask, {}, {}});
    }
    for (std::int64_t i = 0; i < orders; ++i) {
        order(100'000 + i, "B");
        if (workers) order(100'000 + i, "S");
    }
    day.replay = make_replay_plan(day.events, 0);
    const auto tape = prepare_stock(day);
    const Scales scales{.5, 100'000., 1., workers ? 10'000. : 1., 5., 5.};
    std::array<StageParameters, 4> parameters;
    parameters[3].penalty = workers ? (sparse ? .97 : .25) : .9;
    if (workers) {
        for (auto& stage : parameters) stage.maximum_price = 100'000;
    }
    GraphPool pool(gib, gib);
    if (workers) {
        WorkerSlots slots(workers - 1);
        std::array<Json, 4> audit;
        const auto started = Clock::now();
        const auto observed = fixed_f40_observations(day, scales, parameters, pool, audit,
                                                      &slots, stock_marketability(*tape));
        const auto wall = std::chrono::duration<double>(Clock::now() - started).count();
        const Json signature{audit, observed};
        const auto graph = pool.metrics();
        if (peak_reservation) *peak_reservation = graph.at("largest_stock_reservation_bytes").get<std::uint64_t>();
        std::cout << "fused F40 " << workers << "T: " << wall << " s, " << audit[3].dump()
                  << ", graph " << graph.dump() << ", digest " << hash(signature) << '\n';
        return signature;
    }
    std::array<Json, 4> expected_audit;
    std::array<Observations, 4> expected;
    const std::array<std::string_view, 4> names{"episode", "anchor", "cost", "match_1"};
    for (std::size_t i = 0; i < names.size(); ++i)
        expected[i] = f40_observations(day, scales, parameters[i], names[i], pool, expected_audit[i]);
    require(expected_audit[3].at("matches").get<std::size_t>() > 0
        && expected_audit[2].at("positive_candidates") > expected_audit[3].at("retained_candidates"),
        "fixed F40 fixture omitted the match/positive threshold distinction");
    for (const unsigned workers : {1U, 4U, 16U}) {
        WorkerSlots slots(workers - 1);
        std::array<Json, 4> observed_audit;
        const auto observed = fixed_f40_observations(day, scales, parameters, pool, observed_audit,
                                                       &slots, stock_marketability(*tape));
        require(Json(observed_audit).dump() == Json(expected_audit).dump()
            && Json(observed).dump() == Json(expected).dump(), "fixed F40 observations or selected edges changed");
    }
    return {};
}

Json structural(unsigned workers) {
    using namespace szse344;
    StockDay day{"2026-04-21", "001391", 0, 1, {}, {}, {}, {}};
    constexpr std::int64_t orders = 3400;
    auto sequence = std::int64_t{0};
    const auto append = [&](Kind kind, std::int64_t id, std::int64_t price, std::string_view side) {
        ++sequence;
        day.events.push_back({kind, sequence, 1, opening + sequence * 1000, 100, price, id, 0, 0, side, "L"});
    };
    append(Kind::order, 1, 100'200, "S");
    for (std::int64_t i = 0; i < orders; ++i) append(Kind::order, i + 2, 100'000, "B");
    append(Kind::order, orders + 2, 100'001, "B");
    append(Kind::cancel, orders + 2, 0, "");
    for (std::int64_t i = 0; i < orders; ++i) append(Kind::cancel, i + 2, 0, "");
    for (std::int64_t i = 0; i < orders; ++i) append(Kind::order, orders + i + 3, 100'000 + i % 3, "B");
    day.replay = make_replay_plan(day.events, day.midnight);
    WorkerSlots slots(workers - 1);
    const Scales scales{.5, 8000., 1., 5., 5., 5.};
    const auto supports = reduce_observations(structural_observations(day, scales, 1LL << 30,
                                                                      workers > 1 ? &slots : nullptr));
    require(supports.at("lambda42.best_R").eligible > 0, "structural fixture did not exercise BBO support");
    Json signatures;
    for (const auto& [id, support] : supports) signatures[id] = quality(support);
    return signatures;
}

StockDay dense_quotes(std::int64_t orders, std::int64_t quote_cycles = 96, bool sell = false) {
    using namespace szse344;
    StockDay day{"2024-12-30", "001391", 0, 1, {}, {}, {}, {}};
    std::int64_t sequence = 0;
    const auto order = [&](std::int64_t price, std::string_view side, std::int64_t quantity = 100) {
        if (sell) {
            price = 201'000 - price;
            side = side == "B" ? "S" : "B";
        }
        ++sequence;
        day.events.push_back({Kind::order, sequence, 1, opening + sequence * 1000,
                              quantity, price, sequence, 0, 0, side, "L"});
        return sequence;
    };
    const auto cancel = [&](std::int64_t id) {
        ++sequence;
        day.events.push_back({Kind::cancel, sequence, 1, opening + sequence * 1000, 100, 0, id, 0, 0, {}, {}});
    };
    order(100'500, "B");
    order(101'000, "S");
    std::vector<std::int64_t> old;
    for (std::int64_t i = 0; i < orders; ++i) old.push_back(order(100'000 + i % 8, "B"));
    for (std::int64_t i = 0; i < quote_cycles; ++i) {
        cancel(order(100'600 + i % 4, "B"));
        cancel(order(100'900 - i % 3, "S"));
    }
    for (std::int64_t i = 0; i < orders; ++i) order(100'004 + i % 16, "B", 90 + i % 11);
    for (auto id : old) cancel(id);
    for (std::int64_t i = 0; i < orders; ++i) order(100'003 + i % 16, "B", 90 + i % 7);
    day.replay = make_replay_plan(day.events, day.midnight);
    return day;
}

std::string dense_bbo(unsigned workers, std::int64_t orders) {
    const auto day = dense_quotes(orders);
    WorkerSlots slots(workers - 1);
    const Scales scales{.5, 8000., 1., 5., 5., 5.};
    const auto observations = structural_observations(day, scales, gib, workers > 1 ? &slots : nullptr);
    require(observations.at("lambda42.best_R").size() > 64, "dense quote fixture did not exercise BBO tiles");
    return hash(Json(observations));
}

std::string ordinary_bbo(unsigned workers, std::size_t stocks) {
    constexpr std::size_t days = 5;
    std::vector<std::string> signatures(days * stocks);
    StockPipeline pipeline(workers, 0, 64 * stocks, days,
        [&](std::size_t day, source::Stock stock, WorkerSlots* slots) -> std::uint64_t {
            const auto i = std::stoul(stock.code);
            const auto input = dense_quotes(50 + (i * 13 + day * 17) % 71, 4 + (i + day) % 24, i % 2 != 0);
            const Scales scales{.5, 8000., 1., 5., 5., 5.};
            signatures[day * stocks + i] = hash(Json(structural_observations(input, scales, gib, slots)));
            return 0;
        });
    std::jthread producer([&] {
        try {
            for (std::size_t day = 0; day < days; ++day) {
                pipeline.read_day(day, [&](std::stop_token) {
                    for (std::size_t i = 0; i < stocks; ++i)
                        pipeline.submit(day, {"2026-04-21", std::to_string(i), {}}, 32, 0);
                });
            }
        } catch (...) {
            pipeline.fail(std::current_exception());
        }
    });
    for (std::size_t day = 0; day < days; ++day) {
        pipeline.drain(day);
        pipeline.retire(day);
    }
    return hash(Json(signatures));
}

std::string dense_kernel(unsigned workers, std::int64_t orders) {
    const auto day = dense_quotes(orders);
    WorkerSlots slots(workers - 1);
    return hash(kernel_observations(day, workers > 1 ? &slots : nullptr));
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 2 && std::string_view(argv[1]) == "structural") {
            abba("structural", [](bool optimized) { return structural(optimized ? 16 : 1); });
            require(structural(1) == structural(4), "structural support changed by workers");
            return 0;
        }
        if (argc == 4 && std::string_view(argv[1]) == "ordinary-bbo") {
            const auto workers = static_cast<unsigned>(std::stoul(argv[2]));
            const auto stocks = std::stoul(argv[3]);
            require(workers >= 1 && workers <= 16 && stocks > 0, "ordinary fixture expects workers and stock count");
            std::cout << ordinary_bbo(workers, stocks) << '\n';
            return 0;
        }
        if (argc == 4 && (std::string_view(argv[1]) == "dense-bbo" || std::string_view(argv[1]) == "dense-kernel")) {
            const auto workers = static_cast<unsigned>(std::stoul(argv[2]));
            require(workers >= 1 && workers <= 16, "dense quote fixture expects 1 to 16 workers");
            const auto orders = std::stoll(argv[3]);
            const auto digest = std::string_view(argv[1]) == "dense-bbo"
                ? dense_bbo(workers, orders) : dense_kernel(workers, orders);
            std::cout << digest << '\n';
            return 0;
        }
        if (argc == 2 && std::string_view(argv[1]) == "fetch-backlog") {
            fetch_backlog(16);
            return 0;
        }
        if (argc == 3 && (std::string_view(argv[1]) == "fused-f40" || std::string_view(argv[1]) == "fused-f40-sparse")) {
            fixed_f40(static_cast<unsigned>(std::stoul(argv[2])), std::string_view(argv[1]) == "fused-f40-sparse");
            return 0;
        }
        if (argc == 2 && (std::string_view(argv[1]) == "memory" || std::string_view(argv[1]) == "spill")) {
            const auto start = Clock::now();
            const auto signature = support(std::string_view(argv[1]) == "spill");
            struct rusage usage{};
            getrusage(RUSAGE_SELF, &usage);
            std::cout << signature.dump() << '\n'
                      << "seconds " << std::chrono::duration<double>(Clock::now() - start).count()
                      << " peak_rss_kib " << usage.ru_maxrss << '\n';
            return 0;
        }
        abba("pipeline", [](bool optimized) { return pipeline(optimized, 16); });
        const auto admission = pipeline(true, 1);
        require(admission == pipeline(true, 4) && admission == pipeline(true, 16), "pipeline result changed by workers");
        const auto prefetched = cross_day(1);
        require(prefetched == cross_day(4) && prefetched == cross_day(16), "cross-day result changed by workers");
        fetch_backlog(16);
        graph_budget();
        abba("f40", [](bool optimized) { return f40(optimized ? 16 : 1); });
        require(f40(1) == f40(4), "F40 support changed by workers");
        fixed_f40();
        std::uint64_t reservation = 0;
        const auto sparse_f40 = fixed_f40(4, true, &reservation);
        require(hash(sparse_f40) == "410c1e7d1607872e77f2b3ce7bbc3327bc505113df20581767847e1850f6e6fe",
                "sparse F40 observations differ from the frozen native baseline");
        require(reservation <= 3 * minimum_graph_bytes, "sparse F40 reserved bytes for unretained candidates");
        constexpr std::string_view dense = "64246a1b9726008bf50277e2357deb3baaf6c6f6f7ef3b2568f1d05e2ae87950";
        constexpr std::string_view distances = "77d0b64c4b49a2c407560cdb3998f32149c23bb8a3837528a7f0b5a52a301ba7";
        for (const auto workers : {1U, 4U, 16U}) {
            require(dense_bbo(workers, 800) == dense, "dense BBO support differs from the frozen native baseline");
            require(dense_kernel(workers, 800) == distances, "dense kernel support differs from the frozen native baseline");
        }
        constexpr std::string_view replacement_batch = "4d6e9c7402fa9b88e24cde21e8e4b554912c42b5d466c127b097f30fbbf39fa8";
        for (const auto workers : {1U, 4U, 16U})
            require(dense_bbo(workers, 2200) == replacement_batch, "replacement batches changed BBO support");
        shared_support_budget();
        resident_support();
        for (const auto days : {5, 683})
            require(support(false, days) == support(true, days), "bounded exact merge changed support digest");
        std::cout << "Pipeline and F40 deterministic at 1/4/16 workers; exact 5/683-day support identical\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
