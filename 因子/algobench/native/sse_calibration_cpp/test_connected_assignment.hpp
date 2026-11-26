#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <iterator>
#include <vector>

namespace f40_test {

using Index = std::int64_t;
inline constexpr double penalty = 0.015625;

struct Graph {
    Index columns;
    std::vector<Index> offsets{0};
    std::vector<std::int32_t> indices;
    std::vector<double> weights;

    void edge(Index column, double weight) {
        indices.push_back(static_cast<std::int32_t>(column));
        weights.push_back(weight);
    }

    void end_row() { offsets.push_back(std::ssize(indices)); }
};

inline Graph connected_graph(int shape, Index rows) {
    const bool skewed = shape == 1 || shape == 2;
    const Index width = skewed ? 4096 : 2048;
    Graph graph{0, {0}, {}, {}};
    graph.indices.reserve(rows * width);
    graph.weights.reserve(rows * width);
    for (Index i = 0; i < rows; ++i) {
        const auto first = skewed ? i / 2 : i;
        const auto count = skewed && i % 8 ? width / 4 : width;
        // 相邻行的窗口相交，重复价格目标使各行在同一分量中竞争。
        const auto group = skewed ? 128 : 512;
        const auto target = i / group * (skewed ? group / 2 : group) + width / 4;
        for (Index j = first; j < first + count; ++j) {
            if (shape == 3 && (i + j) % 5 == 0) continue;
            const auto distance = std::abs(j - target);
            const auto loss = shape == 2 ? distance / 8 : distance * (1 + i % 3) + (j < target);
            graph.edge(j, 1.0 - std::ldexp(static_cast<double>(loss), -18));
        }
        graph.end_row();
        graph.columns = std::max(graph.columns, first + count);
    }
    return graph;
}

}  // namespace f40_test
