#include "internal.hpp"

#include <arrow/compute/api.h>
#ifdef DORIS_STREAM_ARROW_COMPUTE
#include <arrow/compute/initialize.h>
#endif
#include <arrow/csv/api.h>
#include <arrow/io/api.h>
#include <arrow/ipc/api.h>

#include <algorithm>
#include <cmath>
#include <unordered_map>

extern "C" int code_page_group32(const std::int32_t*, std::size_t, const std::int32_t*,
    std::size_t, std::size_t, std::int64_t*, std::int64_t*) noexcept;

namespace sirui::doris_stream {
namespace {
using detail::check;
using detail::value;

void initialize_compute() {
#ifdef DORIS_STREAM_ARROW_COMPUTE
    static const auto status = arrow::compute::Initialize();
    check(status);
#endif
}

auto type_for(std::string_view column) {
    if (column == "code" || column == "side" || column == "ord_type") return arrow::utf8();
    if (column == "data_time" || column == "received_time") return arrow::timestamp(arrow::TimeUnit::NANO);
    if (column == "channel_no") return arrow::int32();
    if (column == "price") return arrow::float64();
    return arrow::int64();
}

double elapsed(std::chrono::steady_clock::time_point start) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
}

std::shared_ptr<arrow::Buffer> ipc(const Table& table, std::int64_t rows) {
    auto out = value(arrow::io::BufferOutputStream::Create());
    auto writer = value(arrow::ipc::MakeStreamWriter(out, table->schema()));
    check(writer->WriteTable(*table, rows));
    check(writer->Close());
    return value(out->Finish());
}

void append(Envelope& envelope, std::shared_ptr<arrow::Buffer> buffer) {
    const auto size = static_cast<std::uint64_t>(buffer->size());
    if (size > opening_bytes - envelope.size) throw std::runtime_error("opening envelope exceeds 256 MiB");
    envelope.segments.push_back(std::move(buffer));
    envelope.size += size;
}

Table normalize_envelope_columns(const StockTable& input, const Table& projected) {
    auto result = projected;
    for (int index = 0; index < result->num_columns(); ++index) {
        const auto& field = result->field(index);
        const bool promoted = input.promoted_integers.count(field->name()) != 0;
        const bool price = input.pandas_fallback && field->name() == "price";
        if (!promoted && !price) continue;
        arrow::ArrayVector chunks;
        for (const auto& source : result->column(index)->chunks()) {
            if (promoted) {
                initialize_compute();
                // The frozen parser passed nullable integer columns through pandas float64.
                auto doubles = value(arrow::compute::Cast(*source, arrow::float64(),
                    arrow::compute::CastOptions::Unsafe()));
                chunks.push_back(value(arrow::compute::Cast(*doubles, field->type())));
            } else {
                const auto& values = static_cast<const arrow::DoubleArray&>(*source);
                arrow::DoubleBuilder builder;
                check(builder.Reserve(values.length()));
                for (std::int64_t row = 0; row < values.length(); ++row) {
                    if (values.IsNull(row) || std::isnan(values.Value(row))) builder.UnsafeAppendNull();
                    else builder.UnsafeAppend(values.Value(row));
                }
                chunks.push_back(value(builder.Finish()));
            }
        }
        result = value(result->SetColumn(index, field,
            std::make_shared<arrow::ChunkedArray>(std::move(chunks), field->type())));
    }
    return result;
}
}

std::shared_ptr<arrow::Schema> schema_for(const std::vector<std::string>& columns) {
    arrow::FieldVector fields;
    for (const auto& name : columns) fields.push_back(arrow::field(name, type_for(name)));
    return arrow::schema(std::move(fields));
}

namespace detail {
std::map<std::string, StockTable> parse_groups(const Query& query, const arrow::Buffer& data,
                                               const Options&, Metrics& metrics) {
    if (data.size() == 0) return {};
    auto started = std::chrono::steady_clock::now();
    const auto schema = schema_for(query.table.columns);
    auto read = arrow::csv::ReadOptions::Defaults();
    read.column_names = query.table.columns;
    read.block_size = 4 << 20;
    read.use_threads = false;
    auto parse = arrow::csv::ParseOptions::Defaults();
    parse.delimiter = '\t';
    auto convert = arrow::csv::ConvertOptions::Defaults();
    convert.null_values = {"\\N"};
    convert.strings_can_be_null = true;
    for (const auto& field : schema->fields())
        convert.column_types.emplace(field->name(), field->type());
    auto source = std::make_shared<arrow::io::BufferReader>(
        std::make_shared<arrow::Buffer>(data.data(), data.size()));
    auto reader = value(arrow::csv::TableReader::Make(arrow::io::default_io_context(), source, read, parse, convert));
    auto table = value(reader->Read());
    metrics.parse_seconds += elapsed(started);

    started = std::chrono::steady_clock::now();
    const int code_index = schema->GetFieldIndex("code");
    const auto codes = table->column(code_index);
    if (codes->null_count()) throw std::runtime_error("Doris returned NULL in the code column");

    StockTable retained;
    for (int index = 0; index < table->num_columns(); ++index) {
        const auto& col = table->column(index);
        if (col->null_count() && arrow::is_integer(col->type()->id()))
            retained.promoted_integers.insert(table->field(index)->name());
    }
    retained.pandas_fallback = !retained.promoted_integers.empty();
    if (const auto prices = table->GetColumnByName("price")) {
        for (const auto& chunk : prices->chunks()) {
            const auto& values = static_cast<const arrow::DoubleArray&>(*chunk);
            for (std::int64_t row = 0; row < values.length(); ++row)
                if (values.IsValid(row) && std::isnan(values.Value(row))) retained.pandas_fallback = true;
        }
    }

    std::unordered_map<std::string, std::int32_t> stock_indices;
    for (std::size_t index = 0; index < query.codes.size(); ++index)
        stock_indices.try_emplace(query.codes[index], static_cast<std::int32_t>(index));
    std::unordered_map<std::string_view, std::int32_t> dictionary;
    std::vector<std::int32_t> ids;
    std::vector<std::int32_t> mapping;
    ids.reserve(table->num_rows());
    for (const auto& chunk : codes->chunks()) {
        const auto& strings = static_cast<const arrow::StringArray&>(*chunk);
        for (std::int64_t row = 0; row < strings.length(); ++row) {
            const auto code = strings.GetView(row);
            const auto [it, inserted] = dictionary.try_emplace(code, static_cast<std::int32_t>(mapping.size()));
            if (inserted) {
                auto padded = std::string(code);
                if (padded.size() < 6) padded.insert(0, 6 - padded.size(), '0');
                const auto found = stock_indices.find(padded);
                mapping.push_back(found == stock_indices.end() ? -1 : found->second);
            }
            ids.push_back(it->second);
        }
    }

    std::map<std::string, StockTable> result;
    std::vector<std::int64_t> offsets(query.codes.size() + 1), permutation(ids.size());
    if (code_page_group32(ids.data(), ids.size(), mapping.data(), mapping.size(), query.codes.size(),
            offsets.data(), permutation.data()))
        throw std::runtime_error("native stable code grouping failed");

    if (offsets.back()) {
        // Only one take per query. All resulting stock slices preserve within-code row order.
        auto projection = value(table->RemoveColumn(code_index));
        if (query.codes.size() != 1 || offsets.back() != table->num_rows()) {
            initialize_compute();
            arrow::Int64Builder indices;
            check(indices.AppendValues(permutation.data(), offsets.back()));
            projection = value(arrow::compute::Take(projection, value(indices.Finish()),
                arrow::compute::TakeOptions::NoBoundsCheck())).table();
        }
        for (std::size_t group = 0; group < query.codes.size(); ++group) {
            const auto count = offsets[group + 1] - offsets[group];
            if (!count) continue;
            auto selected = projection->Slice(offsets[group], count);
            auto code = value(arrow::MakeArrayFromScalar(arrow::StringScalar(query.codes[group]), count));
            auto stock = retained;
            stock.table = value(selected->AddColumn(code_index, schema->field(code_index),
                std::make_shared<arrow::ChunkedArray>(std::move(code))));
            result.emplace(query.codes[group], std::move(stock));
        }
    }
    metrics.retained_rows += offsets.back();
    metrics.group_seconds += elapsed(started);
    return result;
}

Table project_for_envelope(const StockTable& stock, const std::string& name, bool compact, bool shanghai) {
    std::vector<int> indices;
    for (const auto& column : default_columns(name)) {
        if (column == "received_time" || (compact && column == "code")
                || (compact && name != "order" && column == "side")) continue;
        const auto index = stock.table->schema()->GetFieldIndex(column);
        if (index == -1) {
            if (shanghai && name == "trade" && column == "side") continue;
            throw std::invalid_argument("opening " + name + " page requires " + column);
        }
        indices.push_back(index);
    }
    return normalize_envelope_columns(stock, value(stock.table->SelectColumns(indices)));
}

std::string little_endian(std::uint64_t value) {
    std::string result(8, '\0');
    for (std::size_t byte = 0; byte < result.size(); ++byte)
        result[byte] = static_cast<char>((value >> (byte * 8)) & 255);
    return result;
}

void write_u64(std::ostream& out, std::uint64_t value) {
    const auto bytes = little_endian(value);
    out.write(bytes.data(), bytes.size());
    if (!out) throw std::runtime_error("stock stream write failed");
}
}

void Envelope::write(std::ostream& output) const {
    for (const auto& segment : segments)
        output.write(reinterpret_cast<const char*>(segment->data()), segment->size());
    if (!output) throw std::runtime_error("stock envelope write failed");
}

Envelope opening_envelope(const Stock& stock, EnvelopeFormat format, const std::vector<ChannelRow>& channel,
                          std::int64_t batch_rows) {
    static const std::map<EnvelopeFormat, std::string> versions{
        {EnvelopeFormat::szpages1, "SZPAGES1"}, {EnvelopeFormat::szpages2, "SZPAGES2"},
        {EnvelopeFormat::szpages3, "SZPAGES3"}, {EnvelopeFormat::shpages1, "SHPAGES1"}
    };
    const bool compact = format == EnvelopeFormat::szpages3;
    const bool shanghai = format == EnvelopeFormat::shpages1;
    const bool with_channel = shanghai || format == EnvelopeFormat::szpages2;
    if (batch_rows < 1 || stock.code.size() != 6 || stock.code.find_first_not_of("0123456789") != stock.code.npos
            || (!with_channel && !channel.empty()) || (format == EnvelopeFormat::szpages2 && channel.empty()))
        throw std::invalid_argument("invalid stock envelope arguments");
    Envelope result;
    append(result, arrow::Buffer::FromString(versions.at(format) + stock.code +
           detail::little_endian(detail::timestamp_ns(stock.date))));
    for (const auto name : {"order", "trade", "cancel"}) {
        const auto& table = stock.tables.at(name);
        const auto codes = table.table->GetColumnByName("code");
        if (!codes || codes->type()->id() != arrow::Type::STRING || codes->null_count())
            throw std::invalid_argument("opening page requires non-null UTF-8 stock ownership");
        for (const auto& chunk : codes->chunks()) {
            const auto& strings = static_cast<const arrow::StringArray&>(*chunk);
            for (std::int64_t row = 0; row < strings.length(); ++row)
                if (strings.GetView(row) != stock.code) throw std::invalid_argument("opening page has foreign stock rows");
        }
        auto serialized = ipc(detail::project_for_envelope(table, name, compact, shanghai), batch_rows);
        append(result, arrow::Buffer::FromString(detail::little_endian(serialized->size())));
        append(result, std::move(serialized));
    }
    if (with_channel) {
        if (opening_bytes - result.size < 8 || channel.size() > (opening_bytes - result.size - 8) / 40)
            throw std::runtime_error("channel evidence exceeds opening envelope budget");
        auto serialized = detail::little_endian(channel.size());
        serialized.reserve(8 + channel.size() * 40);
        for (const auto& row : channel)
            for (auto value : row) serialized += detail::little_endian(value);
        append(result, arrow::Buffer::FromString(std::move(serialized)));
    }
    return result;
}
}
