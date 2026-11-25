#include "internal.hpp"

#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstdio>

extern "C" const char* doris_select(const char*, std::size_t, int*) noexcept;

namespace sirui::doris_stream {
namespace {
unsigned number(std::string_view text) {
    unsigned result{};
    const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), result);
    if (error != std::errc{} || end != text.data() + text.size())
        throw std::invalid_argument("expected a decimal date, time or stock component");
    return result;
}

Codes codes_from(const Json& values) {
    auto codes = values.get<Codes>();
    Codes unique;
    std::set<std::string> seen;
    for (const auto& code : codes) {
        if (code.size() != 6 || code.find_first_not_of("0123456789") != code.npos)
            throw std::invalid_argument("stock codes must have exactly six digits");
        if (seen.insert(code).second) unique.push_back(code);
    }
    return unique;
}

std::size_t positive(const Json& object, const char* key, std::size_t fallback, std::size_t maximum) {
    if (!object.contains(key)) return fallback;
    const auto& item = object.at(key);
    if (!item.is_number_integer() || item < 1 || item > maximum)
        throw std::invalid_argument(std::string("invalid paging option ") + key);
    return item.get<std::size_t>();
}
}

namespace detail {
double density_weight(const Plan& plan, const std::string& code) {
    if (const auto count = plan.l1_trade_counts.find(code); count != plan.l1_trade_counts.end())
        return 1.0 + static_cast<double>(count->second);
    if (const auto workload = plan.workload.find(code); workload != plan.workload.end())
        return 1.0 + workload->second;
    return 1.0;
}

std::size_t weighted_width(const Plan& plan, const Codes& codes, std::size_t offset,
                           std::size_t count, std::uint64_t budget) {
    constexpr std::uint64_t minimum_stock_workload = 2'000;
    auto rows = std::max(plan.l1_trade_counts.at(codes.at(offset)), minimum_stock_workload);
    std::size_t width = 1;
    while (width < count && rows < budget) {
        const auto next = std::max(plan.l1_trade_counts.at(codes.at(offset + width)), minimum_stock_workload);
        if (next > budget - rows) break;
        rows += next;
        ++width;
    }
    return width;
}

const std::vector<std::string>& default_columns(const std::string& table) {
    static const std::map<std::string, std::vector<std::string>> columns{
        {"order", {"seq","channel_no","code","qty","price","data_time","received_time","side","order_id","ord_type"}},
        {"trade", {"seq","channel_no","code","qty","price","data_time","received_time","side","bid_id","ask_id"}},
        {"cancel", {"seq","channel_no","code","qty","data_time","received_time","side","order_id"}},
    };
    const auto found = columns.find(table);
    if (found == columns.end()) throw std::invalid_argument("unsupported research table " + table);
    return found->second;
}

std::int64_t timestamp_ns(std::string_view text) {
    if (text.size() != 10 && (text.size() < 19 || text.size() > 29))
        throw std::invalid_argument("invalid date or timestamp length");
    if (text[4] != '-' || text[7] != '-')
        throw std::invalid_argument("invalid date separators");
    const auto view = text;
    unsigned hour = 0, minute = 0, second = 0;
    std::int64_t fraction = 0;
    if (text.size() > 10) {
        if ((text[10] != ' ' && text[10] != 'T') || text[13] != ':' || text[16] != ':')
            throw std::invalid_argument("invalid timestamp separators");
        hour = number(view.substr(11, 2));
        minute = number(view.substr(14, 2));
        second = number(view.substr(17, 2));
        if (text.size() > 19) {
            if (text[19] != '.' || text.size() == 20) throw std::invalid_argument("invalid subsecond timestamp");
            fraction = number(view.substr(20));
            for (std::size_t i = text.size(); i < 29; ++i) fraction *= 10;
        }
    }
    return timestamp_ns(number(view.substr(0, 4)), number(view.substr(5, 2)), number(view.substr(8, 2)),
        hour, minute, second, fraction);
}

std::int64_t timestamp_ns(unsigned y, unsigned m, unsigned d, unsigned hour, unsigned minute,
    unsigned second, std::int64_t fraction) {
    using namespace std::chrono;
    const year_month_day day{year(static_cast<int>(y)), month(m), std::chrono::day(d)};
    constexpr auto unit = 1'000'000'000LL;
    if (!day.ok()) throw std::invalid_argument("invalid calendar date");
    if (hour > 23 || minute > 59 || second > 59 || fraction < 0 || fraction >= unit)
        throw std::invalid_argument("invalid timestamp clock");
    const auto date = duration_cast<seconds>(sys_days(day).time_since_epoch());
    const auto whole = (date + hours(hour) + minutes(minute) + seconds(second)).count();
    if (whole < std::numeric_limits<std::int64_t>::min() / unit
            || whole > (std::numeric_limits<std::int64_t>::max() - fraction) / unit)
        throw std::invalid_argument("timestamp outside the nanosecond range");
    return whole * unit + fraction;
}

std::string timestamp_text(std::int64_t ns) {
    using namespace std::chrono;
    const sys_seconds point{duration_cast<seconds>(nanoseconds(ns))};
    const auto midnight = floor<days>(point);
    const year_month_day day(midnight);
    const hh_mm_ss time(point - midnight);
    char buffer[32];
    std::snprintf(buffer, sizeof(buffer), "%04d-%02u-%02u %02d:%02d:%02d",
        int(day.year()), unsigned(day.month()), unsigned(day.day()),
        int(time.hours().count()), int(time.minutes().count()), int(time.seconds().count()));
    return buffer;
}

std::pair<Query, Query> bisect(const Query& page) {
    Query left = page, right = page;
    if (page.codes.size() > 1) {
        const auto pivot = page.codes.begin() + page.codes.size() / 2;
        left.codes.assign(page.codes.begin(), pivot);
        right.codes.assign(pivot, page.codes.end());
    } else if (page.table.intervals.size() > 1) {
        const auto& times = page.table.intervals;
        const auto pivot = times.begin() + times.size() / 2;
        left.table.intervals = Json::array();
        right.table.intervals = Json::array();
        for (auto it = times.begin(); it != times.end(); ++it)
            (it < pivot ? left : right).table.intervals.push_back(*it);
    } else {
        if (page.table.intervals.empty())
            throw std::runtime_error("single-stock page " + page.codes.front() +
                " exceeds budget; use explicit shorter data_time intervals");
        const auto& interval = page.table.intervals.front();
        const auto& start = interval.at("start_inclusive");
        const auto& end = interval.at("end_exclusive");
        const auto end_ns = timestamp_ns(end.get<std::string>());
        constexpr auto second = 1'000'000'000LL;
        const auto auction = timestamp_ns(page.date + " 09:15:00");
        const auto floor = start.is_null() ? (end_ns - auction >= 2 * second ? auction : timestamp_ns(page.date))
                                            : timestamp_ns(start.get<std::string>());
        const auto seconds = (end_ns - floor) / second;
        if (seconds < 2)
            throw std::runtime_error("single-stock minimum time interval exceeds budget");
        const auto boundary = timestamp_text(floor + (seconds / 2) * second);
        left.table.intervals = Json::array({{{"start_inclusive", start}, {"end_exclusive", boundary}}});
        right.table.intervals = Json::array({{{"start_inclusive", boundary}, {"end_exclusive", end}}});
    }
    return {std::move(left), std::move(right)};
}
}

Json Query::spec() const {
    if (codes.empty()) throw std::invalid_argument("range query requires an explicit universe");
    return {{"date", date}, {"codes", codes}, {"table", table.name}, {"columns", table.columns},
            {"code_range", {codes.front(), codes.back()}}, {"data_time_intervals", table.intervals},
            {"data_time_upper_bound", upper_bound ? Json(*upper_bound) : Json(nullptr)}};
}

std::string Query::sql() const {
    const auto encoded = spec().dump();
    int status{};
    const auto* sql = doris_select(encoded.data(), encoded.size(), &status);
    if (!sql || status) throw std::invalid_argument(sql ? sql : "failed to render SQL");
    return sql;
}

Plan Plan::from_json(const Json& value) {
    const std::set<std::string> keys{"date", "codes", "tables", "columns_by_table",
        "data_time_intervals_by_table", "data_time_upper_bound", "code_range_page_size",
        "code_range_max_gap", "adaptive_page_size", "range_priority_codes",
        "workload_by_code", "workload_target", "l1_trade_counts", "l1_page_budgets"};
    for (const auto& [key, item] : value.items())
        if (!keys.count(key)) throw std::invalid_argument("unknown plan key " + key);
    Plan plan;
    plan.date = value.at("date").get<std::string>();
    plan.codes = codes_from(value.at("codes"));
    if (plan.codes.empty()) throw std::invalid_argument("empty stock universe");
    std::sort(plan.codes.begin(), plan.codes.end());
    plan.priority = codes_from(value.value("range_priority_codes", Json::array()));
    for (const auto& code : plan.priority)
        if (!std::binary_search(plan.codes.begin(), plan.codes.end(), code))
            throw std::invalid_argument("priority code outside universe");
    plan.width = positive(value, "code_range_page_size", 80, 1'000'000);
    plan.max_gap = static_cast<unsigned>(positive(value, "code_range_max_gap", 1000, 1000));
    plan.adaptive = value.value("adaptive_page_size", true);
    plan.workload = value.value("workload_by_code", std::map<std::string, double>{});
    plan.workload_target = value.value("workload_target", 1.0);
    if (!plan.workload.empty() && (!plan.adaptive || !std::isfinite(plan.workload_target) || plan.workload_target <= 0))
        throw std::invalid_argument("invalid adaptive workload target");
    for (const auto& [code, cost] : plan.workload)
        if (!std::binary_search(plan.codes.begin(), plan.codes.end(), code) || !std::isfinite(cost) || cost < 0)
            throw std::invalid_argument("invalid adaptive workload hint");
    if (value.contains("data_time_upper_bound") && !value.at("data_time_upper_bound").is_null())
        plan.upper_bound = value.at("data_time_upper_bound").get<std::string>();
    const auto columns = value.value("columns_by_table", Json::object());
    const auto times = value.value("data_time_intervals_by_table", Json::object());
    if (!columns.is_object() || !times.is_object() || (plan.upper_bound && !times.empty()))
        throw std::invalid_argument("invalid table projections or conflicting time bounds");
    const auto tables = value.value("tables", std::vector<std::string>{"order", "trade", "cancel"});
    const std::set<std::string> planned(tables.begin(), tables.end());
    if (planned.empty()) throw std::invalid_argument("empty table selection");
    for (const auto* mapping : {&columns, &times})
        for (const auto& [table, item] : mapping->items())
            if (!planned.count(table)) throw std::invalid_argument("configuration outside planned tables");
    if (value.contains("l1_trade_counts")) {
        const auto& counts = value.at("l1_trade_counts");
        if (!counts.is_object() || counts.size() != plan.codes.size() || !plan.workload.empty())
            throw std::invalid_argument("L1 counts require exact coverage and a single workload model");
        for (const auto& code : plan.codes) {
            const auto& count = counts.at(code);
            if (!count.is_number_integer() || count < 0 || count > UINT32_MAX)
                throw std::invalid_argument("invalid L1 daily trade count");
            plan.l1_trade_counts.emplace(code, count.get<std::uint64_t>());
        }
        const auto budgets = value.value("l1_page_budgets", Json::object());
        if (!budgets.is_object()) throw std::invalid_argument("invalid L1 page budget mapping");
        for (const auto& [table, item] : budgets.items())
            if (!planned.count(table)) throw std::invalid_argument("L1 budget outside planned tables");
        const std::map<std::string, std::uint64_t> defaults{{"order", 520'000}, {"trade", 885'000}, {"cancel", 1'750'000}};
        for (const auto& table : planned)
            plan.l1_page_budgets.emplace(table, positive(budgets, table.c_str(), defaults.at(table), UINT32_MAX));
    } else if (value.contains("l1_page_budgets")) {
        throw std::invalid_argument("L1 page budgets require L1 daily trade counts");
    }
    std::set<std::string> seen;
    for (const auto& table : tables) {
        if (!seen.insert(table).second) continue;
        auto names = columns.value(table, detail::default_columns(table));
        if (std::find(names.begin(), names.end(), "code") == names.end())
            throw std::invalid_argument("projected query requires code");
        plan.tables.push_back({table, std::move(names), times.value(table, Json::array())});
        Query{plan.date, {plan.codes.front()}, plan.tables.back(), plan.upper_bound}.sql();
    }
    return plan;
}

std::vector<Codes> Plan::blocks() const {
    std::vector<Codes> result;
    for (const auto& code : priority) result.push_back({code});
    const std::set<std::string> prioritized(priority.begin(), priority.end());
    Codes block;
    for (const auto& code : codes) {
        const bool priority_code = prioritized.count(code) != 0;
        if (!block.empty() && (priority_code || number(code) - number(block.back()) > max_gap)) {
            result.push_back(std::move(block));
            block.clear();
        }
        if (!priority_code) block.push_back(code);
    }
    if (!block.empty()) result.push_back(std::move(block));
    return result;
}

std::vector<Codes> Plan::starting_pages() const {
    std::vector<Codes> pages;
    for (const auto& block : blocks()) {
        for (std::size_t start = 0; start < block.size();) {
            auto count = std::min(width, block.size() - start);
            if (!l1_trade_counts.empty())
                count = detail::weighted_width(*this, block, start, std::min<std::size_t>(64, count), 2'400'000);
            pages.emplace_back(block.begin() + start, block.begin() + start + count);
            start += count;
        }
    }
    return pages;
}

std::vector<Codes> Plan::table_pages(const Codes& stocks, const std::string& table) const {
    if (l1_trade_counts.empty()) return {stocks};
    std::vector<Codes> pages;
    for (std::size_t start = 0; start < stocks.size();) {
        const auto width = detail::weighted_width(*this, stocks, start, stocks.size() - start, l1_page_budgets.at(table));
        pages.emplace_back(stocks.begin() + start, stocks.begin() + start + width);
        start += width;
    }
    return pages;
}

}
