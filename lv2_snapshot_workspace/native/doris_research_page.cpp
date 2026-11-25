#include "doris_research_page.hpp"
#include "trading_window_core.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <cerrno>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <fstream>
#include <mutex>
#include <pwd.h>
#include <signal.h>
#include <sstream>
#include <spawn.h>
#include <stdexcept>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <utility>

extern char** environ;
extern "C" const char* doris_select(const char*, std::size_t, int*) noexcept;

struct PageRead {
    std::uint64_t bytes, newlines;
    double first_seconds, last_seconds;
    int partial_line, system_error;
};
extern "C" int bounded_page_read(std::intptr_t, char*, std::size_t, std::size_t, PageRead*) noexcept;

namespace doris {
namespace {
using namespace std::chrono;

double elapsed(Clock::time_point start) {
    return duration<double>(Clock::now() - start).count();
}

class Fd {
public:
    explicit Fd(int value) : value_(value) {
        if (value_ < 0) throw std::runtime_error("could not open descriptor");
    }
    Fd(Fd&& other) noexcept : value_(std::exchange(other.value_, -1)) {}
    Fd(const Fd&) = delete;
    ~Fd() { if (value_ >= 0) close(value_); }
    int get() const { return value_; }

private:
    int value_;
};

struct Child {
    Fd output;
    pid_t pid;

    int wait() {
        int status = 0;
        pid_t result;
        do { result = waitpid(pid, &status, 0); } while (result < 0 && errno == EINTR);
        pid = -1;
        if (result < 0) throw std::runtime_error("could not wait for child");
        return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
    }

    ~Child() {
        if (pid < 0) return;
        kill(pid, SIGKILL);
        while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {}
    }
};

Child spawn(const std::vector<std::string>& arguments, const std::vector<std::string>& overrides = {}) {
    std::vector<char*> argv;
    for (const auto& argument : arguments) argv.push_back(const_cast<char*>(argument.c_str()));
    argv.push_back(nullptr);
    std::vector<char*> child_environment;
    if (!overrides.empty()) {
        for (auto** entry = environ; *entry; ++entry) {
            const std::string_view assignment(*entry);
            const auto name = assignment.substr(0, assignment.find('=') + 1);
            if (std::none_of(overrides.begin(), overrides.end(),
                             [&](const std::string& value) { return value.starts_with(name); }))
                child_environment.push_back(*entry);
        }
        for (const auto& assignment : overrides) child_environment.push_back(const_cast<char*>(assignment.c_str()));
        child_environment.push_back(nullptr);
    }

    int pipe_fds[2];
    if (pipe2(pipe_fds, O_CLOEXEC) < 0) throw std::runtime_error("could not create child pipe");
    Fd reader(pipe_fds[0]), writer(pipe_fds[1]);
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions) != 0)
        throw std::runtime_error("could not initialize child file actions");
    int error = posix_spawn_file_actions_adddup2(&actions, writer.get(), STDOUT_FILENO);
    if (!error) error = posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, "/dev/null", O_WRONLY, 0);
    if (!error) error = posix_spawn_file_actions_addopen(&actions, STDIN_FILENO, "/dev/null", O_RDONLY, 0);
    pid_t child;
    if (!error) error = posix_spawnp(&child, argv[0], &actions, nullptr, argv.data(),
                                     child_environment.empty() ? environ : child_environment.data());
    posix_spawn_file_actions_destroy(&actions);
    if (error) throw std::runtime_error("could not start " + arguments.front());
    return {std::move(reader), child};
}

std::string account_path(std::string_view suffix) {
    return "/tmp/sirui-doris-sql-" + std::to_string(getuid()) + std::string(suffix);
}

void verify_account_file(int fd) {
    struct stat info {};
    if (fstat(fd, &info) < 0 || info.st_uid != getuid() || !S_ISREG(info.st_mode))
        throw std::runtime_error("SQL admission requires an account-owned regular file");
}

Fd account_lock(std::string_view suffix) {
    Fd fd(open(account_path(suffix).c_str(), O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600));
    verify_account_file(fd.get());
    return fd;
}

bool lock(const Fd& fd, int mode) {
    int result;
    do { result = flock(fd.get(), mode); } while (result < 0 && errno == EINTR);
    if (result == 0) return true;
    if ((mode & LOCK_NB) && errno == EWOULDBLOCK) return false;
    throw std::runtime_error("could not lock the shared SQL account gate");
}

int account_limit() {
    const int handle = open(account_path(".json").c_str(), O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
    if (handle < 0 && errno == ENOENT) return 2;
    Fd fd(handle);
    verify_account_file(fd.get());
    std::string json;
    char buffer[1024];
    for (;;) {
        const auto length = ::read(fd.get(), buffer, sizeof(buffer));
        if (!length) break;
        if (length < 0 || json.size() + length > 16384)
            throw std::runtime_error("could not read SQL account configuration");
        json.append(buffer, length);
    }
    const auto value = Json::parse(json);
    const auto& limit = value.at("limit");
    if (value.at("schema") != "sirui-account-sql-v1" || value.at("uid") != getuid()
            || !limit.is_number_integer() || limit < 1 || limit > 16)
        throw std::runtime_error("invalid SQL account configuration");
    return limit.get<int>();
}

int dispatch_limit(int requested) {
    if (requested < 1 || requested > max_local_query_workers)
        throw std::runtime_error("invalid local Doris query worker count");
    return std::min(requested, account_limit());
}

struct QuerySlot { Fd gate, slot; };

// 同一账户的 Python 和 C++ 客户端共用配置、旧独占 gate 和固定工位文件。
QuerySlot acquire() {
    for (;;) {
        {
            auto gate = account_lock(".lock");
            lock(gate, LOCK_SH);
            const auto limit = account_limit();
            for (int i = 0; i < limit; ++i) {
                auto slot = account_lock(".slot-" + std::to_string(i) + ".lock");
                if (lock(slot, LOCK_EX | LOCK_NB))
                    return {std::move(gate), std::move(slot)};
            }
        }
        std::this_thread::sleep_for(milliseconds(10));
    }
}

std::string option(const char* variable, const char* default_value) {
    const auto* setting = std::getenv(variable);
    std::string value(setting ? setting : default_value);
    if (value.empty() || value.find_first_not_of(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") != std::string::npos)
        throw std::runtime_error("invalid MySQL client option");
    return value;
}

std::string_view trimmed(std::string_view value) {
    const auto first = value.find_first_not_of(" \t\r");
    if (first == value.npos) return {};
    const auto last = value.find_last_not_of(" \t\r");
    return value.substr(first, last - first + 1);
}

bool is_executable_file(const std::string& path) {
    struct stat info {};
    return !path.empty() && stat(path.c_str(), &info) == 0 && S_ISREG(info.st_mode) && access(path.c_str(), X_OK) == 0;
}

std::string resolve_tool(const char* env_override, std::string_view name) {
    if (env_override) {
        if (const char* configured = std::getenv(env_override); configured && *configured)
            return std::string(configured);
    }
    if (const char* path_env = std::getenv("PATH"); path_env && *path_env) {
        std::string_view remaining(path_env);
        while (!remaining.empty()) {
            const auto colon = remaining.find(':');
            const auto dir = colon == remaining.npos ? remaining : remaining.substr(0, colon);
            if (!dir.empty()) {
                std::string candidate(dir);
                if (candidate.back() != '/') candidate.push_back('/');
                candidate.append(name);
                if (is_executable_file(candidate)) return candidate;
            }
            if (colon == remaining.npos) break;
            remaining.remove_prefix(colon + 1);
        }
    }
    for (const std::string_view prefix : {"/usr/bin/", "/usr/local/bin/"}) {
        std::string candidate(prefix);
        candidate.append(name);
        if (is_executable_file(candidate)) return candidate;
    }
    return std::string(name);
}

std::string account_home_dir() {
    if (const char* home = std::getenv("HOME"); home && *home) return std::string(home);
    std::vector<char> buffer(4096);
    passwd entry{};
    passwd* result = nullptr;
    for (;;) {
        const int rc = getpwuid_r(getuid(), &entry, buffer.data(), buffer.size(), &result);
        if (rc == 0) {
            return (result && result->pw_dir && *result->pw_dir) ? std::string(result->pw_dir) : std::string{};
        }
        if (rc != ERANGE || buffer.size() >= 65536) return {};
        buffer.resize(buffer.size() * 2);
    }
}

std::string capture_with_env(const std::vector<std::string>& arguments, const std::vector<std::string>& overrides) {
    auto child = spawn(arguments, overrides);
    std::string result;
    char chunk[1024];
    for (;;) {
        const auto count = ::read(child.output.get(), chunk, sizeof(chunk));
        if (count < 0 && errno == EINTR) continue;
        if (count < 0 || result.size() + count > 8192)
            throw std::runtime_error("could not capture subprocess output");
        if (!count) break;
        result.append(chunk, count);
    }
    if (child.wait() != 0) throw std::runtime_error(arguments.front() + " failed");
    return result;
}

std::vector<std::string> prepared_environment(const std::string& login) {
    constexpr std::array keys{std::string_view("host"), std::string_view("user"), std::string_view("port")};
    constexpr std::array variables{"SIRUI_DORIS_PREPARED_HOST=", "SIRUI_DORIS_PREPARED_USER=",
                                   "SIRUI_DORIS_PREPARED_PORT="};
    std::array<std::string, keys.size()> values;
    std::vector<std::string> editor_overrides;
    const char* current_home = std::getenv("HOME");
    const char* login_file = std::getenv("MYSQL_TEST_LOGIN_FILE");
    std::string resolved_home;
    if ((!current_home || !*current_home) && (!login_file || !*login_file)) {
        resolved_home = account_home_dir();
        if (!resolved_home.empty()) editor_overrides.push_back("HOME=" + resolved_home);
    }
    // mysql_config_editor masks the password. libmysqlclient reads it from the named login group.
    const auto editor = resolve_tool("SIRUI_MYSQL_CONFIG_EDITOR", "mysql_config_editor");
    std::istringstream profile(capture_with_env({editor, "print", "--login-path=" + login}, editor_overrides));
    std::string line;
    while (std::getline(profile, line)) {
        const std::string_view entry(line);
        const auto equals = entry.find('=');
        if (equals == entry.npos) continue;
        const auto key = trimmed(entry.substr(0, equals));
        const auto found = std::find(keys.begin(), keys.end(), key);
        if (found == keys.end()) continue;
        auto value = trimmed(entry.substr(equals + 1));
        if (value.size() >= 2 && (value.front() == '"' || value.front() == '\'') && value.back() == value.front())
            value = value.substr(1, value.size() - 2);
        if (value.empty() || value.find_first_of("\\\"'\r\n") != value.npos)
            throw std::runtime_error("invalid masked MySQL login setting");
        values[found - keys.begin()] = value;
    }
    if (values[0].empty() || values[1].empty() || values[2].empty())
        throw std::runtime_error("prepared Doris transport requires a host, user and port in the login path");
    const auto& port_text = values[2];
    unsigned port = 0;
    const auto [end, error] = std::from_chars(port_text.data(), port_text.data() + port_text.size(), port);
    if (error != std::errc{} || end != port_text.data() + port_text.size() || port == 0 || port > 65535)
        throw std::runtime_error("invalid port in the MySQL login path");
    std::vector<std::string> environment;
    for (std::size_t i = 0; i < keys.size(); ++i) environment.push_back(variables[i] + values[i]);
    if (!resolved_home.empty()) environment.push_back("HOME=" + resolved_home);
    return environment;
}
}  // namespace

std::string capture(const std::vector<std::string>& arguments) {
    return capture_with_env(arguments, {});
}

ResearchGateway::ResearchGateway(const std::string& calendar_path, int query_workers, const std::string& prepared_mysql)
    : login_(option("SIRUI_DB_LOGIN_PATH", "l2")), database_(option("SIRUI_DB_NAME", "l2")),
      mysql_client_(prepared_mysql.empty() ? resolve_tool("SIRUI_MYSQL_CLIENT", "mysql") : prepared_mysql),
      mysql_environment_(prepared_mysql.empty() ? std::vector<std::string>{} : prepared_environment(login_)),
      query_workers_(dispatch_limit(query_workers)), dispatch_(query_workers_) {
    if (prepared_mysql.empty()) {
        const char* current_home = std::getenv("HOME");
        const char* login_file = std::getenv("MYSQL_TEST_LOGIN_FILE");
        if ((!current_home || !*current_home) && (!login_file || !*login_file)) {
            const auto home = account_home_dir();
            if (!home.empty()) mysql_environment_.push_back("HOME=" + home);
        }
    }
    std::ifstream file(calendar_path);
    calendar_ = Json::parse(file).at("years");
}

Page ResearchGateway::read(const Json& spec, QueryMetrics& metrics) const {
    using namespace std::chrono;
    const auto input = spec.dump();
    int render_status = 0;
    const auto rendered = doris_select(input.data(), input.size(), &render_status);
    if (render_status || !rendered) throw std::runtime_error("Doris rejected the research SQL specification");
    const std::string sql(rendered);

    const auto dispatch_start = Clock::now();
    dispatch_.acquire();
    struct ReleaseDispatch {
        std::counting_semaphore<max_local_query_workers>& semaphore;
        ~ReleaseDispatch() { semaphore.release(); }
    } dispatch{dispatch_};
    metrics.dispatch_wait_seconds += elapsed(dispatch_start);
    const auto slot_start = Clock::now();
    const auto slot = acquire();
    metrics.sql_lock_wait_seconds += elapsed(slot_start);
    const auto window_start = Clock::now();
    while (const auto delay = trading_window::evaluate(calendar_, floor<seconds>(system_clock::now() + hours(8)),
            query_timeout_seconds).wait_seconds)
        std::this_thread::sleep_for(seconds(static_cast<int>(std::min(60., delay))));
    metrics.trading_window_wait_seconds += elapsed(window_start);

    // 一条 SELECT 仍只占一个共享工位，直至 mysql 已退出。
    auto payload = std::make_unique_for_overwrite<char[]>(max_bytes + 1);
    const auto started = Clock::now();
    auto child = spawn({mysql_client_, "--login-path=" + login_, "--database=" + database_,
                        "--batch", "--raw", "--quick", "--skip-column-names",
                        "--default-character-set=utf8mb4", "-e", sql}, mysql_environment_);
    std::mutex mutex;
    std::condition_variable condition;
    bool finished = false, timed_out = false;
    const pid_t pid = child.pid;
    std::thread watchdog([&] {
        std::unique_lock lock(mutex);
        if (!condition.wait_until(lock, started + seconds(query_timeout_seconds), [&] { return finished; })) {
            timed_out = true;
            kill(pid, SIGKILL);
        }
    });
    PageRead observed{};
    const auto spawn_seconds = elapsed(started);
    const auto status = bounded_page_read(child.output.get(), payload.get(), max_bytes, max_rows, &observed);
    if (status) kill(pid, SIGKILL);
    siginfo_t child_status{};
    int waited;
    do { waited = waitid(P_PID, pid, &child_status, WEXITED | WNOWAIT); }
    while (waited < 0 && errno == EINTR);
    {
        const std::lock_guard lock(mutex);
        finished = true;
    }
    condition.notify_one();
    watchdog.join();
    const int exit_code = child.wait();
    ++metrics.query_count;
    metrics.read_rows += observed.newlines + observed.partial_line;
    metrics.bytes_read += observed.bytes;
    metrics.drain_seconds += elapsed(started);
    if (observed.bytes) metrics.sql_first_byte_seconds += spawn_seconds + observed.first_seconds;
    metrics.transfer_after_first_byte_seconds += observed.last_seconds - observed.first_seconds;
    if (timed_out) throw std::runtime_error("Doris page exceeded query time budget");
    if (status == 2) return {{}, 0, true};
    if (waited < 0 || status || exit_code)
        throw std::runtime_error("Doris page failed (mysql exit " + std::to_string(exit_code) + ")");
    metrics.max_completed_query_rows = std::max(metrics.max_completed_query_rows,
                                                observed.newlines + observed.partial_line);
    metrics.max_completed_query_bytes = std::max(metrics.max_completed_query_bytes, observed.bytes);
    return {std::move(payload), observed.bytes, false};
}
}  // namespace doris
