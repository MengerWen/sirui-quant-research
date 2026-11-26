#pragma once

#include "../../native/opening_cpp/opening_matching_resources.hpp"

#include <condition_variable>

namespace sse340 {
using opening_cpp::OpeningWorkerSlots;
using opening_cpp::OpeningMatchClock;
using opening_cpp::OpeningWorkerLease;
using opening_cpp::score_opening_blocks;
using opening_cpp::OpeningBudgetExceeded;
using opening_cpp::OpeningGraphBudget;

// 非阻塞地调整当前匹配租约的总字节数。
using OpeningGraphResize = std::function<bool(std::int64_t)>;

// F42 的缓存规划仍使用自己的完整预算。这里仅限制两图同时分配的字节数。
class OpeningBboMemoryGate {
public:
    OpeningBboMemoryGate(std::int64_t capacity, std::int64_t f40)
        : capacity_(capacity), f40_(f40) {}

    void acquire(std::int64_t bytes) {
        std::unique_lock lock(mutex_);
        const auto fits = [&] { return bytes <= capacity_ - f40_ - bbo_; };
        if (f40_ && !fits()) {
            ++waits_;
            changed_.wait(lock, [&] { return !f40_ || fits(); });
        }
        if (!fits()) throw OpeningBudgetExceeded();
        bbo_ += bytes;
    }

    void release(std::int64_t bytes) {
        const std::lock_guard lock(mutex_);
        bbo_ -= bytes;
        if (f40_) changed_.notify_all();
    }

    void finish_f40() {
        const std::lock_guard lock(mutex_);
        f40_ = 0;
        changed_.notify_all();
    }

    // 只在全部 F42 工位已归还后读取。
    unsigned waits() const { return waits_; }

private:
    const std::int64_t capacity_;
    std::int64_t f40_, bbo_{};
    unsigned waits_{};
    std::mutex mutex_;
    std::condition_variable changed_;
};
}
