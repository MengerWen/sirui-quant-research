#include "fetch_policy.hpp"
#include "stock_pipeline.hpp"
#include "../../../../lv2_snapshot_workspace/native/doris_stream/internal.hpp"

#include <array>
#include <bit>
#include <iomanip>
#include <iostream>
#include <numeric>

namespace {
using namespace szse_calibration;
using Clock = std::chrono::steady_clock;
using Sample = std::array<std::uint64_t, 3>;
using namespace std::chrono_literals;

constexpr std::array dates{"2026-03-17", "2026-03-18", "2026-03-19", "2026-03-20", "2026-03-23"};
constexpr std::size_t stocks = 2884;
constexpr std::size_t heavy = 1640;
constexpr std::uint64_t input_budget = 12ULL << 30;
constexpr std::array tables{"order", "trade", "cancel"};

void require(bool pass, const char* message) {
    if (!pass) throw std::runtime_error(message);
}

std::size_t ordinal(const std::string& code) {
    const auto number = std::stoul(code);
    return number >= 300001 ? number - 300001 + 1800 : number - 1;
}

struct Day {
    source::Plan plan;
    std::array<std::array<Sample, stocks + 1>, tables.size()> prefix{};
    std::array<std::uint64_t, stocks> rows{};
    std::array<std::array<source::Table, stocks>, tables.size()> count_tables{};

    explicit Day(std::size_t day) {
        const auto schema = arrow::schema({});
        auto codes = source::Codes{};
        for (std::size_t i = 0; i < stocks; ++i) {
            const auto key = std::to_string(i >= 1800 ? 300001 + i - 1800 : 1000001 + i);
            codes.push_back(key.substr(key.size() - 6));
        }
        plan = source::Plan::from_json({{"date", dates[day]}, {"codes", codes},
            {"data_time_upper_bound", std::string(dates[day]) + " 09:35:00"}});
        plan.l1_page_budgets = {{"order", 520000}, {"trade", 885000}, {"cancel", 1750000}};
        constexpr std::array density{104, 94, 99, 94, 125};
        constexpr std::array stock_density{178, 48, 110, 49, 123};
        constexpr std::array table_rows{4900, 2480, 970};
        constexpr std::array row_bytes{70, 68, 59};
        for (std::size_t i = 0; i < stocks; ++i) {
            const auto l1 = i == heavy ? 230000 : 14500 + (i * 7279) % 33000;
            plan.l1_trade_counts.emplace(codes[i], l1);
            const bool skew = (day == 1 || day == 3) && i >= 89 && i < 183;
            for (std::size_t t = 0; t < tables.size(); ++t) {
                const auto rate = (i == heavy ? stock_density[day] : skew ? 129 : 100);
                const auto n = table_rows[t] * std::uint64_t(l1) * density[day] * rate / (31000ULL * 10000);
                const auto bytes = n * row_bytes[t];
                const auto wire = bytes + n * 4;
                const auto& p = prefix[t][i];
                prefix[t][i + 1] = {p[0] + n, p[1] + bytes, p[2] + wire};
                count_tables[t][i] = arrow::Table::Make(schema, arrow::ArrayVector{}, n);
                rows[i] += n;
            }
        }
    }
};

struct Result {
    std::array<source::Metrics, dates.size()> metrics;
    std::vector<std::uint64_t> bits = std::vector<std::uint64_t>(dates.size() * stocks);
    double wall = 0, input_wait = 0, overlap = 0, compute_overlap = 0, admission_wait = 0, source_slot_wait = 0;
    std::size_t waits = 0;
    unsigned sql_budget_rejections = 0;
    std::uint64_t peak = 0;
};

Result run(const std::vector<Day>& days, unsigned workers, bool candidate) {
    Result result;
    const auto begin = Clock::now();
    std::atomic_uint sql_budget_rejections{};
    std::array<Clock::time_point, dates.size()> source_start{}, source_end{}, finish{};
    StockPipeline pipe(workers, 3, input_budget, dates.size(), [&](auto day, source::Stock stock, WorkerSlots*) {
        const auto i = ordinal(stock.code);
        std::uint64_t rows = 0;
        for (const auto& [name, table] : stock.tables) rows += table.table->num_rows();
        std::this_thread::sleep_for(110us + std::chrono::nanoseconds(rows * 255));
        result.bits[day * stocks + i] = std::bit_cast<std::uint64_t>(double(rows) / (i + 0.5));
        return std::uint64_t{0};
    }, stocks, candidate);
    std::jthread producer([&] {
        try {
            for (std::size_t day = 0; day < dates.size(); ++day) {
                pipe.read_day(day, [&](std::stop_token stop) {
                    auto plan = days[day].plan;
                    const auto priority = prioritize_calibration_stock(plan, candidate);
                    require(priority == plan.codes[heavy], "the L1 outlier lost compute priority");
                    source::Options options;
                    options.stop = stop;
                    options.inflight_bytes = 3 * options.query_workers * source::hard_bytes;
                    const source::Fetch fetch = source::detail::LiveFetch{
                        [&](const source::Query& query, const source::Options& limits, source::Metrics& m) {
                            const auto sql = query.sql();
                            require(query.date == dates[day] && query.upper_bound == plan.upper_bound &&
                                    sql.find("date = '" + query.date + "'") != std::string::npos,
                                    "SQL changed the single trading date or opening cutoff");
                            const auto t = std::find(tables.begin(), tables.end(), query.table.name) - tables.begin();
                            const auto& prefix = days[day].prefix.at(t);
                            const auto& a = prefix.at(ordinal(query.codes.front()));
                            const auto& b = prefix.at(ordinal(query.codes.back()) + 1);
                            const auto rows = b[0] - a[0], bytes = b[1] - a[1], wire = b[2] - a[2];
                            const bool budget = rows > limits.max_rows || wire > limits.max_bytes;
                            const auto fraction = std::min({1., double(limits.max_rows) / rows,
                                double(limits.max_bytes) / wire});
                            m.queries = 1;
                            m.read_rows = std::uint64_t(rows * fraction);
                            m.bytes = std::uint64_t(bytes * fraction);
                            m.text_wire_bytes = std::uint64_t(wire * fraction);
                            m.first_row_seconds = .00035;
                            m.after_first_row_seconds = m.text_wire_bytes / 4e9;
                            m.drain_seconds = m.first_row_seconds + m.after_first_row_seconds;
                            std::this_thread::sleep_for(std::chrono::duration<double>(m.drain_seconds));
                            if (budget) {
                                ++sql_budget_rejections;
                                return source::ReadResult{source::ReadState::budget};
                            }
                            m.retained_rows = m.max_completed_query_rows = rows;
                            m.max_completed_query_bytes = wire;
                            source::ReadResult response;
                            response.retained_capacity = bytes;
                            for (const auto& code : query.codes)
                                response.stocks.emplace(code, source::StockTable{days[day].count_tables[t][ordinal(code)]});
                            return response;
                        }, [] { return source::detail::OperatingWindow{2, 120., 0.}; }};
                    source_start[day] = Clock::now();
                    result.metrics[day] = source::stream(plan, fetch, [&](source::Stock stock) {
                        const auto i = ordinal(stock.code);
                        const auto rows = days[day].rows[i];
                        pipe.submit_with_workspace(day, std::move(stock), 4096 + rows * (candidate ? 100 : 50),
                                                   normalization_workspace_bytes(rows), rows, i == heavy);
                    }, options);
                    source_end[day] = Clock::now();
                });
            }
        } catch (...) {
            pipe.fail(std::current_exception());
        }
    });
    for (std::size_t day = 0; day < dates.size(); ++day) {
        pipe.drain(day);
        finish[day] = Clock::now();
        pipe.retire(day);
    }
    producer.join();
    result.wall = std::chrono::duration<double>(Clock::now() - begin).count();
    result.sql_budget_rejections = sql_budget_rejections;
    result.peak = pipe.peak_bytes();
    require(result.peak <= input_budget, "calibration input reservation exceeded its cap");
    for (std::size_t day = 0; day < dates.size(); ++day) {
        const auto& m = result.metrics[day];
        const auto expected_rows = std::accumulate(days[day].rows.begin(), days[day].rows.end(), 0ULL);
        if (m.stocks != stocks || m.retained_rows != expected_rows)
            throw std::runtime_error("Doris coverage differs on " + std::string(dates[day]) + ": "
                                     + std::to_string(m.retained_rows) + "/" + std::to_string(expected_rows)
                                     + " rows, " + std::to_string(m.stocks) + " stocks");
        require(m.max_completed_query_rows <= source::hard_rows && m.max_completed_query_bytes <= source::hard_bytes,
                "Doris accepted a page beyond the hard limits");
        require(m.peak_query_workers == 2, "fixture did not reach the two-query concurrency limit");
        result.waits += pipe.input_waits(day);
        result.input_wait += pipe.input_wait_seconds(day);
        result.admission_wait += pipe.admission_wait_seconds(day);
        result.compute_overlap += pipe.overlap_seconds(day);
        result.source_slot_wait += pipe.source_slot_wait_seconds(day);
        if (day) result.overlap += std::max(0., std::chrono::duration<double>(
            std::min(source_end[day], finish[day - 1]) - source_start[day]).count());
    }
    require(std::none_of(result.bits.begin(), result.bits.end(), [](auto value) { return value == 0; }),
            "binary64 fixture lost a stock");
    source::Metrics sum;
    for (const auto& m : result.metrics) sum.add(m);
    std::cout << (candidate ? "B" : "A") << ' ' << workers << "T"
              << " sql=" << sum.queries << " splits=" << sum.splits
              << " sql_budget_rejections=" << result.sql_budget_rejections
              << " discarded_rows=" << sum.read_rows - sum.retained_rows << " retained_rows=" << sum.retained_rows
              << " max_rows=" << sum.max_completed_query_rows << " max_bytes=" << sum.max_completed_query_bytes
              << " fetch=" << sum.wall_seconds << " wall=" << result.wall
              << " source_compute_overlap=" << result.overlap << " input_wait=" << result.input_wait
              << " compute_overlap=" << result.compute_overlap << " day_admission_wait=" << result.admission_wait
              << " source_slot_wait=" << result.source_slot_wait
              << " waits=" << result.waits << " peak_input_bytes=" << result.peak << '\n';
    for (std::size_t i = 0; i < dates.size(); ++i) {
        const auto& m = result.metrics[i];
        std::cout << "  " << dates[i] << " sql=" << m.queries << " splits=" << m.splits
                  << " discarded_rows=" << m.read_rows - m.retained_rows << " fetch=" << m.wall_seconds << '\n';
    }
    return result;
}

void verify_priority(const Day& day) {
    const auto& code = day.plan.codes[heavy];
    auto plan = day.plan;
    require(prioritize_calibration_stock(plan, true) == code && plan.priority.empty(),
            "ordinary L1 outlier changed the adaptive bootstrap range");

    plan.l1_trade_counts[code] = plan.l1_page_budgets.at("order");
    require(prioritize_calibration_stock(plan, true) == code && plan.priority == source::Codes{code},
            "a full-page L1 outlier was not isolated");

    plan = day.plan;
    plan.priority = {plan.codes.back()};
    require(prioritize_calibration_stock(plan, true).empty() && plan.priority == source::Codes{plan.codes.back()},
            "an explicitly selected SQL priority was changed");

    plan = day.plan;
    plan.adaptive = false;
    require(prioritize_calibration_stock(plan, true) == code && plan.priority == source::Codes{code},
            "fixed page configuration changed");
}
}

int main() {
    try {
        std::cout << std::fixed << std::setprecision(4);
        std::vector<Day> days;
        days.reserve(dates.size());
        for (std::size_t i = 0; i < dates.size(); ++i) days.emplace_back(i);
        verify_priority(days.front());
        const auto a = run(days, 16, false);
        const auto b = run(days, 16, true);
        const auto b2 = run(days, 16, true);
        const auto a2 = run(days, 16, false);
        const auto total = [](const Result& r) {
            source::Metrics sum;
            for (const auto& m : r.metrics) sum.add(m);
            return sum;
        };
        const auto old = total(a), candidate = total(b);
        require(old.splits > 0 && a.sql_budget_rejections > 0 && old.read_rows > old.retained_rows && a.waits > 0,
                "baseline did not reproduce page rereads and input blocking");
        require(candidate.queries < old.queries && candidate.splits == 0 && !b.waits && !b2.waits && b.overlap > 0.,
                "calibration still issues avoidable SQL or blocks on queued normalization");
        require(a.bits == b.bits && a.bits == b2.bits && a.bits == a2.bits &&
                a.bits == run(days, 4, true).bits && a.bits == run(days, 1, true).bits,
                "ABBA or 1/4/16 worker binary64 outputs differ");
        std::cout << "0 ULP, " << a.bits.size() << " positions at 1/4/16T\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
