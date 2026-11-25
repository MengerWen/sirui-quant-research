#include "stock_pipeline.hpp"
#include "stream_reductions.hpp"
#include "opening_f40.hpp"

#include <array>
#include <atomic>
#include <chrono>
#include <iostream>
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
    const auto score = [&](source::Stock stock, WorkerSlots*) {
        if (reading) overlapped = true;
        const auto i = std::stoul(stock.code);
        std::this_thread::sleep_for(score_delay);
        rows.at(i) = static_cast<unsigned>(i * (i + 1));
    };
    StockPipeline pool(workers, 1, count * 64, score);
    std::vector<source::Stock> collected;
    for (unsigned i = 0; i < count; ++i) {
        std::this_thread::sleep_for(source_delay);
        source::Stock stock{"2026-04-21", std::to_string(i), {}};
        if (optimized) pool.submit(std::move(stock), 64, i);
        else collected.push_back(std::move(stock));
    }
    reading = false;
    for (auto& stock : collected) pool.submit(std::move(stock), 64, 0);
    require(pool.finish() <= count * 64, "input queue exceeded byte budget");
    require(overlapped == optimized, "source and scoring overlap differs");
    return rows;
}

Support sample(std::size_t day) {
    Values values;
    for (std::size_t i = 0; i < 4096; ++i)
        values.push_back(i % 3 == 0 ? static_cast<double>(i + 1) :
            static_cast<double>(1 + i + (day * 2531) % 65537) / 65536);
    return stock_support(std::move(values));
}

Json support(bool spill) {
    constexpr std::size_t days = 683;
    constexpr std::array probabilities{0., .01, .05, .5, .75, .99, .999, 1.};
    if (spill) {
        DailySupportRuns runs(0, 256ULL << 20);
        for (std::size_t i = 0; i < days; ++i) runs.append("support", sample(i));
        auto [values, stats] = runs.finish("support", probabilities);
        require(runs.metrics().at("daily_support_spill_peak_bytes").get<std::uint64_t>() > 0,
                "exact reduction did not spill");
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
    return {scans[0].eligible, scans[0].positive, quality(stock_support(std::move(best)))};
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
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 2 && std::string_view(argv[1]) == "structural") {
            abba("structural", [](bool optimized) { return structural(optimized ? 16 : 1); });
            require(structural(1) == structural(4), "structural support changed by workers");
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
        abba("f40", [](bool optimized) { return f40(optimized ? 16 : 1); });
        require(f40(1) == f40(4), "F40 support changed by workers");
        require(support(false) == support(true), "exact 683-day merge changed support digest");
        std::cout << "Pipeline and F40 deterministic at 1/4/16 workers; exact 683-day support identical\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
