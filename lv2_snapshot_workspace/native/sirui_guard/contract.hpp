#pragma once

#include "../trading_window_core.hpp"

#include <filesystem>
#include <cstdint>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace guard {
namespace fs = std::filesystem;
namespace ch = std::chrono;
using Json = nlohmann::json;
using Args = std::vector<std::string>;
using Moment = trading_window::BeijingTime;
using Window = std::pair<Moment, Moment>;
inline constexpr std::uint64_t gib = 1ULL << 30;
inline constexpr auto beijing_offset = ch::hours(8);

struct UsageError : std::runtime_error { using runtime_error::runtime_error; };
struct Busy : std::runtime_error { using runtime_error::runtime_error; };

struct Options {
    std::string name;
    std::string memory = "100G";
    std::optional<std::string> high;
    std::string swap = "0";
    std::string quota = "1600%";
    std::string lock = "heavy_task";
    fs::path manifest;
    fs::path log;
    double poll = 0.5;
    double fallback_gib = 90.0;
    double watchdog_timeout = 7200;
    double watchdog_interval = 60;
    double cpu_delta = 1;
    std::vector<fs::path> watch_paths;
    std::optional<Window> test_window;
    double drain = 2;
    std::optional<double> grace;
    Args skip_timers;
    fs::path helper;
    bool fallback = false;
    bool freeze = true;
    bool cpu_progress = false;
    bool dry_run = false;
    Args command;
};

struct Action {
    std::string verb;
    std::string unit;
    fs::path log;
    std::optional<Moment> planned;
    std::optional<Moment> thaw;
    std::optional<double> drain;
    std::optional<double> grace;
    std::string source = "helper";
};

struct Sentinel {
    fs::path ready, start, release, exit_code, timing;
    double start_timeout = 30, timeout = 600;
    int guard_pid = 0;
    Args command;
};

struct Location {
    fs::path scratch, output, runtime;
    fs::path lock(const std::string& name) const;
    fs::path journal(const std::string& unit) const;
};

struct Cursor {
    const Args& args;
    std::size_t index;
    bool done() const { return index >= args.size(); }
    std::string next();
    std::string value(const std::string& option);
    Args command();
};

class Lock {
public:
    explicit Lock(const fs::path& path);
    Lock(const Lock&) = delete;
    Lock& operator=(const Lock&) = delete;
    ~Lock();
private:
    int fd_ = -1;
};

Options parse_options(Cursor input);
Action parse_action(std::string verb, Cursor input);
Sentinel parse_sentinel(Cursor input);
std::uint64_t memory_size(std::string text);
double number(const std::string& text, bool allow_zero = false);
void valid_name(const std::string& text);
void valid_unit(const std::string& text);
std::string path_text(const fs::path& path);
fs::path path_arg(const std::string& path);
fs::path expand_home(const fs::path& path);
std::string environment(const char* key);
std::string trim(std::string text);
std::string read(const fs::path& path);
std::optional<std::string> maybe_read(const fs::path& path);
void atomic_write(const fs::path& path, const std::string& text, bool exclusive = false);
void append_json(const fs::path& path, const Json& record);
std::vector<Json> read_journal(const fs::path& path);
std::string unique_id();
Location locations();

Moment now();
Moment parse_moment(const std::string& text);
std::string iso(Moment moment, bool beijing = true, bool calendar = false);
double epoch(Moment moment);
double seconds(Moment::duration duration);
Window bounds(Moment moment);
trading_window::Window window_at(Moment moment, double budget = 0);
double time_to_start(const Options& options, Moment moment);
std::vector<fs::path> inherited_journals();
std::vector<std::pair<double, double>> pause_intervals(const std::vector<fs::path>& paths,
                                                       double end, bool confirmed = false);
double active_clock(const std::vector<fs::path>& paths);
double steady_seconds();
Json trading_receipt(const Options& options, const fs::path& log, double wait,
                     const Json& backup, const Json& raw_wall);
std::string timer_name(const std::string& verb, const std::string& unit);
Args action_command(const Options& options, const std::string& verb, const std::string& unit,
                    const fs::path& log);
Args timer_command(const Options& options, const std::string& verb, const std::string& unit,
                   const fs::path& log);
Args sentinel_command(const fs::path& binary, const Sentinel& sentinel);
Args scope_command(const Options& options, const std::string& unit, const Sentinel& sentinel);
Sentinel sentinel_files(const fs::path& dir, const Args& command, int pid);
Json execution_plan(const Options& options, const Location& paths, const std::string& unit,
                    const fs::path& event_log, const Sentinel& sentinel);
#ifdef __linux__
int run_linux(Options options);
int run_action(const Action& action);
int run_sentinel(const Sentinel& sentinel);
int run_preferred_child(const Args& command);
#endif
#ifdef SIRUI_GUARD_TESTS
int self_test();
#ifdef __linux__
int systemd_test();
int memory_test_child();
#endif
#endif
}  // namespace guard
