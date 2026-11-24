#include "contract.hpp"
#include "build_data.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <iostream>
#include <mutex>
#include <regex>
#include <set>

namespace guard {
namespace {
bool ending_event(const std::string& kind) {
    return kind == "thaw" || kind == "thaw_observed" || kind == "freeze_cancelled" || kind == "scope_missing";
}

double checked_epoch(const Json& event) {
    const auto& value = event.at("epoch");
    double stamp = value.is_string() ? std::stod(value.get<std::string>()) : value.get<double>();
    if (!std::isfinite(stamp)) throw UsageError("invalid journal timestamp");
    return stamp;
}

double cap_for(const Json& event, double stamp) {
    try {
        const auto plan = parse_moment(event.at("planned_thaw_at").get<std::string>());
        const auto grace = event.value("pause_grace_seconds", 900.0);
        if (std::isfinite(grace)) return epoch(plan) + grace;
    } catch (const std::exception&) {}
    return stamp + 3600;
}
}  // namespace

Moment now() {
    return ch::time_point_cast<Moment::duration>(ch::system_clock::now());
}

double epoch(Moment moment) { return seconds(moment.time_since_epoch()); }
double seconds(Moment::duration duration) { return ch::duration<double>(duration).count(); }

double steady_seconds() {
    return ch::duration<double>(ch::steady_clock::now().time_since_epoch()).count();
}

Moment parse_moment(const std::string& text) {
    static const std::regex pattern(
        R"((\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,6}))?)?(Z|[+-]\d{2}:?\d{2}))");
    std::smatch match;
    if (!std::regex_match(text, match, pattern)) throw UsageError("expected timezone-aware ISO timestamp: " + text);
    const auto year = ch::year(std::stoi(match[1].str()));
    const auto day = year / std::stoi(match[2].str()) / std::stoi(match[3].str());
    const auto hour = std::stoi(match[4].str());
    const auto minute = std::stoi(match[5].str());
    const auto second = match[6].matched ? std::stoi(match[6].str()) : 0;
    if (!day.ok() || int(year) < 1 || hour > 23 || minute > 59 || second > 59)
        throw UsageError("invalid ISO timestamp: " + text);
    auto micros = match[7].str();
    micros.resize(6, '0');
    auto offset = ch::minutes(0);
    const auto zone = match[8].str();
    if (zone != "Z") {
        const auto zone_hour = std::stoi(zone.substr(1, 2));
        const auto zone_minute = std::stoi(zone.substr(zone.size() - 2));
        if (zone_hour > 23 || zone_minute > 59) throw UsageError("invalid timezone offset");
        offset = (zone.front() == '-' ? -1 : 1) * (ch::hours(zone_hour) + ch::minutes(zone_minute));
    }
    return ch::sys_days(day) + ch::hours(hour) + ch::minutes(minute) + ch::seconds(second)
        + ch::microseconds(std::stoi(micros)) - offset;
}

std::string iso(Moment moment, bool beijing, bool calendar) {
    const auto local = moment + (beijing ? beijing_offset : ch::hours(0));
    const auto day = ch::floor<ch::days>(local);
    const auto date = ch::year_month_day(day);
    const ch::hh_mm_ss time(local - day);
    char prefix[64];
    std::snprintf(prefix, sizeof(prefix), "%04d-%02u-%02u%c%02d:%02d:%02d",
        int(date.year()), unsigned(date.month()), unsigned(date.day()), calendar ? ' ' : 'T',
        static_cast<int>(time.hours().count()), static_cast<int>(time.minutes().count()),
        static_cast<int>(time.seconds().count()));
    if (calendar) return std::string(prefix) + " Asia/Shanghai";
    std::string result(prefix);
    if (time.subseconds().count()) {
        char fraction[16];
        std::snprintf(fraction, sizeof(fraction), ".%06d", static_cast<int>(time.subseconds().count()));
        result += fraction;
    }
    return result + (beijing ? "+08:00" : "+00:00");
}

Window bounds(Moment moment) {
    const auto day = ch::floor<ch::days>(moment + beijing_offset) - beijing_offset;
    return {day + trading_window::standard_start, day + trading_window::standard_end};
}

trading_window::Window window_at(Moment moment, double budget) {
    static const Json years = Json::parse(guard_calendar).at("years");
    const auto result = trading_window::evaluate(years, moment + beijing_offset, budget);
    if (result.day == trading_window::DayStatus::unknown_year) {
        static std::mutex mutex;
        static std::set<int> seen;
        const auto year = ch::year_month_day(ch::floor<ch::days>(moment + beijing_offset)).year();
        const std::lock_guard lock(mutex);
        if (seen.insert(int(year)).second)
            std::cerr << "A-share calendar has no " << int(year) << " data; treating every weekday as a trading day\n";
    }
    return result;
}

double time_to_start(const Options& o, Moment moment) {
    if (!o.freeze) return 0;
    if (o.test_window) {
        const auto [start, end] = *o.test_window;
        return start <= moment && moment < end ? seconds(end - moment) : 0;
    }
    return window_at(moment).wait_seconds;
}

std::vector<fs::path> inherited_journals() {
    const auto text = environment("SIRUI_TRADING_EVENT_LOGS");
    if (text.empty()) return {};
    auto values = Json::parse(text).get<Args>();
    std::vector<fs::path> paths;
    for (const auto& value : values) paths.push_back(path_arg(value));
    return paths;
}

std::vector<std::pair<double, double>> pause_intervals(const std::vector<fs::path>& paths,
                                                       double end, bool confirmed) {
    std::vector<std::pair<double, double>> intervals;
    for (const auto& path : paths) {
        std::vector<Json> events;
        try { events = read_journal(path); }
        catch (const fs::filesystem_error&) { continue; }
        double opened = 0, limit = 0;
        bool open = false, request_ended = false;
        auto close = [&](double stop) {
            intervals.emplace_back(opened, std::max(opened, std::min(end, stop)));
            open = false;
        };
        for (const auto& event : events) {
            try {
                const auto stamp = checked_epoch(event);
                const auto kind = event.value("event", std::string{});
                if (kind == "freeze_requested") request_ended = false;
                if (kind == (confirmed ? "frozen" : "freeze_requested") && !(confirmed && request_ended)) {
                    const auto cap = cap_for(event, stamp);
                    if (open && !confirmed && stamp >= limit) close(limit);
                    if (!open) {
                        opened = stamp;
                        limit = std::max(stamp, cap);
                        open = true;
                    } else {
                        limit = std::min(limit, std::max(opened, cap));
                    }
                } else if (ending_event(kind)) {
                    request_ended = true;
                    if (open) close(confirmed ? stamp : std::min(stamp, limit));
                }
            } catch (const std::exception&) {
                continue;
            }
        }
        if (open) close(confirmed ? end : limit);
    }
    std::sort(intervals.begin(), intervals.end());
    std::vector<std::pair<double, double>> result;
    for (const auto& [start, stop] : intervals) {
        if (!result.empty() && start <= result.back().second)
            result.back().second = std::max(result.back().second, stop);
        else
            result.emplace_back(start, stop);
    }
    return result;
}

double active_clock(const std::vector<fs::path>& paths) {
    const auto monotonic = steady_seconds();
    double paused = 0;
    for (const auto& [start, stop] : pause_intervals(paths, epoch(now()))) paused += stop - start;
    return monotonic - paused;
}

Json trading_receipt(const Options& o, const fs::path& log, double wait,
                     const Json& backup, const Json& raw_wall) {
    Json spans = Json::array();
    Json events = Json::array();
    double total = 0;
    if (!log.empty()) {
        events = read_journal(log);
        for (const auto& [start, stop] : pause_intervals({log}, epoch(now()), true)) {
            total += stop - start;
            spans.push_back({{"start_epoch", start}, {"end_epoch", stop}, {"seconds", stop - start}});
        }
    }
    Json test = nullptr;
    if (o.test_window) test = {iso(o.test_window->first), iso(o.test_window->second)};
    return {{"policy", o.freeze ? "freeze" : "off"}, {"helper_python", nullptr},
            {"helper_binary", o.freeze ? Json(path_text(o.helper)) : Json(nullptr)},
            {"backup", backup}, {"test_skipped_timers", o.skip_timers},
            {"test_pause_grace_seconds", o.grace ? Json(*o.grace) : Json(nullptr)}, {"test_override", test},
            {"start_wait_seconds", wait}, {"freeze_intervals", spans}, {"frozen_seconds", total},
            {"active_wall_seconds", std::max(0.0, (raw_wall.is_number() ? raw_wall.get<double>() : 0) - total)},
            {"helper_event_log", log.empty() ? Json(nullptr) : Json(path_text(log))}, {"helper_events", events}};
}

std::string timer_name(const std::string& verb, const std::string& unit) {
    return "trading-" + verb + "-" + unit.substr(0, unit.size() - 6);
}

Args action_command(const Options& o, const std::string& verb, const std::string& unit,
                    const fs::path& log) {
    Args argv{path_text(o.helper), verb, "--unit", unit, "--log", path_text(log)};
    if (o.test_window) {
        const auto planned = verb == "freeze" ? o.test_window->first : o.test_window->second;
        argv.insert(argv.end(), {"--test-planned-at", iso(planned), "--test-drain-seconds",
            std::to_string(o.drain), "--test-planned-thaw-at", iso(o.test_window->second)});
    }
    if (o.grace) argv.insert(argv.end(), {"--test-pause-grace-seconds", std::to_string(*o.grace)});
    return argv;
}

Args timer_command(const Options& o, const std::string& verb, const std::string& unit,
                   const fs::path& log) {
    const auto action = action_command(o, verb, unit, log);
    const auto calendar = o.test_window
        ? iso(verb == "freeze" ? o.test_window->first : o.test_window->second, true, true)
        : verb == "freeze" ? "Mon..Fri 08:50:00 Asia/Shanghai" : "Mon..Fri 09:35:00 Asia/Shanghai";
    Args argv{"systemd-run", "--user", "--collect", "--unit=" + timer_name(verb, unit),
        "--on-calendar=" + calendar, "--timer-property=AccuracySec=1s",
        "--timer-property=RandomizedDelaySec=0", "--"};
    argv.insert(argv.end(), action.begin(), action.end());
    return argv;
}
}  // namespace guard
