#include "priority_pool.hpp"

#include <algorithm>

namespace b2 {
PrioritySlotPool::PrioritySlotPool(unsigned slots, std::uint64_t bytes, unsigned prefetch_days)
    : slots_(slots), prefetch_(prefetch_days), bytes_(bytes), permits_(std::min(slots, 16U)) {
    require(slots >= 1 && slots <= 16 && prefetch_ >= 1 && prefetch_ <= 2, "invalid fast slot pool limits");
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
    const std::lock_guard lock(lock_);
    if (stopped_) return false;
    error_ = error;
    stopped_ = true;
    changed_.notify_all();
    return true;
}

void PrioritySlotPool::admit(std::uint64_t bytes) {
    memory_ += bytes;
    peak_memory_ = std::max(peak_memory_, memory_);
}

bool PrioritySlotPool::can_retain(std::uint64_t bytes, std::uint64_t graph) const {
    if (!pending_graphs_.empty()) graph = std::max(graph, *pending_graphs_.rbegin());
    // Queued stocks hold only input buffers. Leave enough room for the largest
    // waiting graph once active graphs return their memory.
    return bytes <= bytes_ - memory_ && bytes + graph <= bytes_ - (memory_ - graph_memory_);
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
        return stopped_ || (days_.size() < prefetch_ && resident_ < prefetch_ + 1 && can_retain(bytes));
    });
    rethrow();
    require(!closed_ && (days_.empty() || index > days_.back().index), "fast dates are out of order");
    days_.push_back(Day{index, {std::move(publish), bytes}, {}, compute_limit});
    admit(bytes);
    peak_resident_ = std::max(peak_resident_, ++resident_);
}

void PrioritySlotPool::submit(std::size_t index, StockClass kind, std::uint64_t bytes, Buffers buffers,
        Work work, unsigned slots) {
    std::unique_lock lock(lock_);
    require(bytes <= bytes_ && bytes <= day(index).compute_limit && slots >= 1 && slots <= slots_,
            "stock exceeds shared resource budget");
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
    item.stocks[static_cast<std::size_t>(kind)].push_back({bytes, std::move(buffers), std::move(work), slots});
    ++item.pending;
    pending_graphs_.insert(bytes);
    changed_.notify_all();
}

void PrioritySlotPool::ready() {
    while (!days_.empty() && days_.front().sealed && days_.front().pending == 0) {
        ready_.push_back(std::move(days_.front().publication));
        days_.pop_front();
        returned_ = 0;
    }
    changed_.notify_all();
}

bool PrioritySlotPool::priority_waiting() const {
    if (days_.empty()) return false;
    const auto& oldest = days_.front();
    return !oldest.stocks[0].empty() ||
        (oldest.sealed && (!oldest.stocks[1].empty() || !oldest.stocks[2].empty()));
}

void PrioritySlotPool::seal(std::size_t index) {
    const std::lock_guard lock(lock_);
    rethrow();
    day(index).sealed = true;
    ready();
}

void PrioritySlotPool::acquire_service(unsigned slots, std::uint64_t bytes, std::optional<std::size_t> extraction_day) {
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
    if (extraction_day) extracting_ = extraction_day;
    else publishing_ = true;
    changed_.notify_all();
}

void PrioritySlotPool::release_service(unsigned slots, std::uint64_t bytes, bool publication) {
    const std::lock_guard lock(lock_);
    observe();
    active_ -= slots;
    permits_.release(slots);
    memory_ -= bytes;
    if (publication) publishing_ = false;
    else extracting_.reset();
    changed_.notify_all();
}

auto PrioritySlotPool::next_publication() -> std::optional<Publication> {
    std::unique_lock lock(lock_);
    changed_.wait(lock, [&] { return stopped_ || !ready_.empty() || (closed_ && days_.empty()); });
    rethrow();
    if (ready_.empty()) return std::nullopt;
    auto result = std::move(ready_.front());
    ready_.pop_front();
    return result;
}

void PrioritySlotPool::published(std::uint64_t reservation) {
    const std::lock_guard lock(lock_);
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
                const auto light = static_cast<std::size_t>(StockClass::light);
                if (days_.size() == 2 && !days_[1].stocks[light].empty()) return {1, light};
                return {2, 0};
            };
            wait_for_slots(lock, [&](bool& waiting_for_core) {
                if (stopped_ || (closed_ && days_.empty())) return true;
                if (service_waiters_ && !priority_waiting()) return false;
                const auto [date, kind] = find();
                if (date == 2) return false;
                auto& item = days_[date];
                auto& candidate = item.stocks[kind].front();
                if (candidate.slots > slots_ - active_) return false;
                if (candidate.bytes <= bytes_ - memory_ &&
                    candidate.bytes <= item.compute_limit - item.compute_bytes) {
                    if (take_slots(candidate.slots)) return true;
                    waiting_for_core = true;
                    return false;
                }
                if (!candidate.waited_for_memory) {
                    candidate.waited_for_memory = true;
                    ++memory_waits_;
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
                priority_overtakes_ += days_.size() == 2 && !days_[1].stocks[2].empty();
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
            stock.work();
        } catch (...) {
            fail(std::current_exception());
        }
        stock.work = {};
        {
            const std::lock_guard lock(lock_);
            observe();
            if (--computing_.at(index) == 0) computing_.erase(index);
            if (heavy && --heavy_.at(index) == 0) heavy_.erase(index);
            returned_ += borrowed && days_.front().index != index;
            active_ -= stock.slots;
            permits_.release(stock.slots);
            scoring_ -= stock.slots;
            memory_ -= stock.bytes;
            graph_memory_ -= stock.bytes;
            for (const auto& buffer : stock.buffers) {
                const auto retained = retained_.find(buffer.get());
                if (--retained->second == 0) {
                    memory_ -= buffer->capacity();
                    retained_.erase(retained);
                }
            }
            stock.buffers.clear();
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
        {"peak_resident_days", peak_resident_}, {"peak_reserved_bytes", peak_memory_},
        {"memory_backpressure_waits", memory_waits_}, {"priority_0_starts", priority_starts_},
        {"priority_0_overtakes", priority_overtakes_}, {"priority_0_reclaims", priority_reclaims_},
        {"next_day_starts", borrowed_}, {"next_day_starts_during_oldest_heavy", borrowed_during_heavy_},
        {"stock_compute_overlap_seconds", overlap_}, {"compute_publish_overlap_seconds", publish_overlap_},
        {"next_day_extraction_overlap_seconds", extraction_overlap_}, {"cross_day_overlap_seconds", cross_day_overlap_}};
}
}  // namespace b2
