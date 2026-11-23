#include "../native/pair_engine.cpp"

#include <cassert>
#include <numeric>

void check_initial_block_tie() {
    constexpr std::int32_t columns = 3 * 128;
    const std::int32_t offsets[] = {0, columns};
    std::vector<std::int32_t> indices(columns);
    std::iota(indices.begin(), indices.end(), 0);
    std::vector<double> weights(columns);
    weights[3] = weights[2 * 128 + 5] = std::numeric_limits<double>::denorm_min();
    const BorrowedWeightRows<std::int32_t> rows{offsets, indices.data(), weights.data(), 0, columns, 0.};

    std::int64_t expected, actual;
    solve_sparse_assignment(rows, 1, columns + 1, &expected);
    assert(expected == 3);
    for (const auto budget : {2, 32}) {
        PackedAssignmentBounds bounds(rows, 1, columns + 1, budget);
        assert(bounds.initial_candidate(0) == expected);
        solve_sparse_assignment<false, true, true>(rows, 1, columns + 1, &actual, budget);
        assert(actual == expected);
    }
}

int main() {
    check_initial_block_tie();
    constexpr int columns = 5 * 128 + 9;
    std::vector<std::int32_t> offsets{0}, indices;
    std::vector<double> weights;
    for (int i = 0; i < 12; ++i) {
        for (int j = 0; j < columns; ++j) {
            if (i == 0 || (i + j) % 4 == 0) continue;
            indices.push_back(j);
            weights.push_back(j == 3 || j == 7 ? 100. : 1. + (i + j) % 3);
        }
        offsets.push_back(static_cast<std::int32_t>(indices.size()));
    }
    const BorrowedWeightRows<std::int32_t> rows{offsets.data(), indices.data(), weights.data(), 0, columns, 0.25};
    for (const int budget : {25, 1000}) {
        const std::int64_t axis = columns + 12;
        std::vector<std::int64_t> expected(12), actual(12);
        solve_sparse_assignment(rows, 12, axis, expected.data());
        solve_sparse_assignment<false, true, true>(rows, 12, axis, actual.data(), budget);
        assert(actual == expected);
        const std::vector<std::int64_t> wide_offsets(offsets.begin(), offsets.end());
        assert(pair_sparse_assignment_borrowed64_32(12, axis, indices.size(), wide_offsets.data(),
            indices.data(), weights.data(), actual.data(), 0, 0.25) == 0);
        assert(actual == expected);
        PackedAssignmentBounds index(rows, 12, axis, budget);
        std::vector<double> dual(axis, 0.);
        assert(index.row(0).empty());
        assert(index.initial_candidate(0) == -1);
        assert(!index.row(11).empty());
        const auto check = [&] {
            std::size_t blocks = 0;
            for (int i = 0; i < 12; ++i) {
                const auto row = rows.row(i);
                std::int64_t previous = 0;
                for (const auto& block : index.row(i)) {
                    assert(previous <= block.first && block.first < block.last && block.last <= row.count);
                    previous = block.last;
                    ++blocks;
                    for (auto j = block.first; j < block.last; ++j) {
                        assert(index.lower_bound(block, .125) <= row.cost(j) - dual[row.column(j)] - .125);
                    }
                }
            }
            assert(blocks <= static_cast<std::size_t>(budget));
        };
        check();
        for (int pass = 0; pass < 4; ++pass) {
            for (int j = axis - 1; j >= 0; --j) {
                const double value = pass % 2 ? -8. : (j % 17 == 0 ? 8. : -2.);
                index.update(dual, j, value);
                if (j % 79 == 0) check();
            }
            check();
            if (pass % 2) {
                // Every actual column has the same dual. Exclude padded tree leaves.
                for (const auto& block : index.row(11)) {
                    const auto row = rows.row(11);
                    if (row.column(block.last - 1) < 512) {
                        assert(index.lower_bound(block, 0.) == block.minimum_cost + 8.);
                    }
                }
            }
        }
    }
}
