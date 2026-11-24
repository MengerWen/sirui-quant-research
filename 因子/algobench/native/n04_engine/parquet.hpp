#pragma once

#include <arrow/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/writer.h>

#include <filesystem>
#include <limits>
#include <map>
#include <stdexcept>
#include <string_view>
#include <variant>

#include <json.hpp>

namespace n04 {
namespace fs = std::filesystem;
using Json = nlohmann::json;
using Text = std::string_view;
using Row = std::int64_t;
constexpr double nan = std::numeric_limits<double>::quiet_NaN();

inline void require(bool condition, Text message) {
    if (!condition) throw std::invalid_argument(std::string(message));
}

inline void checked(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

template <class T>
T checked(arrow::Result<T> result) {
    checked(result.status());
    return std::move(result).ValueUnsafe();
}

std::string sha256(const fs::path& path);
inline std::string path_text(const fs::path& path) {
    const auto utf8 = path.u8string();
    return {utf8.begin(), utf8.end()};
}
std::shared_ptr<arrow::Buffer> signed_payload(const fs::path& path, Text hash, std::uintmax_t size);
std::unique_ptr<parquet::arrow::FileReader> open_table(const fs::path& path);
std::unique_ptr<parquet::arrow::FileReader> open_table(const std::shared_ptr<arrow::Buffer>& data);

class Rows {
public:
    explicit Rows(const std::shared_ptr<arrow::Table>& table);
    bool present(Text name, Row row) const;
    Text text(Text name, Row row) const;
    Row integer(Text name, Row row) const;
    double number(Text name, Row row, double missing = nan) const;
    bool flag(Text name, Row row) const;
    std::pair<Text, Text> day(Row row) const { return {text("account", row), text("date", row)}; }
    std::pair<Text, Row> order(Row row) const { return {text("account", row), integer("order_id", row)}; }
    const Row size;
private:
    const arrow::Array& array(Text name) const;
    std::map<std::string, std::shared_ptr<arrow::Array>, std::less<>> columns;
};

using Cell = std::variant<std::monostate, Row, double, bool, Text>;

std::shared_ptr<arrow::Schema> schema(Text spec);

class TableWriter {
public:
    TableWriter(const fs::path& path, Text spec);
    void append(std::initializer_list<Cell> cells);
    void flush();
    void close();
private:
    std::shared_ptr<arrow::Schema> schema_;
    std::shared_ptr<arrow::io::FileOutputStream> stream_;
    std::unique_ptr<parquet::arrow::FileWriter> writer_;
    std::vector<std::unique_ptr<arrow::ArrayBuilder>> builders_;
};

void write_market(const fs::path& out, const std::shared_ptr<arrow::Table>& source,
                  const std::vector<std::pair<Row, Row>>& days);
Json verify(const fs::path& directory);
}  // namespace n04
