#include "fetch_policy.hpp"
#include "stock_schedule.hpp"
#include "../../../../lv2_snapshot_workspace/native/doris_stream/internal.hpp"

#include <array>
#include <bit>
#include <ctime>
#include <iostream>
#include <numeric>

namespace {
namespace feed = sirui::doris_stream;
using namespace sse_calibration;
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;

constexpr std::size_t stock_count = 2266, heavy = 930;
constexpr std::array table_names{"order", "trade", "cancel"};

void require(bool valid, const char* message) {
    if (!valid) throw std::runtime_error(message);
}

std::size_t stock_index(const std::string& code) {
    const auto n = std::stoul(code);
    return n >= 688'001 ? 1700 + n - 688'001 : n - 600'001;
}

struct Date {
    feed::Plan plan;
    std::array<std::vector<feed::Table>, 3> stocks;
    std::array<std::vector<std::uint64_t>, 3> prefix;

    explicit Date(std::string day, std::array<unsigned, 3> skew) {
        feed::Codes codes;
        feed::Json l1 = feed::Json::object();
        const auto schema = arrow::schema({});
        constexpr std::array rows_per_table{3050, 2100, 1510};
        for (std::size_t i = 0; i < stock_count; ++i) {
            const auto code = std::to_string(i < 1700 ? 600'001 + i : 688'001 + i - 1700);
            codes.push_back(code);
            const auto weight = i == heavy ? 222'000 : 24'000 + (i * 7'279) % 12'000;
            l1[code] = weight;
            for (std::size_t t = 0; t < stocks.size(); ++t) {
                auto& sum = prefix[t];
                if (sum.empty()) sum.push_back(0);
                const auto density = i == heavy ? skew[t] : (i >= 1200 && i < 1300 ? 110 : 100);
                const auto rows = rows_per_table[t] * std::uint64_t(weight) * density / 3'000'000;
                stocks[t].push_back(arrow::Table::Make(schema, arrow::ArrayVector{}, rows));
                sum.push_back(sum.back() + rows);
            }
        }
        plan = feed::Plan::from_json({{"date", day}, {"codes", codes}, {"l1_trade_counts", l1},
            {"data_time_upper_bound", day + " 09:35:00"}});
    }

    feed::Fetch transport() const {
        return feed::detail::LiveFetch{[&](const feed::Query& query, const feed::Options& limits, feed::Metrics& m) {
            constexpr std::array wire_bytes{69, 65, 64};
            const auto sql = query.sql();
            require(query.date == plan.date && query.upper_bound == plan.upper_bound
                && sql.find("date = '" + plan.date + "'") != sql.npos && sql.find("OFFSET") == sql.npos,
                "Doris query lost its date, cutoff or key pagination");
            const auto t = std::ranges::find(table_names, query.table.name) - table_names.begin();
            const auto lo = stock_index(query.codes.front());
            const auto hi = stock_index(query.codes.back()) + 1;
            const auto rows = prefix.at(t).at(hi) - prefix.at(t).at(lo);
            const auto read = std::min({rows, std::uint64_t(limits.max_rows), limits.max_bytes / wire_bytes[t]});
            m.queries = 1;
            m.read_rows = read;
            m.text_wire_bytes = read * wire_bytes[t];
            m.bytes = m.text_wire_bytes;
            m.first_row_seconds = .0007;
            m.after_first_row_seconds = m.text_wire_bytes / 3e9;
            m.drain_seconds = m.first_row_seconds + m.after_first_row_seconds;
            std::this_thread::sleep_for(std::chrono::duration<double>(m.drain_seconds));
            if (read < rows) return feed::ReadResult{feed::ReadState::budget, {}, {}};
            m.retained_rows = m.max_completed_query_rows = rows;
            m.max_completed_query_bytes = m.bytes;
            feed::ReadResult result;
            result.retained_capacity = m.bytes;
            for (const auto& code : query.codes)
                result.stocks.emplace(code, feed::StockTable{stocks[t].at(stock_index(code)), {}});
            return result;
        }, [] { return feed::detail::OperatingWindow{2, 600., 0.}; }};
    }
};

struct Result {
    feed::Metrics totals;
    std::vector<std::uint64_t> bits;
};

feed::Plan workload_plan(const Date& date, bool candidate) {
    auto plan = date.plan;
    plan.l1_trade_counts.clear();
    if (!candidate) return plan;
    feed::Json inventory{{"date", plan.date}, {"stock_rows", feed::Json::object()}};
    for (std::size_t i = 0; i < plan.codes.size(); ++i) {
        std::uint64_t rows = 0;
        for (const auto& prefix : date.prefix) rows += prefix[i + 1] - prefix[i];
        inventory["stock_rows"][plan.codes[i]] = rows;
    }
    feed::Json input{{"date", plan.date}, {"codes", plan.codes}, {"data_time_upper_bound", plan.upper_bound}};
    require(opening_workload(input, inventory) == plan.codes.size(), "opening workload coverage differs");
    return feed::Plan::from_json(input);
}

struct PriorityRun {
    std::vector<std::uint64_t> output;
    std::vector<double> heavy_start;
    std::uint64_t queries{}, rows{}, read_rows{};
    double wall{}, cpu{};
};

PriorityRun run_priority(const std::vector<Date>& dates, unsigned workers, bool candidate) {
    constexpr auto memory = 12ULL << 30;
    const auto readers = workers > 4 ? 2U : 1U;
    const auto source_slots = std::min(workers - 1, readers + 1);
    const auto started = Clock::now();
    const auto cpu = std::clock();
    std::vector<Clock::time_point> first_page(dates.size());
    std::vector<feed::Metrics> metrics(dates.size());
    PriorityRun run;
    run.output.resize(dates.size() * stock_count);
    run.heavy_start.resize(dates.size());
    const auto work = [&](std::size_t d, feed::Stock stock, auto*) {
        const auto ordinal = stock_index(stock.code);
        if (ordinal == heavy)
            run.heavy_start[d] = std::chrono::duration<double>(Clock::now() - first_page[d]).count();
        std::uint64_t bits = ordinal + 1, rows = 0;
        for (const auto& [_, table] : stock.tables) rows += table.table->num_rows();
        const auto rounds = ordinal == heavy ? 240'000'000ULL : 25 * rows;
        for (std::uint64_t i = 0; i < rounds; ++i) bits = std::rotl(bits, 13) + i;
        run.output[d * stock_count + ordinal] = bits;
    };
    CalibrationSchedule<feed::Stock, decltype(work)> schedule(workers, source_slots, memory, dates.size(), work);
    std::jthread producer([&] {
        try {
            for (std::size_t d = 0; d < dates.size(); ++d)
                schedule.read_day(d, [&](std::stop_token stop) {
                    auto plan = workload_plan(dates[d], candidate);
                    const auto priorities = calibration_priorities(plan, readers, true);
                    if (candidate)
                        require(!priorities.empty() && priorities.front() == plan.codes[heavy]
                            && plan.priority == priorities, "clock inventory did not prioritize the heavy SQL range");
                    feed::Options options;
                    options.query_workers = readers;
                    options.inflight_bytes = 3 * readers * feed::hard_bytes;
                    options.stop = stop;
                    first_page[d] = Clock::now();
                    metrics[d] = feed::stream(plan, dates[d].transport(), [&](feed::Stock stock) {
                        std::uint64_t rows = 0, activity = 0;
                        for (const auto& [name, table] : stock.tables) {
                            rows += table.table->num_rows();
                            if (name != "order") activity += table.table->num_rows();
                        }
                        const auto bytes = stock_input_bytes(rows, 64 * rows);
                        const auto first = std::ranges::find(priorities, stock.code) != priorities.end();
                        schedule.submit(d, std::move(stock), bytes.arrow, stock_work(rows, activity), first, bytes.workspace);
                    }, options);
                });
        } catch (...) {
            schedule.fail(std::current_exception());
        }
    });
    for (std::size_t day = 0; day < dates.size(); ++day) schedule.reduce_day(day, [](auto&) {});
    producer.join();
    require(schedule.finish() <= memory, "priority fixture exceeded replay budget");
    run.wall = std::chrono::duration<double>(Clock::now() - started).count();
    run.cpu = double(std::clock() - cpu) / CLOCKS_PER_SEC;
    for (std::size_t day = 0; day < dates.size(); ++day) {
        const auto& m = metrics[day];
        require(m.stocks == stock_count && m.peak_query_workers <= readers
                && m.max_completed_query_rows <= feed::hard_rows && m.max_completed_query_bytes <= feed::hard_bytes,
            "priority fixture changed coverage or query bounds");
        run.queries += m.queries;
        run.rows += m.retained_rows;
        run.read_rows += m.read_rows;
    }
    std::cout << "priority days=" << dates.size() << " threads=" << workers << " arm=" << (candidate ? 'B' : 'A')
        << " wall=" << run.wall << " cpu=" << run.cpu << " effective=" << run.cpu / run.wall
        << " sql=" << run.queries << " reread=" << run.read_rows - run.rows
        << " overlap=" << schedule.overlap_seconds() << " heavy_start=";
    for (auto seconds : run.heavy_start) std::cout << ' ' << seconds;
    std::cout << std::endl;
    return run;
}

void priority_abba(const std::vector<Date>& dates, unsigned workers) {
    const auto a = run_priority(dates, workers, false), b = run_priority(dates, workers, true);
    const auto b2 = run_priority(dates, workers, true), a2 = run_priority(dates, workers, false);
    require(a.output == b.output && a.output == b2.output && a.output == a2.output
            && a.rows == b.rows && a.rows == b2.rows && a.rows == a2.rows,
        "opening workload hints changed stock inputs");
    for (std::size_t i = 0; i < dates.size(); ++i)
        require(std::max(b.heavy_start[i], b2.heavy_start[i]) < std::min(a.heavy_start[i], a2.heavy_start[i]),
            "priority did not start the heavy stock earlier");
}

Result run(const std::vector<Date>& dates, bool candidate) {
    constexpr auto memory = 12ULL << 30;
    constexpr unsigned workers = 16;
    Result result{{}, std::vector<std::uint64_t>(stock_count * dates.size())};
    double input_wait = 0;
    const auto begin = Clock::now();
    const auto cpu = std::clock();
    const auto work = [&](std::size_t d, feed::Stock stock, auto*) {
        const auto ordinal = stock_index(stock.code);
        std::uint64_t rows = 0;
        for (const auto& [_, table] : stock.tables) rows += table.table->num_rows();
        std::this_thread::sleep_for(2ms + std::chrono::nanoseconds(rows * 200));
        result.bits[d * stock_count + ordinal] = std::bit_cast<std::uint64_t>(double(rows) / (ordinal + .5));
    };
    CalibrationSchedule<feed::Stock, decltype(work)> schedule(workers, 3, memory, dates.size(), work);
    std::vector<feed::Metrics> metrics(dates.size());
    std::jthread producer([&] {
        try {
            for (std::size_t d = 0; d < dates.size(); ++d) {
                schedule.read_day(d, [&](std::stop_token stop) {
                    auto plan = dates[d].plan;
                    const auto priorities = [&] {
                        if (candidate) return calibration_priorities(plan, 2, true);
                        sse340::prioritize_opening_workload(plan, 2);
                        return plan.priority;
                    }();
                    feed::Options options;
                    options.stop = stop;
                    options.inflight_bytes = 3 * 2 * feed::hard_bytes;
                    metrics[d] = feed::stream(plan, dates[d].transport(), [&](feed::Stock stock) {
                        std::uint64_t rows = 0;
                        for (const auto& [_, table] : stock.tables) rows += table.table->num_rows();
                        const auto bytes = stock_input_bytes(rows, 64 * rows);
                        const auto priority = std::ranges::find(priorities, stock.code) != priorities.end();
                        input_wait += candidate
                            ? schedule.submit(d, std::move(stock), bytes.arrow, rows, priority, bytes.workspace)
                            : schedule.submit(d, std::move(stock), (1ULL << 20) + 2048 * rows, rows, priority);
                    }, options);
                });
            }
        } catch (...) {
            schedule.fail(std::current_exception());
        }
    });
    for (std::size_t d = 0; d < dates.size(); ++d) schedule.reduce_day(d, [](auto&) {});
    producer.join();
    const auto peak = schedule.finish();
    const auto wall = std::chrono::duration<double>(Clock::now() - begin).count();
    const auto core = double(std::clock() - cpu) / CLOCKS_PER_SEC;
    for (std::size_t d = 0; d < dates.size(); ++d) {
        const auto& m = metrics[d];
        const auto expected = std::accumulate(dates[d].prefix.begin(), dates[d].prefix.end(), std::uint64_t{0},
            [](auto rows, const auto& prefix) { return rows + prefix.back(); });
        require(m.stocks == stock_count && m.retained_rows == expected && m.peak_query_workers == 2
            && m.max_completed_query_rows <= feed::hard_rows && m.max_completed_query_bytes <= feed::hard_bytes,
            "Doris coverage, concurrency or hard query budget differs");
        result.totals.add(m);
        std::cout << dates[d].plan.date << " arm=" << (candidate ? 'B' : 'A') << " sql=" << m.queries
            << " splits=" << m.splits << " reread=" << m.read_rows - m.retained_rows << " fetch=" << m.wall_seconds
            << " max_rows=" << m.max_completed_query_rows << " max_bytes=" << m.max_completed_query_bytes << '\n';
    }
    require(peak <= memory && std::ranges::none_of(result.bits, [](auto bits) { return bits == 0; }),
        "stock input budget or coverage differs");
    std::cout << "fetch dates=" << dates.size() << " arm=" << (candidate ? 'B' : 'A')
        << " sql=" << result.totals.queries << " splits=" << result.totals.splits
        << " reread=" << result.totals.read_rows - result.totals.retained_rows << " fetch=" << result.totals.wall_seconds
        << " wall=" << wall << " effective=" << core / wall << " input_wait=" << input_wait
        << " overlap=" << schedule.overlap_seconds() << " input_peak=" << peak << std::endl;
    return result;
}

void verify_policy(const Date& date) {
    auto plan = date.plan;
    const auto& code = plan.codes[heavy];
    require(calibration_priorities(plan, 2, true) == feed::Codes{code} && plan.priority.empty(),
        "moderate outlier must keep compute priority without biasing the SQL bootstrap");
    plan.l1_trade_counts[code] = plan.l1_page_budgets.at("order");
    require(calibration_priorities(plan, 2, true) == feed::Codes{code} && plan.priority == feed::Codes{code},
        "full-page outlier must keep its own SQL");
    plan = date.plan;
    plan.priority = {plan.codes.back()};
    calibration_priorities(plan, 2, true);
    require(plan.priority == feed::Codes{plan.codes.back()}, "explicit SQL isolation changed");
}

void abba(const std::vector<Date>& dates) {
    const auto a = run(dates, false), b = run(dates, true), b2 = run(dates, true), a2 = run(dates, false);
    require(a.bits == b.bits && a.bits == b2.bits && a.bits == a2.bits, "paging changed stock delivery");
    require(std::max(b.totals.queries, b2.totals.queries) < std::min(a.totals.queries, a2.totals.queries),
        "adaptive calibration did not reduce SQL amplification");
    if (dates.size() == 3)
        require(a.totals.splits > 0 && a2.totals.splits > 0 && !b.totals.splits && !b2.totals.splits
            && b.totals.read_rows == b.totals.retained_rows && b2.totals.read_rows == b2.totals.retained_rows,
            "calibration reread the oversized three-day fixture page");
}
}  // namespace

int main(int argc, char** argv) {
    try {
        const std::vector<Date> p75{Date("2024-10-29", {154, 154, 154})};
        const std::vector<Date> july{Date("2025-07-15", {142, 142, 142}), Date("2025-07-16", {34, 34, 34}),
            Date("2025-07-17", {136, 136, 136})};
        if (argc == 4 && std::string_view(argv[1]) == "--priority-abba") {
            const auto days = std::stoul(argv[2]), workers = std::stoul(argv[3]);
            require((days == 1 || days == 3) && (workers == 1 || workers == 4 || workers == 16),
                "invalid priority fixture date or worker count");
            if (days == 1) priority_abba(p75, workers);
            else priority_abba({july.front(), Date("2025-07-16", {170, 170, 170}), july.back()}, workers);
            return 0;
        }
        verify_policy(p75.front());
        priority_abba(p75, 16);
        abba(p75);
        abba(july);
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
