#pragma once

#include "../kernels/f40_assignment/f40_assignment_v1.hpp"
#include "stock_worker_slots.hpp"

namespace sse_calibration::f40_graph {

inline constexpr f40_assignment::Offset giant_component_edges = 200'000'000;
// 定价可并行，精确回退在同一次调用内串行执行。限制整个调用持有的辅助工位。
inline constexpr int giant_solver_helpers = 2;

inline void solve_sparse_component(f40_assignment::CsrView view, std::int64_t real_columns, double penalty,
        std::span<std::int64_t> selected, opening_cpp::OpeningWorkerSlots* slots, int& maximum_workers,
        StockWorkerSlots* scheduled_slots = nullptr) {
    const auto edges = std::ssize(view.weights);
    const auto solve = [&](int count) {
        maximum_workers = std::max(maximum_workers, count);
        f40_assignment::solve_v1(view, real_columns, penalty, selected, count);
    };
    if (edges >= giant_component_edges && scheduled_slots && scheduled_slots->can_reserve_f40_workers()) {
        const StockWorkerSlots::F40Lease borrowed(*scheduled_slots, giant_solver_helpers);
        solve(borrowed.count());
    } else {
        const auto helpers = edges >= f40_assignment::parallel_priced_threshold
            ? f40_assignment::maximum_workers - 1 : 0;
        const opening_cpp::OpeningWorkerLease borrowed(slots, helpers);
        solve(borrowed.count());
    }
}

}  // namespace sse_calibration::f40_graph
