#pragma once

#include <chrono>
#include <condition_variable>
#include <functional>
#include <mutex>
#include <optional>
#include <stop_token>
#include <thread>

namespace sirui::doris_stream::detail {

class Deadline {
    using Clock = std::chrono::steady_clock;

public:
    Deadline(Clock::time_point end, std::stop_token stop, std::function<void()> cancel_action)
        : end_(end), interrupt_(std::move(cancel_action)), cancelled_(std::in_place, stop, interrupt_), watchdog_([this] {
            std::unique_lock lock(mutex_);
            if (!done_.wait_until(lock, end_, [this] { return finished_; })) {
                expired_ = true;
                interrupt();
            }
        }) {}

    ~Deadline() { finish(); }

    void interrupt() const { interrupt_(); }

    bool finish() {
        if (watchdog_.joinable()) {
            {
                std::lock_guard lock(mutex_);
                if (Clock::now() >= end_ && !expired_) {
                    expired_ = true;
                    interrupt();
                }
                finished_ = true;
            }
            done_.notify_one();
            watchdog_.join();
            cancelled_.reset();
        }
        return expired_;
    }

private:
    const Clock::time_point end_;
    const std::function<void()> interrupt_;
    std::optional<std::stop_callback<std::function<void()>>> cancelled_;
    std::mutex mutex_;
    std::condition_variable done_;
    bool finished_ = false, expired_ = false;
    std::jthread watchdog_;
};
}
