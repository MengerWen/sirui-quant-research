#pragma once

#include "../../third_party/nlohmann-json/json.hpp"

#include <chrono>
#include <cstdio>
#include <stdexcept>
#include <string>

namespace trading_window {
using BeijingTime = std::chrono::sys_time<std::chrono::microseconds>;
enum class DayStatus : int { closed, trading, unknown_year };

inline DayStatus day_status(const nlohmann::json& years, std::chrono::sys_days day) {
    using namespace std::chrono;
    if (weekday(day) == Saturday || weekday(day) == Sunday) return DayStatus::closed;
    const year_month_day date(day);
    const auto year = years.find(std::to_string(int(date.year())));
    if (year == years.end()) return DayStatus::unknown_year;
    char buffer[32];
    std::snprintf(buffer, sizeof(buffer), "%04d-%02u-%02u",
                  int(date.year()), unsigned(date.month()), unsigned(date.day()));
    const std::string text(buffer);
    for (const auto& span : year->at("closed_ranges")) {
        if (span.at(0) <= text && text <= span.at(1)) return DayStatus::closed;
    }
    return DayStatus::trading;
}

struct Window {
    DayStatus day;
    double wait_seconds;
};

inline constexpr auto standard_start = std::chrono::hours(8) + std::chrono::minutes(50);
inline constexpr auto standard_end = std::chrono::hours(9) + std::chrono::minutes(35);

inline Window evaluate(const nlohmann::json& years, BeijingTime moment, double query_budget_seconds,
                       std::chrono::seconds start_time = standard_start,
                       std::chrono::seconds end_time = standard_end) {
    using namespace std::chrono;
    if (moment < sys_days(year(1) / January / 1) || moment >= sys_days(year(10000) / January / 1))
        throw std::invalid_argument("Beijing timestamp must be within years 1 to 9999");
    const auto day = floor<days>(moment);
    const auto status = day_status(years, day);
    if (start_time < seconds(0) || end_time >= days(1) || start_time > end_time)
        throw std::invalid_argument("trading window must fall within one Beijing calendar day");
    const auto start = day + start_time;
    const auto end = day + end_time;
    if (status != DayStatus::closed && ((start <= moment && moment < end)
            || (moment < start && duration<double>(start - moment).count() <= query_budget_seconds))) {
        return {status, duration<double>(end - moment).count()};
    }
    return {status, 0.0};
}
}  // namespace trading_window
