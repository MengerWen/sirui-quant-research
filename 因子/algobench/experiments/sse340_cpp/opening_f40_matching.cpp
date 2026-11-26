#include "opening_f40_matching.hpp"

#include "opening_assignment.hpp"
#include "../../native/opening_cpp/opening_math.hpp"
#include "../../native/kernels/bbo_sweep/bbo_sweep.hpp"
#include "../../native/kernels/f40_assignment/f40_assignment_v1.hpp"

#include <future>
#include <tuple>

namespace sse340 {
namespace {

using Position = f40_assignment::Position;
using algobench::bbo_sweep::root;

std::size_t side_index(Side side) { return side == Side::buy ? 0 : 1; }

struct F40Side {
    F40CandidateScan scan;
    std::vector<F40Match> selected, candidates;
    Integer components{}, max_edges{};
    int assignment_workers = 1;
    int scan_workers = 1;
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
    const std::function<bool(Integer)>& start_concurrent_scan, bool reserved_assignment_worker) {
    OpeningMatchClock clock(timings != nullptr);
    if (rows.size() + columns.size() > static_cast<std::size_t>(INT32_MAX))
        throw std::length_error("F40 graph exceeds native node ranks");
    OpeningGraphBudget::Reservation retained(budget);
    if (!rows.empty() && !columns.empty())
        retained.grow(256 * static_cast<Integer>(rows.size() + columns.size()) + 32 * 16'384);
    F40Side result;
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
                result.scan_workers = workers;
                scan_workspace.grow((workers - 1) * (32 * 16'384 + 4 * static_cast<Integer>(node_count)));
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
    constexpr Integer edge_bytes = sizeof(Position) + sizeof(double);
    if (edge_count > budget.capacity() / edge_bytes) throw OpeningBudgetExceeded();
    retained.grow(edge_count * edge_bytes);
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
                fill_workspace.grow((workers - 1) * (32 * 16'384));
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
    const auto workspace_bytes = [](const Component& component) {
        constexpr Integer legacy_bytes_per_edge = 8;
        const auto legacy = legacy_bytes_per_edge * component.offsets.back();
        // The sparse solver borrows the CSR. Pricing's proposal has at most
        // 12M real edges, each bounds index has a 144 MiB cap, and the unique
        // optimum certificate retains at most 2M arcs. Allow for proposal
        // vector growth, temporary indexes and the row/column frontiers.
        const auto sparse_limit = (Integer{1} << 30) +
            1024 * std::ssize(component.rows) + 128 * std::ssize(component.columns);
        return std::min(legacy, sparse_limit);
    };
    Integer largest_workspace = 0;
    if (start_concurrent_scan) {
        for (const auto& component : components) {
            if (component.certified) continue;
            const auto count = std::ssize(component.rows);
            const auto workspace = whole_dense || component.dense()
                ? Integer{8} * count * (count + std::ssize(component.columns))
                : workspace_bytes(component);
            largest_workspace = std::max(largest_workspace, workspace);
        }
    }
    bool tried_overlap = false;
    for (const auto& component : components) {
        if (component.certified) continue;
        const auto edges = component.offsets.back();
        const f40_assignment::CsrView view{component.offsets,
            {graph_columns.get() + component.first_edge, static_cast<std::size_t>(edges)},
            {graph_weights.get() + component.first_edge, static_cast<std::size_t>(edges)}};
        const auto real_columns = static_cast<Integer>(component.columns.size());
        std::vector<Integer> selected(component.rows.size(), -1);
        if (whole_dense || component.dense()) {
            solve_opening_dense(selected, real_columns, budget, [&](auto row, auto costs) {
                for (auto edge = view.offsets[row]; edge < view.offsets[row + 1]; ++edge)
                    costs[view.columns[edge]] = view.weights[edge] - options.penalty;
            });
        } else {
            const bool priced_support = edges >= f40_assignment::parallel_priced_threshold && scan_limit > 1;
            // 正式调度为重股预留第二个求解工位，普通股满载时也能启用定价。
            const int reserved = priced_support && reserved_assignment_worker;
            OpeningWorkerLease workers(idle_slots, priced_support && !reserved ? 1 : 0);
            const auto borrow = [&](int limit) {
                while (workers.count() + reserved < limit && workers.try_borrow()) {}
            };
            bool launched_overlap = false;
            if (!tried_overlap && start_concurrent_scan && edges >= f40_assignment::reverse_threshold) {
                tried_overlap = true;
                if (priced_support) {
                    // F42 启动后会弹性借工位。先分给 F40，给 F42 留出主工位和扫描工位。
                    const OpeningWorkerLease f42_headroom(idle_slots, 4);
                    borrow(std::min(scan_limit, 8));
                }
                launched_overlap = start_concurrent_scan(largest_workspace);
            }
            if (priced_support && !launched_overlap) borrow(scan_limit);
            const OpeningGraphBudget::Reservation workspace(budget, workspace_bytes(component));
            const auto count = workers.count() + reserved;
            result.assignment_workers = std::max(result.assignment_workers, count);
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

Integer opening_f40_graph_bytes(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Integer maximum) {
    const auto nodes = std::ssize(episodes) + std::ssize(stock.orders);
    constexpr Integer minimum = 64LL << 20, scratch = 16LL << 20, node_bytes = 336, edge_bytes = 32;
    if (maximum <= scratch || nodes > (maximum - scratch) / node_bytes) return maximum;
    const auto fixed = scratch + node_bytes * nodes;
    const auto limit = (maximum - fixed) / edge_bytes;
    std::array<std::vector<Integer>, 2> submits;
    for (const auto& order : stock.orders)
        if ((options.public_price || order.order->has_add()) && order.life->count_eligible
                && order.life->price > 0 && order.life->quantity > 0)
            submits[side_index(order.side)].push_back(order.life->submit_ts);
    for (auto& side : submits)
        if (!std::ranges::is_sorted(side)) std::ranges::sort(side);
    Integer edges = 0;
    for (const auto& episode : episodes) {
        const auto& axis = submits[side_index(stock.orders[episode.order_slot].side)];
        const auto first = std::upper_bound(axis.begin(), axis.end(), episode.end_time);
        const auto last = std::upper_bound(first, axis.end(), episode.end_time + options.wall_ns);
        edges += last - first;
        if (edges > limit) return maximum;
    }
    return std::clamp(fixed + edges * edge_bytes, std::min(minimum, maximum), maximum);
}

static F40Matching match_f40(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, OpeningGraphBudget& budget, OpeningWorkerSlots* idle_slots,
    bool capture_candidates, StreamTimings* timings, std::span<double> cost_maxima,
    const std::function<bool(Integer, bool)>& start_concurrent_scan = {}, bool reserved_assignment_worker = false) {
    if (!cost_maxima.empty() && cost_maxima.size() != episodes.size())
        throw std::invalid_argument("F40 cost support must have one position per episode");
    OpeningGraphBudget::Reservation axes(budget);
    axes.grow(16 * static_cast<Integer>(episodes.size() + stock.orders.size()));
    std::array<std::vector<std::size_t>, 2> rows, columns;
    for (std::size_t i = 0; i < episodes.size(); ++i)
        rows[side_index(stock.orders.at(episodes[i].order_slot).side)].push_back(i);
    for (std::size_t i = 0; i < stock.orders.size(); ++i) {
        const auto& order = stock.orders[i];
        if ((options.public_price || order.order->has_add()) && order.life->count_eligible
            && order.life->price > 0 && order.life->quantity > 0)
            columns[side_index(order.side)].push_back(i);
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
    const auto heavy = potential(1) > potential(0) ? 1u : 0u;
    const std::function<bool(Integer)> no_overlap;
    const auto work = [&](std::size_t side, int scan_limit, const std::function<bool(Integer)>& handoff) {
        auto* audit = capture_candidates ? (side == 0 ? &buy_audit : &sell_audit) : nullptr;
        auto* side_timings = timings ? timings->data() + (side ? f40_sell_scan_ns : f40_buy_scan_ns) : nullptr;
        return match_side(stock, episodes, rows[side], columns[side], options, budget, idle_slots, audit,
            side_timings, scan_limit, cost_maxima, handoff, reserved_assignment_worker && scan_limit > 1);
    };
    std::array<F40Side, 2> sides;
    const bool both_sides = !rows[0].empty() && !rows[1].empty() && !columns[0].empty() && !columns[1].empty();
    OpeningWorkerLease side_worker(idle_slots, both_sides ? 1 : 0);
    const bool parallel = side_worker.count() > 1;
    const auto live_bytes = [&](Integer workspace) {
        const Integer result_bytes = 4 * sizeof(F40Match) * episodes.size();
        const auto used = budget.capacity() - budget.available();
        return used + std::min(budget.available(), workspace + result_bytes);
    };
    if (parallel) {
        auto pending = std::async(std::launch::async, work, 1 - heavy, 1, std::cref(no_overlap));
        const auto join = [&] {
            sides[1 - heavy] = pending.get();
            side_worker.release();
        };
        const std::function<bool(Integer)> handoff = start_concurrent_scan
            ? std::function<bool(Integer)>{[&](Integer workspace) {
                if (pending.wait_for(std::chrono::seconds(0)) != std::future_status::ready &&
                        start_concurrent_scan(budget.capacity(), false))
                    return true;
                join();
                return start_concurrent_scan(live_bytes(workspace), true);
            }} : no_overlap;
        sides[heavy] = work(heavy, f40_assignment::maximum_workers - 1, handoff);
        if (pending.valid()) join();
    } else if (start_concurrent_scan) {
        sides[1 - heavy] = work(1 - heavy, f40_assignment::maximum_workers, no_overlap);
        sides[heavy] = work(heavy, f40_assignment::maximum_workers, [&](Integer workspace) {
            return start_concurrent_scan(live_bytes(workspace), true);
        });
    } else {
        sides[0] = work(0, f40_assignment::maximum_workers, no_overlap);
        sides[1] = work(1, f40_assignment::maximum_workers, no_overlap);
    }
    F40Matching result;
    result.parallel_sides = parallel;
    if (timings) {
        const auto peak = [](const auto& side) { return std::max(side.scan_workers, side.assignment_workers); };
        (*timings)[f40_workers] = std::max(peak(sides[0]), peak(sides[1])) + parallel;
    }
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

OpeningF40Factors score_f40_opening(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40Matching& matching, double length_scale, Integer horizon_ns, const OpeningOrderScoreSink& sink) {
    using namespace opening_cpp::opening_math;
    if (!(length_scale > 0.0) || !std::isfinite(length_scale) || horizon_ns < 0 || horizon_ns > day_ns)
        throw std::invalid_argument("invalid F40 path scale or horizon");
    if (stock.orders.size() > static_cast<std::size_t>(INT32_MAX)) throw std::length_error("F40 order axis too large");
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
    OpeningF40Factors output;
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
    auto& factors = output.factors;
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
