#include "idle_pool.hpp"
#include "deadline.hpp"
#include "text_page.hpp"
#include "cell_parsing.hpp"

#include <cmath>
#include <errmsg.h>
#include <mysql.h>
#include <poll.h>
#include <sys/socket.h>

// The gateway keeps its account lock and masked login reader private. Compile its
// implementation in this translation unit so both transports use the same policy.
#include "../doris_research_page.cpp"

namespace sirui::doris_stream::detail {
namespace {
using namespace std::chrono;
using Clock = steady_clock;
constexpr auto query_timeout = seconds(doris::query_timeout_seconds);
constexpr unsigned unspecified_scale = 31;
constexpr auto gate_poll = milliseconds(10);

int checked_worker_limit(unsigned workers) {
    if (!workers || workers > max_query_workers)
        throw std::invalid_argument("invalid local Doris stream query worker count");
    return static_cast<int>(workers);
}

void check_cancelled(std::stop_token stop) {
    if (stop.stop_requested()) throw std::runtime_error("Doris stream cancelled");
}

void wait_for_stop_or(std::stop_token stop, duration<double> time) {
    std::condition_variable_any changed;
    std::mutex mutex;
    std::unique_lock lock(mutex);
    changed.wait_for(lock, stop, time, [] { return false; });
    check_cancelled(stop);
}

// Take the same gate and slots as ResearchGateway, using nonblocking flock so a
// worker waiting on another account task can observe stream cancellation.
std::optional<doris::QuerySlot> try_query_slot() {
    auto gate = doris::account_lock(".lock");
    if (!doris::lock(gate, LOCK_SH | LOCK_NB)) return {};
    const auto limit = doris::account_limit();
    for (int index = 0; index < limit; ++index) {
        auto slot = doris::account_lock(".slot-" + std::to_string(index) + ".lock");
        if (doris::lock(slot, LOCK_EX | LOCK_NB))
            return doris::QuerySlot{std::move(gate), std::move(slot)};
    }
    return {};
}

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
    using BindBool = std::remove_pointer_t<decltype(MYSQL_BIND{}.is_null)>;
    BindBool null = false, error = false;
    bool is_unsigned = false;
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
    const Query& query, BinaryPage& page, Clock::time_point begin, Metrics& metrics) {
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
    bool first = true;
    for (;;) {
        const auto status = mysql_stmt_fetch(stmt);
        if (status == MYSQL_NO_DATA) {
            statement.drained = true;
            return;
        }
        statement.check(status == 0, "Doris statement fetch");
        if (first) {
            metrics.first_row_seconds += doris::elapsed(begin);
            first = false;
        }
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

TextField text_field(const MYSQL_FIELD& field) {
    switch (field.type) {
        case MYSQL_TYPE_LONGLONG:
        case MYSQL_TYPE_INT24:
        case MYSQL_TYPE_LONG:
        case MYSQL_TYPE_SHORT:
        case MYSQL_TYPE_TINY: return TextField::integer;
        case MYSQL_TYPE_DOUBLE:
        case MYSQL_TYPE_FLOAT:
        case MYSQL_TYPE_DECIMAL:
        case MYSQL_TYPE_NEWDECIMAL:
        case MYSQL_TYPE_TIMESTAMP:
        case MYSQL_TYPE_DATETIME:
        case MYSQL_TYPE_DATE:
        case MYSQL_TYPE_STRING:
        case MYSQL_TYPE_VAR_STRING:
        case MYSQL_TYPE_VARCHAR:
        case MYSQL_TYPE_ENUM:
        case MYSQL_TYPE_NULL: return TextField::text;
        default: throw std::runtime_error("unsupported Doris text metadata for " + std::string(field.name));
    }
}

class TextCursor {
public:
    TextCursor(MYSQL& connection, const Deadline& deadline, const std::string& sql)
        : mysql_(connection), deadline_(deadline) {
        if (mysql_real_query(&mysql_, sql.data(), sql.size()))
            throw MysqlError("Doris text query", mysql_errno(&mysql_));
        result_ = mysql_use_result(&mysql_);
        if (!result_) throw MysqlError("Doris text metadata", mysql_errno(&mysql_));
    }

    ~TextCursor() {
        if (!drained_) deadline_.interrupt();
        mysql_free_result(result_);
    }

    ReadResult read(const Query& query, const Options& options, Clock::time_point begin, Metrics& metrics) {
        const auto count = mysql_num_fields(result_);
        if (count != query.table.columns.size() || count > max_fields)
            throw std::runtime_error("unexpected Doris result column count");
        const auto* fields = mysql_fetch_fields(result_);
        std::array<TextField, max_fields> types;
        for (unsigned index = 0; index < count; ++index) {
            if (query.table.columns[index] != fields[index].name)
                throw std::runtime_error("unexpected Doris result column order");
            types[index] = text_field(fields[index]);
        }
        TextPage page(query, options, std::span(types.data(), count));
        auto row = mysql_fetch_row(result_);
        if (row) {
            metrics.first_row_seconds += doris::elapsed(begin);
            do {
                if (!page.append(row, mysql_fetch_lengths(result_))) return page.finish(metrics);
            } while ((row = mysql_fetch_row(result_)));
        }
        if (const auto error = mysql_errno(&mysql_)) throw MysqlError("Doris text fetch", error);
        drained_ = true;
        return page.finish(metrics);
    }

private:
    MYSQL& mysql_;
    const Deadline& deadline_;
    MYSQL_RES* result_ = nullptr;
    bool drained_ = false;
};

class Gateway {
public:
    Gateway(const std::filesystem::path& calendar, unsigned workers, DorisTransport transport,
            const std::filesystem::path& prepared_client)
        : calendar_(load_calendar(calendar)), login_(doris::option("SIRUI_DB_LOGIN_PATH", "l2")),
          database_(doris::option("SIRUI_DB_NAME", "l2")), identity_(doris::prepared_environment(login_)),
          host_(login_value(0)), user_(login_value(1)), port_(std::stoul(login_value(2))),
          workers_(checked_worker_limit(workers)), dispatch_(workers_), transport_(transport),
          client_(prepared_client.string()), connections_(workers_, [this] { return window().wait_seconds > 0; }) {
        if (transport_ == DorisTransport::legacy_tsv) return;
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

    OperatingWindow window() const {
        const auto now = floor<microseconds>(system_clock::now() + hours(8));
        const auto guard = trading_window::evaluate(calendar_, now, query_timeout.count());
        const auto cutoff = floor<days>(now) + trading_window::standard_start - query_timeout;
        const auto left = guard.day != trading_window::DayStatus::closed && now <= cutoff
            ? duration<double>(cutoff - now).count() : duration<double>(query_timeout).count();
        return {static_cast<unsigned>(std::min(workers_, doris::account_limit())),
            guard.wait_seconds ? 0.0 : std::min(left, duration<double>(query_timeout).count()), guard.wait_seconds};
    }

    ReadResult read(const Query& query, const Options& options, Metrics& metrics) {
        while (!dispatch_.try_acquire_for(gate_poll)) check_cancelled(options.stop);
        struct ReleaseDispatch {
            decltype(dispatch_)& semaphore;
            ~ReleaseDispatch() { semaphore.release(); }
        } release{dispatch_};
        const auto sql = query.sql();
        auto [slot, end] = admit(options.stop, metrics);
        if (transport_ == DorisTransport::legacy_tsv) return legacy(sql, end, options, metrics);
        const auto start = Clock::now();
        auto connection = connections_.take();
        try {
            if (!mysql_thread_ready()) throw std::runtime_error("Doris mysql_thread_init failed");
            if (!connection.handle) {
                ++metrics.connection_opens;
                connection.handle = connect(end, options.stop);
            }
#ifdef MARIADB_BASE_VERSION
            const int raw_socket = mysql_get_socket(connection.handle.get());
#else
            const int raw_socket = connection.handle->net.fd;
#endif
            doris::Fd socket(fcntl(raw_socket, F_DUPFD_CLOEXEC, 0));
            Deadline deadline(end, options.stop, [&] { ::shutdown(socket.get(), SHUT_RDWR); });
            ReadResult result;
            try {
                check_cancelled(options.stop);
                if (transport_ == DorisTransport::text_fast) {
                    TextCursor cursor(*connection.handle, deadline, sql);
                    result = cursor.read(query, options, start, metrics);
                } else {
                    BinaryPage page(query, options);
                    fetch_rows(*connection.handle, deadline, sql, query, page, start, metrics);
                    result = page.finish(metrics);
                }
            } catch (...) {
                if (deadline.finish()) throw std::runtime_error("Doris page exceeded query time budget");
                throw;
            }
            if (deadline.finish()) throw std::runtime_error("Doris page exceeded query time budget");
            check_cancelled(options.stop);
            const auto wall = doris::elapsed(start);
            metrics.drain_seconds += std::max(0.0, wall - metrics.group_seconds);
            if (metrics.first_row_seconds > 0)
                metrics.after_first_row_seconds += std::max(0.0, wall - metrics.first_row_seconds);
            if (result.state == ReadState::budget) connection.handle.reset();
            return result;
        } catch (const MysqlError& error) {
            connection.handle.reset();
            ++metrics.queries;
            metrics.drain_seconds += doris::elapsed(start);
            check_cancelled(options.stop);
            if (connection_lost(error.code)) return {ReadState::retryable, {}, error.what()};
            throw;
        } catch (...) {
            connection.handle.reset();
            throw;
        }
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

    std::pair<doris::QuerySlot, Clock::time_point> admit(std::stop_token stop, Metrics& metrics) const {
        for (;;) {
            check_cancelled(stop);
            if (const auto delay = window().wait_seconds) {
                const auto start = Clock::now();
                wait_for_stop_or(stop, duration<double>(std::min(60., delay)));
                metrics.trading_window_wait_seconds += doris::elapsed(start);
                continue;
            }
            const auto lock_start = Clock::now();
            auto slot = try_query_slot();
            const auto end = Clock::now() + query_timeout;
            if (slot && !window().wait_seconds) {
                metrics.lock_wait_seconds += doris::elapsed(lock_start);
                return {std::move(*slot), end};
            }
            slot.reset();
            wait_for_stop_or(stop, gate_poll);
            metrics.lock_wait_seconds += doris::elapsed(lock_start);
        }
    }

    Connection connect(Clock::time_point end, std::stop_token stop) const {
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
#ifdef MARIADB_BASE_VERSION
        option(MYSQL_OPT_NONBLOCK, nullptr);
        MYSQL* connected = nullptr;
        int pending = mysql_real_connect_start(&connected, conn.get(), host_.c_str(),
            user_.c_str(), nullptr, database_.c_str(), port_, nullptr, 0);
        while (pending) {
            check_cancelled(stop);
            const auto left = ceil<milliseconds>(end - Clock::now());
            if (left <= milliseconds::zero()) throw std::runtime_error("Doris connection exceeded query time budget");
            pollfd socket{mysql_get_socket(conn.get()), 0, 0};
            if (pending & MYSQL_WAIT_READ) socket.events |= POLLIN;
            if (pending & MYSQL_WAIT_WRITE) socket.events |= POLLOUT;
            if (pending & MYSQL_WAIT_EXCEPT) socket.events |= POLLPRI;
            const auto timeout = Clock::now() + milliseconds(mysql_get_timeout_value_ms(conn.get()));
            while (Clock::now() < end) {
                check_cancelled(stop);
                const auto ready = ::poll(&socket, 1, static_cast<int>(std::min(left, gate_poll).count()));
                if (ready < 0 && errno != EINTR) throw MysqlError("Doris connect poll", CR_CONNECTION_ERROR);
                int events = 0;
                if (socket.revents & (POLLIN | POLLHUP)) events |= MYSQL_WAIT_READ;
                if (socket.revents & POLLOUT) events |= MYSQL_WAIT_WRITE;
                if (socket.revents & POLLPRI) events |= MYSQL_WAIT_EXCEPT;
                if (socket.revents & (POLLERR | POLLNVAL)) events |= pending & ~MYSQL_WAIT_TIMEOUT;
                if (pending & MYSQL_WAIT_TIMEOUT && Clock::now() >= timeout) events |= MYSQL_WAIT_TIMEOUT;
                if (!events) continue;
                pending = mysql_real_connect_cont(&connected, conn.get(), events);
                break;
            }
        }
        if (connected) return conn;
        throw MysqlError("Doris connect", mysql_errno(conn.get()));
#else
        for (;;) {
            check_cancelled(stop);
            if (Clock::now() >= end) throw std::runtime_error("Doris connection exceeded query time budget");
            const auto state = mysql_real_connect_nonblocking(conn.get(), host_.c_str(), user_.c_str(),
                nullptr, database_.c_str(), port_, nullptr, 0);
            if (state == NET_ASYNC_COMPLETE) return conn;
            if (state != NET_ASYNC_NOT_READY) throw MysqlError("Doris connect", mysql_errno(conn.get()));
            std::this_thread::sleep_for(milliseconds(1));
        }
#endif
    }

    ReadResult legacy(const std::string& sql, Clock::time_point end, const Options& options, Metrics& m) const {
        auto payload = std::make_unique_for_overwrite<char[]>(options.max_bytes + 1);
        const auto started = Clock::now();
        auto child = doris::spawn({client_, "--login-path=" + login_, "--database=" + database_,
            "--batch", "--raw", "--quick", "--skip-column-names",
            "--default-character-set=utf8mb4", "-e", sql}, identity_);
        const auto pid = child.pid;
        Deadline deadline(end, options.stop, [pid] { kill(pid, SIGKILL); });
        PageRead observed{};
        const auto spawn_time = doris::elapsed(started);
        const auto status = bounded_page_read(child.output.get(), payload.get(), options.max_bytes,
            options.max_rows, &observed);
        if (status) deadline.interrupt();
        siginfo_t child_status{};
        int waited;
        do { waited = waitid(P_PID, pid, &child_status, WEXITED | WNOWAIT); }
        while (waited < 0 && errno == EINTR);
        const auto expired = deadline.finish();
        const auto exit_code = child.wait();
        ++m.queries;
        m.read_rows += observed.newlines + observed.partial_line;
        m.bytes += observed.bytes;
        m.drain_seconds += doris::elapsed(started);
        if (observed.bytes) m.first_row_seconds += spawn_time + observed.first_seconds;
        m.after_first_row_seconds += observed.last_seconds - observed.first_seconds;
        check_cancelled(options.stop);
        if (expired) throw std::runtime_error("Doris page exceeded query time budget");
        if (status == 2) return {ReadState::budget, {}, {}};
        if (waited < 0 || status || exit_code)
            return {ReadState::retryable, {}, "Doris legacy page failed (mysql exit " + std::to_string(exit_code) + ")"};
        m.max_completed_query_rows = std::max(m.max_completed_query_rows, observed.newlines + observed.partial_line);
        m.max_completed_query_bytes = std::max(m.max_completed_query_bytes, observed.bytes);
        const auto raw = reinterpret_cast<const std::uint8_t*>(payload.get());
        const auto owner = std::shared_ptr<char[]>(std::move(payload));
        return {ReadState::complete, std::shared_ptr<arrow::Buffer>(new arrow::Buffer(raw, observed.bytes),
            [owner](arrow::Buffer* buffer) { delete buffer; }), {}};
    }

    const Json calendar_;
    const std::string login_, database_;
    const std::vector<std::string> identity_;
    const std::string host_, user_;
    const unsigned port_;
    const int workers_;
    std::counting_semaphore<max_query_workers> dispatch_;
    const DorisTransport transport_;
    const std::string client_;
    IdlePool<Connection> connections_;
};
}

Fetch mysql_source(const std::filesystem::path& calendar, unsigned workers, DorisTransport transport,
                   const std::filesystem::path& prepared_client) {
    auto gateway = std::make_shared<Gateway>(calendar, workers, transport, prepared_client);
    return LiveFetch{[gateway](const Query& query, const Options& options, Metrics& metrics) {
        return gateway->read(query, options, metrics);
    }, [gateway] { return gateway->window(); }};
}
}
