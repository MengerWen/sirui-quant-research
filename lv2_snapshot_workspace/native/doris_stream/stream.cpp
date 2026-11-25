#include "internal.hpp"
#include "adaptive.hpp"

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
#include <unordered_set>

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

std::uint64_t buffer_capacity(const arrow::ArrayData& array, std::unordered_set<const arrow::Buffer*>& seen) {
    std::uint64_t bytes = 0;
    for (auto buffer : array.buffers) {
        if (!buffer) continue;
        while (auto parent = buffer->parent()) buffer = std::move(parent);
        if (seen.insert(buffer.get()).second) bytes += buffer->capacity();
    }
    for (const auto& child : array.child_data) bytes += buffer_capacity(*child, seen);
    if (array.dictionary) bytes += buffer_capacity(*array.dictionary, seen);
    return bytes;
}

std::uint64_t retained_capacity(const Groups& groups) {
    // Legacy TSV stock slices can share the same larger backing allocation.
    std::unordered_set<const arrow::Buffer*> seen;
    std::uint64_t bytes = 0;
    for (const auto& [code, stock] : groups)
        for (const auto& column : stock.table->columns())
            for (const auto& chunk : column->chunks())
                bytes += buffer_capacity(*chunk->data(), seen);
    return bytes;
}

struct RetryRetainedWindow {};

class PageWork {
public:
    PageWork(const Plan& plan, const Codes& codes, const Fetch& fetch, const Options& options,
             detail::Concurrency* control, std::vector<detail::PageSizer>* sizing, bool measure_memory)
        : plan_(plan), fetch_(fetch), limits_(options), tables_(plan.tables.size()),
          external_(options.stop, [this] { cancel_.request_stop(); }), control_(control), sizing_(sizing),
          live_(fetch.target<detail::LiveFetch>()), measure_memory_(measure_memory),
          can_shrink_(sizing && codes.size() > 1) {
        limits_.stop = cancel_.get_token();
        limits_.page_bytes /= tables_.size();
        for (const auto& code : codes)
            stocks_.try_emplace(code, StockWork{tables_.size(), {}});
        for (std::size_t index = 0; index < tables_.size(); ++index) {
            const auto& table = plan.tables[index];
            if (sizing_) {
                const auto available = live_->window().seconds_left;
                for (std::size_t offset = 0; offset < codes.size();) {
                    const auto width = (*sizing_)[index].width(plan_, std::span(codes).subspan(offset),
                        limits_, available);
                    Codes page(codes.begin() + offset, codes.begin() + offset + width);
                    enqueue({plan.date, std::move(page), table, plan.upper_bound}, index, {});
                    offset += width;
                }
            } else {
                for (auto page : plan.table_pages(codes, table.name))
                    enqueue({plan.date, std::move(page), table, plan.upper_bound}, index, {});
            }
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
            changed_.wait(lock, limits_.stop, [&] {
                return failure_ || retained_overflow_ || stock->second.pending == 0;
            });
            check_failure();
            if (retained_overflow_) throw RetryRetainedWindow{};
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
        check_failure();
        if (retained_overflow_) throw RetryRetainedWindow{};
        if (remaining_) return std::nullopt;
        if (sizing_) learn();
        return tables_;
    }

    std::vector<TableResult> abandon() {
        // Overflow stops dispatch. Let active queries finish so their metrics
        // and retained-capacity observations are available before retrying.
        workers_.clear();
        check_failure();
        learn();
        return std::move(tables_);
    }

private:
    struct Task {
        Query query;
        std::size_t table;
        std::string path;
        double weight;
        double density;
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

    void check_failure() const {
        if (failure_) std::rethrow_exception(failure_);
        if (limits_.stop.stop_requested()) throw std::runtime_error("Doris stream cancelled");
    }

    void stop() {
        bool unfinished;
        {
            std::lock_guard lock(mutex_);
            stopping_ = true;
            unfinished = remaining_ != 0;
        }
        if (unfinished) cancel_.request_stop();
        changed_.notify_all();
    }

    void enqueue(Query query, std::size_t index, std::string path) {
        double density = 0;
        const auto& name = query.table.name;
        for (const auto& code : query.codes) density += detail::density_weight(plan_, code);
        const auto weight = density * (name == "order" ? 3 : name == "trade" ? 2 : 1);
        queue_.push(std::make_shared<Task>(Task{std::move(query), index, std::move(path), weight, density}));
        ++queued_[index];
    }

    ReadResult fetch_task(const Task& task, Metrics& metrics) {
        if (!live_) task.query.sql();
        auto delay = limits_.backoff;
        for (unsigned retry = 0; ; ++retry) {
            {
                std::lock_guard lock(mutex_);
                if (stopping_ || limits_.stop.stop_requested()) throw std::runtime_error("Doris stream cancelled");
                if (++tables_[task.table].attempts > 4096)
                    throw std::runtime_error("Doris range exhausted its query attempt budget");
            }
            Metrics attempt;
            auto result = fetch_(task.query, limits_, attempt);
            metrics.add(attempt);
            if (result.state != ReadState::retryable) return result;
            if (retry == limits_.retries)
                throw std::runtime_error(task.query.table.name + " range " + task.query.codes.front() + ".." +
                    task.query.codes.back() + " exhausted retries: " + result.diagnostic);
            ++metrics.retries;
            std::unique_lock lock(mutex_);
            penalize();
            changed_.wait_for(lock, limits_.stop, delay, [&] { return stopping_; });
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
            penalize();
            auto& table = tables_[task.table];
            table.metrics.add(metrics);
            ++table.metrics.splits;
            ++remaining_;
            // A split by time makes both children responsible for the same stock.
            if (query.codes.size() == 1) ++stocks_.at(query.codes.front()).pending;
            enqueue(std::move(left), task.table, task.path + '0');
            enqueue(std::move(right), task.table, task.path + '1');
            if (control_) finish_group(task, metrics, false);
        } else {
            auto groups = result.payload ? detail::parse_groups(query, *result.payload, limits_, metrics)
                                         : std::move(result.stocks);
            const auto bytes = result.retained_capacity ? result.retained_capacity
                : (sizing_ ? retained_capacity(groups) : count_bytes(groups));
            std::lock_guard lock(mutex_);
            auto& table = tables_[task.table];
            table.metrics.add(metrics);
            if (sizing_ && query.table.intervals == plan_.tables[task.table].intervals)
                samples_.push_back({task.table, task.density, metrics, bytes});
            if (retained_overflow_ || bytes > limits_.page_bytes - table.retained_bytes) {
                if (!can_shrink_)
                    throw std::runtime_error("one table's retained Arrow pages exceed its memory budget");
                retained_overflow_ = true;
                penalize();
                changed_.notify_all();
                return;
            }
            table.retained_bytes += bytes;
            for (const auto& code : query.codes) {
                auto& stock = stocks_.at(code);
                auto present = groups.extract(code);
                if (!present.empty())
                    stock.parts[task.table].emplace(task.path, std::move(present.mapped()));
                --stock.pending;
            }
            if (!groups.empty()) throw std::logic_error("SQL page returned a foreign stock group");
            if (control_) finish_group(task, metrics, true);
            --remaining_;
        }
        changed_.notify_all();
    }

    void learn() {
        // All queries have finished before the next window uses the estimator.
        for (const auto& sample : samples_)
            (*sizing_)[sample.table].observe(sample.metrics, sample.weight, sample.retained_bytes);
    }

    void penalize() {
        if (control_ && !group_.penalized) {
            control_->penalize();
            group_.penalized = true;
            group_.qualified = false;
        }
    }

    void finish_group(const Task& task, const Metrics& metrics, bool complete) {
        if (!complete || metrics.queries != 1 || metrics.retries || metrics.connection_opens || !task.path.empty()
                || metrics.first_row_seconds <= 0 || !detail::page_load(metrics))
            group_.qualified = false;
        if (metrics.trading_window_wait_seconds > 0) {
            control_->capacity(0);
            group_.qualified = false;
        }
        const auto bytes = static_cast<double>(detail::page_load(metrics));
        const auto latency = metrics.first_row_seconds + metrics.lock_wait_seconds;
        if (group_.qualified && !control_->latency_ok(task.table, latency, group_.paired)) {
            group_.qualified = false;
            group_.penalized = true;
        }
        group_.bytes += bytes;
        group_.low_bytes = std::min(group_.low_bytes, bytes);
        group_.high_bytes = std::max(group_.high_bytes, bytes);
        group_.stock_bytes = std::max(group_.stock_bytes, bytes / task.query.codes.size());
        group_.latency = std::max(group_.latency, latency);
        if (--group_.pending) return;
        if (group_.qualified && group_.high_bytes - group_.low_bytes <= group_.stock_bytes)
            control_->observe({group_.table, group_.bytes / group_.width, group_.bytes / elapsed(group_.begin),
                group_.latency, group_.stock_bytes}, group_.paired);
        else if (group_.paired)
            control_->discard_probe();
    }

    std::shared_ptr<Task> pop() {
        auto task = queue_.top();
        queue_.pop();
        --queued_[task->table];
        return task;
    }

    bool begin_group(std::unique_lock<std::mutex>& lock) {
        const auto window = live_->window();
        if (window.wait_seconds > 0) {
            control_->capacity(0);
            const auto start = Clock::now();
            const auto wait = std::chrono::duration<double>(std::min(60., window.wait_seconds));
            waiting_window_ = true;
            changed_.wait_for(lock, limits_.stop, wait, [&] { return stopping_; });
            waiting_window_ = false;
            tables_.front().metrics.trading_window_wait_seconds += elapsed(start);
            changed_.notify_all();
            return false;
        }
        auto capacity = std::min(window.account_workers, limits_.query_workers);
        if (measure_memory_) {
            const auto can_fit = scope_memory_headroom(0) / detail::working_bytes(limits_.max_bytes);
            capacity = static_cast<unsigned>(std::min<std::uint64_t>(capacity, can_fit));
        }
        control_->capacity(capacity);
        if (!capacity) throw std::runtime_error("Doris stream has no admitted query capacity");
        auto first = pop();
        const auto table = first->table;
        const auto paired = first->path.empty() && control_->can_probe(table, queued_[table] + 1);
        const auto width = paired ? control_->probe_width() : control_->level();
        group_ = {Clock::now(), table, 1, paired, true};
        ready_.push_back(std::move(first));
        std::vector<std::shared_ptr<Task>> deferred;
        while (ready_.size() < width && !queue_.empty()) {
            auto task = pop();
            if (task->table == table || !paired) ready_.push_back(std::move(task));
            else deferred.push_back(std::move(task));
        }
        for (auto& task : deferred) {
            ++queued_[task->table];
            queue_.push(std::move(task));
        }
        group_.pending = static_cast<unsigned>(ready_.size());
        group_.width = group_.pending;
        std::reverse(ready_.begin(), ready_.end());
        tables_[table].metrics.peak_query_workers = std::max(tables_[table].metrics.peak_query_workers, group_.pending);
        changed_.notify_all();
        return true;
    }

    void work() {
        try {
            for (;;) {
                std::shared_ptr<Task> task;
                {
                    std::unique_lock lock(mutex_);
                    changed_.wait(lock, limits_.stop, [&] {
                        return stopping_ || retained_overflow_ || !remaining_ ||
                            !ready_.empty() || (!waiting_window_ && !group_.pending && !queue_.empty());
                    });
                    if (stopping_ || retained_overflow_ || limits_.stop.stop_requested() || !remaining_) return;
                    if (!control_) {
                        task = pop();
                    } else {
                        if (ready_.empty() && !begin_group(lock)) continue;
                        task = std::move(ready_.back());
                        ready_.pop_back();
                    }
                }
                execute(*task);
            }
        } catch (...) {
            {
                std::lock_guard lock(mutex_);
                if (!failure_) failure_ = std::current_exception();
                stopping_ = true;
            }
            cancel_.request_stop();
            changed_.notify_all();
        }
    }

    const Plan& plan_;
    const Fetch& fetch_;
    Options limits_;
    std::vector<TableResult> tables_;
    std::unordered_map<std::string, StockWork> stocks_;
    std::priority_queue<std::shared_ptr<Task>, std::vector<std::shared_ptr<Task>>, Lighter> queue_;
    std::array<unsigned, 3> queued_{};
    std::mutex mutex_;
    std::condition_variable_any changed_;
    std::size_t remaining_ = 0;
    bool stopping_ = false;
    bool waiting_window_ = false;
    bool retained_overflow_ = false;
    std::exception_ptr failure_;
    std::stop_source cancel_;
    std::stop_callback<std::function<void()>> external_;
    detail::Concurrency* control_;
    std::vector<detail::PageSizer>* sizing_;
    const detail::LiveFetch* live_;
    bool measure_memory_;
    bool can_shrink_;
    struct Observation {
        std::size_t table;
        double weight;
        Metrics metrics;
        std::uint64_t retained_bytes;
    };
    std::vector<Observation> samples_;
    struct Group {
        Clock::time_point begin;
        std::size_t table = 0;
        unsigned pending = 0;
        bool paired = false, qualified = false;
        double bytes = 0, latency = 0;
        double low_bytes = std::numeric_limits<double>::infinity(), high_bytes = 0, stock_bytes = 0;
        unsigned width = 0;
        bool penalized = false;
    } group_;
    std::vector<std::shared_ptr<Task>> ready_;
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
    PageCursor(const Plan& plan, const Options& limits, const detail::LiveFetch* live,
               const std::vector<detail::PageSizer>* sizing)
        : plan_(plan), limits_(limits), live_(live), sizing_(sizing) {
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

    std::optional<Page> next(std::size_t max_width = std::numeric_limits<std::size_t>::max()) {
        if (index_ == blocks_.size()) return std::nullopt;
        const auto& block = blocks_[index_];
        const auto start = offset_;
        std::size_t end = std::min(start + block.width, block.codes.size());
        if (!plan_.workload.empty()) {
            const auto limit = block.workload[start] + plan_.workload_target / block.scale;
            end = std::max(start + 1, static_cast<std::size_t>(
                std::upper_bound(block.workload.begin(), block.workload.end(), limit) - block.workload.begin() - 1));
        }
        if (sizing_) {
            const auto remaining = std::span(block.codes).subspan(start);
            const auto seconds = live_->window().seconds_left;
            std::size_t width = 1;
            bool learned = false;
            for (const auto& table : *sizing_) {
                width = std::max(width, table.width(plan_, remaining, limits_, seconds));
                learned |= table.bytes_per_weight() > 0;
            }
            // One consumer window can hold several independently sized SQL
            // pages. Bound its predicted retained bytes before adding each code.
            width = std::min({remaining.size(), max_width, width * (learned ? limits_.query_workers : 1)});
            const auto peak_density = std::max_element(sizing_->begin(), sizing_->end(),
                [](const auto& l, const auto& r) { return l.window_bytes_per_weight() < r.window_bytes_per_weight(); });
            constexpr double retained_target_fraction = .60;
            const auto density = peak_density->window_bytes_per_weight();
            const auto weight_limit = density > 0
                ? retained_target_fraction * (limits_.page_bytes / sizing_->size()) / density
                : std::numeric_limits<double>::infinity();
            // Even if one stock exceeds the prediction, try it against the hard cap.
            double weight = detail::density_weight(plan_, remaining.front());
            end = start + 1;
            while (end - start < width) {
                weight += detail::density_weight(plan_, block.codes[end]);
                if (weight > weight_limit) break;
                ++end;
            }
        } else if (!plan_.l1_trade_counts.empty()) {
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

    std::optional<Page> shrink(const Page& page, std::size_t consumed) {
        index_ = page.block;
        offset_ = page.start + consumed;
        return next(std::max<std::size_t>(1, (page.codes.size() - consumed) / 2));
    }

    void observe(const Page& page, const std::vector<TableResult>& tables) {
        if (sizing_ || !plan_.adaptive || !plan_.l1_trade_counts.empty()) return;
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
    const Options& limits_;
    const detail::LiveFetch* live_;
    const std::vector<detail::PageSizer>* sizing_;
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
    const auto time = detail::timestamp_ns(text);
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
    text_wire_bytes += m.text_wire_bytes;
    connection_opens += m.connection_opens;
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
    first_row_seconds += m.first_row_seconds;
    after_first_row_seconds += m.after_first_row_seconds;
    peak_query_workers = std::max(peak_query_workers, m.peak_query_workers);
    concurrency_increases += m.concurrency_increases;
    concurrency_decreases += m.concurrency_decreases;
}

Json Metrics::json() const {
    return {{"queries", queries}, {"read_rows", read_rows}, {"bytes_read", bytes},
        {"binary_wire_bytes", binary_wire_bytes}, {"text_wire_bytes", text_wire_bytes},
        {"connection_opens", connection_opens},
        {"retained_rows", retained_rows}, {"discarded_rows", read_rows > retained_rows ? read_rows - retained_rows : 0},
        {"retries", retries}, {"splits", splits}, {"completed_pages", completed_pages}, {"stocks", stocks},
        {"max_completed_query_rows", max_completed_query_rows}, {"max_completed_query_bytes", max_completed_query_bytes},
        {"drain_seconds", drain_seconds}, {"lock_wait_seconds", lock_wait_seconds},
        {"trading_window_wait_seconds", trading_window_wait_seconds}, {"parse_seconds", parse_seconds},
        {"group_seconds", group_seconds}, {"wall_seconds", wall_seconds},
        {"first_row_seconds", first_row_seconds}, {"after_first_row_seconds", after_first_row_seconds},
        {"peak_query_workers", peak_query_workers}, {"concurrency_increases", concurrency_increases},
        {"concurrency_decreases", concurrency_decreases}};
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
        if (mode == "binary")
            return doris_source(calendar, workers, prepared_client, DorisTransport::binary);
        if (!mode.empty() && mode != "text_fast")
            throw std::invalid_argument("DORIS_STREAM_TRANSPORT must be text_fast, binary or legacy_tsv");
    }
    return doris_source(calendar, workers, prepared_client, DorisTransport::text_fast);
}

Fetch doris_source(const std::filesystem::path& calendar, unsigned workers,
                   const std::filesystem::path& prepared_client, DorisTransport transport) {
#ifdef DORIS_STREAM_LIVE
    if (transport == DorisTransport::legacy_tsv &&
            (!prepared_client.is_absolute() || !std::filesystem::is_regular_file(prepared_client)))
        throw std::invalid_argument("the prepared MySQL client must be an absolute executable path");
    return detail::mysql_source(calendar, workers, transport, prepared_client);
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
            || options.inflight_bytes < detail::working_bytes(1)
            || !std::isfinite(options.first_row_target_seconds) || options.first_row_target_seconds < 0
            || options.page_bytes < (1 << 20) || options.page_bytes > (4ULL << 30))
        throw std::invalid_argument("invalid Doris stream plan or resource limits");
    auto limits = options;
    const auto live = fetch.target<detail::LiveFetch>();
    const bool adaptive = plan.adaptive && live;
    const auto headroom = live ? scope_memory_headroom(0) : 0;
    if (live) {
        const auto window = live->window();
        if (headroom) limits.inflight_bytes = std::min(limits.inflight_bytes, headroom);
        if (limits.inflight_bytes < detail::working_bytes(1))
            throw std::runtime_error("Doris stream has no admitted page memory");
        limits.max_bytes = std::min<std::uint64_t>(limits.max_bytes, limits.inflight_bytes / detail::working_bytes(1));
        limits.query_workers = std::min({std::uint64_t(limits.query_workers), std::uint64_t(window.account_workers),
            limits.inflight_bytes / detail::working_bytes(limits.max_bytes)});
        if (!limits.query_workers) throw std::runtime_error("Doris stream has no admitted query workers");
    }
    std::optional<ResourceLedger::Lease> lease;
    if (ledger) {
        const auto reserve = [&](unsigned workers) {
            return limits.page_bytes * 2 + workers * detail::working_bytes(limits.max_bytes);
        };
        if (live) {
            const auto slots = ledger->snapshot().at("workers").get<unsigned>();
            limits.query_workers = std::min(limits.query_workers, slots);
            for (; limits.query_workers; --limits.query_workers) {
                const auto workers = limits.query_workers;
                const auto requested = workers + unsigned(workers > 1);
                if (requested > slots) continue;
                lease = ledger->try_acquire(requested, reserve(workers), "doris-stream", false,
                    headroom ? std::optional(headroom) : std::nullopt);
                if (lease) break;
            }
        } else {
            const auto workers = limits.query_workers;
            lease = ledger->try_acquire(workers + unsigned(workers > 1), reserve(workers), "doris-stream");
        }
        if (!lease) throw std::runtime_error("resource ledger did not admit Doris stream");
    }

    Metrics metrics;
    detail::Concurrency controller(options.first_row_target_seconds);
    std::vector<detail::PageSizer> sizing(plan.tables.size());
    PageCursor cursor(plan, limits, live, adaptive ? &sizing : nullptr);
    const auto start = [&](const PageCursor::Page& page) {
        return std::make_unique<PageWork>(plan, page.codes, fetch, limits,
            live ? &controller : nullptr, adaptive ? &sizing : nullptr, headroom != 0);
    };
    auto page = cursor.next();
    auto building = page ? start(*page) : nullptr;
    while (page) {
        std::optional<PageCursor::Page> next;
        std::unique_ptr<PageWork> prefetched;
        bool measured = false;
        std::size_t consumed = 0;
        std::uint64_t consumed_rows = 0;
        try {
            for (const auto& code : page->codes) {
                auto stock = building->take(code);
                if (!measured) {
                    if (const auto tables = building->completed()) {
                        cursor.observe(*page, *tables);
                        for (const auto& table : *tables) metrics.add(table.metrics);
                        next = cursor.next();
                        if (next) prefetched = start(*next);
                        measured = true;
                    } else if (adaptive) {
                        for (const auto& [name, table] : stock.tables) consumed_rows += table.table->num_rows();
                    }
                }
                consume(std::move(stock));
                ++metrics.stocks;
                ++consumed;
            }
        } catch (const RetryRetainedWindow&) {
            auto abandoned = building->abandon();
            building.reset();
            for (auto& table : abandoned) {
                table.metrics.retained_rows = 0;
                metrics.add(table.metrics);
            }
            metrics.retained_rows += consumed_rows;
            ++metrics.splits;
            page = cursor.shrink(*page, consumed);
            building = start(*page);
            continue;
        }
        if (!measured) throw std::logic_error("Doris page completion lost");
        ++metrics.completed_pages;
        building = std::move(prefetched);
        page = std::move(next);
    }
    if (lease) lease->release();
    metrics.concurrency_increases = controller.increases();
    metrics.concurrency_decreases = controller.decreases();
    metrics.wall_seconds = elapsed(started);
    return metrics;
}
}
