#include "../../third_party/nlohmann-json/json.hpp"
#include <algorithm>
#include <iostream>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

#ifdef _WIN32
#define SQL_API extern "C" __declspec(dllexport)
#else
#define SQL_API extern "C"
#endif
#define SQL_TEXT_(v) #v
#define SQL_TEXT(v) SQL_TEXT_(v)
using Json = nlohmann::json;
using Names = std::vector<std::string>;

namespace {
void require(bool condition, const char* message) {
    if (!condition) throw std::invalid_argument(message);
}
int number(const std::string& text, size_t start, size_t count) {
    int value = 0;
    for (size_t i = start; i < start + count; ++i) {
        char c = text.at(i);
        require(c >= '0' && c <= '9', "expected decimal digits");
        value = 10 * value + c - '0';
    }
    return value;
}
void validate_day(const std::string& day) {
    require(day.size() == 10 && day[4] == '-' && day[7] == '-', "invalid trading date");
    int year = number(day, 0, 4), month = number(day, 5, 2), date = number(day, 8, 2);
    const int days[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    require(year > 0 && month >= 1 && month <= 12, "invalid year or month");
    bool leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    require(date >= 1 && date <= days[month - 1] + (month == 2 && leap), "invalid day of month");
}
std::string timestamp(const Json& field, const std::string& day) {
    std::string t = field.get<std::string>();
    require(t.size() == 19 && t.compare(0, 10, day) == 0 && t[10] == ' ' && t[13] == ':' && t[16] == ':',
            "expected a timestamp on the trading date");
    require(number(t, 11, 2) <= 23 && number(t, 14, 2) <= 59 && number(t, 17, 2) <= 59, "invalid time");
    return t;
}
std::string stock(const Json& field) {
    auto code = field.get<std::string>();
    require(code.size() == 6, "expected a six-digit stock code");
    number(code, 0, 6);
    return code;
}
Names stocks(const Json& fields) {
    require(fields.is_array(), "stocks must be an array");
    Names result;
    std::set<std::string> seen;
    for (const auto& field : fields) {
        auto code = stock(field);
        if (seen.insert(code).second) result.push_back(code);
    }
    return result;
}
std::string join(const Names& parts, const std::string& separator, bool quoted = false) {
    std::string result;
    for (const auto& part : parts) {
        if (!result.empty()) result += separator;
        if (quoted) result.push_back('\'');
        result += part;
        if (quoted) result.push_back('\'');
    }
    return result;
}
const Names& columns_for(const std::string& table) {
    static const Names order{"seq","channel_no","code","qty","price","data_time","received_time","side","order_id","ord_type"};
    static const Names trade{"seq","channel_no","code","qty","price","data_time","received_time","side","bid_id","ask_id"};
    static const Names cancel{"seq","channel_no","code","qty","data_time","received_time","side","order_id"};
    if (table == "order") return order;
    if (table == "trade") return trade;
    if (table == "cancel") return cancel;
    throw std::invalid_argument("unsupported market data table");
}
bool snapshot_column(const std::string& name) {
    const auto letter = [](char c) {
        return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_';
    };
    return !name.empty() && letter(name.front())
        && std::all_of(name.begin() + 1, name.end(),
                       [&](char c) { return letter(c) || (c >= '0' && c <= '9'); });
}

std::string history_snapshot_sql(const Json& spec) {
    static const std::set<std::string> fields{"table", "date", "date_column", "columns", "code_range", "start", "end"};
    for (auto item = spec.begin(); item != spec.end(); ++item)
        require(fields.count(item.key()) != 0, "unknown historical snapshot field");
    const auto day = spec.at("date").get<std::string>();
    validate_day(day);
    const auto date_column = spec.at("date_column").get<std::string>();
    require(snapshot_column(date_column), "invalid snapshot date column");
    auto columns = spec.at("columns").get<Names>();
    require(!columns.empty(), "expected historical snapshot columns");
    for (auto& column : columns) {
        require(snapshot_column(column), "invalid snapshot column");
        column = '`' + column + '`';
    }
    const auto& range = spec.at("code_range");
    require(range.is_array() && range.size() == 2, "invalid snapshot stock range");
    const auto first = stock(range[0]), last = stock(range[1]);
    require(first <= last, "invalid snapshot stock range");
    const auto start = timestamp(spec.at("start"), day), end = timestamp(spec.at("end"), day);
    require(start < end, "invalid historical snapshot time interval");
    const auto mdtime = [](const std::string& time) {
        return std::to_string((number(time, 11, 2) * 10000 + number(time, 14, 2) * 100
                               + number(time, 17, 2)) * 1000);
    };
    return "SELECT " + join(columns, ",") + " FROM l2.official_snapshot_history_raw WHERE `"
        + date_column + "` = '" + day + "' AND nescsecurityid >= '" + first
        + ".SH' AND nescsecurityid <= '" + last + ".SH' AND mdtime >= "
        + mdtime(start) + " AND mdtime < " + mdtime(end);
}

std::string time_filter(const Json& spec, const std::string& day, const std::string& clock) {
    auto intervals = spec.value("data_time_intervals", Json::array());
    require(intervals.is_array(), "time intervals must be an array");
    if (spec.contains("data_time_upper_bound") && !spec.at("data_time_upper_bound").is_null()) {
        require(intervals.empty(), "pass intervals or one upper bound");
        intervals.push_back({{"start_inclusive", nullptr}, {"end_exclusive", spec.at("data_time_upper_bound")}});
    }
    Names predicates;
    std::string previous;
    for (const auto& interval : intervals) {
        std::string end = timestamp(interval.at("end_exclusive"), day);
        auto& from = interval.at("start_inclusive");
        if (from.is_null()) {
            require(previous.empty(), "only the first interval can have an open start");
            predicates.push_back(clock + " < '" + end + "'");
        } else {
            auto start = timestamp(from, day);
            require(start < end && start >= previous, "invalid or overlapping time intervals");
            predicates.push_back("(" + clock + " >= '" + start + "' AND " + clock + " < '" + end + "')");
        }
        previous = end;
    }
    return predicates.empty() ? "" : "(" + join(predicates, " OR ") + ")";
}
std::string select_sql(const Json& spec) {
    require(spec.is_object(), "expected a query specification");
    if (spec.at("table") == "official_snapshot_history_raw") return history_snapshot_sql(spec);
    static const std::set<std::string> fields{"date","table","columns","codes","priority_codes","code_range",
        "order_by_code_only","data_time_intervals","data_time_upper_bound"};
    for (auto it = spec.begin(); it != spec.end(); ++it) require(fields.count(it.key()) != 0, "unknown query field");
    auto day = spec.at("date").get<std::string>();
    validate_day(day);
    auto table = spec.at("table").get<std::string>();
    const bool snapshot = table == "snapshot";
    const bool range = spec.contains("code_range") && !spec.at("code_range").is_null();
    require(!snapshot || range, "snapshot projection requires a stock range");
    static const Names no_default_projection;
    const auto& allowed = snapshot ? no_default_projection : columns_for(table);
    auto columns = spec.value("columns", allowed);
    require(!columns.empty() && std::set<std::string>(columns.begin(),columns.end()).size() == columns.size(),
            "expected unique explicit columns");
    for (auto& column : columns) {
        if (snapshot) {
            require(snapshot_column(column), "invalid snapshot column");
            if (column == "data_time") column = "source_event_time";
        } else {
            require(std::find(allowed.begin(), allowed.end(), column) != allowed.end(), "unsupported column");
        }
    }
    Names clauses{"date = '" + day + "'"};
    auto time = time_filter(spec, day, snapshot ? "source_event_time" : "data_time");
    if (!time.empty()) clauses.push_back(time);
    Names codes;
    if (!spec.at("codes").is_null()) {
        codes = stocks(spec.at("codes"));
        require(!codes.empty(), "explicit stock universe is empty");
    }
    auto priority = stocks(spec.value("priority_codes",Json::array()));
    std::sort(priority.begin(),priority.end());
    for (const auto& code : priority)
        require(std::find(codes.begin(),codes.end(),code) != codes.end(), "priority stock outside universe");
    std::string order_by = spec.value("order_by_code_only",false) ? "code" : "code, channel_no, seq";
    if (range) {
        const auto& bounds = spec.at("code_range");
        require(bounds.is_array() && bounds.size() == 2 && !codes.empty() && priority.empty(), "invalid stock range");
        auto first = stock(bounds[0]), last = stock(bounds[1]);
        require(std::all_of(codes.begin(),codes.end(),[&](const auto& c){ return first <= c && c <= last; }),
                "stock outside query range");
        clauses.push_back("code >= '" + first + "' AND code <= '" + last + "'");
    } else if (codes.size() == 1) {
        clauses.push_back("code = '" + codes.front() + "'");
    } else if (!codes.empty()) {
        clauses.push_back("code IN (" + join(codes,", ",true) + ")");
    }
    if (!priority.empty())
        order_by = "CASE WHEN code IN (" + join(priority,", ",true) + ") THEN 0 ELSE 1 END, code, channel_no, seq";
    return "SELECT " + join(columns,", ") + "\nFROM " + (table == "order" ? "`order`" : table)
        + "\nWHERE " + join(clauses," AND ") + (range ? ";" : "\nORDER BY " + order_by + ";");
}
}

SQL_API const char* doris_sql_source() noexcept { return SQL_TEXT(DORIS_SQL_SOURCE_HASH); }

SQL_API const char* doris_sql_json_source() noexcept { return SQL_TEXT(DORIS_SQL_JSON_HASH); }

// The caller copies the result before the next call on this thread.
SQL_API const char* doris_select(const char* data, size_t size, int* status) noexcept {
    thread_local std::string result;
    if (!data || !status) return nullptr;
    try {
        result = select_sql(Json::parse(data, data + size));
        *status = 0;
        return result.c_str();
    } catch (const std::exception& e) {
        *status = 1;
        try { result = e.what(); return result.c_str(); } catch (...) { return nullptr; }
    } catch (...) { *status = 1; return nullptr; }
}

#ifdef DORIS_SQL_CLI
int main() {
    try {
        std::string line;
        while (std::getline(std::cin,line)) std::cout << Json(select_sql(Json::parse(line))).dump() << '\n';
        return std::cin.bad() ? 1 : 0;
    } catch (const std::exception& e) { std::cerr << e.what() << '\n'; return 1; }
}
#endif
