#include "internal.hpp"

#include <cmath>
#include <iostream>

using Json = nlohmann::json;
#include "../kernel_fit_parquet.hpp"

namespace sirui::publication::detail {
namespace {
std::string_view text(const arrow::Array& column, std::int64_t row) {
    require(!column.IsNull(row), "source panel contains a missing stock-day key");
    if (column.type_id() == arrow::Type::STRING)
        return static_cast<const arrow::StringArray&>(column).GetView(row);
    if (column.type_id() == arrow::Type::LARGE_STRING)
        return static_cast<const arrow::LargeStringArray&>(column).GetView(row);
    throw std::invalid_argument("source panel key must be a string");
}
}  // namespace

Digest validate_source_panel(const fs::path& path, std::string_view day, std::uint64_t rows,
                             const std::vector<std::string>& columns, std::string_view stock_key,
                             std::uint64_t byte_limit) {
    using kernel_parquet::checked;
    const auto source = checked(arrow::io::ReadableFile::Open(path_utf8(path)));
    const auto size = checked(source->GetSize());
    require(size > 0 && static_cast<std::uint64_t>(size) <= byte_limit,
            "source panel exceeds native panel size contract");
    const auto raw = checked(source->ReadAt(0, size));
    require(raw->size() == size, "source panel changed while reading");
    const auto digest = kernel_parquet::sha256(*raw);
    const auto reader = checked(parquet::arrow::OpenFile(
        std::make_shared<arrow::io::BufferReader>(raw), arrow::default_memory_pool()));
    const auto expected_rows = reader->parquet_reader()->metadata()->num_rows();
    require(expected_rows > 0 && static_cast<std::uint64_t>(expected_rows) == rows,
            "source panel row count differs");
    std::shared_ptr<arrow::Schema> schema;
    const auto schema_status = reader->GetSchema(&schema);
    if (!schema_status.ok()) throw std::runtime_error(schema_status.ToString());
    require(schema->num_fields() >= 2 && static_cast<std::size_t>(schema->num_fields() - 2) == columns.size() &&
            schema->field(0)->name() == "date" && schema->field(1)->name() == "code",
            "source panel key columns or width differ");
    for (std::size_t i = 0; i < columns.size(); ++i) {
        const auto field = schema->field(static_cast<int>(i + 2));
        require(field->name() == columns[i] && field->type()->id() == arrow::Type::DOUBLE,
                "source panel factor column order or dtype differs");
    }

    reader->set_batch_size(4096);
    auto batches = checked(reader->GetRecordBatchReader());
    std::vector<std::string> codes;
    while (auto batch = checked(batches->Next())) {
        const auto dates = batch->column(0);
        const auto members = batch->column(1);
        for (std::int64_t i = 0; i < batch->num_rows(); ++i) {
            require(text(*dates, i) == day, "source panel date differs");
            codes.emplace_back(text(*members, i));
        }
        for (int col = 2; col < batch->num_columns(); ++col) {
            const auto values = std::static_pointer_cast<const arrow::DoubleArray>(batch->column(col));
            for (std::int64_t i = 0; i < batch->num_rows(); ++i)
                require(values->IsNull(i) || !std::isinf(values->Value(i)), "source panel contains an infinite factor");
        }
    }
    require(codes.size() == rows && hash_bytes(sirui::publication::detail::canonical_json(codes)).sha256 == stock_key,
            "source panel stock keys differ from run identity");
    return {digest, static_cast<std::uint64_t>(size)};
}
}  // namespace sirui::publication::detail
