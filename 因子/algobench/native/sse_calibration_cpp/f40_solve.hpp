#pragma once

#include "../kernels/f40_assignment/f40_assignment_v1.hpp"
#include "stock_worker_slots.hpp"

namespace sse_calibration::f40_graph {

inline void solve_sparse_component(f40_assignment::CsrView view, std::int64_t real_columns, double penalty,
        std::span<std::int64_t> selected, opening_cpp::OpeningWorkerSlots* slots, int& maximum_workers,
        StockWorkerSlots* scheduled_slots = nullptr) {
    const bool large = std::ssize(view.weights) >= f40_assignment::parallel_priced_threshold;
    const auto solve = [&](int count) {
        maximum_workers = std::max(maximum_workers, count);
        f40_assignment::solve_v1(view, real_columns, penalty, selected, count);
    };
    if (large && scheduled_slots && scheduled_slots->can_reserve_f40_workers()) {
        const StockWorkerSlots::F40Lease borrowed(*scheduled_slots, f40_assignment::maximum_workers - 1);
        solve(borrowed.count());
    } else {
        const opening_cpp::OpeningWorkerLease borrowed(slots, large ? f40_assignment::maximum_workers - 1 : 0);
        solve(borrowed.count());
    }
}

}  // namespace sse_calibration::f40_graph
