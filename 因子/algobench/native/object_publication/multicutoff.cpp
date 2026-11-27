#include "multicutoff.hpp"
#include "internal.hpp"

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/writer.h>

#include <algorithm>
#include <array>
#include <bit>
#include <charconv>
#include <chrono>
#include <cstring>
#include <fstream>
#include <limits>
#include <set>

namespace sirui::publication {
namespace {
using detail::require;
using parquet::arrow::FileReader;
using parquet::arrow::FileWriter;

constexpr std::string_view format = "sirui-multicutoff-day-v1";
constexpr std::uint64_t footer_limit = 64ull * 1024 * 1024;
constexpr auto i64_max = std::numeric_limits<std::int64_t>::max();

void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

template<class T>
T checked(arrow::Result<T> result) {
    checked(result.status());
    return std::move(result).ValueUnsafe();
}

struct DayKeys {
    std::string payload, receipt, commit;
};

DayKeys keys(const MulticutoffOptions& options, std::string_view date) {
    const auto digits = [&](std::size_t offset, std::size_t count) {
        int value = 0;
        const auto* start = date.data() + offset;
        const auto* end = start + count;
        const auto parsed = std::from_chars(start, end, value);
        require(parsed.ec == std::errc{} && parsed.ptr == end && value > 0, "invalid multicutoff date");
        return static_cast<unsigned>(value);
    };
    require(date.size() == 10 && date[4] == '-' && date[7] == '-' &&
            date.find_first_not_of("0123456789-") == date.npos, "invalid multicutoff date");
    using namespace std::chrono;
    const year_month_day trading_day{year{static_cast<int>(digits(0, 4))}, month{digits(5, 2)}, day{digits(8, 2)}};
    require(trading_day.ok(), "invalid multicutoff date");
    const auto root = (options.key_prefix.empty() ? "" : options.key_prefix + "/") +
                      "multicutoff_days/" + std::string(date) + "/";
    DayKeys result{root + "factors.parquet", root + "receipt.json", root + "COMMIT.json"};
    for (const auto* key : {&result.payload, &result.receipt, &result.commit}) detail::validate_key(*key);
    return result;
}

std::int64_t integer(const Json& value) {
    require(value.is_number_integer() &&
            (!value.is_number_unsigned() || value.get<std::uint64_t>() <= static_cast<std::uint64_t>(i64_max)),
            "multicutoff integer is invalid or outside int64");
    const auto result = value.get<std::int64_t>();
    require(result >= 0, "multicutoff integer must be nonnegative");
    return result;
}

std::string sha(const Json& value) {
    auto result = value.get<std::string>();
    require(detail::is_sha256(result), "invalid multicutoff SHA-256");
    return result;
}

std::shared_ptr<arrow::Schema> schema_for(const std::vector<std::string>& columns) {
    arrow::FieldVector fields{arrow::field("cutoff_index", arrow::int64(), false),
                              arrow::field("cutoff_ts_ns", arrow::int64(), false),
                              arrow::field("code", arrow::utf8(), false)};
    std::set<std::string> names{"date", "code", "cutoff_index", "cutoff_ts_ns"};
    require(!columns.empty(), "multicutoff factor columns are empty");
    for (const auto& column : columns) {
        require(!column.empty() && column.find('\0') == column.npos && names.insert(column).second,
                "empty, duplicate or reserved multicutoff column");
        fields.push_back(arrow::field(column, arrow::float64()));
    }
    return arrow::schema(std::move(fields));
}

std::unique_ptr<FileReader> open_reader(std::shared_ptr<arrow::io::RandomAccessFile> input,
                                        std::shared_ptr<parquet::FileMetaData> metadata = {}) {
    parquet::arrow::FileReaderBuilder builder;
    parquet::ArrowReaderProperties properties;
    properties.set_pre_buffer(false);
    builder.properties(properties);
    checked(builder.Open(std::move(input), parquet::default_reader_properties(), std::move(metadata)));
    return checked(builder.Build());
}

std::unique_ptr<FileWriter> open_writer(const fs::path& path, const arrow::Schema& schema) {
    const auto output = checked(arrow::io::FileOutputStream::Open(detail::path_utf8(path)));
    parquet::WriterProperties::Builder properties;
    properties.compression(parquet::Compression::SNAPPY)->max_row_group_length(i64_max)->disable_statistics();
    // Encode the double bits directly, including distinct NaNs and signed zeros.
    for (int col = 3; col < schema.num_fields(); ++col) properties.disable_dictionary(schema.field(col)->name());
    return checked(FileWriter::Open(schema, arrow::default_memory_pool(), output, properties.build()));
}

std::string_view panel_text(const arrow::Array& values, std::int64_t row) {
    require(!values.IsNull(row), "multicutoff input contains a null date or code");
    if (values.type_id() == arrow::Type::STRING)
        return static_cast<const arrow::StringArray&>(values).GetView(row);
    require(values.type_id() == arrow::Type::LARGE_STRING, "multicutoff date and code must be strings");
    return static_cast<const arrow::LargeStringArray&>(values).GetView(row);
}

std::shared_ptr<arrow::Table> normalize(const CutoffPanel& cutoff, std::string_view date,
                                        const std::shared_ptr<arrow::Schema>& schema, std::uint64_t maximum_bytes) {
    auto source = checked(arrow::io::ReadableFile::Open(detail::path_utf8(cutoff.panel)));
    const auto size = checked(source->GetSize());
    require(size > 0 && static_cast<std::uint64_t>(size) <= maximum_bytes, "multicutoff input byte limit exceeded");
    const auto raw = checked(source->ReadAt(0, size));
    require(raw->size() == size, "multicutoff input changed during read");
    auto reader = open_reader(std::make_shared<arrow::io::BufferReader>(raw));
    std::shared_ptr<arrow::Schema> input_schema;
    checked(reader->GetSchema(&input_schema));
    require(input_schema->num_fields() == schema->num_fields() - 1 &&
            input_schema->field(0)->name() == "date" && input_schema->field(1)->name() == "code",
            "multicutoff input key columns or width differ");
    for (int col : {0, 1}) {
        const auto type = input_schema->field(col)->type()->id();
        require(type == arrow::Type::STRING || type == arrow::Type::LARGE_STRING,
                "multicutoff date and code must be strings");
    }
    for (int col = 2; col < input_schema->num_fields(); ++col) {
        const auto& field = input_schema->field(col);
        require(field->name() == schema->field(col + 1)->name() && field->type()->id() == arrow::Type::DOUBLE,
                "multicutoff input factor columns or dtype differ");
    }
    const auto input = checked(checked(reader->ReadTable())->CombineChunks());
    checked(input->Validate());
    require(input->num_rows() > 0, "multicutoff input panel has no rows");
    arrow::StringBuilder codes;
    for (std::int64_t row = 0; row < input->num_rows(); ++row) {
        require(panel_text(*input->column(0)->chunk(0), row) == date, "multicutoff input date differs");
        checked(codes.Append(panel_text(*input->column(1)->chunk(0), row)));
    }
    arrow::ChunkedArrayVector values{
        std::make_shared<arrow::ChunkedArray>(checked(arrow::MakeArrayFromScalar(
            arrow::Int64Scalar(cutoff.cutoff_index), input->num_rows()))),
        std::make_shared<arrow::ChunkedArray>(checked(arrow::MakeArrayFromScalar(
            arrow::Int64Scalar(cutoff.cutoff_ts_ns), input->num_rows()))),
        std::make_shared<arrow::ChunkedArray>(checked(codes.Finish()))};
    for (int col = 2; col < input->num_columns(); ++col) values.push_back(input->column(col));
    return arrow::Table::Make(schema, std::move(values), input->num_rows());
}

Json describe(const arrow::Table& table, std::int64_t index, std::int64_t timestamp) {
    checked(table.ValidateFull());
    require(table.num_rows() > 0 && table.column(0)->num_chunks() == 1 &&
            table.column(1)->num_chunks() == 1 && table.column(2)->num_chunks() == 1,
            "multicutoff row group lacks normalized stock keys");
    const auto indices = std::static_pointer_cast<arrow::Int64Array>(table.column(0)->chunk(0));
    const auto times = std::static_pointer_cast<arrow::Int64Array>(table.column(1)->chunk(0));
    const auto members = std::static_pointer_cast<arrow::StringArray>(table.column(2)->chunk(0));
    require(indices->null_count() == 0 && times->null_count() == 0 && members->null_count() == 0,
            "multicutoff row key contains null");
    std::set<std::string_view> seen;
    std::vector<std::string> codes;
    codes.reserve(static_cast<std::size_t>(table.num_rows()));
    for (std::int64_t row = 0; row < table.num_rows(); ++row) {
        require(indices->Value(row) == index && times->Value(row) == timestamp, "multicutoff row key differs");
        const auto code = members->GetView(row);
        require(!code.empty() && seen.insert(code).second, "empty or duplicate multicutoff stock code");
        codes.emplace_back(code);
    }

    static_assert(sizeof(double) == sizeof(std::uint64_t) && std::numeric_limits<double>::is_iec559);
    detail::StreamHash digest;
    std::array<char, 65536 + 9> block;
    std::size_t size = 0;
    for (int col = 3; col < table.num_columns(); ++col) {
        for (const auto& chunk : table.column(col)->chunks()) {
            const auto& values = static_cast<const arrow::DoubleArray&>(*chunk);
            for (std::int64_t row = 0; row < values.length(); ++row) {
                const bool present = !values.IsNull(row);
                block[size++] = present ? '\1' : '\0';
                if (present) {
                    const auto bits = std::bit_cast<std::uint64_t>(values.Value(row));
                    require((bits & 0x7FFFFFFFFFFFFFFFull) != 0x7FF0000000000000ull,
                            "multicutoff panel contains an infinite factor");
                    if constexpr (std::endian::native == std::endian::little) {
                        std::memcpy(block.data() + size, &bits, sizeof(bits));
                        size += sizeof(bits);
                    } else {
                        for (int shift = 0; shift < 64; shift += 8) block[size++] = static_cast<char>(bits >> shift);
                    }
                }
                if (size >= 65536) {
                    digest.add(std::string_view(block.data(), size));
                    size = 0;
                }
            }
        }
    }
    digest.add(std::string_view(block.data(), size));
    return {{"cutoff_index", index}, {"cutoff_ts_ns", timestamp}, {"rows", table.num_rows()},
            {"stock_keys_sha256", hash_bytes(detail::canonical_json(codes)).sha256},
            {"numeric_sha256", digest.finish().sha256}, {"row_group_first", index}, {"row_group_count", 1}};
}

std::uint32_t footer_length(std::string_view trailer) {
    require(trailer.size() == 8 && trailer.substr(4) == "PAR1", "invalid multicutoff Parquet footer");
    std::uint32_t length = 0;
    for (int i = 0; i < 4; ++i) length |= std::uint32_t(static_cast<unsigned char>(trailer[i])) << (i * 8);
    require(length > 0 && length <= footer_limit - 8, "multicutoff Parquet footer outside byte limit");
    return length;
}

std::int64_t group_start(const parquet::FileMetaData& metadata, int index) {
    const auto chunk = metadata.RowGroup(index)->ColumnChunk(0);
    return chunk->has_dictionary_page() ? chunk->dictionary_page_offset() : chunk->data_page_offset();
}

struct Span {
    std::int64_t offset, bytes;
    std::string sha256;
};

Span span(const Json& record) {
    const auto offset = integer(record.at("offset"));
    const auto bytes = integer(record.at("bytes"));
    require(offset >= 4 && bytes > 0 && bytes <= i64_max - offset, "invalid multicutoff byte span");
    return {offset, bytes, sha(record.at("sha256"))};
}

Json describe_span(std::istream& input, std::int64_t offset, std::int64_t bytes) {
    require(bytes > 0, "invalid multicutoff byte span");
    return {{"offset", offset}, {"bytes", bytes}, {"sha256", detail::hash_stream(input, bytes).sha256}};
}

Json build(const fs::path& path, std::string_view date, const std::vector<std::string>& columns,
           const std::vector<CutoffPanel>& cutoffs, std::uint64_t maximum_bytes) {
    require(!cutoffs.empty() && cutoffs.size() <= static_cast<std::size_t>(std::numeric_limits<int>::max()),
            "multicutoff day requires at least one cutoff and an int-sized row group count");
    std::int64_t last = -1;
    for (std::size_t i = 0; i < cutoffs.size(); ++i) {
        require(cutoffs[i].cutoff_index == static_cast<std::int64_t>(i) && cutoffs[i].cutoff_ts_ns > last,
                "multicutoff indices or timestamps are repeated, negative or out of order");
        last = cutoffs[i].cutoff_ts_ns;
    }
    const auto schema = schema_for(columns);
    auto writer = open_writer(path, *schema);
    Json index = Json::array();
    for (const auto& cutoff : cutoffs) {
        const auto table = normalize(cutoff, date, schema, maximum_bytes);
        index.push_back(describe(*table, cutoff.cutoff_index, cutoff.cutoff_ts_ns));
        checked(writer->WriteTable(*table, table->num_rows()));
        require(fs::file_size(path) <= maximum_bytes, "multicutoff output byte limit exceeded");
    }
    checked(writer->Close());
    const auto metadata = writer->metadata();
    require(metadata->num_row_groups() == static_cast<int>(cutoffs.size()), "multicutoff row group count differs");
    const auto file = checked(arrow::io::ReadableFile::Open(detail::path_utf8(path)));
    const auto size = checked(file->GetSize());
    require(size > 12 && static_cast<std::uint64_t>(size) <= maximum_bytes, "multicutoff output byte limit exceeded");
    const auto trailer = checked(file->ReadAt(size - 8, 8));
    const auto footer = size - 8 - footer_length(trailer->ToString());
    require(footer > 4 && group_start(*metadata, 0) == 4, "multicutoff Parquet byte layout differs");
    std::ifstream input(path, std::ios::binary);
    input.seekg(4);
    if (!input) throw std::runtime_error("cannot read compact Parquet output");
    for (int i = 0; i < metadata->num_row_groups(); ++i) {
        const auto start = group_start(*metadata, i);
        const auto end = i + 1 < metadata->num_row_groups() ? group_start(*metadata, i + 1) : footer;
        index[i]["data"] = describe_span(input, start, end - start);
    }
    return {{"cutoffs", std::move(index)}, {"footer", describe_span(input, footer, size - footer)}};
}

std::string wire(const Json& doc) {
    auto raw = detail::canonical_json(doc) + "\n";
    require(raw.size() <= detail::control_limit, "multicutoff record exceeds control byte limit");
    return raw;
}

Json commit_for(const AcceptedReceipt& receipt) {
    const auto& doc = receipt.document;
    return {{"format", format}, {"date", doc.at("date")}, {"run_identity_sha256", doc.at("run_identity_sha256")},
            {"receipt_sha256", receipt.sha256}, {"cutoff_index_sha256", doc.at("cutoff_index_sha256")}};
}

Digest payload(const Json& receipt) {
    const auto& record = receipt.at("payload");
    return {sha(record.at("sha256")), static_cast<std::uint64_t>(integer(record.at("bytes")))};
}

void validate_index(const Json& receipt, std::uint64_t bytes) {
    const auto& records = receipt.at("cutoffs");
    require(records.is_array() && !records.empty() &&
            records.size() <= static_cast<std::size_t>(std::numeric_limits<int>::max()), "invalid multicutoff index count");
    require(sha(receipt.at("cutoff_index_sha256")) == hash_bytes(detail::canonical_json(records)).sha256,
            "multicutoff cutoff index SHA-256 differs");
    std::int64_t offset = 4, last = -1;
    for (std::size_t i = 0; i < records.size(); ++i) {
        const auto& record = records[i];
        const auto timestamp = integer(record.at("cutoff_ts_ns"));
        require(timestamp > last && integer(record.at("cutoff_index")) == static_cast<std::int64_t>(i) &&
                integer(record.at("row_group_first")) == static_cast<std::int64_t>(i) &&
                integer(record.at("row_group_count")) == 1 && integer(record.at("rows")) > 0,
                "invalid multicutoff cutoff ordering, rows or row group");
        last = timestamp;
        sha(record.at("stock_keys_sha256"));
        sha(record.at("numeric_sha256"));
        const auto data = span(record.at("data"));
        require(data.offset == offset, "multicutoff data byte spans are not contiguous");
        offset += data.bytes;
    }
    const auto footer = span(receipt.at("footer"));
    require(footer.offset == offset && footer.bytes > 8 && footer.bytes <= static_cast<std::int64_t>(footer_limit) &&
            static_cast<std::uint64_t>(footer.offset + footer.bytes) == bytes,
            "multicutoff footer span differs");
}

std::optional<AcceptedReceipt> load(ObjectStore& storage, const MulticutoffOptions& options,
                                    const DayKeys& key, std::string_view date, bool allow_prepared, bool& committed) {
    const auto marker = detail::read_control(storage, key.commit);
    committed = marker.has_value();
    if (!committed && !allow_prepared) return std::nullopt;
    const auto raw = detail::read_control(storage, key.receipt);
    require(raw || !committed, "multicutoff COMMIT has no receipt");
    if (!raw) return std::nullopt;
    AcceptedReceipt receipt{Json::parse(raw->bytes), raw->digest.sha256};
    const auto& doc = receipt.document;
    if (marker) require(marker->bytes == wire(commit_for(receipt)), "multicutoff COMMIT hash or identity differs");
    require(doc.at("format").get<std::string>() == format && doc.at("date").get<std::string>() == date &&
            sha(doc.at("run_identity_sha256")) == options.run_identity_sha256 &&
            doc.at("payload").at("key").get<std::string>() == key.payload && raw->bytes == wire(doc),
            "multicutoff receipt format, identity or payload key differs");
    const auto bytes = payload(doc).bytes;
    require(bytes > 12 && bytes <= options.maximum_bytes, "multicutoff payload exceeds byte limit");
    validate_index(doc, bytes);
    return receipt;
}

void seal(ObjectStore& storage, const DayKeys& key, const AcceptedReceipt& receipt) {
    publish_bytes(storage, key.commit, wire(commit_for(receipt)));
}

void check_layout(FileReader& reader, const Json& doc, const arrow::Schema& expected) {
    std::shared_ptr<arrow::Schema> schema;
    checked(reader.GetSchema(&schema));
    require(schema->Equals(expected), "multicutoff Parquet schema differs");
    const auto metadata = reader.parquet_reader()->metadata();
    const auto& index = doc.at("cutoffs");
    require(metadata->num_row_groups() == static_cast<int>(index.size()), "multicutoff Parquet row group count differs");
    for (int i = 0; i < metadata->num_row_groups(); ++i) {
        const auto& record = index[i];
        const auto group = metadata->RowGroup(i);
        require(group->num_rows() == integer(record.at("rows")) &&
                group_start(*metadata, i) == span(record.at("data")).offset,
                "multicutoff Parquet row group layout differs");
    }
}

std::shared_ptr<arrow::Table> checked_group(FileReader& reader, const Json& record) {
    const auto index = integer(record.at("row_group_first"));
    auto table = checked(checked(reader.ReadRowGroup(static_cast<int>(index)))->CombineChunks());
    const auto actual = describe(*table, index, integer(record.at("cutoff_ts_ns")));
    for (const auto& field : actual.items())
        require(field.value() == record.at(field.key()), "multicutoff row, stock or numeric identity differs");
    return table;
}

std::shared_ptr<arrow::io::ReadableFile> stage_full(ObjectStore& storage, const MulticutoffOptions& options,
                                                    const DayKeys& key, const Json& doc, const fs::path& path) {
    const auto expected = payload(doc);
    stage_verified(storage, key.payload, path, expected.sha256, expected.bytes, options.maximum_bytes);
    return checked(arrow::io::ReadableFile::Open(detail::path_utf8(path)));
}

void check_file_spans(const fs::path& path, const Json& doc) {
    std::ifstream input(path, std::ios::binary);
    input.seekg(4);
    if (!input) throw std::runtime_error("cannot read verified multicutoff byte spans");
    const auto compare = [&](const Json& range) {
        const auto bytes = span(range);
        require(detail::hash_stream(input, bytes.bytes).sha256 == bytes.sha256, "multicutoff range SHA-256 differs");
    };
    for (const auto& record : doc.at("cutoffs")) compare(record.at("data"));
    compare(doc.at("footer"));
    const auto bytes = span(doc.at("footer")).bytes;
    input.seekg(-8, std::ios::end);
    std::array<char, 8> trailer;
    input.read(trailer.data(), trailer.size());
    require(input.good() && footer_length(std::string_view(trailer.data(), trailer.size())) + 8 == bytes,
            "multicutoff Parquet footer byte count differs");
}

// Parquet sees original offsets; only the verified row-group interval is accessible.
// Its authenticated footer is supplied directly to FileReaderBuilder.
class RowGroupFile final : public arrow::io::RandomAccessFile {
public:
    RowGroupFile(std::shared_ptr<arrow::io::ReadableFile> file, std::int64_t begin,
                 std::int64_t end, std::int64_t size)
        : file_(std::move(file)), begin_(begin), end_(end), size_(size), position_(begin) {}

    arrow::Status Close() override { return file_->Close(); }
    bool closed() const override { return file_->closed(); }
    arrow::Result<std::int64_t> GetSize() override { return size_; }
    arrow::Result<std::int64_t> Tell() const override { return position_; }
    arrow::Status Seek(std::int64_t position) override {
        if (position < 0 || position > size_) return arrow::Status::Invalid("invalid Parquet seek");
        position_ = position;
        return arrow::Status::OK();
    }

    arrow::Result<std::int64_t> Read(std::int64_t bytes, void* out) override {
        ARROW_ASSIGN_OR_RAISE(const auto count, ReadAt(position_, bytes, out));
        position_ += count;
        return count;
    }
    arrow::Result<std::shared_ptr<arrow::Buffer>> Read(std::int64_t bytes) override {
        ARROW_ASSIGN_OR_RAISE(auto buffer, ReadAt(position_, bytes));
        position_ += buffer->size();
        return buffer;
    }
    arrow::Result<std::int64_t> ReadAt(std::int64_t position, std::int64_t bytes, void* out) override {
        ARROW_RETURN_NOT_OK(check_span(position, bytes));
        return file_->ReadAt(position - begin_, bytes, out);
    }
    arrow::Result<std::shared_ptr<arrow::Buffer>> ReadAt(std::int64_t position, std::int64_t bytes) override {
        ARROW_RETURN_NOT_OK(check_span(position, bytes));
        return file_->ReadAt(position - begin_, bytes);
    }
private:
    arrow::Status check_span(std::int64_t position, std::int64_t bytes) const {
        if (position < begin_ || position > end_ || bytes < 0 || bytes > end_ - position)
            return arrow::Status::Invalid("Parquet read crosses authenticated row group interval");
        return arrow::Status::OK();
    }

    std::shared_ptr<arrow::io::ReadableFile> file_;
    const std::int64_t begin_, end_, size_;
    std::int64_t position_;
};

template<class SinkForSpan>
void read_spans(ObjectStore& storage, const std::string& key, const ObjectInfo& object,
                const std::vector<Span>& spans, const SinkForSpan& sink) {
    const auto start = spans.front().offset;
    const auto end = spans.back().offset + spans.back().bytes;
    std::size_t index = 0;
    std::uint64_t remaining = spans.front().bytes;
    auto hash = std::make_unique<detail::StreamHash>();
    storage.get_range(key, object, start, end - start, [&](std::string_view block) {
        while (!block.empty()) {
            require(index < spans.size(), "multicutoff range exceeds expected length");
            const auto count = std::min<std::uint64_t>(remaining, block.size());
            const auto part = block.substr(0, count);
            hash->add(part);
            sink(part);
            block.remove_prefix(count);
            remaining -= count;
            if (remaining == 0) {
                require(hash->finish().sha256 == spans[index].sha256, "multicutoff range SHA-256 differs");
                if (++index < spans.size()) {
                    remaining = spans[index].bytes;
                    hash = std::make_unique<detail::StreamHash>();
                }
            }
        }
    });
    require(index == spans.size(), "multicutoff range is incomplete");
}

std::unique_ptr<FileReader> stage_slice(ObjectStore& storage, const DayKeys& key, const Json& doc,
                                        std::int64_t first, std::int64_t end, const fs::path& path) {
    const auto observed = storage.head(key.payload);
    require(observed && observed->bytes == payload(doc).bytes, "multicutoff payload HEAD byte count differs");
    const auto footer = span(doc.at("footer"));
    std::string raw_footer;
    raw_footer.reserve(static_cast<std::size_t>(footer.bytes));
    read_spans(storage, key.payload, *observed, {footer}, [&](std::string_view bytes) { raw_footer.append(bytes); });
    auto length = footer_length(std::string_view(raw_footer).substr(raw_footer.size() - 8));
    require(length + 8 == raw_footer.size(), "multicutoff Parquet footer byte count differs");
    const auto metadata = parquet::FileMetaData::Make(raw_footer.data(), &length);
    require(length + 8 == raw_footer.size(), "multicutoff Parquet footer parse count differs");
    std::vector<Span> spans;
    for (auto i = first; i < end; ++i) spans.push_back(span(doc.at("cutoffs")[i].at("data")));
    {
        std::ofstream output(path, std::ios::binary);
        output.exceptions(std::ios::badbit | std::ios::failbit);
        read_spans(storage, key.payload, *observed, spans, [&](std::string_view bytes) {
            output.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
        });
        output.close();
    }
    return open_reader(std::make_shared<RowGroupFile>(
        checked(arrow::io::ReadableFile::Open(detail::path_utf8(path))), spans.front().offset,
        spans.back().offset + spans.back().bytes, static_cast<std::int64_t>(observed->bytes)), metadata);
}

}  // namespace

MulticutoffDayStore::MulticutoffDayStore(ObjectStore& storage, MulticutoffOptions options)
    : storage_(storage), options_(std::move(options)) {
    require(detail::is_sha256(options_.run_identity_sha256), "invalid multicutoff run identity SHA-256");
    require(!options_.scratch_root.empty() && options_.maximum_bytes > 0 &&
            options_.maximum_bytes <= static_cast<std::uint64_t>(i64_max), "invalid multicutoff scratch root or byte limit");
}

AcceptedReceipt MulticutoffDayStore::publish(std::string_view date, const std::vector<std::string>& columns,
                                             const std::vector<CutoffPanel>& cutoffs) {
    const auto key = keys(options_, date);
    detail::Scratch scratch(fs::absolute(options_.scratch_root));
    const auto path = scratch.path() / "factors.parquet";
    auto doc = build(path, date, columns, cutoffs, options_.maximum_bytes);
    const auto expected = hash_file(path);
    doc.update(Json{{"format", format}, {"date", date}, {"columns", columns},
                    {"run_identity_sha256", options_.run_identity_sha256},
                    {"cutoff_index_sha256", hash_bytes(detail::canonical_json(doc.at("cutoffs"))).sha256},
                    {"payload", {{"key", key.payload}, {"sha256", expected.sha256}, {"bytes", expected.bytes}}}});
    validate_index(doc, expected.bytes);
    const auto raw = wire(doc);
    publish_file(storage_, key.payload, path, WriteMode::create_only, expected);
    const auto confirmed = publish_bytes(storage_, key.receipt, raw);
    AcceptedReceipt receipt{std::move(doc), confirmed.sha256};
    seal(storage_, key, receipt);
    return receipt;
}

std::optional<AcceptedReceipt> MulticutoffDayStore::verify_or_recover(std::string_view date, bool recover_prepared) {
    const auto key = keys(options_, date);
    bool committed = false;
    auto receipt = load(storage_, options_, key, date, recover_prepared, committed);
    if (!receipt) return std::nullopt;
    const auto& doc = receipt->document;
    detail::Scratch scratch(fs::absolute(options_.scratch_root));
    const auto staged = scratch.path() / "verified.parquet";
    auto reader = open_reader(stage_full(storage_, options_, key, doc, staged));
    check_file_spans(staged, doc);
    check_layout(*reader, doc, *schema_for(doc.at("columns").get<std::vector<std::string>>()));
    for (const auto& record : doc.at("cutoffs")) static_cast<void>(checked_group(*reader, record));
    if (!committed) seal(storage_, key, *receipt);
    return receipt;
}

std::optional<AcceptedReceipt> MulticutoffDayStore::verify_day(std::string_view date) {
    return verify_or_recover(date, false);
}

std::optional<AcceptedReceipt> MulticutoffDayStore::recover(std::string_view date) {
    return verify_or_recover(date, true);
}

std::optional<AcceptedReceipt> MulticutoffDayStore::read_slice(std::string_view date, std::int64_t first,
                                                             std::int64_t end, const fs::path& destination) {
    require(first >= 0 && first < end && !destination.empty(), "invalid multicutoff slice bounds or destination");
    const auto key = keys(options_, date);
    bool committed = false;
    auto receipt = load(storage_, options_, key, date, false, committed);
    if (!receipt) return std::nullopt;
    const auto& doc = receipt->document;
    const auto& index = doc.at("cutoffs");
    require(static_cast<std::uint64_t>(end) <= index.size(), "multicutoff slice is outside committed bounds");
    const auto schema = schema_for(doc.at("columns").get<std::vector<std::string>>());
    detail::Scratch scratch(fs::absolute(options_.scratch_root));
    const auto input = scratch.path() / "input.parquet";
    auto reader = storage_.supports_range_reads() && (first != 0 || static_cast<std::uint64_t>(end) != index.size())
        ? stage_slice(storage_, key, doc, first, end, input)
        : open_reader(stage_full(storage_, options_, key, doc, input));
    check_layout(*reader, doc, *schema);
    const auto output = scratch.path() / "slice.parquet";
    auto writer = open_writer(output, *schema);
    for (auto i = first; i < end; ++i) {
        const auto table = checked_group(*reader, index[i]);
        checked(writer->WriteTable(*table, table->num_rows()));
    }
    checked(writer->Close());
    detail::atomic_file(destination, WriteMode::create_only, [&](std::ostream& target) {
        std::ifstream source(output, std::ios::binary);
        if (!source) throw std::runtime_error("cannot reopen verified multicutoff slice");
        detail::copy_stream(source, [&](std::string_view block) {
            target.write(block.data(), static_cast<std::streamsize>(block.size()));
        });
    });
    return receipt;
}

}  // namespace sirui::publication
