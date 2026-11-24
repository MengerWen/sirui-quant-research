#include "linux_process.hpp"
#include "linux_trading.hpp"
#include "resources.hpp"
#include "build_data.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <sstream>
#include <sys/stat.h>
#include <unistd.h>

namespace guard {
namespace {
constexpr int watchdog_exit = 124;
constexpr const char* watchdog_reason = "no_progress_watchdog";

void put_optional(Json& out, const char* field, const std::optional<int>& value) {
    out[field] = value ? Json(*value) : Json(nullptr);
}

struct TempDir {
    explicit TempDir(const fs::path& root) {
        fs::create_directories(root);
        path = root / unique_id();
        if (mkdir(path.c_str(), 0700) < 0)
            throw fs::filesystem_error("create private guard runtime", path,
                                       std::error_code(errno, std::generic_category()));
    }
    ~TempDir() {
        // Only the private handshake directory is owned here; journals live beside it.
        std::error_code error;
        fs::remove_all(path, error);
    }
    fs::path path;
};

std::string hostname() {
    char host[256]{};
    if (gethostname(host, sizeof(host) - 1) != 0) return {};
    return host;
}

std::string stamp() {
    auto text = iso(now(), false).substr(0, 19);
    text.erase(std::remove_if(text.begin(), text.end(), [](char c) { return c == ':' || c == '-'; }), text.end());
    return text + "Z";
}

using Fingerprint = std::array<std::uint64_t, 5>;

Fingerprint path_state(const fs::path& path) {
    struct stat root {};
    if (lstat(path.c_str(), &root) != 0) return {};
    auto time = [](const struct stat& info) {
        return static_cast<std::uint64_t>(info.st_mtim.tv_sec) * 1000000000 + info.st_mtim.tv_nsec;
    };
    Fingerprint result{1, static_cast<std::uint64_t>(root.st_size), time(root), time(root), root.st_ino};
    if (!S_ISDIR(root.st_mode)) return result;
    result[1] = 0;
    std::error_code error;
    auto iterator = fs::recursive_directory_iterator(path, fs::directory_options::skip_permission_denied, error);
    for (const fs::recursive_directory_iterator end; !error && iterator != end; iterator.increment(error)) {
        struct stat entry {};
        if (lstat(iterator->path().c_str(), &entry) != 0 || S_ISDIR(entry.st_mode)) continue;
        ++result[0];
        result[1] += static_cast<std::uint64_t>(entry.st_size);
        result[2] += time(entry);
        result[3] = std::max(result[3], time(entry));
        result[4] += entry.st_ino;
    }
    return result;
}

class Watchdog {
public:
    Watchdog(const Options& options, const std::vector<fs::path>& logs, bool cpu)
        : o_(options), logs_(logs), cpu_active_(cpu && options.cpu_progress),
          next_check_(active_clock(logs_) + o_.watchdog_interval) {
        for (const auto& path : o_.watch_paths) watched_.emplace_back(path, path_state(path));
        mark("guard_start");
    }

    void mark(std::string source) {
        if (triggered_) return;
        last_ = active_clock(logs_);
        last_ts_ = iso(now(), false);
        source_ = std::move(source);
    }

    void set_frozen(bool frozen) {
        if (frozen_ && !frozen) {
            mark("trading_window_thaw");
            cpu_base_.reset();
        }
        frozen_ = frozen;
    }

    bool poll(const fs::path& scope = {}) {
        if (frozen_) return false;
        const auto current = active_clock(logs_);
        if (cpu_active_) {
            const auto usage = cpu_usage(scope);
            if (usage && (!cpu_base_ || *usage < *cpu_base_)) {
                cpu_base_ = *usage;
                cpu_next_ = current + o_.watchdog_interval;
                cpu_delta_ = 0;
            } else if (usage && cpu_base_ && current >= cpu_next_) {
                cpu_delta_ = *usage - *cpu_base_;
                cpu_base_ = *usage;
                cpu_next_ = current + o_.watchdog_interval;
                if (*cpu_delta_ >= static_cast<std::int64_t>(o_.cpu_delta * 1e6)) {
                    ++cpu_marks_;
                    mark("cgroup_cpu_usage");
                }
            }
        }
        if (current >= next_check_) {
            next_check_ = current + o_.watchdog_interval;
            bool marked = false;
            for (auto& [path, prior] : watched_) {
                const auto state = path_state(path);
                if (state == prior) continue;
                prior = state;
                if (!marked) mark("path:" + path_text(path));
                marked = true;
            }
        }
        if (current - last_ < o_.watchdog_timeout) return false;
        triggered_ = true;
        idle_at_trigger_ = current - last_;
        trigger_ts_ = iso(now(), false);
        return true;
    }

    Json snapshot() const {
        return {{"enabled", true}, {"timeout_seconds", o_.watchdog_timeout},
            {"check_interval_seconds", o_.watchdog_interval}, {"paths", o_.watch_paths},
            {"triggered", triggered_}, {"termination_reason", triggered_ ? Json(watchdog_reason) : Json(nullptr)},
            {"last_progress_ts", last_ts_}, {"last_progress_source", source_}, {"trigger_ts", trigger_ts_},
            {"idle_seconds", triggered_ ? idle_at_trigger_ : std::max(0.0, active_clock(logs_) - last_)},
            {"cpu_progress", {{"enabled", cpu_active_},
                {"min_delta_usec", cpu_active_ ? Json(static_cast<std::int64_t>(o_.cpu_delta * 1e6)) : Json(nullptr)},
                {"marks", cpu_marks_}, {"last_observed_delta_usec", cpu_delta_ ? Json(*cpu_delta_) : Json(nullptr)},
                {"usage_baseline_usec", cpu_base_ ? Json(*cpu_base_) : Json(nullptr)}}}};
    }

private:
    const Options& o_;
    const std::vector<fs::path>& logs_;
    bool cpu_active_, frozen_ = false, triggered_ = false;
    std::vector<std::pair<fs::path, Fingerprint>> watched_;
    double next_check_, last_ = 0, idle_at_trigger_ = 0, cpu_next_ = 0;
    int cpu_marks_ = 0;
    std::optional<std::int64_t> cpu_base_, cpu_delta_;
    std::string last_ts_, source_;
    Json trigger_ts_ = nullptr;
};

Environment child_environment(const std::vector<fs::path>& paths) {
    Args names;
    for (const auto& path : paths) names.push_back(path_text(path));
    return {{"SIRUI_TRADING_EVENT_LOGS", Json(names).dump()}};
}

void stop_scope(const std::string& unit) {
    quiet_control({"systemctl", "--user", "stop", unit});
}

void kill_scope(const std::string& unit, const fs::path& scope) {
    if (!scope.empty()) {
        try {
            write_control(scope / "cgroup.kill", "1\n");
            return;
        } catch (const std::exception&) {}
    }
    quiet_control({"systemctl", "--user", "kill", "--kill-whom=all", "--signal=KILL", unit});
}

bool wait_scope_empty(const fs::path& scope, double timeout) {
    const auto deadline = steady_seconds() + timeout;
    do {
        if (scope_empty(scope)) return true;
        sleep_for(0.1);
    } while (steady_seconds() < deadline);
    return scope_empty(scope);
}

void clean_scope(Json& receipt, const std::string& unit, const fs::path& scope, Process& proc) {
    const auto started = steady_seconds();
    const auto freeze = !scope.empty() && frozen(scope);
    if (freeze) kill_scope(unit, scope);
    stop_scope(unit);
    // When discovery failed, look again after stopping to confirm whether a scope survived.
    auto actual = scope;
    if (actual.empty()) {
        try { actual = resolve_scope(unit); }
        catch (const std::exception&) {}
    }
    bool empty = actual.empty() ? proc.poll().has_value() : wait_scope_empty(actual, 10);
    const bool escalated = freeze || !empty;
    if (!empty) {
        kill_scope(unit, actual);
        if (!actual.empty()) empty = wait_scope_empty(actual, 10);
    }
    if (!proc.wait(2, false)) {
        proc.signal(SIGKILL);
        proc.wait(2, false);
    }
    receipt["scope_cleanup_by_guard"] = true;
    receipt["scope_kill_escalated"] = escalated;
    receipt["scope_empty_after_cleanup"] = empty;
    receipt["cleanup_elapsed_seconds"] = steady_seconds() - started;
}

void reset_failure(const std::string& unit) {
    try {
        std::string state;
        if (control({"systemctl", "--user", "show", unit, "--property=ActiveState", "--value"}, &state) == 0 &&
            trim(state) == "failed")
            quiet_control({"systemctl", "--user", "reset-failed", unit});
    } catch (const std::exception&) {}
}

bool systemd_probe() {
    try {
        return control({"systemd-run", "--user", "--scope", "-p", "MemoryMax=infinity",
                        "-p", "MemorySwapMax=0", "-p", "OOMPolicy=continue", "--", "/bin/true"}) == 0;
    } catch (const std::exception&) { return false; }
}

fs::path discover_scope(const std::string& unit, Process& process) {
    const auto deadline = steady_seconds() + 10;
    do {
        check_signal();
        process.pump();
        if (const auto scope = resolve_scope(unit); !scope.empty()) return scope;
        if (process.poll()) throw std::runtime_error("systemd-run exited before the scope cgroup was discovered");
        sleep_for(0.05);
    } while (steady_seconds() < deadline);
    throw std::runtime_error("timed out locating cgroup for " + unit);
}

void validate_scope_limits(const fs::path& scope, const Options& o) {
    const auto memory = required_int(scope / "memory.max");
    if (memory <= 0 || static_cast<std::uint64_t>(memory) > memory_size(o.memory) ||
        required_int(scope / "memory.swap.max") != 0)
        throw std::runtime_error("cgroup memory or swap limits do not match the guard admission");
    std::istringstream cpu(read(scope / "cpu.max"));
    double budget, period;
    if (!(cpu >> budget >> period) || budget <= 0 || period <= 0 ||
        budget > std::stod(o.quota) * period / 100)
        throw std::runtime_error("cgroup CPU quota exceeds the guard admission");
}

std::optional<int> sentinel_exit(const fs::path& path) {
    if (!fs::is_regular_file(path)) return std::nullopt;
    const auto number = required_int(path);
    if (number < 0 || number > 255) throw std::runtime_error("invalid sentinel exit code");
    return static_cast<int>(number);
}

int run_scope(const Options& o, const Parent& parent, const Location& locations,
              Json& r, fs::path& log, double& start_wait, Json& backup_status) {
    const auto unit = "guard-" + o.name + "-" + unique_id().substr(0, 12) + ".scope";
    r["scope_unit"] = unit;
    log = locations.journal(unit);
    auto journals = inherited_journals();
    journals.push_back(log);
    const TempDir tmp(locations.runtime);
    const auto sentinel = sentinel_files(tmp.path, o.command, getpid());
    Process process(scope_command(o, unit, sentinel), false, o.log, false, child_environment(journals));
    fs::path scope;
    std::unique_ptr<TradingBackup> backup;
    std::unique_ptr<Resources> resources;
    auto finish_timers = [&] {
        if (backup) {
            backup->tick();
            backup_status = backup->status();
            backup.reset();
        }
        if (o.freeze && r["scope_empty_after_cleanup"] != false) stop_timers(unit, true);
        reset_failure(unit);
    };
    try {
        scope = discover_scope(unit, process);
        const auto ready_deadline = steady_seconds() + 10;
        while (!fs::is_regular_file(sentinel.ready)) {
            check_signal();
            process.pump();
            if (process.poll()) throw std::runtime_error("systemd-run exited before sentinel readiness");
            if (steady_seconds() >= ready_deadline) throw std::runtime_error("timed out waiting for sentinel readiness");
            sleep_for(0.01);
        }
        validate_scope_limits(scope, o);
        resources = std::make_unique<Resources>(scope, parent);
        if (o.freeze) {
            schedule_timers(o, unit, log);
            backup = std::make_unique<TradingBackup>(o, unit, scope, log);
        }
        Watchdog watchdog(o, journals, true);
        std::string reason;
        std::optional<int> exit_code;
        const auto ready_at = steady_seconds();
        auto next_sample = ready_at;
        auto next_control = ready_at;
        auto next_watch = ready_at;
        bool started = false, paused = false, log_progress = false;
        while (true) {
            check_signal();
            const auto tick = steady_seconds();
            if (process.pump() && started) log_progress = true;
            if (tick >= next_control) {
                if (backup) backup->tick();
                paused = frozen(scope);
                watchdog.set_frozen(paused);
                next_control = tick + std::min(1.0, o.poll);
            }
            if (!started && !paused && time_to_start(o, now()) == 0) {
                start_wait += tick - ready_at;
                atomic_write(sentinel.start, "");
                watchdog.mark("command_started");
                started = true;
            }
            exit_code = sentinel_exit(sentinel.exit_code);
            if (tick >= next_sample || exit_code) {
                reason = resources->sample();
                next_sample = tick + o.poll;
            }
            if (!reason.empty() || exit_code) break;
            if (process.poll()) throw std::runtime_error("systemd-run exited before sentinel recorded the command status");
            if (started && tick >= next_watch) {
                if (log_progress) watchdog.mark("guard_log");
                log_progress = false;
                if (watchdog.poll(scope)) {
                    reason = watchdog_reason;
                    break;
                }
                next_watch = tick + std::min({0.25, o.poll, o.watchdog_interval});
            }
            process.await_output(std::min(o.poll, 0.25));
        }
        resources->record(r);
        const auto& delta = r["scope"]["events_delta"];
        if (delta.value("oom_kill", 0) > 0 || delta.value("oom", 0) > 0) reason = "cgroup_oom";
        else if (delta.value("max", 0) > 0) reason = "memory_max_guard_cleanup";
        r["watchdog"] = watchdog.snapshot();
        put_optional(r, "sentinel_exit_code", exit_code);
        if (!reason.empty()) {
            clean_scope(r, unit, scope, process);
            put_optional(r, "sentinel_exit_code", sentinel_exit(sentinel.exit_code));
            r["exit_code"] = reason == watchdog_reason ? watchdog_exit : 137;
            r["killed_by_guard"] = reason != "cgroup_oom";
            r["termination_reason"] = reason;
        } else {
            if (fs::is_regular_file(sentinel.timing))
                r["business_command_timing"] = Json::parse(read(sentinel.timing));
            atomic_write(sentinel.release, "");
            const auto actual = process.wait(5);
            if (!actual) {
                r["guard_error"] = "timed out waiting for systemd-run after releasing the sentinel";
                clean_scope(r, unit, scope, process);
            } else if (*actual != *exit_code) {
                r["guard_error"] = "systemd-run and sentinel exit codes disagree: " +
                    std::to_string(*actual) + " != " + std::to_string(*exit_code);
            }
            if (actual && !scope_empty(scope)) clean_scope(r, unit, scope, process);
            r["exit_code"] = actual.value_or(*exit_code);
            if (r["exit_code"] != 0) r["termination_reason"] = "command_nonzero_exit";
        }
        if (r["scope_empty_after_cleanup"] == false)
            r["guard_error"] = "scope was not empty after bounded cleanup";
    } catch (...) {
        if (resources) {
            try { resources->record(r); }
            catch (const std::exception&) {}
        }
        clean_scope(r, unit, scope, process);
        finish_timers();
        throw;
    }
    finish_timers();
    return r["exit_code"].get<int>();
}

std::int64_t rss(int pid) {
    const auto contents = maybe_read(fs::path("/proc") / std::to_string(pid) / "status");
    if (!contents) return 0;
    std::istringstream input(*contents);
    for (std::string line; std::getline(input, line);) {
        if (line.starts_with("VmRSS:")) {
            std::istringstream row(line.substr(6));
            std::int64_t value{};
            if (row >> value) return value * 1024;
        }
    }
    return 0;
}

void stop_group(Process& child, bool frozen) {
    child.signal(SIGTERM, true);
    if (frozen) child.signal(SIGCONT, true);
    child.wait(30, false);
    child.signal(SIGKILL, true);
    child.wait(2, false);
}

int run_fallback(const Options& o, const Parent& parent, const Location& paths, Json& r, fs::path& log) {
    log = paths.scratch / "trading-events" / ("fallback-" + unique_id() + ".jsonl");
    auto journals = inherited_journals();
    journals.push_back(log);
    const auto before = memory_events(parent.path, true);
    const auto started = steady_seconds();
    auto parent_peak = required_int(parent.path / "memory.current");
    std::int64_t peak = 0;
    const auto limit = std::min(memory_size(o.memory), static_cast<std::uint64_t>(o.fallback_gib * gib));
    Watchdog watchdog(o, journals, false);
    Process child(o.command, true, o.log, false, child_environment(journals));
    watchdog.mark("command_started");
    bool paused = false;
    double pause_start = 0.0;
    Json fallback_pauses = Json::array();
    std::string reason;
    int code = 0;
    try {
        while (true) {
            check_signal();
            if (child.pump()) watchdog.mark("guard_log");
            if (const auto status = child.poll()) {
                code = *status;
                child.pump();
                break;
            }
            const auto moment = now();
            const bool freeze = time_to_start(o, moment) > 0;
            if (freeze != paused) {
                const auto until = o.test_window ? o.test_window->second : bounds(moment).second;
                Json event{{"event", freeze ? "freeze_requested" : "thaw"}, {"epoch", epoch(moment)},
                    {"actual_at", iso(moment)}, {"mechanism", "posix_process_group"},
                    {"planned_thaw_at", iso(until)}, {"pause_grace_seconds", o.grace.value_or(900)}};
                // Queue the request record before stopping the group and confirm after success.
                append_json(log, event);
                child.signal(freeze ? SIGSTOP : SIGCONT, true);
                paused = freeze;
                watchdog.set_frozen(paused);
                if (freeze) {
                    pause_start = epoch(now());
                    append_json(log, {{"event", "frozen"}, {"epoch", pause_start}});
                } else {
                    fallback_pauses.push_back({pause_start, epoch(now())});
                }
            }
            peak = std::max(peak, rss(child.pid()));
            parent_peak = std::max(parent_peak, required_int(parent.path / "memory.current"));
            if (peak > 0 && static_cast<std::uint64_t>(peak) > limit) {
                reason = "fallback_memory_limit";
                break;
            }
            if (watchdog.poll()) {
                reason = watchdog_reason;
                break;
            }
            child.await_output(std::min(o.poll, 0.25));
        }
        if (!reason.empty()) {
            stop_group(child, paused);
            code = reason == watchdog_reason ? watchdog_exit : 137;
        }
    } catch (...) {
        stop_group(child, paused);
        throw;
    }
    r["exit_code"] = code;
    r["killed_by_guard"] = !reason.empty();
    r["termination_reason"] = reason.empty() ? Json(nullptr) : Json(reason);
    r["fallback_pause_intervals"] = std::move(fallback_pauses);
    r["scope_memory_peak_bytes"] = peak;
    r["peak_source"] = "sampled";
    r["scope"]["events_source"] = "unavailable:fallback";
    r["parent_slice"].update(event_receipt(before, memory_events(parent.path, true), "memory.events.local"));
    r["parent_slice"]["peak_bytes"] = std::max(parent_peak, required_int(parent.path / "memory.current"));
    r["watchdog"] = watchdog.snapshot();
    r["resource_usage"]["wall_seconds"] = steady_seconds() - started;
    r["resource_usage"]["memory_peak_bytes"] = peak;
    r["resource_evidence"]["wall_seconds"] = {{"status", "observed"}, {"source", "guard_monotonic_clock"}};
    r["resource_evidence"]["memory_peak_bytes"] = {{"status", "observed"}, {"source", "procfs_child_rss"}};
    r["psi_memory"]["end"] = memory_pressure();
    return code;
}

Json base_receipt(const Options& o, const Parent& parent) {
    const Counters zeros{{"low", 0}, {"high", 0}, {"max", 0}, {"oom", 0}, {"oom_kill", 0}};
    auto parent_receipt = parent.receipt;
    parent_receipt.update(event_receipt(zeros, zeros, "memory.events.local"));
    return {{"name", o.name}, {"argv", o.command}, {"lock_name", o.lock},
        {"git_revision", guard_revision}, {"hostname", hostname()}, {"mode", "pending"},
        {"start_ts", iso(now(), false)}, {"end_ts", nullptr}, {"exit_code", nullptr},
        {"sentinel_exit_code", nullptr}, {"killed_by_guard", false}, {"termination_reason", nullptr},
        {"scope_cleanup_by_guard", false}, {"scope_kill_escalated", false}, {"scope_empty_after_cleanup", nullptr},
        {"cleanup_elapsed_seconds", 0.0}, {"scope_unit", nullptr}, {"guard_error", nullptr},
        {"business_command_timing", nullptr}, {"cpu_quota", o.quota}, {"memory_high", o.high ? Json(*o.high) : Json(nullptr)},
        {"memory_max", o.memory}, {"memory_swap_max", o.swap}, {"scope_memory_peak_bytes", 0}, {"peak_source", nullptr},
        {"resource_usage", empty_usage()}, {"resource_evidence", empty_evidence()},
        {"scope", event_receipt(zeros, zeros, "memory.events")}, {"parent_slice", parent_receipt},
        {"psi_memory", {{"start", memory_pressure()}, {"end", ""}}},
        {"watchdog", {{"enabled", true}, {"timeout_seconds", o.watchdog_timeout},
            {"check_interval_seconds", o.watchdog_interval}, {"paths", o.watch_paths},
            {"triggered", false}, {"termination_reason", nullptr}, {"last_progress_ts", nullptr},
            {"last_progress_source", nullptr}, {"trigger_ts", nullptr}, {"idle_seconds", 0.0}}}};
}
}  // namespace

int run_linux(Options o) {
    if (fs::exists(o.manifest)) throw UsageError("--manifest-out already exists");
    if (!o.log.empty() && fs::exists(o.log)) throw UsageError("--log already exists");
    Parent parent;
    try { parent = parent_preflight(o); }
    catch (const std::exception& error) {
        std::cerr << "guard preflight failed: " << error.what() << '\n';
        return 2;
    }
    const auto paths = locations();
    const Lock lock(paths.lock(o.lock));
    auto receipt = base_receipt(o, parent);
    const auto manifest = paths.output / "algobench/reports/guard" /
        (o.name + "_" + stamp() + "_" + unique_id() + ".json");
    fs::path log;
    double wait = 0;
    Json backup = nullptr;
    int code = 4;
    const SignalHandlers handlers;
    try {
        o.helper = fs::canonical(o.helper);
        if (!fs::is_regular_file(o.helper) || access(o.helper.c_str(), X_OK) != 0 ||
            (o.freeze && std::find(o.helper.begin(), o.helper.end(), fs::path("hdd-store")) != o.helper.end()))
            throw std::runtime_error("guard helper must be executable and, in freeze mode, available outside hdd-store");
        wait_for_window(o, wait);
        const bool systemd = systemd_probe();
        check_signal();
        if (!systemd && !o.fallback) {
            std::cerr << "systemd scope probe failed; refusing to run without --allow-fallback\n";
            return 2;
        }
        receipt["mode"] = systemd ? "systemd" : "fallback";
        wait_for_window(o, wait);
        code = systemd ? run_scope(o, parent, paths, receipt, log, wait, backup)
                       : run_fallback(o, parent, paths, receipt, log);
        if (!receipt["guard_error"].is_null() || violates_resources(receipt)) code = 4;
    } catch (const Signal& signal) {
        code = 128 + signal.number;
        receipt["exit_code"] = code;
        receipt["guard_error"] = "received signal " + std::to_string(signal.number);
        receipt["termination_reason"] = "guard_signal";
    } catch (const std::exception& error) {
        receipt["exit_code"] = code = 4;
        receipt["guard_error"] = error.what();
        receipt["termination_reason"] = "guard_infrastructure_error";
        std::cerr << "guard: " << error.what() << '\n';
    }
    receipt["end_ts"] = iso(now(), false);
    try {
        receipt["trading_window"] = trading_receipt(o, log, wait, backup, receipt["resource_usage"]["wall_seconds"]);
    } catch (const std::exception& error) {
        receipt["trading_window"] = trading_receipt(o, {}, wait, backup, receipt["resource_usage"]["wall_seconds"]);
        receipt["trading_window"]["helper_event_log"] = path_text(log);
        receipt["trading_window"]["journal_error"] = error.what();
        code = 4;
    }
    receipt["guard_exit_code"] = code;
    atomic_write(manifest, receipt.dump(2, ' ', false, Json::error_handler_t::replace) + "\n", true);
    atomic_write(o.manifest, path_text(manifest) + "\n", true);
    std::cerr << "GUARD_MANIFEST=" << path_text(manifest) << '\n';
    return code;
}

int run_preferred_child(const Args& command) {
    write_control("/proc/self/oom_score_adj", "1000\n");
    std::vector<char*> argv;
    for (const auto& arg : command) argv.push_back(const_cast<char*>(arg.c_str()));
    argv.push_back(nullptr);
    execvp(argv.front(), argv.data());
    const auto error = errno;
    std::cerr << "cannot execute " << command.front() << ": "
              << std::error_code(error, std::generic_category()).message() << '\n';
    return error == ENOENT ? 127 : 126;
}

int run_sentinel(const Sentinel& s) {
    const auto journals = inherited_journals();
    const auto guard_identity = task_identity(s.guard_pid).value_or(TaskIdentity{0, 0});
    auto guard_alive = [&] {
        return !s.guard_pid || (guard_identity.pid && task_identity(s.guard_pid) == guard_identity);
    };
    atomic_write(s.ready, "");
    const auto start_deadline = active_clock(journals) + s.start_timeout;
    while (!fs::is_regular_file(s.start) && active_clock(journals) < start_deadline) {
        if (!guard_alive()) break;
        sleep_for(0.01);
    }
    if (!fs::is_regular_file(s.start)) {
        atomic_write(s.exit_code, "125\n");
        return 125;
    }
    const auto active_start = active_clock(journals);
    const auto begin = steady_seconds();
    const auto start_epoch = epoch(now());
    Args argv{"/proc/self/exe", "preferred-child", "--"};
    argv.insert(argv.end(), s.command.begin(), s.command.end());
    // Resolve /proc/self/exe in this process before passing the path to exec.
    argv.front() = path_text(fs::read_symlink(argv.front()));
    Process child(argv);
    std::optional<int> code;
    while (!(code = child.wait(0.1, false))) {}
    const auto raw = steady_seconds() - begin;
    const auto end_epoch = epoch(now());
    const auto active = active_clock(journals) - active_start;
    if (!s.timing.empty()) {
        const Json timing{{"schema_version", "guard-business-command-timing-v1"},
            {"command", s.command}, {"exit_code", *code}, {"start_epoch", start_epoch}, {"end_epoch", end_epoch},
            {"raw_wall_seconds", raw}, {"active_wall_seconds", active},
            {"boundary", "before child process creation through command exit; active clock excludes confirmed trading freezes"}};
        atomic_write(s.timing, timing.dump() + "\n");
    }
    atomic_write(s.exit_code, std::to_string(*code) + "\n");
    const auto deadline = active_clock(journals) + s.timeout;
    while (!fs::is_regular_file(s.release) && active_clock(journals) < deadline) {
        if (!guard_alive()) break;
        sleep_for(0.1);
    }
    return *code;
}
}  // namespace guard
