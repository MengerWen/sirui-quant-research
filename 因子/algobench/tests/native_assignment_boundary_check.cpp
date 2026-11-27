#ifndef F40_ASSIGNMENT_SOURCE
#define F40_ASSIGNMENT_SOURCE "../native/pair_engine.cpp"
#endif
#include F40_ASSIGNMENT_SOURCE
#include "../native/sse_calibration_cpp/test_connected_assignment.hpp"

#include <fstream>
#include <iostream>
#include <random>
#include <sstream>

namespace {
using f40_test::connected_graph;
using f40_test::Graph;
using f40_test::Index;
using f40_test::penalty;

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

Graph pricing_conflict_graph(int shape, Index rows, Index width) {
    const bool column_surplus = shape == 3;
    const auto shared_columns = rows / 3 + width + 256;
    Graph graph{shared_columns + (column_surplus ? rows + (rows + 1) / 2 : 0), {0}, {}, {}};
    graph.indices.reserve(rows * width);
    graph.weights.reserve(rows * width);
    std::mt19937_64 rng(600930 + shape);
    for (Index row = 0; row < rows; ++row) {
        const auto spare = column_surplus ? 1 + (row % 2 == 0) : 0;
        const auto first = row / 3 + (shape == 1 && row % 768 >= 320 ? 256 : 0);
        const auto target = row / (shape == 0 ? 97 : 193) * 25 + width / 4;
        for (Index column = first; column < first + width - spare; ++column) {
            const auto noise = rng() % 64;
            if (shape == 2 && noise % 9 == 0) continue;
            const auto distance = std::abs(column - target);
            const auto loss = shape == 0 ? distance / 16 : shape == 2 ? distance / 12 + noise / 8
                : distance / 16 + column / 64 % 5;
            graph.edge(column, 0.80 - (std::min<Index>(loss, 700) + 1) / 1024.);
        }
        // 备用列经各自的行接入整图，其得分明显低于拥挤的共享窗。
        // 即使全图有富余列，也仍会在共享窗内发生长距离增广。
        // 这个夹具同时覆盖两种现象。
        for (Index i = 0; i < spare; ++i)
            graph.edge(shared_columns + row + (row + 1) / 2 + i,
                penalty + std::ldexp(1.0, -14 - static_cast<int>(i)));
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

void check_pricing_conflicts(int shape, Index rows, Index width, int workers, std::ostream& audit, bool benchmark) {
    const auto graph = pricing_conflict_graph(shape, rows, width);
    const auto columns = graph.columns + rows;
    const F40CompleteRows input{graph.offsets.data(), graph.indices.data(), graph.weights.data(),
        0, graph.columns, penalty};
    const F40PricingRows work(graph.offsets.data(), rows, workers);
    std::vector<Index> matches(rows);
    std::vector<double> dual(columns);
    const auto started = std::chrono::steady_clock::now();
    const auto cpu = std::clock();
    require(price_f40_assignment(input, rows, columns, matches.data(), dual.data(), work),
        "F40 conflicting pricing graph did not converge");
    const auto wall = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    const auto core = double(std::clock() - cpu) / CLOCKS_PER_SEC;
    if (benchmark)
        std::cout << "pricing shape=" << shape << " rows=" << rows << " edges=" << graph.indices.size()
            << " workers=" << workers << " wall=" << wall << " cpu=" << core << " effective=" << core / wall
            << std::endl;
    record(audit, matches);
    record(audit, dual);
    double objective = 0.0;
    for (Index row = 0; row < rows; ++row) {
        const auto cost = input.row(row).cost_for_column(matches[row]);
        record(audit, cost);
        objective += cost;
    }
    record(audit, objective);
}

void check_connected(const Graph& graph, std::ostream& audit) {
    const auto rows = std::ssize(graph.offsets) - 1, columns = graph.columns + rows;
    const F40CompleteRows input{graph.offsets.data(), graph.indices.data(), graph.weights.data(),
        0, graph.columns, penalty};
    std::vector<Index> matches(rows);
    std::vector<double> dual(columns);
    const auto cpu = std::clock();
    const auto started = std::chrono::steady_clock::now();
    if (std::getenv("SIRUI_SZSE344_TRACE_ASSIGNMENT"))
        solve_sparse_assignment<true, true, true>(input, rows, columns, matches.data(),
            PackedAssignmentBounds::default_block_budget, dual.data());
    else
        solve_sparse_assignment<false, true, true>(input, rows, columns, matches.data(),
            PackedAssignmentBounds::default_block_budget, dual.data());
    const auto wall = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    const auto core = double(std::clock() - cpu) / CLOCKS_PER_SEC;
    std::cout << "direct rows=" << rows << " edges=" << graph.indices.size() << " wall=" << wall
        << " cpu=" << core << " effective=" << core / wall << std::endl;
    record(audit, matches);
    record(audit, dual);
    double objective = 0.0;
    for (Index row = 0; row < rows; ++row) {
        const auto cost = input.row(row).cost_for_column(matches[row]);
        record(audit, cost);
        objective += cost;
    }
    record(audit, objective);
}

void check_scan(unsigned workers, unsigned repetitions, std::ostream& audit) {
    constexpr Index width = 16'391;
    std::array<Index, width> time{};
    std::array<double, width> sequence{}, price{}, quantity{}, order_id{};
    for (Index i = 0; i < width; ++i) {
        time[i] = 3'300'000'000LL + i * 191'113;
        sequence[i] = static_cast<double>(i + 1);
        price[i] = 1'000'000 + 100 * (i % 9 - 4);
        quantity[i] = 100 + i % 108;
        order_id[i] = static_cast<double>(i);
    }
    const Index first = 0, last = width, end_sequence = 0;
    const double end_price = 1'000'000, end_quantity = 160;
    const std::array<const double*, 6> values{sequence.data(), price.data(), quantity.data(),
        order_id.data(), &end_price, &end_quantity};
    const std::array<double, 11> params{100., width, 5., 4., 1.75, .6, 2.215, 23'781., 5.23, 1.7, -3.};
    struct Result {
        std::vector<Index> episodes = std::vector<Index>(width), orders = std::vector<Index>(width);
        std::vector<double> bases = std::vector<double>(width), ratios = std::vector<double>(width);
        std::array<Index, 2> counts{};
    };
    enum class Scan { production, finite_ordered, raw_ordered };
    const auto scan = [&](Result& out, Index timestamp, Scan variant, bool uncapped, bool narrow) {
        const std::array<const Index*, 5> integers{&first, &last, &end_sequence, time.data(), &timestamp};
        auto gates = params;
        if (uncapped) gates[10] = -std::numeric_limits<double>::infinity();
        if (narrow) gates[3] = 1.5;
        const auto status = variant == Scan::production
            ? pair_f40_finite_linear_features(0, 0, width, integers.data(), values.data(), gates.data(),
                out.episodes.data(), out.orders.data(), out.bases.data(), out.ratios.data(), out.counts.data())
            : (variant == Scan::finite_ordered ? pair_f40_finite_ordered_linear_features
                    : pair_f40_ordered_linear_features)(0, 0, width, integers.data(), values.data(), gates.data(), 0,
                out.episodes.data(), out.orders.data(), out.bases.data(), out.ratios.data(), out.counts.data());
        require(status == 0, "F40 feature scan failed");
    };
    Result out;
    for (const auto variant : {Scan::production, Scan::finite_ordered, Scan::raw_ordered}) {
        for (const auto timestamp : {Index{0}, Index{3'300'000'000LL}, Index{7'000'000'000LL},
                Index{-(1LL << 56)}, Index{-1'201'472'719LL}}) {
            for (const bool narrow : {false, true}) {
                scan(out, timestamp, variant, true, narrow);
                record(audit, out.counts);
                out.episodes.resize(out.counts[0]); out.orders.resize(out.counts[0]);
                out.bases.resize(out.counts[0]); out.ratios.resize(out.counts[0]);
                record(audit, out.episodes); record(audit, out.orders);
                record(audit, out.bases); record(audit, out.ratios);
                out.episodes.resize(width); out.orders.resize(width);
                out.bases.resize(width); out.ratios.resize(width);
            }
        }
    }
    std::vector<Result> results(workers);
    for (const bool narrow : {false, true}) {
        const auto cpu = std::clock();
        const auto started = std::chrono::steady_clock::now();
        const auto work = [&](unsigned slot) {
            for (unsigned i = slot; i < repetitions; i += workers)
                scan(results[slot], i % 1024, Scan::production, false, narrow);
        };
        std::vector<std::future<void>> running;
        for (unsigned slot = 1; slot < workers; ++slot)
            running.emplace_back(std::async(std::launch::async, work, slot));
        work(0);
        for (auto& task : running) task.get();
        const auto wall = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        const auto core = double(std::clock() - cpu) / CLOCKS_PER_SEC;
        std::cout << "scan candidates=" << width * repetitions << " workers=" << workers
            << " narrow=" << narrow << " wall=" << wall << " cpu=" << core << " effective=" << core / wall << std::endl;
    }
}

void check_nonunique_f40_certificate() {
    const Graph graph{2, {0, 2, 4}, {0, 1, 0, 1}, {.75, .75, .75, .75}};
    constexpr Index rows = 2, columns = 4;
    const F40CompleteRows input{graph.offsets.data(), graph.indices.data(), graph.weights.data(),
        0, graph.columns, penalty};
    const F40PricingRows work(graph.offsets.data(), rows, 1);
    std::array<Index, rows> proposal{}, canonical{}, actual{};
    std::array<double, columns> dual{};
    require(price_f40_assignment(input, rows, columns, proposal.data(), dual.data(), work),
        "equal-cost F40 proposal did not converge");
    int exponent = 0;
    std::frexp(penalty, &exponent);
    const auto proof = certify_f40_assignment(input, rows, graph.columns, proposal.data(), dual, exponent,
        [&](const auto& pass) { work.run(pass); }, nullptr);
    require(proof == F40Certificate::nonunique, "equal-cost F40 cycle was not certified");
    solve_sparse_assignment(input, rows, columns, canonical.data());

    int certificate = -1;
    const auto status = pair_f40_assignment_certified_priced64_32(rows, columns, graph.indices.size(),
        graph.offsets.data(), graph.indices.data(), graph.weights.data(), actual.data(), 0, penalty, &certificate, 1);
    require(status == 0 && certificate == 0 && actual == canonical,
        "nonunique F40 did not preserve the canonical match");
}

void check_high_row_certificate(Index rows, Index columns, bool tied) {
    constexpr Index group_rows = 64, group_columns = 144, width = 128;
    constexpr Index best_first = (width - group_rows) / 2;
    Graph graph{columns, {0}, {}, {}};
    std::vector<Index> expected(rows), actual(rows);
    const auto last_group = rows / group_rows - 1;
    for (Index row = 0; row < rows; ++row) {
        const auto group = row / group_rows;
        const auto first = group * group_columns;
        const auto rank = row % group_rows;
        const bool crowded = group == 1 || group == last_group;
        expected[row] = first + best_first + rank;
        if (row && (!crowded || !rank)) {
            // Connect neighbouring rows and groups with an edge too cheap to use in an optimum.
            graph.edge(expected[row - 1], .125);
        }
        if (crowded) {
            // The primary term selects the middle 64 columns. The secondary
            // term gives each row a distinct optimum within those columns.
            for (Index j = 0; j < width; ++j) {
                const auto center = 2 * j - (width - 1);
                const auto shift = j - (best_first + rank);
                const auto loss = 8192 * center * center + (tied && group == last_group ? 0 : shift * shift);
                graph.edge(first + j, .875 - std::ldexp(static_cast<double>(loss), -28));
            }
        } else {
            graph.edge(expected[row], .875);
        }
        graph.end_row();
    }
    if (tied) {
        const F40CompleteRows input{graph.offsets.data(), graph.indices.data(), graph.weights.data(),
            0, columns, penalty};
        solve_sparse_assignment(input, rows, columns + rows, expected.data());
    }
    for (const int workers : {1, 16}) {
        int certificate = -1;
        const auto status = pair_f40_assignment_certified_priced64_32(rows, columns + rows, graph.indices.size(),
            graph.offsets.data(), graph.indices.data(), graph.weights.data(), actual.data(), 0, penalty,
            &certificate, workers);
        require(status == 0 && certificate == (tied ? 0 : 2) && actual == expected,
            "high-row F40 certificate or ordered matching changed");
    }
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
    if (!large) {
        solve_sparse_assignment(input, rows, columns, expected.data());
        solve_sparse_assignment<false, true, true>(input, rows, columns, matches.data(),
            PackedAssignmentBounds::default_block_budget, dual.data());
        require(matches == expected, "bounded F40 match differs from reference");
        if (audit) record(*audit, dual);
    }
    for (const auto workers : {1, 4, 8, 16}) {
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
        if (argc == 7 && std::string_view(argv[1]) == "--pricing") {
            const auto shape = std::stoi(argv[2]), workers = std::stoi(argv[5]);
            const auto rows = std::stoll(argv[3]), width = std::stoll(argv[4]);
            require(shape >= 0 && shape <= 3 && rows >= 512 && rows <= 40'000 && width >= 384 && width <= 12'000
                && workers >= 1 && workers <= 16 && rows * width <= 150'000'000, "invalid F40 pricing benchmark");
            std::ofstream output(argv[6], std::ios::binary);
            output.exceptions(std::ios::failbit | std::ios::badbit);
            check_pricing_conflicts(shape, rows, width, workers, output, true);
            return 0;
        }
        if (argc == 5 && std::string_view(argv[1]) == "--scan") {
            const auto workers = std::stoul(argv[2]), repetitions = std::stoul(argv[3]);
            require(workers > 0 && workers <= 16 && repetitions >= workers && repetitions <= 100'000,
                "invalid F40 scan benchmark");
            std::ofstream output(argv[4], std::ios::binary);
            output.exceptions(std::ios::failbit | std::ios::badbit);
            check_scan(workers, repetitions, output);
            return 0;
        }
        if (argc == 5 && std::string_view(argv[1]) == "--direct") {
            const int shape = std::stoi(argv[2]);
            const auto rows = std::stoll(argv[3]);
            require(shape >= 0 && shape <= 3 && rows >= 128 && rows <= 40'000, "invalid connected assignment graph");
            std::ofstream output(argv[4], std::ios::binary);
            output.exceptions(std::ios::failbit | std::ios::badbit);
            check_connected(connected_graph(shape, rows), output);
            return 0;
        }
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
        check_nonunique_f40_certificate();
        check_high_row_certificate(100'000, 232'375, true);
        check_high_row_certificate(187'000, 434'541, false);
        std::mt19937_64 rng(930);
        for (int trial = 0; trial < 256; ++trial)
            check(random_graph(rng, trial), argc == 2 ? &output : nullptr, false);
        for (int shape = 0; shape < 4; ++shape) {
            std::ostringstream expected;
            check_pricing_conflicts(shape, 769, 384, 1, expected, false);
            for (auto workers : {4, 8, 16}) {
                std::ostringstream result;
                check_pricing_conflicts(shape, 769, 384, workers, result, false);
                require(result.str() == expected.str(), "F40 conflicting pricing graph depends on worker count");
            }
            if (argc == 2) output << expected.str();
        }
        std::cout << "256 assignment graphs matched the forward reference at 1/4/8/16 workers\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
