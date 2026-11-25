#include "text_page.hpp"
#include "cell_parsing.hpp"

#include <arrow/util/bit_util.h>
#include <arrow/util/utf8.h>

#include <cmath>
#include <cstring>
#include <limits>
#include <unordered_map>

namespace sirui::doris_stream::detail {
namespace {
struct PageFull {};

class BufferBudget {
public:
    explicit BufferBudget(std::size_t limit) : limit_(limit) {}

    template <typename T>
    void reserve(std::vector<T>& data, std::size_t size) {
        if (size <= data.capacity()) return;
        const auto available = (limit_ - allocated_) / sizeof(T);
        if (size > available) throw PageFull{};
        const auto previous = data.capacity();
        data.reserve(std::min(available, std::max(size, previous * 2)));
        allocated_ += (data.capacity() - previous) * sizeof(T);
    }

    std::size_t allocated() const { return allocated_; }

    void charge(std::size_t bytes) {
        if (bytes > limit_ - allocated_) throw PageFull{};
        allocated_ += bytes;
    }

private:
    std::size_t limit_, allocated_ = 0;
};

struct Column {
    std::vector<std::uint8_t> valid;
    std::vector<std::int32_t> i32;
    std::vector<std::int64_t> i64;
    std::vector<double> f64;
    std::vector<char> strings;
    std::int64_t nulls = 0;
    std::array<char, 19> second{};
    std::int64_t second_ns = 0;

    std::int64_t time(std::string_view text) {
        if (text.size() < second.size() || text.size() > 29) return timestamp_ns(text);
        const auto prefix = text.substr(0, second.size());
        if (!second.front() || prefix != std::string_view(second.data(), second.size())) {
            second_ns = timestamp_ns(prefix);
            std::copy(prefix.begin(), prefix.end(), second.begin());
        }
        if (text.size() == second.size()) return second_ns;
        if (text[19] != '.' || text.size() == 20)
            throw std::invalid_argument("invalid subsecond timestamp");
        constexpr std::array scale{1'000'000'000, 100'000'000, 10'000'000, 1'000'000, 100'000,
            10'000, 1'000, 100, 10, 1};
        const auto suffix = text.substr(20);
        const auto fraction = number<unsigned>(suffix) * std::int64_t(scale[suffix.size()]);
        if (second_ns > std::numeric_limits<std::int64_t>::max() - fraction)
            throw std::invalid_argument("timestamp outside the nanosecond range");
        return second_ns + fraction;
    }

    void validity(std::size_t row, bool present, BufferBudget& budget) {
        if (!present && !nulls++) {
            const auto bytes = arrow::bit_util::BytesForBits(row);
            budget.reserve(valid, bytes);
            valid.resize(bytes, 0xff);
        }
        if (!nulls) return;
        const auto bytes = arrow::bit_util::BytesForBits(row + 1);
        budget.reserve(valid, bytes);
        valid.resize(bytes);
        arrow::bit_util::SetBitTo(valid.data(), row, present);
    }

    std::shared_ptr<arrow::Array> finish(const std::shared_ptr<arrow::DataType>& type, std::size_t rows) {
        if (nulls && rows % 8) valid.back() &= (1U << (rows % 8)) - 1;
        std::vector<std::shared_ptr<arrow::Buffer>> buffers{
            nulls ? arrow::Buffer::FromVector(std::move(valid)) : nullptr};
        switch (type->id()) {
            case arrow::Type::INT32:
                buffers.push_back(arrow::Buffer::FromVector(std::move(i32)));
                break;
            case arrow::Type::DOUBLE:
                buffers.push_back(arrow::Buffer::FromVector(std::move(f64)));
                break;
            case arrow::Type::STRING:
                buffers.push_back(arrow::Buffer::FromVector(std::move(i32)));
                buffers.push_back(arrow::Buffer::FromVector(std::move(strings)));
                break;
            default:
                buffers.push_back(arrow::Buffer::FromVector(std::move(i64)));
                break;
        }
        return arrow::MakeArray(arrow::ArrayData::Make(type, rows, std::move(buffers), nulls));
    }
};

template <typename T>
void push(std::vector<T>& data, T value, BufferBudget& budget) {
    budget.reserve(data, data.size() + 1);
    data.push_back(value);
}

using Append = bool (*)(Column&, std::string_view, bool, std::size_t, BufferBudget&);

template <arrow::Type::type Type, TextField Wire = TextField::text>
bool append(Column& column, std::string_view text, bool present, std::size_t row, BufferBudget& budget) {
    column.validity(row, present, budget);
    if constexpr (Type == arrow::Type::INT32) {
        push(column.i32, present ? number<std::int32_t>(text) : 0, budget);
    } else if constexpr (Type == arrow::Type::INT64) {
        push(column.i64, present ? number<std::int64_t>(text) : 0, budget);
    } else if constexpr (Type == arrow::Type::TIMESTAMP) {
        push(column.i64, present ? column.time(text) : 0, budget);
    } else if constexpr (Type == arrow::Type::DOUBLE) {
        double value = 0;
        if (present) {
            if constexpr (Wire == TextField::integer) value = static_cast<double>(number<std::int64_t>(text));
            else value = number<double>(text);
        }
        push(column.f64, value, budget);
        return std::isnan(value);
    } else {
        char digits[24];
        if constexpr (Wire == TextField::integer) {
            if (present) {
                const auto value = number<std::int64_t>(text);
                const auto [end, error] = std::to_chars(digits, digits + sizeof(digits), value);
                if (error != std::errc{}) throw std::logic_error("Doris string integer display overflow");
                text = {digits, static_cast<std::size_t>(end - digits)};
            }
        }
        if (present && !text.empty() && (text.size() == 1
                ? static_cast<unsigned char>(text.front()) >= 0x80 : !arrow::util::ValidateUTF8(text)))
            throw std::runtime_error("invalid UTF-8 in Doris string column");
        if (column.i32.empty()) push(column.i32, std::int32_t{0}, budget);
        if (present && !text.empty()) {
            budget.reserve(column.strings, column.strings.size() + text.size());
            column.strings.insert(column.strings.end(), text.begin(), text.end());
        }
        push(column.i32, static_cast<std::int32_t>(column.strings.size()), budget);
    }
    return false;
}

std::shared_ptr<arrow::Array> code_array(std::string_view code, std::size_t rows) {
    std::vector<std::int32_t> offsets(rows + 1);
    std::vector<char> text(rows * code.size());
    for (std::size_t row = 0; row < rows; ++row) {
        std::memcpy(text.data() + row * code.size(), code.data(), code.size());
        offsets[row + 1] = static_cast<std::int32_t>((row + 1) * code.size());
    }
    return arrow::MakeArray(arrow::ArrayData::Make(arrow::utf8(), rows,
        {nullptr, arrow::Buffer::FromVector(std::move(offsets)), arrow::Buffer::FromVector(std::move(text))}, 0));
}

template <TextField Wire>
Append appender(arrow::Type::type type) {
    switch (type) {
        case arrow::Type::INT32: return append<arrow::Type::INT32>;
        case arrow::Type::INT64: return append<arrow::Type::INT64>;
        case arrow::Type::TIMESTAMP: return append<arrow::Type::TIMESTAMP>;
        case arrow::Type::DOUBLE: return append<arrow::Type::DOUBLE, Wire>;
        case arrow::Type::STRING: return append<arrow::Type::STRING, Wire>;
        default: throw std::logic_error("unsupported Arrow column in text Doris page");
    }
}
}

struct TextPage::State {
    struct StockColumns {
        std::string code;
        std::vector<Column> columns;
        std::size_t rows = 0;
    };

    State(const Query& query, const Options& options, std::span<const TextField> fields)
        : schema(schema_for(query.table.columns)), code_index(schema->GetFieldIndex("code")),
          price_index(schema->GetFieldIndex("price")), max_rows(std::min(options.max_rows, hard_rows)),
          max_bytes(std::min(options.max_bytes, hard_bytes)), budget(3 * max_bytes) {
        if (code_index < 0 || fields.size() != query.table.columns.size() || fields.size() > max_fields)
            throw std::invalid_argument("unexpected Doris text result projection");
        arrow::util::InitializeUTF8();
        routes.reserve(query.codes.size());
        stocks.reserve(query.codes.size());
        for (const auto& code : query.codes) {
            routes.emplace(code_number(code), stocks.size());
            stocks.push_back({code, {}, 0});
        }
        for (int i = 0; i < schema->num_fields(); ++i) {
            const auto type = schema->field(i)->type()->id();
            if (arrow::is_integer(type)) integer_mask |= 1U << i;
            appenders.push_back(fields[i] == TextField::integer && i != code_index
                ? appender<TextField::integer>(type) : appender<TextField::text>(type));
        }
    }

    std::shared_ptr<arrow::Schema> schema;
    int code_index, price_index;
    std::size_t max_rows, max_bytes;
    BufferBudget budget;
    std::unordered_map<int, std::size_t> routes;
    std::vector<StockColumns> stocks;
    std::vector<Append> appenders;
    std::uint32_t integer_mask = 0, promoted = 0;
    std::uint64_t rows = 0, bytes = 0, wire = 0, retained = 0;
    bool fallback = false, exceeded = false;
};

TextPage::TextPage(const Query& query, const Options& options, std::span<const TextField> fields)
    : state_(std::make_unique<State>(query, options, fields)) {}

TextPage::~TextPage() = default;

bool TextPage::append(const char* const* fields, const unsigned long* lengths) {
    auto& page = *state_;
    if (page.exceeded) throw std::logic_error("append after a Doris text budget breach");
    const auto n = page.appenders.size();
    std::array<std::string_view, max_fields> cells;
    std::uint32_t missing = 0;
    std::size_t legacy = n, wire = 4;  // Field separators and MySQL packet header.
    for (std::size_t i = 0; i < n; ++i) {
        if (fields[i] && lengths[i] > max_cell_bytes)
            throw std::runtime_error("Doris result exceeds the cell budget");
        const auto text = fields[i] ? std::string_view(fields[i], lengths[i]) : std::string_view{};
        const bool null = !fields[i] || text == R"(\N)";
        cells[i] = text;
        missing |= std::uint32_t(null) << i;
        legacy += null ? 2 : lengths[i];
        wire += 1 + text.size();  // Length prefix (one byte at these field widths) or SQL NULL.
    }
    ++page.rows;
    page.bytes += legacy;
    page.wire += wire;
    if (page.rows > page.max_rows || page.bytes > page.max_bytes || page.wire > page.max_bytes) {
        page.exceeded = true;
        return false;
    }
    if (missing & (1U << page.code_index)) throw std::runtime_error("Doris returned NULL in the code column");
    page.promoted |= missing & page.integer_mask;
    const auto route = page.routes.find(code_number(cells[page.code_index]));
    if (route == page.routes.end()) {
        if (page.price_index >= 0) page.fallback |= text_nan(cells[page.price_index]);
        return true;
    }
    auto& stock = page.stocks[route->second];
    if (stock.columns.empty()) stock.columns.resize(n);
    try {
        page.budget.charge(stock.code.size() + sizeof(std::int32_t) * (stock.rows ? 1 : 2));
        for (std::size_t i = 0; i < n; ++i)
            if (static_cast<int>(i) != page.code_index)
                page.fallback |= page.appenders[i](stock.columns[i], cells[i], !(missing & (1U << i)),
                    stock.rows, page.budget);
    } catch (const PageFull&) {
        page.exceeded = true;
        return false;
    }
    ++stock.rows;
    ++page.retained;
    return true;
}

ReadResult TextPage::finish(Metrics& metrics) {
    auto& page = *state_;
    ++metrics.queries;
    metrics.read_rows += page.rows;
    metrics.bytes += page.bytes;
    metrics.text_wire_bytes += page.wire;
    if (page.exceeded) return {ReadState::budget, {}, {}};
    metrics.max_completed_query_rows = std::max(metrics.max_completed_query_rows, page.rows);
    metrics.max_completed_query_bytes = std::max(metrics.max_completed_query_bytes, page.bytes);
    metrics.retained_rows += page.retained;
    const auto start = std::chrono::steady_clock::now();
    StockTable contract;
    for (int i = 0; i < page.schema->num_fields(); ++i)
        if (page.promoted & (1U << i)) contract.promoted_integers.insert(page.schema->field(i)->name());
    contract.pandas_fallback = page.fallback || page.promoted;
    ReadResult result;
    result.retained_capacity = page.budget.allocated();
    for (auto& stock : page.stocks) {
        if (!stock.rows) continue;
        arrow::ArrayVector arrays;
        arrays.reserve(stock.columns.size());
        for (int i = 0; i < page.schema->num_fields(); ++i)
            arrays.push_back(i == page.code_index ? code_array(stock.code, stock.rows)
                : stock.columns[i].finish(page.schema->field(i)->type(), stock.rows));
        auto table = contract;
        table.table = arrow::Table::Make(page.schema, std::move(arrays), stock.rows);
        result.stocks.emplace(std::move(stock.code), std::move(table));
    }
    metrics.group_seconds += std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    return result;
}
}
