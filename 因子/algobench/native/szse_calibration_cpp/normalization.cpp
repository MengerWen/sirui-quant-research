#include "calibration.hpp"

// The production Arrow decoder has internal linkage. Keep it in this translation
// unit so the calibration input can reuse it without an IPC encode/decode cycle.
#undef SZSE344_OPENING_CANDIDATES
#undef SZSE344_F40_MATCHING
#include "../../experiments/szse344_cpp/page_core.cpp"

namespace szse_calibration {
namespace {
std::int64_t midnight(const std::string& date) {
    using namespace std::chrono;
    const auto number = [&](std::size_t offset, std::size_t size) {
        const auto first = date.data() + offset;
        unsigned value;
        const auto result = std::from_chars(first, first + size, value);
        if (result.ec != std::errc{} || result.ptr != first + size)
            throw std::invalid_argument("invalid trading date");
        return value;
    };
    if (date.size() != 10 || date[4] != '-' || date[7] != '-')
        throw std::invalid_argument("expected YYYY-MM-DD trading date");
    const year_month_day day{year(static_cast<int>(number(0, 4))), month(number(5, 2)),
                             std::chrono::day(number(8, 2))};
    if (!day.ok() || day.year() < year(1970) || day.year() >= year(2262))
        throw std::invalid_argument("invalid nanosecond trading date");
    return duration_cast<nanoseconds>(sys_days(day).time_since_epoch()).count();
}

std::string_view fixed_label(const std::optional<std::string_view>& value, std::string_view axis) {
    for (const std::string_view label : {"B", "S", "L", "M", "U"}) {
        if (value == label) return label;
    }
    throw std::invalid_argument("unknown SZSE " + std::string(axis));
}
}  // namespace

StockDay normalize(const source::Stock& stock, const Json& metadata, std::int64_t tick,
                   std::span<const szse344::ChannelMessage> channel) {
    if (std::fegetround() != FE_TONEAREST || tick <= 0 || stock.code.size() != 6
        || (stock.code.front() != '0' && stock.code.front() != '3')
        || metadata.at("exchange").get<std::string>() != "XSHE")
        throw std::invalid_argument("invalid SZSE stock normalization settings");
    StockDay result{stock.date, stock.code, midnight(stock.date), tick, metadata,
                    source::input_identities(stock), {}, {}};
    const std::array names{"order", "trade", "cancel"};
    std::array<std::size_t, 4> offsets{};
    std::int64_t rows = 0;
    for (const auto name : names) {
        const auto& input = stock.tables.at(name);
        checked(input.table->ValidateFull());
        if (!input.promoted_integers.empty() || input.pandas_fallback)
            throw std::invalid_argument("SZSE stock page has a promoted identity column");
        if (input.table->num_rows() > max_rows - rows)
            throw std::length_error("SZSE stock exceeds normalized row budget");
        rows += input.table->num_rows();
    }
    result.events.reserve(static_cast<std::size_t>(rows));
    for (std::size_t index = 0; index < names.size(); ++index) {
        const auto& table = stock.tables.at(names[index]).table;
        const auto kind = static_cast<Kind>(index);
        const auto schema = raw_schema(kind, true);
        const auto selected = checked(table->SelectColumns([&] {
            std::vector<int> columns;
            for (const auto& name : schema->field_names()) columns.push_back(table->schema()->GetFieldIndex(name));
            return columns;
        }()));
        if (!selected->schema()->Equals(*schema)) throw std::invalid_argument("SZSE input table schema differs");
        arrow::TableBatchReader reader(*selected);
        while (auto batch = checked(reader.Next())) {
            const auto begin = result.events.size();
            append_events(*batch, kind, stock.code, result.midnight, result.events, true);
            if (kind == Kind::order) {
                // Raw pages may be released immediately after the callback.
                for (auto i = begin; i < result.events.size(); ++i) {
                    auto& event = result.events[i];
                    event.side = fixed_label(event.side, "side");
                    event.order_type = fixed_label(event.order_type, "order type");
                }
            }
        }
        offsets[index + 1] = result.events.size();
    }
    const auto order = [](const Event& a, const Event& b) {
        return std::tie(a.channel, a.sequence) < std::tie(b.channel, b.sequence);
    };
    auto& events = result.events;
    for (std::size_t i = 1; i < offsets.size(); ++i) {
        const auto first = events.begin() + offsets[i - 1], last = events.begin() + offsets[i];
        if (!std::is_sorted(first, last, order)) std::stable_sort(first, last, order);
    }
    std::inplace_merge(events.begin(), events.begin() + offsets[1], events.begin() + offsets[2], order);
    std::inplace_merge(events.begin(), events.begin() + offsets[2], events.end(), order);
    szse344::keep_opening_events(events, result.midnight);
    result.replay = szse344::make_replay_plan(events, result.midnight, channel);
    return result;
}
}  // namespace szse_calibration
