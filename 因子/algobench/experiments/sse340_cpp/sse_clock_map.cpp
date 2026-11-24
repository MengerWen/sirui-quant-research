#include "sse_clock_map.hpp"
#include "sse_native.hpp"

#include <algorithm>
#include <limits>
#include <stdexcept>
#include <string>

namespace sse340 {

Window::Window(Integer midnight) : day(midnight) {
    if (day < 0 || day % day_ns != 0 || day > std::numeric_limits<Integer>::max() - day_ns)
        throw std::invalid_argument("invalid exchange midnight");
    start = day + 34'200 * second;
    end = day + 34'500 * second;
}

bool equity_code(std::string_view code) {
    if (code.size() != 6 || !std::all_of(code.begin(), code.end(), [](char c) { return c >= '0' && c <= '9'; }))
        return false;
    const auto prefix = code.substr(0, 3);
    return prefix == "600" || prefix == "601" || prefix == "603" || prefix == "605"
        || prefix == "688" || prefix == "689";
}

void sort_source(std::vector<Event>& events, Integer channel, const Window& window) {
    if (events.empty()) return;
    std::vector<Integer> seq, channels(events.size(), channel), positions(events.size());
    seq.reserve(events.size());
    for (const auto& event : events) {
        if (event.ts < window.day || event.ts >= window.end || event.seq <= 0)
            throw std::invalid_argument("source event violates timestamp or sequence contract");
        seq.push_back(event.seq);
    }
    if (!sse_clock_strict_sequence(seq.data(), seq.size())) {
        if (sse_event_order(events.size(), channels.data(), seq.data(), positions.data()))
            throw std::runtime_error("native source ordering failed");
        std::vector<Event> sorted;
        sorted.reserve(events.size());
        for (auto position : positions) {
            const auto& event = events[position];
            if (!sorted.empty() && sorted.back().seq == event.seq) {
                if (sorted.back() != event) throw std::invalid_argument("conflicting native source sequence");
                continue;
            }
            sorted.push_back(event);
        }
        events = std::move(sorted);
    }
    for (std::size_t i = 1; i < events.size(); ++i) {
        if (events[i].ts < events[i - 1].ts)
            throw std::invalid_argument("event time reverses native channel sequence");
    }
}

std::vector<ClockPosition> align_clock(std::span<const Event> stock,
    std::span<const Integer> observed, std::span<const Integer> births,
    std::span<const Integer> residuals) {
    for (auto axis : {observed, births, residuals}) {
        if (!axis.empty() && (axis.front() <= 0 || !sse_clock_strict_sequence(axis.data(), axis.size())))
            throw std::invalid_argument("equity clock axes must be increasing positive integers");
    }
    if (!std::includes(observed.begin(), observed.end(), births.begin(), births.end())
        || !std::includes(observed.begin(), observed.end(), residuals.begin(), residuals.end()))
        throw std::invalid_argument("equity support endpoints are absent from the observed axis");
    for (std::size_t i = 0; i < residuals.size(); ++i) {
        if (i >= births.size() || births[i] >= residuals[i])
            throw std::invalid_argument("equity residual prefix has no preceding birth");
    }
    for (auto b = births.begin(), r = residuals.begin(); b != births.end() && r != residuals.end();) {
        if (*b == *r) throw std::invalid_argument("equity clock birth and residual overlap");
        if (*b < *r) ++b;
        else ++r;
    }
    std::vector<ClockPosition> output;
    output.reserve(stock.size());
    for (const auto& event : stock) {
        const auto obs = std::lower_bound(observed.begin(), observed.end(), event.seq);
        if (obs == observed.end() || *obs != event.seq)
            throw std::invalid_argument("stock sequence is absent from equity clock");
        const auto b = std::upper_bound(births.begin(), births.end(), event.seq);
        const auto r = std::upper_bound(residuals.begin(), residuals.end(), event.seq);
        const auto rank = static_cast<Integer>(obs - observed.begin()) + 1;
        const auto offset = (b - births.begin()) - (r - residuals.begin());
        if (offset < 0 || offset > std::numeric_limits<Integer>::max() - rank)
            throw std::invalid_argument("invalid equity clock offset");
        output.push_back({event.seq, rank + offset, b != births.begin() && b[-1] == event.seq,
            r != residuals.begin() && r[-1] == event.seq});
    }
    return output;
}

std::vector<ClockPosition> align_clock_slice(std::span<const Event> stock,
    std::span<const ClockSliceRow> slice) {
    if (stock.size() != slice.size()) throw std::invalid_argument("compact clock and stock row count differ");
    std::vector<ClockPosition> output;
    output.reserve(stock.size());
    ClockSliceRow previous{};
    for (std::size_t i = 0; i < slice.size(); ++i) {
        const auto& row = slice[i];
        if (row.native != stock[i].seq || row.native <= previous.native
            || row.observed_rank <= previous.observed_rank || row.observed_rank > row.native
            || row.births_through < previous.births_through || row.residuals_through < previous.residuals_through
            || row.residuals_through > row.births_through || row.births_through > row.observed_rank
            || (row.birth && row.residual))
            throw std::invalid_argument("invalid compact EQUITY_CLOCK coordinates");
        const auto observed = row.observed_rank - previous.observed_rank;
        const auto births = row.births_through - previous.births_through;
        const auto residuals = row.residuals_through - previous.residuals_through;
        const auto offset = row.births_through - row.residuals_through;
        const auto birth_flag = static_cast<Integer>(row.birth), residual_flag = static_cast<Integer>(row.residual);
        if (births < birth_flag || residuals < residual_flag
            || births > observed - residuals || births - birth_flag + residuals - residual_flag >= observed
            || offset > std::numeric_limits<Integer>::max() - row.observed_rank)
            throw std::invalid_argument("invalid compact EQUITY_CLOCK support prefix");
        output.push_back({row.native, row.observed_rank + offset, row.birth, row.residual});
        previous = row;
    }
    return output;
}

std::vector<ClockPosition> single_stock_clock(std::span<const Event> stock, const Window& window) {
    std::vector<Integer> observed, trade_seq, active, order_seq, order_id;
    for (const auto& event : stock) {
        if (event.ts >= window.end) throw std::invalid_argument("clock input crosses cutoff");
        observed.push_back(event.seq);
        if (event.kind == Kind::order) {
            order_seq.push_back(event.seq);
            order_id.push_back(event.order);
        }
        if (event.kind == Kind::trade) {
            trade_seq.push_back(event.seq);
            active.push_back(event.side == Side::buy ? event.bid : event.side == Side::sell ? event.ask : 0);
        }
    }
    std::vector<Integer> trade_code(trade_seq.size()), order_code(order_seq.size());
    std::vector<std::uint8_t> birth_mask(trade_seq.size()), residual_mask(order_seq.size());
    if (sse_clock_support_v1(1, trade_seq.size(), trade_code.data(), trade_seq.data(), active.data(),
        order_seq.size(), order_code.data(), order_seq.data(), order_id.data(), birth_mask.data(), residual_mask.data()))
        throw std::invalid_argument("stock source cannot construct an equity clock");
    std::vector<Integer> births, residuals;
    for (std::size_t i = 0; i < birth_mask.size(); ++i) if (birth_mask[i]) births.push_back(trade_seq[i]);
    for (std::size_t i = 0; i < residual_mask.size(); ++i) if (residual_mask[i]) residuals.push_back(order_seq[i]);
    return align_clock(stock, observed, births, residuals);
}

}  // namespace sse340
