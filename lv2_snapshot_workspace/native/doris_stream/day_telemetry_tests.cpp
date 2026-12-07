#include "day_telemetry.hpp"
#include "internal.hpp"

#include <iostream>
#include <optional>

namespace ds = sirui::doris_stream;

namespace {
void require(bool value, const char* error) { if (!value) throw std::runtime_error(error); }
using Times = std::vector<std::optional<std::string>>;

std::shared_ptr<arrow::Array> values(const Times& times) {
    arrow::TimestampBuilder builder(arrow::timestamp(arrow::TimeUnit::NANO), arrow::default_memory_pool());
    for (const auto& time : times) {
        if (time) ds::detail::check(builder.Append(ds::detail::timestamp_ns(*time)));
        else ds::detail::check(builder.AppendNull());
    }
    return ds::detail::value(builder.Finish());
}

ds::Table clocks(const std::vector<Times>& event, const std::vector<Times>& received) {
    arrow::ArrayVector e, r;
    for (const auto& chunk : event) e.push_back(values(chunk));
    for (const auto& chunk : received) r.push_back(values(chunk));
    return arrow::Table::Make(ds::schema_for({"data_time", "received_time"}),
        std::vector<std::shared_ptr<arrow::ChunkedArray>>{std::make_shared<arrow::ChunkedArray>(e),
            std::make_shared<arrow::ChunkedArray>(r)});
}

void plan_contract() {
    const auto plan = ds::day_telemetry_plan("2024-10-08");
    require(plan.codes.size() == 27999 && plan.blocks().size() == 4 && plan.adaptive && plan.width == 80,
        "full code ranges differ");
    require(plan.tables.size() == 3, "full table projection missing");
    std::size_t codes = 0;
    for (const auto& block : plan.starting_pages()) {
        codes += block.size();
        for (const auto& table : plan.tables) {
            require(table.columns == ds::detail::default_columns(table.name), "default full projection changed");
            const auto sql = ds::Query{plan.date, block, table, plan.upper_bound}.sql();
            require(sql.find("ORDER BY") == sql.npos && sql.find("OFFSET") == sql.npos && sql.find("SELECT *") == sql.npos &&
                sql.find("date = '2024-10-08'") != sql.npos && sql.find("code >=") != sql.npos &&
                sql.find("data_time >= '2024-10-08 09:15:00'") != sql.npos &&
                sql.find("data_time < '2024-10-08 15:00:01'") != sql.npos, "noncompliant day SQL");
        }
    }
    require(codes == plan.codes.size(), "plan lost code coverage");
    bool rejected = false;
    try { ds::day_telemetry_plan("2025-10-01"); }
    catch (const std::invalid_argument&) { rejected = true; }
    require(rejected, "non-Dev date accepted");
}

void stream_contract() {
    const std::string day = "2024-10-08";
    const auto plan = ds::Plan::from_json({{"date", day}, {"codes", {"000001", "000002", "600000"}},
        {"adaptive_page_size", false}});
    ds::DayTelemetry consumer(day);
    auto table = clocks({{day + " 09:15:00", day + " 09:30:00", day + " 10:00:00"},
                         {}, {day + " 15:00:00", day + " 15:00:00.000001", day + " 11:00:00", day + " 09:30:00"}},
        {{day + " 09:15:00"}, {day + " 09:30:00.001", std::nullopt, day + " 15:00:01",
            day + " 15:00:00.000001", day + " 10:59:59", "2024-10-09 09:30:00"}});
    const ds::Fetch fetch = [&](const ds::Query& q, const ds::Options&, ds::Metrics& m) {
        ++m.queries;
        if (q.table.name == "order" && q.codes.size() > 1) {
            m.bytes += 123; m.read_rows += 9;
            return ds::ReadResult{ds::ReadState::budget, {}, {}};
        }
        ds::ReadResult r;
        for (const auto& code : q.codes) {
            if (code == "000002" || q.table.name != "order") continue;
            r.stocks.emplace(code, ds::StockTable{table, {}, false, false});
            m.read_rows += 7; m.retained_rows += 7; m.bytes += 700;
        }
        return r;
    };
    ds::Options options;
    options.query_observer = [&](const ds::Query& q, const ds::Metrics& m, bool split) { consumer.observe_query(q, m, split); };
    const auto metrics = ds::stream(plan, fetch, [&](const ds::Stock& stock) { consumer.consume(stock); }, options);
    const auto json = consumer.finish(metrics);
    require(json.at("complete") == true && json.at("rows") == 12 && json.at("scanned_rows") == 14, "row counts differ");
    require(metrics.queries == 8 && metrics.splits == 1 && json.at("sql_budget_splits") == 1 && metrics.bytes == 1523,
        "budget attempt accounting differs");
    auto sh = json.at("markets").at("XSHG").at("tables").at("order");
    auto sz = json.at("markets").at("XSHE").at("tables").at("order");
    require(sz.at("query").at("metrics").at("bytes_read") == 823 && sh.at("query").at("metrics").at("bytes_read") == 700,
        "market wire accounting differs");
    for (const auto& stats : {sh.at("clock"), sz.at("clock")}) {
        require(stats.at("received_null") == 1 && stats.at("received_other_day") == 1 &&
            stats.at("received_before_event") == 1 && stats.at("received_equal_event") == 1 &&
            stats.at("received_same_day_causal") == 3 && stats.at("received_in_window_causal") == 2 &&
            stats.at("event_outside_window") == 1 && stats.at("populated_stocks") == 1, "clock categories differ");
        require(stats.at("same_day_causal_latency_quantile_bounds_ns").at("p50").at("upper_ns") == 1000000 &&
            stats.at("same_day_causal_latency_quantile_bounds_ns").at("p99").at("upper_ns") == 1000000000,
            "bounded clock histogram differs");
    }
    const auto output = json.dump();
    require(output.find("\"000001\"") == output.npos && output.find("\"600000\"") == output.npos &&
        output.find("09:30:00.001") == output.npos, "telemetry leaked row identity or timestamp");
}
}

int main() {
    try { plan_contract(); stream_contract(); }
    catch (const std::exception& e) { std::cerr << e.what() << '\n'; return 1; }
}
