#include "idle_pool.hpp"
#include "internal.hpp"
#include "test_text_rows.hpp"
#include "../trading_window_core.hpp"

#include <algorithm>
#include <atomic>
#include <bit>
#include <cmath>
#include <future>
#include <iostream>
#include <limits>
#ifdef __linux__
#include <sys/resource.h>
#endif

namespace ds = sirui::doris_stream;
namespace detail = ds::detail;
using namespace std::chrono;
using Clock = steady_clock;

namespace {
void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

ds::Plan plan_for(ds::Codes codes) {
    return ds::Plan::from_json({{"date", "2024-01-02"}, {"codes", std::move(codes)},
        {"tables", {"order", "trade", "cancel"}}, {"adaptive_page_size", false},
        {"code_range_page_size", 256}, {"columns_by_table", {
            {"order", {"seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side"}},
            {"trade", {"seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side"}},
            {"cancel", {"seq", "channel_no", "code", "qty", "data_time", "received_time", "side"}}}}});
}

void cross_table_schedule() {
    constexpr auto order_delay = milliseconds(300);
    constexpr auto light_delay = milliseconds(100);
    const auto plan = plan_for({"000001"});
    auto start = Clock::now();
    auto order = std::async(std::launch::async, [order_delay] { std::this_thread::sleep_for(order_delay); });
    auto trade = std::async(std::launch::async, [light_delay] { std::this_thread::sleep_for(light_delay); });
    order.get();
    trade.get();
    std::this_thread::sleep_for(light_delay);
    const auto old_wall = duration_cast<milliseconds>(Clock::now() - start);

    std::atomic_bool order_finished{false}, trade_finished{false}, cancel_filled_slot{false};
    start = Clock::now();
    const auto metrics = ds::stream(plan, [&](const ds::Query& query, const ds::Options&, ds::Metrics& m) {
        ++m.queries;
        if (query.table.name == "order") {
            std::this_thread::sleep_for(order_delay);
            order_finished = true;
        } else if (query.table.name == "trade") {
            std::this_thread::sleep_for(light_delay);
            trade_finished = true;
        } else {
            cancel_filled_slot = trade_finished && !order_finished;
            std::this_thread::sleep_for(light_delay);
        }
        return ds::ReadResult{};
    }, [&](const ds::Stock&) {
        require(order_finished && trade_finished && cancel_filled_slot, "table barrier or early incomplete stock");
    });
    const auto new_wall = duration_cast<milliseconds>(Clock::now() - start);
    require(metrics.queries == 3 && metrics.stocks == 1, "wrong cross-table completion counts");
    std::cout << "two SQL workers, table barrier " << old_wall.count() << " ms, shared queue "
              << new_wall.count() << " ms, cancel started while order was running\n";
}

void ready_stock_precedes_unrelated_query() {
    auto plan = plan_for({"000001", "000003"});
    plan.l1_trade_counts = {{"000001", 100}, {"000003", 100}};
    plan.l1_page_budgets = {{"order", 100}, {"trade", 100}, {"cancel", 100}};
    std::promise<void> first_stock;
    const auto consumed = first_stock.get_future();
    ds::Codes seen;
    const auto result = ds::stream(plan, [&](const ds::Query& query, const ds::Options&, ds::Metrics& m) {
        ++m.queries;
        if (query.table.name == "order" && query.codes == ds::Codes{"000003"}) {
            require(consumed.wait_for(seconds(2)) == std::future_status::ready,
                "ready stock was withheld behind an unrelated outstanding range");
        }
        return ds::ReadResult{};
    }, [&](const ds::Stock& stock) {
        seen.push_back(stock.code);
        if (stock.code == "000001") first_stock.set_value();
    });
    require(seen == plan.codes && result.queries == 6, "wrong ready stock order or weighted pages");
}

struct Price {
    std::string_view tsv;
    detail::Cell binary;
};

const std::array prices{
    Price{"9.7812", std::string_view("9.7812")},
    Price{"-99999999999999.9999", std::string_view("-99999999999999.9999")},
    Price{"0.33333333333333331", 1.0 / 3.0},
    Price{"-0", -0.0},
    Price{"4.9406564584124654e-324", std::string_view("4.9406564584124654e-324")},
    Price{"2.2250738585072014e-308", std::numeric_limits<double>::min()},
    Price{"1.7976931348623157e308", std::numeric_limits<double>::max()},
    Price{"1.00000000000000011102230246251565404236316680908203125",
        std::string_view("1.00000000000000011102230246251565404236316680908203125")},
    Price{"-1.00000000000000011102230246251565404236316680908203126",
        std::string_view("-1.00000000000000011102230246251565404236316680908203126")},
    Price{"\\N", std::monostate{}},
};

class MixedRows {
public:
    explicit MixedRows(std::size_t count) : count_(count) {
        for (unsigned i = 0; i < code_text_.size(); ++i) {
            code_text_[i] = std::to_string(100001 + i);
            if (is_retained(i)) codes.push_back(code_text_[i]);
        }
    }

    std::shared_ptr<arrow::Buffer> make_tsv(bool with_price) const {
        std::string data;
        data.reserve(count_ * 128);
        for (std::size_t i = 0; i < count_; ++i) {
            const auto code = i % code_text_.size();
            const auto& price = value(i);
            data.append(i % 2 ? large_seq : std::to_string(sequence(i))).push_back('\t');
            data.append("3\t").append(code_text_[code]).push_back('\t');
            data.append(!is_retained(code) && i % 3 == 0 ? "\\N\t" : "9007199254740993\t");
            if (with_price) data.append(price.tsv).push_back('\t');
            data.append(i % 2 ? time_text : event_text).push_back('\t');
            data.append(i % 7 ? received_text : "\\N").push_back('\t');
            data.append(i % 11 ? side_text : "\\N").push_back('\n');
        }
        return arrow::Buffer::FromString(std::move(data));
    }

    ds::ReadResult binary(const ds::Query& query, const ds::Options& options, ds::Metrics& metrics) const {
        detail::BinaryPage page(query, options);
        const bool with_price = query.table.name != "cancel";
        for (std::size_t i = 0; i < count_; ++i) {
            const auto code = i % code_text_.size();
            std::array<detail::Cell, 8> cells;
            std::size_t next = 0;
            cells[next++] = i % 2 ? detail::Cell(large_seq) : detail::Cell(sequence(i));
            cells[next++] = std::uint64_t(3);
            cells[next++] = i % 2 ? detail::Cell(std::string_view(code_text_[code]))
                                  : detail::Cell(std::int64_t(100001 + code));
            cells[next++] = !is_retained(code) && i % 3 == 0 ? detail::Cell{} : detail::Cell(std::int64_t(9007199254740993));
            if (with_price) cells[next++] = value(i).binary;
            cells[next++] = i % 2 ? detail::Cell(time_text) : detail::Cell(detail::DateTime{2024, 1, 2, 9, 30, 1, 123000});
            cells[next++] = i % 7 ? detail::Cell(detail::DateTime{2024, 1, 2, 9, 30, 2, 567891}) : detail::Cell{};
            cells[next++] = i % 11 ? detail::Cell(side_text) : detail::Cell{};
            const auto bytes = with_price ? 60 : 52;
            if (!page.append(std::span(cells.data(), next), bytes, bytes)) break;
        }
        return page.finish(metrics);
    }

    ds::Codes codes;

private:
    static bool is_retained(std::size_t code) { return code % 5 != 2; }
    static std::int64_t sequence(std::size_t row) { return -std::int64_t(row); }
    const Price& value(std::size_t row) const {
        return prices[(row / code_text_.size() + row % code_text_.size()) % prices.size()];
    }

    const std::size_t count_;
    std::array<std::string, 100> code_text_;
    const std::string_view large_seq = "9223372036854775807";
    const std::string_view time_text = "2024-01-02 09:30:01.123000";
    const std::string_view event_text = "2024-01-02 09:30:01.123";
    const std::string_view received_text = "2024-01-02 09:30:02.567891";
    const std::string_view side_text = "\xe4\xb9\xb0";
};

std::map<std::string, std::shared_ptr<arrow::Buffer>> tsv_pages(const MixedRows& mixed) {
    return {{"order", mixed.make_tsv(true)}, {"trade", mixed.make_tsv(true)}, {"cancel", mixed.make_tsv(false)}};
}

void equality() {
    constexpr auto rows = 120'000U;
    const MixedRows mixed(rows);
    const auto text = tsv_pages(mixed);
    const auto plan = plan_for(mixed.codes);
    const ds::Options options;
    std::map<std::string, ds::Stock> legacy;
    ds::stream(plan, [&](const ds::Query& query, const ds::Options&, ds::Metrics&) {
        return ds::ReadResult{ds::ReadState::complete, text.at(query.table.name), {}};
    }, [&](ds::Stock stock) { legacy.emplace(stock.code, std::move(stock)); }, options);
    const auto check_against_legacy = [&](const ds::Stock& stock) {
        require(legacy.contains(stock.code), "gap stock leaked into the binary result");
        const auto& before = legacy.at(stock.code);
        for (const auto& [name, original] : before.tables) {
            const auto& direct = stock.tables.at(name);
            require(direct.table->Equals(*original.table), "binary and legacy Arrow values differ");
            require(direct.promoted_integers == original.promoted_integers &&
                direct.pandas_fallback == original.pandas_fallback, "page-wide null/NaN contract differs");
            if (name == "cancel") continue;
            const auto left_table = detail::value(direct.table->CombineChunks());
            const auto right_table = detail::value(original.table->CombineChunks());
            const auto& left = static_cast<const arrow::DoubleArray&>(*left_table->GetColumnByName("price")->chunk(0));
            const auto& right = static_cast<const arrow::DoubleArray&>(*right_table->GetColumnByName("price")->chunk(0));
            for (std::int64_t i = 0; i < left.length(); ++i) {
                if (!left.IsNull(i))
                    require(std::bit_cast<std::uint64_t>(left.Value(i)) == std::bit_cast<std::uint64_t>(right.Value(i)),
                        "price differs in binary64 representation");
            }
        }
        for (const bool pandas : {false, true}) {
            const auto expected = ds::input_identities(before, pandas);
            const auto actual = ds::input_identities(stock, pandas);
            require(actual.dump() == expected.dump(), "input identity bytes differ");
            ds::verify_sha256(ds::identities_sha256(actual), ds::identities_sha256(expected));
        }
    };
    const auto observed = ds::stream(plan, [&](const ds::Query& query, const ds::Options& opts, ds::Metrics& m) {
        return mixed.binary(query, opts, m);
    }, check_against_legacy, options);
    const auto fast = ds::stream(plan, [&](const ds::Query& query, const ds::Options& opts, ds::Metrics& m) {
        const auto rows = ds::test::text_rows(*text.at(query.table.name), query.table.columns.size());
        return ds::test::text_page(query, opts, m, rows);
    }, check_against_legacy, options);
    require(observed.stocks == 80 && observed.read_rows == rows * 3 &&
        observed.retained_rows == rows * 3 * 4 / 5, "wrong binary page row or gap counts");
    require(fast.stocks == observed.stocks && fast.read_rows == observed.read_rows &&
        fast.retained_rows == observed.retained_rows, "wrong text page row or gap counts");
    std::cout << observed.read_rows << " rows across three tables, " << observed.retained_rows
              << " retained over " << observed.stocks << " stocks, Arrow and both identity modes bit-identical across all three transports\n";
}

void text_exceptions() {
    const ds::Query query{"2024-01-02", {"000001", "000003"}, {"trade", {"code", "qty", "price", "side"}}, {}};
    const auto valid = arrow::Buffer::FromString("1\t9007199254740993\t-0\t\n2\t\\N\tnan\tB\n3\t7\tnan\t\\N\n");
    ds::Metrics csv_metrics, direct_metrics;
    const auto csv = detail::parse_groups(query, *valid, {}, csv_metrics);
    const auto rows = ds::test::text_rows(*valid, query.table.columns.size());
    const auto fast = ds::test::text_page(query, {}, direct_metrics, rows);
    for (const auto& [code, stock] : fast.stocks) {
        detail::check(stock.table->ValidateFull());
        require(stock.promoted_integers == std::set<std::string>{"qty"} && stock.pandas_fallback,
            "gap NULL or NaN did not affect the full text SQL page");
        const ds::Stock l{query.date, code, {{"trade", csv.at(code)}}};
        const ds::Stock r{query.date, code, {{"trade", stock}}};
        require(ds::input_identities(l).dump() == ds::input_identities(r).dump(), "text NaN or empty string differs");
        const auto& original = static_cast<const arrow::DoubleArray&>(*csv.at(code).table->GetColumnByName("price")->chunk(0));
        const auto& decoded = static_cast<const arrow::DoubleArray&>(*stock.table->GetColumnByName("price")->chunk(0));
        require(std::bit_cast<std::uint64_t>(original.Value(0)) == std::bit_cast<std::uint64_t>(decoded.Value(0)),
            "NaN or signed zero changed binary64 bits");
    }
    const auto gap_nan = arrow::Buffer::FromString("1\t1\t0\tB\n2\t2\tnan\tB\n3\t3\t0\tB\n");
    const auto gap_rows = ds::test::text_rows(*gap_nan, query.table.columns.size());
    ds::Metrics gap_metrics;
    const auto gap = ds::test::text_page(query, {}, gap_metrics, gap_rows);
    require(gap.stocks.at("000001").pandas_fallback && gap.stocks.at("000001").promoted_integers.empty(),
        "gap NaN alone did not activate pandas fallback");

    for (auto spec : {"1\t9223372036854775808\t1\tB\n", "1\t1\t1e999\tB\n",
                      "1\t1\t1\t\xff\n", "\\N\t1\t1\tB\n"}) {
        const auto invalid = arrow::Buffer::FromString(spec);
        const auto fields = ds::test::text_rows(*invalid, query.table.columns.size());
        ds::Metrics m;
        bool rejected = false;
        try { ds::test::text_page(query, {}, m, fields); }
        catch (const std::runtime_error&) { rejected = true; }
        require(rejected, "malformed or unrepresentable text field was accepted");
    }
}

struct MockConnection {
    std::atomic_uint& closed;
    ~MockConnection() { ++closed; }
};

void pool_and_budget() {
    using Handle = std::unique_ptr<MockConnection>;
    const auto day = sys_days(2024y / January / 2);
    const ds::Json years = {{"2024", {{"closed_ranges", ds::Json::array({{"2024-01-01", "2024-01-01"}})}}}};
    std::atomic seconds_in_day = duration_cast<seconds>(hours(8) + minutes(47)).count();
    std::atomic_uint closed{0};
    detail::IdlePool<Handle> pool(2, [&] {
        return trading_window::evaluate(years, day + seconds(seconds_in_day.load()), 120).wait_seconds > 0;
    }, milliseconds(10));

    const auto make = [&] { return Handle(new MockConnection{closed}); };
    auto plan = plan_for({"000001", "000003", "000005"});
    plan.tables.resize(1);
    ds::Options options;
    options.query_workers = 1;
    options.backoff = milliseconds(0);
    options.max_rows = 1;
    unsigned opens = 0, calls = 0, reused = 0;
    const auto metrics = ds::stream(plan, [&](const ds::Query& query, const ds::Options& opts, ds::Metrics& m) {
        auto lease = pool.take();
        if (!lease.handle) {
            lease.handle = make();
            ++opens;
        } else {
            ++reused;
        }
        if (++calls == 2) {
            lease.handle.reset();
            ++m.queries;
            return ds::ReadResult{ds::ReadState::retryable, {}, "simulated lost connection"};
        }
        detail::BinaryPage page(query, opts);
        for (const auto& code : query.codes) {
            const std::array<detail::Cell, 8> row{std::int64_t(1), std::int64_t(1), std::string_view(code),
                std::int64_t(1), 1.0, detail::DateTime{2024, 1, 2, 9, 30, 0, 0},
                std::monostate{}, std::string_view("B")};
            if (!page.append(row, 48, 48)) break;
        }
        auto result = page.finish(m);
        if (result.state == ds::ReadState::budget) lease.handle.reset();
        return result;
    }, [](const ds::Stock& stock) {
        require(stock.tables.at("order").table->num_rows() == 1, "budget split or retry leaked partial rows");
    }, options);
    require(metrics.queries == 6 && metrics.splits == 2 && metrics.retries == 1 && reused == 2 && opens == 4,
        "wrong pool reuse, reconnect or split accounting");

    {
        auto first = pool.take();
        auto second = pool.take();
        require(bool(first.handle) && !second.handle, "first worker connection was not retained");
        second.handle = make();
    }
    require(closed == 3, "unexpected closure before window guard");
    seconds_in_day = duration_cast<seconds>(hours(8) + minutes(48)).count();
    const auto wait_end = Clock::now() + seconds(2);
    while (closed != 5 && Clock::now() < wait_end) std::this_thread::sleep_for(milliseconds(10));
    require(closed == 5, "idle connections remained open at two-minute pre-freeze cutoff");
    seconds_in_day = duration_cast<seconds>(hours(9) + minutes(35)).count();
    {
        auto slot = pool.take();
        require(!slot.handle, "pre-freeze handle survived until thaw");
        slot.handle = make();
    }
    {
        auto slot = pool.take();
        require(bool(slot.handle), "connection did not resume lazy reuse after thaw");
    }
    const ds::Query query{plan.date, {"000001"}, plan.tables.front(), {}};
    const std::array<detail::Cell, 8> row{std::int64_t(1), std::int64_t(1), std::string_view("000001"),
        std::int64_t(1), 1.0, detail::DateTime{2024, 1, 2, 9, 30, 0, 0},
        std::monostate{}, std::string_view("B")};
    options.max_bytes = 80;
    const std::array<std::pair<std::size_t, std::size_t>, 2> large{{{48, 81}, {ds::hard_bytes + 1, 50}}};
    for (const auto& [wire, text] : large) {
        detail::BinaryPage page(query, options);
        ds::Metrics current;
        require(!page.append(row, wire, text), "logical or wire byte cap failed");
        const auto result = page.finish(current);
        require(result.state == ds::ReadState::budget && result.stocks.empty() &&
            current.retained_rows == 0 && current.bytes == text && current.binary_wire_bytes == wire,
            "over-budget binary page was published");
    }
    std::cout << "pooled page reuse, reconnect, budget split, two idle connections closed at 08:48 and reopened on demand after 09:35\n";
}

void benchmark(std::string_view mode) {
    require(mode == "binary" || mode == "legacy" || mode == "text_fast", "unexpected benchmark mode");
    constexpr auto rows = 400'000U;
    const MixedRows mixed(rows);
    const auto plan = plan_for(mixed.codes);
    const ds::Query query{plan.date, plan.codes, plan.tables.front(), {}};
    // Separate processes per arm isolate peak RSS. Prepare the same inputs
    // in every process before timing the page assembly.
    const auto tsv = mixed.make_tsv(true);
    const auto rows_data = ds::test::text_rows(*tsv, query.table.columns.size());
    ds::Metrics metrics;
    const auto begin = Clock::now();
    const auto output = mode == "binary" ? mixed.binary(query, ds::Options{}, metrics).stocks
        : mode == "text_fast" ? ds::test::text_page(query, {}, metrics, rows_data).stocks
        : detail::parse_groups(query, *tsv, ds::Options{}, metrics);
    const auto time = duration<double>(Clock::now() - begin).count();
    require(output.size() == 80 && metrics.retained_rows == rows * 4 / 5, "incorrect benchmark coverage");
    long peak_kib = 0;
#ifdef __linux__
    rusage memory{};
    require(!getrusage(RUSAGE_SELF, &memory), "RSS peak measurement failed");
    peak_kib = memory.ru_maxrss;
#endif
    std::cout << mode << " rows=" << rows << " wall_s=" << time << " rows_per_s=" << rows / time
        << " peak_rss_kib=" << peak_kib << " arrow_peak_bytes=" << arrow::default_memory_pool()->max_memory() << '\n';
}
}

int main(int argc, char** argv) {
    try {
        if (argc == 2) {
            benchmark(argv[1]);
        } else {
            require(argc == 1, "unexpected binary contract arguments");
            cross_table_schedule();
            ready_stock_precedes_unrelated_query();
            equality();
            text_exceptions();
            pool_and_budget();
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
