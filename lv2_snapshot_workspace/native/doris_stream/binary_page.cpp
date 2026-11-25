#include "internal.hpp"

#include <arrow/util/utf8.h>

#include <algorithm>
#include <charconv>
#include <cmath>
#include <limits>
#include <unordered_map>

namespace sirui::doris_stream::detail {
namespace {
bool is_null(const Cell& cell) {
    const auto* text = std::get_if<std::string_view>(&cell);
    return std::holds_alternative<std::monostate>(cell) || (text && *text == "\\N");
}

bool is_nan(const Cell& cell) {
    if (const auto* value = std::get_if<double>(&cell)) return std::isnan(*value);
    if (const auto* value = std::get_if<float>(&cell)) return std::isnan(*value);
    if (const auto* value = std::get_if<std::string_view>(&cell)) {
        auto text = *value;
        if (text.starts_with('-') || text.starts_with('+')) text.remove_prefix(1);
        return text.size() >= 3 && (text[0] == 'n' || text[0] == 'N') &&
            (text[1] == 'a' || text[1] == 'A') && (text[2] == 'n' || text[2] == 'N');
    }
    return false;
}

template <typename T> T number(std::string_view text) {
    T result{};
    const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), result);
    if (error != std::errc() || end != text.data() + text.size())
        throw std::runtime_error("invalid or unrepresentable Doris numeric value");
    return result;
}

std::int64_t integer(const Cell& cell) {
    if (const auto* signed_value = std::get_if<std::int64_t>(&cell)) return *signed_value;
    if (const auto* unsigned_value = std::get_if<std::uint64_t>(&cell);
            unsigned_value && *unsigned_value <= std::uint64_t(std::numeric_limits<std::int64_t>::max()))
        return static_cast<std::int64_t>(*unsigned_value);
    if (const auto* text = std::get_if<std::string_view>(&cell)) return number<std::int64_t>(*text);
    throw std::runtime_error("unrepresentable Doris int64 value");
}

double price(const Cell& cell) {
    if (const auto* value = std::get_if<double>(&cell)) return *value;
    if (const auto* value = std::get_if<float>(&cell)) return static_cast<double>(*value);
    if (const auto* text = std::get_if<std::string_view>(&cell)) return number<double>(*text);
    return static_cast<double>(integer(cell));
}

int code_number(std::string_view text) {
    if (text.empty() || text.size() > 6) return -1;
    int value = 0;
    for (const auto c : text) {
        if (c < '0' || c > '9') return -1;
        value = value * 10 + (c - '0');
    }
    return value;
}

int code_number(const Cell& cell) {
    if (const auto* text = std::get_if<std::string_view>(&cell)) return code_number(*text);
    const auto code = integer(cell);
    return code >= 0 && code < 1'000'000 ? static_cast<int>(code) : -1;
}

void append_cell(arrow::ArrayBuilder& builder, const Cell& cell, int& fallback) {
    if (is_null(cell)) {
        check(builder.AppendNull());
        return;
    }
    switch (builder.type()->id()) {
        case arrow::Type::INT32: {
            const auto value = integer(cell);
            if (value < std::numeric_limits<std::int32_t>::min() || value > std::numeric_limits<std::int32_t>::max())
                throw std::runtime_error("unrepresentable Doris int32 value");
            check(static_cast<arrow::Int32Builder&>(builder).Append(static_cast<std::int32_t>(value)));
            return;
        }
        case arrow::Type::INT64:
            check(static_cast<arrow::Int64Builder&>(builder).Append(integer(cell)));
            return;
        case arrow::Type::DOUBLE: {
            const auto value = price(cell);
            fallback |= std::isnan(value);
            check(static_cast<arrow::DoubleBuilder&>(builder).Append(value));
            return;
        }
        case arrow::Type::TIMESTAMP: {
            std::int64_t value;
            if (const auto* clock = std::get_if<DateTime>(&cell))
                value = timestamp_ns(clock->year, clock->month, clock->day, clock->hour, clock->minute,
                    clock->second, std::int64_t(clock->microsecond) * 1000);
            else
                value = timestamp_ns(std::string(std::get<std::string_view>(cell)));
            check(static_cast<arrow::TimestampBuilder&>(builder).Append(value));
            return;
        }
        case arrow::Type::STRING: {
            char digits[24];
            std::string_view text;
            if (const auto* raw = std::get_if<std::string_view>(&cell)) {
                text = *raw;
                if (!arrow::util::ValidateUTF8(text))
                    throw std::runtime_error("invalid UTF-8 in Doris string column");
            } else {
                const auto [end, error] = std::to_chars(digits, digits + sizeof(digits), integer(cell));
                if (error != std::errc()) throw std::runtime_error("unrepresentable Doris string value");
                text = {digits, static_cast<std::size_t>(end - digits)};
            }
            check(static_cast<arrow::StringBuilder&>(builder).Append(text));
            return;
        }
        default:
            throw std::logic_error("unsupported Arrow column in binary Doris page");
    }
}
}

struct BinaryPage::State {
    struct StockBuilders {
        std::string code;
        std::vector<std::unique_ptr<arrow::ArrayBuilder>> columns;
        std::int64_t rows = 0;
    };

    State(const Query& query, const Options& options)
        : schema(schema_for(query.table.columns)), code_index(schema->GetFieldIndex("code")),
          price_index(schema->GetFieldIndex("price")), max_rows(std::min(options.max_rows, hard_rows)),
          max_bytes(std::min(options.max_bytes, hard_bytes)) {
        if (code_index < 0) throw std::invalid_argument("binary Doris page requires projected code");
        arrow::util::InitializeUTF8();
        routes.reserve(query.codes.size());
        stocks.reserve(query.codes.size());
        for (const auto& code : query.codes) {
            routes.emplace(code_number(std::string_view(code)), stocks.size());
            stocks.push_back({code, {}, 0});
        }
        for (int i = 0; i < schema->num_fields(); ++i)
            if (arrow::is_integer(schema->field(i)->type()->id())) integers.push_back(i);
    }

    std::shared_ptr<arrow::Schema> schema;
    int code_index, price_index;
    std::size_t max_rows, max_bytes;
    std::unordered_map<int, std::size_t> routes;
    std::vector<StockBuilders> stocks;
    std::vector<int> integers;
    std::uint64_t rows = 0, bytes = 0, wire_bytes = 0, retained = 0;
    std::uint32_t promoted = 0;
    int fallback = 0;
    bool exceeded = false;
};

BinaryPage::BinaryPage(const Query& query, const Options& options)
    : state_(std::make_unique<State>(query, options)) {}

BinaryPage::~BinaryPage() = default;

bool BinaryPage::append(std::span<const Cell> cells, std::size_t wire_bytes, std::size_t legacy_bytes) {
    auto& page = *state_;
    if (page.exceeded || cells.size() != static_cast<std::size_t>(page.schema->num_fields()))
        throw std::logic_error("invalid binary Doris row");
    ++page.rows;
    page.bytes += legacy_bytes;
    page.wire_bytes += wire_bytes;
    if (page.rows > page.max_rows || page.bytes > page.max_bytes || page.wire_bytes > hard_bytes) {
        page.exceeded = true;
        return false;
    }
    const auto& code = cells[page.code_index];
    if (is_null(code)) throw std::runtime_error("Doris returned NULL in the code column");
    // The legacy parser inferred nullable integer and NaN handling on the full SQL page.
    for (const auto index : page.integers)
        if (is_null(cells[index])) page.promoted |= std::uint32_t{1} << index;
    const auto route = page.routes.find(code_number(code));
    if (route == page.routes.end()) {
        if (page.price_index >= 0) page.fallback |= is_nan(cells[page.price_index]);
        return true;
    }
    auto& stock = page.stocks[route->second];
    if (stock.columns.empty()) {
        stock.columns.resize(cells.size());
        for (int i = 0; i < page.schema->num_fields(); ++i)
            if (i != page.code_index) stock.columns[i] = value(arrow::MakeBuilder(page.schema->field(i)->type()));
    }
    for (int i = 0; i < page.schema->num_fields(); ++i)
        if (i != page.code_index) append_cell(*stock.columns[i], cells[i], page.fallback);
    ++stock.rows;
    ++page.retained;
    return true;
}

ReadResult BinaryPage::finish(Metrics& metrics) {
    auto& page = *state_;
    ++metrics.queries;
    metrics.read_rows += page.rows;
    metrics.bytes += page.bytes;
    metrics.binary_wire_bytes += page.wire_bytes;
    if (page.exceeded) return {ReadState::budget, {}, {}};
    metrics.max_completed_query_rows = std::max(metrics.max_completed_query_rows, page.rows);
    metrics.max_completed_query_bytes = std::max(metrics.max_completed_query_bytes, page.bytes);
    metrics.retained_rows += page.retained;
    const auto start = std::chrono::steady_clock::now();
    StockTable contract;
    for (const auto index : page.integers)
        if (page.promoted & (std::uint32_t{1} << index))
            contract.promoted_integers.insert(page.schema->field(index)->name());
    contract.pandas_fallback = page.fallback || page.promoted;
    ReadResult result;
    for (auto& stock : page.stocks) {
        if (!stock.rows) continue;
        arrow::ArrayVector arrays(stock.columns.size());
        for (std::size_t i = 0; i < arrays.size(); ++i)
            if (stock.columns[i]) arrays[i] = value(stock.columns[i]->Finish());
        arrays[page.code_index] = value(arrow::MakeArrayFromScalar(arrow::StringScalar(stock.code), stock.rows));
        auto table = contract;
        table.table = arrow::Table::Make(page.schema, std::move(arrays), stock.rows);
        result.stocks.emplace(std::move(stock.code), std::move(table));
    }
    metrics.group_seconds += std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    return result;
}
}
