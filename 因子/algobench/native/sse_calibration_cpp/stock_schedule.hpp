#pragma once

#include "opening_matching_resources.hpp"

#include <condition_variable>
#include <future>
#include <optional>

namespace sse_calibration {

// The caller and the second task each own one permit. Inner kernels can
// borrow from the same pool, including when other stocks finish.
template<class Support, class Match>
void run_stock_tasks(sse340::OpeningWorkerSlots* slots, bool heavy, const Support& support, const Match& match) {
    opening_cpp::OpeningWorkerLease helper(slots, heavy ? 1 : 0);
    if (helper.count() == 1) {
        support();
        match();
        return;
    }
    auto pending = std::async(std::launch::async, [&] {
        struct ReturnHelper {
            opening_cpp::OpeningWorkerLease& lease;
            ~ReturnHelper() { lease.release(); }
        } returned{helper};
        support();
    });
    match();
    struct RestoreCaller {
        sse340::OpeningWorkerSlots* slots;
        ~RestoreCaller() { slots->acquire(); }
    } restore{slots};
    slots->release();
    pending.get();
}

// Ready jobs compete by estimated work. Results are written by input ordinal.
template<class Input, class Work>
class StockSchedule {
public:
    StockSchedule(unsigned workers, unsigned source_slots, std::uint64_t budget, Work work)
        : slots_(workers - source_slots), source_slots_(source_slots), budget_(budget),
          queue_limit_(2 * workers), work_(std::move(work)) {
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

    void submit(std::size_t ordinal, std::uint64_t weight, std::uint64_t bytes, Input input) {
        if (bytes > budget_) throw std::length_error("SSE stock exceeds the in-flight replay budget");
        std::unique_lock lock(mutex_);
        ready_.wait(lock, [&] {
            return error_ || (pending_.size() < queue_limit_ && bytes <= budget_ - active_bytes_);
        });
        if (error_) std::rethrow_exception(error_);
        pending_.push_back({ordinal, weight, bytes, std::move(input)});
        std::push_heap(pending_.begin(), pending_.end());
        active_bytes_ += bytes;
        peak_bytes_ = std::max(active_bytes_, peak_bytes_);
        ready_.notify_all();
    }

    std::uint64_t finish() {
        close();
        threads_.clear();
        if (error_) std::rethrow_exception(error_);
        return peak_bytes_;
    }

private:
    struct Job {
        std::size_t ordinal;
        std::uint64_t weight, bytes;
        Input input;

        bool operator<(const Job& other) const {
            if (weight != other.weight) return weight < other.weight;
            return ordinal > other.ordinal;
        }
    };

    void close() {
        std::lock_guard lock(mutex_);
        if (closed_) return;
        closed_ = true;
        if (source_slots_) slots_.release(source_slots_);
        ready_.notify_all();
    }

    void consume() {
        for (;;) {
            auto job = [&]() -> std::optional<Job> {
                std::unique_lock lock(mutex_);
                ready_.wait(lock, [&] {
                    return error_ || (closed_ && pending_.empty()) || (!pending_.empty() && !waiting_for_slot_);
                });
                if (error_ || pending_.empty()) return {};
                // Only one dispatcher may wait for a permit. Idle dispatchers
                // cannot take slots away from an opening kernel with no queued stock.
                if (!slots_.try_acquire()) {
                    waiting_for_slot_ = true;
                    lock.unlock();
                    slots_.acquire();
                    lock.lock();
                    waiting_for_slot_ = false;
                    if (error_ || pending_.empty()) {
                        slots_.release();
                        ready_.notify_all();
                        return {};
                    }
                }
                std::pop_heap(pending_.begin(), pending_.end());
                auto result = std::move(pending_.back());
                pending_.pop_back();
                ready_.notify_all();
                return result;
            }();
            if (!job) return;
            const auto bytes = job->bytes;
            try {
                work_(job->ordinal, job->input, slots_);
            } catch (...) {
                std::lock_guard lock(mutex_);
                if (!error_) error_ = std::current_exception();
            }
            job.reset();
            {
                std::lock_guard lock(mutex_);
                active_bytes_ -= bytes;
                ready_.notify_all();
            }
            slots_.release();
        }
    }

    sse340::OpeningWorkerSlots slots_;
    const unsigned source_slots_;
    const std::uint64_t budget_;
    const std::size_t queue_limit_;
    Work work_;
    std::mutex mutex_;
    std::condition_variable ready_;
    std::vector<Job> pending_;
    std::exception_ptr error_;
    std::uint64_t active_bytes_ = 0, peak_bytes_ = 0;
    bool closed_ = false, waiting_for_slot_ = false;
    std::vector<std::jthread> threads_;
};

}  // namespace sse_calibration
