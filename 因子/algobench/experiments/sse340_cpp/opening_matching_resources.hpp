#pragma once

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <exception>
#include <functional>
#include <mutex>
#include <semaphore>
#include <stdexcept>
#include <thread>
#include <vector>

namespace sse340 {

using OpeningWorkerSlots = std::counting_semaphore<16>;

class OpeningMatchClock {
    using Clock = std::chrono::steady_clock;
public:
    explicit OpeningMatchClock(bool enabled) : enabled_(enabled), start_(enabled ? Clock::now() : Clock::time_point{}) {}
    std::uint64_t step() {
        if (!enabled_) return 0;
        const auto now = Clock::now();
        const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(now - start_).count();
        start_ = now;
        return elapsed;
    }
private:
    bool enabled_;
    Clock::time_point start_;
};

class OpeningWorkerLease {
public:
    OpeningWorkerLease(OpeningWorkerSlots* slots, int limit) : slots_(slots) {
        while (borrowed_ < limit && try_borrow()) {}
    }
    ~OpeningWorkerLease() { if (borrowed_) slots_->release(borrowed_); }
    OpeningWorkerLease(const OpeningWorkerLease&) = delete;
    OpeningWorkerLease& operator=(const OpeningWorkerLease&) = delete;
    int count() const { return borrowed_ + 1; }
    bool try_borrow() {
        if (!slots_ || !slots_->try_acquire()) return false;
        ++borrowed_;
        return true;
    }

private:
    OpeningWorkerSlots* slots_;
    int borrowed_ = 0;
};

// Work indices are claimed once. Callers own the canonical result order.
// An elastic caller can borrow newly idle slots between blocks.
template<class Work>
int score_opening_blocks(std::size_t blocks, OpeningWorkerLease& slots, int elastic_limit, const Work& work) {
    if (slots.count() == 1 && elastic_limit <= 1) {
        for (std::size_t block = 0; block < blocks; ++block) work(0, block);
        return 1;
    }
    std::atomic_size_t next{0};
    std::atomic_bool stopped{false};
    std::mutex mutex;
    std::exception_ptr error;
    std::vector<std::jthread> threads;
    const int initial = slots.count();
    threads.reserve(static_cast<std::size_t>(std::max(initial, elastic_limit) - 1));
    const auto run = [&](const auto& self, int worker) -> void {
        try {
            while (!stopped.load(std::memory_order_relaxed)) {
                const auto block = next.fetch_add(1, std::memory_order_relaxed);
                if (block >= blocks) break;
                work(worker, block);
                if (elastic_limit <= initial || next.load(std::memory_order_relaxed) >= blocks) continue;
                std::unique_lock lock(mutex, std::try_to_lock);
                if (lock && !stopped.load(std::memory_order_relaxed) && slots.count() < elastic_limit
                        && slots.try_borrow())
                    threads.emplace_back(self, std::cref(self), slots.count() - 1);
            }
        } catch (...) {
            stopped.store(true, std::memory_order_relaxed);
            std::lock_guard lock(mutex);
            if (!error) error = std::current_exception();
        }
    };
    // Keep the worker closure alive through joins, including failed launches.
    try {
        {
            std::lock_guard lock(mutex);
            for (int worker = 1; worker < initial; ++worker)
                threads.emplace_back(run, std::cref(run), worker);
        }
        run(run, 0);
    } catch (...) {
        {
            std::lock_guard lock(mutex);
            stopped.store(true, std::memory_order_relaxed);
        }
        threads.clear();
        throw;
    }
    {
        std::lock_guard lock(mutex);
        stopped.store(true, std::memory_order_relaxed);
    }
    threads.clear();
    if (error) std::rethrow_exception(error);
    return slots.count();
}

class OpeningBudgetExceeded : public std::length_error {
public:
    OpeningBudgetExceeded() : std::length_error("opening matching graph exceeds its byte budget") {}
};

class OpeningGraphBudget {
public:
    explicit OpeningGraphBudget(std::int64_t bytes) : capacity_(bytes), available_(bytes) {
        if (bytes < 0) throw std::invalid_argument("opening matching graph budget is negative");
    }

    class Reservation {
    public:
        explicit Reservation(OpeningGraphBudget& budget, std::int64_t bytes = 0) : budget_(budget) {
            if (bytes) grow(bytes);
        }
        ~Reservation() { budget_.available_.fetch_add(bytes_, std::memory_order_relaxed); }
        Reservation(const Reservation&) = delete;
        Reservation& operator=(const Reservation&) = delete;

        void grow(std::int64_t bytes) {
            auto available = budget_.available_.load(std::memory_order_relaxed);
            do {
                if (bytes > available) throw OpeningBudgetExceeded();
            } while (!budget_.available_.compare_exchange_weak(available, available - bytes, std::memory_order_relaxed));
            bytes_ += bytes;
        }

    private:
        OpeningGraphBudget& budget_;
        std::int64_t bytes_ = 0;
    };

    std::int64_t available() const { return available_.load(std::memory_order_relaxed); }
    std::int64_t capacity() const { return capacity_; }

private:
    const std::int64_t capacity_;
    std::atomic<std::int64_t> available_;
};

}  // namespace sse340
