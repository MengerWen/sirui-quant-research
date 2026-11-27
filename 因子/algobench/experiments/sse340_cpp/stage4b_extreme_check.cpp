#include "opening_scored_orders.hpp"

#include <bit>
#include <dlfcn.h>
#include <fstream>
#include <future>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <sys/resource.h>
#include <tuple>
#include <unistd.h>

namespace {
using namespace sse340;
using Clock = std::chrono::steady_clock;
constexpr Integer tight_budget = 2 * (Integer{1} << 30) + (Integer{1} << 30) / 20;

void check(bool good, const char* message) {
    if (!good) throw std::runtime_error(message);
}

void verify_slots(OpeningWorkerSlots& slots, int expected) {
    int returned = 0;
    while (slots.try_acquire()) ++returned;
    if (returned) slots.release(returned);
    check(expected == returned, "stock scorer did not return all worker slots");
}

void check_shared_bbo_budget() {
    OpeningBboMemoryGate gate(1024, 512);
    gate.acquire(512);
    auto blocked = std::async(std::launch::async, [&] {
        gate.acquire(512);
        gate.release(512);
    });
    const auto deadline = Clock::now() + std::chrono::seconds(2);
    while (!gate.waits() && Clock::now() < deadline) std::this_thread::yield();
    const bool waited = gate.waits() == 1;
    gate.release(512);
    const bool resumed = blocked.wait_until(deadline) == std::future_status::ready;
    gate.finish_f40();
    blocked.get();
    check(waited && resumed, "releasing a BBO lane did not wake a waiting allocation before F40 finished");
    gate.acquire(1024);
    gate.release(1024);
}

struct Audit {
    std::uint64_t fields{}, floats{};

    template<class T> requires (std::is_integral_v<T> || std::is_enum_v<T>)
    void compare(T a, T b) {
        ++fields;
        check(a == b, "integer or discrete field differs from baseline");
    }

    void compare(double a, double b, std::string_view column = {}) {
        ++floats;
        ++fields;
        const auto expected = std::bit_cast<std::uint64_t>(a);
        const auto actual = std::bit_cast<std::uint64_t>(b);
        if (expected != actual) {
            std::ostringstream message;
            message << "floating-point bits differ from baseline";
            if (!column.empty()) message << " for " << column;
            message << ": baseline=0x" << std::hex << expected << " current=0x" << actual;
            throw std::runtime_error(message.str());
        }
    }

    template<class... T>
    void compare(std::tuple<T...> a, std::tuple<T...> b) {
        [&]<std::size_t... I>(std::index_sequence<I...>) {
            (compare(std::get<I>(a), std::get<I>(b)), ...);
        }(std::index_sequence_for<T...>{});
    }

    template<class T, std::size_t N>
    void compare(const std::array<T, N>& a, const std::array<T, N>& b) {
        for (std::size_t i = 0; i < N; ++i) compare(a[i], b[i]);
    }

    template<class T>
    void compare(const std::vector<T>& a, const std::vector<T>& b) {
        compare(a.size(), b.size());
        for (std::size_t i = 0; i < a.size(); ++i) compare(a[i], b[i]);
    }

    void report(const char* name, int threads) const {
        std::cout << name << " threads=" << threads << " fields=" << fields << " floats=" << floats
            << " 0-ULP slots-restored" << std::endl;
    }
};

template<std::size_t N>
auto fields(const OpeningFactorReduction<N>& r) {
    return std::tie(r.denominator, r.orders, r.values, r.numerators, r.observed);
}

auto fields(const OpeningBboMatch& r) { return std::tie(r.move, r.retreat, r.replacement, r.score); }
auto fields(const F40Match& r) { return std::tie(r.episode, r.replacement, r.weight); }
auto fields(const OpeningCandidate& r) {
    return std::tie(r.retreat, r.replacement, r.seconds, r.events, r.directed, r.price_distance, r.adverse_gap,
        r.cancelled_distance, r.residual_distance, r.best_distance);
}
auto fields(const OpeningPairWinner& r) { return std::tuple(fields(r.candidate), r.score, r.time, r.quantity, r.price); }
auto fields(const OpeningF40Edge& r) {
    return std::tie(r.episode_id, r.replacement_order_id, r.weight, r.episode_end_seq, r.replacement_submit_seq, r.source_order_id);
}
auto fields(const OpeningF63Evidence& r) {
    return std::tie(r.order_id, r.side, r.old_context, r.new_context, r.old_marketability, r.new_marketability,
        r.coverage, r.near_touch, r.signed_gap_ticks);
}
auto fields(const OpeningTemplateWinner& r) {
    const auto& e = r.evidence.event;
    const auto& a = r.evidence.action;
    return std::tuple(std::tie(r.owner, r.factor, r.lifecycle_slot, r.evidence.profile, r.evidence.strength, r.evidence.score),
        std::tie(e.timestamp, e.sequence, e.first_trigger, e.second_trigger, e.before_bid, e.before_ask, e.after_bid,
            e.after_ask, e.trigger_price, e.trigger_quantity, e.trigger_side, e.kind),
        std::tie(a.owner, a.order_id, a.old_id, a.timestamp, a.sequence, a.old_submit_sequence, a.old_terminal_sequence,
            a.side, a.replacement, a.quality, a.old_price, a.new_price, a.new_ahead, a.chase, a.active,
            a.active_priority, a.retreat, a.pair_seconds, a.pair_events, a.quantity, a.remaining, a.residual_log_distance));
}

template<class T>
void compare_records(Audit& audit, const std::vector<T>& a, const std::vector<T>& b) {
    audit.compare(a.size(), b.size());
    for (std::size_t i = 0; i < a.size(); ++i) audit.compare(fields(a[i]), fields(b[i]));
}

using Bbo = OpeningBboMatches (*)(const OpeningCandidateStock&, std::span<const OpeningBboMove>,
    const std::array<OpeningBboOptions, 2>&, Integer, OpeningWorkerSlots*, const OpeningOrderScoreSink&,
    const OpeningBboEvidenceSink&, StreamTimings*);
using Repost = OpeningFactorReduction<opening_repost_ids.size()> (*)(const OpeningCandidateStock&,
    const OpeningRepostOptions&, const OpeningOrderScoreSink&, const OpeningPairEvidenceSink&);

struct Baseline {
    explicit Baseline(const char* path) {
        library = dlopen(path, RTLD_NOW | RTLD_LOCAL | RTLD_DEEPBIND);
        if (!library) throw std::runtime_error(dlerror());
    }
    ~Baseline() { dlclose(library); }
    Baseline(const Baseline&) = delete;
    Baseline& operator=(const Baseline&) = delete;

    // The independent Linux baseline uses the same GCC Itanium ABI and public signatures.
    template<class Function>
    Function lookup(const char* name) const {
        const auto pointer = dlsym(library, name);
        if (!pointer) throw std::runtime_error(dlerror());
        Dl_info info{};
        check(dladdr(pointer, &info) && info.dli_fbase, "cannot identify baseline symbol owner");
        return reinterpret_cast<Function>(pointer);
    }

    void* library{};
};

template<class Run>
void benchmark(const char* name, const Run& run) {
    std::array<double, 2> walls{}, cpus{}, scans{};
    std::array<long, 2> peaks{};
    const auto cpu = [] {
        timespec value{};
        check(clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &value) == 0, "cannot read process CPU time");
        return value.tv_sec + value.tv_nsec / 1e9;
    };
    for (const int now : {0, 1, 1, 0}) {
        const long page_kib = sysconf(_SC_PAGESIZE) / 1024;
        check(page_kib > 0, "cannot read the host page size");
        long observed_rss = 0;
        const auto sample_rss = [&] {
            std::ifstream statm("/proc/self/statm");
            long total = 0, rss = 0;
            if (statm >> total >> rss) observed_rss = std::max(observed_rss, rss * page_kib);
        };
        sample_rss();
        std::jthread sampler([&](std::stop_token stop) {
            while (!stop.stop_requested()) {
                sample_rss();
                std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
        });
        const auto started = Clock::now();
        const auto before = cpu();
        const auto scan = run(now != 0);
        const auto seconds = std::chrono::duration<double>(Clock::now() - started).count();
        const auto core_seconds = cpu() - before;
        sampler.request_stop();
        sampler.join();
        sample_rss();
        rusage usage{};
        check(getrusage(RUSAGE_SELF, &usage) == 0, "cannot read process RSS high-water mark");
        walls[now] += seconds / 2;
        cpus[now] += core_seconds / 2;
        scans[now] += scan / 2;
        peaks[now] = std::max(peaks[now], observed_rss);
        std::cout << std::fixed << std::setprecision(6) << name << " " << (now ? "new" : "old")
            << " wall=" << seconds << " cpu=" << core_seconds << " scan=" << scan
            << " sampled_peak_KiB=" << observed_rss << " process_high_water_KiB=" << usage.ru_maxrss << std::endl;
    }
    std::cout << name << " ABBA old/new wall=" << walls[0] << '/' << walls[1]
        << " cpu=" << cpus[0] << '/' << cpus[1] << " scan=" << scans[0] << '/' << scans[1]
        << " sampled_peak_KiB=" << peaks[0] << '/' << peaks[1] << " speedup=" << walls[0] / walls[1] << std::endl;
}

struct SyntheticStock {
    OpeningCandidateStock stock{Window{0}, {}, {}, {}, {}, {}, {}, {}};
    std::vector<Lifecycle> lifecycle;
    std::vector<PublicOrder> orders;
    ActionState state{};
    SyntheticStock(std::size_t size) : lifecycle(size), orders(size) {
        stock.orders.reserve(size);
        state.qty_ahead = 0;
        state.before.sides[0].levels[0].price = 100'000;
        state.before.sides[1].levels[0].price = 102'000;
    }

    std::size_t add(Side side, Integer time, Integer seq, Integer price, Integer quantity) {
        const auto slot = stock.orders.size();
        auto& life = lifecycle.at(slot);
        life.order_id = static_cast<Integer>(slot + 1);
        life.submit_ts = stock.window.start + time;
        life.submit_seq = seq;
        life.price = price;
        life.quantity = quantity;
        life.count_eligible = true;
        life.visible_initial_quantity = quantity;
        life.terminal_ts = stock.window.end;
        orders.at(slot).add_source = 1;
        stock.orders.push_back({&life, &orders[slot], &state, side, false});
        return slot;
    }

    void cancel(std::size_t owner, Integer seq, Integer time, Integer quantity, Integer remaining) {
        stock.retreats.push_back({owner, seq, stock.window.start + time, quantity, remaining, &state});
    }
};

struct FourBboLanes {
    static constexpr Integer cancels = 128, replacements = 640, quotes = 192;
    SyntheticStock data{2 * (cancels + replacements)};
    std::vector<OpeningBboMove> moves;
    const OpeningBboOptions options{{0.2, 1024.0, 1.0, 2.0, 2.0}, 2.0, 1.0, 0.0001};

    FourBboLanes() {
        auto& stock = data.stock;
        for (const auto side : {Side::buy, Side::sell}) {
            const bool buy = side == Side::buy;
            for (Integer i = 0; i < cancels; ++i) {
                const auto old = data.add(side, i * 1000, i + 1, buy ? 99'900 : 102'100, 110);
                data.cancel(old, 5000 + i, second / 2 + i * 30'000, 100, 110);
            }
            for (Integer i = 0; i < replacements; ++i) {
                const auto slot = data.add(side, second / 2 + i * 100, i + 4000,
                    buy ? 100'000 + i % 2 * 100 : 102'000 - i % 2 * 100, 100);
                stock.replacement_axes[!buy].push_back(slot);
            }
            for (Integer i = 0; i < quotes; ++i)
                moves.push_back({stock.window.start + second / 4 + 100'000 * i, 2000 + i,
                    100'000, 102'000, i % 2 == 0 ? 100 : -100, buy, 0.0});
        }
    }
};

void check_bbo_streaming(Bbo old) {
    const FourBboLanes fixture;
    const auto& stock = fixture.data.stock;
    const std::array options{fixture.options, fixture.options};
    using Scores = std::vector<std::tuple<Integer, std::size_t, double, bool>>;
    const auto score_sink = [](Scores& scores) {
        return [&](Integer id, std::size_t factor, double score, bool observed) {
            scores.emplace_back(id, factor, score, observed);
        };
    };
    Scores expected_scores;
    const auto expected = old(stock, fixture.moves, options, tight_budget, nullptr, score_sink(expected_scores), {}, nullptr);
    for (const auto& side : expected.retained_edges)
        for (const auto count : side)
            check(count == FourBboLanes::replacements * FourBboLanes::quotes, "BBO streaming fixture lacks four dense lanes");
    constexpr Integer headroom = 18LL << 20;
    for (const int threads : {4, 16}) {
        OpeningWorkerSlots slots(threads - 1);
        OpeningGraphBudget budget(tight_budget);
        OpeningBboMemoryGate ample(tight_budget, 0, true);
        opening_bbo_matches_shared(stock, fixture.moves, options, budget, &slots, {}, nullptr, nullptr, &ample);
        OpeningBboMemoryGate gate(tight_budget, tight_budget - headroom, true);
        OpeningBboDiagnostics diagnostics;
        Scores scores;
        StreamTimings timings{};
        const auto start = Clock::now();
        auto matching = std::async(std::launch::async, [&] {
            return opening_bbo_matches_shared(stock, fixture.moves, options, budget, &slots,
                score_sink(scores), &timings, &diagnostics, &gate);
        });
        // Hold F40's reservation until F42 finishes or attempts to wait. This
        // makes the outcome independent of the F40 solver's speed.
        const auto deadline = start + std::chrono::seconds(30);
        while (!gate.waits() && Clock::now() < deadline
                && matching.wait_for(std::chrono::milliseconds(1)) != std::future_status::ready) {}
        const bool finished = matching.wait_for(std::chrono::seconds(0)) == std::future_status::ready;
        gate.finish_f40();
        const auto actual = matching.get();
        verify_slots(slots, threads - 1);
        Audit audit;
        audit.compare(fields(expected.factors), fields(actual.factors));
        audit.compare(expected.retained_edges, actual.retained_edges);
        audit.compare(expected_scores, scores);
        for (std::size_t factor = 0; factor < actual.selected.size(); ++factor)
            compare_records(audit, expected.selected[factor], actual.selected[factor]);
        audit.report("bbo_four_lanes_restricted", threads);
        std::cout << "bbo_streaming headroom=" << headroom << " waits=" << diagnostics.shared_budget_waits
            << " retries=" << diagnostics.budget_retries << " completed_before_f40=" << finished
            << " ample_peak_bytes=" << ample.peak_bytes() << " streaming_peak_bytes=" << gate.peak_bytes()
            << " wall_s=" << std::chrono::duration<double>(Clock::now() - start).count();
        for (std::size_t lane = 0; lane < 4; ++lane)
            std::cout << " lane" << lane << "_scan_s=" << timings[f42_own_buy_scan_ns + lane * 2] / 1e9
                << " lane" << lane << "_solve_s=" << timings[f42_own_buy_scan_ns + lane * 2 + 1] / 1e9;
        std::cout << std::endl;
        check(finished && diagnostics.shared_budget_waits == 0 && diagnostics.budget_retries == 0,
            "four BBO lanes did not finish while F40 held the graph budget");
        check(budget.available() == tight_budget, "F42 graph reservation leaked");
        check(gate.peak_bytes() > 0 && gate.peak_bytes() * 2 <= ample.peak_bytes(),
            "streaming did not halve peak F42 graph reservations");
    }
}

void check_bbo(Bbo old, bool measure_all_workers) {
    constexpr Integer sell_cancels = 1024, sell_replacements = 576, sell_quotes = 200;
    constexpr Integer buy_cancels = 24, buy_replacements = 64, buy_quotes = 32;
    SyntheticStock data(sell_cancels + sell_replacements + buy_cancels + buy_replacements);
    std::vector<OpeningBboMove> moves;
    const auto stock_start = data.stock.window.start;
    for (const auto side : {0u, 1u}) {
        const bool buy = side == 0;
        const auto direction = buy ? Side::buy : Side::sell;
        const auto cancels = buy ? buy_cancels : sell_cancels;
        const auto replacements = buy ? buy_replacements : sell_replacements;
        for (Integer i = 0; i < cancels; ++i) {
            const auto old_order = data.add(direction, i * 1000, i + 1, buy ? 99'900 : 102'100, 110);
            data.cancel(old_order, 5000 + i, second / 2 + i * 30'000, 100, 110);
        }
        for (Integer i = 0; i < replacements; ++i) {
            const auto slot = data.add(direction, second / 2 + i * 100, i + 4000,
                buy ? 100'000 + i % 2 * 100 : 102'000 - i % 2 * 100, 100);
            data.stock.replacement_axes[side].push_back(slot);
        }
        const auto quotes = buy ? buy_quotes : sell_quotes;
        for (Integer i = 0; i < quotes; ++i)
            moves.push_back({stock_start + second / 4 + 100'000 * i, 2000 + i,
                100'000, 102'000, i % 2 == 0 ? 100 : -100, buy, 0.0});
    }
    const OpeningPairOptions pair{0.2, 1024.0, 1.0, 2.0, 2.0};
    const OpeningBboOptions p{pair, 2.0, 1.0, 0.0001};
    const std::array options{p, p};
    using Evidence = std::tuple<std::size_t, std::size_t, std::size_t, std::size_t, double>;
    using Score = std::tuple<Integer, std::size_t, double, bool>;
    struct Result { OpeningBboMatches value; std::vector<Evidence> evidence; std::vector<Score> scores; };
    const auto invoke = [&](bool revised, int threads, OpeningBboDiagnostics* stats) {
        Result out;
        const auto edge = [&](std::size_t f, const OpeningBboMatch& m) {
            out.evidence.emplace_back(f, m.move, m.retreat, m.replacement, m.score);
        };
        const auto score = [&](Integer id, std::size_t f, double value, bool known) {
            out.scores.emplace_back(id, f, value, known);
        };
        OpeningWorkerSlots slots(threads - 1);
        const auto permits = threads > 1 ? &slots : nullptr;
        out.value = revised ? opening_bbo_matches(data.stock, moves, options, tight_budget, permits, score, edge, nullptr, stats)
                            : old(data.stock, moves, options, tight_budget, permits, score, edge, nullptr);
        verify_slots(slots, threads - 1);
        return out;
    };
    const auto expected = invoke(false, 1, nullptr);
    for (const int threads : {1, 4, 8, 16}) {
        OpeningBboDiagnostics stats;
        const auto actual = invoke(true, threads, &stats);
        Audit audit;
        audit.compare(fields(expected.value.factors), fields(actual.value.factors));
        audit.compare(expected.value.retained_edges, actual.value.retained_edges);
        for (std::size_t f = 0; f < 2; ++f)
            compare_records(audit, expected.value.selected[f], actual.value.selected[f]);
        audit.compare(expected.evidence, actual.evidence);
        audit.compare(expected.scores, actual.scores);
        check(stats.quote_positions > 100'000'000, "BBO pressure fixture did not reach 100M positions");
        check(stats.scan_workers == threads && stats.budget_retries == 0, "BBO did not use available workers without retries");
        if (threads == 16) check(stats.assignment_workers == 4, "BBO did not exercise all four independent solves");
        check(stats.covered_positions + stats.dominated_products > 0, "BBO coverage fixture did not prune");
        audit.report("bbo_skew", threads);
        std::cout << "bbo positions=" << stats.quote_positions << " products=" << stats.products
            << " covered_positions=" << stats.covered_positions << " dominated_products=" << stats.dominated_products
            << " retained=" << actual.evidence.size() << " assignment_workers=" << stats.assignment_workers
            << " budget_retries=" << stats.budget_retries << std::endl;
    }
    OpeningWorkerSlots slots(15);
    bool rejected = false;
    try {
        opening_bbo_matches(data.stock, moves, options, 512 * 1024, &slots);
    } catch (const OpeningBudgetExceeded&) { rejected = true; }
    verify_slots(slots, 15);
    check(rejected, "BBO did not reject a genuinely insufficient graph budget");
    for (const int threads : {1, 4, 16}) {
        if (!measure_all_workers && threads != 16) continue;
        const auto label = "bbo_skew_" + std::to_string(threads) + "T";
        benchmark(label.c_str(), [&](bool revised) {
            OpeningWorkerSlots permits(threads - 1);
            StreamTimings timing{};
            if (revised) opening_bbo_matches(data.stock, moves, options, tight_budget, &permits, {}, {}, &timing);
            else old(data.stock, moves, options, tight_budget, &permits, {}, {}, &timing);
            verify_slots(permits, threads - 1);
            return timing[f42_own_sell_scan_ns] / 1e9;
        });
    }
}

void check_f40(decltype(&match_f40_opening) old) {
    constexpr Integer width = 4100;
    SyntheticStock data(2 * width);
    std::vector<F40Episode> episodes;
    for (Integer i = 0; i < width; ++i) {
        const auto slot = data.add(Side::sell, 0, i + 1, 101'000 + 100 * i, 100);
        episodes.push_back({slot, data.lifecycle[slot].price, data.stock.window.start + second, i + 1, 100.0});
    }
    for (Integer i = 0; i < width; ++i)
        data.add(Side::sell, 2 * second, width + i + 1, 101'000 + 100 * i, 100);
    const F40CandidateOptions options{second, 2 * width, double(width), 1.0, 1e15, 2048.0, 1.0, 0.01};
    {
        const auto expected = old(data.stock, episodes, options, tight_budget, nullptr, true, nullptr);
        check(expected.candidates.size() > 16'000'000 && expected.selected.size() == episodes.size(),
            "F40 fixture did not produce the expected dense graph");
        for (const int threads : {1, 8}) {
            StreamTimings timing{};
            OpeningWorkerSlots slots(threads - 1);
            const auto actual = match_f40_opening(data.stock, episodes, options, tight_budget, &slots, true, &timing);
            verify_slots(slots, threads - 1);
            check(timing[f40_workers] == static_cast<std::uint64_t>(threads), "F40 graph did not use the expected workers");
            Audit audit;
            for (std::size_t s = 0; s < 2; ++s)
                audit.compare(std::tie(expected.scans[s].eligible, expected.scans[s].positive),
                    std::tie(actual.scans[s].eligible, actual.scans[s].positive));
            audit.compare(std::tie(expected.components, expected.maximum_component_edges),
                std::tie(actual.components, actual.maximum_component_edges));
            compare_records(audit, expected.selected, actual.selected);
            compare_records(audit, expected.candidates, actual.candidates);
            audit.report("f40_heavy", threads);
        }
        OpeningWorkerSlots saturated(0);
        OpeningGraphBudget budget(tight_budget);
        const auto protected_match = match_f40_opening_shared(data.stock, episodes, options, budget, &saturated,
            nullptr, {}, true);
        check(protected_match.maximum_assignment_workers == 2, "F40 lost its reserved pricing worker");
        verify_slots(saturated, 0);
        Audit audit;
        for (std::size_t side = 0; side < 2; ++side) {
            audit.compare(std::tie(expected.scans[side].eligible, expected.scans[side].positive),
                std::tie(protected_match.scans[side].eligible, protected_match.scans[side].positive));
        }
        compare_records(audit, expected.selected, protected_match.selected);
        audit.report("f40_reserved_assignment", 2);
    }
    OpeningWorkerSlots slots(7);
    bool rejected = false;
    try {
        match_f40_opening(data.stock, episodes, options, 12 << 20, &slots);
    } catch (const OpeningBudgetExceeded&) { rejected = true; }
    verify_slots(slots, 7);
    check(rejected, "F40 positive edge staging ignored its byte limit");
    benchmark("f40_heavy", [&](bool revised) {
        OpeningWorkerSlots permits(7);
        StreamTimings timing{};
        (revised ? match_f40_opening : old)(data.stock, episodes, options, tight_budget, &permits, false, &timing);
        verify_slots(permits, 7);
        return timing[f40_sell_scan_ns] / 1e9;
    });
}

void check_f40_components(decltype(&match_f40_opening) old) {
    constexpr Integer width = 5700;
    SyntheticStock data(2 * width + 4);
    std::vector<F40Episode> episodes;
    const auto add_episode = [&](Integer time, Integer seq, Integer price) {
        const auto slot = data.add(Side::sell, time, seq, price, 100);
        episodes.push_back({slot, price, data.stock.window.start + time + second, seq, 100.0});
    };
    for (Integer i = 0; i < width; ++i) add_episode(0, i + 1, 101'000 + 100 * i);
    for (Integer i = 0; i < width; ++i)
        data.add(Side::sell, 2 * second, width + i + 1, 101'000 + 100 * i, 100);
    // A separate dense component keeps the two tied rows in the legacy
    // exact solver while the large component can use the row-max certificate.
    for (Integer i = 0; i < 2; ++i) add_episode(4 * second, 2 * width + i + 1, 101'000);
    for (Integer i = 0; i < 2; ++i)
        data.add(Side::sell, 6 * second, 2 * width + i + 3, 101'000, 100);
    const F40CandidateOptions options{second, 2 * width, double(width), 1.0, 1e15, 2048.0, 1.0, 0.01};
    const auto expected = old(data.stock, episodes, options, tight_budget, nullptr, false, nullptr);
    check(expected.components == 2 && expected.maximum_component_edges == width * width
        && expected.selected.size() == episodes.size(), "F40 mixed-component fixture has insufficient coverage");
    for (const int threads : {1, 4, 16}) {
        OpeningWorkerSlots permits(threads - 1);
        const auto actual = match_f40_opening(data.stock, episodes, options, tight_budget, &permits);
        verify_slots(permits, threads - 1);
        Audit audit;
        audit.compare(std::tie(expected.scans[1].eligible, expected.scans[1].positive, expected.components,
                expected.maximum_component_edges),
            std::tie(actual.scans[1].eligible, actual.scans[1].positive, actual.components, actual.maximum_component_edges));
        compare_records(audit, expected.selected, actual.selected);
        audit.report("f40_components", threads);
    }
    for (const int threads : {1, 16}) {
        benchmark(threads == 1 ? "f40_components_1T" : "f40_components_16T", [&](bool revised) {
            OpeningWorkerSlots permits(threads - 1);
            StreamTimings timing{};
            (revised ? match_f40_opening : old)(data.stock, episodes, options, tight_budget, &permits, false, &timing);
            verify_slots(permits, threads - 1);
            return (timing[f40_sell_graph_ns] + timing[f40_sell_solve_ns]) / 1e9;
        });
    }
}

void check_repost(Repost old) {
    constexpr Integer width = 2600, changes = 900;
    SyntheticStock data(width + changes);
    for (Integer i = 0; i < changes; ++i) {
        const auto slot = data.add(Side::buy, i * 1000, i + 1, 100'000, 100);
        data.cancel(slot, changes + i + 1, second / 2 + i * 1000, 100, 100);
    }
    for (Integer i = 0; i < width; ++i) {
        const auto slot = data.add(Side::buy, second + i * 1000, 2 * changes + i + 1, 100'100 + i % 2 * 100, 100);
        data.stock.replacement_axes[0].push_back(slot);
    }
    const OpeningPairOptions pair{1.0, 5000.0, 1.0, 2.0, 2.0};
    const OpeningRepostOptions options{pair, 2.0, 2.0, 100.0};
    using Score = std::tuple<Integer, std::size_t, double, bool>;
    struct Result {
        OpeningFactorReduction<opening_repost_ids.size()> value;
        std::vector<std::pair<std::size_t, OpeningPairWinner>> evidence;
        std::vector<Score> scores;
    };
    const auto invoke = [&](bool revised, OpeningWorkerSlots* slots, int* workers,
        const std::function<void(int)>& initial_workers = {}) {
        Result out;
        const auto score = [&](Integer id, std::size_t f, double value, bool known) {
            out.scores.emplace_back(id, f, value, known);
        };
        const auto evidence = [&](std::size_t f, const OpeningPairWinner& winner) {
            out.evidence.emplace_back(f, winner);
        };
        out.value = revised ? opening_repost_factors(data.stock, options, score, evidence, slots, tight_budget, workers, initial_workers)
                            : old(data.stock, options, score, evidence);
        return out;
    };
    // 初始借位后归还工位，后续只允许评分块之间的弹性调度借用。
    const auto expected = invoke(false, nullptr, nullptr);
    OpeningWorkerSlots slots(2);
    int workers = 0;
    const auto actual = invoke(true, &slots, &workers, [&](int initial) {
        check(initial == 3, "unexpected initial repost work slots");
        slots.release(6);
    });
    verify_slots(slots, 8);
    check(workers > 3, "repost did not expand after starting");
    Audit audit;
    audit.compare(fields(expected.value), fields(actual.value));
    audit.compare(expected.evidence.size(), actual.evidence.size());
    for (std::size_t i = 0; i < actual.evidence.size(); ++i) {
        audit.compare(expected.evidence[i].first, actual.evidence[i].first);
        audit.compare(fields(expected.evidence[i].second), fields(actual.evidence[i].second));
    }
    audit.compare(expected.scores, actual.scores);
    audit.report("elastic_repost", workers);
    benchmark("elastic_repost", [&](bool revised) {
        OpeningWorkerSlots permits(8);
        if (revised) opening_repost_factors(data.stock, options, {}, {}, &permits, tight_budget);
        else old(data.stock, options, {}, {});
        verify_slots(permits, 8);
        return 0.0;
    });
}

OpeningReplay full_replay(const Window& window, bool asymmetric) {
    std::vector<Event> events;
    const auto add = [&](Integer t, Side side, Integer id, Integer qty, Integer price) {
        events.push_back({0, window.start + t * 1000, qty, price, id, 0, 0, Kind::order, side, 'L'});
    };
    const auto trade = [&](Integer t, Integer bid, Integer ask, Integer price) {
        events.push_back({0, window.start + t * 1000, 120, price, 0, bid, ask, Kind::trade, Side::buy});
    };
    const auto cancel = [&](Integer t, Side side, Integer id) {
        events.push_back({0, window.start + t * 1000, 120, 0, id, 0, 0, Kind::cancel, side});
    };
    add(-1000, Side::buy, 1, 10'000, 100'000);
    add(-990, Side::sell, 2, 10'000, 102'500);
    for (Integer i = 0; i < 16; ++i)
        add(i, Side::buy, 100 + i, 120, 99'900);
    for (Integer i = 0; i < 64; ++i)
        add(i, Side::sell, 10 + i, 120, 102'600);
    for (Integer i = 0; i < (asymmetric ? 320 : 900); ++i) {
        const auto t = 10'000 + 100 * i, id = 10'000 + 2 * i;
        const auto price = 101'800 + i % 7 * 100;
        add(t, Side::sell, id, 120, price);
        trade(t + 1, id + 1, id, price);
    }
    for (Integer i = 0; i < 64; ++i) {
        const auto t = 10'002 + 400 * i, id = 12'000 + 2 * i;
        add(t, Side::buy, id, 120, 100'100);
        events.push_back({0, window.start + (t + 1) * 1000, 120, 100'100, 0, id, id + 1, Kind::trade, Side::sell});
    }
    for (Integer i = 0; i < 160; ++i)
        add(100'000 + i, Side::buy, 13'000 + i, 120, 100'100);
    for (Integer i = 0; i < (asymmetric ? 1100 : 4600); ++i)
        add(100'000 + i, Side::sell, 20'000 + i, 120, 101'800 + i % 7 * 100);
    for (Integer i = 0; i < 64; ++i)
        cancel(110'000 + i * 200, Side::sell, 10 + i);
    for (Integer i = 0; i < 16; ++i)
        cancel(110'001 + i * 200, Side::buy, 100 + i);
    if (asymmetric) {
        // 后续卖盘各有独立指派分量。首段的撤单和盘口变动保留重 F42 工作。
        for (Integer block = 0; block < 5; ++block) {
            const auto time = 20'000'000 + block * 2'000'000, id_base = 100'000 + block * 10'000;
            const auto price_at = [&](Integer i) { return 101'700 - block * 200 + i % 7 * 10; };
            for (Integer i = 0; i < 1'600; ++i) {
                const auto t = time + 8 * i, id = id_base + 2 * i;
                const auto price = price_at(i);
                add(t, Side::sell, id, 120, price);
                trade(t + 1, id + 1, id, price);
            }
            for (Integer i = 0; i < 2'600; ++i)
                add(time + 100'000 + i, Side::sell, id_base + 4'000 + i, 120, price_at(i));
        }
    }
    std::stable_sort(events.begin(), events.end(), [](const auto& a, const auto& b) { return a.ts < b.ts; });
    for (std::size_t i = 0; i < events.size(); ++i) events[i].seq = static_cast<Integer>(3 * i + 10);
    const auto clock = single_stock_clock(events, window);
    return replay_opening(events, clock, window, true);
}

// The quote burst and subsequent replacements saturate the reservation
// without building a 60 GiB graph. The sell burst enters priced assignment.
OpeningReplay capped_bbo_replay(const Window& window, Integer sell_width, Integer cancel_birth) {
    std::vector<Event> events;
    const auto add = [&](Integer t, Side side, Integer id, Integer qty, Integer price) {
        events.push_back({0, window.start + t, qty, price, id, 0, 0, Kind::order, side, 'L'});
    };
    const auto trade = [&](Integer t, Side active, Integer bid, Integer ask, Integer qty, Integer price) {
        events.push_back({0, window.start + t, qty, price, 0, bid, ask, Kind::trade, active});
    };
    add(-1'000, Side::buy, 1, 10'000, 100'000);
    add(-900, Side::sell, 2, 10'000, 2'000'000);
    for (Integer i = 0; i < 8'000; ++i) {
        const auto time = 40 * second + 40'000 * i, id = 500'000 + 2 * i;
        add(time, Side::buy, id, 120, 100'300);
        trade(time + 1, Side::sell, id, id + 1, 120, 100'300);
    }
    add(cancel_birth, Side::buy, 650'000, 120, 100'200);
    events.push_back({0, window.start + 42 * second, 120, 0, 650'000, 0, 0, Kind::cancel, Side::buy});
    for (Integer i = 0; i < 38'000; ++i)
        add(41 * second + i, Side::buy, 1'000'000 + i, 120, 100'200);
    for (Integer i = 0; i < sell_width; ++i) {
        const auto id = 700'000 + 2 * i;
        const auto price = 100'600 + 100 * std::min(i, sell_width - 2);
        const auto qty = i == sell_width - 1 ? 121 : 120;
        add(50 * second, Side::sell, id, qty, price);
        trade(50 * second + i + 1, Side::buy, id + 1, id, qty, price);
        add(50 * second + 50'000 + i, Side::sell, 800'000 + i, 120, 100'600 + 100 * i);
    }
    std::stable_sort(events.begin(), events.end(), [](const auto& a, const auto& b) { return a.ts < b.ts; });
    for (std::size_t i = 0; i < events.size(); ++i) events[i].seq = 3 * i + 10;
    return replay_opening(events, single_stock_clock(events, window), window, true);
}

void check_capped_bbo_overlap(const char* runtime) {
    constexpr Integer maximum = 60LL << 30, sell_width = 14'143;
    const Window window(172'160'640 * 10'000'000'000LL);
    const auto replay = capped_bbo_replay(window, sell_width, 39 * second);
    auto p = OpeningRuntime(runtime).resolve("600704", opening_date(window.day));
    p.f40 = {1'000'000, 1'000'000, double(sell_width), 1.0, 1e15, 16384.0, 0.1, 0.01};
    const auto stock = prepare_opening_candidate_stock(replay, window);
    const auto episodes = opening_f40_episodes(stock, p.f40_episode_seconds, p.f40_episode_events, p.f40.public_price);
    constexpr Integer f40_probe_cap = Integer{1} << 30;
    const auto limited = opening_f40_graph_plan(stock, episodes, p.f40, f40_probe_cap);
    check(limited.bytes == f40_probe_cap && limited.heavy_side == 1,
        "saturated F40 plan lost the heavy sell side");

    OpeningWorkerSlots slots(15);
    StreamTimings timing{};
    OpeningMatchingProfile profile;
    int admissions = 0;
    const OpeningGraphAdmission admit{maximum, [&](Integer bytes, const auto& work) {
        ++admissions;
        check(bytes > 0 && bytes <= maximum, "invalid F40 graph lease");
        work(bytes, [&](Integer requested) {
            check(requested > 0 && requested <= maximum, "shared lease exceeded the graph pool");
            return true;
        });
    }};
    opening_factor_values(replay, window, p, {maximum, &slots, &timing}, &admit, &profile);
    verify_slots(slots, 15);
    std::cout << "capped_bbo cap=" << maximum << " bbo_bytes=" << profile.f42_initial_bytes
        << " f40_handoff=" << profile.bbo.f40_handoff_bytes << " overlap_ns=" << profile.overlap_ns
        << " exposed_ns=" << profile.f42_exposed_ns << " f40_workers=" << timing[f40_workers]
        << " f42_workers=" << profile.bbo.scan_workers << " waits=" << profile.bbo.shared_budget_waits
        << " retries=" << profile.bbo.budget_retries << std::endl;
    check(profile.f42_initial_bytes < maximum && profile.f42_plan_source == OpeningBboGraphPlan::Source::streamed
        && admissions == 1
        && profile.bbo.f40_handoff_bytes >= 12 * sell_width * sell_width
        && timing[f40_sell_solve_ns] > 0, "fixture missed the compact reservation or the sell-side solver");
    check(profile.overlap_ns > 0 && profile.f42_exposed_ns == 0 && timing[f40_workers] >= 10
        && profile.bbo.scan_workers <= 6 && !profile.bbo.shared_budget_waits && !profile.bbo.budget_retries,
        "capped F42 failed to finish in the F40 overlap window");

    const auto short_life = capped_bbo_replay(window, 0, 40 * second + 318'500'000);
    const auto short_stock = prepare_opening_candidate_stock(short_life, window);
    const auto moves = opening_bbo_moves(short_life, window);
    const auto plan = opening_bbo_graph_plan(short_stock, moves, p.bbo, maximum);
    check(plan.stream_lanes && plan.bytes <= (Integer{2} << 30), "expired quote history inflated the BBO graph lease");
    OpeningGraphBudget budget(plan.bytes);
    OpeningBboMemoryGate recorded(plan.bytes, 0, true);
    OpeningBboDiagnostics diagnostics;
    const auto stream = opening_bbo_matches_shared(short_stock, moves, p.bbo, budget, &slots,
        {}, nullptr, &diagnostics, &recorded, plan.stream_lanes);
    const auto standalone_bytes = opening_bbo_graph_bytes(short_stock, moves, p.bbo, maximum);
    check(standalone_bytes < maximum, "standalone BBO lost the compact reservation");
    const auto reference = opening_bbo_matches(short_stock, moves, p.bbo, maximum);
    const auto standalone = opening_bbo_matches(short_stock, moves, p.bbo, standalone_bytes, &slots);
    verify_slots(slots, 15);
    Audit audit;
    audit.compare(reference.retained_edges, stream.retained_edges);
    audit.compare(reference.retained_edges, standalone.retained_edges);
    for (std::size_t factor = 0; factor < stream.selected.size(); ++factor) {
        compare_records(audit, reference.selected[factor], stream.selected[factor]);
        compare_records(audit, reference.selected[factor], standalone.selected[factor]);
    }
    audit.compare(reference.factors.values, stream.factors.values);
    audit.compare(reference.factors.values, standalone.factors.values);
    check(diagnostics.budget_retries == 0 && recorded.waits() == 0 && recorded.peak_bytes() <= plan.bytes,
        "streaming F42 exceeded the compact reservation");
    audit.report("compact_bbo_lanes", 16);
    std::cout << "compact_bbo reservation=" << plan.bytes << " peak_charged=" << recorded.peak_bytes() << std::endl;
}

void compare_full(Audit& audit, const OpeningScoredStock& a, const OpeningScoredStock& b) {
    for (std::size_t i = 0; i < a.values.size(); ++i) {
        audit.compare(a.values[i], b.values[i], opening_old_columns[i]);
    }
    audit.compare(a.orders.size(), b.orders.size());
    for (std::size_t i = 0; i < a.orders.size(); ++i) {
        const auto& x = a.orders[i];
        const auto& y = b.orders[i];
        audit.compare(std::tie(x.id, x.side, x.values), std::tie(y.id, y.side, y.values));
        for (std::size_t j = 0; j < x.observed.size(); ++j) audit.compare(x.observed.test(j), y.observed.test(j));
    }
    audit.compare(a.mechanisms.size(), b.mechanisms.size());
    for (std::size_t i = 0; i < a.mechanisms.size(); ++i) {
        audit.compare(a.mechanisms[i].family, b.mechanisms[i].family);
        for (std::size_t j = 0; j < a.mechanisms[i].observed.size(); ++j)
            audit.compare(a.mechanisms[i].observed.test(j), b.mechanisms[i].observed.test(j));
    }
    compare_records(audit, a.template_winners, b.template_winners);
    compare_records(audit, a.f40_edges, b.f40_edges);
    compare_records(audit, a.f63_evidence, b.f63_evidence);
    const auto counts = [](const auto& r) {
        const auto& p = r.pair_candidates;
        return std::tie(r.retreats, r.pair_winners, r.chain_edges, r.chain_components, r.chain_paths,
            p.window, p.admitted, p.cancel_first, p.replacement_first, p.special_positive_gap_edges,
            r.f40_episodes, r.f40_eligible, r.f40_positive, r.f40_matches, r.f40_paths, r.f40_max_component_edges,
            r.bbo_edges, r.bbo_matches, r.bbo_moves, r.template_assignments, r.template_actions, r.aggressive_orders,
            r.aggressive_clusters, r.censored_nodes, r.positive_count_numerator, r.censored_positive_count_numerator);
    };
    audit.compare(counts(a.matching), counts(b.matching));
}

void check_full(decltype(&opening_scored_orders) old, const char* runtime, bool asymmetric, bool measure) {
    const Window window(172'160'640 * 10'000'000'000LL);
    const auto replay = full_replay(window, asymmetric);
    auto p = OpeningRuntime(runtime).resolve("600704", opening_date(window.day));
    p.f40.wall_ns = second;
    p.f40.maximum_event_gap = 30'000;
    p.f40.maximum_price_gap = asymmetric ? 7.0 : 0.0;
    p.f40.event_scale = asymmetric ? 25'000.0 : 1e15;
    const auto expected = old(replay, window, p, {tight_budget});
    std::cout << "full baseline orders=" << expected.orders.size() << " f40_episodes=" << expected.matching.f40_episodes
        << " f40_eligible=" << expected.matching.f40_eligible << " f40_positive=" << expected.matching.f40_positive
        << " bbo_own=" << expected.matching.bbo_edges[0] << " bbo_opposite=" << expected.matching.bbo_edges[1]
        << " templates=" << expected.template_winners.size() << std::endl;
    check(expected.orders.size() >= 5000 && expected.matching.f40_positive > 10000
        && expected.matching.bbo_edges[0] > 1000 && expected.matching.bbo_edges[1] > 1000
        && !expected.template_winners.empty(), "full replay fixture has insufficient coverage");
    for (const int threads : {1, 4, 16}) {
        OpeningWorkerSlots slots(threads - 1);
        StreamTimings timing{};
        std::uint64_t overlap_ns = 0;
        unsigned graph_admissions = 0;
        const OpeningGraphAdmission admit{tight_budget, [&](Integer bytes, const auto& work) {
            ++graph_admissions;
            check(bytes > 0 && bytes <= tight_budget, "invalid estimated stock graph budget");
            work(bytes, [&](Integer requested) { return requested <= tight_budget; });
        }, true};
        const auto actual = opening_scored_orders_admitted(replay, window, p,
            {tight_budget, &slots, &timing}, admit, overlap_ns);
        const bool concurrent = asymmetric && threads > 1;
        check(!concurrent || (graph_admissions == 1 && overlap_ns > 0), "F42 did not overlap the large F40 assignment");
        check(concurrent || overlap_ns == 0, "unexpected concurrent matching");
        verify_slots(slots, threads - 1);
        Audit audit;
        compare_full(audit, expected, actual);
        audit.report("full_scoring", threads);
        std::cout << "full orders=" << actual.orders.size() << " f40_positive=" << actual.matching.f40_positive
            << " bbo_edges=" << actual.matching.bbo_edges[0] + actual.matching.bbo_edges[1]
            << " template_winners=" << actual.template_winners.size() << " f40_workers=" << timing[f40_workers]
            << " bbo_workers=" << timing[f42_workers] << " graph_admissions=" << graph_admissions
            << " f40_sell_solve_s=" << timing[f40_sell_solve_ns] / 1e9
            << " f42_match_s=" << timing[f42_match_ns] / 1e9 << " overlap_s=" << overlap_ns / 1e9 << std::endl;
    }
    if (asymmetric) {
        const auto stock = prepare_opening_candidate_stock(replay, window);
        const auto episodes = opening_f40_episodes(stock, p.f40_episode_seconds, p.f40_episode_events, p.f40.public_price);
        const auto moves = opening_bbo_moves(replay, window);
        const auto f40_bytes = opening_f40_graph_bytes(stock, episodes, p.f40, tight_budget);
        const auto bbo_bytes = opening_bbo_graph_bytes(stock, moves, p.bbo, tight_budget);
        struct AdmissionCase { int threads; bool guarded, available; };
        for (const auto& [threads, guarded, available] : std::array{
                AdmissionCase{1, false, true}, AdmissionCase{4, false, true}, AdmissionCase{16, false, true},
                AdmissionCase{4, true, true}, AdmissionCase{16, true, true}, AdmissionCase{4, false, false}}) {
            // 两边初始额度差一字节才能并存。构图归还后应完整接纳 F42。
            const auto cap = guarded ? std::max(f40_bytes, bbo_bytes) : f40_bytes + bbo_bytes - 1;
            check(cap < tight_budget && cap >= bbo_bytes, "invalid isolated-budget fixture");
            OpeningWorkerSlots slots(threads - 1);
            std::vector<Integer> reservations;
            const OpeningGraphAdmission admit{cap, [&](Integer bytes, const auto& work) {
                reservations.push_back(bytes);
                work(bytes, [&](Integer requested) {
                    check(requested > 0 && requested <= cap, "replacement exceeded the matching pool");
                    return available || requested <= bytes;
                });
            }};
            OpeningBboDiagnostics diagnostics;
            std::uint64_t overlap_ns = 0;
            const auto actual = opening_scored_orders_admitted(replay, window, p, {cap, &slots}, admit,
                overlap_ns, &diagnostics);
            if (threads == 1 || !available) {
                check(overlap_ns == 0 && reservations == std::vector<Integer>({f40_bytes, bbo_bytes}),
                    "F42 started without an available worker and its complete budget");
            } else {
                check(overlap_ns > 0 && reservations == std::vector<Integer>{f40_bytes} &&
                    diagnostics.f40_handoff_bytes > 0 && diagnostics.f40_handoff_bytes < f40_bytes,
                    "F42 did not overlap after F40 returned unused workspace");
                check((diagnostics.f40_handoff_bytes + bbo_bytes > cap) == guarded,
                    "fixture did not exercise the expected concurrent memory envelope");
            }
            check(diagnostics.budget_retries == 0, "F42 exceeded its independent reservation");
            verify_slots(slots, threads - 1);
            Audit audit;
            compare_full(audit, expected, actual);
            audit.report("isolated_graph_budget", threads);
            std::cout << "matching_handoff threads=" << threads << " cap=" << cap << " f40_initial=" << f40_bytes
                << " f40_live=" << diagnostics.f40_handoff_bytes << " f42_budget=" << bbo_bytes
                << " overlap_ns=" << overlap_ns << " f42_workers=" << diagnostics.scan_workers
                << " retries=" << diagnostics.budget_retries << " budget_waits=" << diagnostics.shared_budget_waits
                << std::endl;
        }
    }
    if (!measure) return;
    for (const int threads : {1, 4, 16}) {
        const auto label = std::string(asymmetric ? "f40_f42_overlap_" : "full_scoring_") + std::to_string(threads) + "T";
        benchmark(label.c_str(), [&](bool revised) {
            OpeningWorkerSlots permits(threads - 1);
            StreamTimings timing{};
            (revised ? opening_scored_orders : old)(replay, window, p, {tight_budget, &permits, &timing});
            verify_slots(permits, threads - 1);
            return timing[f42_match_ns] / 1e9;
        });
    }
}

}  // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4,
            "usage: sse340_stage4b_extreme_check BASELINE_SO RUNTIME_JSON bbo|bbo-streaming|f40|f40-components|repost|full|overlap|capped-overlap|all");
        const Baseline base(argv[1]);
        const std::string_view suite(argv[3]);
        if (suite == "all") check_shared_bbo_budget();
        if (suite == "capped-overlap" || suite == "all") check_capped_bbo_overlap(argv[2]);
        if (suite == "bbo" || suite == "bbo-streaming" || suite == "all") {
            const auto old = base.lookup<Bbo>("_ZN6sse34019opening_bbo_matchesERKNS_21OpeningCandidateStockESt4spanIKNS_14OpeningBboMoveELm18446744073709551615EERKSt5arrayINS_17OpeningBboOptionsELm2EElPSt18counting_semaphoreILl16EERKSt8functionIFvlmdbEERKSF_IFvmRKNS_15OpeningBboMatchEEEPS7_ImLm30EE");
            if (suite != "bbo-streaming") check_bbo(old, suite == "bbo");
            if (suite != "bbo") check_bbo_streaming(old);
        }
        if (suite == "f40" || suite == "all")
            check_f40(base.lookup<decltype(&match_f40_opening)>("_ZN6sse34017match_f40_openingERKNS_21OpeningCandidateStockESt4spanIKNS_10F40EpisodeELm18446744073709551615EERKNS_19F40CandidateOptionsElPSt18counting_semaphoreILl16EEbPSt5arrayImLm30EE"));
        if (suite == "f40-components")
            check_f40_components(base.lookup<decltype(&match_f40_opening)>("_ZN6sse34017match_f40_openingERKNS_21OpeningCandidateStockESt4spanIKNS_10F40EpisodeELm18446744073709551615EERKNS_19F40CandidateOptionsElPSt18counting_semaphoreILl16EEbPSt5arrayImLm30EE"));
        if (suite == "repost" || suite == "all")
            check_repost(base.lookup<Repost>("_ZN6sse34022opening_repost_factorsERKNS_21OpeningCandidateStockERKNS_20OpeningRepostOptionsERKSt8functionIFvlmdbEERKS6_IFvmRKNS_17OpeningPairWinnerEEE"));
        if (suite == "full" || suite == "overlap" || suite == "all") {
            const auto old = base.lookup<decltype(&opening_scored_orders)>("_ZN6sse34021opening_scored_ordersERKNS_13OpeningReplayERKNS_6WindowERKNS_22OpeningScoreParametersERKNS_21OpeningScoreResourcesE");
            if (suite != "overlap") check_full(old, argv[2], false, suite == "full");
            if (suite != "full") check_full(old, argv[2], true, suite == "overlap");
        }
        check(suite == "all" || suite == "bbo" || suite == "bbo-streaming" || suite == "f40" || suite == "f40-components"
            || suite == "repost" || suite == "full" || suite == "overlap" || suite == "capped-overlap", "unknown Stage 4B suite");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << std::endl;
        return 1;
    }
}
