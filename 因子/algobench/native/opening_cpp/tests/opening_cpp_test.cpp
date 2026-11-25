#include "opening_assignment.hpp"
#include "opening_bbo.hpp"
#include "opening_cancel_phase.hpp"
#include "opening_impacts.hpp"
#include "opening_math.hpp"
#include "opening_window_states.hpp"

#include <array>
#include <bit>
#include <iostream>
#include <limits>
#include <stdexcept>

namespace {
void require(bool pass, const char* message) {
    if (!pass) throw std::runtime_error(message);
}

void math_contract() {
    using namespace opening_cpp::opening_math;
    CompensatedSum sum;
    for (const auto value : {1e16, 1.0, -1e16}) sum.add(value);
    require(sum.value() == 1.0, "compensated sum");
    require(std::signbit(numpy_pairwise_sum({})), "empty pairwise sum sign");
    std::array<double, 129> values{};
    values.fill(1.0);
    require(numpy_pairwise_sum(values) == values.size(), "pairwise split");
    require(std::signbit(numpy_tanh(-0.0)), "frozen tanh sign");
    require(numpy_tanh(std::numeric_limits<double>::infinity()) == 1.0, "frozen tanh infinity");
    require(std::isnan(numpy_tanh(std::numeric_limits<double>::quiet_NaN())), "frozen tanh NaN");
}

void matching_contract() {
    using namespace opening_cpp;
    OpeningWorkerSlots permits(2);
    std::array<int, 9> visits{};
    {
        OpeningWorkerLease lease(&permits, 2);
        require(lease.count() == 3, "worker acquisition");
        score_opening_blocks(visits.size(), lease, 1, [&](int, std::size_t block) { ++visits[block]; });
        require(std::all_of(visits.begin(), visits.end(), [](auto count) { return count == 1; }), "block ownership");
    }
    try {
        OpeningWorkerLease lease(&permits, 2);
        score_opening_blocks(1, lease, 1, [](int, std::size_t) { throw std::logic_error("worker error"); });
        require(false, "worker error propagation");
    } catch (const std::logic_error&) {
        require(permits.try_acquire() && permits.try_acquire(), "worker return");
        permits.release(2);
    }

    SharedByteBudget shared(20);
    shared.reserve(12);
    require(!shared.try_reserve(9) && shared.available() == 8, "shared budget admission");
    try {
        shared.reserve(9);
        require(false, "shared budget overflow");
    } catch (const OpeningBboGraphBudget&) {
        require(shared.used() == 12, "shared budget rollback");
    }
    shared.release(12);
    require(shared.used() == 0, "shared budget release");

    OpeningGraphBudget graph(64);
    std::array<std::int64_t, 2> chosen{};
    solve_opening_dense(chosen, 1, graph, [](auto row, auto costs) { costs[0] = row == 0 ? 1.0 : 2.0; });
    require(chosen == std::array<std::int64_t, 2>{1, 0}, "dummy and real assignment columns");
    require(graph.available() == graph.capacity(), "assignment budget return");

    const std::array<std::int64_t, 5> times{2, 2, 4, 5, 5};
    const auto [first, last] = OpeningBboWindow::clip_times(times, {0, times.size()}, 2, 5);
    require(first == 2 && last == 5, "quote window excludes submit and includes terminal");
}

void phase_contract() {
    using namespace opening_cpp;
    std::array<double, 25> values{};
    std::array<std::int64_t, 11> audit{};
    require(opening_cancel_phase_reduce_v1(0, nullptr, nullptr, 3, values.data(), audit.data()) == 0,
        "empty phase status");
    for (std::size_t i = 0; i < 24; ++i) require(std::isnan(values[i]), "empty phase NaN");
    require(values.back() == 0.0 && audit[1] == 3, "empty phase counts");

    const std::array<std::int64_t, 4> lags{1'000'000'000, 1'510'000'000, 2'010'000'000, 2'590'000'000};
    const std::array<std::int64_t, 4> owners{0, 1, 0, 2};
    require(opening_cancel_phase_reduce_v1(lags.size(), lags.data(), owners.data(), 4, values.data(), audit.data()) == 0,
        "populated phase status");
    require(audit[0] == 4 && audit[1] == 4 && audit[2] == 3 && audit[3] == 12 && audit[4] == 10, "phase counts");
    const PhaseEvents ticks{{100, 151, 201, 259}, {0, 1, 0, 2}, {2, 1, 1}};
    const auto result = reduce_phase_events(ticks, 4);
    for (std::size_t i = 0; i < result.values.size(); ++i)
        require(std::bit_cast<std::uint64_t>(result.values[i]) == std::bit_cast<std::uint64_t>(values[i]), "phase ABI");
    const auto off_grid = lags[0] + 1;
    require(opening_cancel_phase_reduce_v1(1, &off_grid, owners.data(), 1, values.data(), audit.data()) == 1,
        "phase rejects off-grid lag");
}

void window_contract() {
    using namespace opening_cpp::window_states;
    const auto quote = best_quote(10'000, 20, 10'100, 20);
    require(quote.micro == 10'050 && quote.spread == 100, "microprice");
    const std::array rows{Observation{0, 0, {}, quote, 0}, Observation{2 * second, 0, {}, quote, 0}};
    OpeningPricePath path{};
    const auto state = reduce_window_states(rows, 0, 300 * second, 100, 1, &path);
    require(state.changes == 3 && path.observed[3] && !path.observed[4], "inclusive one-second grid carry");
    require(path.return_observed[2] && !path.return_observed[3], "return observation mask");
}
}  // namespace

int main() try {
    math_contract();
    matching_contract();
    phase_contract();
    window_contract();
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
