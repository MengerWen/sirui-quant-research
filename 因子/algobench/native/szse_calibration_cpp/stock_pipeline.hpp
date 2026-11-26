#pragma once

#include "calibration.hpp"

#include <algorithm>
#include <bit>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <deque>
#include <exception>
#include <mutex>
#include <set>
#include <thread>

namespace szse_calibration {

// One source advances in date order. Both admitted dates share the same
// input budget and worker permits. Only the caller's reductions are ordered.
class StockPipeline {
public:
    static constexpr std::size_t days_in_flight = 2;
    using Work = std::function<std::uint64_t(std::size_t, source::Stock, WorkerSlots*)>;

    StockPipeline(unsigned workers, unsigned source_slots, std::uint64_t bytes, std::size_t days, Work work,
                  std::size_t maximum_ready_stocks = 16, bool defer_workspace = false)
        : work_(std::move(work)), budget_(bytes),
          slots_(workers), source_slots_(std::min(source_slots, workers - 1)),
          defer_workspace_(defer_workspace), days_(days) {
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
            if (day - retired_ >= days_in_flight) {
                const auto started = Clock::now();
                changed_.wait(lock, [&] { return error_ || day - retired_ < days_in_flight; });
                days_[day].admission_wait = Clock::now() - started;
            }
            check_error();
        }
        {
            struct ReleaseSlots {
                WorkerSlots& slots;
                unsigned count;
                ~ReleaseSlots() { if (count) slots.release(count); }
            } release{slots_, 0};
            const auto started = Clock::now();
            for (; release.count < source_slots_; ++release.count) slots_.acquire();
            if (source_slots_) {
                const std::lock_guard lock(mutex_);
                days_[day].source_slot_wait = Clock::now() - started;
                check_error();
            }
            read(cancel_.get_token());
        }
        const std::lock_guard lock(mutex_);
        read_days_ = day + 1;
        changed_.notify_all();
    }

    void submit(std::size_t day, source::Stock stock, std::uint64_t bytes, double priority, bool first = false) {
        submit_with_workspace(day, std::move(stock), bytes, 0, priority, first);
    }

    void submit_with_workspace(std::size_t day, source::Stock stock, std::uint64_t input,
                               std::uint64_t workspace, double priority, bool first) {
        if (!defer_workspace_) {
            input += workspace;
            workspace = 0;
        }
        const auto rank = first ? 31U : priority > 1.0
            ? static_cast<unsigned>(std::min(30, std::ilogb(priority))) : 0U;
        std::unique_lock lock(mutex_);
        const auto exceeds_budget = [&] {
            return input > budget_ - retained_ || workspace > budget_ - retained_ - input;
        };
        const auto available = [&] {
            if (error_ || exceeds_budget()) return true;
            const auto free = budget_ - retained_ - used_;
            // 排队输入必须留出至少一份可派发的工作区，避免积压占满预算。
            const auto headroom = workspaces_.empty() ? workspace : std::max(workspace, *workspaces_.rbegin());
            return input <= free && headroom <= free - input;
        };
        if (!available()) {
            const auto started = Clock::now();
            changed_.wait(lock, available);
            ++days_[day].input_waits;
            days_[day].input_wait += Clock::now() - started;
        }
        check_error();
        if (exceeds_budget())
            throw std::length_error(stock.date + "/" + stock.code + " normalization requires "
                + std::to_string(input + workspace) + " input bytes; remaining budget="
                + std::to_string(budget_ - retained_));
        auto& queue = ready_[day % days_in_flight];
        auto& bucket = queue.buckets[rank];
        bucket.push_back({day, std::move(stock), input, workspace});
        if (workspace) {
            try {
                workspaces_.insert(workspace);
            } catch (...) {
                bucket.pop_back();
                throw;
            }
        }
        queue.nonempty |= std::uint32_t{1} << rank;
        ++days_[day].pending;
        used_ += input;
        peak_ = std::max(peak_, used_ + retained_);
        ready_changed_.notify_one();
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
        ready_changed_.notify_all();
        changed_.notify_all();
    }

    // Both counters are read only after the final date has drained.
    std::uint64_t peak_bytes() const { return peak_; }
    std::uint64_t retained_bytes() const { return retained_; }
    double overlap_seconds(std::size_t day) const {
        return std::chrono::duration<double>(days_[day].overlap).count();
    }
    std::size_t input_waits(std::size_t day) const { return days_[day].input_waits; }
    double input_wait_seconds(std::size_t day) const {
        return std::chrono::duration<double>(days_[day].input_wait).count();
    }
    double source_slot_wait_seconds(std::size_t day) const {
        return std::chrono::duration<double>(days_[day].source_slot_wait).count();
    }
    double admission_wait_seconds(std::size_t day) const {
        return std::chrono::duration<double>(days_[day].admission_wait).count();
    }

private:
    using Clock = std::chrono::steady_clock;
    struct Task {
        std::size_t day;
        source::Stock stock;
        std::uint64_t input, workspace;
    };
    struct Day {
        std::size_t pending = 0, running = 0, input_waits = 0;
        Clock::duration overlap{}, input_wait{}, source_slot_wait{}, admission_wait{};
    };
    struct Ready {
        // Match the source's explicit priorities first, then use powers of two
        // to prefer large stocks without sorting on the delivery thread.
        std::array<std::deque<Task>, 32> buckets;
        std::uint32_t nonempty = 0;
    };

    Ready& next_queue() {
        auto& oldest = ready_[retired_ % days_in_flight];
        return oldest.nonempty ? oldest : ready_[(retired_ + 1) % days_in_flight];
    }

    bool ready() {
        const auto& queue = next_queue();
        return queue.nonempty &&
            queue.buckets[std::bit_width(queue.nonempty) - 1].front().workspace <= budget_ - used_ - retained_;
    }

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
                ready_changed_.wait(lock, stop, [&] { return error_ || ready(); });
                if (stop.stop_requested() || error_) return;
            }
            slots_.acquire();
            {
                const std::lock_guard lock(mutex_);
                if (stop.stop_requested() || error_ || !ready()) {
                    slots_.release();
                    continue;
                }
                auto& queue = next_queue();
                const auto rank = std::bit_width(queue.nonempty) - 1;
                auto& bucket = queue.buckets[rank];
                task = std::move(bucket.front());
                bucket.pop_front();
                if (bucket.empty()) queue.nonempty &= ~(std::uint32_t{1} << rank);
                if (task.workspace) {
                    workspaces_.erase(workspaces_.find(task.workspace));
                    used_ += task.workspace;
                    peak_ = std::max(peak_, used_ + retained_);
                }
                change_running(task.day, true);
                if (defer_workspace_ && ready()) ready_changed_.notify_one();
            }
            std::uint64_t retained = 0;
            const auto reserved = task.input + task.workspace;
            try {
                const auto actual = work_(task.day, std::move(task.stock), &slots_);
                if (actual > reserved || (defer_workspace_ && actual))
                    throw std::length_error("normalized replay exceeds its input reservation");
                retained = actual;
            } catch (...) {
                fail(std::current_exception());
            }
            slots_.release();
            bool workspace_ready = false;
            {
                const std::lock_guard lock(mutex_);
                const bool was_ready = defer_workspace_ && ready();
                used_ -= reserved;
                retained_ += retained;
                change_running(task.day, false);
                --days_[task.day].pending;
                workspace_ready = defer_workspace_ && !was_ready && ready();
            }
            if (workspace_ready) ready_changed_.notify_one();
            changed_.notify_all();
        }
    }

    Work work_;
    const std::uint64_t budget_;
    WorkerSlots slots_;
    const unsigned source_slots_;
    const bool defer_workspace_;
    std::mutex mutex_;
    // A submitted stock wakes one consumer. Drain and admission wait for
    // completion or source progress separately from the stock queue.
    std::condition_variable changed_;
    std::condition_variable_any ready_changed_;
    std::array<Ready, days_in_flight> ready_;
    std::multiset<std::uint64_t> workspaces_;
    std::vector<Day> days_;
    std::optional<Clock::time_point> overlap_start_;
    std::size_t read_days_ = 0, retired_ = 0, running_days_ = 0;
    std::uint64_t used_ = 0, retained_ = 0, peak_ = 0;
    std::exception_ptr error_;
    std::stop_source cancel_;
    std::vector<std::jthread> threads_;
};

}  // namespace szse_calibration
