#include "idle_pool.hpp"
#include "internal.hpp"

#include <cmath>
#include <errmsg.h>
#include <mysql.h>
#include <sys/socket.h>

// The gateway keeps its account lock and masked login reader private. Compile its
// implementation in this translation unit so both transports use the same policy.
#include "../doris_research_page.cpp"

namespace sirui::doris_stream::detail {
namespace {
using namespace std::chrono;
using Clock = steady_clock;
constexpr auto query_timeout = seconds(doris::query_timeout_seconds);
constexpr std::size_t max_fields = 10, max_cell_bytes = 64;
constexpr unsigned unspecified_scale = 31;

std::size_t digits(std::uint64_t value) {
    constexpr std::array<std::uint64_t, 19> powers{
        10, 100, 1'000, 10'000, 100'000, 1'000'000, 10'000'000, 100'000'000, 1'000'000'000,
        10'000'000'000ULL, 100'000'000'000ULL, 1'000'000'000'000ULL, 10'000'000'000'000ULL,
        100'000'000'000'000ULL, 1'000'000'000'000'000ULL, 10'000'000'000'000'000ULL,
        100'000'000'000'000'000ULL, 1'000'000'000'000'000'000ULL, 10'000'000'000'000'000'000ULL};
    if (value < 100) return 1 + (value >= 10);
    return 1 + static_cast<std::size_t>(std::upper_bound(powers.begin(), powers.end(), value) - powers.begin());
}

class MysqlError : public std::runtime_error {
public:
    MysqlError(const char* stage, unsigned failure)
        : std::runtime_error(std::string(stage) + " (" + std::to_string(failure) + ")"), code(failure) {}

    unsigned code;
};

bool connection_lost(unsigned code) {
    return code == CR_SERVER_LOST || code == CR_SERVER_GONE_ERROR || code == CR_CONN_HOST_ERROR ||
        code == CR_CONNECTION_ERROR || code == CR_SERVER_LOST_EXTENDED;
}

bool mysql_thread_ready() {
    struct ThreadState {
        bool initialized = !mysql_thread_init();
        ~ThreadState() { if (initialized) mysql_thread_end(); }
    };
    thread_local ThreadState state;
    return state.initialized;
}

struct MysqlClose {
    void operator()(MYSQL* connection) const {
        mysql_thread_ready();
        mysql_close(connection);
    }
};
using Connection = std::unique_ptr<MYSQL, MysqlClose>;

class Deadline {
public:
    Deadline(MYSQL& conn, Clock::time_point end)
        : socket_(fcntl(conn.net.fd, F_DUPFD_CLOEXEC, 0)), end_(end), watchdog_([this] {
            std::unique_lock lock(mutex_);
            if (!done_.wait_until(lock, end_, [this] { return finished_; })) {
                expired_ = true;
                interrupt();
            }
        }) {}

    ~Deadline() { finish(); }

    void interrupt() const { ::shutdown(socket_.get(), SHUT_RDWR); }

    bool finish() {
        if (watchdog_.joinable()) {
            {
                std::lock_guard lock(mutex_);
                if (Clock::now() >= end_ && !expired_) {
                    expired_ = true;
                    interrupt();
                }
                finished_ = true;
            }
            done_.notify_one();
            watchdog_.join();
        }
        return expired_;
    }

private:
    doris::Fd socket_;
    const Clock::time_point end_;
    std::mutex mutex_;
    std::condition_variable done_;
    bool finished_ = false, expired_ = false;
    std::jthread watchdog_;
};

class Statement {
public:
    Statement(MYSQL& connection, const Deadline& deadline)
        : handle(mysql_stmt_init(&connection)), deadline_(deadline) {
        if (!handle) throw MysqlError("Doris statement creation", mysql_errno(&connection));
    }

    ~Statement() {
        // Closing an unread statement can drain its result. On a budget breach
        // or failed attempt, stop the socket before asking libmysqlclient to close it.
        if (!drained) deadline_.interrupt();
        mysql_stmt_close(handle);
    }

    void check(bool ok, const char* stage) const {
        if (!ok) throw MysqlError(stage, mysql_stmt_errno(handle));
    }

    MYSQL_STMT* const handle;
    bool drained = false;

private:
    const Deadline& deadline_;
};

struct BoundCell {
    void bind(MYSQL_BIND& binding, const MYSQL_FIELD& field) {
        type = field.type;
        binding.is_null = &null;
        binding.length = &length;
        binding.error = &error;
        is_unsigned = (field.flags & UNSIGNED_FLAG) != 0;
        decimals = field.decimals;
        if (field.flags & ZEROFILL_FLAG) zero_width = field.length;
        binding.is_unsigned = is_unsigned;
        binding.buffer_type = type;
        switch (type) {
            case MYSQL_TYPE_LONGLONG:
                binding.buffer = is_unsigned ? static_cast<void*>(&u64) : static_cast<void*>(&i64);
                break;
            case MYSQL_TYPE_INT24:
                type = binding.buffer_type = MYSQL_TYPE_LONG;
                [[fallthrough]];
            case MYSQL_TYPE_LONG:
                binding.buffer = is_unsigned ? static_cast<void*>(&u32) : static_cast<void*>(&i32);
                break;
            case MYSQL_TYPE_SHORT:
                binding.buffer = is_unsigned ? static_cast<void*>(&u16) : static_cast<void*>(&i16);
                break;
            case MYSQL_TYPE_TINY:
                binding.buffer = is_unsigned ? static_cast<void*>(&u8) : static_cast<void*>(&i8);
                break;
            case MYSQL_TYPE_DOUBLE:
                binding.buffer = &f64;
                break;
            case MYSQL_TYPE_FLOAT:
                binding.buffer = &f32;
                break;
            case MYSQL_TYPE_TIMESTAMP:
            case MYSQL_TYPE_DATETIME:
            case MYSQL_TYPE_DATE:
                binding.buffer = &time;
                break;
            case MYSQL_TYPE_DECIMAL:
            case MYSQL_TYPE_NEWDECIMAL:
            case MYSQL_TYPE_STRING:
            case MYSQL_TYPE_VAR_STRING:
            case MYSQL_TYPE_VARCHAR:
            case MYSQL_TYPE_ENUM:
            case MYSQL_TYPE_NULL:
                type = binding.buffer_type = MYSQL_TYPE_STRING;
                binding.buffer = text.data();
                binding.buffer_length = text.size();
                break;
            default:
                throw std::runtime_error("unsupported Doris result metadata for " + std::string(field.name));
        }
    }

    Cell value(const Statement& statement, unsigned index) {
        if (null) return std::monostate{};
        if (error) throw std::runtime_error("truncated Doris binary result");
        if (type == MYSQL_TYPE_FLOAT || type == MYSQL_TYPE_DOUBLE) {
            // The default Doris price is DECIMAL. For floating-point schemas
            // count the old display width from the same client conversion.
            MYSQL_BIND formatted{};
            formatted.buffer_type = MYSQL_TYPE_STRING;
            formatted.buffer = text.data();
            formatted.buffer_length = max_cell_bytes;
            formatted.length = &display_length;
            formatted.error = &error;
            statement.check(mysql_stmt_fetch_column(statement.handle, &formatted, index, 0) == 0,
                "Doris floating-point conversion");
            if (display_length > max_cell_bytes || error)
                throw std::runtime_error("Doris floating-point display exceeds the cell budget");
            if (type == MYSQL_TYPE_DOUBLE && decimals >= unspecified_scale && std::isfinite(f64))
                return f64;
            // FLOAT and scaled DOUBLE can have fewer significant digits in the
            // legacy representation. Preserve those values in this compatibility case.
            return std::string_view(text.data(), display_length);
        }
        switch (type) {
            case MYSQL_TYPE_LONGLONG: return is_unsigned ? Cell(u64) : Cell(i64);
            case MYSQL_TYPE_LONG: return is_unsigned ? Cell(std::uint64_t(u32)) : Cell(std::int64_t(i32));
            case MYSQL_TYPE_SHORT: return is_unsigned ? Cell(std::uint64_t(u16)) : Cell(std::int64_t(i16));
            case MYSQL_TYPE_TINY: return is_unsigned ? Cell(std::uint64_t(u8)) : Cell(std::int64_t(i8));
            case MYSQL_TYPE_TIMESTAMP:
            case MYSQL_TYPE_DATETIME:
            case MYSQL_TYPE_DATE:
                return DateTime{time.year, time.month, time.day, time.hour, time.minute, time.second,
                    static_cast<unsigned>(time.second_part)};
            default: return text_value();
        }
    }

    std::size_t legacy_bytes(const Cell& cell) const {
        if (null) return 2;  // The legacy client's NULL marker is \\N.
        if (type == MYSQL_TYPE_FLOAT || type == MYSQL_TYPE_DOUBLE) return display_length;
        if (const auto* signed_value = std::get_if<std::int64_t>(&cell)) {
            const auto bits = static_cast<std::uint64_t>(*signed_value);
            const auto width = *signed_value < 0 ? 1 + digits(0 - bits) : digits(bits);
            return std::max(width, zero_width);
        }
        if (const auto* unsigned_value = std::get_if<std::uint64_t>(&cell))
            return std::max(digits(*unsigned_value), zero_width);
        if (type == MYSQL_TYPE_DATE) return 10;
        if (type == MYSQL_TYPE_TIMESTAMP || type == MYSQL_TYPE_DATETIME)
            return decimals ? 20 + std::min(decimals, 6U) : 19;
        return length;
    }

    std::size_t wire_bytes() const {
        if (null) return 0;
        switch (type) {
            case MYSQL_TYPE_LONGLONG:
            case MYSQL_TYPE_DOUBLE: return 8;
            case MYSQL_TYPE_LONG:
            case MYSQL_TYPE_FLOAT: return 4;
            case MYSQL_TYPE_SHORT: return 2;
            case MYSQL_TYPE_TINY: return 1;
            case MYSQL_TYPE_TIMESTAMP:
            case MYSQL_TYPE_DATETIME:
                return 12;  // A peer can send the full temporal packet even for a zero fraction.
            case MYSQL_TYPE_DATE:
                return 5;
            default: return 1 + length;
        }
    }

private:
    std::string_view text_value() const {
        if (length > max_cell_bytes || error) throw std::runtime_error("Doris result exceeds the cell budget");
        return {text.data(), length};
    }

    enum_field_types type = MYSQL_TYPE_NULL;
    bool null = false, error = false, is_unsigned = false;
    unsigned decimals = 0;
    std::size_t zero_width = 0;
    unsigned long length = 0, display_length = 0;
    std::int64_t i64 = 0;
    std::uint64_t u64 = 0;
    std::int32_t i32 = 0;
    std::uint32_t u32 = 0;
    std::int16_t i16 = 0;
    std::uint16_t u16 = 0;
    std::int8_t i8 = 0;
    std::uint8_t u8 = 0;
    double f64 = 0;
    float f32 = 0;
    MYSQL_TIME time{};
    std::array<char, max_cell_bytes + 1> text{};
};

void fetch_rows(MYSQL& connection, const Deadline& deadline, const std::string& sql,
    const Query& query, BinaryPage& page) {
    Statement statement(connection, deadline);
    auto* stmt = statement.handle;
    statement.check(mysql_stmt_prepare(stmt, sql.data(), sql.size()) == 0, "Doris statement prepare");
    statement.check(mysql_stmt_execute(stmt) == 0, "Doris statement execute");
    const std::unique_ptr<MYSQL_RES, decltype(&mysql_free_result)>
        meta(mysql_stmt_result_metadata(stmt), mysql_free_result);
    statement.check(bool(meta), "Doris statement metadata");
    const auto columns = mysql_num_fields(meta.get());
    if (columns != query.table.columns.size() || columns > max_fields)
        throw std::runtime_error("unexpected Doris result column count");
    const auto* fields = mysql_fetch_fields(meta.get());
    std::array<MYSQL_BIND, max_fields> bindings{};
    std::array<BoundCell, max_fields> values;
    for (unsigned c = 0; c < columns; ++c) {
        if (query.table.columns[c] != fields[c].name)
            throw std::runtime_error("unexpected Doris result column order");
        values[c].bind(bindings[c], fields[c]);
    }
    statement.check(mysql_stmt_bind_result(stmt, bindings.data()) == 0, "Doris statement bind");
    std::array<Cell, max_fields> row;
    for (;;) {
        const auto status = mysql_stmt_fetch(stmt);
        if (status == MYSQL_NO_DATA) {
            statement.drained = true;
            return;
        }
        statement.check(status == 0, "Doris statement fetch");
        std::size_t bytes = 5 + (columns + 9) / 8;  // Packet header, row marker, and NULL bitmap.
        std::size_t legacy_bytes = columns;  // One tab or newline per column.
        for (unsigned c = 0; c < columns; ++c) {
            bytes += values[c].wire_bytes();
            row[c] = values[c].value(statement, c);
            legacy_bytes += values[c].legacy_bytes(row[c]);
        }
        if (!page.append(std::span(row.data(), columns), bytes, legacy_bytes)) return;
    }
}

class Gateway {
public:
    Gateway(const std::filesystem::path& calendar, unsigned workers)
        : calendar_(load_calendar(calendar)), login_(doris::option("SIRUI_DB_LOGIN_PATH", "l2")),
          database_(doris::option("SIRUI_DB_NAME", "l2")), identity_(doris::prepared_environment(login_)),
          host_(login_value(0)), user_(login_value(1)), port_(std::stoul(login_value(2))),
          workers_(doris::dispatch_limit(workers)), dispatch_(workers_),
          connections_(workers_, [this] { return wait_seconds() > 0; }) {
        // Ensure libmysqlclient's MYSQL_READ_DEFAULT_GROUP resolves ~/.mylogin.cnf even under env -i PATH=/nonexistent.
        const char* current_home = std::getenv("HOME");
        const char* login_file = std::getenv("MYSQL_TEST_LOGIN_FILE");
        if ((!current_home || !*current_home) && (!login_file || !*login_file)) {
            const auto home = doris::account_home_dir();
            if (!home.empty()) ::setenv("HOME", home.c_str(), 0);
        }
        static const int status = mysql_library_init(0, nullptr, nullptr);
        if (status) throw std::runtime_error("Doris mysql_library_init failed");
    }

    ReadResult read(const Query& query, const Options& options, Metrics& metrics) {
        dispatch_.acquire();
        struct ReleaseDispatch {
            decltype(dispatch_)& semaphore;
            ~ReleaseDispatch() { semaphore.release(); }
        } release{dispatch_};
        BinaryPage page(query, options);
        const auto sql = query.sql();
        auto [slot, end] = admit(metrics);
        const auto start = Clock::now();
        auto connection = connections_.take();
        try {
            if (!mysql_thread_ready()) throw std::runtime_error("Doris mysql_thread_init failed");
            if (!connection.handle) connection.handle = connect(end);
            Deadline deadline(*connection.handle, end);
            try {
                fetch_rows(*connection.handle, deadline, sql, query, page);
            } catch (...) {
                if (deadline.finish()) throw std::runtime_error("Doris page exceeded query time budget");
                throw;
            }
            if (deadline.finish()) throw std::runtime_error("Doris page exceeded query time budget");
            metrics.drain_seconds += duration<double>(Clock::now() - start).count();
        } catch (const MysqlError& error) {
            connection.handle.reset();
            ++metrics.queries;
            metrics.drain_seconds += duration<double>(Clock::now() - start).count();
            if (connection_lost(error.code)) return {ReadState::retryable, {}, error.what()};
            throw;
        } catch (...) {
            connection.handle.reset();
            throw;
        }
        auto result = page.finish(metrics);
        if (result.state == ReadState::budget) connection.handle.reset();
        return result;
    }

private:
    static Json load_calendar(const std::filesystem::path& path) {
        std::ifstream file(path);
        return Json::parse(file).at("years");
    }

    std::string login_value(std::size_t i) const {
        const auto& entry = identity_.at(i);
        return entry.substr(entry.find('=') + 1);
    }

    double wait_seconds() const {
        return trading_window::evaluate(calendar_, floor<microseconds>(system_clock::now() + hours(8)),
            query_timeout.count()).wait_seconds;
    }

    std::pair<doris::QuerySlot, Clock::time_point> admit(Metrics& metrics) const {
        for (;;) {
            const auto start = Clock::now();
            while (const auto delay = wait_seconds())
                std::this_thread::sleep_for(duration<double>(std::min(60., delay)));
            metrics.trading_window_wait_seconds += duration<double>(Clock::now() - start).count();
            const auto lock_start = Clock::now();
            auto slot = doris::acquire();
            metrics.lock_wait_seconds += duration<double>(Clock::now() - lock_start).count();
            const auto end = Clock::now() + query_timeout;
            if (wait_seconds() == 0) return {std::move(slot), end};
        }
    }

    Connection connect(Clock::time_point end) const {
        Connection conn(mysql_init(nullptr));
        if (!conn) throw std::runtime_error("Doris connection creation failed");
        constexpr unsigned timeout = doris::query_timeout_seconds;
        const auto option = [&conn](mysql_option key, const void* value) {
            if (mysql_options(conn.get(), key, value)) throw MysqlError("Doris connection option", mysql_errno(conn.get()));
        };
        option(MYSQL_READ_DEFAULT_GROUP, login_.c_str());
        option(MYSQL_SET_CHARSET_NAME, "utf8mb4");
        option(MYSQL_OPT_CONNECT_TIMEOUT, &timeout);
        option(MYSQL_OPT_READ_TIMEOUT, &timeout);
        option(MYSQL_OPT_WRITE_TIMEOUT, &timeout);
        for (;;) {
            if (Clock::now() >= end) throw std::runtime_error("Doris connection exceeded query time budget");
            const auto state = mysql_real_connect_nonblocking(conn.get(), host_.c_str(), user_.c_str(),
                nullptr, database_.c_str(), port_, nullptr, 0);
            if (state == NET_ASYNC_COMPLETE) return conn;
            if (state != NET_ASYNC_NOT_READY) throw MysqlError("Doris connect", mysql_errno(conn.get()));
            std::this_thread::sleep_for(milliseconds(1));
        }
    }

    const Json calendar_;
    const std::string login_, database_;
    const std::vector<std::string> identity_;
    const std::string host_, user_;
    const unsigned port_;
    const int workers_;
    std::counting_semaphore<doris::max_local_query_workers> dispatch_;
    IdlePool<Connection> connections_;
};
}

Fetch binary_source(const std::filesystem::path& calendar, unsigned workers) {
    auto gateway = std::make_shared<Gateway>(calendar, workers);
    return [gateway](const Query& query, const Options& options, Metrics& metrics) {
        return gateway->read(query, options, metrics);
    };
}
}
