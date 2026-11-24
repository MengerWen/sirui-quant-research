#include "contract.hpp"
#include "build_data.hpp"

#include <algorithm>
#include <charconv>
#include <cctype>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <limits>
#include <random>
#include <regex>
#include <sstream>
#include <system_error>

#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <share.h>
#include <sys/locking.h>
#include <sys/stat.h>
extern "C" int sirui_jsonl_append(const wchar_t*, const char*, std::size_t) noexcept;
#else
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
extern "C" int sirui_jsonl_append(const char*, const char*, std::size_t) noexcept;
#endif

namespace guard {
namespace {
template<class Integer>
Integer integer(std::string_view value, const char* error) {
    Integer parsed{};
    const auto result = std::from_chars(value.data(), value.data() + value.size(), parsed);
    if (result.ec != std::errc{} || result.ptr != value.data() + value.size()) throw UsageError(error);
    return parsed;
}

bool action_name(const std::string& value) {
    return value == "freeze" || value == "thaw";
}

fs::path parent(const fs::path& path) {
    return path.has_parent_path() ? path.parent_path() : fs::path(".");
}

fs::path from_environment(const char* key, const fs::path& fallback) {
    const auto value = environment(key);
    return value.empty() ? fallback : expand_home(path_arg(value));
}
}  // namespace

std::string Cursor::next() {
    if (done()) throw UsageError("missing argument");
    return args[index++];
}

std::string Cursor::value(const std::string& option) {
    if (done() || args[index].starts_with("--")) throw UsageError(option + " requires a value");
    return next();
}

Args Cursor::command() {
    if (!done() && args[index] == "--") ++index;
    if (done()) throw UsageError("a command is required after --");
    return Args(args.begin() + index, args.end());
}

void valid_name(const std::string& text) {
    static const std::regex pattern("[A-Za-z0-9_.-]{1,64}");
    if (!std::regex_match(text, pattern)) throw UsageError("name must match [A-Za-z0-9_.-]{1,64}");
}

void valid_unit(const std::string& text) {
    static const std::regex pattern("guard-[A-Za-z0-9_.-]{1,100}\\.scope");
    if (!std::regex_match(text, pattern)) throw UsageError("target must be a guard-*.scope unit");
}

double number(const std::string& text, bool allow_zero) {
    std::size_t length{};
    double value{};
    try { value = std::stod(text, &length); }
    catch (const std::exception&) { throw UsageError("invalid number: " + text); }
    if (length != text.size() || !std::isfinite(value) || value < 0 || (!allow_zero && value == 0))
        throw UsageError("invalid duration or threshold: " + text);
    return value;
}

std::uint64_t memory_size(std::string text) {
    static const std::regex pattern("([1-9][0-9]*)([KMGT]?)", std::regex::icase);
    text = trim(std::move(text));
    std::smatch match;
    constexpr auto invalid = "memory size must be a positive integer with K/M/G/T suffix";
    if (!std::regex_match(text, match, pattern)) throw UsageError(invalid);
    const auto unit = match[2].str();
    const auto exponent = unit.empty() ? 0 : 1 + std::string_view("KMGT").find(
        static_cast<char>(std::toupper(static_cast<unsigned char>(unit.front()))));
    const auto scalar = integer<std::uint64_t>(match[1].str(), invalid);
    const auto multiplier = std::uint64_t{1} << (10 * exponent);
    if (scalar > std::numeric_limits<std::uint64_t>::max() / multiplier) throw UsageError(invalid);
    return scalar * multiplier;
}

Options parse_options(Cursor input) {
    Options o;
    while (!input.done()) {
        const auto& token = input.args[input.index];
        if (token == "--" || !token.starts_with("-")) break;
        auto key = input.next();
        const auto separator = key.find('=');
        std::optional<std::string> attached;
        if (separator != std::string::npos) {
            attached = key.substr(separator + 1);
            key.resize(separator);
        }
        auto value = [&] {
            if (!attached) return input.value(key);
            auto result = std::move(*attached);
            attached.reset();
            return result;
        };
        if (key == "--name") o.name = value();
        else if (key == "--memory-max") o.memory = value();
        else if (key == "--memory-high") o.high = value();
        else if (key == "--memory-swap-max") o.swap = value();
        else if (key == "--cpu-quota") o.quota = value();
        else if (key == "--manifest-out") o.manifest = path_arg(value());
        else if (key == "--log") o.log = path_arg(value());
        else if (key == "--lock-name") o.lock = value();
        else if (key == "--poll-interval") o.poll = number(value());
        else if (key == "--allow-fallback") o.fallback = true;
        else if (key == "--fallback-kill-gib") o.fallback_gib = number(value());
        else if (key == "--dry-run") o.dry_run = true;
        else if (key == "--helper-binary") o.helper = path_arg(value());
        else if (key == "--trading-window") {
            const auto policy = value();
            if (policy != "freeze" && policy != "off") throw UsageError("invalid trading policy");
            o.freeze = policy == "freeze";
        } else if (key == "--trading-test-window") {
            const auto start = parse_moment(value());
            o.test_window = Window{start, parse_moment(input.value(key))};
        } else if (key == "--trading-test-drain-seconds") o.drain = number(value(), true);
        else if (key == "--trading-test-pause-grace-seconds") o.grace = number(value());
        else if (key == "--trading-test-skip-timer") {
            const auto action = value();
            if (!action_name(action)) throw UsageError("skip timer must be freeze or thaw");
            o.skip_timers.push_back(action);
        } else if (key == "--watchdog-timeout") o.watchdog_timeout = number(value());
        else if (key == "--watchdog-check-interval") o.watchdog_interval = number(value());
        else if (key == "--watchdog-path") o.watch_paths.push_back(expand_home(path_arg(value())));
        else if (key == "--watchdog-cpu-progress") o.cpu_progress = true;
        else if (key == "--watchdog-cpu-min-delta-seconds") o.cpu_delta = number(value());
        else throw UsageError("unknown option: " + key);
        if (attached) throw UsageError(key + " takes no value");
    }
    o.command = input.command();
    valid_name(o.name);
    valid_name(o.lock);
    const auto limit = memory_size(o.memory);
    if (limit > 100 * gib) throw UsageError("--memory-max cannot exceed 100 GiB");
    if (o.high && memory_size(*o.high) > limit) throw UsageError("--memory-high cannot exceed --memory-max");
    if (o.swap != "0") throw UsageError("--memory-swap-max must be zero for this project");
    if (o.quota.empty() || o.quota.front() == '0' || o.quota.back() != '%')
        throw UsageError("--cpu-quota must be a positive whole-number percentage");
    const auto quota = integer<unsigned>(std::string_view(o.quota).substr(0, o.quota.size() - 1),
                                         "--cpu-quota must be a positive whole-number percentage");
    if (quota == 0 || quota > 1600) throw UsageError("--cpu-quota must be within 1% to 1600%");
    if (o.manifest.empty() && !o.dry_run) throw UsageError("--manifest-out is required");
    if (o.watchdog_interval > o.watchdog_timeout)
        throw UsageError("--watchdog-check-interval may not exceed --watchdog-timeout");
    if (o.fallback_gib > 100 || o.cpu_delta > 1e9)
        throw UsageError("fallback RSS or watchdog CPU threshold exceeds supported range");
    if (o.test_window && (!o.freeze || o.test_window->second <= o.test_window->first))
        throw UsageError("invalid test freeze/thaw window");
    if (!o.test_window && (o.grace || !o.skip_timers.empty()))
        throw UsageError("trading test timer/grace options require --trading-test-window");
    return o;
}

Action parse_action(std::string verb, Cursor input) {
    Action a;
    a.verb = std::move(verb);
    while (!input.done()) {
        const auto key = input.next();
        auto value = [&] { return input.value(key); };
        if (key == "--unit") a.unit = value();
        else if (key == "--log") a.log = path_arg(value());
        else if (key == "--test-planned-at") a.planned = parse_moment(value());
        else if (key == "--test-planned-thaw-at") a.thaw = parse_moment(value());
        else if (key == "--test-drain-seconds") a.drain = number(value(), true);
        else if (key == "--test-pause-grace-seconds") a.grace = number(value(), true);
        else if (key == "--source" && value() == "guard_backup") a.source = "guard_backup";
        else throw UsageError("unknown action option: " + key);
    }
    valid_unit(a.unit);
    if (a.log.empty()) throw UsageError("--log is required");
    return a;
}

Sentinel parse_sentinel(Cursor input) {
    Sentinel s;
    while (!input.done() && input.args[input.index].starts_with("--") && input.args[input.index] != "--") {
        const auto key = input.next();
        const auto value = input.value(key);
        if (key == "--ready-file") s.ready = path_arg(value);
        else if (key == "--start-file") s.start = path_arg(value);
        else if (key == "--release-file") s.release = path_arg(value);
        else if (key == "--exit-code-file") s.exit_code = path_arg(value);
        else if (key == "--command-timing-file") s.timing = path_arg(value);
        else if (key == "--timeout") s.timeout = number(value, true);
        else if (key == "--start-timeout") s.start_timeout = number(value, true);
        else if (key == "--guard-pid") {
            s.guard_pid = integer<int>(value, "invalid guard PID");
            if (s.guard_pid <= 0) throw UsageError("invalid guard PID");
        } else throw UsageError("unknown sentinel option: " + key);
    }
    if (s.ready.empty() || s.start.empty() || s.release.empty() || s.exit_code.empty())
        throw UsageError("sentinel requires ready, start, release and exit-code files");
    s.command = input.command();
    return s;
}

std::string path_text(const fs::path& path) {
    auto raw = path.u8string();
    return std::string(raw.begin(), raw.end());
}

fs::path path_arg(const std::string& path) {
    return fs::path(std::u8string(path.begin(), path.end()));
}

std::string environment(const char* key) {
#ifdef _WIN32
    const auto name = path_arg(key).wstring();
    const auto size = GetEnvironmentVariableW(name.c_str(), nullptr, 0);
    if (size == 0) return {};
    std::wstring value(size, L'\0');
    value.resize(GetEnvironmentVariableW(name.c_str(), value.data(), size));
    return path_text(fs::path(value));
#else
    const auto* value = std::getenv(key);
    return value ? value : "";
#endif
}

fs::path expand_home(const fs::path& path) {
    const auto text = path_text(path);
    if (text != "~" && !text.starts_with("~/") && !text.starts_with("~\\")) return path;
    const auto home = environment(
#ifdef _WIN32
        "USERPROFILE"
#else
        "HOME"
#endif
    );
    if (home.empty()) return path;
    return text.size() == 1 ? path_arg(home) : path_arg(home) / path_arg(text.substr(2));
}

std::string trim(std::string text) {
    const auto begin = text.find_first_not_of(" \r\n\t");
    if (begin == std::string::npos) return {};
    return text.substr(begin, text.find_last_not_of(" \r\n\t") - begin + 1);
}

std::string read(const fs::path& path) {
    std::ifstream input(path, std::ios::binary);
    if (!input) throw fs::filesystem_error("read", path, std::error_code(errno, std::generic_category()));
    std::ostringstream contents;
    contents << input.rdbuf();
    if (input.bad() || contents.bad()) throw fs::filesystem_error(
        "read", path, std::make_error_code(std::errc::io_error));
    return contents.str();
}

std::optional<std::string> maybe_read(const fs::path& path) {
    try { return read(path); }
    catch (const fs::filesystem_error&) { return std::nullopt; }
}

std::string unique_id() {
    std::random_device random;
    std::string result;
    result.reserve(32);
    for (int i = 0; i < 4; ++i) {
        const auto value = static_cast<std::uint32_t>(random());
        for (int shift = 28; shift >= 0; shift -= 4)
            result += "0123456789abcdef"[(value >> shift) & 15];
    }
    return result;
}

void atomic_write(const fs::path& path, const std::string& text, bool exclusive) {
    fs::create_directories(parent(path));
    const auto temporary = parent(path) / (".atomic-" + unique_id() + ".tmp");
    try {
        std::ofstream output(temporary, std::ios::binary);
        output.exceptions(std::ios::badbit | std::ios::failbit);
        output << text;
        output.close();
#ifdef _WIN32
        if (!MoveFileExW(temporary.c_str(), path.c_str(), exclusive ? 0 : MOVEFILE_REPLACE_EXISTING))
            throw fs::filesystem_error("publish", path, std::error_code(GetLastError(), std::system_category()));
#else
        if (exclusive) {
            std::error_code error;
            fs::create_hard_link(temporary, path, error);
            if (!error) {
                fs::remove(temporary);
            } else if (error == std::errc::operation_not_supported ||
                       error == std::errc::function_not_supported ||
                       error == std::errc::operation_not_permitted) {
                // S3FS does not implement hard links. The shared guard lock and
                // per-run names cover the legacy check-and-rename publication path.
                if (fs::symlink_status(path).type() != fs::file_type::not_found)
                    throw fs::filesystem_error("publish", path, std::make_error_code(std::errc::file_exists));
                fs::rename(temporary, path);
            } else {
                throw fs::filesystem_error("publish", temporary, path, error);
            }
        } else {
            fs::rename(temporary, path);
        }
#endif
    } catch (...) {
        std::error_code error;
        fs::remove(temporary, error);
        throw;
    }
}

void append_json(const fs::path& path, const Json& record) {
    fs::create_directories(parent(path));
    const auto encoded = record.dump() + "\n";
    const auto error = sirui_jsonl_append(path.c_str(), encoded.data(), encoded.size());
    if (error) throw fs::filesystem_error("append JSONL", path, std::error_code(error, std::generic_category()));
}

std::vector<Json> read_journal(const fs::path& path) {
    if (!fs::exists(path)) return {};
    std::istringstream input(read(path));
    std::vector<Json> records;
    for (std::string line; std::getline(input, line);) {
        auto record = Json::parse(line, nullptr, false);
        if (record.is_object()) records.push_back(std::move(record));
    }
    return records;
}

Lock::Lock(const fs::path& path) {
    fs::create_directories(parent(path));
#ifdef _WIN32
    const auto error = _wsopen_s(&fd_, path.c_str(), _O_RDWR | _O_CREAT | _O_BINARY | _O_NOINHERIT,
                                 _SH_DENYNO, _S_IREAD | _S_IWRITE);
    if (error) throw fs::filesystem_error("open guard lock", path, std::error_code(error, std::generic_category()));
    // Windows permits byte-range locks past EOF. Keep the lock byte compatible with msvcrt.
    if (_locking(fd_, _LK_NBLCK, 1) == 0) return;
    _close(fd_);
#else
    do { fd_ = ::open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0600); }
    while (fd_ < 0 && errno == EINTR);
    if (fd_ < 0) throw fs::filesystem_error("open guard lock", path, std::error_code(errno, std::generic_category()));
    int status;
    do { status = flock(fd_, LOCK_EX | LOCK_NB); } while (status < 0 && errno == EINTR);
    if (status == 0) return;
    const auto error = errno;
    close(fd_);
    if (error != EWOULDBLOCK && error != EAGAIN)
        throw fs::filesystem_error("acquire guard lock", path, std::error_code(error, std::generic_category()));
#endif
    throw Busy("guard lock is busy: " + path_text(path));
}

Lock::~Lock() {
#ifdef _WIN32
    _close(fd_);
#else
    close(fd_);
#endif
}

Location locations() {
    auto root = fs::current_path();
    for (auto candidate = root; ; candidate = candidate.parent_path()) {
        if (fs::exists(candidate / "lv2_snapshot_workspace/src/trading_holidays.json")) {
            root = candidate;
            break;
        }
        if (candidate == candidate.root_path()) break;
    }
    root /= ".local-output";
    auto scratch = fs::absolute(from_environment("SIRUI_SCRATCH_ROOT", root / "scratch"));
    auto output = fs::absolute(from_environment("SIRUI_OUTPUT_ROOT", root / "outputs"));
    auto runtime = fs::absolute(from_environment("SIRUI_GUARD_RUNTIME_ROOT", scratch / "guard-tmp"));
    return {scratch, output, runtime};
}

fs::path Location::lock(const std::string& name) const { return scratch / "locks" / (name + ".lock"); }

fs::path Location::journal(const std::string& unit) const {
#ifdef __linux__
    if (environment("SIRUI_GUARD_RUNTIME_ROOT").empty()) {
        const auto xdg = from_environment("XDG_RUNTIME_DIR", fs::path("/run/user") / std::to_string(getuid()));
        return xdg / "sirui-trading-events" / (unit + ".jsonl");
    }
#endif
    return runtime / "trading-events" / (unit + ".jsonl");
}

Args sentinel_command(const fs::path& binary, const Sentinel& s) {
    Args argv{path_text(binary), "sentinel", "--exit-code-file", path_text(s.exit_code),
              "--ready-file", path_text(s.ready), "--start-file", path_text(s.start),
              "--release-file", path_text(s.release), "--command-timing-file", path_text(s.timing),
              "--timeout", "600", "--guard-pid", std::to_string(s.guard_pid), "--"};
    argv.insert(argv.end(), s.command.begin(), s.command.end());
    return argv;
}

Args scope_command(const Options& o, const std::string& unit, const Sentinel& s) {
    Args argv{"systemd-run", "--user", "--scope", "--unit=" + unit, "-p", "CPUQuota=" + o.quota};
    if (o.high) argv.insert(argv.end(), {"-p", "MemoryHigh=" + *o.high});
    argv.insert(argv.end(), {"-p", "MemoryMax=" + o.memory, "-p", "MemorySwapMax=" + o.swap,
                             "-p", "OOMPolicy=continue", "--"});
    const auto child = sentinel_command(o.helper, s);
    argv.insert(argv.end(), child.begin(), child.end());
    return argv;
}

Sentinel sentinel_files(const fs::path& dir, const Args& command, int pid) {
    return {dir / "ready", dir / "start", dir / "release", dir / "exit-code",
        dir / "command-timing.json", 30, 600, pid, command};
}

Json execution_plan(const Options& o, const Location& paths, const std::string& unit,
                    const fs::path& log, const Sentinel& s) {
    Json timers = Json::array();
    if (o.freeze) {
        for (const std::string action : {"freeze", "thaw"}) {
            if (std::find(o.skip_timers.begin(), o.skip_timers.end(), action) == o.skip_timers.end())
                timers.push_back(timer_command(o, action, unit, log));
        }
    }
    return {{"schema_version", "sirui-guard-plan-v1"}, {"scope_unit", unit},
        {"lock_path", path_text(paths.lock(o.lock))}, {"event_log", path_text(log)},
        {"scope_argv", scope_command(o, unit, s)}, {"timer_argv", timers}};
}
}  // namespace guard
