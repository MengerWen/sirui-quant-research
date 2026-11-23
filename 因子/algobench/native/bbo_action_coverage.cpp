#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <numeric>
#include <span>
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

struct QuoteAxis {
    const std::int64_t* sequence;
    const double* bid;
    const double* ask;
    const std::int64_t* changed[2];
    std::size_t sizes[2];
    double penalty;
    std::uint8_t own;
};

auto same_action(std::size_t row, const std::int64_t* const* columns, const std::uint8_t* buy) {
    return std::tie(columns[replacement][row], buy[row], columns[action_time][row], columns[action_sequence][row]);
}

auto ordered_actions(std::size_t count, const std::int64_t* const* integer, const std::uint8_t* buy) {
    std::vector<std::size_t> order(count);
    std::iota(order.begin(), order.end(), 0);
    std::sort(order.begin(), order.end(), [&](auto a, auto b) {
        if (same_action(a,integer,buy) != same_action(b,integer,buy))
            return same_action(a,integer,buy) < same_action(b,integer,buy);
        return integer[old_order][a] < integer[old_order][b];
    });
    return order;
}

std::uint8_t active_amplitudes(std::size_t row, const double* const* numeric) {
    return static_cast<unsigned>(numeric[chase][row] > 0.0)
         | (static_cast<unsigned>(numeric[retreat][row] > 0.0) << 1);
}

bool eligible_quote(const QuoteAxis& quotes, std::int64_t event, std::size_t row,
                    const std::int64_t* const* integer, const double* const* numeric, bool buy) {
    if (event < integer[first_quote][row] || event >= integer[last_quote][row]) return false;
    const auto seq = quotes.sequence[event];
    const auto terminal = numeric[old_terminal_sequence][row];
    const auto price = numeric[old_price][row];
    return (buy ? price < quotes.ask[event] : price > quotes.bid[event])
        && numeric[old_submit_sequence][row] < static_cast<double>(seq) && seq < integer[action_sequence][row]
        && (!std::isfinite(terminal) || static_cast<double>(seq) <= terminal);
}

std::size_t actual_quote_subset(const QuoteAxis& axis, std::size_t reference, std::size_t row,
                                const std::int64_t* const* integer, const double* const* numeric,
                                bool buy, std::uint64_t& visited) {
    const auto side = buy == (axis.own != 0);
    const auto quotes = std::span(axis.changed[side], axis.sizes[side]);
    const auto first = std::lower_bound(quotes.begin(), quotes.end(), integer[first_quote][row]);
    std::size_t eligible = 0;
    for (auto i = first; i != quotes.end() && *i < integer[last_quote][row]; ++i) {
        ++visited;
        if (!eligible_quote(axis, *i, row, integer, numeric, buy)) continue;
        if (!eligible_quote(axis, *i, reference, integer, numeric, buy)) return 0;
        ++eligible;
    }
    return eligible;
}

bool strictly_larger_product_amplitude(double prior, double next, double penalty) {
    // Above the smallest normal product, a gap of eight relative unit roundoffs
    // survives both binary64 product roundings with the same response kernel.
    return std::isfinite(prior) && next > 0.0 && penalty >= std::numeric_limits<double>::min()
        && prior - next > prior * 0x1p-50;
}
}

extern "C" int bbo_action_coverage_v1(std::size_t count, const std::int64_t* const* integer,
    const double* const* numeric, const std::uint8_t* buy, std::uint8_t* covered) noexcept {
    try {
        if (!count) return 0;
        if (!integer || !numeric || !buy || !covered) return 1;
        std::fill_n(covered, count, 0);
        const auto order = ordered_actions(count,integer,buy);

        std::size_t first = 0;
        for (std::size_t pos = 1; pos < count; ++pos) {
            const auto row = order[pos];
            if (same_action(row,integer,buy) != same_action(order[first],integer,buy)) {
                first = pos;
                continue;
            }
            const auto active = active_amplitudes(row,numeric);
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

extern "C" std::size_t bbo_action_quote_axis_size() noexcept { return sizeof(QuoteAxis); }

extern "C" int bbo_action_quote_coverage_v1(std::size_t count, const std::int64_t* const* integer,
    const double* const* numeric, const std::uint8_t* buy, const QuoteAxis* quotes,
    std::uint8_t* covered, std::uint64_t* counts) noexcept {
    try {
        if (!counts || !quotes || (count && (!integer || !numeric || !buy || !covered))) return 1;
        counts[0] = counts[1] = 0;
        if (!count) return 0;
        std::fill_n(covered, count, 0);
        const auto order = ordered_actions(count,integer,buy);
        for (std::size_t first = 0, end; first < count; first = end) {
            end = first + 1;
            while (end < count && same_action(order[first],integer,buy) == same_action(order[end],integer,buy)) ++end;
            if (end == first + 1) continue;
            for (auto pos = first; pos < end; ++pos) {
                const auto row = order[pos];
                const auto active = active_amplitudes(row,numeric);
                if (!active) continue;
                std::size_t eligible_quotes = 0;
                for (auto other = first; other < end && covered[row] != active; ++other) {
                    const auto prior = order[other];
                    if (prior == row || integer[old_order][prior] == integer[old_order][row]) continue;
                    const auto wins = [&](NumericColumn field) {
                        const auto a = numeric[field][prior], b = numeric[field][row];
                        return integer[old_order][prior] < integer[old_order][row] ? covers_amplitude(a,b)
                            : strictly_larger_product_amplitude(a,b,quotes->penalty);
                    };
                    const auto lanes = (static_cast<unsigned>(wins(chase)) | (static_cast<unsigned>(wins(retreat)) << 1))
                                     & ~static_cast<unsigned>(covered[row]);
                    if (!lanes) continue;
                    const auto eligible = actual_quote_subset(*quotes,prior,row,integer,numeric,buy[row] != 0,counts[0]);
                    if (!eligible) continue;
                    eligible_quotes = eligible;
                    covered[row] |= lanes;
                }
                if (covered[row] == active) counts[1] += eligible_quotes;
            }
        }
        return 0;
    } catch (...) {
        return 2;
    }
}
