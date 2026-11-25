#include "opening_attribution.hpp"

#include <bit>
#include <dlfcn.h>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <malloc.h>
#include <tuple>
#include <unistd.h>

namespace {
using namespace sse340;
using Clock = std::chrono::steady_clock;
constexpr Integer gib = Integer{1} << 30;
constexpr Integer budget = 6 * gib;
constexpr std::array thread_counts{1, 8, 16};

void check(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

class Baseline {
public:
    explicit Baseline(const char* path) : library_(dlopen(path, RTLD_NOW | RTLD_LOCAL | RTLD_DEEPBIND)) {
        if (!library_) throw std::runtime_error(dlerror());
    }
    ~Baseline() { dlclose(library_); }
    Baseline(const Baseline&) = delete;
    Baseline& operator=(const Baseline&) = delete;

    template<class Function>
    Function lookup(Function current) const {
        Dl_info definition{};
        check(dladdr(reinterpret_cast<const void*>(current), &definition) && definition.dli_sname,
            "could not identify the current F40 symbol");
        const auto entry = dlsym(library_, definition.dli_sname);
        if (!entry) throw std::runtime_error(dlerror());
        Dl_info baseline{};
        check(dladdr(entry, &baseline) && baseline.dli_fbase != definition.dli_fbase,
            "frozen F40 call resolved to the current library");
        return reinterpret_cast<Function>(entry);
    }

private:
    void* library_;
};

void check_slots(OpeningWorkerSlots& slots, int threads) {
    int returned = 0;
    while (slots.try_acquire()) ++returned;
    if (returned) slots.release(returned);
    check(returned == threads - 1, "F40 worker permits leaked");
}

struct Fixture {
    OpeningCandidateStock stock{Window{0}, {}, {}, {}, {}, {}, {}, {}};
    F40CandidateOptions options;
    std::vector<Lifecycle> lives;
    std::vector<PublicOrder> orders;
    std::vector<F40Episode> episodes;
    Integer expected_edges{};

    Fixture(Integer width, bool ties, bool both_sides)
        : options{second, 4 * width + 512, static_cast<double>(width), 1.0, 1e300, 2048.0, 1.0, 0.01},
          lives(2 * width + (both_sides ? 128 : 0)), orders(lives.size()),
          expected_edges(width * width + (both_sides ? 64 * 64 : 0)) {
        stock.orders.reserve(lives.size());
        const auto build_side = [&](Side side, Integer count) {
            const auto group = ties ? 2 : 1;
            const auto price = [&](Integer i) { return 100'000 + 100 * (i / group); };
            for (Integer i = 0; i < count; ++i) {
                const auto slot = add(side, 0, price(i));
                episodes.push_back({slot, price(i), stock.window.start + second, lives[slot].submit_seq, 100.0});
            }
            for (Integer i = 0; i < count; ++i) add(side, 2 * second, price(i));
        };
        build_side(Side::sell, width);
        if (both_sides) build_side(Side::buy, 64);
        // Input order is not chronological. The matching API must restore the frozen axes.
        std::reverse(episodes.begin(), episodes.end());
    }

    std::size_t add(Side side, Integer time, Integer price) {
        const auto slot = stock.orders.size();
        auto& life = lives.at(slot);
        life.order_id = life.submit_seq = static_cast<Integer>(slot + 1);
        life.price = price;
        life.submit_ts = stock.window.start + time;
        life.quantity = life.visible_initial_quantity = 100;
        life.count_eligible = true;
        orders[slot].add_source = 1;
        stock.orders.push_back({&life, &orders[slot], nullptr, side, false});
        return slot;
    }
};

using Match = decltype(&match_f40_opening);
using Score = decltype(&score_f40_opening);
using ScoreRow = std::tuple<Integer, std::size_t, std::uint64_t, bool>;

auto bits(double value) { return std::bit_cast<std::uint64_t>(value); }

F40Matching match(const Fixture& data, Match run, int threads, bool capture, StreamTimings& timing,
    Integer graph_budget = budget) {
    OpeningWorkerSlots slots(threads - 1);
    try {
        auto result = run(data.stock, data.episodes, data.options, graph_budget, &slots, capture, &timing);
        check_slots(slots, threads);
        return result;
    } catch (...) {
        check_slots(slots, threads);
        throw;
    }
}

OpeningF40Factors score(const Fixture& data, Score run, const F40Matching& graph,
    std::vector<ScoreRow>* rows = nullptr) {
    OpeningOrderScoreSink sink;
    if (rows) sink = [&](Integer order, std::size_t factor, double value, bool observed) {
        rows->emplace_back(order, factor, bits(value), observed);
    };
    return run(data.stock, data.episodes, graph, 1.5, second, sink);
}

void compare_edges(std::span<const F40Match> old, std::span<const F40Match> current, const char* failure) {
    check(old.size() == current.size(), failure);
    for (std::size_t i = 0; i < old.size(); ++i) {
        const auto& a = old[i];
        const auto& b = current[i];
        check(std::tuple(a.episode, a.replacement, bits(a.weight)) ==
            std::tuple(b.episode, b.replacement, bits(b.weight)), failure);
    }
}

OpeningAttribution audit(const Fixture& data, const F40Matching& match, decltype(&opening_attribution) run) {
    OpeningScoredStock scored{};
    for (const auto& edge : match.selected) {
        const auto& episode = data.episodes[edge.episode];
        const auto& source = *data.stock.orders[episode.order_slot].life;
        const auto& target = *data.stock.orders[edge.replacement].life;
        scored.f40_edges.push_back({static_cast<Integer>(edge.episode), target.order_id, edge.weight,
            episode.end_sequence, target.submit_seq, source.order_id});
    }
    OpeningScoreParameters parameters{};
    return run(scored, "2025-07-16", "600001", parameters);
}

void exact(const char* name, const Fixture& data, const Baseline& baseline) {
    StreamTimings timing{};
    const auto old = match(data, baseline.lookup(match_f40_opening), 1, true, timing);
    check(std::ssize(old.candidates) == data.expected_edges, "fixture produced an unexpected positive edge count");
    check(old.selected.size() == data.episodes.size(), "fixture did not select one edge per row");
    std::vector<ScoreRow> old_rows;
    const auto old_score = score(data, baseline.lookup(score_f40_opening), old, &old_rows);
    const auto old_audit = audit(data, old, baseline.lookup(opening_attribution));

    for (const auto threads : thread_counts) {
        timing = {};
        const auto current = match(data, match_f40_opening, threads, true, timing);
        check(timing[f40_workers] == static_cast<std::uint64_t>(threads), "F40 worker count differs");
        check(old.components == current.components && old.maximum_component_edges == current.maximum_component_edges,
            "F40 component count or maximum degree differs");
        for (std::size_t side = 0; side < current.scans.size(); ++side) {
            check(old.scans[side].eligible == current.scans[side].eligible &&
                old.scans[side].positive == current.scans[side].positive, "F40 scan totals differ");
        }
        compare_edges(old.candidates, current.candidates, "F40 positive edges differ");
        compare_edges(old.selected, current.selected, "F40 selected edges differ");
        StreamTimings lean_timing{};
        const auto lean = match(data, match_f40_opening, threads, false, lean_timing);
        check(lean.candidates.empty() && lean_timing[f40_workers] == static_cast<std::uint64_t>(threads),
            "F40 normal path returned audit candidates or used an unexpected worker count");
        compare_edges(old.selected, lean.selected, "F40 normal-path selected edges differ");
        std::vector<ScoreRow> rows;
        const auto current_score = score(data, score_f40_opening, current, &rows);
        check(old_rows == rows && old_score.valid_paths == current_score.valid_paths,
            "F40 order supports differ");
        const auto& a = old_score.factors;
        const auto& b = current_score.factors;
        check(a.denominator == b.denominator && a.orders == b.orders && a.observed == b.observed,
            "F40 support counters differ");
        for (std::size_t side = 0; side < a.orders.size(); ++side)
            check(bits(a.values[side][0]) == bits(b.values[side][0]) &&
                bits(a.numerators[side][0]) == bits(b.numerators[side][0]), "F40 binary64 support reductions differ");
        const auto current_audit = audit(data, current, opening_attribution);
        check(old_audit.content_sha256 == current_audit.content_sha256 &&
            old_audit.verification_json == current_audit.verification_json, "F40 audit receipt differs");
        for (std::size_t i = 0; i < old_audit.tables.size(); ++i)
            check(old_audit.tables[i].logical_fingerprint == current_audit.tables[i].logical_fingerprint,
                "F40 logical table fingerprint differs");
        std::cout << name << " exact threads=" << threads << " positive_edges=" << current.candidates.size()
            << " selected_edges=" << current.selected.size() << " support_rows=" << rows.size()
            << " max_component_edges=" << current.maximum_component_edges
            << " assignment_workers=" << current.maximum_assignment_workers
            << " normal_assignment_workers=" << lean.maximum_assignment_workers << " f40_matching_edges="
            << current_audit.tables[3].logical_fingerprint << " content_sha256=" << current_audit.content_sha256
            << " 0-ULP slots-restored" << std::endl;
    }
}

struct Measurement {
    double wall{}, cpu{}, scan{}, graph{}, solve{};
    long peak{};
    std::uint64_t workers{};

    void add(const Measurement& x) {
        wall += x.wall;
        cpu += x.cpu;
        scan += x.scan;
        graph += x.graph;
        solve += x.solve;
        peak = std::max(peak, x.peak);
    }
};

double process_cpu() {
    timespec time{};
    check(clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &time) == 0, "cannot read process CPU time");
    return time.tv_sec + time.tv_nsec / 1e9;
}

Measurement measure(const Fixture& data, Match matcher, Score scorer, int threads) {
    Measurement out;
    StreamTimings timing{};
    // Start each same-process round after returning free allocator pages.
    malloc_trim(0);
    const auto page_kib = sysconf(_SC_PAGESIZE) / 1024;
    check(page_kib > 0, "cannot read host page size");
    const auto sample = [&] {
        std::ifstream statm("/proc/self/statm");
        long virtual_pages{}, resident_pages{};
        if (statm >> virtual_pages >> resident_pages) out.peak = std::max(out.peak, resident_pages * page_kib);
    };
    sample();
    std::jthread rss([&](std::stop_token stop) {
        while (!stop.stop_requested()) {
            sample();
            std::this_thread::sleep_for(std::chrono::milliseconds(4));
        }
    });
    const auto before = process_cpu();
    const auto start = Clock::now();
    {
        const auto result = match(data, matcher, threads, false, timing);
        check(result.scans[0].positive + result.scans[1].positive == data.expected_edges, "bench workload differs");
        check(score(data, scorer, result).valid_paths == std::ssize(data.episodes), "bench support differs");
    }
    out.wall = std::chrono::duration<double>(Clock::now() - start).count();
    out.cpu = process_cpu() - before;
    rss.request_stop();
    rss.join();
    sample();
    out.scan = (timing[f40_buy_scan_ns] + timing[f40_sell_scan_ns]) / 1e9;
    out.graph = (timing[f40_buy_graph_ns] + timing[f40_sell_graph_ns]) / 1e9;
    out.solve = (timing[f40_buy_solve_ns] + timing[f40_sell_solve_ns]) / 1e9;
    out.workers = timing[f40_workers];
    return out;
}

void benchmark(const char* name, const Fixture& data, const Baseline& baseline) {
    const auto old_match = baseline.lookup(match_f40_opening);
    const auto old_score = baseline.lookup(score_f40_opening);
    for (const auto threads : thread_counts) {
        std::array<Measurement, 2> totals{};
        for (const int current : {0, 1, 1, 0}) {
            const auto item = measure(data, current ? match_f40_opening : old_match,
                current ? score_f40_opening : old_score, threads);
            totals[current].add(item);
            std::cout << name << " threads=" << threads << (current ? " new" : " old")
                << " wall_s=" << item.wall << " core_s=" << item.cpu << " scan_s=" << item.scan
                << " graph_s=" << item.graph << " solve_s=" << item.solve << " peak_KiB=" << item.peak
                << " workers=" << item.workers << std::endl;
        }
        const auto& [old, current] = totals;
        std::cout << name << " ABBA threads=" << threads << " wall_s_old_new=" << old.wall << '/' << current.wall
            << " core_s_old_new=" << old.cpu << '/' << current.cpu << " peak_KiB_old_new=" << old.peak << '/' << current.peak
            << " effective_cores_old_new=" << old.cpu / old.wall << '/' << current.cpu / current.wall
            << " wall_gain_pct=" << 100 * (1 - current.wall / old.wall)
            << " rss_gain_pct=" << 100.0 * (old.peak - current.peak) / old.peak << std::endl;
    }
}

void admission(const Fixture& data) {
    StreamTimings timing{};
    bool rejected = false;
    try {
        match(data, match_f40_opening, 16, false, timing, gib / 16);
    } catch (const OpeningBudgetExceeded&) {
        rejected = true;
    }
    check(rejected, "F40 did not reject an insufficient CSR reservation");
    const auto reduced = match(data, match_f40_opening, 16, false, timing, data.expected_edges * 24);
    check(std::ssize(reduced.selected) == std::ssize(data.episodes), "F40 did not complete with the reduced budget");
    std::cout << "budget rejection and reduced-budget retry restored all slots" << std::endl;
}

void filtered(const Baseline& baseline) {
    Fixture data(290, true, true);
    for (std::size_t slot = 0; slot < data.lives.size(); ++slot) {
        // Interleave components on both sorted axes and force the sequence
        // filter to take the nonmonotone path within the replacement window.
        auto& life = data.lives[slot];
        const auto price_group = (life.price / 100) % 2;
        life.price = 100'000 + price_group * 10'000;
        if (life.submit_ts > data.stock.window.start + second)
            life.submit_ts -= static_cast<Integer>(data.lives.size() - slot) * 100;
        if (slot % 11 == 0) life.submit_seq -= 500;
        if (slot % 7 == 0) life.quantity = 130;
        if (slot % 17 == 0) data.orders[slot].add_source = absent;
    }
    for (auto& episode : data.episodes) episode.price = data.lives[episode.order_slot].price;
    data.options.maximum_price_gap = 0.0;
    const auto old_match = baseline.lookup(match_f40_opening);
    std::size_t displayed_edges = 0;
    for (const bool public_price : {false, true}) {
        data.options.public_price = public_price;
        StreamTimings timing{};
        const auto old = match(data, old_match, 1, true, timing);
        const auto current = match(data, match_f40_opening, 16, true, timing);
        check(old.components == 3 && current.components == old.components, "interleaved component fixture differs");
        check(current.candidates.size() > displayed_edges, "public-price boundary did not admit hidden orders");
        displayed_edges = current.candidates.size();
        compare_edges(old.candidates, current.candidates, "filtered candidate edges differ");
        compare_edges(old.selected, current.selected, "filtered selected edges differ");
        std::cout << "filtered public_price=" << public_price << " components=" << current.components
            << " edges=" << current.candidates.size() << " 0-ULP slots-restored" << std::endl;
    }
    data.options.penalty = 1.0;
    StreamTimings timing{};
    const auto empty = match(data, match_f40_opening, 16, true, timing);
    check(empty.candidates.empty() && empty.selected.empty() && empty.components == 0 &&
        empty.scans[0].eligible + empty.scans[1].eligible > 0, "eligible-only fixture formed a positive graph");
}
}  // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 3, "usage: sse_s4c_f40_check BASELINE_SO exact|bench");
        const Baseline baseline(argv[1]);
        const Fixture unique(5800, false, false);
        const Fixture ties(4200, true, true);
        std::cout << std::fixed << std::setprecision(6);
        if (std::string_view(argv[2]) == "exact") {
            filtered(baseline);
            exact("distinct", unique, baseline);
            exact("ties", ties, baseline);
            admission(ties);
        } else {
            check(std::string_view(argv[2]) == "bench", "unknown F40 test mode");
            benchmark("distinct", unique, baseline);
            benchmark("ties", ties, baseline);
        }
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
