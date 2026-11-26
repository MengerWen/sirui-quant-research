#include "daily_support.hpp"
#include "opening_f40.hpp"
#include "receipt_store.hpp"
#include "stock_schedule.hpp"
#include "../szse_calibration_cpp/stock_pipeline.hpp"

#include <bit>
#include <chrono>
#include <ctime>
#include <iostream>
#include <latch>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

namespace {
using namespace sse_calibration;
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

double seconds(Clock::time_point started) {
    return std::chrono::duration<double>(Clock::now() - started).count();
}

void priority() {
    std::latch started(1), release(1);
    std::vector<int> order;
    const auto work = [&](std::size_t i, int&, auto&) {
        if (i == 0) {
            started.count_down();
            release.wait();
        }
        order.push_back(static_cast<int>(i));
    };
    StockSchedule<int, decltype(work)> schedule(1, 0, 3, work);
    schedule.submit(0, 0, 1, 0);
    started.wait();
    schedule.submit(1, 1, 1, 0);
    schedule.submit(2, 2, 1, 0);
    release.count_down();
    schedule.finish();
    require(order == std::vector{0, 2, 1}, "ready heavy stock must be dispatched first");
}

void queued_workspace() {
    std::latch started(1), release(1);
    std::atomic_uint finished = 0;
    const auto work = [&](std::size_t i, int&, auto&) {
        if (i == 0) {
            started.count_down();
            release.wait();
        }
        ++finished;
    };
    StockSchedule<int, decltype(work)> schedule(1, 0, 12, work, 8);
    schedule.submit(0, 0, 1, 0, 5);
    started.wait();
    // Active usage is 6 bytes. Six more inputs fit while the one worker
    // holds its workspace. After it finishes, the next workspace still fits.
    for (unsigned i = 1; i <= 6; ++i) schedule.submit(i, i, 1, 0, 5);
    release.count_down();
    require(schedule.finish() == 12 && finished == 7, "queued workspace was charged early or leaked");
}

void ready_workspace() {
    std::promise<void> running, admitted;
    auto started = running.get_future();
    auto smaller = admitted.get_future();
    std::latch release(1);
    const auto work = [&](std::size_t i, int&, auto&) {
        if (i == 0) {
            running.set_value();
            release.wait();
        } else if (i == 2) admitted.set_value();
    };
    StockSchedule<int, decltype(work)> schedule(3, 0, 16, work);
    schedule.submit(0, 0, 1, 0, 6);
    started.wait();
    schedule.submit(1, 100, 1, 0, 10);
    schedule.submit(2, 1, 1, 0, 2);
    const auto unblocked = smaller.wait_for(2s) == std::future_status::ready;
    release.count_down();
    require(schedule.finish() <= 16 && unblocked,
        "a heavy stock waiting for replay workspace blocked an admissible stock");
}

void pipeline(bool overlap) {
    constexpr std::size_t count = 64;
    const auto started = Clock::now();
    std::atomic_size_t completed{0};
    std::array<std::size_t, count> output{};
    const auto work = [&](std::size_t i, std::size_t& source, auto&) {
        std::this_thread::sleep_for(6ms);
        output.at(i) = source * source;
        completed.fetch_add(1, std::memory_order_release);
    };
    StockSchedule<std::size_t, decltype(work)> schedule(8, overlap ? 4 : 0, 16, work);
    for (std::size_t i = 0; i < count; ++i) {
        std::this_thread::sleep_for(2ms);
        if (overlap) schedule.submit(i, i, 1, i);
    }
    const auto overlap_count = completed.load(std::memory_order_acquire);
    if (!overlap)
        for (std::size_t i = 0; i < count; ++i) schedule.submit(i, i, 1, i);
    const auto peak = schedule.finish();
    require(peak <= 16 && (overlap ? overlap_count > 0 : overlap_count == 0), "stock input did not overlap compute");
    for (std::size_t i = 0; i < count; ++i) require(output[i] == i * i, "stock result ordinal differs");
    std::cout << "pipeline " << overlap << " seconds " << seconds(started)
              << " finished_before_last_page " << overlap_count << " peak_reserved " << peak << '\n';
}

void cross_day(bool overlap, unsigned workers) {
    constexpr std::size_t days = 6;
    constexpr std::array weights{60, 12, 12, 12, 12, 12, 12, 12};
    std::array<std::array<unsigned, weights.size()>, days> result{};
    const auto work = [&](std::size_t day, std::size_t stock) {
        std::this_thread::sleep_for(std::chrono::milliseconds(weights[stock]));
        result[day][stock] = static_cast<unsigned>(day * weights.size() + stock + 1);
    };
    const auto started = Clock::now();
    double overlap_seconds = 0;
    if (overlap) {
        const auto action = [&](std::size_t day, feed::Stock stock, auto*) {
            work(day, stock.code.front() - '0');
            return std::uint64_t{0};
        };
        szse_calibration::StockPipeline schedule(workers, 1, 128, days, action);
        std::jthread source([&] {
            try {
                for (std::size_t day = 0; day < days; ++day)
                    schedule.read_day(day, [&](auto) {
                        for (std::size_t stock = 0; stock < weights.size(); ++stock) {
                            std::this_thread::sleep_for(1ms);
                            feed::Stock input;
                            input.code = std::to_string(stock);
                            schedule.submit(day, std::move(input), 4, weights[stock]);
                        }
                    });
            } catch (...) {
                schedule.fail(std::current_exception());
            }
        });
        for (std::size_t day = 0; day < days; ++day) {
            schedule.drain(day);
            overlap_seconds += schedule.overlap_seconds(day);
            schedule.retire(day);
        }
        source.join();
        require(schedule.peak_bytes() <= 128, "cross-day in-flight memory exceeded budget");
    } else {
        for (std::size_t day = 0; day < days; ++day) {
            const auto action = [&](std::size_t stock, int&, auto&) { work(day, stock); };
            StockSchedule<int, decltype(action)> schedule(workers, 1, 128, action);
            for (std::size_t stock = 0; stock < weights.size(); ++stock) {
                std::this_thread::sleep_for(1ms);
                schedule.submit(stock, weights[stock], 4, 0);
            }
            schedule.finish();
        }
    }
    for (std::size_t day = 0; day < days; ++day)
        for (std::size_t stock = 0; stock < weights.size(); ++stock)
            require(result[day][stock] == day * weights.size() + stock + 1, "cross-day stock identity differs");
    require(!overlap || overlap_seconds > 0, "adjacent dates never ran stock compute concurrently");
    std::cout << "cross-day shared=" << overlap << " workers=" << workers << " wall=" << seconds(started)
        << " compute_overlap=" << overlap_seconds << '\n';
}

void f40() {
    using namespace sse340;
    constexpr std::size_t left = 8192, right = 4096;
    std::vector<Lifecycle> orders(right);
    OpeningCandidateStock stock{Window(0), {}, {}, {}, {}, {}, {}, {}};
    std::vector<std::size_t> rows, columns;
    std::vector<F40Episode> episodes;
    for (std::size_t i = 0; i < right; ++i) {
        orders[i].submit_ts = 1'000'000 + 2 * i;
        orders[i].submit_seq = left + i + 1;
        orders[i].price = 10000 + 100 * (i % 4);
        orders[i].quantity = 100 + i % 100;
        stock.orders.push_back({&orders[i], nullptr, nullptr, Side::buy, false});
        columns.push_back(i);
    }
    for (std::size_t i = 0; i < left; ++i) {
        rows.push_back(i);
        episodes.push_back({0, 10000 + static_cast<Integer>(i % 7) * 100,
            static_cast<Integer>(i), static_cast<Integer>(i), 100.0 + i % 11});
    }
    F40CandidateOptions options{2'000'000, 100'000, 10, 1.0, 5'000.0, 2.0, 1.0, 0.0, 100.0, true};
    std::vector<std::uint64_t> expected;
    for (int workers : {1, 16, 16, 1, 4}) {
        F40CandidateScan scan;
        int used = 0;
        std::vector<Values> partial;
        const auto started = Clock::now();
        const auto cpu = std::clock();
        const auto work = [&](std::size_t, int&, auto& slots) {
            scan = visit_f40_positions_parallel(stock, episodes, rows, columns, options, &slots, workers,
                [&](int threads, std::size_t) {
                    used = threads;
                    partial.assign(threads, Values(left));
                },
                [&](int worker, std::size_t, auto indices, auto, auto weights) {
                    for (std::size_t i = 0; i < weights.size(); ++i) {
                        auto& best = partial[worker][indices[i]];
                        best = std::max(best, weights[i]);
                    }
                });
            OpeningWorkerLease returned(&slots, workers - 1);
            require(returned.count() == workers, "F40 did not return its borrowed workers");
        };
        StockSchedule<int, decltype(work)> schedule(workers, 0, 1, work);
        schedule.submit(0, left * right, 1, 0);
        schedule.finish();
        require(scan.eligible == static_cast<Integer>(left * right) && scan.positive == scan.eligible,
            "F40 control did not scan all edges");
        require(used == workers, "F40 did not borrow all available workers");
        std::vector<std::uint64_t> bits;
        for (std::size_t i = 0; i < left; ++i) {
            double best = 0.0;
            for (const auto& values : partial) best = std::max(best, values[i]);
            bits.push_back(std::bit_cast<std::uint64_t>(best));
        }
        if (expected.empty()) expected = bits;
        require(expected == bits, "F40 maxima differ at binary64 precision");
        const auto wall = seconds(started);
        const auto cpu_seconds = static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC;
        std::cout << "f40 workers " << workers << " used " << used << " eligible " << scan.eligible
                  << " seconds " << wall << " cpu_seconds " << cpu_seconds
                  << " effective_cores " << cpu_seconds / wall << '\n';
    }
}

enum class SupportMode { baseline, resident, spill };

void single_day_support() {
    constexpr std::array probabilities{0.0, .5, .99, 1.0};
    szse_calibration::Support day{{-0.0, 1.0, 2.0, 3.0}, {0x1p-40, .1, .2, .3}, 12};
    const std::array reference{&std::as_const(day)};
    const auto merged = szse_calibration::merge_support(reference);
    DailySupports storage(0);
    storage.add("single", std::move(day));
    const auto result = storage.estimate("single", probabilities, true);
    require(hash(result.quantiles) == hash(szse_calibration::quantiles(merged, probabilities))
            && result.quality == szse_calibration::quality(merged) && storage.peak_bytes() == 0
            && storage.dates("single") == 0, "single-day support normalization differs");
}

Json support(SupportMode mode) {
    constexpr auto id = "support";
    constexpr std::array probabilities{0.0, .01, .05, .5, .99, .999, 1.0};
    szse_calibration::Days days;
    std::optional<DailySupports> storage;
    if (mode == SupportMode::resident) storage.emplace(0);
    if (mode == SupportMode::spill) storage.emplace(22ULL << 20, 1ULL << 20);
    for (std::size_t day = 0; day < 601; ++day) {
        auto& stocks = days[std::to_string(1000 + day)];
        for (std::size_t stock = 0; stock < 2; ++stock) {
            Values observations;
            for (std::size_t i = 0; i < 1024; ++i) {
                observations.push_back(1.0 + i + day * .001 * (stock + 1));
                if ((i + 3 * day + stock) % 7 == 0) observations.push_back(observations.back());
            }
            stocks.push_back({{id, szse_calibration::stock_support(std::move(observations))}});
        }
        if (!storage) continue;
        const std::array merge{&std::as_const(stocks[0]).at(id), &std::as_const(stocks[1]).at(id)};
        storage->add(id, szse_calibration::merge_support(merge));
        stocks.clear();
    }
    if (storage) {
        auto estimate = storage->estimate(id, probabilities, true);
        require((storage->peak_bytes() > 0) == (mode == SupportMode::spill),
            "601-day support storage did not use the requested path");
        return {{"quantiles", estimate.quantiles}, {"quality", estimate.quality}};
    }
    const auto merged = szse_calibration::reduce_days(days, id);
    return {{"quantiles", szse_calibration::quantiles(merged, probabilities)}, {"quality", szse_calibration::quality(merged)}};
}

std::string measure_support(SupportMode mode) {
    std::cout.flush();
    int ends[2];
    require(::pipe(ends) == 0, "cannot create support test pipe");
    const auto started = Clock::now();
    const pid_t child = ::fork();
    require(child >= 0, "cannot fork support memory measurement");
    if (!child) {
        ::close(ends[0]);
        try {
            const auto result = objects::canonical_json(support(mode));
            const auto written = ::write(ends[1], result.data(), result.size());
            ::close(ends[1]);
            ::_exit(written == static_cast<ssize_t>(result.size()) ? 0 : 2);
        } catch (const std::exception& error) {
            std::cerr << error.what() << '\n';
            ::_exit(1);
        }
    }
    ::close(ends[1]);
    std::string result;
    std::array<char, 4096> bytes;
    ssize_t got = 0;
    while ((got = ::read(ends[0], bytes.data(), bytes.size())) > 0) result.append(bytes.data(), got);
    ::close(ends[0]);
    int status = 0;
    rusage usage{};
    require(::wait4(child, &status, 0, &usage) == child && status == 0 && got == 0 && !result.empty(),
        "support memory measurement failed");
    const auto name = mode == SupportMode::baseline ? "baseline" : mode == SupportMode::resident ? "resident" : "spill";
    std::cout << "support days 601 " << name << " seconds " << seconds(started)
              << " max_rss_kib " << usage.ru_maxrss << " content_sha256 " << objects::hash_bytes(result).sha256 << '\n';
    return result;
}
}  // namespace

int main() {
    try {
        priority();
        queued_workspace();
        ready_workspace();
        for (const bool overlap : {false, true, true, false}) pipeline(overlap);
        for (const bool overlap : {false, true, true, false}) cross_day(overlap, 16);
        f40();
        single_day_support();
        const auto baseline = measure_support(SupportMode::baseline);
        for (const auto mode : {SupportMode::resident, SupportMode::spill, SupportMode::spill, SupportMode::baseline})
            require(measure_support(mode) == baseline, "601-day support quantiles or binary64 support digest differ");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
