#include "day_telemetry.hpp"
#include "internal.hpp"

#include <algorithm>
#include <cstdio>
#include <stdexcept>

namespace sirui::doris_stream {
namespace {
using Clock = std::chrono::steady_clock;
constexpr std::int64_t second = 1'000'000'000;
constexpr std::int64_t day_ns = 86'400 * second;
constexpr std::array<const char*, 3> tables{"order", "trade", "cancel"};
// Same exchange context as formal SSE; ChiNext 30xxxx per SZSE code table.
constexpr std::array<std::pair<int, int>, 4> ranges{{
    {1, 9999}, {300000, 309999}, {600000, 605999}, {688000, 689999}}};

unsigned market(std::string_view code) {
    if (code.size() != 6 || code.find_first_not_of("0123456789") != code.npos)
        throw std::invalid_argument("unexpected telemetry market code");
    if (code[0] == '0' || code.starts_with("30")) return 0;
    if (code[0] == '6') return 1;
    throw std::invalid_argument("unexpected telemetry market code");
}

unsigned table_index(std::string_view name) {
    for (unsigned i = 0; i < tables.size(); ++i) if (name == tables[i]) return i;
    throw std::invalid_argument("unexpected telemetry table");
}

// Inclusive upper bounds (ns), fixed and bounded regardless of input size.
constexpr std::array<std::int64_t, 23> limits{
    0, 1'000, 10'000, 100'000, 1'000'000, 2'000'000, 5'000'000, 10'000'000,
    20'000'000, 50'000'000, 100'000'000, 200'000'000, 500'000'000, second,
    2 * second, 5 * second, 10 * second, 30 * second, 60 * second, 300 * second,
    900 * second, 3600 * second, day_ns};

struct ClockStats {
    std::uint64_t scanned = 0, rows = 0, event_null = 0, event_outside_window = 0;
    std::uint64_t received_null = 0, received_other_day = 0, received_before_event = 0;
    std::uint64_t received_equal_event = 0, same_day_causal = 0, received_in_window_causal = 0;
    std::uint64_t populated_stocks = 0;
    std::array<std::uint64_t, limits.size()> histogram{};

    void add(const ClockStats& c) {
        scanned += c.scanned; rows += c.rows; event_null += c.event_null;
        event_outside_window += c.event_outside_window; received_null += c.received_null;
        received_other_day += c.received_other_day; received_before_event += c.received_before_event;
        received_equal_event += c.received_equal_event; same_day_causal += c.same_day_causal;
        received_in_window_causal += c.received_in_window_causal; populated_stocks += c.populated_stocks;
        for (std::size_t i = 0; i < histogram.size(); ++i) histogram[i] += c.histogram[i];
    }

    void sample(bool e_null, std::int64_t e, bool r_null, std::int64_t r,
                std::int64_t midnight, std::int64_t start, std::int64_t end) {
        ++scanned;
        if (e_null) { ++event_null; return; }
        if (e < start || e > end) { ++event_outside_window; return; }
        ++rows;
        if (r_null) { ++received_null; return; }
        if (r == e) ++received_equal_event;
        if (r < e) ++received_before_event;
        if (r < midnight || r >= midnight + day_ns) { ++received_other_day; return; }
        if (r < e) return;
        ++same_day_causal;
        if (r <= end) ++received_in_window_causal;
        const auto i = std::lower_bound(limits.begin(), limits.end(), r - e) - limits.begin();
        ++histogram.at(i);
    }

    Json json() const {
        Json quantiles = Json::object();
        for (const auto [label, percentage] : {std::pair{"p50", 50U}, {"p90", 90U}, {"p95", 95U}, {"p99", 99U}}) {
            quantiles[label] = nullptr;
            if (!same_day_causal) continue;
            const auto rank = (same_day_causal / 100) * percentage +
                ((same_day_causal % 100) * percentage + 99) / 100;
            std::uint64_t cumulative = 0;
            for (std::size_t i = 0; i < histogram.size(); ++i) {
                cumulative += histogram[i];
                if (cumulative >= rank) {
                    quantiles[label] = {{"lower_ns", i ? limits[i - 1] : 0}, {"upper_ns", limits[i]}};
                    break;
                }
            }
        }
        const auto fraction = [this](std::uint64_t n) -> Json {
            return rows ? Json(static_cast<double>(n) / rows) : Json(nullptr);
        };
        return {{"scanned_rows", scanned}, {"rows", rows}, {"populated_stocks", populated_stocks},
            {"event_null", event_null}, {"event_outside_window", event_outside_window},
            {"received_null", received_null}, {"received_other_day", received_other_day},
            {"received_before_event", received_before_event}, {"received_equal_event", received_equal_event},
            {"received_non_null_fraction", fraction(rows - received_null)},
            {"received_same_day_causal", same_day_causal}, {"received_same_day_causal_fraction", fraction(same_day_causal)},
            {"received_in_window_causal", received_in_window_causal},
            {"received_in_window_causal_fraction", fraction(received_in_window_causal)},
            {"latency_hist_inclusive_upper_ns", limits}, {"latency_hist_counts", histogram},
            {"same_day_causal_latency_quantile_bounds_ns", quantiles}};
    }
};

struct QueryStats {
    Metrics metrics;
    std::uint64_t tasks = 0, width_sum = 0, min_width = 0, max_width = 0;

    void add(const Query& query, const Metrics& m, bool split) {
        metrics.add(m);
        metrics.splits += split;
        const auto w = static_cast<std::uint64_t>(query.codes.size());
        ++tasks;
        width_sum += w;
        if (!min_width || w < min_width) min_width = w;
        max_width = std::max(max_width, w);
    }

    void add(const QueryStats& q) {
        metrics.add(q.metrics);
        tasks += q.tasks; width_sum += q.width_sum;
        if (q.min_width && (!min_width || q.min_width < min_width)) min_width = q.min_width;
        max_width = std::max(max_width, q.max_width);
    }

    Json json() const {
        return {{"metrics", metrics.json()}, {"query_tasks", tasks},
            {"code_width_min", min_width}, {"code_width_max", max_width},
            {"code_width_mean", tasks ? Json(static_cast<double>(width_sum) / tasks) : Json(nullptr)}};
    }
};

void accumulate(const Table& table, ClockStats& stats, std::int64_t midnight,
                std::int64_t start, std::int64_t end) {
    if (!table) throw std::invalid_argument("missing telemetry table object");
    if (!table->num_rows()) return;
    const auto e = table->GetColumnByName("data_time");
    const auto r = table->GetColumnByName("received_time");
    if (!e || !r || !e->type()->Equals(arrow::timestamp(arrow::TimeUnit::NANO)) ||
            !r->type()->Equals(e->type()) || e->length() != r->length())
        throw std::invalid_argument("unexpected telemetry clock schema");
    int ei = 0, ri = 0;
    std::int64_t eo = 0, ro = 0, remaining = e->length();
    const auto prior = stats.rows;
    // Walk aligned spans without copying/combining Arrow chunks.
    while (remaining) {
        const auto& ec = static_cast<const arrow::TimestampArray&>(*e->chunk(ei));
        const auto& rc = static_cast<const arrow::TimestampArray&>(*r->chunk(ri));
        const auto count = std::min(ec.length() - eo, rc.length() - ro);
        for (std::int64_t j = 0; j < count; ++j) {
            const bool en = ec.IsNull(eo + j), rn = rc.IsNull(ro + j);
            stats.sample(en, en ? 0 : ec.Value(eo + j), rn, rn ? 0 : rc.Value(ro + j), midnight, start, end);
        }
        eo += count; ro += count; remaining -= count;
        if (eo == ec.length()) { ++ei; eo = 0; }
        if (ro == rc.length()) { ++ri; ro = 0; }
    }
    stats.populated_stocks += stats.rows > prior;
}
}

Plan day_telemetry_plan(const std::string& day) {
    // Also validates the date via the shared timestamp and SQL renderers.
    if (day.size() != 10 || day > "2025-09-30") throw std::invalid_argument("day must be Dev-only");
    detail::timestamp_ns(day);
    Codes codes;
    for (const auto [lo, hi] : ranges) for (int code = lo; code <= hi; ++code) {
        char value[7];
        std::snprintf(value, sizeof(value), "%06d", code);
        codes.emplace_back(value);
    }
    Json intervals = Json::object();
    for (const auto* name : tables) intervals[name] = Json::array({
        {{"start_inclusive", day + " 09:15:00"}, {"end_exclusive", day + " 15:00:01"}}});
    return Plan::from_json({{"date", day}, {"codes", codes}, {"data_time_intervals_by_table", intervals},
        {"code_range_page_size", 80}, {"adaptive_page_size", true}});
}

struct DayTelemetry::State {
    explicit State(const std::string& date) : day(date), midnight(detail::timestamp_ns(date)),
        start(detail::timestamp_ns(date + " 09:15:00")), end(detail::timestamp_ns(date + " 15:00:00")) {}
    std::string day;
    std::int64_t midnight, start, end;
    std::array<std::array<ClockStats, 3>, 2> clocks{};
    std::array<std::array<QueryStats, 3>, 2> queries{};
    std::array<std::uint64_t, 2> stocks{};
    double consume_seconds = 0;
};

DayTelemetry::DayTelemetry(const std::string& day) : state_(std::make_unique<State>(day)) {}
DayTelemetry::~DayTelemetry() = default;

void DayTelemetry::consume(const Stock& stock) {
    const auto started = Clock::now();
    auto& s = *state_;
    if (stock.date != s.day) throw std::invalid_argument("unexpected telemetry date");
    const auto m = market(stock.code);
    ++s.stocks[m];
    for (const auto* name : tables) accumulate(stock.tables.at(name).table, s.clocks[m][table_index(name)],
        s.midnight, s.start, s.end);
    s.consume_seconds += std::chrono::duration<double>(Clock::now() - started).count();
}

void DayTelemetry::observe_query(const Query& query, const Metrics& metrics, bool split) {
    if (query.date != state_->day || query.codes.empty() || market(query.codes.front()) != market(query.codes.back()))
        throw std::invalid_argument("unexpected telemetry query range");
    state_->queries[market(query.codes.front())][table_index(query.table.name)].add(query, metrics, split);
}

Json DayTelemetry::finish(const Metrics& metrics) const {
    const auto& s = *state_;
    Json markets = Json::object();
    Json table_totals = Json::object();
    std::uint64_t rows = 0, scanned = 0;
    Metrics observed;
    for (unsigned m = 0; m < 2; ++m) {
        Json by_table = Json::object();
        for (unsigned t = 0; t < tables.size(); ++t) {
            const auto& c = s.clocks[m][t];
            rows += c.rows;
            scanned += c.scanned;
            observed.add(s.queries[m][t].metrics);
            by_table[tables[t]] = {{"clock", c.json()}, {"query", s.queries[m][t].json()}};
        }
        markets[m == 0 ? "XSHE" : "XSHG"] = {{"candidate_codes_consumed", s.stocks[m]}, {"tables", by_table}};
    }
    for (unsigned t = 0; t < tables.size(); ++t) {
        ClockStats clocks;
        QueryStats queries;
        for (unsigned m = 0; m < 2; ++m) {
            clocks.add(s.clocks[m][t]);
            queries.add(s.queries[m][t]);
        }
        table_totals[tables[t]] = {{"clock", clocks.json()}, {"query", queries.json()}};
    }
    if (observed.queries != metrics.queries || observed.bytes != metrics.bytes ||
            observed.read_rows != metrics.read_rows || scanned != metrics.retained_rows ||
            s.stocks[0] + s.stocks[1] != metrics.stocks)
        throw std::logic_error("telemetry accounting reconciliation failed");
    return {{"schema", "doris-day-telemetry-v1"}, {"complete", true}, {"date", s.day},
        {"event_window", "[09:15:00,15:00:00] Asia/Shanghai"}, {"sql_window_end_exclusive", "15:00:01"},
        {"transport", "text_fast"}, {"trial_count", 0}, {"rows", rows}, {"scanned_rows", scanned},
        {"stream", metrics.json()}, {"sql_budget_splits", observed.splits},
        {"consume_seconds", s.consume_seconds}, {"tables", table_totals}, {"markets", markets}};
}
} // namespace sirui::doris_stream
