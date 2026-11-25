#include "internal.hpp"

#include <arrow/util/byte_size.h>

#include <algorithm>
#include <cmath>
#include <condition_variable>
#include <cstdlib>
#include <fstream>
#include <mutex>
#include <queue>
#include <thread>
#include <unordered_map>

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
    Metrics metrics;
    std::uint64_t retained_bytes = 0;
    std::size_t attempts = 0;
};

std::uint64_t count_bytes(const Groups& groups) {
    std::uint64_t result = 0;
    for (const auto& [code, stock] : groups)
        result += value(arrow::util::ReferencedBufferSize(*stock.table));
    return result;
}

class PageWork {
public:
    PageWork(const Plan& plan, const Codes& codes, const Fetch& fetch, const Options& options)
        : plan_(plan), fetch_(fetch), limits_(options), tables_(plan.tables.size()) {
        limits_.page_bytes /= tables_.size();
        for (const auto& code : codes)
            stocks_.try_emplace(code, StockWork{tables_.size(), {}});
        for (std::size_t index = 0; index < tables_.size(); ++index) {
            const auto& table = plan.tables[index];
            for (auto page : plan.table_pages(codes, table.name))
                enqueue({plan.date, std::move(page), table, plan.upper_bound}, index, {});
        }
        remaining_ = queue_.size();
        try {
            for (unsigned i = 0; i < options.query_workers; ++i)
                workers_.emplace_back([this] { work(); });
        } catch (...) {
            stop();
            throw;
        }
    }

    ~PageWork() { stop(); }

    Stock take(const std::string& code) {
        StockWork ready;
        {
            std::unique_lock lock(mutex_);
            const auto stock = stocks_.find(code);
            changed_.wait(lock, [&] { return failure_ || stock->second.pending == 0; });
            if (failure_) std::rethrow_exception(failure_);
            ready = std::move(stocks_.extract(stock).mapped());
        }
        Stock result{plan_.date, code, {}};
        for (std::size_t index = 0; index < tables_.size(); ++index) {
            const auto& table = plan_.tables[index];
            auto& pieces = ready.parts[index];
            if (pieces.empty()) {
                result.tables.emplace(table.name,
                    StockTable{value(arrow::Table::MakeEmpty(schema_for(table.columns))), {}, true, false});
                continue;
            }
            auto first = pieces.begin();
            auto stock = std::move(first->second);
            if (pieces.size() > 1) {
                std::vector<Table> ordered{stock.table};
                for (auto part = std::next(first); part != pieces.end(); ++part) {
                    ordered.push_back(part->second.table);
                    stock.promoted_integers.merge(part->second.promoted_integers);
                    stock.pandas_fallback |= part->second.pandas_fallback;
                }
                stock.table = value(arrow::ConcatenateTables(ordered));
            }
            result.tables.emplace(table.name, std::move(stock));
        }
        for (const auto name : {"order", "trade", "cancel"})
            if (!result.tables.count(name))
                result.tables.emplace(name, StockTable{
                    value(arrow::Table::MakeEmpty(schema_for(detail::default_columns(name)))), {}, true, false});
        return result;
    }

    std::optional<std::vector<TableResult>> completed() {
        std::lock_guard lock(mutex_);
        if (failure_) std::rethrow_exception(failure_);
        if (remaining_) return std::nullopt;
        return tables_;
    }

private:
    struct Task {
        Query query;
        std::size_t table;
        std::string path;
        double weight;
    };

    struct Lighter {
        bool operator()(const std::shared_ptr<Task>& left, const std::shared_ptr<Task>& right) const {
            if (left->weight != right->weight) return left->weight < right->weight;
            if (left->table != right->table) return left->table > right->table;
            if (left->query.codes.front() != right->query.codes.front())
                return left->query.codes.front() > right->query.codes.front();
            return left->path > right->path;
        }
    };

    struct StockWork {
        std::size_t pending = 0;
        std::array<std::map<std::string, StockTable>, 3> parts;
    };

    void stop() {
        {
            std::lock_guard lock(mutex_);
            stopping_ = true;
        }
        changed_.notify_all();
    }

    void enqueue(Query query, std::size_t index, std::string path) {
        double weight = 0;
        const auto& name = query.table.name;
        for (const auto& code : query.codes) {
            const auto rows = plan_.l1_trade_counts.find(code);
            const auto cost = plan_.workload.find(code);
            weight += rows != plan_.l1_trade_counts.end() ? static_cast<double>(rows->second) + 1
                : cost != plan_.workload.end() ? cost->second + 1 : 1;
        }
        weight *= name == "order" ? 3 : name == "trade" ? 2 : 1;
        queue_.push(std::make_shared<Task>(Task{std::move(query), index, std::move(path), weight}));
    }

    ReadResult fetch_task(const Task& task, Metrics& metrics) {
        task.query.sql();
        auto delay = limits_.backoff;
        for (unsigned retry = 0; ; ++retry) {
            {
                std::lock_guard lock(mutex_);
                if (stopping_) throw std::runtime_error("Doris stream cancelled");
                if (++tables_[task.table].attempts > 4096)
                    throw std::runtime_error("Doris range exhausted its query attempt budget");
            }
            auto result = fetch_(task.query, limits_, metrics);
            if (result.state != ReadState::retryable) return result;
            if (retry == limits_.retries)
                throw std::runtime_error(task.query.table.name + " range " + task.query.codes.front() + ".." +
                    task.query.codes.back() + " exhausted retries: " + result.diagnostic);
            ++metrics.retries;
            std::unique_lock lock(mutex_);
            changed_.wait_for(lock, delay, [&] { return stopping_; });
            delay *= 2;
        }
    }

    void execute(const Task& task) {
        const auto& query = task.query;
        Metrics metrics;
        auto result = fetch_task(task, metrics);
        const bool split = result.state == ReadState::budget ||
            (result.payload && result.payload->size() > static_cast<std::int64_t>(limits_.max_bytes));
        if (split) {
            auto [left, right] = detail::bisect(query);
            std::lock_guard lock(mutex_);
            auto& table = tables_[task.table];
            table.metrics.add(metrics);
            ++table.metrics.splits;
            ++remaining_;
            // A split by time makes both children responsible for the same stock.
            if (query.codes.size() == 1) ++stocks_.at(query.codes.front()).pending;
            enqueue(std::move(left), task.table, task.path + '0');
            enqueue(std::move(right), task.table, task.path + '1');
        } else {
            auto groups = result.payload ? detail::parse_groups(query, *result.payload, limits_, metrics)
                                         : std::move(result.stocks);
            const auto bytes = count_bytes(groups);
            std::lock_guard lock(mutex_);
            auto& table = tables_[task.table];
            if (bytes > limits_.page_bytes - table.retained_bytes)
                throw std::runtime_error("one table's retained Arrow pages exceed its memory budget");
            table.retained_bytes += bytes;
            table.metrics.add(metrics);
            for (const auto& code : query.codes) {
                auto& stock = stocks_.at(code);
                auto present = groups.extract(code);
                if (!present.empty())
                    stock.parts[task.table].emplace(task.path, std::move(present.mapped()));
                --stock.pending;
            }
            if (!groups.empty()) throw std::logic_error("SQL page returned a foreign stock group");
            --remaining_;
        }
        changed_.notify_all();
    }

    void work() {
        try {
            for (;;) {
                std::shared_ptr<Task> task;
                {
                    std::unique_lock lock(mutex_);
                    changed_.wait(lock, [&] { return stopping_ || !remaining_ || !queue_.empty(); });
                    if (stopping_ || !remaining_) return;
                    task = queue_.top();
                    queue_.pop();
                }
                execute(*task);
            }
        } catch (...) {
            {
                std::lock_guard lock(mutex_);
                if (!failure_) failure_ = std::current_exception();
                stopping_ = true;
            }
            changed_.notify_all();
        }
    }

    const Plan& plan_;
    const Fetch& fetch_;
    Options limits_;
    std::vector<TableResult> tables_;
    std::unordered_map<std::string, StockWork> stocks_;
    std::priority_queue<std::shared_ptr<Task>, std::vector<std::shared_ptr<Task>>, Lighter> queue_;
    std::mutex mutex_;
    std::condition_variable changed_;
    std::size_t remaining_ = 0;
    bool stopping_ = false;
    std::exception_ptr failure_;
    std::vector<std::jthread> workers_;
};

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

    void observe(const Page& page, const std::vector<TableResult>& tables) {
        if (!plan_.adaptive || !plan_.l1_trade_counts.empty()) return;
        auto& block = blocks_[page.block];
        const auto n = page.codes.size();
        auto width = block.codes.size();
        double observed_load = 0;
        for (const auto& table : tables) {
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
    binary_wire_bytes += m.binary_wire_bytes;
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
        {"binary_wire_bytes", binary_wire_bytes},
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
    if (const auto* value = std::getenv("DORIS_STREAM_TRANSPORT")) {
        const std::string_view mode(value);
        if (mode == "legacy_tsv")
            return doris_source(calendar, workers, prepared_client, DorisTransport::legacy_tsv);
        if (!mode.empty() && mode != "binary")
            throw std::invalid_argument("DORIS_STREAM_TRANSPORT must be binary or legacy_tsv");
    }
    return doris_source(calendar, workers, prepared_client, DorisTransport::binary);
}

Fetch doris_source(const std::filesystem::path& calendar, unsigned workers,
                   const std::filesystem::path& prepared_client, DorisTransport transport) {
#ifdef DORIS_STREAM_LIVE
    if (transport == DorisTransport::binary) return detail::binary_source(calendar, workers);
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
    (void)transport;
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
    const auto start = [&](const PageCursor::Page& page) {
        return std::make_unique<PageWork>(plan, page.codes, fetch, options);
    };
    auto page = cursor.next();
    auto building = page ? start(*page) : nullptr;
    while (page) {
        std::optional<PageCursor::Page> next;
        std::unique_ptr<PageWork> prefetched;
        bool measured = false;
        for (const auto& code : page->codes) {
            auto stock = building->take(code);
            if (!measured) {
                if (const auto tables = building->completed()) {
                    cursor.observe(*page, *tables);
                    for (const auto& table : *tables) metrics.add(table.metrics);
                    next = cursor.next();
                    if (next) prefetched = start(*next);
                    measured = true;
                }
            }
            consume(std::move(stock));
            ++metrics.stocks;
        }
        if (!measured) throw std::logic_error("Doris page completion lost");
        ++metrics.completed_pages;
        building = std::move(prefetched);
        page = std::move(next);
    }
    if (lease) lease->release();
    metrics.wall_seconds = elapsed(started);
    return metrics;
}
}
