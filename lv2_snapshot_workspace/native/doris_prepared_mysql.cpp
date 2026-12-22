#include <mysql.h>

#include <array>
#include <charconv>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <type_traits>

namespace {
constexpr std::size_t max_fields = 64;
constexpr std::size_t max_cell_bytes = 64;
constexpr std::size_t max_sql_bytes = 16384;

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
using Nulls = std::array<std::remove_pointer_t<decltype(MYSQL_BIND::is_null)>, max_fields>;

class PageOutput {
public:
    void append(const Values& values, const Sizes& sizes, const Nulls& nulls, unsigned columns) {
        if (buffer_.size() - used_ < columns * (max_cell_bytes + 1)) flush();
        for (unsigned c = 0; c < columns; ++c) {
            if (!nulls[c] && sizes[c] > max_cell_bytes)
                throw std::runtime_error("truncated prepared Doris cell");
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
