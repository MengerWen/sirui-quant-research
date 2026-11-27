#include "priority_pool.hpp"

#include <algorithm>

namespace b2 {
PrioritySlotPool::PrioritySlotPool(unsigned slots, std::uint64_t bytes, unsigned prefetch_days,
        unsigned publishers, bool ordered_publication)
    : slots_(slots), prefetch_(prefetch_days), publishers_(publishers),
      ordered_publication_(ordered_publication), bytes_(bytes), permits_(std::min(slots, 16U)) {
    require(slots >= 1 && slots <= 16 && prefetch_ >= 1 && prefetch_ <= 2 &&
        publishers_ >= 1 && publishers_ <= 4, "invalid fast slot pool limits");
    workers_.reserve(slots_);
    try {
        for (unsigned i = 0; i < slots_; ++i) workers_.emplace_back([this] { worker(); });
    } catch (...) {
        fail(std::current_exception());
        throw;
    }
}

bool PrioritySlotPool::take_slots(unsigned count) {
    unsigned acquired = 0;
    while (acquired < count && permits_.try_acquire()) ++acquired;
    if (acquired == count) return true;
    if (acquired) permits_.release(acquired);
    return false;
}

bool PrioritySlotPool::take_scoring_slots(unsigned count, bool probe_only) {
    const auto retained = std::min(count, overlap_scoring_slots_);
    if (!take_slots(count - retained)) return false;
    if (!probe_only) overlap_scoring_slots_ -= retained;
    else if (count > retained) permits_.release(count - retained);
    return true;
}

void PrioritySlotPool::return_slots(unsigned count) {
    if (stock_overlap_active_ && scoring_ + overlap_scoring_slots_ < slots_ - native_overlap_helpers) {
        const auto retained = std::min(count, slots_ - native_overlap_helpers - scoring_ - overlap_scoring_slots_);
        overlap_scoring_slots_ += retained;
        count -= retained;
    }
    if (count) permits_.release(count);
}

template<class Ready>
void PrioritySlotPool::wait_for_slots(std::unique_lock<std::mutex>& lock, Ready ready) {
    for (;;) {
        bool waiting_for_core = false;
        if (ready(waiting_for_core)) return;
        // Track S returns borrowed permits directly to the semaphore, so it
        // cannot notify the scheduler. Poll only when those permits block ready work.
        if (waiting_for_core) changed_.wait_for(lock, std::chrono::milliseconds(2));
        else changed_.wait(lock);
    }
}

PrioritySlotPool::~PrioritySlotPool() { fail(nullptr); }

void PrioritySlotPool::rethrow() const {
    if (error_) std::rethrow_exception(error_);
    require(!stopped_, "fast slot pool stopped");
}

void PrioritySlotPool::check() {
    const std::lock_guard lock(lock_);
    rethrow();
}

bool PrioritySlotPool::fail(std::exception_ptr error) {
    {
        const std::lock_guard lock(lock_);
        if (stopped_) return false;
        error_ = error;
        stopped_ = true;
    }
    changed_.notify_all();
    stop_.request_stop();
    return true;
}

ds::Metrics PrioritySlotPool::stream(const ds::Plan& plan, const ds::Fetch& fetch,
        const ds::Consumer& consume, ds::Options options) const {
    options.stop = stop_.get_token();
    return ds::stream(plan, fetch, consume, options);
}

void PrioritySlotPool::admit(std::uint64_t bytes) {
    memory_ += bytes;
    peak_memory_ = std::max(peak_memory_, memory_);
}

bool PrioritySlotPool::can_retain(std::uint64_t bytes, std::uint64_t graph) const {
    if (!pending_graphs_.empty()) graph = std::max(graph, *pending_graphs_.rbegin());
    // Queued stocks hold only input buffers. Leave enough room for the largest
    // waiting graph once active graphs return their memory.
    return bytes <= bytes_ - memory_ && graph <= bytes_ - (memory_ - graph_memory_) - bytes;
}

auto PrioritySlotPool::day(std::size_t index) -> Day& {
    const auto found = std::find_if(days_.begin(), days_.end(), [&](const auto& item) { return item.index == index; });
    if (found == days_.end()) throw std::logic_error("unknown scheduled date");
    return *found;
}

void PrioritySlotPool::begin(std::size_t index, std::uint64_t bytes, std::uint64_t compute_limit, Work publish) {
    std::unique_lock lock(lock_);
    require(bytes <= bytes_, "day exceeds shared memory budget");
    memory_waits_ += !can_retain(bytes);
    changed_.wait(lock, [&] {
        return stopped_ || (days_.size() < prefetch_ && resident_ < prefetch_ + publishers_ && can_retain(bytes));
    });
    rethrow();
    require(!closed_ && (days_.empty() || index > days_.back().index), "fast dates are out of order");
    days_.push_back(Day{index, {std::move(publish), bytes}, {}, compute_limit});
    admit(bytes);
    peak_resident_ = std::max(peak_resident_, ++resident_);
}

void PrioritySlotPool::submit(std::size_t index, StockClass kind, std::uint64_t score_bytes, Buffers buffers,
        Score work, unsigned slots, std::uint64_t input_bytes, bool protect_borrowing) {
    const auto bytes = std::max(score_bytes, input_bytes);
    std::unique_lock lock(lock_);
    require(bytes <= bytes_ && bytes <= day(index).compute_limit && slots >= 1 && slots <= slots_,
            "stock exceeds shared resource budget");
    require(!protect_borrowing || kind == StockClass::heavy, "only heavy stocks can protect native borrowing");
    const auto added = [&] {
        std::uint64_t total = 0;
        for (const auto& buffer : buffers)
            if (!retained_.contains(buffer.get())) total += buffer->capacity();
        return total;
    };
    const auto available = [&] { return can_retain(added(), bytes); };
    memory_waits_ += !available();
    changed_.wait(lock, [&] { return stopped_ || available(); });
    rethrow();
    auto& item = day(index);
    require(!item.sealed, "stock submitted after input finished");
    admit(added());
    for (const auto& buffer : buffers) ++retained_[buffer.get()];
    item.stocks[static_cast<std::size_t>(kind)].push_back(
        {bytes, score_bytes, std::move(buffers), std::move(work), slots, protect_borrowing});
    ++item.pending;
    pending_graphs_.insert(bytes);
    changed_.notify_all();
}

void PrioritySlotPool::release_input_locked(Buffers& buffers) {
    for (const auto& buffer : buffers) {
        const auto retained = retained_.find(buffer.get());
        if (--retained->second == 0) {
            memory_ -= buffer->capacity();
            retained_.erase(retained);
        }
    }
    buffers.clear();
}

void PrioritySlotPool::input_ready(std::size_t index, Stock& stock) {
    if (stock.buffers.empty() && stock.bytes == stock.score_bytes) return;
    const std::lock_guard lock(lock_);
    release_input_locked(stock.buffers);
    const auto released = stock.bytes - stock.score_bytes;
    stock.bytes = stock.score_bytes;
    day(index).compute_bytes -= released;
    graph_memory_ -= released;
    memory_ -= released;
    changed_.notify_all();
}

void PrioritySlotPool::ready() {
    for (auto item = days_.begin(); item != days_.end();) {
        if (!item->sealed || item->pending != 0) {
            if (ordered_publication_) break;
            ++item;
            continue;
        }
        if (item == days_.begin()) returned_ = 0;
        ready_.push_back(std::move(item->publication));
        item = days_.erase(item);
    }
    changed_.notify_all();
}

bool PrioritySlotPool::scoring_admitted(const Stock& stock) const {
    if (stock_overlap_active_)
        return scoring_ + stock.slots <= slots_ - native_overlap_helpers;
    // 重股活跃时，股票评分工位软上限为总工位的三分之一。
    // 普通股连续补位，其余工位可供原生助手和取数使用。
    // 小池或多工位股票至少能派出一个，取数工位仍由共享信号量约束。
    return protected_slots_ == 0 || scoring_ == protected_slots_ || scoring_ + stock.slots <= slots_ / 3;
}

bool PrioritySlotPool::priority_waiting() const {
    if (days_.empty()) return false;
    const auto& oldest = days_.front();
    for (std::size_t kind = 0; kind < oldest.stocks.size(); ++kind) {
        const auto& queue = oldest.stocks[kind];
        if (!queue.empty()) return (kind == 0 || oldest.sealed) && scoring_admitted(queue.front());
    }
    return false;
}

PrioritySlotPool::StockOverlap::~StockOverlap() {
    if (pool_) pool_->release_stock_overlap(day_, bytes_);
}

auto PrioritySlotPool::try_stock_overlap(std::size_t index, std::uint64_t minimum_bytes,
        std::uint64_t desired_bytes) -> StockOverlap {
    require(minimum_bytes <= desired_bytes, "invalid stock overlap reservation range");
    const std::lock_guard lock(lock_);
    rethrow();
    auto& item = day(index);
    const auto day_free = item.compute_limit - item.compute_bytes;
    const auto shared_free = bytes_ - memory_;
    const auto free = std::min(day_free, shared_free);
    const auto queued = pending_graphs_.empty() ? 0 : *pending_graphs_.rbegin();
    if (stock_overlap_active_ || slots_ <= native_overlap_helpers || service_waiters_
            || queued > free || minimum_bytes > free - queued) return {};
    // A1 can deliver the priority symbol before any ordinary scores are queued.
    // Leave room for the ordinary lanes even when the queue is still empty.
    const auto ordinary_slots = slots_ - native_overlap_helpers - 1;
    const auto headroom = std::max(queued, std::min(ordinary_slots * heavy_stock_bytes, free - minimum_bytes));
    const auto extra_bytes = std::min(desired_bytes, free - headroom);
    stock_overlap_active_ = true;
    // Keep idle scoring lanes out of the native semaphore so a helper cannot
    // take them between ordinary stocks. A1 and native work still share the rest.
    while (scoring_ + overlap_scoring_slots_ < slots_ - native_overlap_helpers && permits_.try_acquire())
        ++overlap_scoring_slots_;
    item.compute_bytes += extra_bytes;
    graph_memory_ += extra_bytes;
    admit(extra_bytes);
    return {*this, index, extra_bytes};
}

void PrioritySlotPool::release_stock_overlap(std::size_t index, std::uint64_t bytes) {
    const std::lock_guard lock(lock_);
    day(index).compute_bytes -= bytes;
    graph_memory_ -= bytes;
    memory_ -= bytes;
    stock_overlap_active_ = false;
    if (overlap_scoring_slots_) {
        permits_.release(overlap_scoring_slots_);
        overlap_scoring_slots_ = 0;
    }
    changed_.notify_all();
}

void PrioritySlotPool::seal(std::size_t index) {
    const std::lock_guard lock(lock_);
    rethrow();
    day(index).sealed = true;
    ready();
}

void PrioritySlotPool::acquire_extraction(unsigned slots, std::uint64_t bytes, std::size_t index) {
    std::unique_lock lock(lock_);
    require(slots < slots_ && bytes <= bytes_, "service exceeds shared resource budget");
    memory_waits_ += !can_retain(bytes);
    changed_.wait(lock, [&] { return stopped_ || can_retain(bytes); });
    rethrow();
    admit(bytes);
    ++service_waiters_;
    wait_for_slots(lock, [&](bool& waiting_for_core) {
        if (stopped_) return true;
        if (slots > slots_ - active_ || priority_waiting()) return false;
        if (take_slots(slots)) return true;
        waiting_for_core = true;
        return false;
    });
    --service_waiters_;
    if (stopped_) {
        memory_ -= bytes;
        rethrow();
    }
    observe();
    active_ += slots;
    peak_slots_ = std::max(peak_slots_, active_);
    extracting_ = index;
    changed_.notify_all();
}

void PrioritySlotPool::release_extraction(unsigned slots, std::uint64_t bytes) {
    const std::lock_guard lock(lock_);
    observe();
    active_ -= slots;
    return_slots(slots);
    memory_ -= bytes;
    extracting_.reset();
    changed_.notify_all();
}

auto PrioritySlotPool::next_publication() -> std::optional<Publication> {
    std::unique_lock lock(lock_);
    changed_.wait(lock, [&] { return stopped_ || !ready_.empty() || (closed_ && days_.empty()); });
    rethrow();
    if (ready_.empty()) return std::nullopt;
    observe();
    peak_publishing_ = std::max(peak_publishing_, ++publishing_);
    auto result = std::move(ready_.front());
    ready_.pop_front();
    return result;
}

void PrioritySlotPool::published(std::uint64_t reservation) {
    const std::lock_guard lock(lock_);
    observe();
    --publishing_;
    --resident_;
    memory_ -= reservation;
    changed_.notify_all();
}

void PrioritySlotPool::close() {
    const std::lock_guard lock(lock_);
    closed_ = true;
    changed_.notify_all();
}

void PrioritySlotPool::observe() {
    const auto now = Clock::now();
    const auto seconds = std::chrono::duration<double>(now - last_).count();
    const bool compute = computing_.size() > 1;
    const bool publish = publishing_ && scoring_;
    const bool extraction = extracting_ && !computing_.empty() && computing_.begin()->first < *extracting_;
    if (compute) overlap_ += seconds;
    if (publish) publish_overlap_ += seconds;
    if (extraction) extraction_overlap_ += seconds;
    if (compute || publish || extraction) cross_day_overlap_ += seconds;
    last_ = now;
}

void PrioritySlotPool::worker() {
    for (;;) {
        Stock stock;
        std::size_t index;
        bool heavy, borrowed;
        {
            std::unique_lock lock(lock_);
            const auto find = [&]() -> std::pair<std::size_t, std::size_t> {
                if (days_.empty()) return {2, 0};
                for (std::size_t i = 0; i < days_[0].stocks.size(); ++i)
                    if (!days_[0].stocks[i].empty()) return {0, i};
                if (days_.size() == 2) {
                    const auto light = static_cast<std::size_t>(StockClass::light);
                    const auto normal = static_cast<std::size_t>(StockClass::normal);
                    // A sealed date cannot submit more priority work. Fill its
                    // idle slots with ordinary stocks while the heavy tail runs.
                    if (!days_[1].stocks[light].empty()) return {1, light};
                    if (days_[0].sealed && !days_[1].stocks[normal].empty()) return {1, normal};
                }
                return {2, 0};
            };
            wait_for_slots(lock, [&](bool& waiting_for_core) {
                if (stopped_ || (closed_ && days_.empty())) return true;
                if (service_waiters_ && !priority_waiting()) return false;
                const auto [date, kind] = find();
                if (date == 2) return false;
                auto& item = days_[date];
                auto& candidate = item.stocks[kind].front();
                if (candidate.slots > slots_ - active_ || !scoring_admitted(candidate)) return false;
                const bool shared_full = candidate.bytes > bytes_ - memory_;
                const bool day_full = candidate.bytes > item.compute_limit - item.compute_bytes;
                if (!shared_full && !day_full) {
                    if (take_scoring_slots(candidate.slots)) return true;
                    waiting_for_core = true;
                    return false;
                }
                if (!candidate.waited_for_memory) {
                    candidate.waited_for_memory = true;
                    ++memory_waits_;
                    scoring_shared_memory_waits_ += shared_full;
                    scoring_day_memory_waits_ += day_full;
                    // Heavy native helpers borrow permits outside active_.
                    // Record whether the reservation is the only observed gate.
                    if (take_scoring_slots(candidate.slots, true)) {
                        ++scoring_memory_with_idle_permit_waits_;
                    } else {
                        ++scoring_memory_with_busy_permit_waits_;
                    }
                }
                return false;
            });
            if (stopped_ || days_.empty()) return;
            const auto [date, kind] = find();
            auto& item = days_[date];
            index = item.index;
            heavy = kind == static_cast<std::size_t>(StockClass::heavy);
            borrowed = date != 0;
            const bool priority = !borrowed && (heavy || item.sealed);
            if (priority) {
                ++priority_starts_;
                priority_overtakes_ += days_.size() == 2 &&
                    (!days_[1].stocks[2].empty() || (item.sealed && !days_[1].stocks[1].empty()));
            }
            if (borrowed) {
                ++borrowed_;
                borrowed_during_heavy_ += heavy_.contains(days_.front().index);
            }
            observe();
            ++computing_[index];
            if (heavy) ++heavy_[index];
            stock = std::move(item.stocks[kind].front());
            item.stocks[kind].pop_front();
            if (stock.protect_borrowing) {
                protected_slots_ += stock.slots;
                ++protected_stock_starts_;
            }
            pending_graphs_.erase(pending_graphs_.find(stock.bytes));
            item.compute_bytes += stock.bytes;
            graph_memory_ += stock.bytes;
            admit(stock.bytes);
            if (priority) {
                const auto reclaimed = std::min<std::uint64_t>(returned_, stock.slots);
                returned_ -= reclaimed;
                priority_reclaims_ += reclaimed;
            }
            active_ += stock.slots;
            scoring_ += stock.slots;
            peak_slots_ = std::max(peak_slots_, active_);
            peak_scoring_ = std::max(peak_scoring_, scoring_);
            // A priority job may have been holding back service and other work.
            changed_.notify_all();
        }
        try {
            const auto release = [&] { input_ready(index, stock); };
            stock.work(std::cref(release));
        } catch (...) {
            fail(std::current_exception());
        }
        stock.work = {};
        {
            const std::lock_guard lock(lock_);
            observe();
            if (--computing_.at(index) == 0) computing_.erase(index);
            if (heavy && --heavy_.at(index) == 0) heavy_.erase(index);
            if (stock.protect_borrowing) protected_slots_ -= stock.slots;
            returned_ += borrowed && days_.front().index != index;
            active_ -= stock.slots;
            scoring_ -= stock.slots;
            return_slots(stock.slots);
            memory_ -= stock.bytes;
            graph_memory_ -= stock.bytes;
            release_input_locked(stock.buffers);
            auto& item = day(index);
            item.compute_bytes -= stock.bytes;
            --item.pending;
            ready();
        }
    }
}

Json PrioritySlotPool::metrics() {
    const std::lock_guard lock(lock_);
    observe();
    return {{"peak_active_slots", peak_slots_}, {"peak_scoring_slots", peak_scoring_},
        {"peak_publication_workers", peak_publishing_},
        {"peak_resident_days", peak_resident_}, {"peak_reserved_bytes", peak_memory_},
        {"memory_backpressure_waits", memory_waits_}, {"priority_0_starts", priority_starts_},
        {"protected_stock_starts", protected_stock_starts_},
        {"scoring_shared_memory_waits", scoring_shared_memory_waits_},
        {"scoring_day_memory_waits", scoring_day_memory_waits_},
        {"scoring_memory_with_idle_permit_waits", scoring_memory_with_idle_permit_waits_},
        {"scoring_memory_with_busy_permit_waits", scoring_memory_with_busy_permit_waits_},
        {"priority_0_overtakes", priority_overtakes_}, {"priority_0_reclaims", priority_reclaims_},
        {"next_day_starts", borrowed_}, {"next_day_starts_during_oldest_heavy", borrowed_during_heavy_},
        {"stock_compute_overlap_seconds", overlap_}, {"compute_publish_overlap_seconds", publish_overlap_},
        {"next_day_extraction_overlap_seconds", extraction_overlap_}, {"cross_day_overlap_seconds", cross_day_overlap_}};
}
}  // namespace b2
