#pragma once

#include "../../native/object_publication/publication.hpp"
#include <arrow/api.h>
#include <arrow/io/api.h>
#include <arrow/util/config.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/writer.h>
#include <json.hpp>

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <limits>
#include <map>
#include <mutex>
#include <numeric>
#include <set>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace stage1c {
namespace fs = std::filesystem;
namespace pub = sirui::publication;
using Json = nlohmann::json;
using Row = std::int64_t;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();
constexpr auto start = "2024-01-02";
constexpr auto oof_start = "2024-07-01";
constexpr auto dev_end = "2025-09-30";
constexpr auto seen_start = "2025-10-09";
constexpr auto stress_start = "2026-07-01";
constexpr auto cutoff = "2026-10-30";
constexpr auto model_root = "outputs/sirui/model-szse344-b/20261102-01a1901d/b45-20261103/";
constexpr auto label_root = "outputs/sirui/szse344-quotes-v3-20261104-01a1a0ce/";
constexpr auto l1_root = "outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/";
constexpr auto industry_root = "outputs/sirui/imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01/";
constexpr std::array<const char*, 2> horizons{"morning", "close"};

inline void require(bool ok, const std::string& message) {
    if (!ok) throw std::runtime_error(message);
}
inline void check(const arrow::Status& status) { require(status.ok(), status.ToString()); }
template <typename T> T check(arrow::Result<T> result) {
    check(result.status());
    return std::move(result).ValueUnsafe();
}
inline Json local_json(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    require(in.good(), "Cannot open " + path.string());
    return Json::parse(in);
}
inline void write_json(const fs::path& path, const Json& data) {
    pub::durable_bytes(path, data.dump(2) + "\n");
}

inline std::string key(std::string path) {
    constexpr std::string_view prefix = "/home/wangly/hdd-store/";
    if (path.starts_with(prefix)) path.erase(0, prefix.size());
    require(path.starts_with("outputs/sirui/"), "Unregistered input path " + path);
    return path;
}
inline std::string signed_path(const Json& record) {
    return record.contains("persistent_path") ? record.at("persistent_path").get<std::string>()
                                             : record.at("path").get<std::string>();
}

inline std::unique_ptr<parquet::arrow::FileReader> open_parquet(std::shared_ptr<arrow::io::RandomAccessFile> input) {
#if ARROW_VERSION_MAJOR >= 24
    return check(parquet::arrow::OpenFile(std::move(input),arrow::default_memory_pool()));
#else
    std::unique_ptr<parquet::arrow::FileReader> reader;
    check(parquet::arrow::OpenFile(std::move(input),arrow::default_memory_pool(),&reader));
    return reader;
#endif
}

class Reader {
public:
    Reader() {
        const auto aliases = local_json(fs::path(std::getenv("HOME")) / ".mc/config.json");
        const auto& configured = aliases.at("aliases").at("sirui-wangly");
        pub::S3Options options;
        options.endpoint = configured.at("url").get<std::string>();
        require(options.endpoint == "http://127.0.0.1:9000", "Expected the account loopback MinIO endpoint");
        options.bucket = "wangly";
        options.access_key = configured.at("accessKey").get<std::string>();
        options.secret_key = configured.at("secretKey").get<std::string>();
        storage_ = pub::s3_store(std::move(options));
    }

    Json control(const std::string& path, const std::string& digest) const {
        return Json::parse(bytes(path, digest, std::nullopt, 32U << 20));
    }

    // Installed before any data reads for physically isolated research runs.
    void restrict_parquet(std::set<std::string> approved) const {
        require(!approved.empty() && !boundary_, "Invalid or repeated physical input boundary");
        boundary_ = std::make_shared<Boundary>();
        boundary_->approved = std::move(approved);
    }
    Json parquet_audit() const {
        require(bool(boundary_), "No physical input boundary installed");
        const std::lock_guard lock(boundary_->mutex);
        return {{"approved_paths",boundary_->approved.size()},{"opened",boundary_->opened}};
    }

    std::unique_ptr<parquet::arrow::FileReader> parquet(const Json& record) const {
        const auto path = signed_path(record);
        if (boundary_) {
            const std::lock_guard lock(boundary_->mutex);
            require(boundary_->approved.contains(key(path)), "Unapproved physical parquet: " + path);
            ++boundary_->opened[key(path)];
        }
        const auto size = record.contains("bytes") ? std::make_optional(record.at("bytes").get<std::uint64_t>())
                                                    : std::nullopt;
        auto raw = bytes(path, record.at("sha256").get<std::string>(), size, 256U << 20);
        return open_parquet(std::make_shared<arrow::io::BufferReader>(arrow::Buffer::FromString(std::move(raw))));
    }

    static std::unique_ptr<parquet::arrow::FileReader> parquet(const fs::path& path, const Json& record) {
        auto input = check(arrow::io::ReadableFile::Open(path.string()));
        const auto size = check(input->GetSize());
        require(size > 0 && (!record.contains("bytes") || record.at("bytes") == size),
                "Relay byte count differs: " + path.string());
        auto raw = check(input->ReadAt(0, size));
        const std::string_view data(reinterpret_cast<const char*>(raw->data()), raw->size());
        require(pub::hash_bytes(data).sha256 == record.at("sha256").get<std::string>(),
                "Relay checksum differs: " + path.string());
        return open_parquet(std::make_shared<arrow::io::BufferReader>(raw));
    }

private:
    struct Boundary {
        std::mutex mutex;
        std::set<std::string> approved;
        std::map<std::string, std::size_t> opened;
    };
    mutable std::shared_ptr<Boundary> boundary_;
    std::string bytes(const std::string& path, const std::string& digest,
                      std::optional<std::uint64_t> length, std::uint64_t maximum) const {
        auto obj = pub::read_object(*storage_, key(path), maximum);
        require(obj.has_value(), "Missing signed object: " + path);
        require(obj->digest.sha256 == digest && (!length || obj->digest.bytes == *length),
                "Signed source differs: " + path);
        return std::move(obj->bytes);
    }
    std::unique_ptr<pub::ObjectStore> storage_;
};

inline std::shared_ptr<arrow::Table> project(parquet::arrow::FileReader& file,
                                            const std::vector<std::string>& names) {
    std::shared_ptr<arrow::Schema> schema;
    check(file.GetSchema(&schema));
    std::vector<int> selected;
    for (const auto& name : names) {
        int index = schema->GetFieldIndex(name);
        require(index >= 0, "Missing or ambiguous field " + name);
        selected.push_back(index);
    }
    file.set_use_threads(false);
#if ARROW_VERSION_MAJOR >= 24
    return check(check(file.ReadTable(selected))->CombineChunks());
#else
    std::shared_ptr<arrow::Table> table;
    check(file.ReadTable(selected,&table));
    return check(table->CombineChunks());
#endif
}
inline std::shared_ptr<arrow::Table> project_group(parquet::arrow::FileReader& file,int group,const std::vector<int>& selected) {
#if ARROW_VERSION_MAJOR >= 24
    return check(check(file.ReadRowGroup(group,selected))->CombineChunks());
#else
    std::shared_ptr<arrow::Table> table;
    check(file.ReadRowGroup(group,selected,&table));
    return check(table->CombineChunks());
#endif
}
inline const arrow::Array& column(const arrow::Table& table, const std::string& name) {
    const auto ptr = table.GetColumnByName(name);
    require(ptr && ptr->num_chunks() == 1, "Missing column or empty table: " + name);
    return *ptr->chunk(0);
}
inline std::string string_at(const arrow::Array& array, Row row) {
    if (array.IsNull(row)) return {};
    switch (array.type_id()) {
    case arrow::Type::STRING:
        return static_cast<const arrow::StringArray&>(array).GetString(row);
    case arrow::Type::LARGE_STRING:
        return static_cast<const arrow::LargeStringArray&>(array).GetString(row);
    case arrow::Type::DICTIONARY: {
        const auto& dictionary = static_cast<const arrow::DictionaryArray&>(array);
        return string_at(*dictionary.dictionary(), dictionary.GetValueIndex(row));
    }
    default:
        return check(array.GetScalar(row))->ToString();
    }
}
inline double number(const arrow::Array& array, Row row) {
    if (array.IsNull(row)) return missing;
    switch (array.type_id()) {
    case arrow::Type::FLOAT: return static_cast<const arrow::FloatArray&>(array).Value(row);
    case arrow::Type::DOUBLE: return static_cast<const arrow::DoubleArray&>(array).Value(row);
    case arrow::Type::INT64: return static_cast<const arrow::Int64Array&>(array).Value(row);
    case arrow::Type::INT32: return static_cast<const arrow::Int32Array&>(array).Value(row);
    default: throw std::runtime_error("Unexpected numeric column type " + array.type()->ToString());
    }
}
inline bool flag(const arrow::Array& array, Row row) {
    require(array.type_id() == arrow::Type::BOOL && !array.IsNull(row), "Invalid required boolean");
    return static_cast<const arrow::BooleanArray&>(array).Value(row);
}
inline int stock_code(const std::string& text) {
    const auto length = std::min<std::size_t>(6, text.size());
    require(length > 0 && std::all_of(text.begin(), text.begin() + length, [](char c) {
        return c >= '0' && c <= '9';
    }), "Invalid stock code");
    return std::stoi(text.substr(0, length));
}
inline std::string stock_name(int code) {
    return std::to_string(1'000'000 + code).substr(1);
}
inline std::string date_at(const arrow::Array& array, Row row) {
    const auto day = string_at(array, row).substr(0, 10);
    require(day.size() == 10 && day[4] == '-' && day[7] == '-' && day <= cutoff,
            "Invalid or out-of-scope date");
    return day;
}
inline std::map<std::string, Json> daily_records(const Json& records) {
    std::map<std::string, Json> result;
    for (const auto& record : records) {
        auto day = record.at("date").get<std::string>();
        require(day <= cutoff && result.emplace(day, record).second, "Invalid input calendar");
    }
    return result;
}

struct MarketLabel {
    double raw = missing;
    double mid = missing;
    bool eligible = false;
    bool no_long = true;
};
struct Style {
    int industry = -1;
    // lagged log float-A cap, log 20-day median turnover, volatility, beta
    std::array<double, 4> x{missing, missing, missing, missing};
    std::array<double, 2> momentum{missing, missing};
    bool high = false;
};
struct Stock {
    int code;
    Style style;
    std::array<MarketLabel, 2> labels;
    int pools = 1;
    std::array<MarketLabel, 2> reverse_labels;
    std::array<MarketLabel, 2> strict_buy_labels;
    bool halted = false;
    bool halt_known = true;
};
struct Day {
    std::string date;
    std::vector<Stock> stocks;
    std::vector<float> x;
    std::array<std::vector<double>, 2> residual;
};

template <typename Builder>
std::shared_ptr<arrow::Array> finish(Builder& builder) {
    return check(builder.Finish());
}

inline void publish_table(const fs::path& path, const arrow::Table& table) {
    const fs::path partial(path.string() + ".partial");
    auto stream = check(arrow::io::FileOutputStream::Open(partial.string()));
    const auto storage = parquet::WriterProperties::Builder()
                             .compression(parquet::Compression::ZSTD)->build();
    check(parquet::arrow::WriteTable(table, arrow::default_memory_pool(), stream, 65'536, storage));
    check(stream->Close());
    fs::rename(partial, path);
}

}  // namespace stage1c
