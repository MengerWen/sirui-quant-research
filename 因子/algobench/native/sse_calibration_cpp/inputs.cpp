#include "calibration.hpp"
#include "calibration_replay.hpp"

// Reuse the signed SHPAGES1 Arrow decoder on A1's in-memory record batches.
#include "../../experiments/sse340_cpp/sse_page_envelope.cpp"

#include <chrono>
#include <future>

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

// Stock events are in increasing native sequence. Search from the previous
// position, with logarithmic skips when other stocks fill the channel gap.
class ClockCursor {
public:
    ClockCursor(const std::vector<Integer>& axis, Integer first, bool inclusive)
        : end_(axis.end()), cursor_(std::lower_bound(axis.begin(), end_, first)),
          inclusive_(inclusive) {}

    std::vector<Integer>::const_iterator advance(Integer sequence) {
        const auto before = [&](Integer value) { return value < sequence || (inclusive_ && value == sequence); };
        if (cursor_ == end_ || !before(*cursor_)) return cursor_;
        const auto remaining = end_ - cursor_;
        std::ptrdiff_t left = 1, right = 1;
        while (right < remaining && before(cursor_[right])) {
            left = right + 1;
            right = right <= remaining / 2 ? right * 2 : remaining;
        }
        cursor_ = std::partition_point(cursor_ + left, cursor_ + std::min(right, remaining), before);
        return cursor_;
    }

private:
    std::vector<Integer>::const_iterator end_, cursor_;
    bool inclusive_;
};

void order_events(sse340::StockPage& page, const std::array<std::size_t, 4>& boundaries) {
    using namespace sse340;
    const auto increasing = [](std::span<const Event> events) {
        return events.empty() || (events.front().seq > 0
            && std::ranges::adjacent_find(events, [](const Event& a, const Event& b) {
                return a.seq >= b.seq || a.ts > b.ts;
            }) == events.end());
    };
    // read_events has already checked the timestamp bounds. Keep the shared
    // validator for duplicates, conflicts and feeds with unordered runs.
    if (increasing(page.source)) return;
    if (page.source.size() >= 512) {
        const auto ordered = [&](std::size_t table) {
            return std::ranges::is_sorted(std::span(page.source).subspan(boundaries[table],
                boundaries[table + 1] - boundaries[table]), {}, &Event::seq);
        };
        if (ordered(0) && ordered(1) && ordered(2)) {
            const auto first = page.source.begin();
            const auto earlier = [](const Event& a, const Event& b) { return a.seq < b.seq; };
            const auto merge = [&](std::size_t split, std::size_t end) {
                if (split && split < end && earlier(page.source[split], page.source[split - 1]))
                    std::inplace_merge(first, first + split, first + end, earlier);
            };
            merge(boundaries[1], boundaries[2]);
            merge(boundaries[2], page.source.size());
            if (increasing(page.source)) return;
        }
    }
    sort_source(page.source, page.channel, page.window);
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

StockDay normalize(const feed::Stock& input, const Json& phase, const ChannelClocks& clocks, Integer tick,
                   sse340::OpeningWorkerSlots* idle_slots) {
    using namespace sse340;
    const auto mode = phase.at("phase").get<std::string_view>();
    if (phase.at("open") != "09:30:00" || phase.at("window_seconds") != 300
            || (mode != "window" && mode != "continuous" && mode != "missing" && mode != "excluded"))
        throw std::invalid_argument("stock day lacks admitted SSE continuous phase");
    if (!equity_code(input.code) || input.tables.size() != 3 || tick != 100)
        throw std::invalid_argument("requires an SSE equity stock and the frozen 0.01 yuan tick");
    StockPage page{input.code, Window(midnight(input.date)), 0, {}, {}, {}, true, false};
    if (mode == "excluded") {
        OpeningReplay replay;
        replay.excluded = true;
        return {input.date, input.code, feed::sse_input_sha256(input, phase), tick, page.window, std::move(replay)};
    }

    const std::array tables{std::pair{"order", Kind::order}, std::pair{"trade", Kind::trade},
        std::pair{"cancel", Kind::cancel}};
    Integer rows = 0;
    for (const auto& [name, _] : tables) {
        const auto& table = input.tables.at(name).table;
        if (!table) throw std::invalid_argument("invalid stock table");
        // read_events may discard rows beyond the opening cutoff.
        rows += std::min(table->num_rows(), max_stock_rows);
    }
    page.source.reserve(std::min(rows, max_stock_rows));
    OpeningWorkerLease lease(idle_slots, rows >= 100'000 ? 1 : 0);
    std::future<std::string> digest;
    std::string identity;
    if (lease.count() > 1) {
        // Hash wire rows in their original order while the caller prepares the replay.
        digest = std::async(std::launch::async, [&] {
            struct ReturnSlot {
                OpeningWorkerLease& lease;
                ~ReturnSlot() { lease.release(); }
            } returned{lease};
            return feed::sse_input_sha256(input, phase);
        });
    } else {
        identity = feed::sse_input_sha256(input, phase);
    }
    std::array<std::size_t, 4> boundaries{};
    for (const auto& [name, kind] : tables) {
        const auto& source = input.tables.at(name);
        check_table(*source.table->schema(), kind);
        arrow::TableBatchReader reader(*source.table);
        while (auto batch = checked(reader.Next())) {
            if (batch->num_rows() > max_stock_rows - static_cast<Integer>(page.source.size()))
                throw std::length_error("SSE stock row budget exceeded");
            read_events(*batch, kind, page);
        }
        boundaries[static_cast<std::size_t>(kind) + 1] = page.source.size();
    }
    order_events(page, boundaries);
    OpeningReplay replay;
    if (!page.source.empty()) {
        const auto positions = [&] {
            const auto& axis = clocks.at(page.channel);
            const auto first_sequence = page.source.front().seq;
            ClockCursor observed_clock(axis.observed, first_sequence, false),
                birth_clock(axis.births, first_sequence, true), residual_clock(axis.residuals, first_sequence, true);
            std::vector<ClockSliceRow> slice;
            slice.reserve(page.source.size());
            for (const auto& event : page.source) {
                const auto observed = observed_clock.advance(event.seq);
                if (observed == axis.observed.end() || *observed != event.seq)
                    throw std::invalid_argument("stock sequence is absent from the verified SSE equity clock");
                const auto birth = birth_clock.advance(event.seq);
                const auto residual = residual_clock.advance(event.seq);
                slice.push_back({event.seq, observed - axis.observed.begin() + 1, birth - axis.births.begin(),
                    residual - axis.residuals.begin(), birth != axis.births.begin() && birth[-1] == event.seq,
                    residual != axis.residuals.begin() && residual[-1] == event.seq});
            }
            return align_clock_slice(page.source, slice);
        }();
        replay = mode == "missing" ? replay_opening(page.source, positions, page.window, false)
            : replay_detail::replay_admitted(page.source, positions, page.window);
    }
    if (digest.valid()) identity = digest.get();
    return {input.date, input.code, std::move(identity), tick, page.window, std::move(replay)};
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
