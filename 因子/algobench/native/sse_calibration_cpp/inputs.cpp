#include "calibration.hpp"

// Reuse the signed SHPAGES1 Arrow decoder on A1's in-memory record batches.
#include "../../experiments/sse340_cpp/sse_page_envelope.cpp"

#include <chrono>

namespace sse_calibration {
namespace {

Integer midnight(const std::string& date) {
    using namespace std::chrono;
    if (date.size() != 10 || date[4] != '-' || date[7] != '-')
        throw std::invalid_argument("stock day must be ISO YYYY-MM-DD");
    const auto y = sse340::parse_integer(std::string_view(date).substr(0, 4));
    const auto m = sse340::parse_integer(std::string_view(date).substr(5, 2));
    const auto d = sse340::parse_integer(std::string_view(date).substr(8, 2));
    const auto calendar = year{static_cast<int>(y)} / month{static_cast<unsigned>(m)} / day{static_cast<unsigned>(d)};
    if (!calendar.ok() || y < 2000 || y > 2100) throw std::invalid_argument("invalid exchange date");
    return duration_cast<nanoseconds>(sys_days(calendar).time_since_epoch()).count();
}

}  // namespace

ChannelClocks read_clocks(const Json& document, const std::string& date) {
    if (document.at("schema_version").get<std::string>() != sse340::equity_clock
            || document.at("date").get<std::string>() != date
            || document.at("cutoff") != "09:35:00")
        throw std::invalid_argument("SSE clock contract/date/cutoff differs");
    ChannelClocks result;
    for (const auto& [key, clock] : document.at("channels").items()) {
        const auto channel = sse340::parse_integer(key);
        if (channel < 1 || channel > 6) throw std::invalid_argument("clock channel is outside SSE equity range");
        ClockAxis axis{clock.at("observed").get<std::vector<Integer>>(),
            clock.at("births").get<std::vector<Integer>>(), clock.at("residuals").get<std::vector<Integer>>()};
        if (axis.observed.size() > sse340::max_clock_rows)
            throw std::length_error("SSE clock row budget exceeded");
        // Validate each full axis once. Align individual stocks against the same immutable arrays.
        sse340::align_clock({}, axis.observed, axis.births, axis.residuals);
        if (!result.emplace(channel, std::move(axis)).second)
            throw std::invalid_argument("duplicate SSE equity channel clock");
    }
    return result;
}

StockDay normalize(const feed::Stock& input, const Json& phase, const ChannelClocks& clocks, Integer tick) {
    using namespace sse340;
    const auto mode = phase.at("phase").get<std::string_view>();
    if (phase.at("open") != "09:30:00" || phase.at("window_seconds") != 300
            || (mode != "window" && mode != "continuous" && mode != "missing" && mode != "excluded"))
        throw std::invalid_argument("stock day lacks admitted SSE continuous phase");
    if (!equity_code(input.code) || input.tables.size() != 3 || tick != 100)
        throw std::invalid_argument("requires an SSE equity stock and the frozen 0.01 yuan tick");
    StockPage page{input.code, Window(midnight(input.date)), 0, {}, {}, {}, true, false};
    auto identity = feed::sse_input_sha256(input, phase);
    if (mode == "excluded") {
        OpeningReplay replay;
        replay.excluded = true;
        return {input.date, input.code, std::move(identity), tick, page.window, std::move(replay)};
    }
    for (const auto& [name, kind] : std::array{std::pair{"order", Kind::order},
            std::pair{"trade", Kind::trade}, std::pair{"cancel", Kind::cancel}}) {
        const auto& source = input.tables.at(name);
        check_table(*source.table->schema(), kind);
        arrow::TableBatchReader reader(*source.table);
        while (auto batch = checked(reader.Next())) {
            if (batch->num_rows() > max_stock_rows - static_cast<Integer>(page.source.size()))
                throw std::length_error("SSE stock row budget exceeded");
            read_events(*batch, kind, page);
        }
    }
    sort_source(page.source, page.channel, page.window);
    if (page.source.empty()) return {input.date, input.code, std::move(identity), tick, page.window, {}};
    const auto& axis = clocks.at(page.channel);
    std::vector<ClockSliceRow> slice;
    slice.reserve(page.source.size());
    for (const auto& event : page.source) {
        const auto observed = std::lower_bound(axis.observed.begin(), axis.observed.end(), event.seq);
        if (observed == axis.observed.end() || *observed != event.seq)
            throw std::invalid_argument("stock sequence is absent from the verified SSE equity clock");
        const auto birth = std::upper_bound(axis.births.begin(), axis.births.end(), event.seq);
        const auto residual = std::upper_bound(axis.residuals.begin(), axis.residuals.end(), event.seq);
        slice.push_back({event.seq, observed - axis.observed.begin() + 1, birth - axis.births.begin(),
            residual - axis.residuals.begin(), birth != axis.births.begin() && birth[-1] == event.seq,
            residual != axis.residuals.begin() && residual[-1] == event.seq});
    }
    const auto positions = align_clock_slice(page.source, slice);
    return {input.date, input.code, std::move(identity), tick, page.window,
        replay_opening(page.source, positions, page.window, mode != "missing")};
}

std::uint64_t StockDay::retained_bytes() const {
    const auto bytes = [](const auto& rows) { return rows.capacity() * sizeof(rows[0]); };
    return bytes(replay.orders) + bytes(replay.events) + bytes(replay.states)
        + bytes(replay.lifecycle) + bytes(replay.children) + bytes(replay.depth);
}

Evaluation::Evaluation(const StockDay& day)
    : prestate(sse340::prepare_opening_prestate(day.replay, day.window)),
      candidates(sse340::prepare_opening_candidate_stock(day.replay, day.window, prestate.get())) {}

}  // namespace sse_calibration
