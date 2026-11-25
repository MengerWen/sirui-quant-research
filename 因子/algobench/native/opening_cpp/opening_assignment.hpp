#pragma once

#include "opening_matching_resources.hpp"

#include <rectangular_lsap.h>

#include <limits>
#include <span>
#include <vector>

namespace opening_cpp {

template<class FillRow>
void solve_opening_dense(std::span<std::int64_t> selected, std::int64_t real_columns,
    const FillRow& fill, const char* solve_error, const char* axis_error) {
    const auto rows = static_cast<std::int64_t>(selected.size());
    const auto columns = real_columns + rows;
    std::vector<double> objective(rows * columns, -std::numeric_limits<double>::infinity());
    for (std::int64_t row = 0; row < rows; ++row) {
        auto values = std::span(objective).subspan(row * columns, columns);
        fill(row, values);
        values[real_columns + row] = 0.0;
    }
    std::vector<std::int64_t> row_order(rows);
    if (solve_rectangular_linear_sum_assignment(rows, columns, objective.data(), true,
            row_order.data(), selected.data())) throw std::runtime_error(solve_error);
    for (std::int64_t i = 0; i < rows; ++i)
        if (row_order[i] != i) throw std::logic_error(axis_error);
}

template<class FillRow>
void solve_opening_dense(std::span<std::int64_t> selected, std::int64_t real_columns,
    OpeningGraphBudget& budget, const FillRow& fill) {
    const auto rows = static_cast<std::int64_t>(selected.size());
    OpeningGraphBudget::Reservation workspace(budget);
    workspace.grow(8 * rows * (real_columns + rows));
    solve_opening_dense(selected, real_columns, fill,
        "opening dense assignment failed", "opening dense assignment row order differs");
}

}  // namespace opening_cpp
