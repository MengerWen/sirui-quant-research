#include <algorithm>
#include <bit>
#include <cmath>
#include <cstdint>

namespace {
std::int64_t difference(std::int64_t left, std::int64_t right) noexcept {
    return std::bit_cast<std::int64_t>(
        static_cast<std::uint64_t>(left) - static_cast<std::uint64_t>(right));
}
}

extern "C" std::int64_t pair_bbo_linear_windows(std::int64_t windows,
        std::int64_t begin, std::int64_t end, const std::int64_t* const* integers,
        const double* const* values, const std::uint8_t* buy, double theta_wall,
        double theta_events, std::int64_t* groups, std::int64_t* events,
        std::uint8_t* chase, double* exponent) noexcept {
    const auto* window_groups = integers[0];
    const auto* starts = integers[1];
    const auto* cumulative = integers[2];
    const auto* axis = integers[3];
    const auto* quote_time = integers[4];
    const auto* quote_sequence = integers[5];
    const auto first = std::upper_bound(cumulative, cumulative + windows, begin) - cumulative;
    std::int64_t count = 0;
    for (auto window = first; window < windows; ++window) {
        const auto preceding = window ? cumulative[window - 1] : 0;
        if (preceding >= end) break;
        const auto group = window_groups[window];
        const auto start = starts[window];
        const auto stop = start + std::min(end, cumulative[window]) - preceding;
        const bool group_buy = buy[group] != 0;
        const auto* quote_price = values[group_buy ? 1 : 0];
        const auto order_price = values[2][group];
        const auto submitted = integers[6][group];
        const auto terminal = integers[7][group];
        const auto action = integers[8][group];
        const auto action_sequence = integers[9][group];
        const auto submit_sequence = values[3][group];
        const auto terminal_sequence = values[4][group];
        const bool finite_terminal = std::isfinite(terminal_sequence);
        for (auto position = start + std::max(begin - preceding, std::int64_t{0});
             position < stop; ++position) {
            const auto event = axis[position];
            const auto time = quote_time[event];
            const auto sequence = quote_sequence[event];
            if (!(group_buy ? order_price < quote_price[event] : order_price > quote_price[event])
                    || !(submit_sequence < sequence && sequence < action_sequence
                         && submitted < time && time <= terminal)
                    || (finite_terminal && sequence > terminal_sequence)) {
                continue;
            }
            // The axes already encode the quote side and optional move direction.
            const auto wall = static_cast<double>(difference(action, time)) / 1e9;
            const auto gap = std::max(difference(difference(action_sequence, sequence), 1),
                                      std::int64_t{0});
            groups[count] = group;
            events[count] = event;
            chase[count] = (group_buy ? 1. : -1.) * values[5][event] > 0;
            exponent[count] = -.5 * (wall / theta_wall) - .5 * (static_cast<double>(gap) / theta_events);
            ++count;
        }
    }
    return count;
}
