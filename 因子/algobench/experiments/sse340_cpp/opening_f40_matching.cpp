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

constexpr Integer f40_page_size = 4096;
constexpr Integer f40_page_budget = f40_page_size * 32;

struct F40BlockEdges {
    struct Page {
        Position columns[f40_page_size];
        double weights[f40_page_size];
    };
    struct Row { Position rank; Integer count; };
    explicit F40BlockEdges(OpeningGraphBudget& budget) : retained(budget) {}

    void append(Position row, Position column, double weight) {
        const auto index = count % f40_page_size;
        if (!index) {
            retained.grow(f40_page_budget);
            pages.push_back(std::make_unique_for_overwrite<Page>());
        }
        if (rows.empty() || rows.back().rank != row) rows.push_back({row, 0});
        ++rows.back().count;
        pages.back()->columns[index] = column;
        pages.back()->weights[index] = weight;
        ++count;
    }

    OpeningGraphBudget::Reservation retained;
    std::vector<Row> rows;
    std::vector<std::unique_ptr<Page>> pages;
    Integer count{};
};

struct F40Dsu {
    std::vector<Position> parent;
    Position row = -1, row_root = -1;

    void reset(std::size_t nodes) {
        parent.resize(nodes);
        std::iota(parent.begin(), parent.end(), 0);
    }

    void connect(Position left, Position right) {
        if (row != left) {
            row = left;
            row_root = root(parent, left);
        }
        if (parent[right] == row_root) return;
        const auto other = root(parent, right);
        const auto merged = std::min(row_root, other);
        parent[std::max(row_root, other)] = merged;
        row_root = merged;
    }
};

F40Side match_side(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    std::span<const std::size_t> rows, std::span<const std::size_t> columns, const F40CandidateOptions& options,
    OpeningGraphBudget& budget, OpeningWorkerSlots* idle_slots, OpeningGraphBudget::Reservation* audit,
    std::uint64_t* timings, int scan_limit) {
    OpeningMatchClock clock(timings != nullptr);
    if (rows.size() + columns.size() > static_cast<std::size_t>(INT32_MAX))
        throw std::length_error("F40 graph exceeds native node ranks");
    OpeningGraphBudget::Reservation retained(budget);
    if (!rows.empty() && !columns.empty())
        retained.grow(256 * static_cast<Integer>(rows.size() + columns.size()) + 32 * 16'384);
    const auto left_count = static_cast<Position>(rows.size());
    const auto edge_limit = budget.capacity() / 32;
    f40_assignment::CsrBuilderV1 builder(left_count, edge_limit);
    F40Dsu merged;
    merged.reset(rows.size() + columns.size());
    auto& parent = merged.parent;
    F40Side result;
    std::vector<std::unique_ptr<F40BlockEdges>> blocks;
    std::vector<F40Dsu> worker_dsus;
    const auto append = [&](Position left, Position right, double weight, bool staged) {
        if (builder.size() % f40_page_size == 0) {
            if (!staged) retained.grow(f40_page_budget);
            if (audit) audit->grow(f40_page_size * 72);
        }
        builder.append(left, right, weight);
        if (audit) result.candidates.push_back({rows[left], columns[right], weight});
    };
    result.scan = visit_f40_positions_parallel(stock, episodes, rows, columns, options, idle_slots, scan_limit,
        [&](int workers, std::size_t count) {
            result.scan_workers = workers;
            if (workers == 1) return;
            retained.grow((workers - 1) * (32 * 16'384 + 4 * static_cast<Integer>(parent.size())));
            blocks.reserve(count);
            for (std::size_t i = 0; i < count; ++i) blocks.push_back(std::make_unique<F40BlockEdges>(budget));
            worker_dsus.resize(workers);
        },
        [&](int worker, std::size_t block, auto left_axis, auto right_axis, auto weights) {
            auto& dsu = blocks.empty() ? merged : worker_dsus[worker];
            if (dsu.parent.empty()) dsu.reset(parent.size());
            for (std::size_t i = 0; i < weights.size(); ++i) {
                const auto left = static_cast<Position>(left_axis[i]);
                const auto right = static_cast<Position>(right_axis[i]);
                if (blocks.empty()) append(left, right, weights[i], false);
                else blocks[block]->append(left, right, weights[i]);
                dsu.connect(left, left_count + right);
            }
        });
    for (const auto& dsu : worker_dsus) {
        for (Position node = 0; node < std::ssize(dsu.parent); ++node) {
            const auto previous = dsu.parent[node];
            if (previous != node) {
                const auto a = root(parent, node), b = root(parent, previous);
                parent[std::max(a, b)] = std::min(a, b);
            }
        }
    }
    worker_dsus.clear();
    for (auto& block : blocks) {
        Integer cursor = 0;
        for (const auto& row : block->rows) {
            for (Integer j = 0; j < row.count; ++j) {
                auto& page = block->pages[cursor / f40_page_size];
                const auto i = cursor % f40_page_size;
                append(row.rank, page->columns[i], page->weights[i], true);
                if (++cursor == block->count || i + 1 == f40_page_size) page.reset();
            }
        }
    }
    if (timings) timings[0] = clock.step();
    if (!builder.size()) return result;

    std::vector<Position> active_rows, active_columns;
    for (Position row = 0; row < left_count; ++row)
        if (builder.degree(row)) active_rows.push_back(row);
    for (Position column = 0; column < static_cast<Position>(columns.size()); ++column)
        if (parent[left_count + column] != left_count + column) active_columns.push_back(column);
    const bool whole_dense = std::max(active_rows.size(), active_columns.size()) <= 256;
    struct Component { std::vector<Position> rows, columns; Integer edges{}; };
    std::vector<Position> component_rank(rows.size(), -1), column_rank(columns.size(), -1);
    std::vector<Component> components;
    for (auto row : active_rows) {
        auto& rank = component_rank[whole_dense ? 0 : root(parent, row)];
        if (rank < 0) {
            rank = static_cast<Position>(components.size());
            components.emplace_back();
        }
        auto& component = components[rank];
        component.rows.push_back(row);
        component.edges += builder.degree(row);
    }
    for (auto column : active_columns) {
        const auto rank = component_rank[whole_dense ? 0 : root(parent, left_count + column)];
        auto& axis = components[rank].columns;
        column_rank[column] = static_cast<Position>(axis.size());
        axis.push_back(column);
    }

    result.components = static_cast<Integer>(components.size());
    if (timings) timings[1] = clock.step();
    for (std::size_t i = 0; i < components.size(); ++i) {
        const auto& component = components[i];
        result.max_edges = std::max(result.max_edges, component.edges);
        const auto graph = [&] {
            const OpeningWorkerLease workers(idle_slots, component.edges >= f40_assignment::reverse_threshold
                ? f40_assignment::maximum_workers - 1 : 0);
            result.assignment_workers = std::max(result.assignment_workers, workers.count());
            return builder.compact(component.rows, column_rank, workers.count());
        }();
        if (timings) timings[1] += clock.step();
        const auto view = graph.view();
        const auto real_columns = static_cast<Integer>(component.columns.size());
        std::vector<Integer> selected(component.rows.size(), -1);
        if (whole_dense || std::max(selected.size(), component.columns.size()) <= 128) {
            solve_opening_dense(selected, real_columns, budget, [&](auto row, auto costs) {
                for (auto edge = view.offsets[row]; edge < view.offsets[row + 1]; ++edge)
                    costs[view.columns[edge]] = view.weights[edge] - options.penalty;
            });
        } else if (!graph.select_unique_row_maxima(real_columns, options.penalty, selected)) {
            const OpeningWorkerLease workers(idle_slots, component.edges >= f40_assignment::parallel_priced_threshold
                ? f40_assignment::maximum_workers - 1 : 0);
            result.assignment_workers = std::max(result.assignment_workers, workers.count());
            f40_assignment::solve_v1(view, real_columns, options.penalty, selected, workers.count());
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

F40Matching match_f40_opening(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Integer graph_budget_bytes, OpeningWorkerSlots* idle_slots,
    bool capture_candidates, StreamTimings* timings) {
    OpeningGraphBudget budget(graph_budget_bytes);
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
        std::sort(rows[side].begin(), rows[side].end(), [&](auto a, auto b) { return episode_key(a) < episode_key(b); });
        std::sort(columns[side].begin(), columns[side].end(), [&](auto a, auto b) { return order_key(a) < order_key(b); });
    }
    OpeningGraphBudget::Reservation buy_audit(budget), sell_audit(budget);
    const auto work = [&](std::size_t side, int scan_limit) {
        auto* audit = capture_candidates ? (side == 0 ? &buy_audit : &sell_audit) : nullptr;
        auto* side_timings = timings ? timings->data() + (side ? f40_sell_scan_ns : f40_buy_scan_ns) : nullptr;
        return match_side(stock, episodes, rows[side], columns[side], options, budget, idle_slots, audit,
            side_timings, scan_limit);
    };
    std::array<F40Side, 2> sides;
    const OpeningWorkerLease side_worker(idle_slots,
        !rows[0].empty() && !rows[1].empty() && !columns[0].empty() && !columns[1].empty() ? 1 : 0);
    const bool parallel = side_worker.count() > 1;
    if (parallel) {
        const auto potential = [&](std::size_t side) { return std::uint64_t(rows[side].size()) * columns[side].size(); };
        const auto heavy = potential(1) > potential(0) ? 1u : 0u;
        auto pending = std::async(std::launch::async, work, 1 - heavy, 1);
        sides[heavy] = work(heavy, 7);
        sides[1 - heavy] = pending.get();
    } else {
        sides[0] = work(0, 8);
        sides[1] = work(1, 8);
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
