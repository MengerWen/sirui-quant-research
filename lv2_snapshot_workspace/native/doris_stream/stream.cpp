#include "internal.hpp"

#include <arrow/util/byte_size.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <fstream>
#include <future>
#include <thread>

#ifdef DORIS_STREAM_LIVE
#include "../doris_research_page.hpp"
#endif

namespace sirui::doris_stream {
namespace {
using Clock = std::chrono::steady_clock;
using Groups = std::map<std::string, StockTable>;
using detail::value;

double elapsed(Clock::time_point begin) {
    return std::chrono::duration<double>(Clock::now() - begin).count();
}

struct TableResult {
    Groups stocks;
    Metrics metrics;
    std::uint64_t retained_bytes = 0;
};

std::uint64_t count_bytes(const Groups& groups) {
    std::uint64_t result = 0;
    for (const auto& [code, stock] : groups)
        result += value(arrow::util::ReferencedBufferSize(*stock.table));
    return result;
}

void merge_groups(Groups& left, Groups right) {
    left.merge(right);
    for (auto& [code, stock] : right) {
        auto& previous = left.at(code);
        previous.table = value(arrow::ConcatenateTables({previous.table, stock.table}));
        previous.promoted_integers.merge(stock.promoted_integers);
        previous.pandas_fallback |= stock.pandas_fallback;
    }
}

Groups load_table(const Query& query, const Fetch& fetch, const Options& options,
                  TableResult& output, const std::atomic_bool& stopped, std::size_t& attempts,
                  std::uint64_t& retained_bytes) {
    query.sql();
    auto delay = options.backoff;
    for (unsigned retry = 0; ; ++retry) {
        if (stopped) throw std::runtime_error("Doris stream cancelled");
        if (++attempts > 4096) throw std::runtime_error("Doris range exhausted its query attempt budget");
        auto result = fetch(query, options, output.metrics);
        if (result.state == ReadState::retryable) {
            if (retry == options.retries)
                throw std::runtime_error(query.table.name + " range " + query.codes.front() + ".." +
                    query.codes.back() + " exhausted retries: " + result.diagnostic);
            ++output.metrics.retries;
            std::this_thread::sleep_for(delay);
            delay *= 2;
            continue;
        }
        if (result.state == ReadState::complete) {
            if (!result.payload) return {};
            if (result.payload->size() <= static_cast<std::int64_t>(options.max_bytes)) {
                auto groups = detail::parse_groups(query, *result.payload, options, output.metrics);
                const auto bytes = count_bytes(groups);
                if (bytes > options.page_bytes - retained_bytes)
                    throw std::runtime_error("one table's retained Arrow pages exceed its memory budget");
                retained_bytes += bytes;
                return groups;
            }
        }
        ++output.metrics.splits;
        const auto [left, right] = detail::bisect(query);
        result.payload.reset();
        auto first = load_table(left, fetch, options, output, stopped, attempts, retained_bytes);
        merge_groups(first, load_table(right, fetch, options, output, stopped, attempts, retained_bytes));
        return first;
    }
}

struct LoadedPage {
    Codes codes;
    std::vector<TableResult> tables;
};

LoadedPage load_page(const Plan& plan, const Codes& codes, const Fetch& fetch, const Options& options,
                     const std::atomic_bool& stopped) {
    LoadedPage loaded{codes, std::vector<TableResult>(plan.tables.size())};
    // Assign each table a share of the retained-page allowance. Raw buffers and temporary
    // Arrow arrays also use bounded query blocks and are accounted for by the run lease.
    auto limits = options;
    limits.page_bytes /= plan.tables.size();
    auto task = [&](std::size_t index) {
        auto& result = loaded.tables[index];
        std::size_t attempts = 0;
        for (const auto& stocks : plan.table_pages(codes, plan.tables[index].name)) {
            auto groups = load_table({plan.date, stocks, plan.tables[index], plan.upper_bound}, fetch,
                limits, result, stopped, attempts, result.retained_bytes);
            result.stocks.merge(groups);
            if (!groups.empty()) throw std::logic_error("independent SQL pages overlap stock coverage");
        }
    };
    if (options.query_workers == 1) {
        for (std::size_t index = 0; index < plan.tables.size(); ++index) task(index);
    } else {
        for (std::size_t first = 0; first < plan.tables.size(); first += options.query_workers) {
            std::vector<std::future<void>> tasks;
            for (std::size_t index = first; index < std::min(plan.tables.size(), first + options.query_workers); ++index)
                tasks.push_back(std::async(std::launch::async, task, index));
            for (auto& future : tasks) future.get();
        }
    }
    return loaded;
}

struct Block {
    Codes codes;
    std::size_t width;
    std::vector<double> workload;
    double scale = 1.0;
};

class PageCursor {
public:
    explicit PageCursor(const Plan& plan) : plan_(plan) {
        for (auto codes : plan.blocks()) {
            Block block{std::move(codes), plan.width, {0}};
            for (const auto& code : block.codes) {
                const auto found = plan.workload.find(code);
                const auto cost = found == plan.workload.end() ? 0.0 : found->second;
                block.workload.push_back(block.workload.back() + cost);
            }
            blocks_.push_back(std::move(block));
        }
    }

    struct Page { std::size_t block, start; Codes codes; };

    std::optional<Page> next() {
        if (index_ == blocks_.size()) return std::nullopt;
        const auto& block = blocks_[index_];
        const auto start = offset_;
        std::size_t end = std::min(start + block.width, block.codes.size());
        if (!plan_.workload.empty()) {
            const auto limit = block.workload[start] + plan_.workload_target / block.scale;
            end = std::max(start + 1, static_cast<std::size_t>(
                std::upper_bound(block.workload.begin(), block.workload.end(), limit) - block.workload.begin() - 1));
        }
        if (!plan_.l1_trade_counts.empty()) {
            end = start + detail::weighted_width(plan_, block.codes, start,
                std::min<std::size_t>(64, end - start), 2'400'000);
        } else if (plan_.adaptive) {
            end = std::min(end, start + 512);
        }
        Page page{index_, start, Codes(block.codes.begin() + start, block.codes.begin() + end)};
        offset_ = end;
        if (offset_ == block.codes.size()) {
            ++index_;
            offset_ = 0;
        }
        return page;
    }

    void observe(const Page& page, const LoadedPage& result) {
        if (!plan_.adaptive || !plan_.l1_trade_counts.empty()) return;
        auto& block = blocks_[page.block];
        const auto n = page.codes.size();
        auto width = block.codes.size();
        double observed_load = 0;
        for (const auto& table : result.tables) {
            const auto& m = table.metrics;
            if (m.read_rows) width = std::min<std::uint64_t>(width, 800'000ULL * n / m.read_rows);
            if (m.bytes) width = std::min<std::uint64_t>(width, (48ULL << 20) * n / m.bytes);
            observed_load = std::max({observed_load, m.read_rows / 800'000.0, m.bytes / (48.0 * 1024 * 1024)});
        }
        block.width = std::max<std::size_t>(1, width);
        const auto predicted = block.workload[page.start + n] - block.workload[page.start];
        if (predicted > 0) block.scale = std::max(.05, .5 * block.scale + .5 * observed_load / predicted);
    }

private:
    const Plan& plan_;
    std::vector<Block> blocks_;
    std::size_t index_ = 0, offset_ = 0;
};

std::string_view cell_at(std::string_view row, std::size_t index) {
    while (index--) {
        const auto separator = row.find('\t');
        if (separator == row.npos) throw std::runtime_error("replay row lacks a required field");
        row.remove_prefix(separator + 1);
    }
    return row.substr(0, row.find('\t'));
}

bool time_matches(const Query& query, std::string_view text) {
    if (!query.upper_bound && query.table.intervals.empty()) return true;
    if (text == "\\N") return false;
    const auto time = detail::timestamp_ns(std::string(text));
    if (query.upper_bound) return time < detail::timestamp_ns(*query.upper_bound);
    for (const auto& interval : query.table.intervals) {
        const auto& start = interval.at("start_inclusive");
        if ((start.is_null() || time >= detail::timestamp_ns(start.get<std::string>()))
                && time < detail::timestamp_ns(interval.at("end_exclusive").get<std::string>())) return true;
    }
    return false;
}

ReadResult read_replay(const std::filesystem::path& file, const Query& query, const Options& options,
                       Metrics& metrics) {
    const auto begin = Clock::now();
    const auto& fields = query.table.columns;
    const auto code_index = std::find(fields.begin(), fields.end(), "code") - fields.begin();
    const auto time_index = std::find(fields.begin(), fields.end(), "data_time") - fields.begin();
    if ((query.upper_bound || !query.table.intervals.empty()) &&
            time_index == static_cast<std::ptrdiff_t>(fields.size()))
        throw std::invalid_argument("time-filtered TSV replay requires projected data_time");
    std::ifstream input(file, std::ios::binary);
    if (!input) throw std::runtime_error("could not open replay source " + file.string());
    std::string payload;
    std::uint64_t read_rows = 0, bytes = 0;
    // Prepared transport caps individual cells at 64 bytes. This larger replay row bound
    // also rejects an unbounded junk line without allocating a full file.
    std::array<char, 64 << 10> line;
    bool exceeded = false;
    while (input.getline(line.data(), line.size())) {
        auto count = static_cast<std::size_t>(input.gcount()) - (input.eof() ? 0 : 1);
        std::string_view row(line.data(), count);
        if (row.ends_with('\r')) row.remove_suffix(1);
        if (row.empty()) continue;
        auto code = std::string(cell_at(row, code_index));
        if (code != "\\N") {
            if (code.size() < 6) code.insert(0, 6 - code.size(), '0');
            if (code < query.codes.front() || code > query.codes.back()) continue;
        }
        if (time_index < static_cast<std::ptrdiff_t>(fields.size()) && !time_matches(query, cell_at(row, time_index)))
            continue;
        ++read_rows;
        bytes += row.size() + 1;
        if (bytes > options.max_bytes || read_rows > options.max_rows) {
            exceeded = true;
            break;
        }
        payload.append(row).push_back('\n');
    }
    if (!exceeded && !input.eof()) throw std::runtime_error("replay source has an oversized row or read failure");
    ++metrics.queries;
    metrics.read_rows += read_rows;
    metrics.bytes += bytes;
    metrics.drain_seconds += elapsed(begin);
    if (exceeded) return {ReadState::budget, {}, {}};
    metrics.max_completed_query_rows = std::max(metrics.max_completed_query_rows, read_rows);
    metrics.max_completed_query_bytes = std::max(metrics.max_completed_query_bytes, bytes);
    return {ReadState::complete, arrow::Buffer::FromString(std::move(payload)), {}};
}
}

void Metrics::add(const Metrics& m) {
    queries += m.queries;
    read_rows += m.read_rows;
    bytes += m.bytes;
    retained_rows += m.retained_rows;
    retries += m.retries;
    splits += m.splits;
    completed_pages += m.completed_pages;
    stocks += m.stocks;
    max_completed_query_rows = std::max(max_completed_query_rows, m.max_completed_query_rows);
    max_completed_query_bytes = std::max(max_completed_query_bytes, m.max_completed_query_bytes);
    drain_seconds += m.drain_seconds;
    lock_wait_seconds += m.lock_wait_seconds;
    trading_window_wait_seconds += m.trading_window_wait_seconds;
    parse_seconds += m.parse_seconds;
    group_seconds += m.group_seconds;
    wall_seconds += m.wall_seconds;
}

Json Metrics::json() const {
    return {{"queries", queries}, {"read_rows", read_rows}, {"bytes_read", bytes},
        {"retained_rows", retained_rows}, {"discarded_rows", read_rows > retained_rows ? read_rows - retained_rows : 0},
        {"retries", retries}, {"splits", splits}, {"completed_pages", completed_pages}, {"stocks", stocks},
        {"max_completed_query_rows", max_completed_query_rows}, {"max_completed_query_bytes", max_completed_query_bytes},
        {"drain_seconds", drain_seconds}, {"lock_wait_seconds", lock_wait_seconds},
        {"trading_window_wait_seconds", trading_window_wait_seconds}, {"parse_seconds", parse_seconds},
        {"group_seconds", group_seconds}, {"wall_seconds", wall_seconds}};
}

Fetch replay_source(const std::map<std::string, std::filesystem::path>& tables) {
    return [tables](const Query& query, const Options& options, Metrics& metrics) {
        return read_replay(tables.at(query.table.name), query, options, metrics);
    };
}

Fetch doris_source(const std::filesystem::path& calendar, unsigned workers,
                   const std::filesystem::path& prepared_client) {
#ifdef DORIS_STREAM_LIVE
    if (!prepared_client.is_absolute() || !std::filesystem::is_regular_file(prepared_client))
        throw std::invalid_argument("the prepared MySQL client must be an absolute executable path");
    const auto gateway = std::make_shared<doris::ResearchGateway>(calendar.string(), workers, prepared_client.string());
    return [gateway](const Query& query, const Options& options, Metrics& metrics) -> ReadResult {
        if (options.max_rows != hard_rows || options.max_bytes != hard_bytes)
            throw std::invalid_argument("the shared Doris gateway uses the account's fixed SQL page limits");
        doris::QueryMetrics observed;
        doris::Page page{};
        const auto record = [&] {
            metrics.queries += observed.query_count;
            metrics.read_rows += observed.read_rows;
            metrics.bytes += observed.bytes_read;
            metrics.max_completed_query_rows = std::max(metrics.max_completed_query_rows, observed.max_completed_query_rows);
            metrics.max_completed_query_bytes = std::max(metrics.max_completed_query_bytes, observed.max_completed_query_bytes);
            metrics.drain_seconds += observed.drain_seconds;
            metrics.lock_wait_seconds += observed.sql_lock_wait_seconds;
            metrics.trading_window_wait_seconds += observed.trading_window_wait_seconds;
        };
        try {
            page = gateway->read(query.spec(), observed);
        } catch (const std::runtime_error& error) {
            record();
            if (observed.query_count && std::string_view(error.what()).starts_with("Doris page failed"))
                return {ReadState::retryable, {}, error.what()};
            throw;
        }
        record();
        if (page.exceeded) return {ReadState::budget, {}, {}};
        // Retain the gateway's buffer while Arrow reads it, without copying the SQL page.
        const auto size = page.size;
        auto owner = std::make_shared<doris::Page>(std::move(page));
        auto payload = std::shared_ptr<arrow::Buffer>(
            new arrow::Buffer(reinterpret_cast<const std::uint8_t*>(owner->bytes.get()), size),
            [owner](arrow::Buffer* pointer) { delete pointer; });
        return {ReadState::complete, std::move(payload), {}};
    };
#else
    (void)calendar;
    (void)workers;
    (void)prepared_client;
    throw std::runtime_error("live Doris requires the Linux shared SQL gateway");
#endif
}

Metrics stream(const Plan& plan, const Fetch& fetch, const Consumer& consume, const Options& options,
               const ResourceLedger* ledger) {
    const auto started = Clock::now();
    if (!fetch || !consume || plan.codes.empty() || plan.tables.empty() || plan.tables.size() > 3 || !plan.width
            || !options.max_rows || options.max_rows > hard_rows || !options.max_bytes || options.max_bytes > hard_bytes
            || !options.query_workers || options.query_workers > 3 || options.retries > 5
            || options.backoff.count() < 0 || options.backoff.count() > 1000
            || options.page_bytes < (1 << 20) || options.page_bytes > (4ULL << 30))
        throw std::invalid_argument("invalid Doris stream plan or resource limits");
    std::optional<ResourceLedger::Lease> lease;
    if (ledger) {
        const auto reserve = options.page_bytes * 2 + options.query_workers * (options.max_bytes * 3ULL);
        lease = ledger->try_acquire(options.query_workers + unsigned(options.query_workers > 1), reserve, "doris-stream");
        if (!lease) throw std::runtime_error("resource ledger did not admit Doris stream");
    }

    Metrics metrics;
    PageCursor cursor(plan);
    std::atomic_bool stopped = false;
    std::future<LoadedPage> building;
    const auto start = [&](const PageCursor::Page& page) {
        return std::async(std::launch::async, [&, codes = page.codes] {
            return load_page(plan, codes, fetch, options, stopped);
        });
    };
    auto page = cursor.next();
    if (page) building = start(*page);
    try {
        while (page) {
            auto loaded = building.get();
            cursor.observe(*page, loaded);
            for (const auto& table : loaded.tables) metrics.add(table.metrics);
            auto next = cursor.next();
            if (next) building = start(*next);
            for (const auto& code : loaded.codes) {
                Stock stock{plan.date, code, {}};
                for (std::size_t index = 0; index < plan.tables.size(); ++index) {
                    const auto& table = plan.tables[index];
                    auto match = loaded.tables[index].stocks.extract(code);
                    if (!match.empty()) stock.tables.emplace(table.name, std::move(match.mapped()));
                    else stock.tables.emplace(table.name, StockTable{value(arrow::Table::MakeEmpty(schema_for(table.columns))),
                        {}, true, false});
                }
                for (const auto name : {"order", "trade", "cancel"})
                    if (!stock.tables.count(name))
                        stock.tables.emplace(name, StockTable{value(arrow::Table::MakeEmpty(schema_for(detail::default_columns(name)))),
                            {}, true, false});
                consume(std::move(stock));
                ++metrics.stocks;
            }
            ++metrics.completed_pages;
            page = std::move(next);
        }
    } catch (...) {
        stopped = true;
        throw;
    }
    if (lease) lease->release();
    metrics.wall_seconds = elapsed(started);
    return metrics;
}
}
