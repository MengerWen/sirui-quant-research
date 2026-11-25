#include "stage4a_clock.hpp"
#include "sse_native.hpp"
#include "sse_page_envelope.hpp"

#include <algorithm>
#include <bit>
#include <unordered_map>

namespace sse340::driver {
namespace {

constexpr Integer exact_binary64 = Integer{1} << 53;
static_assert(std::endian::native == std::endian::little);

struct Row {
    Integer seq, ts, id, other;
    std::string_view side;
    bool same_projection(const Row& other_row) const {
        const auto same_side = std::ranges::equal(side, other_row.side, [](char a, char b) {
            const auto upper = [](char c) { return c >= 'a' && c <= 'z' ? c - 'a' + 'A' : c; };
            return upper(a) == upper(b);
        });
        return ts == other_row.ts && id == other_row.id && other == other_row.other && same_side;
    }
    Integer active_id() const {
        if (side == "B" || side == "b") return id;
        if (side == "S" || side == "s") return other;
        return 0;
    }
};

std::vector<Row> project(const ds::Stock& stock, const Window& window, Integer channel, const char* name) {
    const auto& table = *stock.tables.at(name).table;
    const auto kind = std::string_view(name);
    const bool trade = kind == "trade", cancel = kind == "cancel";
    const auto field = [&](const char* key, arrow::Type::type type) {
        const auto index = table.schema()->GetFieldIndex(key);
        require(index >= 0 && table.field(index)->type()->id() == type, "invalid A1 clock field " + std::string(key));
        return index;
    };
    const auto s = field("seq", arrow::Type::INT64);
    const auto t = field("data_time", arrow::Type::TIMESTAMP);
    const auto c = field("channel_no", arrow::Type::INT32);
    const auto a = cancel ? -1 : field(trade ? "bid_id" : "order_id", arrow::Type::INT64);
    const auto b = trade ? field("ask_id", arrow::Type::INT64) : -1;
    const auto k = trade ? field("side", arrow::Type::STRING) : -1;
    require(table.field(t)->type()->Equals(arrow::timestamp(arrow::TimeUnit::NANO)), "unexpected A1 clock time unit");
    require(table.num_rows() <= max_stock_rows, "online clock stock exceeds row budget");
    std::vector<Row> rows;
    rows.reserve(table.num_rows());
    arrow::TableBatchReader batches(table);
    while (const auto batch = checked(batches.Next())) {
        const auto& times = static_cast<const arrow::TimestampArray&>(*batch->column(t));
        const auto& seqs = static_cast<const arrow::Int64Array&>(*batch->column(s));
        const auto& channels = static_cast<const arrow::Int32Array&>(*batch->column(c));
        const auto* first = a < 0 ? nullptr : static_cast<const arrow::Int64Array*>(batch->column(a).get());
        const auto* second = b < 0 ? nullptr : static_cast<const arrow::Int64Array*>(batch->column(b).get());
        const auto* sides = k < 0 ? nullptr : static_cast<const arrow::StringArray*>(batch->column(k).get());
        for (Integer i = 0; i < batch->num_rows(); ++i) {
            const auto ts = times.Value(i);
            require(!times.IsNull(i) && ts >= window.day && ts < window.day + day_ns,
                "online clock row outside exchange date: " + stock.code);
            if (ts >= window.end) continue;
            require(!channels.IsNull(i) && channels.Value(i) == channel && !seqs.IsNull(i) && seqs.Value(i) > 0 &&
                (!first || !first->IsNull(i)) && (!second || !second->IsNull(i)),
                "online clock row differs from channel or integer contract: " + stock.code);
            rows.push_back({seqs.Value(i), ts, first ? first->Value(i) : 0, second ? second->Value(i) : 0,
                sides && !sides->IsNull(i) ? sides->GetView(i) : std::string_view{}});
        }
    }
    if (!std::ranges::is_sorted(rows, {}, &Row::seq)) std::ranges::sort(rows, {}, &Row::seq);
    const auto tail = std::unique(rows.begin(), rows.end(), [&](const Row& left, const Row& right) {
        if (left.seq != right.seq) return false;
        require(left.same_projection(right), "conflicting " + std::string(name) + " channel message: " + stock.code);
        return true;
    });
    rows.erase(tail, rows.end());
    return rows;
}

void sort_axis(std::vector<Integer>& axis) {
    if (!std::ranges::is_sorted(axis)) std::ranges::sort(axis);
    require(std::adjacent_find(axis.begin(), axis.end()) == axis.end(), "conflicting channel message positions");
}

std::string array_sha(std::span<const Integer> axis) {
    return ds::sha256(axis.empty() ? std::string_view{} :
        std::string_view(reinterpret_cast<const char*>(axis.data()), axis.size_bytes()));
}

void omit_positions(std::vector<Integer>& axis, std::vector<Integer>& omitted) {
    if (omitted.empty()) return;
    sort_axis(omitted);
    // Keep the existing allocation and compact the retained positions in place.
    auto match = omitted.begin();
    auto write = axis.begin();
    for (const auto seq : axis) {
        if (match != omitted.end() && *match == seq) ++match;
        else *write++ = seq;
    }
    require(match == omitted.end(), "missing promoted clock coordinate");
    axis.erase(write, axis.end());
}

}  // namespace

ClockRows collect_clock_rows(const ds::Stock& stock, const Window& window, Integer channel) {
    const auto orders = project(stock, window, channel, "order");
    const auto trades = project(stock, window, channel, "trade");
    const auto cancels = project(stock, window, channel, "cancel");
    ClockRows result;
    result.observed.reserve(orders.size() + trades.size() + cancels.size());
    for (const auto* table : {&orders, &trades, &cancels}) {
        for (const auto& row : *table) {
            result.observed.push_back(row.seq);
            result.native_window += window.evidence(row.ts);
        }
    }
    if (result.observed.empty()) return result;
    sort_axis(result.observed);
    result.securities = 1;

    std::vector<Integer> order_seq, order_id, trade_seq, active;
    order_seq.reserve(orders.size());
    order_id.reserve(orders.size());
    trade_seq.reserve(trades.size());
    active.reserve(trades.size());
    for (const auto& order : orders) {
        order_seq.push_back(order.seq);
        order_id.push_back(order.id);
    }
    for (const auto& trade : trades) {
        trade_seq.push_back(trade.seq);
        active.push_back(trade.active_id());
    }
    const std::vector<Integer> order_codes(orders.size()), trade_codes(trades.size());
    std::vector<std::uint8_t> births(trades.size()), residuals(orders.size());
    require(!sse_clock_support_v1(1, trades.size(), trade_codes.data(), trade_seq.data(), active.data(),
        orders.size(), order_codes.data(), order_seq.data(), order_id.data(), births.data(), residuals.data()),
        "cannot reconstruct online equity order support: " + stock.code);
    for (std::size_t i = 0; i < trades.size(); ++i) {
        if (!births[i]) continue;
        result.births.push_back(trades[i].seq);
        result.birth_window += window.evidence(trades[i].ts);
    }
    for (std::size_t i = 0; i < orders.size(); ++i) {
        if (!residuals[i]) continue;
        result.residuals.push_back(orders[i].seq);
        result.residual_window += window.evidence(orders[i].ts);
    }
    if (result.observed.back() > exact_binary64) {
        // A missing add anywhere in the channel promotes all add positions to binary64
        // in the frozen left merge. Save only the adjustments lost by that promotion.
        std::unordered_map<Integer, const Row*> adds;
        for (std::size_t i = 0; i < orders.size(); ++i)
            if (residuals[i] && orders[i].seq > exact_binary64) adds.emplace(orders[i].id, &orders[i]);
        for (std::size_t i = 0; i < trades.size(); ++i) {
            if (!births[i]) continue;
            const auto add = adds.find(active[i]);
            if (add != adds.end() && static_cast<double>(trades[i].seq) == static_cast<double>(add->second->seq)) {
                result.coincident_births.push_back(trades[i].seq);
                result.coincident_residuals.push_back(add->second->seq);
                result.coincident_birth_window += window.evidence(trades[i].ts);
                result.coincident_residual_window += window.evidence(add->second->ts);
            }
        }
    }
    return result;
}

void append_clock_rows(ClockRows& channel, const ClockRows& stock) {
    require(stock.observed.size() <= max_clock_rows - channel.observed.size(), "online clock exceeds channel row budget");
    const auto append = [](auto& target, const auto& source) {
        target.insert(target.end(), source.begin(), source.end());
    };
    append(channel.observed, stock.observed);
    append(channel.births, stock.births);
    append(channel.residuals, stock.residuals);
    append(channel.coincident_births, stock.coincident_births);
    append(channel.coincident_residuals, stock.coincident_residuals);
    channel.native_window += stock.native_window;
    channel.birth_window += stock.birth_window;
    channel.residual_window += stock.residual_window;
    channel.securities += stock.securities;
    channel.coincident_birth_window += stock.coincident_birth_window;
    channel.coincident_residual_window += stock.coincident_residual_window;
}

BuiltClock finish_clock(ClockRows rows, Integer channel, const std::string& day, const std::string& input_sha) {
    require(!rows.observed.empty(), "online equity channel has no observed messages: " + std::to_string(channel));
    sort_axis(rows.observed);
    sort_axis(rows.births);
    sort_axis(rows.residuals);
    if (rows.births.size() > rows.residuals.size()) {
        omit_positions(rows.births, rows.coincident_births);
        omit_positions(rows.residuals, rows.coincident_residuals);
        rows.birth_window -= rows.coincident_birth_window;
        rows.residual_window -= rows.coincident_residual_window;
    }
    (void)align_clock({}, rows.observed, rows.births, rows.residuals);
    const auto first = rows.observed.front(), last = rows.observed.back(), span = last - first + 1;
    const auto count = rows.observed.size();
    Json identity{{"clock", equity_clock}, {"day", day}, {"channel_no", channel}, {"kappa_enabled", false},
        {"descriptive_kappa", nullptr}, {"input_sha256", input_sha}, {"code_version", SSE340_STAGE4A_CLOCK_SHA},
        {"arrays", {{"observed", array_sha(rows.observed)}, {"births", array_sha(rows.births)},
            {"residuals", array_sha(rows.residuals)}}},
        {"completeness", {{"observed_messages", count}, {"native_min", first}, {"native_max", last}, {"native_span", span},
            {"missing_positions", span - count}, {"securities", rows.securities}, {"births", rows.births.size()},
            {"residuals", rows.residuals.size()}, {"native_window_messages", rows.native_window},
            {"births_window", rows.birth_window}, {"residuals_window", rows.residual_window},
            {"reconstructed_window_messages", rows.native_window + rows.birth_window - rows.residual_window},
            {"cancel_window_known", true}, {"cutoff_exclusive", day + " 09:35:00"}, {"completeness_applicable", false},
            {"securities_basis", "all observed equity prefixes"}, {"stock_messages", count},
            {"birth_ratio", double(rows.births.size()) / count}}}};
    const auto sha = digest(identity);
    identity["content_sha256"] = sha;
    return {{channel, sha, std::move(rows.observed), std::move(rows.births), std::move(rows.residuals)}, std::move(identity)};
}

}  // namespace sse340::driver
