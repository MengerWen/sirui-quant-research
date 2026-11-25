#pragma once

#include "calibration.hpp"

#include <condition_variable>
#include <exception>
#include <mutex>
#include <thread>

namespace szse_calibration {

// Arrow keeps its page backing buffers alive until the last admitted stock
// releases them. A1 separately bounds its current and prefetched pages.
class StockPipeline {
public:
    using Work = std::function<void(source::Stock, WorkerSlots*)>;

    StockPipeline(unsigned workers, unsigned source_slots, std::uint64_t bytes, Work work)
        : work_(std::move(work)), budget_(bytes), capacity_(workers * 2),
          slots_(workers), source_slots_(std::min(source_slots, workers - 1)) {
        for (unsigned i = 0; i < source_slots_; ++i) slots_.acquire();
        for (unsigned i = 0; i < workers; ++i)
            threads_.emplace_back([this](std::stop_token stop) { run(stop); });
    }

    void submit(source::Stock stock, std::uint64_t bytes, double priority) {
        if (bytes > budget_) throw std::length_error("stock normalization exceeds input budget: " + stock.code);
        std::unique_lock lock(mutex_);
        changed_.wait(lock, [&] {
            return error_ || (queue_.size() < capacity_ && bytes <= budget_ - used_);
        });
        if (error_) std::rethrow_exception(error_);
        auto key = std::pair{-priority, stock.code};
        queue_.emplace(std::move(key), Task{std::move(stock), bytes});
        used_ += bytes;
        peak_ = std::max(peak_, used_);
        changed_.notify_all();
    }

    std::uint64_t finish() {
        {
            const std::lock_guard lock(mutex_);
            closed_ = true;
        }
        if (source_slots_) slots_.release(source_slots_);
        changed_.notify_all();
        for (auto& thread : threads_) thread.join();
        if (error_) std::rethrow_exception(error_);
        return peak_;
    }

private:
    struct Task { source::Stock stock; std::uint64_t bytes; };

    void run(std::stop_token stop) {
        while (true) {
            Task task;
            {
                std::unique_lock lock(mutex_);
                const auto ready = changed_.wait(lock, stop, [&] { return error_ || closed_ || !queue_.empty(); });
                if (!ready || stop.stop_requested() || error_ || queue_.empty()) return;
                auto first = queue_.extract(queue_.begin());
                task = std::move(first.mapped());
            }
            slots_.acquire();
            try {
                work_(std::move(task.stock), &slots_);
            } catch (...) {
                const std::lock_guard lock(mutex_);
                if (!error_) error_ = std::current_exception();
            }
            slots_.release();
            {
                const std::lock_guard lock(mutex_);
                used_ -= task.bytes;
            }
            changed_.notify_all();
        }
    }

    Work work_;
    const std::uint64_t budget_;
    const std::size_t capacity_;
    WorkerSlots slots_;
    const unsigned source_slots_;
    std::mutex mutex_;
    std::condition_variable_any changed_;
    std::multimap<std::pair<double, std::string>, Task> queue_;
    std::uint64_t used_ = 0, peak_ = 0;
    std::exception_ptr error_;
    bool closed_ = false;
    std::vector<std::jthread> threads_;
};

}  // namespace szse_calibration
