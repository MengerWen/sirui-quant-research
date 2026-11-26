#pragma once

#include "calibration.hpp"
#include "opening_f40_matching.hpp"

#include <algorithm>
#include <condition_variable>
#include <mutex>

namespace szse_calibration {

inline constexpr std::uint64_t gib = 1ULL << 30;
inline constexpr std::uint64_t minimum_graph_bytes = 64ULL << 20;

struct StructuralWorkspaceExceeded : std::length_error {
    using std::length_error::length_error;
};

class GraphPool {
public:
    class Lease {
    public:
        Lease(const Lease&) = delete;
        Lease& operator=(const Lease&) = delete;
        ~Lease() {
            {
                const std::lock_guard lock(pool_.mutex_);
                pool_.used_ -= bytes_;
            }
            pool_.changed_.notify_all();
        }

        bool try_grow(std::uint64_t bytes) {
            const std::lock_guard lock(pool_.mutex_);
            if (bytes <= bytes_) return true;
            const auto extra = bytes - bytes_;
            if (bytes > pool_.stock_limit_ || extra > pool_.capacity_ - pool_.used_) return false;
            pool_.used_ += extra;
            bytes_ = bytes;
            pool_.record_peak(bytes_);
            return true;
        }

        void shrink(std::uint64_t bytes) {
            {
                const std::lock_guard lock(pool_.mutex_);
                if (bytes >= bytes_) return;
                pool_.used_ -= bytes_ - bytes;
                bytes_ = bytes;
            }
            pool_.changed_.notify_all();
        }

    private:
        friend class GraphPool;
        Lease(GraphPool& pool, std::uint64_t bytes) : pool_(pool), bytes_(bytes) {}
        GraphPool& pool_;
        std::uint64_t bytes_;
    };

    GraphPool(std::uint64_t capacity, std::uint64_t stock_limit)
        : capacity_(capacity), stock_limit_(stock_limit) {
        if (stock_limit < minimum_graph_bytes || stock_limit > capacity)
            throw std::invalid_argument("invalid shared or per-stock graph budget");
    }

    std::uint64_t stock_limit() const { return stock_limit_; }

    Lease acquire(std::uint64_t bytes, WorkerSlots* slots) {
        if (bytes > stock_limit_) throw std::logic_error("graph reservation exceeds the stock limit");
        std::unique_lock lock(mutex_);
        const auto fits = [&] { return bytes <= capacity_ - used_; };
        // Waiting stock workers leave their CPU permit available to the graph
        // that is already admitted. Never wait holding part of a graph lease.
        const bool wait = !fits();
        if (wait && slots) slots->release();
        changed_.wait(lock, fits);
        used_ += bytes;
        record_peak(bytes);
        lock.unlock();
        if (wait && slots) slots->acquire();
        return Lease(*this, bytes);
    }

    Json metrics() const {
        const std::lock_guard lock(mutex_);
        return {{"pool_bytes", capacity_}, {"max_stock_bytes", stock_limit_},
                {"peak_admitted_bytes", peak_}, {"largest_stock_reservation_bytes", max_admitted_}};
    }

private:
    void record_peak(std::uint64_t bytes) {
        peak_ = std::max(peak_, used_);
        max_admitted_ = std::max(max_admitted_, bytes);
    }

    const std::uint64_t capacity_, stock_limit_;
    std::uint64_t used_ = 0, peak_ = 0, max_admitted_ = 0;
    mutable std::mutex mutex_;
    std::condition_variable changed_;
};

// The shared F40 builder charges 32 bytes per retained edge and 256 per
// axis node. Cap the reservation but let the builder count positive edges:
// the time-window bound can include many candidates eliminated by scoring.
inline std::uint64_t f40_reservation(const GraphPool& pool, std::uint64_t nodes, std::uint64_t edges) {
    const auto cap = pool.stock_limit();
    if (nodes > cap / 256 || edges > (cap - 256 * nodes) / 32) return cap;
    return std::max(minimum_graph_bytes, 256 * nodes + 32 * edges);
}

szse344::F40Matching match_f40_admitted(const StockDay&, std::span<const szse344::F40Episode>,
                                       const szse344::F40CandidateOptions&, GraphPool&, WorkerSlots*);

}  // namespace szse_calibration
