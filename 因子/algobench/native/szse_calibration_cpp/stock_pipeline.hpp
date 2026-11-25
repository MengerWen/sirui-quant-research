#pragma once

#include "calibration.hpp"

#include <algorithm>
#include <condition_variable>
#include <exception>
#include <mutex>
#include <thread>
#include <tuple>

namespace szse_calibration {

// One source advances in date order. Stocks for the following date can enter
// the same byte budget, but only the active date can run stock reductions.
class StockPipeline {
public:
    using Work = std::function<std::uint64_t(source::Stock, WorkerSlots*)>;

    StockPipeline(unsigned workers, unsigned source_slots, std::uint64_t bytes, Work work)
        : work_(std::move(work)), budget_(bytes), capacity_(workers * 4),
          slots_(workers), source_slots_(std::min(source_slots, workers - 1)) {
        for (unsigned i = 0; i < workers; ++i)
            threads_.emplace_back([this](std::stop_token stop) { run(stop); });
    }

    ~StockPipeline() {
        for (auto& thread : threads_) thread.request_stop();
    }

    void activate(std::size_t day) {
        const std::lock_guard lock(mutex_);
        active_ = day;
        changed_.notify_all();
    }

    template<class Read>
    void read_day(std::size_t day, const Read& read) {
        {
            std::unique_lock lock(mutex_);
            changed_.wait(lock, [&] { return error_ || (active_ && day <= *active_ + 1); });
            check_error();
        }
        {
            struct ReleaseSlots {
                WorkerSlots& slots;
                unsigned count;
                ~ReleaseSlots() { if (count) slots.release(count); }
            } release{slots_, 0};
            for (; release.count < source_slots_; ++release.count) slots_.acquire();
            read(cancel_.get_token());
        }
        const std::lock_guard lock(mutex_);
        read_days_ = day + 1;
        changed_.notify_all();
    }

    void submit(std::size_t day, source::Stock stock, std::uint64_t bytes, double priority) {
        std::unique_lock lock(mutex_);
        changed_.wait(lock, [&] {
            return error_ || bytes > budget_ - retained_ ||
                (queue_.size() < capacity_ && bytes <= budget_ - retained_ - used_);
        });
        check_error();
        if (bytes > budget_ - retained_)
            throw std::length_error(stock.date + "/" + stock.code + " normalization requires "
                + std::to_string(bytes) + " input bytes; remaining budget=" + std::to_string(budget_ - retained_));
        auto key = std::tuple{day, -priority, stock.code};
        queue_.emplace(std::move(key), Task{std::move(stock), bytes});
        used_ += bytes;
        peak_ = std::max(peak_, used_ + retained_);
        changed_.notify_all();
    }

    void drain(std::size_t day) {
        std::unique_lock lock(mutex_);
        changed_.wait(lock, [&] { return error_ || (read_days_ > day && !running_ && !ready()); });
        check_error();
    }

    void fail(std::exception_ptr error) {
        {
            const std::lock_guard lock(mutex_);
            if (!error_) error_ = std::move(error);
        }
        cancel_.request_stop();
        changed_.notify_all();
    }

    // Both counters are read only after the final date has drained.
    std::uint64_t peak_bytes() const { return peak_; }
    std::uint64_t retained_bytes() const { return retained_; }

private:
    struct Task { source::Stock stock; std::uint64_t bytes; };

    bool ready() const {
        return active_ && !queue_.empty() && std::get<0>(queue_.begin()->first) == *active_;
    }

    void check_error() const {
        if (error_) std::rethrow_exception(error_);
    }

    void run(std::stop_token stop) {
        while (true) {
            Task task;
            {
                std::unique_lock lock(mutex_);
                changed_.wait(lock, stop, [&] { return error_ || ready(); });
                if (stop.stop_requested() || error_) return;
            }
            slots_.acquire();
            {
                const std::lock_guard lock(mutex_);
                if (stop.stop_requested() || error_ || !ready()) {
                    slots_.release();
                    continue;
                }
                auto first = queue_.extract(queue_.begin());
                task = std::move(first.mapped());
                ++running_;
            }
            changed_.notify_all();
            std::uint64_t retained = 0;
            try {
                const auto actual = work_(std::move(task.stock), &slots_);
                if (actual > task.bytes)
                    throw std::length_error("normalized replay exceeds its input reservation");
                retained = actual;
            } catch (...) {
                fail(std::current_exception());
            }
            slots_.release();
            {
                const std::lock_guard lock(mutex_);
                used_ -= task.bytes;
                retained_ += retained;
                --running_;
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
    std::multimap<std::tuple<std::size_t, double, std::string>, Task> queue_;
    std::optional<std::size_t> active_;
    std::size_t read_days_ = 0, running_ = 0;
    std::uint64_t used_ = 0, retained_ = 0, peak_ = 0;
    std::exception_ptr error_;
    std::stop_source cancel_;
    std::vector<std::jthread> threads_;
};

}  // namespace szse_calibration
