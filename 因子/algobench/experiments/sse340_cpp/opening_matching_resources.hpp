#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <semaphore>
#include <stdexcept>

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
        while (slots_ && borrowed_ < limit && slots_->try_acquire()) ++borrowed_;
    }
    ~OpeningWorkerLease() { if (borrowed_) slots_->release(borrowed_); }
    OpeningWorkerLease(const OpeningWorkerLease&) = delete;
    OpeningWorkerLease& operator=(const OpeningWorkerLease&) = delete;
    int count() const { return borrowed_ + 1; }

private:
    OpeningWorkerSlots* slots_;
    int borrowed_ = 0;
};

class OpeningGraphBudget {
public:
    explicit OpeningGraphBudget(std::int64_t bytes) : available_(bytes) {
        if (bytes < 0) throw std::invalid_argument("opening matching graph budget is negative");
    }

    class Reservation {
    public:
        explicit Reservation(OpeningGraphBudget& budget) : budget_(budget) {}
        ~Reservation() { budget_.available_.fetch_add(bytes_, std::memory_order_relaxed); }
        Reservation(const Reservation&) = delete;
        Reservation& operator=(const Reservation&) = delete;

        void grow(std::int64_t bytes) {
            auto available = budget_.available_.load(std::memory_order_relaxed);
            do {
                if (bytes > available) throw std::length_error("opening matching graph exceeds its byte budget");
            } while (!budget_.available_.compare_exchange_weak(available, available - bytes, std::memory_order_relaxed));
            bytes_ += bytes;
        }

    private:
        OpeningGraphBudget& budget_;
        std::int64_t bytes_ = 0;
    };

private:
    std::atomic<std::int64_t> available_;
};

}  // namespace sse340
