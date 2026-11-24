#include "linux_trading.hpp"
#include "resources.hpp"

#include <algorithm>
#include <cmath>
#include <csignal>
#include <iostream>
#include <set>
#include <unistd.h>

namespace guard {
namespace {
constexpr const char* actions[]{"freeze", "thaw"};

std::vector<TaskIdentity> mysql_tasks(const fs::path& scope) {
    std::vector<TaskIdentity> clients;
    for (const auto pid : scope_pids(scope)) {
        const auto comm = maybe_read(fs::path("/proc") / std::to_string(pid) / "comm");
        if (comm && trim(*comm) == "mysql") {
            if (const auto task = task_identity(pid)) clients.push_back(*task);
        }
    }
    return clients;
}

void signal_mysql(const fs::path& scope, const std::vector<TaskIdentity>& clients,
                  int signum, Json& signalled) {
    for (const auto& task : clients) {
        if (!scope_contains(scope, task)) continue;
        if (kill(task.pid, signum) == 0) signalled.push_back(task.pid);
        else if (errno != ESRCH) throw std::system_error(errno, std::generic_category(), "signal scoped mysql");
    }
}

bool confirm_freeze(const fs::path& scope, int value) {
    const auto status = read(scope / "cgroup.events");
    return ("\n" + status + "\n").find(value ? "\nfrozen 1\n" : "\nfrozen 0\n") != std::string::npos;
}

struct Cycle {
    bool started = false;
    bool requested = false;
    bool open = false;
    bool ended = false;
};

Moment beijing_day(Moment moment) { return ch::floor<ch::days>(moment + beijing_offset); }

Cycle cycle(const std::vector<Json>& events, std::optional<Moment> day) {
    Cycle result;
    std::optional<Moment> cycle_day;
    for (const auto& event : events) {
        try {
            const auto stamp = event.at("epoch").get<double>();
            if (stamp < -6.3e10 || stamp > 2.54e11 || !std::isfinite(stamp)) continue;
            const auto event_day = beijing_day(Moment(ch::microseconds(static_cast<std::int64_t>(stamp * 1e6))));
            if (day && event_day != *day) continue;
            const auto kind = event.at("event").get<std::string>();
            if (!day && (kind == "freeze_started" || kind == "freeze_requested" || kind == "frozen")
                    && cycle_day != event_day) {
                result = {};
                cycle_day = event_day;
            }
            if (kind == "freeze_started") result.started = true;
            else if (kind == "freeze_requested" || kind == "frozen") {
                result.requested = true;
                if (!result.ended) result.open = true;
            } else if (result.open && (kind == "thaw" || kind == "thaw_observed" ||
                       kind == "freeze_cancelled" || kind == "scope_missing")) {
                result.ended = true;
                result.open = false;
            }
        } catch (const Json::exception&) {}
    }
    return result;
}
}  // namespace

int run_action(const Action& a) {
    const auto started = now();
    const bool freezing = a.verb == "freeze";
    const auto [start, end] = bounds(started);
    const auto planned = a.planned.value_or(freezing ? start : end);
    const auto thaw = a.thaw.value_or(end);
    std::optional<Moment> requested;
    Json drained{{"seen", Json::array()}, {"terminated", Json::array()}, {"killed", Json::array()}};
    auto emit = [&](const char* event, Json details = Json::object()) {
        const auto actual = now();
        Json record{{"event", event}, {"action", a.verb}, {"unit", a.unit}, {"source", a.source},
            {"planned_at", iso(planned)}, {"planned_thaw_at", iso(thaw)}, {"actual_at", iso(actual)},
            {"epoch", epoch(actual)}, {"drain", drained}, {"elapsed_seconds", seconds(actual - started)},
            {"freeze_seconds", requested ? Json(seconds(actual - *requested)) : Json(nullptr)},
            {"test_override", a.planned.has_value() || a.drain.has_value()},
            {"pause_grace_seconds", a.grace.value_or(900)}};
        record.update(details);
        append_json(a.log, record);
        std::cout << record.dump() << std::endl;
    };
    auto missing = [&] {
        emit("scope_missing");
        stop_timers(a.unit, false);
        return 0;
    };
    if (freezing) emit("freeze_started");
    fs::path scope;
    try {
        scope = resolve_scope(a.unit);
        if (scope.empty()) return missing();
        if (!freezing) {
            write_control(scope / "cgroup.freeze", "0\n");
            while (!confirm_freeze(scope, 0)) sleep_for(0.1);
            emit("thaw");
            const auto until = steady_seconds() + 10;
            while (steady_seconds() < until) {
                if (!fs::exists(scope)) return missing();
                sleep_for(0.2);
            }
            return 0;
        }

        if (!a.drain && window_at(started).day == trading_window::DayStatus::closed) {
            emit("non_trading_day");
            return 0;
        }
        if (started >= thaw) {
            emit("window_elapsed");
            return 0;
        }
        const auto drain_end = a.drain
            ? started + ch::duration_cast<Moment::duration>(ch::duration<double>(*a.drain))
            : start + ch::minutes(5);
        const auto warning = drain_end + (a.drain ? ch::seconds(3) : ch::minutes(3));
        std::set<int> seen;
        while (true) {
            const auto clients = mysql_tasks(scope);
            if (clients.empty() || now() >= thaw) break;
            for (const auto& task : clients) seen.insert(task.pid);
            drained["seen"] = seen;
            if (now() >= drain_end) {
                signal_mysql(scope, clients, SIGTERM, drained["terminated"]);
                sleep_for(5);
                signal_mysql(scope, clients, SIGKILL, drained["killed"]);
                break;
            }
            sleep_for(0.1);
            if (!fs::exists(scope)) return missing();
        }
        if (now() >= thaw) {
            emit("window_elapsed");
            return 0;
        }
        requested = now();
        write_control(scope / "cgroup.freeze", "1\n");
        emit("freeze_requested");
        bool warned = false;
        while (!confirm_freeze(scope, 1)) {
            if (trim(read(scope / "cgroup.freeze")) == "0") {
                emit("freeze_cancelled");
                return 0;
            }
            if (!warned && now() >= warning) {
                emit("freeze_incomplete");
                warned = true;
            }
            sleep_for(0.1);
        }
        emit("frozen");
    } catch (const std::exception& error) {
        if (!scope.empty() && !fs::exists(scope)) return missing();
        emit("action_error", {{"error", error.what()}});
        throw;
    }
    return 0;
}

void wait_for_window(const Options& o, double& wait) {
    const auto started = steady_seconds();
    bool announced = false;
    try {
        while (true) {
            check_signal();
            const auto remaining = time_to_start(o, now());
            if (remaining <= 0) break;
            if (!announced) {
                std::cerr << "guard waiting for trading window to end (" << remaining << "s)\n";
                announced = true;
            }
            sleep_for(std::min(remaining, 0.25));
        }
    } catch (...) {
        wait += steady_seconds() - started;
        throw;
    }
    wait += steady_seconds() - started;
}

void schedule_timers(const Options& o, const std::string& unit, const fs::path& log) {
    for (const std::string verb : actions) {
        if (std::find(o.skip_timers.begin(), o.skip_timers.end(), verb) != o.skip_timers.end()) continue;
        std::string error;
        if (control(timer_command(o, verb, unit, log), nullptr, &error, 15) != 0)
            throw std::runtime_error("cannot schedule " + timer_name(verb, unit) + ": " + trim(error));
    }
    if (time_to_start(o, now()) > 0) {
        Args argv{"systemd-run", "--user", "--collect",
                  "--unit=trading-immediate-" + unit.substr(0, unit.size() - 6), "--"};
        const auto helper = action_command(o, "freeze", unit, log);
        argv.insert(argv.end(), helper.begin(), helper.end());
        if (control(argv, nullptr, nullptr, 15) != 0)
            throw std::runtime_error("cannot freeze a scope created at the window boundary");
    }
}

TradingBackup::TradingBackup(const Options& options, std::string unit, fs::path scope, fs::path log)
    : options_(options), unit_(std::move(unit)), scope_(std::move(scope)), log_(std::move(log)),
      status_{{"attempts", Json::array()}, {"errors", Json::array()}, {"checkpoints", nullptr},
              {"retry_seconds", options.test_window ? 2 : 30}, {"check_failures", 0},
              {"last_check_error", nullptr}} {}

TradingBackup::~TradingBackup() {
    for (auto& worker : workers_) {
        if (!worker.process) continue;
        try {
            worker.process->signal(SIGTERM);
            if (!worker.process->wait(0.25, false)) {
                worker.process->signal(SIGKILL);
                worker.process->wait(0.25, false);
            }
        } catch (const std::exception&) {}
    }
}

void TradingBackup::tick() {
    try { check(); }
    catch (const std::exception& error) {
        status_["check_failures"] = status_["check_failures"].get<int>() + 1;
        if (status_["last_check_error"] != error.what())
            std::cerr << "TRADING CONTROL CHECK FAILED: " << error.what() << "; guard continues\n";
        status_["last_check_error"] = error.what();
    }
}

void TradingBackup::check() {
    const auto moment = now();
    auto retry = ch::seconds(status_["retry_seconds"].get<int>());
    for (std::size_t i = 0; i < workers_.size(); ++i) {
        auto& worker = workers_[i];
        if (!worker.process) continue;
        worker.process->pump();
        if (const auto code = worker.process->poll()) {
            worker.process->pump();
            auto error = trim(worker.process->stderr_text);
            worker.process.reset();
            if (*code == 0) status_["attempts"][worker.attempt]["status"] = "completed";
            else {
                worker.retry = moment + retry;
                failed(i, moment, error.empty() ? "helper exit " + std::to_string(*code) : error);
            }
        }
    }
    const auto [start, end] = options_.test_window.value_or(bounds(moment));
    const auto missing = start + ch::seconds(options_.test_window ? 2 : 120);
    const auto stalled = start + ch::seconds(options_.test_window ? 4 : 420);
    const auto thaw = end + ch::seconds(options_.test_window ? 2 : 60);
    status_["checkpoints"] = {{"missing_started", iso(missing)}, {"missing_requested", iso(stalled)}, {"thaw", iso(thaw)}};
    const auto events = read_journal(log_);
    const auto day = beijing_day(moment);
    auto state = cycle(events, day);
    const auto request = maybe_read(scope_ / "cgroup.freeze");
    if (!request) return;
    const bool requested = trim(*request) == "1";
    if (cycle(events, std::nullopt).open && !requested) {
        append_json(log_, {{"event", "thaw_observed"}, {"action", nullptr}, {"source", "guard"},
            {"unit", unit_}, {"actual_at", iso(moment)}, {"planned_at", iso(moment)},
            {"epoch", epoch(moment)}, {"test_override", options_.test_window.has_value()},
            {"drain", {{"seen", Json::array()}, {"terminated", Json::array()}, {"killed", Json::array()}}},
            {"elapsed_seconds", 0.0}, {"freeze_seconds", nullptr}});
        state.open = false;
        state.ended = true;
    }
    if (!options_.test_window && window_at(moment).day == trading_window::DayStatus::closed) return;
    auto eligible = [&](std::size_t index) {
        return !workers_[index].process && moment >= workers_[index].retry;
    };
    if (moment >= thaw && state.open && requested && eligible(1)) {
        launch(1, moment, "scheduled thaw did not complete");
    } else if (start <= moment && moment < end && !state.ended && !frozen(scope_) && eligible(0)
            && (armed_day_ == day || (moment >= missing && !state.started) ||
                (moment >= stalled && !state.requested))) {
        armed_day_ = day;
        launch(0, moment, "freeze helper missing or stalled");
    }
}

void TradingBackup::launch(std::size_t action, Moment moment, const char* reason) {
    auto& worker = workers_[action];
    worker.retry = moment + ch::seconds(status_["retry_seconds"].get<int>());
    worker.attempt = status_["attempts"].size();
    Json attempt{{"action", actions[action]}, {"at", iso(moment)}, {"reason", reason}, {"status", "running"}};
    status_["attempts"].push_back(attempt);
    try {
        attempt.update(Json{{"event", "guard_backup_attempt"}, {"unit", unit_}, {"source", "guard_backup"},
            {"epoch", epoch(moment)}, {"actual_at", iso(moment)}, {"test_override", options_.test_window.has_value()}});
        append_json(log_, attempt);
        auto argv = action_command(options_, actions[action], unit_, log_);
        argv.insert(argv.end(), {"--source", "guard_backup"});
        worker.process = std::make_unique<Process>(argv, false, fs::path{}, true);
    } catch (const std::exception& error) {
        failed(action, moment, error.what());
    }
}

void TradingBackup::failed(std::size_t action, Moment moment, const std::string& error) {
    status_["attempts"][workers_[action].attempt]["status"] = "failed";
    Json detail{{"action", actions[action]}, {"at", iso(moment)}, {"error", error}};
    status_["errors"].push_back(detail);
    detail.update(Json{{"event", "guard_backup_failed"}, {"source", "guard_backup"}, {"unit", unit_},
        {"epoch", epoch(moment)}, {"actual_at", iso(moment)}, {"test_override", options_.test_window.has_value()}});
    append_json(log_, detail);
    std::cerr << "TRADING BACKUP " << actions[action] << " FAILED: " << error << '\n';
}
}  // namespace guard
