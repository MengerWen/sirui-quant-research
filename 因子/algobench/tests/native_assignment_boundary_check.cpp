#ifndef F40_ASSIGNMENT_SOURCE
#define F40_ASSIGNMENT_SOURCE "../native/pair_engine.cpp"
#endif
#include F40_ASSIGNMENT_SOURCE

#include <fstream>
#include <iostream>
#include <random>

namespace {
using Index = std::int64_t;
constexpr double penalty = 0.015625;

struct Graph {
    Index columns;
    std::vector<Index> offsets{0};
    std::vector<std::int32_t> indices;
    std::vector<double> weights;

    void edge(Index column, double weight) {
        indices.push_back(static_cast<std::int32_t>(column));
        weights.push_back(weight);
    }

    void end_row() { offsets.push_back(std::ssize(indices)); }
};

void require(bool condition, const char* error) {
    if (!condition) throw std::runtime_error(error);
}

Graph random_graph(std::mt19937_64& rng, int trial) {
    const int rows = 1 + rng() % 80, columns = 1 + rng() % 128;
    Graph graph{columns, {0}, {}, {}};
    for (int i = 0; i < rows; ++i) {
        for (int j = 0; j < columns; ++j) {
            if (i % 13 == 12 || rng() % 4 != 0) continue;
            const auto weight = trial % 3 == 0 ? std::nextafter(penalty, 1.)
                : trial % 3 == 1 ? 0.5 + std::ldexp(static_cast<double>(rng() % 4), -50)
                : penalty + std::ldexp(static_cast<double>(1 + rng() % 8192), -14);
            graph.edge(j, weight);
        }
        graph.end_row();
    }
    if (graph.indices.empty()) {
        graph.edge(columns - 1, std::nextafter(penalty, 1.));
        graph.offsets.back() = 1;
    }
    return graph;
}

Graph large_graph(int shape) {
    const Index rows = shape == 0 ? 22'000 : shape == 3 ? 30'000 : 12'000;
    const Index width = shape == 0 ? 18'000 : shape == 3 ? 3'800 : 7'600;
    const Index stride = shape == 3 ? 4 : 1;
    Graph graph{width + stride * rows, {0}, {}, {}};
    graph.indices.reserve(rows * width);
    graph.weights.reserve(rows * width);
    for (Index i = 0; i < rows; ++i) {
        const auto count = shape == 1 && i % 8 ? width / 4 : width;
        const auto first = shape == 0 ? i / 3 : stride * i;
        const auto target = i / 2 * (2 * stride) + 9;
        for (Index j = first; j < first + count; ++j) {
            const auto distance = std::abs(j - target);
            const auto loss = shape == 2 ? distance / 16 : distance * (i % 2 ? 3 : 5) + (j < target);
            graph.edge(j, 1.0 - std::ldexp(static_cast<double>(loss), -18));
        }
        graph.end_row();
    }
    return graph;
}

template<class Value>
void record(std::ostream& output, const Value& value) {
    output.write(reinterpret_cast<const char*>(&value), sizeof(value));
}

template<class Value>
void record(std::ostream& output, const std::vector<Value>& values) {
    output.write(reinterpret_cast<const char*>(values.data()), std::ssize(values) * sizeof(Value));
}

void check(const Graph& graph, std::ostream* audit, bool large) {
    const auto rows = std::ssize(graph.offsets) - 1, columns = graph.columns + rows;
    const auto edges = std::ssize(graph.indices);
    const F40CompleteRows input{graph.offsets.data(), graph.indices.data(), graph.weights.data(),
        0, graph.columns, penalty};
    std::vector<Index> expected(rows), proposal(rows), matches(rows);
    std::vector<double> dual(columns);
    std::vector<Index> expected_proposal;
    std::vector<double> expected_dual;
    if (!large) solve_sparse_assignment(input, rows, columns, expected.data());
    for (const auto workers : {1, 4, 16}) {
        int certified = 0;
        const auto cpu = std::clock();
        const auto started = std::chrono::steady_clock::now();
        const auto status = pair_f40_assignment_certified_priced64_32(rows, columns, edges,
            graph.offsets.data(), graph.indices.data(), graph.weights.data(), matches.data(), 0,
            penalty, &certified, workers);
        const auto wall = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        const auto core = double(std::clock() - cpu) / CLOCKS_PER_SEC;
        require(status == 0, "priced F40 failed");
        if (large && workers == 1) expected = matches;
        require(matches == expected, "F40 match differs from reference");
        if (large)
            std::cout << "rows=" << rows << " edges=" << edges << " workers=" << workers << " wall=" << wall
                << " cpu=" << core << " effective=" << core / wall << " certificate=" << certified << std::endl;
        if (audit) {
            const F40PricingRows work(graph.offsets.data(), rows, workers);
            const bool priced = price_f40_assignment(input, rows, columns, proposal.data(), dual.data(), work);
            if (workers == 1) {
                expected_proposal = proposal;
                expected_dual = dual;
            }
            require(proposal == expected_proposal, "pricing proposal depends on worker count");
            require(std::memcmp(dual.data(), expected_dual.data(), dual.size() * sizeof(double)) == 0,
                "pricing dual bits depend on worker count");
            record(*audit, certified);
            record(*audit, priced);
            record(*audit, matches);
            record(*audit, proposal);
            record(*audit, dual);
            double objective = 0;
            for (Index row = 0; row < rows; ++row) {
                const double cost = input.row(row).cost_for_column(matches[row]);
                objective += cost;
                record(*audit, cost);
            }
            record(*audit, objective);
        }
    }
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3) {
            const int shape = std::stoi(argv[1]);
            require(shape >= 0 && shape <= 3, "unknown large assignment graph");
            std::ofstream output(argv[2], std::ios::binary);
            output.exceptions(std::ios::failbit | std::ios::badbit);
            check(large_graph(shape), &output, true);
            return 0;
        }
        std::ofstream output;
        if (argc == 2) {
            output.open(argv[1], std::ios::binary);
            output.exceptions(std::ios::failbit | std::ios::badbit);
        }
        std::mt19937_64 rng(930);
        for (int trial = 0; trial < 256; ++trial)
            check(random_graph(rng, trial), argc == 2 ? &output : nullptr, false);
        std::cout << "256 assignment graphs matched the forward reference at 1/4/16 workers\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
