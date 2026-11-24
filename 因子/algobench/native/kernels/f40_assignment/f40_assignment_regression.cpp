#include "opening_f40_matching.hpp"
#include "kernels/f40_assignment/f40_assignment_v1.hpp"

#include <array>
#include <bit>
#include <chrono>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <string_view>
#include <sys/resource.h>
#include <tuple>
#include <utility>

namespace szse344 {
F40Matching match_f40_opening_baseline(std::span<const Event>, const ReplayPlan&, std::int64_t,
    std::span<const F40Episode>, const F40CandidateOptions&, std::int64_t, std::counting_semaphore<16>*);
OpeningF40Factors score_f40_opening_baseline(std::span<const Event>, const ReplayPlan&, std::int64_t,
    std::span<const F40Episode>, const F40Matching&, double, std::int64_t, const OpeningOrderScoreSink&);
}

extern "C" int pair_sparse_assignment_packed(std::int64_t, std::int64_t, const std::int32_t*,
    const std::int64_t*, const void*, double, std::int64_t*) noexcept;

namespace {
using namespace szse344;
using namespace f40_assignment;
const auto bits = [](double value) { return std::bit_cast<std::uint64_t>(value); };
void check(bool condition, std::string_view test) {
    if (!condition) throw std::runtime_error(std::string(test));
}

struct PackedEdge {
    double weight;
    std::int32_t column;
};

void check_solver(bool tie, bool priced) {
    const Position n = priced ? 3000 : 1024;
    const double penalty = 0.125;
    std::vector<Position> axis(n);
    std::iota(axis.begin(), axis.end(), 0);
    CsrBuilderV1 builder(n, static_cast<Offset>(n)*n);
    std::vector<PackedEdge> packed;
    packed.reserve(static_cast<std::size_t>(n)*n);
    for (Position i = 0; i < n; ++i) {
        for (Position j = 0; j < n; ++j) {
            const auto weight = tie ? 0.5 : j == i ? 1.0
                : std::nextafter(penalty, std::numeric_limits<double>::infinity());
            builder.append(i, j, weight);
            packed.push_back({weight, j});
        }
    }
    const auto graph = builder.compact(axis, axis, 4);
    const auto view = graph.view();
    std::vector<std::int64_t> old(n), current(n);
    check(!pair_sparse_assignment_packed(n, n, axis.data(), view.offsets.data(), packed.data(), penalty, old.data()),
        "baseline packed solver status");
    if (!priced) {
        check(graph.select_unique_row_maxima(n, penalty, current) == !tie, "row maxima certificate");
        if (!tie) check(old == current, "row maxima assignment differs");
    }
    const auto method = solve_v1(view, n, penalty, current, priced ? 4 : 1);
    check(old == current, "frozen solver assignment differs");
    check(method == (tie ? SolveMethod::forward : priced ? SolveMethod::priced : SolveMethod::reverse),
        "unexpected certificate path");
    for (std::size_t i = 0; i < packed.size(); ++i) {
        check(view.columns[i] == packed[i].column && bits(view.weights[i]) == bits(packed[i].weight),
            "CSR columns or weights differ");
    }
    std::cout << "solver n=" << n << " edges=" << packed.size() << " method=" << static_cast<int>(method)
        << " exact=1\n";
}

constexpr std::int64_t start = (9 * 3600 + 30 * 60) * 1000000000LL;
struct Fixture {
    std::vector<Event> events;
    ReplayPlan plan;
    std::vector<F40Episode> episodes;

    std::size_t order(Side side, std::int64_t offset, std::int64_t sequence, std::int64_t price, std::int64_t qty) {
        const auto slot = plan.orders.size();
        const auto event = events.size();
        const auto id = static_cast<std::int64_t>(event)*20000003+501;
        events.push_back({Kind::order, sequence, 1, start+offset, qty, price, id, 0, 0,
            side == Side::buy ? "buy" : "sell", "limit"});
        plan.orders.push_back({event, side, OrderType::limit, 0, 0, 0, event});
        plan.slots.push_back({slot, 0});
        return slot;
    }

    void group(Position count, Side side, std::int64_t epoch, std::int64_t step, bool sparse, bool tie) {
        const auto price = side == Side::buy ? 10000 : 20000;
        const auto qty = [&](Position index) { return tie ? 50000LL : 10000LL + 31LL * index; };
        for (Position row = 0; row < count; ++row) {
            const auto owner = order(side, epoch-1, 1, price, qty(row));
            episodes.push_back({events[owner].id, price, start+epoch+row*step,
                10+row, side, static_cast<double>(qty(row)), owner});
        }
        // Shuffle the episode axis relative to its assignment ranking.
        std::reverse(episodes.end()-count, episodes.end());
        for (Position col = 0; col < count; ++col) {
            const auto offset = sparse ? col*step + 1 : count*step + col;
            order(side, epoch+offset, tie ? 100000 : 100000+col, price, qty(col));
        }
    }
};

using ScoreRow = std::tuple<std::int64_t, std::size_t, std::uint64_t, bool>;
auto sink(std::vector<ScoreRow>& out) {
    return [&](std::int64_t id, std::size_t column, double value, bool observed) {
        out.emplace_back(id, column, bits(value), observed);
    };
}

void compare_factors(const OpeningF40Factors& a, const OpeningF40Factors& b) {
    check(a.denominator == b.denominator && a.valid_paths == b.valid_paths, "path or denominator differs");
    for (std::size_t side = 0; side < a.sides.size(); ++side) {
        const auto& x = a.sides[side];
        const auto& y = b.sides[side];
        check(x.orders == y.orders && x.observable == y.observable && bits(x.value) == bits(y.value)
            && bits(x.numerator) == bits(y.numerator), "factor bits or counts differ");
    }
}

void compare_matching(const F40Matching& a, const F40Matching& b) {
    check(a.components == b.components && a.maximum_component_edges == b.maximum_component_edges,
        "component metadata differs");
    for (std::size_t side = 0; side < a.scans.size(); ++side) {
        check(a.scans[side].eligible == b.scans[side].eligible && a.scans[side].positive == b.scans[side].positive,
            "candidate counts differ");
    }
    check(a.selected.size() == b.selected.size(), "matching size differs");
    for (std::size_t i = 0; i < a.selected.size(); ++i) {
        const auto& x = a.selected[i];
        const auto& y = b.selected[i];
        check(std::tie(x.episode_id, x.episode_end_seq, x.replacement_order_id, x.replacement_submit_seq)
            == std::tie(y.episode_id, y.episode_end_seq, y.replacement_order_id, y.replacement_submit_seq)
            && bits(x.weight) == bits(y.weight), "selected sequence or weight bits differ");
    }
}

double cpu_seconds() {
    rusage usage{};
    getrusage(RUSAGE_SELF, &usage);
    return usage.ru_utime.tv_sec + usage.ru_utime.tv_usec / 1e6 +
        usage.ru_stime.tv_sec + usage.ru_stime.tv_usec / 1e6;
}

void run(std::string_view name, Position n, bool sparse = false, bool tie = false, int repeats = 1) {
    Fixture input;
    input.group(n, Side::buy, 10'000, 10, sparse, tie);
    input.group(17, Side::sell, 100'000'000, 10, false, true);
    input.group(19, Side::buy, 200'000'000, 10, false, true);
    const F40CandidateOptions options{sparse ? 4500 : 1'000'000, 1'000'000, 100,
        2.0, 1e6, 1e9, 1., 1., 0.125};
    F40Matching baseline;
    OpeningF40Factors factors{};
    std::vector<ScoreRow> baseline_scores;
    std::counting_semaphore<16> permits(7);
    std::array<double, 4> graph_assignment{}, total{};
    for (std::size_t pass = 0; pass < graph_assignment.size(); ++pass) {
        const auto old = pass == 0 || pass == 3;
        const auto match = old ? match_f40_opening_baseline : match_f40_opening;
        const auto score = old ? score_f40_opening_baseline : score_f40_opening;
        const auto cpu = cpu_seconds();
        for (int repeat = 0; repeat < repeats; ++repeat) {
            auto result = match(input.events, input.plan, 0, input.episodes, options, 32LL << 30, &permits);
            const auto kernel = result.graph_nanoseconds + result.assignment_nanoseconds;
            graph_assignment[pass] += kernel / 1e6;
            total[pass] += (kernel+result.candidate_nanoseconds) / 1e6;
            if (repeat != repeats-1) continue;
            std::vector<ScoreRow> scores;
            auto scored = score(input.events, input.plan, 0, input.episodes, result, 5., 3, sink(scores));
            if (!pass) {
                baseline = std::move(result);
                factors = scored;
                baseline_scores = std::move(scores);
            } else {
                compare_matching(baseline, result);
                compare_factors(factors, scored);
                check(baseline_scores == scores, "per-order score stream differs");
                if (pass == 1) {
                    for (auto& selected : result.selected) selected.replacement_slot = std::size_t(-1);
                    compare_factors(factors, score(input.events, input.plan, 0, input.episodes, result, 5., 3, {}));
                }
            }
        }
        std::cout << name << " pass=" << (old ? "old" : "new") << " graph_solve_ms="
            << graph_assignment[pass]/repeats << " full_match_ms=" << total[pass]/repeats
            << " cpu_ms=" << (cpu_seconds()-cpu)*1000/repeats << std::endl;
    }
    int available = 0;
    while (permits.try_acquire()) ++available;
    check(available == 7, "F40 did not restore worker permits");
    const auto reduction = [](const auto& times) { return 100 * (1-(times[1]+times[2])/(times[0]+times[3])); };
    std::cout << name << " edges=" << baseline.scans[0].positive+baseline.scans[1].positive
        << " max_component=" << baseline.maximum_component_edges << " components=" << baseline.components
        << " matched=" << baseline.selected.size() << " denominator=" << factors.denominator
        << " paths=" << factors.valid_paths << " graph_solve_reduction=" << reduction(graph_assignment)
        << "% full_match_reduction=" << reduction(total) << "% exact=1" << std::endl;
}
}

int main(int argc, char** argv) {
    const std::string_view scenario = argc > 1 ? argv[1] : "all";
    if (scenario == "all" || scenario == "solver") {
        check_solver(true, false);
        check_solver(false, false);
        check_solver(false, true);
    }
    if (scenario == "all" || scenario == "small") run("small", 35, false, true, 20);
    if (scenario == "all" || scenario == "medium") run("medium", 2200);
    if (scenario == "all" || scenario == "dense") run("dense", 6000);
    if (scenario == "all" || scenario == "sparse") run("sparse", 26000, true);
}
