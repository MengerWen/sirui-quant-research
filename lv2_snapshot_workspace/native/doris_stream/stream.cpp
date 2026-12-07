#include "internal.hpp"
#include "adaptive.hpp"

#include <arrow/util/byte_size.h>

#include <algorithm>
#include <cmath>
#include <condition_variable>
#include <cstdlib>
#include <deque>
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
            width = std::min(remaining.size(), width * (learned ? limits_.query_workers : 1));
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

struct RetryRetainedWindow {};

class PageWork {
public:
    PageWork(const Plan& plan, const Fetch& fetch, const Options& options, bool measure_memory)
        : plan_(plan), fetch_(fetch), limits_(options), live_(fetch.target<detail::LiveFetch>()),
          measure_memory_(measure_memory), sizing_(live_ && plan.adaptive ? plan.tables.size() : 0),
          cursor_(plan, limits_, live_, sizing_.empty() ? nullptr : &sizing_),
          control_(options.first_row_target_seconds),
          external_(options.stop, [this] { cancel_.request_stop(); }) {
        limits_.stop = cancel_.get_token();
        retained_per_table_ = limits_.page_bytes / plan.tables.size();
        current_ = next_input();
        try {
            for (unsigned i = 0; i < options.query_workers; ++i)
                workers_.emplace_back([this] { work(); });
        } catch (...) {
            stop();
            throw;
        }
    }

    ~PageWork() { stop(); }

    const Codes* codes() const { return current_ ? &current_->page.codes : nullptr; }
    unsigned increases() const { return control_.increases(); }
    unsigned decreases() const { return control_.decreases(); }

    Stock take(const std::string& code) {
        StockWork ready;
        {
            std::unique_lock lock(mutex_);
            const auto stock = current_->stocks.find(code);
            changed_.wait(lock, limits_.stop, [&] {
                return failure_ || current_->overflow || stock->second.pending == 0;
            });
            check_failure();
            if (current_->overflow) throw RetryRetainedWindow{};
            ready = std::move(current_->stocks.extract(stock).mapped());
        }
        Stock result{plan_.date, code, {}};
        for (std::size_t index = 0; index < plan_.tables.size(); ++index) {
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

    void advance(Metrics& metrics) {
        std::lock_guard lock(mutex_);
        check_failure();
        if (!current_->complete()) throw std::logic_error("Doris page completion lost");
        observe_layout();
        for (const auto& table : current_->tables) metrics.add(table.metrics);
        ++metrics.completed_pages;
        current_.reset();
        if (!retries_.empty()) start_retry();
        else if (next_) current_ = std::move(next_);
        else current_ = next_input();
        changed_.notify_all();
    }

    void retry(std::size_t consumed, std::uint64_t consumed_rows, Metrics& metrics) {
        std::unique_lock lock(mutex_);
        changed_.wait(lock, limits_.stop, [&] { return failure_ || !current_->active; });
        check_failure();
        for (auto& table : current_->tables) {
            table.metrics.retained_rows = 0;
            metrics.add(table.metrics);
        }
        metrics.retained_rows += consumed_rows;
        ++metrics.splits;
        auto page = std::move(current_->page);
        const auto middle = consumed + std::max<std::size_t>(1, (page.codes.size() - consumed) / 2);
        if (middle < page.codes.size())
            retries_.push_front({page.block, page.start + middle, Codes(page.codes.begin() + middle, page.codes.end())});
        retries_.push_front({page.block, page.start + consumed, Codes(page.codes.begin() + consumed, page.codes.begin() + middle)});
        current_.reset();
        start_retry();
        changed_.notify_all();
    }

private:
    struct Task {
        Query query;
        std::size_t table;
        std::string path;
        double weight;
        double density;
        std::uint64_t epoch = 0;
        bool saturated = false;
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

    struct WindowWork {
        PageCursor::Page page;
        std::vector<TableResult> tables;
        std::unordered_map<std::string, StockWork> stocks;
        std::priority_queue<std::shared_ptr<Task>, std::vector<std::shared_ptr<Task>>, Lighter> queue;
        unsigned active = 0;
        bool overflow = false;
        bool observed = false;

        bool complete() const { return queue.empty() && !active && !overflow; }
    };

    struct Dispatch {
        WindowWork* window = nullptr;
        std::shared_ptr<Task> task;
    };

    void check_failure() const {
        if (failure_) std::rethrow_exception(failure_);
        if (limits_.stop.stop_requested()) throw std::runtime_error("Doris stream cancelled");
    }

    void stop() {
        {
            std::lock_guard lock(mutex_);
            stopping_ = true;
        }
        cancel_.request_stop();
        changed_.notify_all();
    }

    std::unique_ptr<WindowWork> make_window(PageCursor::Page page) {
        auto work = std::make_unique<WindowWork>();
        work->page = std::move(page);
        work->tables.resize(plan_.tables.size());
        const auto& codes = work->page.codes;
        for (const auto& code : codes)
            work->stocks.try_emplace(code, StockWork{plan_.tables.size(), {}});
        const auto seconds = sizing_.empty() ? 0. : live_->window().seconds_left;
        for (std::size_t index = 0; index < plan_.tables.size(); ++index) {
            const auto& table = plan_.tables[index];
            if (sizing_.empty()) {
                for (auto range : plan_.table_pages(codes, table.name))
                    enqueue(*work, {plan_.date, std::move(range), table, plan_.upper_bound}, index, {});
            } else {
                for (std::size_t offset = 0; offset < codes.size();) {
                    const auto width = sizing_[index].width(plan_, std::span(codes).subspan(offset), limits_, seconds);
                    Codes range(codes.begin() + offset, codes.begin() + offset + width);
                    enqueue(*work, {plan_.date, std::move(range), table, plan_.upper_bound}, index, {});
                    offset += width;
                }
            }
        }
        return work;
    }

    std::unique_ptr<WindowWork> next_input() {
        if (!end_of_input_) {
            if (auto page = cursor_.next()) return make_window(std::move(*page));
            end_of_input_ = true;
        }
        return nullptr;
    }

    void start_retry() {
        current_ = make_window(std::move(retries_.front()));
        retries_.pop_front();
    }

    void observe_layout() {
        if (current_->complete() && !current_->observed) {
            cursor_.observe(current_->page, current_->tables);
            current_->observed = true;
        }
    }

    void enqueue(WindowWork& work, Query query, std::size_t index, std::string path) {
        double density = 0;
        const auto& name = query.table.name;
        for (const auto& code : query.codes) density += detail::density_weight(plan_, code);
        const auto weight = density * (name == "order" ? 3 : name == "trade" ? 2 : 1);
        work.queue.push(std::make_shared<Task>(Task{std::move(query), index, std::move(path), weight, density}));
    }

    void penalize(const Task& task) {
        if (live_ && task.epoch == control_.epoch()) control_.penalize();
    }

    ReadResult fetch_task(WindowWork& work, const Task& task, Metrics& metrics) {
        if (!live_) task.query.sql();
        auto delay = limits_.backoff;
        for (unsigned retry = 0; ; ++retry) {
            {
                std::lock_guard lock(mutex_);
                check_failure();
                if (++work.tables[task.table].attempts > 4096)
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
            penalize(task);
            changed_.wait_for(lock, limits_.stop, delay, [&] { return stopping_; });
            delay *= 2;
        }
    }

    void execute(WindowWork& work, const Task& task) {
        const auto& query = task.query;
        Metrics metrics;
        auto result = fetch_task(work, task, metrics);
        const bool split = result.state == ReadState::budget ||
            (result.payload && result.payload->size() > static_cast<std::int64_t>(limits_.max_bytes));
        Groups groups;
        std::uint64_t bytes = 0;
        if (!split) {
            groups = result.payload ? detail::parse_groups(query, *result.payload, limits_, metrics)
                                    : std::move(result.stocks);
            bytes = result.retained_capacity ? result.retained_capacity
                : (!sizing_.empty() ? retained_capacity(groups) : count_bytes(groups));
        }

        std::lock_guard lock(mutex_);
        auto& table = work.tables[task.table];
        table.metrics.add(metrics);
        if (limits_.query_observer) limits_.query_observer(query, metrics, split && !work.overflow);
        if (metrics.trading_window_wait_seconds > 0 && live_) control_.capacity(0);
        if (split && !work.overflow) {
            auto [left, right] = detail::bisect(query);
            penalize(task);
            ++table.metrics.splits;
            // A split by time makes both children responsible for the same stock.
            if (query.codes.size() == 1) ++work.stocks.at(query.codes.front()).pending;
            enqueue(work, std::move(left), task.table, task.path + '0');
            enqueue(work, std::move(right), task.table, task.path + '1');
        } else if (!split) {
            const bool same_intervals = query.table.intervals == plan_.tables[task.table].intervals;
            if (!sizing_.empty() && same_intervals) {
                sizing_[task.table].observe(metrics, task.density, bytes);
                learned_ |= sizing_[task.table].bytes_per_weight() > 0;
            }
            if (!work.overflow && bytes > retained_per_table_ - table.retained_bytes) {
                if (sizing_.empty() || work.page.codes.size() <= 1)
                    throw std::runtime_error("one table's retained Arrow pages exceed its memory budget");
                work.overflow = true;
                penalize(task);
            }
            if (!work.overflow) {
                table.retained_bytes += bytes;
                for (const auto& code : query.codes) {
                    auto& stock = work.stocks.at(code);
                    auto present = groups.extract(code);
                    if (!present.empty())
                        stock.parts[task.table].emplace(task.path, std::move(present.mapped()));
                    --stock.pending;
                }
                if (!groups.empty()) throw std::logic_error("SQL page returned a foreign stock group");
                if (live_ && same_intervals && metrics.queries == 1 && !metrics.retries &&
                        !metrics.connection_opens && !metrics.trading_window_wait_seconds && task.path.empty())
                    control_.observe({task.table, static_cast<double>(detail::page_load(metrics)),
                        metrics.first_row_seconds + metrics.lock_wait_seconds, metrics.after_first_row_seconds},
                        task.epoch, task.saturated);
            }
        }
        --work.active;
        std::erase(active_, &task);
        changed_.notify_all();
    }

    unsigned memory_capacity(unsigned windows) const {
        if (!measure_memory_) return limits_.query_workers;
        const auto available = scope_memory_headroom(windows * limits_.page_bytes);
        return static_cast<unsigned>(std::min<std::uint64_t>(limits_.query_workers,
            available / detail::working_bytes(limits_.max_bytes)));
    }

    Dispatch dispatch() {
        if (!current_ || current_->overflow || active_.size() >= limits_.query_workers) return {};
        auto* work = current_.get();
        if (work->queue.empty() && retries_.empty() && next_) work = next_.get();
        const auto may_prefetch = retries_.empty() && !next_ && !end_of_input_ && current_->queue.empty() &&
            (current_->complete() || (live_ && (sizing_.empty() || learned_)));
        if (work->overflow || (work->queue.empty() && !may_prefetch)) return {};

        const auto lookahead_capacity = may_prefetch ? memory_capacity(2) : 0;
        const bool prefetch_admitted = lookahead_capacity > active_.size();
        auto capacity = prefetch_admitted ? lookahead_capacity : memory_capacity(next_ ? 2 : 1);
        unsigned width = capacity;
        if (live_) {
            const auto now = Clock::now();
            if (now < wait_until_) return {};
            const auto window = live_->window();
            if (window.wait_seconds > 0) {
                control_.capacity(0);
                if (!trading_started_) trading_started_ = now;
                wait_until_ = now + std::chrono::duration_cast<Clock::duration>(
                    std::chrono::duration<double>(std::min(1., window.wait_seconds)));
                return {};
            }
            if (trading_started_) {
                current_->tables.front().metrics.trading_window_wait_seconds += elapsed(*trading_started_);
                trading_started_.reset();
            }
            capacity = std::min(capacity, window.account_workers);
            if (window.seconds_left <= 5.) {
                control_.capacity(0);
                width = std::min(1U, capacity);
            } else {
                control_.capacity(capacity);
                const auto pending = current_->queue.size() + (next_ && !next_->overflow ? next_->queue.size() : 0);
                const auto available = active_.size() + pending + prefetch_admitted;
                control_.probe(static_cast<unsigned>(std::min<std::size_t>(capacity, available)));
                width = control_.level();
            }
        }
        if (!capacity && active_.empty() && work == current_.get() && !work->queue.empty())
            throw std::runtime_error("Doris stream has no admitted query capacity");
        if (active_.size() >= width) return {};

        if (prefetch_admitted) {
            // 最多保留相邻两个窗口，共用同一组在途查询预算。
            observe_layout();
            next_ = next_input();
            if (next_) work = next_.get();
        }
        if (work->queue.empty()) return {};
        auto task = work->queue.top();
        work->queue.pop();
        ++work->active;
        task->epoch = control_.epoch();
        active_.push_back(task.get());
        if (active_.size() == width)
            for (auto* running : active_)
                if (running->epoch == task->epoch) running->saturated = true;
        auto& peak = work->tables[task->table].metrics.peak_query_workers;
        peak = std::max(peak, static_cast<unsigned>(active_.size()));
        changed_.notify_all();
        return {work, std::move(task)};
    }

    void work() {
        try {
            for (;;) {
                Dispatch next;
                {
                    std::unique_lock lock(mutex_);
                    changed_.wait_for(lock, limits_.stop, std::chrono::seconds(1), [&] {
                        if (stopping_ || limits_.stop.stop_requested()) return true;
                        next = dispatch();
                        return bool(next.task);
                    });
                    if (stopping_ || limits_.stop.stop_requested()) return;
                }
                if (next.task) execute(*next.window, *next.task);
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
    const detail::LiveFetch* live_;
    const bool measure_memory_;
    std::vector<detail::PageSizer> sizing_;
    PageCursor cursor_;
    detail::Concurrency control_;
    std::uint64_t retained_per_table_ = 0;
    std::unique_ptr<WindowWork> current_, next_;
    std::deque<PageCursor::Page> retries_;
    std::vector<Task*> active_;
    std::mutex mutex_;
    std::condition_variable_any changed_;
    bool stopping_ = false, end_of_input_ = false, learned_ = false;
    std::exception_ptr failure_;
    Clock::time_point wait_until_{};
    std::optional<Clock::time_point> trading_started_;
    std::stop_source cancel_;
    std::stop_callback<std::function<void()>> external_;
    std::vector<std::jthread> workers_;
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
            || !options.query_workers || options.query_workers > max_query_workers || options.retries > 5
            || options.backoff.count() < 0 || options.backoff.count() > 1000
            || options.inflight_bytes < detail::working_bytes(1)
            || !std::isfinite(options.first_row_target_seconds) || options.first_row_target_seconds < 0
            || options.page_bytes < (1 << 20) || options.page_bytes > (4ULL << 30))
        throw std::invalid_argument("invalid Doris stream plan or resource limits");
    auto limits = options;
    const auto live = fetch.target<detail::LiveFetch>();
    const bool adaptive = plan.adaptive && live;
    const auto headroom = live ? scope_memory_headroom(0) : 0;
    if (headroom) limits.inflight_bytes = std::min(limits.inflight_bytes, headroom);
    if (limits.inflight_bytes < detail::working_bytes(1))
        throw std::runtime_error("Doris stream has no admitted page memory");
    limits.max_bytes = std::min<std::uint64_t>(limits.max_bytes, limits.inflight_bytes / detail::working_bytes(1));
    limits.query_workers = std::min<std::uint64_t>(limits.query_workers,
        limits.inflight_bytes / detail::working_bytes(limits.max_bytes));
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
    PageWork work(plan, fetch, limits, headroom != 0);
    while (const auto* codes = work.codes()) {
        std::size_t consumed = 0;
        std::uint64_t consumed_rows = 0;
        try {
            for (const auto& code : *codes) {
                auto stock = work.take(code);
                if (adaptive)
                    for (const auto& [name, table] : stock.tables) consumed_rows += table.table->num_rows();
                consume(std::move(stock));
                ++metrics.stocks;
                ++consumed;
            }
        } catch (const RetryRetainedWindow&) {
            work.retry(consumed, consumed_rows, metrics);
            continue;
        }
        work.advance(metrics);
    }
    metrics.concurrency_increases = work.increases();
    metrics.concurrency_decreases = work.decreases();
    metrics.wall_seconds = elapsed(started);
    return metrics;
}
}
