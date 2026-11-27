#pragma once

#include "stock_worker_slots.hpp"

#include <algorithm>
#include <bit>
#include <chrono>
#include <condition_variable>
#include <functional>
#include <future>
#include <limits>
#include <mutex>
#include <optional>
#include <set>
#include <thread>
#include <vector>

namespace sse_calibration {

enum class StockTaskMode { serial, opportunistic, deferred };

// 撮合与支持各占一个工位。进入大分量求解时才为重股支持排队等工位。
template<class Support, class Match>
void run_stock_tasks(sse340::OpeningWorkerSlots* slots, StockTaskMode mode,
                     const Support& support, const Match& match) {
    if (mode == StockTaskMode::serial) {
        support();
        match({});
        return;
    }
    opening_cpp::OpeningWorkerLease helper(slots, 1);
    const bool reserved = helper.count() > 1;
    if (!reserved && (mode == StockTaskMode::opportunistic || !slots)) {
        match({});
        support();
        return;
    }
    std::future<void> pending;
    const auto launch = [&] {
        if (pending.valid()) return;
        pending = std::async(std::launch::async, [&] {
            struct ReturnHelper {
                opening_cpp::OpeningWorkerLease& lease;
                sse340::OpeningWorkerSlots* acquired = nullptr;
                ~ReturnHelper() {
                    if (acquired) acquired->release();
                    else lease.release();
                }
            } returned{helper};
            if (!reserved) {
                slots->acquire();
                returned.acquired = slots;
            }
            support();
        });
    };
    if (reserved) launch();
    const auto before_long_assignment = reserved ? std::function<void()>{} : std::function<void()>(launch);
    std::exception_ptr match_error;
    try {
        match(before_long_assignment);
    } catch (...) {
        match_error = std::current_exception();
    }
    if (!pending.valid()) {
        if (match_error) std::rethrow_exception(match_error);
        support();
        return;
    }
    struct RestoreCaller {
        sse340::OpeningWorkerSlots* slots;
        ~RestoreCaller() { slots->acquire(); }
    } restore{slots};
    slots->release();
    if (match_error) {
        pending.wait();
        std::rethrow_exception(match_error);
    }
    pending.get();
}

// Ready jobs compete by estimated work. Results are written by input ordinal.
template<class Input, class Work>
class StockSchedule {
public:
    StockSchedule(unsigned workers, unsigned source_slots, std::uint64_t budget, Work work,
                  std::size_t queue_limit = 0, unsigned producer_slots = 0)
        : slots_(workers, std::max(source_slots, producer_slots), source_slots),
          source_slots_(source_slots), budget_(budget),
          queue_limit_(queue_limit ? queue_limit : 2 * workers), work_(std::move(work)) {
        try {
            for (unsigned i = 0; i < workers; ++i)
                threads_.emplace_back([this] { consume(); });
        } catch (...) {
            close();
            throw;
        }
    }

    ~StockSchedule() {
        {
            std::lock_guard lock(mutex_);
            pending_.clear();
        }
        close();
    }

    double submit(std::size_t ordinal, std::uint64_t weight, std::uint64_t bytes, Input input,
                  std::uint64_t workspace = 0, std::uint64_t within_rank = 0) {
        if (bytes > budget_ || workspace > budget_ - bytes)
            throw std::length_error("SSE stock exceeds the in-flight replay budget");
        std::unique_lock lock(mutex_);
        const auto fits = [&] {
            const auto headroom = pending_workspaces_.empty() ? workspace
                : std::max(workspace, *pending_workspaces_.rbegin());
            // Keep enough space for the largest queued workspace after active work drains.
            return error_ || (pending_.size() < queue_limit_ && bytes <= budget_ - input_bytes_
                && headroom <= budget_ - input_bytes_ - bytes
                && bytes <= budget_ - input_bytes_ - workspace_bytes_);
        };
        double wait_seconds = 0;
        if (!fits()) {
            const auto started = std::chrono::steady_clock::now();
            admitted_.wait(lock, fits);
            wait_seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        }
        if (error_) std::rethrow_exception(error_);
        const auto reservation = workspace ? pending_workspaces_.insert(workspace) : pending_workspaces_.end();
        try {
            pending_.push_back({ordinal, next_sequence_++, weight, bytes, workspace, within_rank, std::move(input)});
        } catch (...) {
            if (workspace) pending_workspaces_.erase(reservation);
            throw;
        }
        std::push_heap(pending_.begin(), pending_.end());
        input_bytes_ += bytes;
        update_peak();
        if (!waiting_for_slot_ && dispatchable()) ready_.notify_one();
        return wait_seconds;
    }

    std::uint64_t finish() {
        close();
        threads_.clear();
        if (error_) std::rethrow_exception(error_);
        return peak_bytes_;
    }

    template<class WorkWithSlots>
    void with_slots(unsigned count, const WorkWithSlots& work) {
        struct Permits {
            sse340::OpeningWorkerSlots& slots;
            unsigned acquired = 0;
            ~Permits() { if (acquired) slots.release(acquired); }
        } permits{slots_};
        for (; permits.acquired < count; ++permits.acquired) slots_.acquire();
        work(slots_);
    }

    void fail(std::exception_ptr error) {
        const std::lock_guard lock(mutex_);
        if (!error_) error_ = std::move(error);
        ready_.notify_all();
        admitted_.notify_all();
    }

private:
    struct Job {
        std::size_t ordinal, sequence;
        std::uint64_t weight, bytes, workspace, within_rank;
        Input input;

        bool operator<(const Job& other) const {
            if (weight != other.weight) return weight < other.weight;
            if (within_rank != other.within_rank) return within_rank < other.within_rank;
            if (ordinal != other.ordinal) return ordinal > other.ordinal;
            return sequence > other.sequence;
        }
    };

    std::uint64_t free_workspace() const { return budget_ - input_bytes_ - workspace_bytes_; }

    bool dispatchable() const {
        return !pending_.empty() && (pending_workspaces_.size() < pending_.size()
            || *pending_workspaces_.begin() <= free_workspace());
    }

    Job take_ready() {
        if (pending_.front().workspace <= free_workspace()) {
            std::pop_heap(pending_.begin(), pending_.end());
            auto job = std::move(pending_.back());
            pending_.pop_back();
            return job;
        }
        // Running work can temporarily block the largest job. Use an
        // admissible stock without discarding that job's priority.
        const auto free = free_workspace();
        auto best = pending_.end();
        for (auto job = pending_.begin(); job != pending_.end(); ++job)
            if (job->workspace <= free && (best == pending_.end() || *best < *job)) best = job;
        auto job = std::move(*best);
        if (best != pending_.end() - 1) *best = std::move(pending_.back());
        pending_.pop_back();
        std::make_heap(pending_.begin(), pending_.end());
        return job;
    }

    void update_peak() {
        peak_bytes_ = std::max(peak_bytes_, input_bytes_ + workspace_bytes_);
    }

    void close() {
        std::lock_guard lock(mutex_);
        if (closed_) return;
        closed_ = true;
        if (source_slots_) slots_.release(source_slots_);
        ready_.notify_all();
        admitted_.notify_all();
    }

    void consume() {
        for (;;) {
            auto job = [&]() -> std::optional<Job> {
                std::unique_lock lock(mutex_);
                ready_.wait(lock, [&] {
                    return error_ || (closed_ && pending_.empty()) || (!waiting_for_slot_ && dispatchable());
                });
                if (error_ || pending_.empty()) return {};
                // Only one dispatcher may wait for a permit. Idle dispatchers
                // cannot take slots away from an opening kernel with no queued stock.
                if (!slots_.try_dispatch()) {
                    waiting_for_slot_ = true;
                    lock.unlock();
                    slots_.acquire_for_dispatch();
                    lock.lock();
                    waiting_for_slot_ = false;
                    if (error_ || !dispatchable()) {
                        slots_.release();
                        ready_.notify_all();
                        return {};
                    }
                }
                auto result = take_ready();
                if (result.workspace) pending_workspaces_.erase(pending_workspaces_.find(result.workspace));
                workspace_bytes_ += result.workspace;
                update_peak();
                admitted_.notify_all();
                if (closed_ && pending_.empty()) ready_.notify_all();
                else if (dispatchable()) ready_.notify_one();
                return result;
            }();
            if (!job) {
                const std::lock_guard lock(mutex_);
                if (error_ || (closed_ && pending_.empty())) return;
                continue;
            }
            const auto bytes = job->bytes, workspace = job->workspace;
            try {
                work_(job->ordinal, job->input, slots_);
            } catch (...) {
                fail(std::current_exception());
            }
            job.reset();
            {
                std::lock_guard lock(mutex_);
                input_bytes_ -= bytes;
                workspace_bytes_ -= workspace;
                admitted_.notify_all();
                if (!waiting_for_slot_ && dispatchable()) ready_.notify_one();
            }
            slots_.release();
        }
    }

    StockWorkerSlots slots_;
    const unsigned source_slots_;
    const std::uint64_t budget_;
    const std::size_t queue_limit_;
    Work work_;
    std::mutex mutex_;
    // 提交者等待队列容量和内存。计算工位只等待可派发的任务。
    std::condition_variable ready_, admitted_;
    std::vector<Job> pending_;
    std::multiset<std::uint64_t> pending_workspaces_;
    std::exception_ptr error_;
    std::uint64_t input_bytes_ = 0, workspace_bytes_ = 0, peak_bytes_ = 0;
    std::size_t next_sequence_ = 0;
    bool closed_ = false, waiting_for_slot_ = false;
    std::vector<std::jthread> threads_;
};

// 日期归约保持原顺序，驻留的原始支持最多三日，包含正在归约的一日。
template<class Input, class Work>
class CalibrationSchedule {
public:
    CalibrationSchedule(unsigned workers, unsigned source_slots, std::uint64_t input_bytes, std::size_t days, Work work)
        : work_(std::move(work)), source_slots_(source_slots),
          day_window_(workers == 1 ? 2 : 3), days_(days),
          stocks_(workers, 0, input_bytes, [this](std::size_t day, Input& input, auto& slots) {
              {
                  const std::lock_guard lock(mutex_);
                  update_overlap(day, true);
              }
              try {
                  work_(day, std::move(input), &slots);
              } catch (...) {
                  fail(std::current_exception());
              }
              const std::lock_guard lock(mutex_);
              update_overlap(day, false);
              --days_[day].pending;
              changed_.notify_all();
          }, std::numeric_limits<std::size_t>::max(), source_slots) {}

    template<class Read>
    void read_day(std::size_t day, const Read& read) {
        {
            std::unique_lock lock(mutex_);
            changed_.wait(lock, [&] {
                return error_ || day - retired_ < day_window_;
            });
            check_error();
        }
        stocks_.with_slots(source_slots_, [&](auto&) { read(stop_.get_token()); });
        const std::lock_guard lock(mutex_);
        days_[day].read = true;
        changed_.notify_all();
    }

    double submit(std::size_t day, Input input, std::uint64_t bytes, std::uint64_t weight, bool first,
                  std::uint64_t workspace = 0) {
        const auto rank = first ? 31U : weight > 1 ? std::min(30U, static_cast<unsigned>(std::bit_width(weight) - 1)) : 0U;
        {
            const std::lock_guard lock(mutex_);
            check_error();
            ++days_[day].pending;
        }
        // Start a known long-tail stock as soon as its day is admitted. Other
        // stocks still follow the date order and the within-date work buckets.
        const auto order = 32 * day + 31 - rank + (first ? 0 : 32 * days_.size());
        return stocks_.submit(day, std::numeric_limits<std::uint64_t>::max() - order,
                              bytes, std::move(input), workspace, weight);
    }

    template<class Reduce>
    void reduce_day(std::size_t day, const Reduce& reduce) {
        {
            std::unique_lock lock(mutex_);
            changed_.wait(lock, [&] { return error_ || (days_[day].read && !days_[day].pending); });
            check_error();
        }
        stocks_.with_slots(1, [&](auto& slots) {
            reduce(slots);
            const std::lock_guard lock(mutex_);
            ++retired_;
            changed_.notify_all();
        });
    }

    void fail(std::exception_ptr error) {
        {
            const std::lock_guard lock(mutex_);
            if (!error_) error_ = error;
            changed_.notify_all();
        }
        stop_.request_stop();
        stocks_.fail(std::move(error));
    }

    std::uint64_t finish() { return stocks_.finish(); }
    double overlap_seconds() const { return std::chrono::duration<double>(overlap_).count(); }

private:
    using Clock = std::chrono::steady_clock;
    struct Date {
        std::size_t pending = 0, running = 0;
        bool read = false;
    };

    void check_error() const {
        if (error_) std::rethrow_exception(error_);
    }

    void update_overlap(std::size_t day, bool start) {
        auto& running = days_[day].running;
        if (start) {
            if (++running == 1 && ++running_days_ == 2) overlap_start_ = Clock::now();
        } else if (--running == 0 && --running_days_ == 1) {
            overlap_ += Clock::now() - overlap_start_;
        }
    }

    Work work_;
    unsigned source_slots_, day_window_;
    std::vector<Date> days_;
    std::mutex mutex_;
    std::condition_variable changed_;
    std::exception_ptr error_;
    std::stop_source stop_;
    std::size_t retired_ = 0, running_days_ = 0;
    Clock::time_point overlap_start_{};
    Clock::duration overlap_{};
    StockSchedule<Input, std::function<void(std::size_t, Input&, StockWorkerSlots&)>> stocks_;
};

}  // namespace sse_calibration
