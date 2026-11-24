#include "bbo_sweep.hpp"

#include <functional>
#include <iostream>
#include <random>

namespace {
using namespace algobench::bbo_sweep;

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

void check_windows() {
    constexpr std::array<std::int64_t, 8> quotes{INT64_MIN, INT64_MIN + 2, -8, -2, -2, 0, 7, 9};
    constexpr std::array<std::int64_t, 10> actions{3, INT64_MIN, -2, -8, 7, -2, 0, INT64_MIN + 1, 20, 8};
    constexpr std::array<double, 8> prices{8, 9, 7, 2, 4, 5, 10, 0};
    for (const auto lookback : {0, 2, 8}) {
        WindowExtremum minimum(std::span<const double>(prices), std::less<>{});
        WindowExtremum maximum(std::span<const double>(prices), std::greater<>{});
        linear_windows_v1(quotes, actions, lookback, [&](auto rank, auto window) {
            const auto stamp = actions[rank];
            const auto lower = stamp < INT64_MIN + lookback ? INT64_MIN : stamp - lookback;
            const auto first = std::lower_bound(quotes.begin(), quotes.end(), lower) - quotes.begin();
            const auto last = std::upper_bound(quotes.begin(), quotes.end(), stamp) - quotes.begin();
            require(window.first == static_cast<std::size_t>(first) && window.last == static_cast<std::size_t>(last),
                "linear quote boundary differs");
            if (first == last) return;
            const auto [low, high] = std::minmax_element(prices.begin() + first, prices.begin() + last);
            require(minimum.advance(window) == *low && maximum.advance(window) == *high, "window price extrema differ");
        });
    }
}

void check_products() {
    std::mt19937_64 random(600391);
    std::uint64_t tried = 0, pruned = 0;
    for (int sample = 0; sample < 20'000; ++sample) {
        IncumbentTile tile;
        AmplitudeBounds bounds;
        std::array<double, tile_width> weights{}, scores{};
        std::array<unsigned, tile_width> categories{};
        const std::array scales{0.5, sample % 8 == 0 ? 0.0 : 0.75};
        const auto penalty = sample % 3 == 0 ? 0.25 : 0.0;
        for (std::size_t lane = 0; lane < tile_width; ++lane) {
            const auto kind = random() % 2;
            const auto weight = static_cast<double>(random() % 17) / 16.;
            categories[lane] = kind;
            weights[lane] = weight;
            if (random() % 3 != 0) bounds.add(lane, kind, weight);
            if (sample % 4 != 0 || random() % 8 != 0) {
                scores[lane] = sample % 4 < 2 ? 0.9 : weight * scales[kind];
                tile.insert(lane, scores[lane]);
            }
        }
        for (std::size_t kind = 0; kind < scales.size(); ++kind) {
            const auto positions = bounds.positions[kind];
            const auto upper = bounds.maximum[kind] * scales[kind];
            const auto skip = tile.defeats(positions, upper);
            const auto support = supported_tile_count_v1(positions, bounds.minimum[kind], bounds.maximum[kind],
                scales[kind], penalty);
            int expected = 0;
            for (auto pending = positions; pending != 0; pending &= pending - 1) {
                const auto lane = std::countr_zero(pending);
                require(categories[lane] == kind, "quote amplitude kind differs");
                const auto value = weights[lane] * scales[kind];
                ++tried;
                if (skip) {
                    require((tile.occupied & (std::uint32_t{1} << lane)) && value < scores[lane],
                        "bound pruned a tie or a missing incumbent");
                    ++pruned;
                }
                expected += value > penalty;
            }
            require(support < 0 || support == expected, "bounded support count differs");
        }
    }
    require(pruned > 0 && pruned < tried, "product checks did not exercise both paths");
    IncumbentTile tied;
    tied.insert(31, 0.25);
    require(!tied.defeats(UINT32_C(0x80000000), 0.25), "strict comparison discarded an exact tie");
    require(tied.defeats(UINT32_C(0x80000000), std::nextafter(0.25, 0.0)), "one-ULP loser was not pruned");
    std::array<IncumbentTile, 2> tiles{tied, {}};
    tiles[1].insert(0, 0.5);
    tiles[1].insert(1, 0.5);
    const auto lower = [&](auto tile) { return &tiles.at(tile); };
    require(defeats_window_v1({31, 34}, 0.2, lower), "cross-tile boundary lost a proof");
    require(!defeats_window_v1({31, 35}, 0.2, lower), "cross-tile boundary skipped an empty slot");
    require(!defeats_window_v1({31, 34}, 0.25, lower), "cross-tile boundary skipped a tie");
    tiles[1].insert(0, std::numeric_limits<double>::quiet_NaN());
    require(!defeats_window_v1({31, 34}, 0.2, lower), "nonfinite update failed to invalidate the bound");
    std::cout << tried << " products and support counts, " << pruned << " strictly dominated\n";
}

void check_csr() {
    constexpr std::array<Endpoint, 7> pairs{{{3, 3}, {0, 2}, {-1, -1}, {3, 0}, {0, 1}, {2, 3}, {3, 4}}};
    constexpr std::array weights{0.75, 0.5, 0., 0.75, 0.5, 0.7, 0.25};
    const auto score = [&](auto i) { return weights[i]; };
    const auto endpoints = [&](auto i) { return pairs[i]; };
    const auto csr = component_csr_v1(5, 5, pairs.size(), 0.125, endpoints, score);
    require(csr.whole_dense && csr.components.size() == 1 && csr.components.front().right_count == 5, "dense grouping");
    require(csr.components.front().left == std::vector<std::int32_t>{0, 2, 3}, "canonical row order");
    require(csr.offsets == std::vector<std::int64_t>{0, 2, 2, 3, 6, 6}, "CSR offsets differ");
    constexpr std::array source{4, 1, 5, 3, 0, 6};
    for (std::size_t i = 0; i < source.size(); ++i) {
        const auto edge = csr.edges[i];
        require(edge.source == source[i] && edge.right == pairs[source[i]].right
            && std::bit_cast<std::uint64_t>(edge.score) == std::bit_cast<std::uint64_t>(weights[source[i]]),
            "CSR edge rank or score differs");
    }
    const auto separate = component_csr_v1(520, 520, 520, 0.0,
        [](std::int32_t i) { return Endpoint{i ^ 1, 519 - i}; }, [](auto) { return 0.5; });
    require(!separate.whole_dense && separate.components.size() == 520, "disconnected matches were joined");
    for (int i = 0; i < 520; ++i) {
        require(separate.components[i].left == std::vector<std::int32_t>{i}
            && separate.edges[i].right == 0 && separate.edges[i].source == (i ^ 1), "component local ranks differ");
    }
}

void check_registered_component_shape() {
    // The four-component topology from test_native_bbo_component_csr_preserves_sparse_objective_and_matching.
    constexpr int left_count = 282, right_count = 612;
    std::vector<Endpoint> pairs;
    for (int row = 0; row < left_count; ++row) {
        for (int column = 0; column < right_count; ++column) {
            const bool local = row < 277 && column < 609 && row % 3 == column % 3
                && std::abs(row * 2 - column) < 30;
            if (local || (row >= 277 && column >= 609)) pairs.push_back({row, column});
        }
    }
    std::mt19937_64 random(471);
    std::shuffle(pairs.begin(), pairs.end(), random);
    const auto score = [](std::int32_t rank) { return static_cast<double>(1 + rank % 30) / 32.; };
    const auto csr = component_csr_v1(left_count, right_count, static_cast<std::int32_t>(pairs.size()), 0.0,
        [&](auto i) { return pairs[i]; }, score);
    require(csr.components.size() == 4 && !csr.whole_dense, "registered component topology differs");
    std::array<std::vector<std::int32_t>, 4> columns;
    for (const auto& [row, column] : pairs) columns[row < 277 ? row % 3 : 3].push_back(column);
    for (auto& axis : columns) {
        std::sort(axis.begin(), axis.end());
        axis.erase(std::unique(axis.begin(), axis.end()), axis.end());
    }
    for (std::int32_t row = 0; row < left_count; ++row) {
        const auto& axis = columns[row < 277 ? row % 3 : 3];
        for (auto i = csr.offsets[row]; i < csr.offsets[row + 1]; ++i) {
            const auto edge = csr.edges[i];
            require(pairs[edge.source].left == row && pairs[edge.source].right == axis[edge.right]
                && std::bit_cast<std::uint64_t>(edge.score) == std::bit_cast<std::uint64_t>(score(edge.source)),
                "registered component has a different source, rank or score");
        }
    }
}
}  // namespace

int main() {
    check_windows();
    check_products();
    check_csr();
    check_registered_component_shape();
    std::cout << "BBO quote windows, source ranks and CSR score bits agree\n";
}
