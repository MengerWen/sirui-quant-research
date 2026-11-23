#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <numeric>
#include <tuple>
#include <vector>

namespace {
enum IntegerColumn { replacement, old_order, action_time, action_sequence, first_quote, last_quote };
enum NumericColumn { old_price, old_submit_sequence, old_terminal_sequence, chase, retreat };

bool covers_quotes(std::size_t prior, std::size_t next, const std::int64_t* const* integer,
                   const double* const* numeric, bool buy) {
    if (integer[old_order][prior] >= integer[old_order][next]
        || integer[first_quote][prior] > integer[first_quote][next]
        || integer[last_quote][prior] < integer[last_quote][next]
        || !(numeric[old_submit_sequence][prior] <= numeric[old_submit_sequence][next])) return false;

    const auto earlier_terminal = numeric[old_terminal_sequence][prior];
    const auto later_terminal = numeric[old_terminal_sequence][next];
    if (std::isfinite(earlier_terminal)
        && !(std::isfinite(later_terminal) && earlier_terminal >= later_terminal)) return false;

    const auto prior_price = numeric[old_price][prior];
    const auto next_price = numeric[old_price][next];
    return buy ? prior_price <= next_price : prior_price >= next_price;
}

bool covers_amplitude(double prior, double next) {
    return std::isfinite(prior) && next > 0.0 && prior >= next;
}
}

extern "C" int bbo_action_coverage_v1(std::size_t count, const std::int64_t* const* integer,
    const double* const* numeric, const std::uint8_t* buy, std::uint8_t* covered) noexcept {
    try {
        if (!count) return 0;
        if (!integer || !numeric || !buy || !covered) return 1;
        std::fill_n(covered, count, 0);
        std::vector<std::size_t> order(count);
        std::iota(order.begin(), order.end(), 0);
        const auto action = [&](std::size_t row) {
            return std::tie(integer[replacement][row], buy[row], integer[action_time][row], integer[action_sequence][row]);
        };
        std::sort(order.begin(), order.end(), [&](auto a, auto b) {
            if (action(a) != action(b)) return action(a) < action(b);
            return integer[old_order][a] < integer[old_order][b];
        });

        std::size_t first = 0;
        for (std::size_t pos = 1; pos < count; ++pos) {
            const auto row = order[pos];
            if (action(row) != action(order[first])) {
                first = pos;
                continue;
            }
            const auto active = static_cast<unsigned>(numeric[chase][row] > 0.0)
                              | (static_cast<unsigned>(numeric[retreat][row] > 0.0) << 1);
            if (!active) continue;
            for (std::size_t other = first; other < pos && covered[row] != active; ++other) {
                const auto prior = order[other];
                if (!covers_quotes(prior, row, integer, numeric, buy[row] != 0)) continue;
                // The same action gives the same nonnegative response kernel. A lower old
                // order ID also wins when the two rounded products are equal.
                if (covers_amplitude(numeric[chase][prior], numeric[chase][row])) covered[row] |= 1;
                if (covers_amplitude(numeric[retreat][prior], numeric[retreat][row])) covered[row] |= 2;
            }
        }
        return 0;
    } catch (...) {
        return 2;
    }
}
