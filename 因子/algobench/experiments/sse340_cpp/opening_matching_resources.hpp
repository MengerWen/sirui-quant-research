#pragma once

#include "../../native/opening_cpp/opening_matching_resources.hpp"

#include <mutex>

namespace sse340 {
using opening_cpp::OpeningWorkerSlots;
using opening_cpp::OpeningMatchClock;
using opening_cpp::OpeningWorkerLease;
using opening_cpp::score_opening_blocks;
using opening_cpp::OpeningBudgetExceeded;
using opening_cpp::OpeningGraphBudget;

// 非阻塞地调整当前匹配租约的总字节数。
using OpeningGraphResize = std::function<bool(std::int64_t)>;

// 限制两图同时分配的字节数，并向 F42 暴露此刻可用的图空间。
class OpeningBboMemoryGate {
public:
    OpeningBboMemoryGate(std::int64_t capacity, std::int64_t f40, bool record_peak = false,
        OpeningGraphResize charge = {})
        : capacity_(capacity), f40_(f40), record_peak_(record_peak),
          state_(std::uint64_t(capacity - f40) | (f40 ? 0 : f40_finished)), charge_(std::move(charge)) {}

    void acquire(std::int64_t bytes) {
        auto state = state_.load(std::memory_order_relaxed);
        bool waited = false;
        const auto needed = static_cast<std::uint64_t>(bytes);
        while (true) {
            if (needed <= (state & ~f40_finished)) {
                if (state_.compare_exchange_weak(state, state - needed, std::memory_order_relaxed)) {
                    if (record_peak_ || charge_) {
                        const auto limit = capacity_ - ((state & f40_finished) ? 0 : f40_);
                        const auto used = limit - static_cast<std::int64_t>(state & ~f40_finished) + bytes;
                        if (charge_ && !charge_live_bytes(used)) {
                            release(bytes);
                            throw OpeningBudgetExceeded();
                        }
                        if (record_peak_) {
                            auto peak = peak_.load(std::memory_order_relaxed);
                            while (used > peak && !peak_.compare_exchange_weak(peak, used, std::memory_order_relaxed)) {}
                        }
                    }
                    return;
                }
                continue;
            }
            if (state & f40_finished) throw OpeningBudgetExceeded();
            if (!waited) {
                waits_.fetch_add(1);
                waited = true;
                // Publish the waiter before rechecking availability. A release
                // must either see the waiter or be visible to this recheck.
                state = state_.load();
                continue;
            }
            state_.wait(state, std::memory_order_relaxed);
            state = state_.load(std::memory_order_relaxed);
        }
    }

    void release(std::int64_t bytes) {
        const auto previous = state_.fetch_add(bytes);
        if (!(previous & f40_finished) && waits_.load()) state_.notify_all();
    }

    void finish_f40() {
        auto state = state_.load(std::memory_order_relaxed);
        while (!(state & f40_finished)) {
            if (state_.compare_exchange_weak(state, (state + f40_) | f40_finished, std::memory_order_relaxed)) {
                state_.notify_all();
                return;
            }
        }
    }

    // Count reservation requests that encountered F40 memory pressure.
    unsigned waits() const { return waits_.load(std::memory_order_relaxed); }
    std::int64_t available() const { return state_.load(std::memory_order_relaxed) & ~f40_finished; }
    std::int64_t peak_bytes() const { return peak_.load(std::memory_order_relaxed); }

private:
    bool charge_live_bytes(std::int64_t used) {
        if (used <= charged_.load(std::memory_order_relaxed)) return true;
        const std::lock_guard lock(charge_lock_);
        if (used <= charged_.load(std::memory_order_relaxed)) return true;
        constexpr std::int64_t block = 8LL << 20;
        const auto requested = std::min(capacity_, ((used - 1) / block + 1) * block);
        if (!charge_(requested)) return false;
        charged_.store(requested, std::memory_order_relaxed);
        return true;
    }

    static constexpr std::uint64_t f40_finished = std::uint64_t{1} << 63;
    const std::int64_t capacity_, f40_;
    const bool record_peak_;
    // The high bit publishes F40 completion together with the released bytes.
    std::atomic<std::uint64_t> state_;
    std::atomic<unsigned> waits_{};
    std::atomic<std::int64_t> peak_{}, charged_{};
    OpeningGraphResize charge_;
    std::mutex charge_lock_;
};
}
