#include "doris_stream.hpp"

#include <algorithm>
#include <chrono>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <string_view>

namespace ds = sirui::doris_stream;
namespace ch = std::chrono;

namespace {

const ds::Codes sample_codes{"000001", "000002", "002594", "300001", "300002", "300750"};
const std::vector<std::string> tables{"order", "trade", "cancel"};

enum class ClockStatus { missing, other_day, before_event, equal_event, late, on_time };
constexpr auto second_ns = 1'000'000'000LL;

ClockStatus classify(std::int64_t event_ns, std::optional<std::int64_t> receipt_ns,
                     std::int64_t midnight, std::int64_t cutoff) {
    if (!receipt_ns) return ClockStatus::missing;
    if (*receipt_ns < midnight || *receipt_ns >= midnight + 86'400 * second_ns)
        return ClockStatus::other_day;
    if (*receipt_ns < event_ns) return ClockStatus::before_event;
    if (*receipt_ns == event_ns) return ClockStatus::equal_event;
    if (*receipt_ns >= cutoff) return ClockStatus::late;
    return ClockStatus::on_time;
}

struct ClockCounts {
    std::array<std::uint64_t, 6> counts{};

    void add(ClockStatus status) { ++counts.at(static_cast<std::size_t>(status)); }

    ds::Json json() const {
        return {{"missing", counts[0]}, {"other_day", counts[1]}, {"before_event", counts[2]},
                {"equal_event", counts[3]}, {"late", counts[4]}, {"same_day_positive_lag_before_cutoff", counts[5]}};
    }
};

ClockCounts count_clock(const ds::Table& rows, std::int64_t midnight) {
    const auto events = rows->GetColumnByName("data_time");
    const auto receipts = rows->GetColumnByName("received_time");
    if (!events || !receipts) throw std::runtime_error("missing clock projection");
    constexpr auto offset = (9 * 3600 + 35 * 60) * second_ns;
    arrow::TableBatchReader batches(*rows);
    ClockCounts result;
    for (;;) {
        std::shared_ptr<arrow::RecordBatch> batch;
        const auto status = batches.ReadNext(&batch);
        if (!status.ok()) throw std::runtime_error(status.ToString());
        if (!batch) break;
        const auto event = std::static_pointer_cast<arrow::TimestampArray>(batch->GetColumnByName("data_time"));
        const auto receipt =
            std::static_pointer_cast<arrow::TimestampArray>(batch->GetColumnByName("received_time"));
        for (std::int64_t row = 0; row < batch->num_rows(); ++row) {
            if (event->IsNull(row) || event->Value(row) < midnight || event->Value(row) >= midnight + offset)
                throw std::runtime_error("event time outside planned trading day and cutoff");
            result.add(classify(event->Value(row), receipt->IsNull(row) ? std::nullopt
                : std::optional(receipt->Value(row)), midnight, midnight + offset));
        }
    }
    return result;
}

std::string stratum(std::string_view date) {
    if (date >= "2024-07-01" && date <= "2025-09-30") return "dev_oof";
    if (date >= "2025-10-09" && date <= "2026-06-30") return "seen";
    if (date >= "2026-07-01" && date <= "2026-10-30") return "pressure";
    throw std::runtime_error("date outside the authorized research bands");
}

std::vector<ds::Plan> load_plans(const char* path) {
    std::ifstream input(path);
    const auto selection = ds::Json::parse(input);
    if (selection.at("schema") != "n5-stage2b-60day-selection-v1")
        throw std::runtime_error("unknown selection contract");
    std::set<std::string> allowed;
    std::map<std::string, int> counts;
    int t7_days = 0;
    for (const auto& row : selection.at("dates")) {
        const auto date = row.at("date").get<std::string>();
        const auto band = stratum(date);
        if (!allowed.insert(date).second || row.at("stratum") != band)
            throw std::runtime_error("incorrect or duplicate day in the selected bands");
        ++counts[band];
        t7_days += !row.at("t7").is_null();
    }
    if (counts != std::map<std::string, int>{{"dev_oof", 30}, {"seen", 18}, {"pressure", 12}} || t7_days != 24)
        throw std::runtime_error("selection must contain 30/18/12 dates including all 24 T7 dates");

    std::vector<ds::Plan> plans;
    auto audit_dates = selection.at("clock_audit_dates").get<std::vector<std::string>>();
    if (audit_dates.size() != 9)
        throw std::runtime_error("expected nine clock-audit dates");
    std::sort(audit_dates.begin(), audit_dates.end());
    for (const auto& date : audit_dates) {
        if (!allowed.erase(date)) throw std::runtime_error("audit date is absent from the whitelist or duplicated");
        ds::Json columns;
        ds::Json intervals;
        for (const auto& table : tables) {
            columns[table] = {"code", "data_time", "received_time"};
            intervals[table] = ds::Json::array({{
                {"start_inclusive", date + " 09:15:00"}, {"end_exclusive", date + " 09:35:00"}}});
        }
        plans.push_back(ds::Plan::from_json({{"date", date}, {"codes", sample_codes}, {"tables", tables},
            {"columns_by_table", columns}, {"data_time_intervals_by_table", intervals},
            {"adaptive_page_size", false}, {"code_range_max_gap", 1}, {"code_range_page_size", 2}}));
    }
    return plans;
}

std::int64_t midnight_ns(const std::string& date) {
    const auto day = ch::year(std::stoi(date.substr(0, 4))) / std::stoi(date.substr(5, 2))
        / std::stoi(date.substr(8, 2));
    return ch::duration_cast<ch::nanoseconds>(ch::sys_days(day).time_since_epoch()).count();
}

void audit(const ds::Plan& plan, const ds::Fetch& fetch, const ds::Options& options) {
    const auto midnight = midnight_ns(plan.date);
    const auto started = ch::steady_clock::now();
    auto observed = ds::Json::object();
    const auto metrics = ds::stream(plan, fetch, [&](const ds::Stock& stock) {
        for (const auto& [table, data] : stock.tables)
            observed[stock.code][table] = count_clock(data.table, midnight).json();
    }, options);
    std::cout << ds::Json{{"date", plan.date}, {"stratum", stratum(plan.date)},
        {"clock_counts", observed}, {"metrics", metrics.json()},
        {"wall_seconds", ch::duration<double>(ch::steady_clock::now() - started).count()}}.dump() << std::endl;
}

void self_test() {
    const auto cutoff = 345 * second_ns;
    const auto event = cutoff - 2;
    if (classify(event, std::nullopt, 0, cutoff) != ClockStatus::missing ||
        classify(event, 86'400 * second_ns, 0, cutoff) != ClockStatus::other_day ||
        classify(event, event - 1, 0, cutoff) != ClockStatus::before_event ||
        classify(event, event, 0, cutoff) != ClockStatus::equal_event ||
        classify(event, cutoff, 0, cutoff) != ClockStatus::late ||
        classify(event, cutoff - 1, 0, cutoff) != ClockStatus::on_time)
        throw std::runtime_error("clock boundary self-test failed");
}

}  // namespace

int main(int argc, char** argv) {
    try {
        self_test();
        if (argc == 2 && std::string_view(argv[1]) == "smoke") return 0;
        if (argc != 4) throw std::runtime_error("usage: stage2b_clock_audit plan|audit SELECTION CALENDAR");
        const std::string_view mode(argv[1]);
        const auto plans = load_plans(argv[2]);
        if (mode == "plan") {
            for (const auto& plan : plans)
                for (const auto& codes : plan.starting_pages())
                    for (const auto& table : plan.tables)
                        std::cout << ds::Query{plan.date, codes, table, plan.upper_bound}.sql() << '\n';
            return 0;
        }
        if (mode != "audit") throw std::runtime_error("unknown execution mode");
        std::ifstream cgroup("/proc/self/cgroup");
        std::string scope;
        std::getline(cgroup, scope);
        if (scope.find("/guard-n5-stage2b-clock-") == scope.npos || !scope.ends_with(".scope"))
            throw std::runtime_error("Doris clock audit requires the shared N5 project guard");
        ds::Options options;
        auto fetch = ds::doris_source(argv[3], options.query_workers, {});
        for (const auto& plan : plans) audit(plan, fetch, options);
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
