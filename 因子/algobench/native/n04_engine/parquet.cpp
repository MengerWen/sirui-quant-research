#include "parquet.hpp"

#include <arrow/io/buffered.h>

#include <openssl/evp.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <fstream>
#include <sstream>

namespace n04 {
namespace {
class Digest {
public:
    Digest() : context_(EVP_MD_CTX_new(), EVP_MD_CTX_free) {
        require(context_ && EVP_DigestInit_ex(context_.get(), EVP_sha256(), nullptr) == 1, "SHA-256 init failed");
    }
    void update(const void* bytes, std::size_t size) {
        require(EVP_DigestUpdate(context_.get(), bytes, size) == 1, "SHA-256 update failed");
    }
    std::string finish() {
        unsigned char bytes[EVP_MAX_MD_SIZE];
        unsigned int size = 0;
        require(EVP_DigestFinal_ex(context_.get(), bytes, &size) == 1 && size == 32, "SHA-256 finalization failed");
        constexpr char hex[] = "0123456789abcdef";
        std::string hash;
        for (unsigned int i = 0; i < size; ++i) {
            hash.push_back(hex[bytes[i] >> 4]);
            hash.push_back(hex[bytes[i] & 15]);
        }
        return hash;
    }
private:
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> context_;
};

std::unique_ptr<parquet::arrow::FileWriter> writer(const std::shared_ptr<arrow::Schema>& type,
                                                  const std::shared_ptr<arrow::io::OutputStream>& stream) {
    const auto storage = parquet::WriterProperties::Builder().compression(parquet::Compression::ZSTD)->build();
    const auto arrow_type = parquet::ArrowWriterProperties::Builder().store_schema()->build();
    return checked(parquet::arrow::FileWriter::Open(*type, arrow::default_memory_pool(), stream, storage, arrow_type));
}
}  // namespace

std::string sha256(const fs::path& path) {
    std::ifstream file(path, std::ios::binary);
    require(file.is_open(), "Cannot open SHA-256 input: " + path_text(path));
    Digest digest;
    std::array<char, 64 * 1024> buffer;
    while (file.read(buffer.data(), buffer.size()) || file.gcount())
        digest.update(buffer.data(), static_cast<std::size_t>(file.gcount()));
    require(file.eof() && !file.bad(), "Cannot read SHA-256 input: " + path_text(path));
    return digest.finish();
}

std::shared_ptr<arrow::Buffer> signed_payload(const fs::path& path, Text hash, std::uintmax_t size) {
    // Parse the same bytes that were hashed, even if the source pathname changes later.
    auto input = checked(arrow::io::ReadableFile::Open(path_text(path)));
    const auto length = checked(input->GetSize());
    require(length >= 0 && static_cast<std::uintmax_t>(length) == size, "Signed length mismatch: " + path_text(path));
    auto bytes = checked(input->ReadAt(0, length));
    require(bytes->size() == length, "Short read: " + path_text(path));
    Digest digest;
    digest.update(bytes->data(), static_cast<std::size_t>(bytes->size()));
    require(digest.finish() == hash, "Signed SHA-256 mismatch: " + path_text(path));
    return bytes;
}

std::unique_ptr<parquet::arrow::FileReader> open_table(const fs::path& path) {
    return checked(parquet::arrow::OpenFile(checked(arrow::io::ReadableFile::Open(path_text(path))),
                                           arrow::default_memory_pool()));
}
std::unique_ptr<parquet::arrow::FileReader> open_table(const std::shared_ptr<arrow::Buffer>& data) {
    return checked(parquet::arrow::OpenFile(std::make_shared<arrow::io::BufferReader>(data),
                                           arrow::default_memory_pool()));
}

BatchStream::BatchStream(const SignedFile& source) {
    auto input = checked(arrow::io::ReadableFile::Open(path_text(source.path)));
    const auto size = checked(input->GetSize());
    require(size > 0 && static_cast<std::uintmax_t>(size) == source.size,
            "Signed length mismatch: " + path_text(source.path));
    Digest digest;
    for (Row offset = 0; offset < size;) {
        const Row count = std::min<Row>(1 << 20, size - offset);
        const auto bytes = checked(input->ReadAt(offset, count));
        require(bytes->size() == count, "Short read: " + path_text(source.path));
        digest.update(bytes->data(), static_cast<std::size_t>(count));
        offset += count;
    }
    require(digest.finish() == source.hash, "Signed SHA-256 mismatch: " + path_text(source.path));
    parquet::ArrowReaderProperties properties;
    properties.set_pre_buffer(false);
    properties.set_batch_size(8192);
    parquet::arrow::FileReaderBuilder builder;
    checked(builder.Open(std::move(input)));
    file_ = checked(builder.properties(properties)->Build());
    reader_ = checked(file_->GetRecordBatchReader());
}

std::shared_ptr<arrow::RecordBatch> BatchStream::next() {
    return checked(reader_->Next());
}

Rows::Rows(const std::shared_ptr<arrow::Table>& table) : size(table->num_rows()) {
    for (int i = 0; i < table->num_columns(); ++i) {
        const auto& column = table->column(i);
        require(column->num_chunks() <= 1, "Expected a single chunk per column");
        if (column->num_chunks())
            require(columns.try_emplace(table->field(i)->name(), column->chunk(0)).second, "Duplicate column");
    }
}
const arrow::Array& Rows::array(Text name) const {
    const auto found = columns.find(name);
    if (found == columns.end()) throw std::invalid_argument("Missing column: " + std::string(name));
    return *found->second;
}
bool Rows::present(Text name, Row row) const { return array(name).IsValid(row); }
Text column_text(const arrow::Array& column, Row row, Text name) {
    if (column.IsNull(row)) throw std::invalid_argument("Null string column: " + std::string(name));
    if (column.type_id() == arrow::Type::STRING) return static_cast<const arrow::StringArray&>(column).GetView(row);
    if (column.type_id() == arrow::Type::LARGE_STRING)
        return static_cast<const arrow::LargeStringArray&>(column).GetView(row);
    throw std::invalid_argument("Invalid string column: " + std::string(name));
}
Row column_integer(const arrow::Array& column, Row row, Text name) {
    if (!column.IsNull(row) && column.type_id() == arrow::Type::INT64)
        return static_cast<const arrow::Int64Array&>(column).Value(row);
    throw std::invalid_argument("Missing or invalid integer column: " + std::string(name));
}
double column_number(const arrow::Array& column, Row row, Text name, double missing) {
    if (column.IsNull(row)) return missing;
    if (column.type_id() == arrow::Type::DOUBLE) {
        const auto number = static_cast<const arrow::DoubleArray&>(column).Value(row);
        return std::isnan(number) ? missing : number;
    }
    if (column.type_id() == arrow::Type::INT64)
        return static_cast<double>(static_cast<const arrow::Int64Array&>(column).Value(row));
    throw std::invalid_argument("Invalid numeric column: " + std::string(name));
}
bool column_flag(const arrow::Array& column, Row row) {
    require(column.IsValid(row) && column.type_id() == arrow::Type::BOOL, "Missing or invalid boolean column");
    return static_cast<const arrow::BooleanArray&>(column).Value(row);
}

Text Rows::text(Text name, Row row) const { return column_text(array(name), row, name); }
Row Rows::integer(Text name, Row row) const { return column_integer(array(name), row, name); }
double Rows::number(Text name, Row row, double missing) const { return column_number(array(name), row, name, missing); }
bool Rows::flag(Text name, Row row) const { return column_flag(array(name), row); }

std::shared_ptr<arrow::Schema> schema(Text spec) {
    std::istringstream tokens{std::string(spec)};
    std::vector<std::shared_ptr<arrow::Field>> fields;
    for (std::string token; tokens >> token;) {
        require(token.size() > 2 && token[1] == ':', "Invalid schema token");
        switch (token[0]) {
            case 's': fields.push_back(arrow::field(token.substr(2), arrow::utf8())); break;
            case 'i': fields.push_back(arrow::field(token.substr(2), arrow::int64())); break;
            case 'f': fields.push_back(arrow::field(token.substr(2), arrow::float64())); break;
            case 'b': fields.push_back(arrow::field(token.substr(2), arrow::boolean())); break;
            default: throw std::invalid_argument("Unknown schema type");
        }
    }
    return arrow::schema(fields);
}

TableWriter::TableWriter(const fs::path& path, Text spec, Row batch_rows)
    : schema_(schema(spec)), stream_(checked(arrow::io::BufferedOutputStream::Create(
          64 * 1024, arrow::default_memory_pool(), checked(arrow::io::FileOutputStream::Open(path_text(path)))))),
      writer_(writer(schema_, stream_)), batch_rows_(batch_rows) {
    for (const auto& field : schema_->fields()) builders_.push_back(checked(arrow::MakeBuilder(field->type())));
}
void TableWriter::append(std::initializer_list<Cell> cells) {
    append(std::span<const Cell>(cells.begin(), cells.size()));
}
void TableWriter::append(std::span<const Cell> cells) {
    require(cells.size() == builders_.size(), "Ledger row width differs from schema");
    std::size_t i = 0;
    for (const auto& cell : cells) {
        auto& builder = *builders_[i++];
        if (std::holds_alternative<std::monostate>(cell)) checked(builder.AppendNull());
        else if (const auto* integer = std::get_if<Row>(&cell))
            checked(dynamic_cast<arrow::Int64Builder&>(builder).Append(*integer));
        else if (const auto* number = std::get_if<double>(&cell))
            checked(dynamic_cast<arrow::DoubleBuilder&>(builder).Append(*number));
        else if (const auto* flag = std::get_if<bool>(&cell))
            checked(dynamic_cast<arrow::BooleanBuilder&>(builder).Append(*flag));
        else checked(dynamic_cast<arrow::StringBuilder&>(builder).Append(std::get<Text>(cell)));
    }
    if (batch_rows_ && builders_.front()->length() >= batch_rows_) flush();
}
void TableWriter::flush() {
    if (builders_.front()->length() == 0) return;
    std::vector<std::shared_ptr<arrow::Array>> columns;
    for (const auto& builder : builders_) columns.push_back(checked(builder->Finish()));
    const auto table = arrow::Table::Make(schema_, columns);
    checked(writer_->WriteTable(*table, 1024 * 1024));
}
void TableWriter::close() {
    flush();
    checked(writer_->Close());
    checked(stream_->Close());
}

void write_market(const fs::path& out, const std::shared_ptr<arrow::Table>& source,
                  const std::vector<std::pair<Row, Row>>& days) {
    auto stream = checked(arrow::io::FileOutputStream::Open(path_text(out)));
    auto file = writer(source->schema(), stream);
    for (const auto& [offset, length] : days) {
        if (length) checked(file->WriteTable(*source->Slice(offset, length), 1024 * 1024));
    }
    checked(file->Close());
    checked(stream->Close());
}
}  // namespace n04
