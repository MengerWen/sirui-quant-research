#include "s2c_dynamic_workstealing_check.hpp"
#include "s4a_edge_capture.hpp"
#include "../../../native/kernels/bbo_sweep/bbo_replacement_outer_v1.hpp"

#include <algorithm>
#include <dlfcn.h>
#include <iostream>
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

void verify(const Library& baseline, const Library& current, int shape) {
    S2cRunResult reference;
    std::vector<s4a::Edge> reference_edges;
    baseline.run(shape, 15, true, reference, reference_edges);
    print("VERIFY_BASELINE", shape, 16, reference);
    if (reference_edges.size() != static_cast<std::size_t>(reference.bbo_edges)) {
        throw std::logic_error("reference capture does not cover every retained edge");
    }
    for (const auto permits : {0, 3, 15}) {
        S2cRunResult candidate;
        std::vector<s4a::Edge> candidate_edges;
        current.run(shape, permits, true, candidate, candidate_edges);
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
    for (std::size_t i = 0; i < reports.size(); ++i) {
        const bool old = i == 0 || i == 3;
        std::vector<s4a::Edge> unused;
        (old ? baseline : current).run(shape, 15, false, reports[i], unused);
        print(old ? "BENCH_OLD" : "BENCH_NEW", shape, 16, reports[i]);
    }
    const auto wall = [&](std::size_t i) { return reports[i].bbo.wall_seconds; };
    const auto ratio = (wall(1) + wall(2)) / (wall(0) + wall(3));
    std::cout << "BENCH_RESULT shape=" << shape << " bbo_reduction=" << 100.0 * (1.0 - ratio)
        << "% bbo_speedup=" << 1.0 / ratio << "x\n" << std::flush;
}

}  // namespace

int main(int argc, const char** argv) {
    try {
        exact_kernel();
        if (argc == 2 && std::string_view(argv[1]) == "kernel") return 0;
        if (argc != 5) throw std::invalid_argument("usage: check baseline.so current.so verify|bench shape");
        const Library baseline(argv[1]), current(argv[2]);
        const auto shape = std::stoi(argv[4]);
        if (std::string_view(argv[3]) == "verify") verify(baseline, current, shape);
        else if (std::string_view(argv[3]) == "bench") benchmark(baseline, current, shape);
        else throw std::invalid_argument("unknown test mode");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
