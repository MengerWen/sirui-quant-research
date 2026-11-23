#include "doris_research_page.hpp"

#include <algorithm>
#include <array>
#include <atomic>
#include <charconv>
#include <cstdio>
#include <ctime>
#include <deque>
#include <dlfcn.h>
#include <exception>
#include <filesystem>
#include <fstream>
#include <future>
#include <iostream>
#include <span>
#include <stdexcept>
#include <thread>

namespace {
using doris::Clock;
using Json = nlohmann::ordered_json;
using Seconds = std::chrono::seconds;
constexpr std::int64_t nanos = 1'000'000'000;
constexpr int close_bound = 15 * 3600 + 15;
constexpr std::size_t initial_width = 8;
constexpr std::size_t maximum_width = 32;
constexpr std::size_t maximum_weighted_width = 64;
constexpr std::uint64_t block_trade_budget = 2'400'000;
constexpr std::array<std::uint64_t, 3> table_trade_budgets{520'000, 885'000, 1'750'000};
constexpr std::uint64_t minimum_stock_workload = 2'000;
constexpr std::size_t default_stock_workers = 6;
constexpr std::size_t max_stock_workers = 8;
constexpr int max_code_gap = 8;
constexpr std::array names{"order", "trade", "cancel"};
constexpr std::array<std::string_view, 6> fields{
    "code", "data_time", "channel_no", "seq", "order_id", "side"};

struct Columns {
    std::size_t rows;
    const std::int64_t* timestamps;
    const std::int32_t* channels;
    const std::int64_t* sequences;
    const std::int64_t* orders;
    const std::uint8_t* sides;
};
using Count = int (*)(const Columns*, std::int64_t, const int*, std::size_t,
                      std::uint64_t*, std::uint64_t*, std::uint64_t*);
struct Events {
    std::vector<std::int64_t> timestamps, sequences, orders;
    std::vector<std::int32_t> channels;
    std::vector<std::uint8_t> sides;
    Columns columns() const {
        return {timestamps.size(), timestamps.data(), channels.data(), sequences.data(),
                orders.empty() ? nullptr : orders.data(), sides.empty() ? nullptr : sides.data()};
    }
};
struct TablePage {
    std::vector<Events> stocks;
    doris::QueryMetrics sql;
    double parse_seconds = 0;
};
using Tables = std::array<TablePage, 3>;

double elapsed(Clock::time_point start) {
    return std::chrono::duration<double>(Clock::now() - start).count();
}

template<class T>
T integer(std::string_view text) {
    T result{};
    const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), result);
    if (error != std::errc{} || end != text.data() + text.size())
        throw std::runtime_error("invalid integer in SZSE input");
    return result;
}

std::size_t workload_width(std::span<const std::uint64_t> daily_trades, std::uint64_t budget) {
    auto rows = std::max(daily_trades.front(), minimum_stock_workload);
    std::size_t width = 1;
    while (width < daily_trades.size()) {
        const auto next = std::max(daily_trades[width], minimum_stock_workload);
        if (rows + next > budget) break;
        rows += next;
        ++width;
    }
    return width;
}

int stock_code(std::string_view code) {
    if (code.empty() || code.size() > 6 || code.find_first_not_of("0123456789") != code.npos)
        throw std::runtime_error("invalid SZSE stock code");
    return integer<int>(code);
}

std::int64_t midnight(std::string_view text) {
    using namespace std::chrono;
    if (text.size() != 10 || text[4] != '-' || text[7] != '-')
        throw std::runtime_error("expected a canonical trading date");
    const year_month_day date(year(integer<int>(text.substr(0, 4))),
        month(integer<unsigned>(text.substr(5, 2))), day(integer<unsigned>(text.substr(8, 2))));
    if (!date.ok() || int(date.year()) < 1971 || int(date.year()) > 2261)
        throw std::runtime_error("invalid trading date in nanosecond range");
    return duration_cast<nanoseconds>(sys_days(date).time_since_epoch()).count();
}

std::string timestamp(const std::string& day, int seconds) {
    if (seconds < 0 || seconds >= 86400) throw std::runtime_error("invalid query clock");
    char time[32];
    std::snprintf(time, sizeof(time), "%02u:%02u:%02u",
        unsigned(seconds / 3600), unsigned(seconds / 60 % 60), unsigned(seconds % 60));
    return day + " " + time;
}

std::int64_t event_time(std::string_view value, std::string_view day, std::int64_t start) {
    if (value.size() < 19 || value.substr(0, 10) != day || value[10] != ' '
            || value[13] != ':' || value[16] != ':')
        throw std::runtime_error("invalid SZSE event timestamp");
    const auto hours = integer<unsigned>(value.substr(11, 2));
    const auto minutes = integer<unsigned>(value.substr(14, 2));
    const auto seconds = integer<unsigned>(value.substr(17, 2));
    if (hours >= 24 || minutes >= 60 || seconds >= 60)
        throw std::runtime_error("invalid SZSE event clock");
    std::int64_t fraction = 0;
    if (value.size() > 19) {
        const auto digits = value.substr(20);
        if (value[19] != '.' || digits.empty() || digits.size() > 9)
            throw std::runtime_error("invalid SZSE event timestamp precision");
        fraction = integer<unsigned>(digits);
        for (std::size_t i = digits.size(); i < 9; ++i) fraction *= 10;
    }
    return start + (hours * 3600 + minutes * 60 + seconds) * nanos + fraction;
}

void parse_page(std::string_view payload, int table, std::string_view day, std::int64_t start,
                std::span<const int> codes, std::span<Events> stocks) {
    const std::size_t count = table == 0 ? 6 : table == 1 ? 4 : 5;
    while (!payload.empty()) {
        const auto newline = payload.find('\n');
        auto line = payload.substr(0, newline);
        payload.remove_prefix(newline == payload.npos ? payload.size() : newline + 1);
        std::array<std::string_view, fields.size()> row;
        for (std::size_t i = 0; i + 1 < count; ++i) {
            const auto tab = line.find('\t');
            if (tab == line.npos) throw std::runtime_error("short SZSE TSV row");
            row[i] = line.substr(0, tab);
            line.remove_prefix(tab + 1);
        }
        if (line.find('\t') != line.npos) throw std::runtime_error("wide SZSE TSV row");
        row[count - 1] = line;
        const int code = stock_code(row[0]);
        const auto pos = std::lower_bound(codes.begin(), codes.end(), code);
        if (pos == codes.end() || *pos != code) continue;
        auto& stock = stocks[pos - codes.begin()];
        stock.timestamps.push_back(event_time(row[1], day, start));
        stock.channels.push_back(integer<std::int32_t>(row[2]));
        stock.sequences.push_back(integer<std::int64_t>(row[3]));
        if (table != 1) stock.orders.push_back(integer<std::int64_t>(row[4]));
        if (table == 0) {
            const auto side = row[5];
            if (side != "B" && side != "S" && side != "\\N")
                throw std::runtime_error("unsupported SZSE order side");
            stock.sides.push_back(side == "B" ? 1 : side == "S" ? 2 : 0);
        }
    }
}

class DayInput {
public:
    DayInput(const doris::ResearchGateway& gateway, const std::string& day)
        : gateway_(gateway), day_(day), midnight_(midnight(day)) {}

    TablePage fetch(int table, std::span<const std::string> codes, std::span<const int> numeric,
                    std::span<const std::uint64_t> daily_trades) const {
        TablePage result{std::vector<Events>(codes.size()), {}, 0};
        // 三表行数与 L1 成交笔数的比例不同，各表按自己的页预算取数。
        for (std::size_t offset = 0; offset < codes.size();) {
            const auto width = daily_trades.empty() ? codes.size()
                : workload_width(daily_trades.subspan(offset), table_trade_budgets[table]);
            load(table, codes.subspan(offset, width), numeric.subspan(offset, width),
                 std::span(result.stocks).subspan(offset, width), -1, close_bound, result);
            offset += width;
        }
        return result;
    }

    std::int64_t start() const { return midnight_; }

private:
    void load(int table, std::span<const std::string> codes, std::span<const int> numeric,
              std::span<Events> stocks, int start, int end, TablePage& result) const {
        const std::size_t count = table == 0 ? 6 : table == 1 ? 4 : 5;
        const std::vector<std::string_view> columns(fields.begin(), fields.begin() + count);
        const std::vector<std::string> selected(codes.begin(), codes.end());
        const doris::Json lower = start < 0 ? doris::Json(nullptr) : doris::Json(timestamp(day_, start));
        const doris::Json interval{{"start_inclusive", lower},
                                   {"end_exclusive", timestamp(day_, end)}};
        const doris::Json spec{{"date", day_}, {"table", names[table]}, {"columns", columns},
                               {"codes", selected}, {"code_range", {codes.front(), codes.back()}},
                               {"data_time_intervals", doris::Json::array({interval})}};
        const auto read = gateway_.read(spec, result.sql);
        if (!read.exceeded) {
            const auto parse_started = Clock::now();
            parse_page(read.view(), table, day_, midnight_, numeric, stocks);
            result.parse_seconds += elapsed(parse_started);
            return;
        }

        if (codes.size() > 1) {
            const auto middle = codes.size() / 2;
            load(table, codes.first(middle), numeric.first(middle), stocks.first(middle), start, end, result);
            load(table, codes.subspan(middle), numeric.subspan(middle), stocks.subspan(middle), start, end, result);
            return;
        }
        constexpr int auction = 9 * 3600 + 15 * 60;
        const int floor = start >= 0 ? start : (end - auction >= 2 ? auction : 0);
        if (end - floor < 2) throw std::runtime_error("SZSE single-stock time page exceeded budget");
        const int cut = floor + (end - floor) / 2;
        load(table, codes, numeric, stocks, start, cut, result);
        load(table, codes, numeric, stocks, cut, end, result);
    }

    const doris::ResearchGateway& gateway_;
    const std::string& day_;
    std::int64_t midnight_;
};

std::vector<int> cutoffs() {
    std::vector<int> result;
    for (int m = 570; m <= 600; ++m) result.push_back(m);
    for (int m = 605; m <= 690; m += 5) result.push_back(m);
    for (int m = 780; m <= 880; m += 5) result.push_back(m);
    for (int m = 881; m <= 897; ++m) result.push_back(m);
    result.push_back(900);
    return result;
}

Json stock_receipt(const std::string& code, const std::string& day, const Tables& pages,
                   std::size_t index, std::int64_t day_start, Count count, const std::vector<int>& times) {
    const Columns inputs[]{pages[0].stocks[index].columns(), pages[1].stocks[index].columns(),
                           pages[2].stocks[index].columns()};
    const auto rows = inputs[0].rows + inputs[1].rows + inputs[2].rows;
    if (!rows) return {{"code", code}, {"status", "missing_all_tables"}};
    std::vector<std::array<std::uint64_t, 4>> counts(times.size());
    std::array<std::array<std::uint64_t, 3>, 3> phases{};
    std::array<std::uint64_t, 2> diagnostics{};
    const auto started = Clock::now();
    const int result = count(inputs, day_start, times.data(), times.size(), counts.front().data(),
                              phases.front().data(), diagnostics.data());
    const auto native_seconds = elapsed(started);
    if (result) {
        constexpr std::array errors{"success", "invalid time or cutoff", "conflicting sequence",
                                    "ambiguous origin order", "native resource failure"};
        throw std::runtime_error(day + " " + code + ": " +
            (result > 0 && std::size_t(result) < errors.size() ? errors[result] : "unknown counter error"));
    }
    return {{"code", code}, {"status", "observed"}, {"input_rows", rows},
            {"duplicates", diagnostics[0]}, {"unknown_cancel_origin", diagnostics[1]},
            {"table_rows", {{"order", inputs[0].rows}, {"trade", inputs[1].rows}, {"cancel", inputs[2].rows}}},
            {"counts", counts}, {"phases", phases}, {"native_seconds", native_seconds}};
}

struct StockResult {
    Json receipt;
    double seconds = 0;
    std::exception_ptr failure;
};

std::vector<StockResult> count_stocks(std::span<const std::string> codes, const std::string& day,
                                     const Tables& pages, std::int64_t start, Count count,
                                     const std::vector<int>& times, std::size_t worker_limit) {
    std::vector<StockResult> results(codes.size());
    std::atomic_size_t next{0};
    auto work = [&] {
        for (auto i = next.fetch_add(1, std::memory_order_relaxed); i < codes.size();
             i = next.fetch_add(1, std::memory_order_relaxed)) {
            auto& result = results[i];
            const auto started = Clock::now();
            try {
                result.receipt = stock_receipt(codes[i], day, pages, i, start, count, times);
            } catch (...) {
                result.failure = std::current_exception();
            }
            result.seconds = elapsed(started);
        }
    };
    {
        std::vector<std::jthread> workers;
        const auto worker_count = std::min(codes.size(), worker_limit);
        workers.reserve(worker_count - 1);
        for (std::size_t i = 1; i < worker_count; ++i) workers.emplace_back(work);
        work();
    }
    return results;
}

Json collect(const doris::ResearchGateway& gateway, const std::string& day,
             const std::vector<std::string>& codes, Count count, const std::vector<int>& times,
             std::size_t stock_workers, std::span<const std::uint64_t> daily_trades) {
    const DayInput input(gateway, day);
    std::vector<int> numeric;
    for (const auto& code : codes) numeric.push_back(stock_code(code));
    const auto started = Clock::now();
    const auto cpu_started = std::clock();
    double stock_seconds = 0, stock_stage_seconds = 0, parse_seconds = 0;
    doris::QueryMetrics sql;
    std::size_t retained = 0;
    Json stocks = Json::array();
    struct Block { std::size_t end; double scale = 1.; };
    std::vector<Block> blocks;
    for (std::size_t begin = 0; begin < codes.size();) {
        std::size_t end = begin + 1;
        while (end < codes.size() && numeric[end] - numeric[end - 1] <= max_code_gap) ++end;
        blocks.push_back({end});
        begin = end;
    }
    auto fetch = [&](std::size_t offset, std::size_t width) {
        const auto page = std::span(codes).subspan(offset, width);
        const auto keys = std::span(numeric).subspan(offset, width);
        const auto weights = daily_trades.empty() ? daily_trades : daily_trades.subspan(offset, width);
        auto order = std::async(std::launch::async, [&] { return input.fetch(0, page, keys, weights); });
        auto trade = std::async(std::launch::async, [&] { return input.fetch(1, page, keys, weights); });
        auto cancel = input.fetch(2, page, keys, weights);
        return Tables{order.get(), trade.get(), std::move(cancel)};
    };
    struct Pending {
        std::size_t block, offset, width;
        std::future<Tables> tables;
    };
    std::deque<Pending> pending;
    std::size_t block = 0, offset = 0;
    auto prefetch = [&] {
        while (block < blocks.size() && pending.size() < 2) {
            const auto& next = blocks[block];
            const auto remaining = next.end - offset;
            const auto guess = std::clamp(initial_width / next.scale, 1., double(maximum_width));
            const auto width = daily_trades.empty() ? std::min(remaining, std::size_t(guess))
                : workload_width(daily_trades.subspan(offset, std::min(maximum_weighted_width, remaining)),
                                 block_trade_budget);
            pending.push_back({block, offset, width, std::async(std::launch::async, fetch, offset, width)});
            offset += width;
            if (offset == next.end) ++block;
        }
    };
    prefetch();
    while (!pending.empty()) {
        auto next = std::move(pending.front());
        pending.pop_front();
        const auto pages = next.tables.get();
        double load = 0;
        for (const TablePage& result : pages) {
            const auto& q = result.sql;
            parse_seconds += result.parse_seconds;
            load = std::max({load, q.read_rows / 800'000., q.bytes_read / double(48 << 20)});
            sql.query_count += q.query_count;
            sql.read_rows += q.read_rows;
            sql.bytes_read += q.bytes_read;
            sql.drain_seconds += q.drain_seconds;
            sql.sql_first_byte_seconds += q.sql_first_byte_seconds;
            sql.transfer_after_first_byte_seconds += q.transfer_after_first_byte_seconds;
            sql.sql_lock_wait_seconds += q.sql_lock_wait_seconds;
            sql.dispatch_wait_seconds += q.dispatch_wait_seconds;
            sql.trading_window_wait_seconds += q.trading_window_wait_seconds;
            sql.max_completed_query_rows = std::max(sql.max_completed_query_rows, q.max_completed_query_rows);
            sql.max_completed_query_bytes = std::max(sql.max_completed_query_bytes, q.max_completed_query_bytes);
        }
        if (daily_trades.empty()) {
            auto& scale = blocks[next.block].scale;
            scale = std::max(.05, .5 * scale + .5 * load * initial_width / next.width);
        }
        // 上游页宽已更新，立即补齐 SQL 在途页，让取数与当前页计数重叠。
        prefetch();
        const auto stock_started = Clock::now();
        auto results = count_stocks(std::span(codes).subspan(next.offset, next.width), day, pages,
                                    input.start(), count, times, stock_workers);
        for (auto& result : results) {
            if (result.failure) std::rethrow_exception(result.failure);
            retained += result.receipt.value("input_rows", std::size_t{0});
            stocks.push_back(std::move(result.receipt));
            stock_seconds += result.seconds;
        }
        stock_stage_seconds += elapsed(stock_started);
    }

    return {{"date", day}, {"stocks", std::move(stocks)}, {"collection_seconds", elapsed(started)},
            {"stock_seconds", stock_seconds}, {"stock_stage_seconds", stock_stage_seconds},
            {"cpu_seconds", double(std::clock() - cpu_started) / CLOCKS_PER_SEC},
            {"queries", {{"query_count", sql.query_count}, {"read_rows", sql.read_rows}, {"bytes_read", sql.bytes_read},
                         {"retained_rows", retained}, {"discarded_rows", sql.read_rows - retained},
                         {"parse_seconds", parse_seconds}, {"grouping_seconds", 0.0},
                         {"drain_seconds", sql.drain_seconds}, {"sql_lock_wait_seconds", sql.sql_lock_wait_seconds},
                         {"dispatch_wait_seconds", sql.dispatch_wait_seconds},
                         {"trading_window_wait_seconds", sql.trading_window_wait_seconds},
                         {"sql_first_byte_seconds", sql.sql_first_byte_seconds},
                         {"transfer_after_first_byte_seconds", sql.transfer_after_first_byte_seconds},
                         {"max_completed_query_rows", sql.max_completed_query_rows},
                         {"max_completed_query_bytes", sql.max_completed_query_bytes}}}};
}

struct CloseLibrary {
    void operator()(void* module) const { dlclose(module); }
};

std::vector<std::uint64_t> load_day_workload(const Json& day, const std::vector<std::string>& codes) {
    if (!day.is_object() || day.size() != codes.size())
        throw std::runtime_error("daily L1 trade count coverage differs from picks");
    std::vector<std::uint64_t> counts;
    counts.reserve(codes.size());
    for (const auto& code : codes) {
        const auto& count = day.at(code);
        if (!count.is_number_unsigned() || count > UINT32_MAX)
            throw std::runtime_error("invalid daily L1 trade count for " + code);
        counts.push_back(count.get<std::uint64_t>());
    }
    return counts;
}
}  // namespace

int main(int argc, char** argv) {
    if (argc < 5 || (argc - 5) % 2 || std::string_view(argv[1]) != "--library"
            || std::string_view(argv[3]) != "--picks") {
        std::cerr << "usage: collect_szse_intraday_workload --library LIBRARY --picks PICKS.json"
                     " [--stock-workers 1..8] [--query-workers 1..3] [--l1-trade-counts COUNTS.json]"
                     " [--prepared-mysql EXECUTABLE]\n";
        return 2;
    }
    try {
        auto stock_workers = default_stock_workers;
        int query_workers = 2;
        bool stock_workers_set = false, query_workers_set = false;
        const char* workload_file = nullptr;
        const char* prepared_mysql = nullptr;
        for (int arg = 5; arg < argc; arg += 2) {
            const std::string_view flag(argv[arg]);
            if (flag == "--stock-workers" && !stock_workers_set) {
                stock_workers = integer<std::size_t>(argv[arg + 1]);
                stock_workers_set = true;
            } else if (flag == "--query-workers" && !query_workers_set) {
                query_workers = integer<int>(argv[arg + 1]);
                query_workers_set = true;
            } else if (flag == "--l1-trade-counts" && !workload_file) {
                workload_file = argv[arg + 1];
            } else if (flag == "--prepared-mysql" && !prepared_mysql) {
                prepared_mysql = argv[arg + 1];
            } else {
                throw std::runtime_error("unknown or repeated SZSE collector option");
            }
        }
        if (!stock_workers || stock_workers > max_stock_workers)
            throw std::runtime_error("expected 1 to 8 SZSE stock workers");
        const auto library = std::filesystem::canonical(argv[2]);
        const auto hash = doris::capture({"sha256sum", "--", library.string()}).substr(0, 64);
        const std::unique_ptr<void, CloseLibrary> module(dlopen(library.c_str(), RTLD_NOW | RTLD_LOCAL));
        if (!module) throw std::runtime_error("could not open native workload counter");
        const auto count = reinterpret_cast<Count>(dlsym(module.get(), "szse_intraday_counts"));
        if (!count) throw std::runtime_error("could not resolve native workload counter");

        std::ifstream picks_file(argv[4]);
        const auto picks = Json::parse(picks_file);
        if (!picks.is_object() || picks.empty())
            throw std::runtime_error("expected a nonempty date-to-stock mapping");
        Json workload;
        Json workload_hash;
        if (workload_file) {
            const auto path = std::filesystem::canonical(workload_file);
            workload_hash = doris::capture({"sha256sum", "--", path.string()}).substr(0, 64);
            std::ifstream workload_stream(path);
            workload = Json::parse(workload_stream);
            if (!workload.is_object() || workload.size() != picks.size())
                throw std::runtime_error("L1 trade count dates differ from picks");
        }
        struct DateInput {
            std::string date;
            std::vector<std::string> codes;
            std::vector<std::uint64_t> daily_trades;
        };
        std::vector<DateInput> days;
        for (const auto& [day, selected] : picks.items()) {
            midnight(day);
            auto codes = selected.get<std::vector<std::string>>();
            std::sort(codes.begin(), codes.end());
            if (codes.empty() || std::adjacent_find(codes.begin(), codes.end()) != codes.end())
                throw std::runtime_error("each date must contain unique stock codes");
            for (const auto& code : codes)
                if (code.size() != 6 || stock_code(code) < 0) throw std::runtime_error("expected a six-digit stock code");
            auto daily_trades = workload_file ? load_day_workload(workload.at(day), codes) : std::vector<std::uint64_t>{};
            days.push_back({day, std::move(codes), std::move(daily_trades)});
        }

        const auto revision = doris::capture({"git", "rev-parse", "HEAD"}).substr(0, 40);
        const auto prepared_path = prepared_mysql ? std::filesystem::canonical(prepared_mysql).string() : std::string{};
        Json prepared_hash;
        if (prepared_mysql) prepared_hash = doris::capture({"sha256sum", "--", prepared_path}).substr(0, 64);
        const doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json", query_workers,
                                             prepared_path);
        const auto times = cutoffs();
        std::vector<std::string> labels;
        for (const int minute : times) labels.push_back(timestamp("", minute * 60).substr(1, 5));
        std::cout << Json{{"revision", revision}, {"library_sha256", hash}, {"cutoffs", labels},
                          {"metrics", {"order", "trade", "cancel", "cancel_submit_1s"}},
                          {"phases", {"before_open", "lunch", "closing"}}, {"day_workers", 1},
                          {"collector", "cpp"}, {"stock_workers", stock_workers},
                          {"query_workers", gateway.query_workers()},
                          {"l1_trade_counts_sha256", workload_hash},
                          {"prepared_mysql_sha256", prepared_hash}}.dump() << std::endl;
        for (const auto& [day, codes, daily_trades] : days)
            std::cout << collect(gateway, day, codes, count, times, stock_workers, daily_trades).dump() << std::endl;
        if (!std::cout) throw std::runtime_error("could not write SZSE workload receipts");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
