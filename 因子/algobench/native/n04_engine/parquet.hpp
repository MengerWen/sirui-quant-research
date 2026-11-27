#pragma once

#ifdef _MSC_VER
// Older Visual Studio generators do not honor SYSTEM for Arrow headers.
#pragma warning(push, 0)
#endif
#include <arrow/api.h>
#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/writer.h>
#include <json.hpp>
#ifdef _MSC_VER
#pragma warning(pop)
#endif

#include <filesystem>
#include <limits>
#include <map>
#include <span>
#include <stdexcept>
#include <string_view>
#include <variant>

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

struct SignedFile {
    fs::path path;
    std::string hash;
    std::uintmax_t size;
};

// The signature is checked through the same open handle used by the batch reader.
class BatchStream {
public:
    explicit BatchStream(const SignedFile& file);
    const arrow::Schema& type() const { return *reader_->schema(); }
    std::shared_ptr<arrow::RecordBatch> next();
private:
    std::unique_ptr<parquet::arrow::FileReader> file_;
    std::unique_ptr<arrow::RecordBatchReader> reader_;
};

Text column_text(const arrow::Array& column, Row row, Text name);
Row column_integer(const arrow::Array& column, Row row, Text name);
double column_number(const arrow::Array& column, Row row, Text name, double missing = nan);
bool column_flag(const arrow::Array& column, Row row);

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
    TableWriter(const fs::path& path, Text spec, Row batch_rows = 0);
    void append(std::initializer_list<Cell> cells);
    void append(std::span<const Cell> cells);
    void flush();
    void close();
private:
    std::shared_ptr<arrow::Schema> schema_;
    std::shared_ptr<arrow::io::FileOutputStream> stream_;
    std::unique_ptr<parquet::arrow::FileWriter> writer_;
    std::vector<std::unique_ptr<arrow::ArrayBuilder>> builders_;
    Row batch_rows_;
};

void write_market(const fs::path& out, const std::shared_ptr<arrow::Table>& source,
                  const std::vector<std::pair<Row, Row>>& days);
Json verify(const fs::path& directory);
}  // namespace n04
