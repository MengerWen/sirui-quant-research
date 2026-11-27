#include "opening_f40_matching.hpp"

#include "opening_assignment.hpp"
#include "opening_f40_gate.hpp"
#include "../../native/opening_cpp/opening_math.hpp"
#include "../../native/kernels/bbo_sweep/bbo_sweep.hpp"
#include "../../native/kernels/f40_assignment/f40_assignment_v1.hpp"

#include <future>
#include <optional>
#include <tuple>

namespace sse340 {
namespace {

using Position = f40_assignment::Position;
using algobench::bbo_sweep::root;
using f40_detail::F40GateIndex;

std::size_t side_index(Side side) { return side == Side::buy ? 0 : 1; }

constexpr Integer f40_tile_bytes = 32 * 16'384;
constexpr Integer f40_node_bytes = 256;
constexpr Integer f40_edge_bytes = sizeof(Position) + sizeof(double);

bool f40_replacement(const auto& order, const F40CandidateOptions& options) {
    return (options.public_price || order.order->has_add()) && order.life->count_eligible
        && order.life->price > 0 && order.life->quantity > 0;
}

Integer f40_axis_bytes(Integer episodes, Integer orders) {
    return 16 * (episodes + orders);
}

Integer f40_selection_bytes(Integer episodes) {
    return 4 * sizeof(F40Match) * episodes;
}

Integer f40_sparse_workspace(Integer edges, Integer rows, Integer columns) {
    // 求解器借用 CSR。定价索引、候选提议与唯一性证书各有独立上限。
    return std::min(8 * edges, (Integer{1} << 30) + 1024 * rows + 128 * columns);
}

Integer f40_dense_workspace(Integer rows, Integer columns) {
    // LSAP 在最大化模式下另建一份目标矩阵。
    return 2 * sizeof(double) * rows * (rows + columns);
}

struct F40Submission {
    Integer time;
    double sequence, price;
};

template<class Iterator, class Predicate>
Iterator f40_prefix_end(Iterator first, Iterator last, const Predicate& accepts) {
    if (first == last || accepts(last[-1])) return last;
    const auto probe = first + std::min<std::ptrdiff_t>(last - first, 4);
    const auto end = std::find_if_not(first, probe, accepts);
    return end == probe ? std::partition_point(end, last, accepts) : end;
}

using F40PrepareFill = std::function<bool(Integer, Integer)>;

struct F40Side {
    F40CandidateScan scan;
    std::vector<F40Match> selected, candidates;
    Integer components{}, max_edges{};
    int assignment_workers = 1;
    int peak_workers = 1;
};

struct F40Dsu {
    std::vector<Position> parent;
    Position row_root = -1;

    void reset(std::size_t nodes) {
        parent.resize(nodes);
        std::iota(parent.begin(), parent.end(), 0);
    }

    void start_row(Position left) { row_root = root(parent, left); }

    void connect(Position right) {
        if (parent[right] == row_root) return;
        const auto other = root(parent, right);
        const auto merged = std::min(row_root, other);
        parent[std::max(row_root, other)] = merged;
        row_root = merged;
    }
};

struct F40RowMaximum {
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

F40Side match_side(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    std::span<const std::size_t> rows, std::span<const std::size_t> columns, const F40CandidateOptions& options,
    OpeningGraphBudget& budget, OpeningWorkerSlots* idle_slots, OpeningGraphBudget::Reservation* audit,
    std::uint64_t* timings, int scan_limit, std::span<double> cost_maxima,
    const std::function<bool(Integer)>& start_concurrent_scan, bool reserved_assignment_worker,
    const F40PrepareFill& before_fill, const OpeningGraphResize& shrink_to_solver, const bool* companion) {
    OpeningMatchClock clock(timings != nullptr);
    if (rows.size() + columns.size() > static_cast<std::size_t>(INT32_MAX))
        throw std::length_error("F40 graph exceeds native node ranks");
    OpeningGraphBudget::Reservation retained(budget);
    if (!rows.empty() && !columns.empty())
        retained.grow(f40_node_bytes * (std::ssize(rows) + std::ssize(columns)) + f40_tile_bytes);
    F40Side result;
    const auto record_workers = [&](int workers) {
        if (timings) result.peak_workers = std::max(result.peak_workers, workers + (companion && *companion));
    };
    const auto left_count = static_cast<Position>(rows.size());
    const auto node_count = rows.size() + columns.size();
    std::vector<Integer> degrees(rows.size());
    // A priced-size side can sometimes be solved before allocating the CSR.
    const bool summarize = !audit &&
        Integer{left_count} * static_cast<Integer>(columns.size()) >= f40_assignment::priced_threshold;
    std::vector<F40RowMaximum> maxima(summarize ? rows.size() : 0);
    std::vector<Position> parent;
    {
        OpeningGraphBudget::Reservation scan_workspace(budget);
        std::vector<F40Dsu> dsus;
        auto scan_options = options;
        if (!cost_maxima.empty()) scan_options.penalty = 0;
        result.scan = visit_f40_scored_tiles(stock, episodes, rows, columns, scan_options, idle_slots, scan_limit,
            [&](int workers, std::size_t) {
                record_workers(workers);
                scan_workspace.grow((workers - 1) * (f40_tile_bytes + static_cast<Integer>(sizeof(Position) * node_count)));
                dsus.resize(workers);
            },
            [&](int worker, std::size_t, const F40ScoredTile& tile) {
                auto& dsu = dsus[worker];
                if (dsu.parent.empty()) dsu.reset(node_count);
                Integer row = -1, count = 0;
                const auto connect = [&](Integer left, Integer right, double weight) {
                    if (row != left) {
                        if (count) degrees[row] += count;
                        row = left;
                        count = 0;
                        dsu.start_row(static_cast<Position>(row));
                    }
                    ++count;
                    dsu.connect(left_count + static_cast<Position>(right));
                    if (summarize) maxima[left].observe(static_cast<Position>(right), weight);
                };
                Integer positive = 0;
                if (cost_maxima.empty()) positive = tile.visit_positive(options.penalty, connect);
                else {
                    auto current_row = tile.rows.front();
                    double maximum = cost_maxima[rows[current_row]];
                    for (std::size_t i = 0; i < tile.weights.size(); ++i) {
                        const auto left = tile.rows[i];
                        if (left != current_row) {
                            cost_maxima[rows[current_row]] = maximum;
                            current_row = left;
                            maximum = cost_maxima[rows[current_row]];
                        }
                        const auto weight = tile.weights[i];
                        maximum = std::max(maximum, weight);
                        if (weight > options.penalty) {
                            connect(left, tile.columns[i], weight);
                            ++positive;
                        }
                    }
                    cost_maxima[rows[current_row]] = maximum;
                }
                if (count) degrees[row] += count;
                return positive;
            });
        if (timings) timings[0] = clock.step();
        if (!result.scan.positive) return result;

        parent = std::move(dsus.front().parent);
        if (parent.empty()) {
            parent.resize(node_count);
            std::iota(parent.begin(), parent.end(), 0);
        }
        for (const auto& dsu : std::span(dsus).subspan(1)) {
            for (Position node = 0; node < std::ssize(dsu.parent); ++node) {
                const auto previous = dsu.parent[node];
                if (previous == node) continue;
                const auto a = root(parent, node), b = root(parent, previous);
                parent[std::max(a, b)] = std::min(a, b);
            }
        }
    }

    const auto active_rows = std::count_if(degrees.begin(), degrees.end(), [](Integer count) { return count != 0; });
    Integer active_columns = 0;
    for (Position node = left_count; node < std::ssize(parent); ++node)
        active_columns += parent[node] != node;
    const bool whole_dense = std::max<Integer>(active_rows, active_columns) <= 256;
    struct Component {
        std::vector<Position> rows, columns;
        std::vector<Integer> offsets{0};
        Integer first_edge{};
        bool certified{};
        bool dense() const { return std::max(rows.size(), columns.size()) <= 128; }
    };
    std::vector<Position> component_rank(rows.size(), -1), column_rank(columns.size(), -1);
    std::vector<Component> components;
    for (Position row = 0; row < left_count; ++row) {
        const auto count = degrees[row];
        if (!count) continue;
        auto& rank = component_rank[whole_dense ? 0 : root(parent, row)];
        if (rank < 0) {
            rank = static_cast<Position>(components.size());
            components.emplace_back();
        }
        auto& component = components[rank];
        component.rows.push_back(row);
        component.offsets.push_back(component.offsets.back() + count);
    }
    for (Position column = 0; column < static_cast<Position>(columns.size()); ++column) {
        const auto node = left_count + column;
        if (parent[node] == node) continue;
        const auto rank = component_rank[whole_dense ? 0 : root(parent, node)];
        auto& axis = components[rank].columns;
        column_rank[column] = static_cast<Position>(axis.size());
        axis.push_back(column);
    }

    result.components = static_cast<Integer>(components.size());
    for (const auto& component : components)
        result.max_edges = std::max(result.max_edges, component.offsets.back());

    Integer edge_count = result.scan.positive;
    if (summarize && !whole_dense && result.max_edges >= f40_assignment::priced_threshold) {
        // Same rounded-objective certificate as Csr::select_unique_row_maxima.
        // Distinct winners that strictly beat every alternative and each row's
        // private dummy form the unique optimum in the existing axis order.
        std::vector<bool> used(columns.size());
        for (auto& component : components) {
            if (component.dense()) continue;
            component.certified = std::all_of(component.rows.begin(), component.rows.end(), [&](Position row) {
                const auto [weight, runner_up, column] = maxima[row];
                if (column < 0 || used[column] ||
                        !(weight - options.penalty >
                            std::max(runner_up - options.penalty, std::numeric_limits<double>::denorm_min())))
                    return false;
                used[column] = true;
                return true;
            });
            if (!component.certified) continue;
            for (auto row : component.rows) {
                const auto& maximum = maxima[row];
                result.selected.push_back({rows[row], columns[maximum.column], maximum.weight});
            }
            edge_count -= component.offsets.back();
        }
        if (!edge_count) {
            if (timings) timings[1] = clock.step();
            return result;
        }
    }

    std::vector<std::size_t> remaining_rows;
    std::vector<Position> row_ranks;
    auto fill_rows = rows;
    if (edge_count != result.scan.positive) {
        for (const auto& component : components)
            if (component.certified)
                for (auto row : component.rows) degrees[row] = 0;
        for (Position row = 0; row < std::ssize(rows); ++row) {
            if (!degrees[row]) continue;
            row_ranks.push_back(row);
            remaining_rows.push_back(rows[row]);
        }
        fill_rows = remaining_rows;
    }
    const auto sparse_workspace = [](const Component& component) {
        return f40_sparse_workspace(component.offsets.back(), std::ssize(component.rows), std::ssize(component.columns));
    };
    Integer largest_workspace = 0, largest_retained_component = 0;
    if (before_fill || shrink_to_solver || start_concurrent_scan) {
        for (const auto& component : components) {
            if (component.certified) continue;
            largest_retained_component = std::max(largest_retained_component, component.offsets.back());
            const auto workspace = whole_dense || component.dense()
                ? f40_dense_workspace(std::ssize(component.rows), std::ssize(component.columns))
                : sparse_workspace(component);
            largest_workspace = std::max(largest_workspace, workspace);
        }
    }
    if (edge_count > budget.capacity() / f40_edge_bytes) throw OpeningBudgetExceeded();
    const auto csr_bytes = edge_count * f40_edge_bytes;
    bool overlap_started = false;
    if (before_fill) {
        const auto fill_workspace = std::ssize(fill_rows) * std::ssize(columns) >= f40_assignment::reverse_threshold
            ? (scan_limit - 1) * f40_tile_bytes : 0;
        const auto extra = std::max(largest_workspace, fill_workspace);
        if (extra > budget.capacity() - csr_bytes) throw OpeningBudgetExceeded();
        overlap_started = before_fill(csr_bytes + extra, largest_retained_component);
    }
    retained.grow(csr_bytes);
    // Both side vectors can coexist with the combined canonical audit vector.
    if (audit) {
        constexpr Integer audit_bytes = 3 * sizeof(F40Match);
        if (edge_count > budget.capacity() / audit_bytes) throw OpeningBudgetExceeded();
        audit->grow(edge_count * audit_bytes);
        result.candidates.resize(edge_count);
    }

    std::vector<Integer> row_begin(rows.size()), row_written(rows.size());
    Integer first_edge = 0;
    for (auto& component : components) {
        if (component.certified) continue;
        component.first_edge = first_edge;
        for (std::size_t i = 0; i < component.rows.size(); ++i)
            row_begin[component.rows[i]] = first_edge + component.offsets[i];
        first_edge += component.offsets.back();
    }
    if (first_edge != edge_count) throw std::logic_error("F40 component and positive counts differ");

    std::vector<Integer> audit_begin;
    if (audit) {
        audit_begin.resize(degrees.size());
        std::exclusive_scan(degrees.begin(), degrees.end(), audit_begin.begin(), Integer{0});
    }
    auto graph_columns = std::make_unique_for_overwrite<Position[]>(edge_count);
    auto graph_weights = std::make_unique_for_overwrite<double[]>(edge_count);
    const auto fill = [&]<bool Capture>() {
        OpeningGraphBudget::Reservation fill_workspace(budget);
        return visit_f40_scored_tiles(stock, episodes, fill_rows, columns, options, idle_slots, scan_limit,
            [&](int workers, std::size_t) {
                result.assignment_workers = workers;
                record_workers(workers);
                fill_workspace.grow((workers - 1) * f40_tile_bytes);
            },
            [&](int, std::size_t, const F40ScoredTile& tile) {
                Integer row = -1, local = 0, begin = 0, count = 0;
                const auto positive = tile.visit_positive(options.penalty, [&](Integer fill_row, Integer right, double weight) {
                    const Integer left = row_ranks.empty() ? fill_row : row_ranks[fill_row];
                    if (row != left) {
                        if (row >= 0) row_written[row] = local;
                        row = left;
                        local = row_written[row];
                        begin = row_begin[row];
                        count = degrees[row];
                    }
                    if (local >= count) throw std::logic_error("F40 fill exceeded its counted row");
                    const auto edge = begin + local;
                    graph_columns[edge] = column_rank[right];
                    graph_weights[edge] = weight;
                    if constexpr (Capture)
                        result.candidates[audit_begin[left] + local] = {rows[left], columns[right], weight};
                    ++local;
                });
                if (row >= 0) row_written[row] = local;
                return positive;
            }, f40_assignment::reverse_threshold);
    };
    const auto filled = audit ? fill.operator()<true>() : fill.operator()<false>();
    if ((row_ranks.empty() && filled.eligible != result.scan.eligible) || filled.positive != edge_count || row_written != degrees)
        throw std::logic_error("F40 count and fill passes differ");
    // 构图结束后只留下分量描述和 CSR。扫描缓冲在并发准入前释放。
    decltype(degrees){}.swap(degrees);
    decltype(maxima){}.swap(maxima);
    decltype(parent){}.swap(parent);
    decltype(component_rank){}.swap(component_rank);
    decltype(column_rank){}.swap(column_rank);
    decltype(remaining_rows){}.swap(remaining_rows);
    decltype(row_ranks){}.swap(row_ranks);
    decltype(row_begin){}.swap(row_begin);
    decltype(row_written){}.swap(row_written);
    decltype(audit_begin){}.swap(audit_begin);

    if (timings) timings[1] = clock.step();
    // Preserve the existing lease until F42 has had its solver-entry admission attempt.
    const bool try_at_solve = !overlap_started && start_concurrent_scan
        && largest_retained_component >= f40_assignment::reverse_threshold;
    if (shrink_to_solver && !try_at_solve) shrink_to_solver(largest_workspace);
    bool tried_overlap = overlap_started;
    for (const auto& component : components) {
        if (component.certified) continue;
        const auto edges = component.offsets.back();
        const f40_assignment::CsrView view{component.offsets,
            {graph_columns.get() + component.first_edge, static_cast<std::size_t>(edges)},
            {graph_weights.get() + component.first_edge, static_cast<std::size_t>(edges)}};
        const auto real_columns = static_cast<Integer>(component.columns.size());
        std::vector<Integer> selected(component.rows.size(), -1);
        if (whole_dense || component.dense()) {
            const OpeningGraphBudget::Reservation workspace(budget,
                f40_dense_workspace(std::ssize(selected), real_columns));
            solve_opening_dense(selected, real_columns, [&](auto row, auto costs) {
                for (auto edge = view.offsets[row]; edge < view.offsets[row + 1]; ++edge)
                    costs[view.columns[edge]] = view.weights[edge] - options.penalty;
            }, "opening dense assignment failed", "opening dense assignment row order differs");
        } else {
            const bool priced_support = edges >= f40_assignment::parallel_priced_threshold && scan_limit > 1;
            // 正式调度为重股预留第二个求解工位，普通股满载时也能启用定价。
            const int reserved = priced_support && reserved_assignment_worker;
            OpeningWorkerLease workers(idle_slots, priced_support && !reserved ? 1 : 0);
            const auto borrow = [&](int limit) {
                while (workers.count() + reserved < limit && workers.try_borrow()) {}
            };
            if (!tried_overlap && start_concurrent_scan && edges >= f40_assignment::reverse_threshold) {
                tried_overlap = true;
                start_concurrent_scan(largest_workspace);
                if (shrink_to_solver) shrink_to_solver(largest_workspace);
            }
            // F42 先领取自己的有限工位。轻侧一结束，重侧可领取剩余的全部工位。
            if (priced_support) borrow(scan_limit + (companion && !*companion));
            const OpeningGraphBudget::Reservation workspace(budget, sparse_workspace(component));
            const auto count = workers.count() + reserved;
            result.assignment_workers = std::max(result.assignment_workers, count);
            record_workers(count);
            f40_assignment::solve_v1(view, real_columns, options.penalty, selected, count);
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
        if (timings) timings[2] += clock.step();
    }
    return result;
}

}  // namespace

F40GraphPlan opening_f40_graph_plan(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Integer maximum) {
    const auto nrows = std::ssize(episodes), ncols = std::ssize(stock.orders);
    F40GraphPlan plan{maximum};
    if (maximum <= 0 || nrows > INT32_MAX || ncols > INT32_MAX) return plan;
    const auto fixed = f40_axis_bytes(nrows, ncols) + f40_selection_bytes(nrows);
    if (fixed >= maximum) return plan;

    std::array<Integer, 2> rows{}, columns{}, scan_count{}, edges{};
    std::array<bool, 2> saturated{};
    // 普通股的笛卡尔上界足够小，免建索引，也免额外排序。
    if (nrows <= 256 && ncols <= 256) {
        for (const auto& episode : episodes) ++rows[side_index(stock.orders.at(episode.order_slot).side)];
        for (const auto& order : stock.orders)
            if (f40_replacement(order, options)) ++columns[side_index(order.side)];
        for (std::size_t side = 0; side < 2; ++side)
            edges[side] = scan_count[side] = rows[side] * columns[side];
    } else {
        std::array<std::vector<F40Submission>, 2> axes;
        if (!episodes.empty()) {
            for (const auto& order : stock.orders)
                if (f40_replacement(order, options))
                    axes[side_index(order.side)].push_back({order.life->submit_ts,
                        static_cast<double>(order.life->submit_seq), static_cast<double>(order.life->price)});
        }
        const auto earlier = [](const auto& a, const auto& b) {
            return std::tie(a.time, a.sequence) < std::tie(b.time, b.sequence);
        };
        std::array<bool, 2> ordered{};
        for (std::size_t side = 0; side < 2; ++side) {
            auto& axis = axes[side];
            if (!std::ranges::is_sorted(axis, earlier)) std::ranges::sort(axis, earlier);
            ordered[side] = std::ranges::is_sorted(axis, {}, &F40Submission::sequence);
            columns[side] = std::ssize(axis);
        }
        const auto event_limit = static_cast<double>(options.maximum_event_gap);
        const auto cutoff = options.penalty > 0.0 ? 3.0 * (1.0 - std::log(options.penalty)) : INFINITY;
        const Integer edge_limit = (maximum - fixed) / f40_edge_bytes;
        std::array<std::optional<F40GateIndex>, 2> indexes;
        using Iterator = std::vector<F40Submission>::const_iterator;
        const auto time_bound = [](Iterator first, Iterator last, Integer time, Iterator hint) {
            if (hint != first && hint[-1].time > time) last = hint;
            else if (hint != last && hint->time <= time) first = hint + 1;
            else return hint;
            return f40_prefix_end(first, last, [time](const auto& value) { return value.time <= time; });
        };
        std::array<Iterator, 2> starts{axes[0].begin(), axes[1].begin()};
        for (const auto& episode : episodes) {
            const auto side = side_index(stock.orders.at(episode.order_slot).side);
            const auto& axis = axes[side];
            ++rows[side];
            if (axis.empty()) continue;
            auto first = time_bound(axis.begin(), axis.end(), episode.end_time, starts[side]);
            starts[side] = first;
            auto last = f40_prefix_end(first, axis.end(), [&](const auto& value) {
                return value.time <= episode.end_time + options.wall_ns;
            });
            const auto sequence = static_cast<double>(episode.end_sequence);
            if (ordered[side]) {
                first = f40_prefix_end(first, last, [&](const auto& value) { return value.sequence <= sequence; });
                last = f40_prefix_end(first, last, [&](const auto& value) {
                    return value.sequence - sequence <= event_limit;
                });
            }
            scan_count[side] += last - first;
            if (saturated[side]) continue;
            if (std::isfinite(cutoff)) {
                last = f40_prefix_end(first, last, [&](const auto& value) {
                    const auto wall = static_cast<double>(value.time - episode.end_time) / 1e9;
                    const auto gap = ordered[side] ? value.sequence - sequence : 0.0;
                    return 0.5 * (wall / options.wall_scale) + 0.5 * (gap / options.event_scale) <= cutoff;
                });
            }
            Integer bound = last - first;
            if (bound >= static_cast<Integer>(F40GateIndex::block_size) && nrows * columns[side] >= 4'000'000) {
                if (!indexes[side]) indexes[side].emplace(axis.size(), [&](auto i) {
                    return std::pair(axis[i].sequence, axis[i].price);
                });
                bound = indexes[side]->upper_count(first - axis.begin(), last - axis.begin(),
                    sequence, static_cast<double>(episode.price), options);
            }
            if (bound > edge_limit - edges[side]) saturated[side] = true;
            else edges[side] += bound;
        }
    }

    const auto capped_sum = [maximum](Integer a, Integer b) { return a >= maximum || b > maximum - a ? maximum : a + b; };
    std::array<Integer, 2> scan{}, peak{};
    for (std::size_t side = 0; side < 2; ++side) {
        if (!rows[side] || !columns[side]) continue;
        if (saturated[side]) {
            peak[side] = plan.serial_side_bytes[side] = maximum;
            continue;
        }
        const auto nodes = rows[side] + columns[side];
        const auto base = f40_node_bytes * nodes + f40_tile_bytes;
        const auto dense = f40_dense_workspace(std::min({rows[side], edges[side], Integer{256}}),
            std::min({columns[side], edges[side], Integer{256}}));
        const auto solver = std::max(dense, f40_sparse_workspace(edges[side], rows[side], columns[side]));
        const auto csr = edges[side] > maximum / f40_edge_bytes ? maximum : edges[side] * f40_edge_bytes;
        const auto helpers = scan_count[side] >= f40_assignment::reverse_threshold
            ? f40_assignment::maximum_workers - 1 : 0;
        scan[side] = capped_sum(base, helpers * (f40_tile_bytes + sizeof(Position) * nodes));
        peak[side] = std::max(scan[side], capped_sum(capped_sum(base, csr),
            std::max(solver, helpers * f40_tile_bytes)));
        plan.serial_side_bytes[side] = capped_sum(capped_sum(base, csr), solver);
    }
    // 一侧的边数上界顶满后仍需识别重侧，避免先串行完成它才移交 F42。
    plan.heavy_side = std::tie(peak[1], scan_count[1]) > std::tie(peak[0], scan_count[0]) ? 1 : 0;
    const auto heavy = plan.heavy_side, light = 1 - heavy;
    const auto side_peak = std::max({peak[heavy], peak[light], capped_sum(scan[heavy], plan.serial_side_bytes[light])});
    plan.bytes = std::max<Integer>(1, capped_sum(fixed, side_peak));
    plan.parallel_sides = plan.bytes < maximum;
    return plan;
}

Integer opening_f40_graph_bytes(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Integer maximum) {
    return opening_f40_graph_plan(stock, episodes, options, maximum).bytes;
}

static F40Matching match_f40(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, OpeningGraphBudget& budget, OpeningWorkerSlots* idle_slots,
    bool capture_candidates, StreamTimings* timings, std::span<double> cost_maxima,
    const std::function<bool(Integer, bool)>& start_concurrent_scan = {}, bool reserved_assignment_worker = false,
    const F40GraphPlan* plan = nullptr, const OpeningGraphResize& resize = {},
    const OpeningGraphResize& launch_before_fill = {}) {
    if (!cost_maxima.empty() && cost_maxima.size() != episodes.size())
        throw std::invalid_argument("F40 cost support must have one position per episode");
    OpeningGraphBudget::Reservation axes(budget);
    axes.grow(f40_axis_bytes(std::ssize(episodes), std::ssize(stock.orders)));
    if (plan) axes.grow(f40_selection_bytes(std::ssize(episodes)));
    std::array<std::vector<std::size_t>, 2> rows, columns;
    for (std::size_t i = 0; i < episodes.size(); ++i)
        rows[side_index(stock.orders.at(episodes[i].order_slot).side)].push_back(i);
    for (std::size_t i = 0; i < stock.orders.size(); ++i) {
        const auto& order = stock.orders[i];
        if (f40_replacement(order, options)) columns[side_index(order.side)].push_back(i);
    }
    const auto order_key = [&](auto slot) {
        const auto& life = *stock.orders[slot].life;
        return std::tie(life.submit_ts, life.submit_seq, life.order_id);
    };
    const auto episode_key = [&](auto i) {
        const auto& e = episodes[i];
        return std::tuple(e.end_time, e.end_sequence, stock.orders[e.order_slot].life->order_id, i);
    };
    for (std::size_t side = 0; side < 2; ++side) {
        if (!std::ranges::is_sorted(rows[side], {}, episode_key))
            std::ranges::sort(rows[side], {}, episode_key);
        if (!std::ranges::is_sorted(columns[side], {}, order_key))
            std::ranges::sort(columns[side], {}, order_key);
    }
    OpeningGraphBudget::Reservation buy_audit(budget), sell_audit(budget);
    const auto potential = [&](std::size_t side) { return std::uint64_t(rows[side].size()) * columns[side].size(); };
    const auto heavy = plan ? plan->heavy_side : (potential(1) > potential(0) ? 1u : 0u);
    const std::function<bool(Integer)> no_overlap;
    const OpeningGraphResize no_resize;
    const F40PrepareFill no_prepare;
    const auto work = [&](std::size_t side, int scan_limit, const std::function<bool(Integer)>& handoff,
        const F40PrepareFill& before_fill, const OpeningGraphResize& shrink_to_solver, const bool* companion) {
        auto* audit = capture_candidates ? (side == 0 ? &buy_audit : &sell_audit) : nullptr;
        auto* side_timings = timings ? timings->data() + (side ? f40_sell_scan_ns : f40_buy_scan_ns) : nullptr;
        return match_side(stock, episodes, rows[side], columns[side], options, budget, idle_slots, audit,
            side_timings, scan_limit, cost_maxima, handoff, reserved_assignment_worker && scan_limit > 1,
            before_fill, shrink_to_solver, companion);
    };
    std::array<F40Side, 2> sides;
    const bool both_sides = !rows[0].empty() && !rows[1].empty() && !columns[0].empty() && !columns[1].empty();
    OpeningWorkerLease side_worker(idle_slots, both_sides && (!plan || plan->parallel_sides) ? 1 : 0);
    const bool parallel = side_worker.count() > 1;
    const auto live_bytes = [&](Integer workspace) {
        const auto result_bytes = plan ? 0 : f40_selection_bytes(std::ssize(episodes));
        const auto used = budget.capacity() - budget.available();
        return used + std::min(budget.available(), workspace + result_bytes);
    };
    const auto start_early = [&](Integer extra, Integer edges) {
        return launch_before_fill && edges >= 128'000'000 && launch_before_fill(live_bytes(extra));
    };
    if (parallel) {
        bool companion = true;
        auto pending = std::async(std::launch::async, work, 1 - heavy, 1, std::cref(no_overlap),
            std::cref(no_prepare), std::cref(no_resize), nullptr);
        const auto join = [&] {
            sides[1 - heavy] = pending.get();
            side_worker.release();
            companion = false;
        };
        const auto other_ready = [&] {
            return pending.valid() && pending.wait_for(std::chrono::seconds(0)) == std::future_status::ready;
        };
        // 两侧扫描可并行。第二份 CSR 只有在轻侧的完整剩余额度仍可兑现时才分配。
        const F40PrepareFill before_fill = plan ? F40PrepareFill{[&](Integer extra, Integer edges) {
            if (other_ready() || budget.available() - extra < plan->serial_side_bytes[1 - heavy]) join();
            return !pending.valid() && start_early(extra, edges);
        }} : no_prepare;
        const OpeningGraphResize shrink = resize ? OpeningGraphResize{[&](Integer workspace) {
            if (other_ready()) join();
            return !pending.valid() && resize(live_bytes(workspace));
        }} : no_resize;
        const std::function<bool(Integer)> handoff = start_concurrent_scan
            ? std::function<bool(Integer)>{[&](Integer workspace) {
                if (pending.valid()) {
                    if (!other_ready() && start_concurrent_scan(budget.capacity(), false)) return true;
                    join();
                }
                return start_concurrent_scan(live_bytes(workspace), true);
            }} : no_overlap;
        sides[heavy] = work(heavy, f40_assignment::maximum_workers - 1, handoff, before_fill, shrink, &companion);
        if (pending.valid()) join();
    } else if (start_concurrent_scan || resize) {
        sides[1 - heavy] = work(1 - heavy, f40_assignment::maximum_workers, no_overlap, no_prepare, no_resize, nullptr);
        const std::function<bool(Integer)> handoff = start_concurrent_scan ? std::function<bool(Integer)>{[&](Integer workspace) {
            return start_concurrent_scan(live_bytes(workspace), true);
        }} : no_overlap;
        const OpeningGraphResize shrink = resize ? OpeningGraphResize{[&](Integer workspace) {
            return resize(live_bytes(workspace));
        }} : no_resize;
        const F40PrepareFill before_fill = launch_before_fill ? F40PrepareFill{start_early} : no_prepare;
        sides[heavy] = work(heavy, f40_assignment::maximum_workers, handoff, before_fill, shrink, nullptr);
    } else {
        sides[0] = work(0, f40_assignment::maximum_workers, no_overlap, no_prepare, no_resize, nullptr);
        sides[1] = work(1, f40_assignment::maximum_workers, no_overlap, no_prepare, no_resize, nullptr);
    }
    F40Matching result;
    if (plan) result.selected.reserve(sides[0].selected.size() + sides[1].selected.size());
    result.parallel_sides = parallel;
    if (timings) (*timings)[f40_workers] = std::max(sides[0].peak_workers, sides[1].peak_workers);
    for (std::size_t i = 0; i < sides.size(); ++i) {
        auto& side = sides[i];
        result.scans[i] = side.scan;
        result.components += side.components;
        result.maximum_component_edges = std::max(result.maximum_component_edges, side.max_edges);
        result.maximum_assignment_workers = std::max(result.maximum_assignment_workers, side.assignment_workers);
        result.selected.insert(result.selected.end(), side.selected.begin(), side.selected.end());
        if (i == 0) result.candidates = std::move(side.candidates);
        else result.candidates.insert(result.candidates.end(), side.candidates.begin(), side.candidates.end());
    }
    const auto selected_key = [&](const F40Match& match) {
        const auto& life = *stock.orders[match.replacement].life;
        return std::tuple(episodes[match.episode].end_sequence, life.submit_seq, life.order_id);
    };
    std::stable_sort(result.selected.begin(), result.selected.end(),
        [&](const auto& a, const auto& b) { return selected_key(a) < selected_key(b); });
    return result;
}

F40Matching match_f40_opening(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Integer graph_budget_bytes, OpeningWorkerSlots* idle_slots,
    bool capture_candidates, StreamTimings* timings) {
    OpeningGraphBudget budget(graph_budget_bytes);
    return match_f40(stock, episodes, options, budget, idle_slots, capture_candidates, timings, {});
}

F40Matching match_f40_opening_with_cost(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Integer graph_budget_bytes, OpeningWorkerSlots* idle_slots,
    std::span<double> cost_maxima) {
    OpeningGraphBudget budget(graph_budget_bytes);
    return match_f40(stock, episodes, options, budget, idle_slots, false, nullptr, cost_maxima);
}

F40Matching match_f40_opening_shared(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, OpeningGraphBudget& budget, OpeningWorkerSlots* idle_slots,
    StreamTimings* timings, const std::function<bool(Integer, bool)>& start_concurrent_scan) {
    return match_f40(stock, episodes, options, budget, idle_slots, false, timings, {}, start_concurrent_scan);
}

F40Matching match_f40_opening_shared(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, OpeningGraphBudget& budget, OpeningWorkerSlots* idle_slots,
    StreamTimings* timings, const std::function<bool(Integer, bool)>& start_concurrent_scan,
    bool reserved_assignment_worker) {
    return match_f40(stock, episodes, options, budget, idle_slots, false, timings, {}, start_concurrent_scan,
        reserved_assignment_worker);
}

F40Matching match_f40_opening_planned(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, OpeningGraphBudget& budget, OpeningWorkerSlots* idle_slots,
    StreamTimings* timings, const F40GraphPlan& plan, const OpeningGraphResize& resize,
    const std::function<bool(Integer, bool)>& start_concurrent_scan, bool reserved_assignment_worker,
    const OpeningGraphResize& launch_before_fill) {
    return match_f40(stock, episodes, options, budget, idle_slots, false, timings, {}, start_concurrent_scan,
        reserved_assignment_worker, &plan, resize, launch_before_fill);
}

OpeningF40Factors score_f40_opening(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40Matching& matching, double length_scale, Integer horizon_ns, const OpeningOrderScoreSink& sink) {
    using namespace opening_cpp::opening_math;
    if (!(length_scale > 0.0) || !std::isfinite(length_scale) || horizon_ns < 0 || horizon_ns > day_ns)
        throw std::invalid_argument("invalid F40 path scale or horizon");
    if (stock.orders.size() > static_cast<std::size_t>(INT32_MAX)) throw std::length_error("F40 order axis too large");
    OpeningF40Factors output;
    auto& factors = output.factors;
    if (matching.selected.empty()) {
        for (const auto& order : stock.orders) {
            if (!order.life->count_eligible) continue;
            const auto side = side_index(order.side);
            const auto anchor = order.life->submit_ts;
            const bool observed = stock.window.evidence(anchor) && anchor <= stock.window.end - horizon_ns;
            ++factors.denominator;
            ++factors.orders[side];
            factors.observed[side][0] += observed;
            if (sink) sink(order.life->order_id, 0, 0.0, observed);
        }
        for (auto& side : factors.values) side[0] = factors.denominator ? 0.0 : opening_missing;
        return output;
    }
    struct OrderScore { Integer anchor; double value{}; int incoming{}, outgoing{}; };
    std::vector<OrderScore> orders;
    std::vector<Position> parent(stock.orders.size()), component(stock.orders.size(), -1);
    std::iota(parent.begin(), parent.end(), 0);
    for (const auto& order : stock.orders) orders.push_back({order.life->submit_ts});
    for (const auto& edge : matching.selected) {
        const auto from = episodes[edge.episode].order_slot, to = edge.replacement;
        const auto a = root(parent, static_cast<Position>(from)), b = root(parent, static_cast<Position>(to));
        parent[std::max(a, b)] = std::min(a, b);
        ++orders[from].outgoing;
        ++orders[to].incoming;
    }
    struct Path { std::vector<double> weights; std::vector<std::size_t> nodes; Integer end = absent; };
    std::vector<Path> paths;
    for (const auto& edge : matching.selected) {
        auto& rank = component[root(parent, static_cast<Position>(edge.replacement))];
        if (rank < 0) {
            rank = static_cast<Position>(paths.size());
            paths.emplace_back();
        }
        auto& path = paths[rank];
        path.weights.push_back(edge.weight);
        path.end = std::max(path.end, orders[edge.replacement].anchor);
    }
    for (std::size_t i = 0; i < orders.size(); ++i)
        if (orders[i].incoming || orders[i].outgoing)
            paths[component[root(parent, static_cast<Position>(i))]].nodes.push_back(i);
    for (auto& path : paths) {
        if (path.weights.size() + 1 != path.nodes.size() || !std::all_of(path.nodes.begin(), path.nodes.end(),
                [&](auto slot) { return orders[slot].incoming <= 1 && orders[slot].outgoing <= 1; })) continue;
        ++output.valid_paths;
        depth_log(path.weights);
        const auto size = static_cast<double>(path.weights.size());
        double quality = (0.0 + numpy_pairwise_sum(path.weights)) / size;
        double length = -size / length_scale;
        phase_exp({&quality, 1});
        numpy_expm1({&length, 1});
        for (auto slot : path.nodes) {
            orders[slot].value = quality * -length;
            orders[slot].anchor = path.end;
        }
    }
    std::array<std::vector<double>, 2> contributions;
    for (std::size_t i = 0; i < orders.size(); ++i) {
        const auto& order = stock.orders[i];
        if (!order.life->count_eligible) continue;
        const auto side = side_index(order.side);
        const auto& item = orders[i];
        const bool observed = stock.window.evidence(item.anchor) && item.anchor <= stock.window.end - horizon_ns;
        const auto score = observed ? item.value : 0.0;
        ++factors.denominator;
        ++factors.orders[side];
        factors.observed[side][0] += observed;
        contributions[side].push_back(score);
        if (sink) sink(order.life->order_id, 0, score, observed);
    }
    for (std::size_t side = 0; side < 2; ++side) {
        const auto sum = 0.0 + numpy_pairwise_sum(contributions[side]);
        factors.numerators[side][0] = sum;
        factors.values[side][0] = factors.denominator ? sum / static_cast<double>(factors.denominator) : opening_missing;
    }
    return output;
}

}  // namespace sse340
