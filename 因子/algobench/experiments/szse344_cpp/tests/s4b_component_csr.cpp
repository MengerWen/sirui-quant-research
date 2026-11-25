#include "../../../native/kernels/bbo_sweep/bbo_sweep.hpp"

#include <chrono>
#include <cstring>
#include <iomanip>
#include <iostream>
#include <random>
#include <string>
#include <string_view>
#include <sys/resource.h>

namespace {
using namespace algobench::bbo_sweep;
constexpr std::int32_t parallel_threshold = 262'144;
constexpr std::array worker_counts{1, 2, 4, 8, 16};

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

void compare(const ComponentCsr& expected, const ComponentCsr& actual) {
    require(expected.offsets == actual.offsets, "offsets differ");
    require(expected.whole_dense == actual.whole_dense, "whole_dense differs");
    require(expected.components.size() == actual.components.size(), "component count differs");
    for (std::size_t i = 0; i < expected.components.size(); ++i) {
        require(expected.components[i].left == actual.components[i].left, "component left ranks differ");
        require(expected.components[i].right_count == actual.components[i].right_count, "component right count differs");
    }
    const auto edges = expected.offsets.back();
    require(static_cast<bool>(expected.edges) == static_cast<bool>(actual.edges), "edge storage differs");
    if (edges) {
        require(std::memcmp(expected.edges.get(), actual.edges.get(), edges * sizeof(CsrEdge)) == 0,
            "edge score bits, right rank or source rank differs");
    }
}

template<class Endpoints, class Score>
void compare_workers(std::int32_t left, std::int32_t right, std::int32_t sources, double penalty,
    const Endpoints& endpoints, const Score& score) {
    const auto expected = component_csr_v1(left, right, sources, penalty, endpoints, score);
    for (int workers : worker_counts) {
        compare(expected, component_csr_parallel_v1(left, right, sources, penalty, endpoints, score, workers));
    }
}

template<class Run>
void expect_invalid(std::string_view message, const Run& run) {
    try {
        run();
    } catch (const std::invalid_argument& error) {
        require(error.what() == message, "different invalid_argument");
        return;
    }
    throw std::runtime_error("invalid input was accepted");
}

struct GroupedEndpoints {
    std::span<const Endpoint> pairs;
    std::int32_t sources;
    std::atomic<int>& visits;

    Endpoint operator()(std::int32_t source) const {
        return source % (sources / 8) == 0 ? pairs[source / (sources / 8)] : Endpoint{-7, INT32_MAX};
    }

    template<class Visit>
    void visit_range(std::int32_t first, std::int32_t last, const Visit& visit) const {
        visits.fetch_add(1, std::memory_order_relaxed);
        const auto stride = sources / 8;
        for (auto index = (first + stride - 1) / stride; index * stride < last; ++index) {
            visit(index * stride, pairs[index]);
        }
    }
};

void check_boundaries() {
    const auto positive = [](std::int32_t source) {
        return std::bit_cast<double>(std::uint64_t{1} + static_cast<std::uint64_t>(source));
    };
    const auto omitted = [](auto) { return Endpoint{-1, INT32_MIN}; };
    const auto unexpected_score = [](auto) -> double { throw std::runtime_error("score called for omitted source"); };
    compare_workers(0, 0, 0, -0.0, omitted, unexpected_score);
    compare_workers(17, 986, parallel_threshold, 0.0, omitted, unexpected_score);

    constexpr std::array<Endpoint, 8> small{{{4, 0}, {4, 2}, {4, 6}, {4, 7}, {4, 10}, {4, 11}, {4, 14}, {0, 19}}};
    std::atomic<int> visits{0};
    const GroupedEndpoints grouped{small, parallel_threshold, visits};
    auto dense = component_csr_parallel_v1(20, 20, parallel_threshold, 0.0, grouped, positive);
    require(dense.whole_dense && dense.components.size() == 1 && dense.components.front().right_count == 8,
        "disconnected small axes must share the dense component");
    require(visits == 0, "default worker count used a parallel visit");
    const GroupedEndpoints below{small, parallel_threshold - 8, visits};
    compare_workers(20, 20, below.sources, 0.0, below, positive);
    require(visits == 0, "small graph used a parallel visit");
    compare_workers(20, 20, grouped.sources, 0.0, grouped, positive);
    require(visits == 2 * (2 + 4 + 8 + 16), "grouped traversal did not run twice per shard");
    compare(dense, component_csr_parallel_v1(20, 20, grouped.sources, 0.0, grouped, positive, 30));
    require(visits == 2 * (2 + 4 + 8 + 16 + 16), "worker cap differs");

    for (int active : {256, 257}) {
        const auto endpoints = [=](std::int32_t source) {
            const auto row = source / 1'000;
            if (source % 1'000 || row >= active) return Endpoint{-1, -1};
            return Endpoint{row, active - 1 - row};
        };
        const auto csr = component_csr_parallel_v1(300, 301, parallel_threshold, 0.0, endpoints, positive, 16);
        require(csr.whole_dense == (active == 256), "dense boundary differs");
        compare_workers(300, 301, parallel_threshold, 0.0, endpoints, positive);
    }

    const auto wide = [](std::int32_t source) {
        if (source == parallel_threshold - 1) return Endpoint{1, 290};
        if (source % 500) return Endpoint{-1, -1};
        const auto pair = source / 500;
        return Endpoint{pair % 2 ? 280'000 : 281'999, (pair / 2 * 128) % 263};
    };
    compare_workers(282'000, 291, parallel_threshold, 0.0, wide, positive);
    compare_workers(40, 1'100'000, parallel_threshold, 0.0, [](std::int32_t source) {
        if (source % 900) return Endpoint{-1, -1};
        return Endpoint{source % 13, 1'000'000 + source / 900};
    }, positive);

    std::cout << "PASS empty/skipped, subnormal bits, fallback, grouped sorted seams, 256/257 dense limit, "
                 "wide axes and worker cap\n";
}

void check_errors() {
    const auto positive = [](auto) { return 0.5; };
    const auto one_row = [](std::int32_t source) {
        return source < 8 ? Endpoint{0, source} : Endpoint{-1, -1};
    };
    const auto cross_shard_duplicate = [](std::int32_t source) {
        return source == 0 || source == parallel_threshold / 2 ? Endpoint{0, 0} : Endpoint{-1, -1};
    };
    const auto local_duplicate = [](std::int32_t source) {
        return source < 2 ? Endpoint{0, 0} : Endpoint{-1, -1};
    };
    const auto invalid_axis = [](std::int32_t source) {
        if (!source) return Endpoint{0, 0};
        return source == parallel_threshold - 1 ? Endpoint{0, -1} : Endpoint{-1, -1};
    };
    const auto unexpected_score = [](auto) -> double { throw std::runtime_error("score called before axis validation"); };
    for (int workers : worker_counts) {
        expect_invalid("invalid BBO CSR axes or penalty", [&] {
            component_csr_parallel_v1(INT32_MAX, 1, parallel_threshold, 0.125, one_row, positive, workers);
        });
        expect_invalid("invalid BBO CSR axes or penalty", [&] {
            component_csr_parallel_v1(1, 8, parallel_threshold, std::numeric_limits<double>::quiet_NaN(),
                one_row, positive, workers);
        });
        expect_invalid("BBO CSR edge outside its axes", [&] {
            component_csr_parallel_v1(1, 8, parallel_threshold, 0.125, invalid_axis, unexpected_score, workers);
        });
        for (double score : {0.125, -1.0, std::numeric_limits<double>::infinity(),
                 std::numeric_limits<double>::quiet_NaN()}) {
            expect_invalid("invalid positive BBO edge", [&] {
                component_csr_parallel_v1(1, 8, parallel_threshold, 0.125, one_row,
                    [=](auto source) { return source ? 0.5 : score; }, workers);
            });
        }
        expect_invalid("BBO CSR requires unique edges", [&] {
            component_csr_parallel_v1(1, 8, parallel_threshold, 0.125, cross_shard_duplicate, positive, workers);
        });
        expect_invalid("BBO CSR requires unique edges", [&] {
            component_csr_parallel_v1(1, 8, parallel_threshold, 0.125, local_duplicate, positive, workers);
        });
    }
    std::cout << "PASS duplicate rejection within and across shards, invalid axes and scores, validation order\n";
}

struct SyntheticGraph {
    static constexpr std::int32_t left = 31'445, right = 350'000;
    static constexpr double penalty = 0.125;
    std::vector<Endpoint> endpoints;
    std::vector<double> scores;

    SyntheticGraph(std::int32_t edges, std::int32_t groups) {
        require((groups == 1 || groups == 7) && edges >= right && edges <= 50'000'000, "invalid synthetic shape");
        endpoints.reserve(edges + (right + 7) / 8);
        scores.reserve(endpoints.capacity());
        const auto append = [&](Endpoint endpoint) {
            const auto bits = 0x3fe0000000000000ULL + scores.size() * 35'370'191ULL;
            endpoints.push_back(endpoint);
            scores.push_back(endpoint.left < 0 ? std::numeric_limits<double>::quiet_NaN() : std::bit_cast<double>(bits));
        };
        std::mt19937 random(1391);
        const auto column_group_size = right / groups;
        std::vector<std::vector<std::int32_t>> column_order(groups);
        for (auto& columns : column_order) {
            columns.resize(column_group_size);
            std::iota(columns.begin(), columns.end(), 0);
            std::shuffle(columns.begin(), columns.end(), random);
        }
        for (std::int32_t i = 0; i < right; ++i) {
            if (i % 8 == 0) append({-1, INT32_MIN});
            const auto group = i % groups, order = i / groups;
            const auto rows = left / groups + (group < left % groups);
            const auto column = column_order[group][order] * groups + group;
            const auto start = (order * 11 + group * 71) % (order % 4 == 0 ? rows / 8 : rows);
            const auto degree = edges / right + (i < edges % right);
            for (std::int32_t k = 0; k < degree; ++k) append({((start + k) % rows) * groups + group, column});
        }
    }

    ComponentCsr build(int workers) const {
        const auto endpoints_at = [&](std::int32_t source) { return endpoints[source]; };
        const auto score_at = [&](std::int32_t source) { return scores[source]; };
        const auto sources = static_cast<std::int32_t>(endpoints.size());
        if (!workers) return component_csr_v1(left, right, sources, penalty, endpoints_at, score_at);
        return component_csr_parallel_v1(left, right, sources, penalty, endpoints_at, score_at, workers);
    }
};

void check_large(std::int32_t edges, std::int32_t groups) {
    const SyntheticGraph graph(edges, groups);
    const auto baseline = graph.build(0);
    require(baseline.offsets.back() == edges && !baseline.whole_dense, "unexpected baseline edge count or density");
    require(baseline.components.size() == static_cast<std::size_t>(groups), "unexpected baseline component count");
    for (int workers : worker_counts) {
        compare(baseline, graph.build(workers));
        std::cout << "PASS workers=" << workers << " components=" << groups << " left=" << SyntheticGraph::left
                  << " right=" << SyntheticGraph::right << " compared_edges=" << edges
                  << " skipped=" << graph.endpoints.size() - edges << '\n';
    }
}

double seconds(timeval time) {
    return static_cast<double>(time.tv_sec) + static_cast<double>(time.tv_usec) / 1'000'000;
}

double cpu_seconds(const rusage& usage) {
    return seconds(usage.ru_utime) + seconds(usage.ru_stime);
}

void measure(int workers, std::int32_t edges, std::int32_t groups) {
    const SyntheticGraph graph(edges, groups);
    rusage before{}, after{};
    require(getrusage(RUSAGE_SELF, &before) == 0, "getrusage before");
    const auto start = std::chrono::steady_clock::now();
    const auto csr = graph.build(workers);
    const auto wall = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    require(getrusage(RUSAGE_SELF, &after) == 0, "getrusage after");
    require(csr.offsets.back() == edges && csr.components.size() == static_cast<std::size_t>(groups), "unexpected CSR");
    const auto cpu = cpu_seconds(after) - cpu_seconds(before);
    std::cout << std::fixed << std::setprecision(6) << "impl=" << (workers ? "new" : "old")
              << " workers=" << (workers ? workers : 1) << " edges=" << edges << " components=" << groups
              << " wall_s=" << wall << " cpu_s=" << cpu << " effective_cores=" << cpu / wall
              << " million_edges_s=" << edges / 1e6 / wall << " peak_rss_kib=" << after.ru_maxrss << '\n';
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 2 && std::string_view(argv[1]) == "small") {
            check_boundaries();
            check_errors();
        } else if (argc == 4 && std::string_view(argv[1]) == "large") {
            check_large(std::stoi(argv[2]), std::stoi(argv[3]));
        } else if (argc == 5 && std::string_view(argv[1]) == "bench") {
            measure(std::stoi(argv[2]), std::stoi(argv[3]), std::stoi(argv[4]));
        } else {
            throw std::invalid_argument("usage: s4b_component_csr small | large EDGES GROUPS | bench WORKERS EDGES GROUPS");
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
