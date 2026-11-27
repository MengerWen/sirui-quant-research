#pragma once

#include "opening_matching_resources.hpp"

namespace sse_calibration {

class StockWorkerSlots : public opening_cpp::OpeningWorkerSlots {
public:
    explicit StockWorkerSlots(int workers, int source_slots = 0, int initially_reserved = 0)
        : opening_cpp::OpeningWorkerSlots(workers - initially_reserved), extra_limit_(workers - 1),
          assignment_floor_(std::min(workers - source_slots - 1, workers * 3 / 4)) {}

    bool collecting_f40_workers() const noexcept {
        return collecting_.load(std::memory_order_acquire);
    }

    bool try_dispatch() noexcept {
        return !collecting_f40_workers() && try_acquire();
    }

    void acquire_for_dispatch() noexcept {
        for (;;) {
            collecting_.wait(true, std::memory_order_acquire);
            acquire();
            if (!collecting_f40_workers()) return;
            release();
        }
    }

    bool can_reserve_f40_workers() const noexcept { return assignment_floor_ > 0; }

    std::unique_lock<std::mutex> try_lock_giant_graph() {
        return std::unique_lock(giant_graph_, std::try_to_lock);
    }

    std::unique_lock<std::mutex> lock_giant_graph() {
        release();
        try {
            std::unique_lock lock(giant_graph_);
            acquire();
            return lock;
        } catch (...) {
            acquire();
            throw;
        }
    }

    class F40Lease {
    public:
        F40Lease(StockWorkerSlots& slots, int helper_limit)
            : slots_(slots), turn_(slots.f40_turn_, std::try_to_lock) {
            const auto limit = std::min(slots_.extra_limit_, helper_limit);
            const auto floor = std::min(slots_.assignment_floor_, limit);
            const bool waiting = !turn_.owns_lock();
            if (waiting) {
                // 等另一只重股时让出调用工位，避免并发求解互相占住工位。
                slots_.release();
                try {
                    turn_.lock();
                } catch (...) {
                    slots_.acquire();
                    throw;
                }
            }
            slots_.collecting_.store(true, std::memory_order_release);
            if (waiting) slots_.acquire();
            // 取数可能持有工位等待队列内存，F40 阶段保底须给它留足工位。
            for (; extra_ < floor; ++extra_) slots_.acquire();
            while (extra_ < limit && slots_.try_acquire()) ++extra_;
            slots_.collecting_.store(false, std::memory_order_release);
            slots_.collecting_.notify_one();
        }

        ~F40Lease() { if (extra_) slots_.release(extra_); }
        F40Lease(const F40Lease&) = delete;
        F40Lease& operator=(const F40Lease&) = delete;

        int count() const noexcept { return extra_ + 1; }

    private:
        StockWorkerSlots& slots_;
        std::unique_lock<std::mutex> turn_;
        int extra_ = 0;
    };

private:
    const int extra_limit_, assignment_floor_;
    std::mutex f40_turn_, giant_graph_;
    std::atomic_bool collecting_{false};
};

}  // namespace sse_calibration
