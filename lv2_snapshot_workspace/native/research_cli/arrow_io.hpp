#pragma once
#include "cli.hpp"

#include <arrow/api.h>
#include <arrow/compute/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/writer.h>

namespace research {

template<class T>
T take(arrow::Result<T> value) {
    if (!value.ok()) throw std::runtime_error(value.status().ToString());
    return std::move(value).ValueUnsafe();
}

inline void check(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

inline std::shared_ptr<arrow::Table> read_parquet(const fs::path& name,
                                                const std::vector<std::string>& columns = {},
                                                const std::vector<std::string>& optional = {}) {
    auto input = take(arrow::io::ReadableFile::Open(utf8(name)));
    auto reader = take(parquet::arrow::OpenFile(input, arrow::default_memory_pool()));
    if (columns.empty() && optional.empty()) return take(reader->ReadTable());
    const auto* schema = reader->parquet_reader()->metadata()->schema();
    std::vector<int> selected;
    for (const auto& column : columns) {
        const int index = schema->ColumnIndex(column);
        if (index < 0) throw std::runtime_error("missing Parquet column " + column);
        selected.push_back(index);
    }
    for (const auto& column : optional) {
        const int index = schema->ColumnIndex(column);
        if (index >= 0) selected.push_back(index);
    }
    return take(reader->ReadTable(selected));
}

inline std::shared_ptr<arrow::ChunkedArray> column(const arrow::Table& table, const std::string& field) {
    auto found = table.GetColumnByName(field);
    if (!found) throw std::runtime_error("missing or ambiguous Parquet column " + field);
    return found;
}

template<class Array>
std::shared_ptr<Array> column_as(const arrow::Table& table, const std::string& field,
                                 const std::shared_ptr<arrow::DataType>& type) {
    const auto data = column(table, field);
    const auto combined = take(arrow::Concatenate(data->chunks()));
    return std::static_pointer_cast<Array>(take(arrow::compute::Cast(combined, type)).make_array());
}

inline void write_parquet(const fs::path& target, const arrow::Table& table) {
    fs::create_directories(target.parent_path());
    const auto token = std::chrono::steady_clock::now().time_since_epoch().count();
    auto staging = target.parent_path() / (".c3-parquet-" + std::to_string(token));
    if (!fs::create_directory(staging)) throw std::runtime_error("cannot reserve Parquet staging");
    const auto temporary = staging / "data.parquet";
    try {
        auto stream = take(arrow::io::FileOutputStream::Open(utf8(temporary)));
        auto options = parquet::ArrowWriterProperties::Builder().store_schema()->build();
        check(parquet::arrow::WriteTable(table, arrow::default_memory_pool(), stream, 65536,
            parquet::default_writer_properties(), options));
        check(stream->Close());
        if (!read_parquet(temporary)->Equals(table, true))
            throw std::runtime_error("Parquet readback differs from staged result");
        fs::rename(temporary, target);
    } catch (...) {
        std::error_code ignored;
        fs::remove(temporary, ignored);
        fs::remove(staging, ignored);
        throw;
    }
    fs::remove(staging);
}

template<class Builder, class T>
std::shared_ptr<arrow::Array> values(const std::vector<T>& data) {
    Builder builder;
    check(builder.Reserve(static_cast<std::int64_t>(data.size())));
    for (const auto& value : data) check(builder.Append(value));
    return take(builder.Finish());
}

inline std::shared_ptr<arrow::Table> table(
    const std::vector<std::string>& names, std::vector<std::shared_ptr<arrow::Array>> columns) {
    std::vector<std::shared_ptr<arrow::Field>> fields;
    for (std::size_t i = 0; i < names.size(); ++i) fields.push_back(arrow::field(names[i], columns.at(i)->type()));
    return arrow::Table::Make(arrow::schema(std::move(fields)), std::move(columns));
}
} // namespace research
