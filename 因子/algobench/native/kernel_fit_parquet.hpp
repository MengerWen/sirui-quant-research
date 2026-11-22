#pragma once
#include <arrow/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>
#include <openssl/sha.h>

#include <filesystem>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

namespace kernel_parquet {

template <class T>
T checked(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueUnsafe();
}

inline std::string sha256(const arrow::Buffer& buffer) {
    unsigned char bytes[SHA256_DIGEST_LENGTH];
    if (!SHA256(buffer.data(), static_cast<std::size_t>(buffer.size()), bytes))
        throw std::runtime_error("cannot hash stock-day summary");
    static constexpr char hex[] = "0123456789abcdef";
    std::string digest;
    for (auto byte : bytes) {
        digest.push_back(hex[byte >> 4]);
        digest.push_back(hex[byte & 15]);
    }
    return digest;
}

inline Json manifest(const std::string& path) {
    if (path == "-") return Json::parse(std::cin);
    std::ifstream input(std::filesystem::u8path(path), std::ios::binary);
    if (!input) throw std::runtime_error("cannot open stock-day manifest");
    return Json::parse(input);
}

inline std::shared_ptr<arrow::Table> read_day(const Json& file, const std::vector<std::string>& names) {
    auto input = checked(arrow::io::ReadableFile::Open(file.at("path").get<std::string>()));
    auto size = checked(input->GetSize());
    if (size != file.at("bytes").get<std::int64_t>())
        throw std::invalid_argument("stock-day summary length differs from the receipt");
    auto bytes = checked(input->ReadAt(0, size));
    if (bytes->size() != size || sha256(*bytes) != file.at("sha256").get<std::string>())
        throw std::invalid_argument("stock-day summary checksum differs from the receipt");
    auto reader = checked(parquet::arrow::OpenFile(
        std::make_shared<arrow::io::BufferReader>(bytes), arrow::default_memory_pool()));
    std::shared_ptr<arrow::Schema> schema;
    auto status = reader->GetSchema(&schema);
    if (!status.ok()) throw std::runtime_error(status.ToString());
    std::vector<int> selected;
    const auto select = [&](const std::string& name, arrow::Type::type type) {
        const int index = schema->GetFieldIndex(name);
        if (index < 0) throw std::invalid_argument("missing or ambiguous stock-day field: " + name);
        auto actual = schema->field(index)->type()->id();
        if (actual != type && !(type == arrow::Type::STRING && actual == arrow::Type::LARGE_STRING))
            throw std::invalid_argument("missing, ambiguous or incompatible stock-day field: " + name);
        selected.push_back(index);
    };
    // Parquet column indices are leaf indices; the signed daily summaries have flat schemas.
    for (const auto& field : schema->fields())
        if (field->type()->num_fields()) throw std::invalid_argument("stock-day summary must have flat columns");
    select("date", arrow::Type::STRING);
    select("code", arrow::Type::STRING);
    for (const auto& name : names) {
        select(name + "__median", arrow::Type::DOUBLE);
        for (const auto* suffix : {"__positive_count", "__zero_count", "__missing_count"})
            select(name + suffix, arrow::Type::INT64);
    }
    auto table = checked(reader->ReadTable(selected));
    if (table->num_rows() <= 0 || table->num_rows() != file.at("stock_days").get<std::int64_t>())
        throw std::invalid_argument("stock-day count differs from the receipt");
    return checked(table->CombineChunks());
}

template <class Accept>
void feed(const Json& header, const std::vector<std::string>& names, const Accept& accept) {
    const auto dates = header.at("dates").get<std::vector<std::string>>();
    const auto& files = header.at("summaries");
    if (!files.is_array() || files.size() != dates.size())
        throw std::invalid_argument("one signed summary is required for each trading day");
    for (std::size_t day = 0; day < dates.size(); ++day) {
        if (files[day].at("date") != dates[day]) throw std::invalid_argument("stock-day manifest calendar differs");
        auto table = read_day(files[day], names);
        auto column = [&](const std::string& name) {
            const auto chunks = table->GetColumnByName(name);
            if (!chunks || chunks->num_chunks() != 1) throw std::runtime_error("missing stock-day projection");
            return chunks->chunk(0);
        };
        const auto day_values = column("date");
        const auto code_values = column("code");
        const auto text = [](const arrow::Array& array, std::int64_t i) {
            if (array.type_id() == arrow::Type::LARGE_STRING)
                return static_cast<const arrow::LargeStringArray&>(array).GetView(i);
            return static_cast<const arrow::StringArray&>(array).GetView(i);
        };
        struct Scale {
            std::shared_ptr<arrow::DoubleArray> median;
            std::array<std::shared_ptr<arrow::Int64Array>, 3> counts;
        };
        std::vector<Scale> scales;
        for (const auto& name : names) {
            Scale scale;
            scale.median = std::static_pointer_cast<arrow::DoubleArray>(column(name + "__median"));
            std::size_t pos = 0;
            for (const auto* suffix : {"__positive_count", "__zero_count", "__missing_count"}) {
                auto count = std::static_pointer_cast<arrow::Int64Array>(column(name + suffix));
                if (count->null_count()) throw std::invalid_argument("missing stock-day observation count");
                scale.counts[pos++] = std::move(count);
            }
            scales.push_back(std::move(scale));
        }
        for (std::int64_t i = 0; i < table->num_rows(); ++i) {
            if (day_values->IsNull(i) || text(*day_values, i) != dates[day] || code_values->IsNull(i))
                throw std::invalid_argument("stock-day date or security differs");
            const std::string code(text(*code_values, i));
            if (code.size() != 6 || code.find_first_not_of("0123456789") != std::string::npos)
                throw std::invalid_argument("stock-day summary requires six-digit security codes");
            Json row = Json::array({dates[day], code});
            for (const auto& scale : scales) {
                const bool present = !scale.median->IsNull(i) && std::isfinite(scale.median->Value(i));
                row.push_back(Json::array({present ? Json(scale.median->Value(i)) : Json(nullptr),
                    scale.counts[0]->Value(i), scale.counts[1]->Value(i), scale.counts[2]->Value(i)}));
            }
            accept(row);
        }
    }
}
}  // namespace kernel_parquet
