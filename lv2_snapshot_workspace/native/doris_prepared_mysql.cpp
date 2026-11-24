#include <mysql.h>

#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#ifdef SIRUI_DORIS_ARROW_IPC
#include <arrow/api.h>
#include <arrow/io/stdio.h>
#include <arrow/ipc/api.h>
#endif

namespace {
constexpr std::size_t max_fields = 10;
constexpr std::size_t max_cell_bytes = 64;
constexpr std::size_t max_sql_bytes = 4096;

void check(bool ok, const char* stage, unsigned code = 0) {
    if (!ok) throw std::runtime_error(std::string(stage) + " " + std::to_string(code));
}

const char* setting(const char* key) {
    const auto* value = std::getenv(key);
    if (!value || !*value) throw std::runtime_error("missing prepared Doris login setting");
    return value;
}

unsigned connection_port() {
    const std::string_view input(setting("SIRUI_DORIS_PREPARED_PORT"));
    unsigned value = 0;
    const auto [end, error] = std::from_chars(input.data(), input.data() + input.size(), value);
    if (error != std::errc{} || end != input.data() + input.size() || value == 0 || value > 65535)
        throw std::runtime_error("invalid prepared Doris port");
    return value;
}

const char* option(const char* argument, std::string_view prefix) {
    const std::string_view value(argument);
    if (!value.starts_with(prefix) || value.size() == prefix.size())
        throw std::runtime_error("invalid prepared Doris option");
    return argument + prefix.size();
}

std::string query(int argc, char** argv) {
    if (argc == 10) {
        check(std::string_view(argv[8]) == "-e", "invalid prepared Doris argument");
        return argv[9];
    }
    std::array<char, max_sql_bytes + 3> input{};
    std::cin.read(input.data(), input.size());
    check(std::cin.eof() && !std::cin.bad(), "invalid prepared Doris input length");
    std::string sql(input.data(), static_cast<std::size_t>(std::cin.gcount()));
    if (!sql.empty() && sql.back() == '\n') sql.pop_back();
    if (!sql.empty() && sql.back() == '\r') sql.pop_back();
    return sql;
}

using Values = std::array<std::array<char, max_cell_bytes>, max_fields>;
using Sizes = std::array<unsigned long, max_fields>;
using Nulls = std::array<bool, max_fields>;

class PageOutput {
public:
    void append(const Values& values, const Sizes& sizes, const Nulls& nulls, unsigned columns) {
        if (buffer_.size() - used_ < max_fields * (max_cell_bytes + 1)) flush();
        for (unsigned c = 0; c < columns; ++c) {
            const auto value = nulls[c] ? std::string_view("\\N")
                                        : std::string_view(values[c].data(), sizes[c]);
            std::memcpy(buffer_.data() + used_, value.data(), value.size());
            used_ += value.size();
            buffer_[used_++] = c + 1 == columns ? '\n' : '\t';
        }
    }

    void flush() {
        if (!used_) return;
        check(std::fwrite(buffer_.data(), 1, used_, stdout) == used_, "doris prepared output");
        used_ = 0;
    }

private:
    std::array<char, 256 * 1024> buffer_;
    std::size_t used_ = 0;
};

#ifdef SIRUI_DORIS_ARROW_IPC
void require_arrow(arrow::Status status) {
    if (!status.ok()) throw std::runtime_error("doris Arrow output failed: " + status.ToString());
}

template<class T>
T arrow_value(arrow::Result<T> result) {
    require_arrow(result.status());
    return std::move(*result);
}

std::int64_t timestamp_ns(const MYSQL_TIME& input) {
    using namespace std::chrono;
    const auto date = year(input.year) / month(input.month) / day(input.day);
    check(date.ok() && input.year >= 1678 && input.year <= 2261 && !input.neg
        && input.hour < 24 && input.minute < 60 && input.second < 60 && input.second_part < 1000000,
        "invalid prepared Doris timestamp");
    return duration_cast<nanoseconds>(sys_days(date).time_since_epoch() + hours(input.hour)
        + minutes(input.minute) + seconds(input.second) + microseconds(input.second_part)).count();
}

class ArrowPageOutput {
public:
    ArrowPageOutput(MYSQL_STMT* stmt, unsigned columns) : columns_(columns) {
        const std::unique_ptr<MYSQL_RES, decltype(&mysql_free_result)> metadata(
            mysql_stmt_result_metadata(stmt), mysql_free_result);
        check(metadata != nullptr, "missing prepared Doris result metadata");
        const auto* fields = mysql_fetch_fields(metadata.get());
        std::vector<std::shared_ptr<arrow::Field>> schema;
        for (unsigned i = 0; i < columns_; ++i) {
            const std::string_view name(fields[i].name, fields[i].name_length);
            auto& bind = bindings_[i];
            auto& cell = cells_[i];
            bind.is_null = &cell.null;
            bind.length = &cell.length;
            std::shared_ptr<arrow::DataType> type;
            if (name == "data_time" || name == "received_time") {
                type = arrow::timestamp(arrow::TimeUnit::NANO);
                bind.buffer_type = MYSQL_TYPE_DATETIME;
                bind.buffer = &cell.time;
                bind.buffer_length = sizeof(cell.time);
            } else if (name == "code" || name == "side" || name == "ord_type") {
                type = arrow::utf8();
                bind.buffer_type = MYSQL_TYPE_STRING;
                bind.buffer = cell.text.data();
                bind.buffer_length = cell.text.size();
            } else if (name == "price") {
                type = arrow::float64();
                bind.buffer_type = MYSQL_TYPE_DOUBLE;
                bind.buffer = &cell.price;
                bind.buffer_length = sizeof(cell.price);
            } else if (name == "channel_no") {
                type = arrow::int32();
                bind.buffer_type = MYSQL_TYPE_LONG;
                bind.buffer = &cell.channel;
                bind.buffer_length = sizeof(cell.channel);
            } else {
                type = arrow::int64();
                bind.buffer_type = MYSQL_TYPE_LONGLONG;
                bind.buffer = &cell.integer;
                bind.buffer_length = sizeof(cell.integer);
            }
            builders_[i] = arrow_value(arrow::MakeBuilder(type));
            schema.push_back(arrow::field(std::string(name), std::move(type)));
        }
        check(mysql_stmt_bind_result(stmt, bindings_.data()) == 0, "doris Arrow statement bind", mysql_stmt_errno(stmt));
        schema_ = arrow::schema(std::move(schema));
        sink_ = std::make_shared<arrow::io::StdoutStream>();
        writer_ = arrow_value(arrow::ipc::MakeStreamWriter(sink_, schema_));
        reserve();
    }

    void append() {
        for (unsigned i = 0; i < columns_; ++i) {
            auto* builder = builders_[i].get();
            const auto& cell = cells_[i];
            if (cell.null) {
                require_arrow(builder->AppendNull());
                continue;
            }
            switch (bindings_[i].buffer_type) {
                case MYSQL_TYPE_DATETIME:
                    static_cast<arrow::TimestampBuilder*>(builder)->UnsafeAppend(timestamp_ns(cell.time));
                    break;
                case MYSQL_TYPE_STRING: {
                    const std::string_view text(cell.text.data(), cell.length);
                    auto* strings = static_cast<arrow::StringBuilder*>(builder);
                    if (text == "\\N") strings->UnsafeAppendNull();
                    else strings->UnsafeAppend(text);
                    break;
                }
                case MYSQL_TYPE_DOUBLE:
                    static_cast<arrow::DoubleBuilder*>(builder)->UnsafeAppend(cell.price);
                    break;
                case MYSQL_TYPE_LONG:
                    static_cast<arrow::Int32Builder*>(builder)->UnsafeAppend(cell.channel);
                    break;
                default:
                    static_cast<arrow::Int64Builder*>(builder)->UnsafeAppend(cell.integer);
                    break;
            }
        }
        if (++rows_ == batch_rows) {
            flush();
            reserve();
        }
    }

    void close() {
        flush();
        require_arrow(writer_->Close());
        require_arrow(sink_->Close());
        check(std::fflush(stdout) == 0, "doris prepared Arrow flush");
    }

private:
    static constexpr std::int64_t batch_rows = 16384;
    struct Cell {
        std::array<char, max_cell_bytes> text{};
        MYSQL_TIME time{};
        std::int64_t integer = 0;
        std::int32_t channel = 0;
        double price = 0.0;
        unsigned long length = 0;
        bool null = false;
    };

    void reserve() {
        for (unsigned i = 0; i < columns_; ++i) {
            require_arrow(builders_[i]->Reserve(batch_rows));
            if (builders_[i]->type()->id() == arrow::Type::STRING)
                require_arrow(static_cast<arrow::StringBuilder*>(builders_[i].get())->ReserveData(batch_rows * max_cell_bytes));
        }
    }

    void flush() {
        if (!rows_) return;
        std::vector<std::shared_ptr<arrow::Array>> columns;
        for (unsigned i = 0; i < columns_; ++i) columns.push_back(arrow_value(builders_[i]->Finish()));
        require_arrow(writer_->WriteRecordBatch(*arrow::RecordBatch::Make(schema_, rows_, std::move(columns))));
        rows_ = 0;
    }

    unsigned columns_;
    std::int64_t rows_ = 0;
    std::array<MYSQL_BIND, max_fields> bindings_{};
    std::array<Cell, max_fields> cells_{};
    std::array<std::unique_ptr<arrow::ArrayBuilder>, max_fields> builders_;
    std::shared_ptr<arrow::Schema> schema_;
    std::shared_ptr<arrow::io::StdoutStream> sink_;
    std::shared_ptr<arrow::ipc::RecordBatchWriter> writer_;
};

void stream_arrow(MYSQL_STMT* stmt, unsigned columns, std::string_view limit_env) {
    unsigned limit = 0;
    const auto [end, error] = std::from_chars(limit_env.data(), limit_env.data() + limit_env.size(), limit);
    check(error == std::errc{} && end == limit_env.data() + limit_env.size() && limit <= 1000000 && limit > 0,
        "invalid prepared Doris Arrow row budget");
    ArrowPageOutput output(stmt, columns);
    unsigned rows = 0;
    int result = 0;
    while ((result = mysql_stmt_fetch(stmt)) == 0) {
        output.append();
        if (++rows > limit) break;
    }
    check(rows > limit || result == MYSQL_NO_DATA, "doris Arrow statement fetch", mysql_stmt_errno(stmt));
    output.close();
}
#endif

void stream(MYSQL* connection, std::string_view sql) {
    const std::unique_ptr<MYSQL_STMT, decltype(&mysql_stmt_close)> statement(mysql_stmt_init(connection),
                                                                          mysql_stmt_close);
    auto* stmt = statement.get();
    check(stmt != nullptr, "doris statement creation", mysql_errno(connection));
    const auto prepared = mysql_stmt_prepare(stmt, sql.data(), sql.size());
    check(prepared == 0, "doris statement prepare", mysql_stmt_errno(stmt));
    const auto executed = mysql_stmt_execute(stmt);
    check(executed == 0, "doris statement execute", mysql_stmt_errno(stmt));
    const auto columns = mysql_stmt_field_count(stmt);
    check(columns >= 4 && columns <= max_fields, "unexpected prepared Doris column count");
    if (const auto* arrow_limit = std::getenv("SIRUI_DORIS_PREPARED_ARROW_ROWS")) {
#ifdef SIRUI_DORIS_ARROW_IPC
        stream_arrow(stmt, columns, arrow_limit);
        return;
#else
        static_cast<void>(arrow_limit);
        throw std::runtime_error("prepared Doris binary has no Arrow output");
#endif
    }

    std::array<MYSQL_BIND, max_fields> bindings{};
    Values values{};
    Sizes sizes{};
    Nulls nulls{};
    for (unsigned c = 0; c < columns; ++c) {
        bindings[c].buffer_type = MYSQL_TYPE_STRING;
        bindings[c].buffer = values[c].data();
        bindings[c].buffer_length = values[c].size();
        bindings[c].length = &sizes[c];
        bindings[c].is_null = &nulls[c];
    }
    const auto bound = mysql_stmt_bind_result(stmt, bindings.data());
    check(bound == 0, "doris statement bind", mysql_stmt_errno(stmt));

    PageOutput output;
    int result = 0;
    while ((result = mysql_stmt_fetch(stmt)) == 0) output.append(values, sizes, nulls, columns);
    check(result == MYSQL_NO_DATA, "doris statement fetch", mysql_stmt_errno(stmt));
    output.flush();
    check(std::fflush(stdout) == 0, "doris prepared flush");
}
}  // namespace

int main(int argc, char** argv) {
    try {
        constexpr std::array switches{
            std::string_view("--batch"), std::string_view("--raw"), std::string_view("--quick"),
            std::string_view("--skip-column-names"), std::string_view("--default-character-set=utf8mb4")};
        check(argc == 8 || argc == 10, "invalid prepared Doris argument count");
        const auto* login = option(argv[1], "--login-path=");
        const auto* database = option(argv[2], "--database=");
        for (std::size_t i = 0; i < switches.size(); ++i)
            check(argv[3 + i] == switches[i], "invalid prepared Doris argument");
        const auto sql = query(argc, argv);
        check(sql.starts_with("SELECT ") && sql.size() <= max_sql_bytes && sql.find('\0') == sql.npos
              && sql.find(';') == sql.size() - 1,
              "invalid prepared Doris SELECT");

        const std::unique_ptr<MYSQL, decltype(&mysql_close)> connection(mysql_init(nullptr), mysql_close);
        auto* conn = connection.get();
        check(conn != nullptr, "doris connection creation");
        constexpr unsigned timeout = 120;
        check(mysql_options(conn, MYSQL_READ_DEFAULT_GROUP, login) == 0, "doris defaults");
        check(mysql_options(conn, MYSQL_SET_CHARSET_NAME, "utf8mb4") == 0, "doris charset");
        check(mysql_options(conn, MYSQL_OPT_CONNECT_TIMEOUT, &timeout) == 0, "doris connect timeout");
        check(mysql_options(conn, MYSQL_OPT_READ_TIMEOUT, &timeout) == 0, "doris read timeout");
        const auto* ready = mysql_real_connect(conn, setting("SIRUI_DORIS_PREPARED_HOST"),
                                              setting("SIRUI_DORIS_PREPARED_USER"), nullptr, database,
                                              connection_port(), nullptr, 0);
        check(ready != nullptr, "doris prepared connect", mysql_errno(conn));
        stream(conn, sql);
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
