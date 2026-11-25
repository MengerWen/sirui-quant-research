#pragma once

#include "calibration.hpp"

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <exception>
#include <mutex>
#include <thread>
#include <tuple>

namespace szse_calibration {

// One source advances in date order. Both admitted dates share the same
// input budget and worker permits. Only the caller's reductions are ordered.
class StockPipeline {
public:
    static constexpr std::size_t days_in_flight = 2;
    using Work = std::function<std::uint64_t(std::size_t, source::Stock, WorkerSlots*)>;

    StockPipeline(unsigned workers, unsigned source_slots, std::uint64_t bytes, std::size_t days, Work work,
                  std::size_t maximum_ready_stocks = 16)
        : work_(std::move(work)), budget_(bytes), capacity_(workers * 4),
          slots_(workers), source_slots_(std::min(source_slots, workers - 1)), days_(days) {
        for (std::size_t i = 0; i < std::min<std::size_t>(workers, maximum_ready_stocks); ++i)
            threads_.emplace_back([this](std::stop_token stop) { run(stop); });
    }

    ~StockPipeline() {
        for (auto& thread : threads_) thread.request_stop();
    }

    template<class Read>
    void read_day(std::size_t day, const Read& read) {
        {
            std::unique_lock lock(mutex_);
            changed_.wait(lock, [&] { return error_ || day - retired_ < days_in_flight; });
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
        queue_.emplace(std::move(key), Task{day, std::move(stock), bytes});
        ++days_[day].pending;
        used_ += bytes;
        peak_ = std::max(peak_, used_ + retained_);
        changed_.notify_all();
    }

    void drain(std::size_t day) {
        std::unique_lock lock(mutex_);
        changed_.wait(lock, [&] { return error_ || (read_days_ > day && !days_[day].pending); });
        check_error();
    }

    void retire(std::size_t day) {
        const std::lock_guard lock(mutex_);
        if (day != retired_ || read_days_ <= day || days_[day].pending)
            throw std::logic_error("calibration day retired before ordered drain");
        ++retired_;
        changed_.notify_all();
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
    double overlap_seconds(std::size_t day) const {
        return std::chrono::duration<double>(days_[day].overlap).count();
    }

private:
    using Clock = std::chrono::steady_clock;
    struct Task { std::size_t day; source::Stock stock; std::uint64_t bytes; };
    struct Day {
        std::size_t pending = 0, running = 0;
        Clock::duration overlap{};
    };

    void change_running(std::size_t day, bool start) {
        auto& running = days_[day].running;
        if (start) {
            if (++running != 1) return;
            ++running_days_;
        } else {
            if (--running != 0) return;
            --running_days_;
        }
        // Only two adjacent days may be admitted at a time.
        const auto now = Clock::now();
        if (running_days_ == 2) overlap_start_ = now;
        else if (overlap_start_) {
            days_[retired_ + 1].overlap += now - *overlap_start_;
            overlap_start_.reset();
        }
    }

    void check_error() const {
        if (error_) std::rethrow_exception(error_);
    }

    void run(std::stop_token stop) {
        while (true) {
            Task task;
            {
                std::unique_lock lock(mutex_);
                changed_.wait(lock, stop, [&] { return error_ || !queue_.empty(); });
                if (stop.stop_requested() || error_) return;
            }
            slots_.acquire();
            {
                const std::lock_guard lock(mutex_);
                if (stop.stop_requested() || error_ || queue_.empty()) {
                    slots_.release();
                    continue;
                }
                auto first = queue_.extract(queue_.begin());
                task = std::move(first.mapped());
                change_running(task.day, true);
            }
            changed_.notify_all();
            std::uint64_t retained = 0;
            try {
                const auto actual = work_(task.day, std::move(task.stock), &slots_);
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
                change_running(task.day, false);
                --days_[task.day].pending;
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
    std::vector<Day> days_;
    std::optional<Clock::time_point> overlap_start_;
    std::size_t read_days_ = 0, retired_ = 0, running_days_ = 0;
    std::uint64_t used_ = 0, retained_ = 0, peak_ = 0;
    std::exception_ptr error_;
    std::stop_source cancel_;
    std::vector<std::jthread> threads_;
};

}  // namespace szse_calibration
