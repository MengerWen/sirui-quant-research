#pragma once

#include "calibration.hpp"
#include "f40_solve.hpp"
#include "opening_assignment.hpp"
#include "opening_f40_matching.hpp"
#include "../kernels/bbo_sweep/bbo_sweep.hpp"
#include "../kernels/f40_assignment/f40_assignment_v1.hpp"
#include "../szse_calibration_cpp/graph_pool.hpp"

#include <numeric>

namespace sse_calibration {
namespace f40_graph {

using namespace sse340;
using Position = f40_assignment::Position;
using algobench::bbo_sweep::root;

constexpr Integer edge_bytes = sizeof(Position) + sizeof(double);
constexpr int workers = f40_assignment::maximum_workers;
constexpr Integer parallel_scan_threshold = 4'000'000;

struct RowMaximum {
    double weight = -std::numeric_limits<double>::infinity();
    double runner_up = weight;
    Position column = -1;

    void observe(Position rank, double value) {
        if (value > weight) {
            runner_up = weight;
            weight = value;
            column = rank;
        } else if (value > runner_up) {
            runner_up = value;
        }
    }
};

struct Component {
    std::vector<Position> rows, columns;
    std::vector<Integer> offsets{0};
    Integer first_edge{};
    bool certified{};
    bool dense() const { return std::max(rows.size(), columns.size()) <= 128; }

    Integer workspace(bool whole_dense) const {
        const auto left = std::ssize(rows), right = std::ssize(columns);
        if (whole_dense || dense()) return sizeof(double) * left * (left + right) + 256 * (left + right);
        // Keep the native bound for the borrowed CSR solver's pricing, reverse
        // and forward fallbacks. Only one component solves at a time.
        return 256 * (left + right) + std::min<Integer>(8 * offsets.back(),
            (1LL << 30) + 1024 * left + 128 * right);
    }
};

// Reuse the shared opening matcher’s axis order, component partition, row
// certificate and solvers. The two tile passes let calibration admit only
// counted CSR edges without buffering the scored candidates.
inline F40CandidateScan match_side(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
        std::span<const std::size_t> rows, std::span<const std::size_t> columns,
        const F40CandidateOptions& options, szse_calibration::GraphPool& pool, OpeningWorkerSlots* slots,
        std::span<double> cost, F40Matching& result, F40GraphStages* stages, StockWorkerSlots* scheduled_slots,
        const std::function<void()>& before_long_assignment = {}) {
    if (rows.empty() || columns.empty()) return {};
    const auto left_count = static_cast<Position>(rows.size());
    const auto nodes = std::ssize(rows) + std::ssize(columns);
    const auto limit = static_cast<Integer>(pool.stock_limit());
    const auto potential = Integer{left_count} * std::ssize(columns);
    const bool summarize = potential >= f40_assignment::priced_threshold;
    const auto tile_bytes = 32 * std::min<Integer>(potential, 16'384);
    const auto scratch = tile_bytes + 4 * nodes;
    // Seven row and four column vectors grow geometrically. Include one
    // old allocation during growth and the block/worker descriptors.
    const auto scan_axes = 120 * std::ssize(rows) + 72 * std::ssize(columns) + (16 << 10);
    const auto row_state = (Integer{8} + (summarize ? sizeof(RowMaximum) : 0)) * left_count;
    const auto count_bytes = scan_axes + static_cast<Integer>(row_state);
    if (count_bytes + scratch > limit) throw OpeningBudgetExceeded();
    const auto scan_limit = slots && potential >= parallel_scan_threshold
        ? static_cast<int>(std::min<Integer>(workers, (limit - count_bytes) / scratch)) : 1;
    Integer admission = count_bytes + scratch;
    bool retry = false;
    bool wait_for_giant = false;
    std::unique_lock<std::mutex> giant_graph;
    for (;;) {
        if (wait_for_giant) {
            giant_graph = scheduled_slots->lock_giant_graph();
            wait_for_giant = false;
        }
        auto lease = pool.acquire(admission, slots);
        auto granted = admission;
        // 借工位发生在共享扫描器完成轴准备之后。先保留有界的图内存，
        // 再按实际启动的工位归还余量，避免准备前的一次探测锁死并发度。
        auto scan_workers = scan_limit;
        while (scan_workers > 1 && !lease.try_grow(count_bytes + scan_workers * scratch))
            scan_workers /= 2;
        granted = std::max(granted, count_bytes + scan_workers * scratch);
        if (stages) stages->scan_peak = std::max(stages->scan_peak, static_cast<std::uint64_t>(granted));
        const auto admit = [&](Integer bytes) {
            if (bytes > limit) throw OpeningBudgetExceeded();
            if (!lease.try_grow(bytes)) {
                // Unwind before waiting so several graphs cannot hold partial
                // leases while trying to admit the next phase.
                admission = std::max(admission, bytes);
                retry = true;
                return false;
            }
            lease.shrink(bytes);
            granted = bytes;
            return true;
        };
        std::vector<Integer> degrees(rows.size());
        std::vector<RowMaximum> maxima(summarize ? rows.size() : 0);
        std::vector<Position> parent;
        const auto scan = [&] {
            std::vector<std::vector<Position>> trees;
            auto scan_options = options;
            if (!cost.empty()) scan_options.penalty = 0;
            const auto counted = visit_f40_scored_tiles(stock, episodes, rows, columns, scan_options, slots,
                scan_workers, [&](int count, std::size_t) {
                    if (!retry && count < scan_workers) {
                        granted = count_bytes + count * scratch;
                        lease.shrink(granted);
                    }
                    trees.resize(count);
                },
                [&](int worker, std::size_t, const F40ScoredTile& tile) {
                    auto& tree = trees[worker];
                    if (tree.empty()) {
                        tree.resize(nodes);
                        std::iota(tree.begin(), tree.end(), 0);
                    }
                    Position active = -1;
                    Position head = -1;
                    Integer count = 0;
                    const auto connect = [&](Integer left, Integer right, double weight) {
                        if (left != active) {
                            if (count) degrees[active] += count;
                            active = static_cast<Position>(left);
                            head = root(tree, active);
                            count = 0;
                        }
                        ++count;
                        const auto node = left_count + static_cast<Position>(right);
                        if (tree[node] != head) {
                            const auto other = root(tree, node);
                            tree[std::max(head, other)] = std::min(head, other);
                            head = std::min(head, other);
                        }
                        if (summarize) maxima[left].observe(static_cast<Position>(right), weight);
                    };
                    Integer positive = 0;
                    if (cost.empty()) positive = tile.visit_positive(options.penalty, connect);
                    else {
                        auto row = tile.rows.front();
                        auto maximum = cost[rows[row]];
                        for (std::size_t i = 0; i < tile.weights.size(); ++i) {
                            const auto next = tile.rows[i];
                            if (next != row) {
                                cost[rows[row]] = maximum;
                                row = next;
                                maximum = cost[rows[row]];
                            }
                            const auto weight = tile.weights[i];
                            maximum = std::max(maximum, weight);
                            if (weight > options.penalty) {
                                connect(row, tile.columns[i], weight);
                                ++positive;
                            }
                        }
                        cost[rows[row]] = maximum;
                    }
                    if (count) degrees[active] += count;
                    return positive;
                }, parallel_scan_threshold);
            if (!counted.positive) return counted;
            parent = std::move(trees.front());
            if (parent.empty()) {
                parent.resize(nodes);
                std::iota(parent.begin(), parent.end(), 0);
            }
            for (const auto& tree : std::span(trees).subspan(1)) {
                for (Position node = 0; node < std::ssize(tree); ++node) {
                    if (tree[node] == node) continue;
                    const auto a = root(parent, node), b = root(parent, tree[node]);
                    parent[std::max(a, b)] = std::min(a, b);
                }
            }
            return counted;
        }();
        if (!scan.positive) return scan;

        const auto active_rows = std::ranges::count_if(degrees, [](Integer n) { return n != 0; });
        Integer active_columns = 0;
        for (Position i = left_count; i < nodes; ++i) active_columns += parent[i] != i;
        const bool whole_dense = std::max<Integer>(active_rows, active_columns) <= 256;
        Integer component_count = whole_dense;
        if (!whole_dense)
            for (Position row = 0; row < left_count; ++row)
                component_count += degrees[row] && parent[row] == row;
        // Keep count metadata and bounded dynamic growth of each component's
        // row, column and offsets arrays, including allocation overhead.
        const auto layout_bytes = static_cast<Integer>(row_state) + 8 * nodes + 8 * left_count
            + (static_cast<Integer>(sizeof(Component)) + 128) * component_count
            + 36 * active_rows + 12 * active_columns;
        if ((!retry || layout_bytes > granted) && !admit(layout_bytes)) continue;
        std::vector<Position> component_rank(rows.size(), -1), column_rank(columns.size(), -1);
        std::vector<Component> components;
        components.reserve(component_count);
        for (Position row = 0; row < left_count; ++row) {
            if (!degrees[row]) continue;
            auto& rank = component_rank[whole_dense ? 0 : root(parent, row)];
            if (rank < 0) {
                rank = static_cast<Position>(components.size());
                components.emplace_back();
            }
            auto& component = components[rank];
            component.rows.push_back(row);
            component.offsets.push_back(component.offsets.back() + degrees[row]);
        }
        for (Position node = left_count; node < nodes; ++node) {
            if (parent[node] == node) continue;
            auto& axis = components[component_rank[whole_dense ? 0 : root(parent, node)]].columns;
            const auto column = node - left_count;
            column_rank[column] = static_cast<Position>(axis.size());
            axis.push_back(column);
        }
        Integer maximum_edges = 0;
        for (const auto& component : components) maximum_edges = std::max(maximum_edges, component.offsets.back());
        if (summarize && !whole_dense && maximum_edges >= f40_assignment::priced_threshold) {
            std::vector<bool> used(columns.size());
            for (auto& component : components) {
                if (component.dense()) continue;
                component.certified = std::ranges::all_of(component.rows, [&](Position row) {
                    const auto [weight, runner_up, column] = maxima[row];
                    if (column < 0 || used[column] || !(weight - options.penalty >
                            std::max(runner_up - options.penalty, std::numeric_limits<double>::denorm_min())))
                        return false;
                    used[column] = true;
                    return true;
                });
            }
        }

        std::vector<Integer> row_begin(rows.size(), -1);
        Integer edge_count = 0, workspace = 0;
        bool needs_giant_slot = false;
        Integer compact_bytes = (sizeof(Component) + 3 * 32) * components.capacity();
        for (auto& component : components) {
            compact_bytes += sizeof(Position) * (component.rows.capacity() + component.columns.capacity())
                + sizeof(Integer) * component.offsets.capacity();
            if (component.certified) continue;
            needs_giant_slot |= component.offsets.back() >= giant_component_edges;
            component.first_edge = edge_count;
            for (std::size_t i = 0; i < component.rows.size(); ++i)
                row_begin[component.rows[i]] = edge_count + component.offsets[i];
            edge_count += component.offsets.back();
            workspace = std::max(workspace, component.workspace(whole_dense));
        }
        if (edge_count > limit / edge_bytes) throw OpeningBudgetExceeded();
        const auto csr_bytes = edge_bytes * edge_count;
        const auto output_bytes = 3 * sizeof(F40Match) * rows.size();
        const auto solve_bytes = static_cast<Integer>(compact_bytes + output_bytes) + csr_bytes + workspace;
        const auto partial = edge_count != scan.positive;
        const auto fill_fixed = static_cast<Integer>(compact_bytes + output_bytes) + csr_bytes + scan_axes
            + (partial ? 48 : 24) * left_count + 4 * std::ssize(columns);
        // The fill can borrow no more workers than the exact graph leaves room for.
        if (edge_count && fill_fixed + tile_bytes > limit) throw OpeningBudgetExceeded();
        const auto fill_workers = edge_count && scan.eligible >= parallel_scan_threshold
            ? std::min<Integer>(scan_limit, (limit - fill_fixed) / tile_bytes) : 1;
        const auto required = edge_count ? std::max(fill_fixed + fill_workers * tile_bytes, solve_bytes) : solve_bytes;
        if (needs_giant_slot && scheduled_slots && !giant_graph.owns_lock()) {
            giant_graph = scheduled_slots->try_lock_giant_graph();
            if (!giant_graph.owns_lock()) {
                // 先归还计数和布局额度，再等另一巨图释放 CSR。
                wait_for_giant = true;
                continue;
            }
        }
        if (required > granted && !admit(required)) continue;
        if (stages) stages->fill_peak = std::max(stages->fill_peak, static_cast<std::uint64_t>(granted));

        // Keep certificate output in the shared matcher's order.
        for (const auto& component : components)
            if (component.certified)
                for (auto row : component.rows)
                    result.selected.push_back({rows[row], columns[maxima[row].column], maxima[row].weight});
        decltype(maxima){}.swap(maxima);
        decltype(parent){}.swap(parent);
        decltype(component_rank){}.swap(component_rank);
        lease.shrink(required);
        granted = required;

        auto graph_columns = std::make_unique_for_overwrite<Position[]>(edge_count);
        auto graph_weights = std::make_unique_for_overwrite<double[]>(edge_count);
        if (edge_count) {
            std::vector<std::size_t> remaining_rows;
            std::vector<Position> row_ranks;
            auto fill_rows = rows;
            if (partial) {
                for (Position row = 0; row < left_count; ++row) {
                    if (row_begin[row] < 0) continue;
                    row_ranks.push_back(row);
                    remaining_rows.push_back(rows[row]);
                }
                fill_rows = remaining_rows;
            }
            std::vector<Integer> row_written(rows.size());
            const auto prepare = [&](int count, std::size_t) {
                granted = std::max(solve_bytes, fill_fixed + count * tile_bytes);
                lease.shrink(granted);
            };
            const auto write_tile = [&](int, std::size_t, const F40ScoredTile& tile) {
                Integer row = -1, local = 0, begin = 0, count = 0;
                const auto positive = tile.visit_positive(options.penalty, [&](Integer fill_row, Integer right, double weight) {
                    const auto left = row_ranks.empty() ? fill_row : row_ranks[fill_row];
                    if (row != left) {
                        if (row >= 0) row_written[row] = local;
                        row = left;
                        local = row_written[left];
                        begin = row_begin[left];
                        count = degrees[left];
                    }
                    if (local >= count) throw std::logic_error("F40 fill exceeded its counted row");
                    const auto edge = begin + local++;
                    graph_columns[edge] = column_rank[right];
                    graph_weights[edge] = weight;
                });
                if (row >= 0) row_written[row] = local;
                return positive;
            };
            const auto fill = [&](OpeningWorkerSlots* scan_slots, int limit) {
                return visit_f40_scored_tiles(stock, episodes, fill_rows, columns, options, scan_slots,
                    limit, prepare, write_tile, parallel_scan_threshold);
            };
            const auto filled = [&] {
                if (needs_giant_slot && scheduled_slots && scheduled_slots->can_reserve_f40_workers()
                        && fill_workers > 1) {
                    // CSR 已经准入，专用子池把预留工位交给共享扫描器。
                    const StockWorkerSlots::F40Lease borrowed(*scheduled_slots, static_cast<int>(fill_workers - 1));
                    OpeningWorkerSlots scan_slots(borrowed.count() - 1);
                    return fill(&scan_slots, borrowed.count());
                }
                return fill(slots, static_cast<int>(fill_workers));
            }();
            if (filled.positive != edge_count || (row_ranks.empty() ? row_written != degrees
                    : std::ranges::any_of(row_ranks, [&](Position i) { return row_written[i] != degrees[i]; })))
                throw std::logic_error("F40 count and fill passes differ");
        }
        decltype(degrees){}.swap(degrees);
        decltype(column_rank){}.swap(column_rank);
        decltype(row_begin){}.swap(row_begin);
        lease.shrink(solve_bytes);
        if (stages) {
            stages->solve_peak = std::max(stages->solve_peak, static_cast<std::uint64_t>(solve_bytes));
            stages->returned_at_csr += granted - solve_bytes;
        }

        for (const auto& component : components) {
            if (component.certified) continue;
            const auto edges = component.offsets.back();
            const f40_assignment::CsrView view{component.offsets,
                {graph_columns.get() + component.first_edge, static_cast<std::size_t>(edges)},
                {graph_weights.get() + component.first_edge, static_cast<std::size_t>(edges)}};
            const auto real_columns = std::ssize(component.columns);
            std::vector<Integer> selected(component.rows.size(), -1);
            if (whole_dense || component.dense()) {
                solve_opening_dense(selected, real_columns, [&](auto row, auto values) {
                    for (auto edge = view.offsets[row]; edge < view.offsets[row + 1]; ++edge)
                        values[view.columns[edge]] = view.weights[edge] - options.penalty;
                }, "opening dense assignment failed", "opening dense assignment row order differs");
            } else {
                if (before_long_assignment && edges >= f40_assignment::priced_threshold)
                    before_long_assignment();
                solve_sparse_component(view, real_columns, options.penalty, selected, slots,
                    result.maximum_assignment_workers, scheduled_slots);
            }
            for (std::size_t row = 0; row < selected.size(); ++row) {
                const auto column = selected[row];
                if (column < 0) throw std::logic_error("F40 assignment omitted a row");
                if (column >= real_columns) continue;
                const auto end = view.columns.begin() + view.offsets[row + 1];
                const auto edge = std::lower_bound(view.columns.begin() + view.offsets[row], end, column);
                if (edge == end || *edge != column) throw std::logic_error("F40 assignment returned an absent edge");
                result.selected.push_back({rows[component.rows[row]], columns[component.columns[column]],
                    view.weights[edge - view.columns.begin()]});
            }
        }
        result.components += components.size();
        result.maximum_component_edges = std::max(result.maximum_component_edges, maximum_edges);
        if (stages) stages->returned_at_solve += solve_bytes;
        return scan;
    }
}

}  // namespace f40_graph
}  // namespace sse_calibration
