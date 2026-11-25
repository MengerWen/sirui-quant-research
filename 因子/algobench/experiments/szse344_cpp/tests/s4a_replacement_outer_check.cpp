#include "s2c_dynamic_workstealing_check.hpp"
#include "s4a_edge_capture.hpp"
#include "../../../native/kernels/bbo_sweep/bbo_replacement_outer_v1.hpp"

#include <algorithm>
#include <cstdlib>
#include <dlfcn.h>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string_view>

namespace {

using Run = void (*)(int, int, bool, S2cRunResult&, std::vector<s4a::Edge>&);

struct Library {
    explicit Library(const char* name) : handle(dlopen(name, RTLD_NOW | RTLD_LOCAL)) {
        if (!handle) throw std::runtime_error(dlerror());
        run = reinterpret_cast<Run>(dlsym(handle, "run_s4a_case"));
        if (!run) {
            const std::string error = dlerror();
            dlclose(handle);
            throw std::runtime_error(error);
        }
    }
    ~Library() { dlclose(handle); }
    Library(const Library&) = delete;
    Library& operator=(const Library&) = delete;
    void* handle;
    Run run = nullptr;
};

struct ChunkTrace {
    std::int64_t chunks = 0, batch = 0, fallback = 0, graph_ns = 0;
    std::int64_t candidates = 0, pruned = 0;
    std::array<std::int64_t, 2> side_windows{}, old_batch{}, old_fallback{};
    bool retry = false;
};

ChunkTrace run_with_trace(const Library& library, int shape, int permits, bool verify,
        S2cRunResult& result, std::vector<s4a::Edge>& edges) {
    ChunkTrace trace;
    if (shape < 5) {
        library.run(shape, permits, verify, result, edges);
        return trace;
    }
    std::stringstream logs;
    auto* original = std::clog.rdbuf(logs.rdbuf());
    try {
        library.run(shape, permits, verify, result, edges);
    } catch (...) {
        std::clog.rdbuf(original);
        std::clog << logs.str();
        throw;
    }
    std::clog.rdbuf(original);
    for (std::string line; std::getline(logs, line);) {
        std::istringstream fields(line);
        std::string marker;
        fields >> marker;
        if (marker == "SZSE344_BBO_UNIFIED_WORKERS") {
            std::int64_t workers = 0, action_slots = 0;
            fields >> workers >> trace.chunks >> action_slots >> trace.side_windows[0] >> trace.side_windows[1];
        } else if (marker == "SZSE344_BBO_REPLACEMENT_OUTER") {
            fields >> trace.candidates >> trace.pruned >> trace.batch >> trace.fallback;
        } else if (marker == "SZSE344_BBO_GRAPH_UNIFIED") {
            fields >> trace.graph_ns;
        } else if (marker == "SZSE344_BBO_UNIFIED_FALLBACK") {
            trace.retry = true;
        } else if (marker == "S4A_BASELINE_CHUNK") {
            std::size_t side = 0;
            std::int64_t pairs = 0;
            bool batch = false;
            fields >> side >> pairs >> batch;
            ++(batch ? trace.old_batch : trace.old_fallback).at(side);
        }
    }
    std::cout << "CHUNK_TRACE chunks=" << trace.chunks << " graph_ns=" << trace.graph_ns
        << " buy_windows=" << trace.side_windows[0] << " sell_windows=" << trace.side_windows[1]
        << " replacement_candidates=" << trace.candidates << " replacement_pruned=" << trace.pruned
        << " batch_chunks=" << trace.batch << " fallback_chunks=" << trace.fallback
        << " baseline_buy_batch=" << trace.old_batch[0] << " baseline_sell_batch=" << trace.old_batch[1]
        << " baseline_buy_fallback=" << trace.old_fallback[0] << " baseline_sell_fallback=" << trace.old_fallback[1]
        << " unified_retry=" << trace.retry << '\n' << std::flush;
    return trace;
}

void exact_kernel() {
    using namespace algobench::bbo_sweep;
    const std::array<ReplacementActionKey, 4> keys{{{12, 4, 8, 0}, {12, 4, 8, 1}, {12, 4, 5, 2}, {12, 3, 9, 3}}};
    const auto key = [&](auto cancel) { return keys[cancel]; };
    const std::array<std::uint32_t, 2> kinds{0xAAAAAAAAU, 0x01U};
    std::array<double, 35> weights;
    weights.fill(0.5);
    const std::array<std::array<double, 2>, 2> maxima{{{0.5, 0.5}, {0.5, 0.5}}};
    ReplacementWinnersV1 winners;
    winners.reset(35, 0.25);
    winners.consume(0, 35, weights, kinds, maxima, {0.5, 0.5}, keys[1], key);
    if (winners.cancels()[0] != -1) throw std::logic_error("penalty admitted as an edge");
    winners.consume(0, 35, weights, kinds, maxima, {1.0, 1.0}, keys[1], key);
    if (!winners.defeats(0, 35, 0.49) || winners.defeats(0, 35, 0.5)) {
        throw std::logic_error("tile bound dropped equality or failed to update");
    }
    const std::array<std::pair<int, int>, 7> ties{{{0, 0}, {1, 0}, {2, 2}, {3, 3}, {2, 3}, {1, 3}, {0, 3}}};
    for (const auto& [cancel, expected] : ties) {
        winners.consume(0, 35, weights, kinds, maxima, {1.0, 1.0}, keys[cancel], key);
        if (winners.cancels()[0] != expected) throw std::logic_error("incorrect equal-score winner");
    }
    for (const auto cancel : winners.cancels()) {
        if (cancel != 3) throw std::logic_error("tail and vector winners differ");
    }
    winners.reset(35, 0.25);
    winners.consume(1, 34, weights, kinds, maxima, {1.0, 0.5}, keys[2], key);
    if (winners.cancels()[0] != -1 || winners.cancels()[1] != -1 || winners.cancels()[2] != 2
            || winners.cancels()[32] != -1 || winners.cancels()[33] != 2 || winners.cancels()[34] != -1) {
        throw std::logic_error("misaligned slices selected an ineligible quote");
    }
}

void print(const char* tag, int shape, int workers, const S2cRunResult& run) {
    std::cout << tag << " shape=" << shape << " threads=" << workers
        << " bbo_wall=" << run.bbo.wall_seconds << " bbo_cpu=" << run.bbo.cpu_seconds
        << " full_wall=" << run.full.wall_seconds << " full_cpu=" << run.full.cpu_seconds
        << " rss_kib=" << run.max_rss_kib << " edges=" << run.bbo_edges << " matches=" << run.bbo_matches
        << " enumerated=" << run.bbo_enumerated << " scored=" << run.bbo_scored
        << " ordering_ns=" << run.bbo_ordering_ns << " assignment_ns=" << run.bbo_assignment_ns
        << " orders=" << run.orders << '\n' << std::flush;
}

void verify(const Library& baseline, const Library& current, int shape, bool all_workers) {
    S2cRunResult reference;
    std::vector<s4a::Edge> reference_edges;
    const auto old = run_with_trace(baseline, shape, 15, true, reference, reference_edges);
    print("VERIFY_BASELINE", shape, 16, reference);
    if (shape >= 5 && (old.side_windows[0] <= 64'000'000 || old.side_windows[1] <= 1'024'000'000
            || old.old_fallback[0] == 0 || old.old_fallback[1] == 0 || old.old_batch[0] || old.old_batch[1]
            || old.old_fallback[0] + old.old_fallback[1] != old.chunks || old.retry || old.graph_ns <= 0)) {
        throw std::logic_error("baseline fixture did not reproduce the batch cap on both sides");
    }
    if (reference_edges.size() != static_cast<std::size_t>(reference.bbo_edges)) {
        throw std::logic_error("reference capture does not cover every retained edge");
    }
    for (const auto permits : {0, 3, 15}) {
        if (!all_workers && permits != 15) continue;
        S2cRunResult candidate;
        std::vector<s4a::Edge> candidate_edges;
        const auto next = run_with_trace(current, shape, permits, true, candidate, candidate_edges);
        if (shape >= 5 && (next.side_windows != old.side_windows || next.fallback != 0
                || next.batch != next.chunks || next.chunks <= 256 || next.retry || next.graph_ns <= 0)) {
            throw std::logic_error("chunk cap regression: every dispatched chunk must use replacement outer");
        }
        if (reference.sections != candidate.sections || reference.fields != candidate.fields) {
            const auto mismatch = std::mismatch(reference.fields.begin(), reference.fields.end(),
                candidate.fields.begin(), candidate.fields.end());
            throw std::logic_error("verification field mismatch at "
                + std::to_string(mismatch.first - reference.fields.begin()));
        }
        if (reference_edges != candidate_edges) {
            const auto mismatch = std::mismatch(reference_edges.begin(), reference_edges.end(),
                candidate_edges.begin(), candidate_edges.end());
            throw std::logic_error("verification BBO edge mismatch at "
                + std::to_string(mismatch.first - reference_edges.begin()));
        }
        print("VERIFY_0_ULP", shape, permits + 1, candidate);
        std::cout << "exact_edges=" << candidate_edges.size() << " exact_fields=" << candidate.fields.size()
            << " double_fields=" << candidate.floats << " permits_returned=" << permits << '\n' << std::flush;
    }
}

void benchmark(const Library& baseline, const Library& current, int shape) {
    std::array<S2cRunResult, 4> reports;
    std::array<std::int64_t, 4> graph_ns{};
    for (std::size_t i = 0; i < reports.size(); ++i) {
        const bool old = i == 0 || i == 3;
        std::vector<s4a::Edge> unused;
        const auto trace = run_with_trace(old ? baseline : current, shape, 15, false, reports[i], unused);
        if (shape >= 5 && (trace.graph_ns <= 0 || trace.retry || (!old && (trace.fallback || trace.batch != trace.chunks)))) {
            throw std::logic_error("invalid chunk stress benchmark trace");
        }
        graph_ns[i] = trace.graph_ns;
        print(old ? "BENCH_OLD" : "BENCH_NEW", shape, 16, reports[i]);
    }
    const auto wall = [&](std::size_t i) { return reports[i].bbo.wall_seconds; };
    const auto ratio = (wall(1) + wall(2)) / (wall(0) + wall(3));
    std::cout << "BENCH_RESULT shape=" << shape << " bbo_reduction=" << 100.0 * (1.0 - ratio)
        << "% bbo_speedup=" << 1.0 / ratio << "x";
    if (shape >= 5) {
        std::cout << " old_graph_s=" << (graph_ns[0] + graph_ns[3]) * 0.5e-9
            << " new_graph_s=" << (graph_ns[1] + graph_ns[2]) * 0.5e-9;
    }
    std::cout << '\n' << std::flush;
}

}  // namespace

int main(int argc, const char** argv) {
    try {
        exact_kernel();
        if (argc == 2 && std::string_view(argv[1]) == "kernel") return 0;
        if (argc != 5) throw std::invalid_argument("usage: check baseline.so current.so verify|verify16|bench shape");
        const Library baseline(argv[1]), current(argv[2]);
        const auto shape = std::stoi(argv[4]);
        if (shape < 0 || shape > 6) throw std::invalid_argument("unknown test shape");
        if (shape >= 5 && setenv("SIRUI_SZSE344_TRACE_STAGES", "1", 1) != 0) {
            throw std::runtime_error("cannot enable BBO chunk trace");
        }
        const std::string_view mode = argv[3];
        if (mode == "verify" || mode == "verify16") verify(baseline, current, shape, mode == "verify");
        else if (mode == "bench") benchmark(baseline, current, shape);
        else throw std::invalid_argument("unknown test mode");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
