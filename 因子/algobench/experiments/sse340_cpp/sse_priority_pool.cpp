#include "sse_priority_pool.hpp"

#include <algorithm>
#include <arrow/api.h>

namespace sse340::driver {
PriorityPool::PriorityPool(unsigned slots, std::uint64_t bytes, unsigned prefetch_days, std::uint64_t matching_bytes)
    : slots_(slots), prefetch_(prefetch_days), bytes_(bytes - matching_bytes), matching_bytes_(matching_bytes),
      permits_(std::min(slots, 16U)) {
    require(slots >= 1 && slots <= 16 && prefetch_ >= 1 && prefetch_ <= 2, "invalid fast slot pool limits");
    require(matching_bytes < bytes, "matching pool leaves no stock memory");
    workers_.reserve(slots_);
    try {
        for (unsigned i = 0; i < slots_; ++i) workers_.emplace_back([this] { worker(); });
    } catch (...) {
        fail(std::current_exception());
        throw;
    }
}

bool PriorityPool::take_slots(unsigned count) {
    unsigned acquired = 0;
    while (acquired < count && permits_.try_acquire()) ++acquired;
    if (acquired == count) return true;
    if (acquired) permits_.release(acquired);
    return false;
}

template<class Ready>
void PriorityPool::wait_for_slots(std::unique_lock<std::mutex>& lock, const Ready& ready) {
    for (;;) {
        bool waiting_for_core = false;
        if (ready(waiting_for_core)) return;
        // 原生内核直接归还信号量，只有许可实际阻塞派发时才短暂轮询。
        if (waiting_for_core) changed_.wait_for(lock, std::chrono::milliseconds(2));
        else changed_.wait(lock);
    }
}

PriorityPool::~PriorityPool() { fail(nullptr); }

void PriorityPool::rethrow() const {
    if (error_) std::rethrow_exception(error_);
    require(!stopped_, "fast slot pool stopped");
}

void PriorityPool::check() {
    const std::lock_guard lock(lock_);
    rethrow();
}

void PriorityPool::fail(std::exception_ptr error) {
    const std::lock_guard lock(lock_);
    if (!stopped_) error_ = error;
    stopped_ = true;
    changed_.notify_all();
}

void PriorityPool::admit(std::uint64_t bytes) {
    memory_ += bytes;
    peak_memory_ = std::max(peak_memory_, memory_ + matching_used_);
}

void PriorityPool::match_graph(Integer bytes, const std::function<void(Integer)>& work) {
    require(bytes > 0 && static_cast<std::uint64_t>(bytes) <= matching_bytes_, "invalid matching graph reservation");
    bool waiting;
    {
        std::unique_lock lock(lock_);
        const auto fits = [&] { return static_cast<std::uint64_t>(bytes) <= matching_bytes_ - matching_used_; };
        waiting = !fits();
        if (waiting) {
            ++matching_waits_;
            permits_.release();
            changed_.wait(lock, [&] { return stopped_ || fits(); });
        }
        if (stopped_) {
            lock.unlock();
            if (waiting) permits_.acquire();
            check();
        }
        matching_used_ += bytes;
        matching_peak_ = std::max(matching_peak_, matching_used_);
        peak_memory_ = std::max(peak_memory_, memory_ + matching_used_);
    }
    if (waiting) permits_.acquire();
    const auto release = [&] {
        const std::lock_guard lock(lock_);
        matching_used_ -= bytes;
        changed_.notify_all();
    };
    try {
        work(bytes);
    } catch (...) {
        release();
        throw;
    }
    release();
}

bool PriorityPool::can_retain(std::uint64_t bytes, std::uint64_t graph) const {
    if (!pending_graphs_.empty()) graph = std::max(graph, *pending_graphs_.rbegin());
    // Queued stocks hold only input buffers. Leave enough room for the largest
    // waiting graph once active graphs return their memory.
    return bytes <= bytes_ - memory_ && bytes + graph <= bytes_ - (memory_ - graph_memory_);
}

auto PriorityPool::day(std::size_t index) -> Day& {
    const auto found = std::find_if(days_.begin(), days_.end(), [&](const auto& item) { return item.index == index; });
    if (found == days_.end()) throw std::logic_error("unknown scheduled date");
    return *found;
}

void PriorityPool::begin(std::size_t index, std::uint64_t bytes, std::uint64_t compute_limit, Work publish,
    std::uint64_t clock_bytes) {
    std::unique_lock lock(lock_);
    require(clock_bytes <= bytes && bytes <= bytes_, "day exceeds shared memory budget");
    memory_waits_ += !can_retain(bytes);
    changed_.wait(lock, [&] {
        return stopped_ || (days_.size() < prefetch_ && resident_ < prefetch_ + 1 && can_retain(bytes));
    });
    rethrow();
    require(!closed_ && (days_.empty() || index > days_.back().index), "fast dates are out of order");
    days_.push_back(Day{index, {std::move(publish), bytes - clock_bytes}, {}, compute_limit, 0, clock_bytes});
    admit(bytes);
    peak_resident_ = std::max(peak_resident_, ++resident_);
}

void PriorityPool::submit(std::size_t index, StockClass kind, std::uint64_t bytes, Buffers buffers,
        Work work, unsigned slots, std::uint64_t private_input_bytes, bool priority_borrow, std::uint64_t input_rows) {
    std::unique_lock lock(lock_);
    require(bytes <= bytes_ && bytes <= day(index).compute_limit && slots >= 1 && slots <= slots_,
            "stock exceeds shared resource budget");
    require(!priority_borrow || kind == StockClass::heavy, "only heavy stocks may protect borrowed slots");
    const auto added = [&] {
        auto total = private_input_bytes;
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
    auto& queue = item.stocks[static_cast<std::size_t>(kind)];
    const auto position = std::upper_bound(queue.begin(), queue.end(), input_rows,
        [](auto rows, const Stock& stock) { return rows > stock.input_rows; });
    queue.insert(position, {bytes, private_input_bytes, std::move(buffers), std::move(work), slots, priority_borrow, input_rows});
    ++item.pending;
    pending_graphs_.insert(bytes);
    changed_.notify_all();
}

void PriorityPool::ready() {
    while (!days_.empty() && days_.front().sealed && days_.front().pending == 0) {
        ready_.push_back(std::move(days_.front().publication));
        days_.pop_front();
        returned_ = 0;
    }
    changed_.notify_all();
}

bool PriorityPool::priority_waiting() const {
    if (days_.empty()) return false;
    const auto& oldest = days_.front();
    for (std::size_t i = 0; i < oldest.stocks.size(); ++i) {
        if (oldest.stocks[i].empty()) continue;
        const auto bytes = oldest.stocks[i].front().bytes;
        // Publication can free an older day's reservation when it keeps the
        // next graph from starting. Slot contention still favors old work.
        return (i == 0 || oldest.sealed) && bytes <= bytes_ - memory_ &&
            bytes <= oldest.compute_limit - oldest.compute_bytes;
    }
    return false;
}

void PriorityPool::seal(std::size_t index, std::uint64_t retained_clock_bytes) {
    const std::lock_guard lock(lock_);
    rethrow();
    auto& item = day(index);
    require(!item.sealed && retained_clock_bytes <= item.clock_bytes, "invalid sealed clock reservation");
    const auto returned = item.clock_bytes - retained_clock_bytes;
    memory_ -= returned;
    clock_reservation_returned_ += returned;
    item.sealed = true;
    ready();
}

void PriorityPool::acquire_service(unsigned slots, std::uint64_t bytes, std::optional<std::size_t> extraction_day) {
    std::unique_lock lock(lock_);
    require(slots < slots_ && bytes <= bytes_, "service exceeds shared resource budget");
    memory_waits_ += !can_retain(bytes);
    changed_.wait(lock, [&] { return stopped_ || can_retain(bytes); });
    rethrow();
    admit(bytes);
    ++service_waiters_;
    wait_for_slots(lock, [&](bool& waiting_for_core) {
        if (stopped_) return true;
        if (publication_waiters_ || slots > slots_ - active_ || priority_waiting()) return false;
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

void PriorityPool::release_service(unsigned slots, std::uint64_t bytes, bool publication) {
    const std::lock_guard lock(lock_);
    observe();
    active_ -= slots;
    permits_.release(slots);
    memory_ -= bytes;
    if (publication) publishing_ = false;
    else extracting_.reset();
    changed_.notify_all();
}

void PriorityPool::acquire_publication_cpu() {
    std::unique_lock lock(lock_);
    ++publication_waiters_;
    wait_for_slots(lock, [&](bool& waiting_for_core) {
        if (stopped_ || take_slots(1)) return true;
        waiting_for_core = true;
        return false;
    });
    --publication_waiters_;
    changed_.notify_all();
    rethrow();
}

void PriorityPool::release_publication_cpu() {
    const std::lock_guard lock(lock_);
    permits_.release();
    changed_.notify_all();
}

auto PriorityPool::next_publication() -> std::optional<Publication> {
    std::unique_lock lock(lock_);
    changed_.wait(lock, [&] { return stopped_ || !ready_.empty() || (closed_ && days_.empty()); });
    rethrow();
    if (ready_.empty()) return std::nullopt;
    auto result = std::move(ready_.front());
    ready_.pop_front();
    return result;
}

void PriorityPool::published(std::uint64_t reservation) {
    const std::lock_guard lock(lock_);
    --resident_;
    memory_ -= reservation;
    changed_.notify_all();
}

void PriorityPool::release_publication_memory(std::uint64_t bytes) {
    const std::lock_guard lock(lock_);
    memory_ -= bytes;
    changed_.notify_all();
}

void PriorityPool::close() {
    const std::lock_guard lock(lock_);
    closed_ = true;
    changed_.notify_all();
}

void PriorityPool::observe() {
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

void PriorityPool::worker() {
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
                if (days_.size() == 2 && !priority_borrowers_ && !days_[1].stocks[light].empty()) return {1, light};
                return {2, 0};
            };
            wait_for_slots(lock, [&](bool& waiting_for_core) {
                if (stopped_ || (closed_ && days_.empty())) return true;
                if (publication_waiters_ || (service_waiters_ && !priority_waiting())) return false;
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
            priority_borrowers_ += stock.priority_borrow;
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
            priority_borrowers_ -= stock.priority_borrow;
            active_ -= stock.slots;
            permits_.release(stock.slots);
            scoring_ -= stock.slots;
            memory_ -= stock.bytes + stock.input_bytes;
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

Json PriorityPool::metrics() {
    const std::lock_guard lock(lock_);
    observe();
    return {{"peak_active_slots", peak_slots_}, {"peak_scoring_slots", peak_scoring_},
        {"peak_resident_days", peak_resident_}, {"peak_reserved_bytes", peak_memory_},
        {"matching_pool_bytes", matching_bytes_}, {"peak_matching_reserved_bytes", matching_peak_},
        {"matching_backpressure_waits", matching_waits_},
        {"memory_backpressure_waits", memory_waits_}, {"unused_clock_reservation_returned_bytes", clock_reservation_returned_},
        {"priority_0_starts", priority_starts_},
        {"priority_0_overtakes", priority_overtakes_}, {"priority_0_reclaims", priority_reclaims_},
        {"next_day_starts", borrowed_}, {"next_day_starts_during_oldest_heavy", borrowed_during_heavy_},
        {"stock_compute_overlap_seconds", overlap_}, {"compute_publish_overlap_seconds", publish_overlap_},
        {"next_day_extraction_overlap_seconds", extraction_overlap_}, {"cross_day_overlap_seconds", cross_day_overlap_}};
}
}  // namespace sse340::driver

namespace sse340::driver {
namespace {

void retain(const arrow::ArrayData& array, std::map<const arrow::Buffer*, std::shared_ptr<arrow::Buffer>>& owned) {
    for (auto buffer : array.buffers) {
        if (!buffer) continue;
        while (auto parent = buffer->parent()) buffer = std::move(parent);
        owned.try_emplace(buffer.get(), buffer);
    }
    for (const auto& child : array.child_data) retain(*child, owned);
    if (array.dictionary) retain(*array.dictionary, owned);
}

}  // namespace

PriorityPool::Buffers stock_buffers(const ds::Stock& stock) {
    std::map<const arrow::Buffer*, std::shared_ptr<arrow::Buffer>> owned;
    for (const auto& [name, source] : stock.tables) {
        (void)name;
        for (const auto& column : source.table->columns())
            for (const auto& chunk : column->chunks())
                retain(*chunk->data(), owned);
    }
    PriorityPool::Buffers result;
    result.reserve(owned.size());
    for (auto& [address, buffer] : owned) {
        (void)address;
        result.push_back(std::move(buffer));
    }
    return result;
}

}  // namespace sse340::driver
