#include "opening_f40_matching.hpp"
#include "opening_math.hpp"
#include "../../native/kernels/f40_assignment/f40_assignment_v1.hpp"

#include "rectangular_lsap.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <numeric>
#include <optional>
#include <stdexcept>
#include <syncstream>
#include <tuple>

extern "C" int pair_sparse_assignment_packed(std::int64_t rows, std::int64_t real_columns,
    const std::int32_t* left, const std::int64_t* offsets, const void* edges,
    double penalty, std::int64_t* selected) noexcept;

namespace szse344 {
namespace {
using Position = std::int32_t;

struct Node {
    std::int64_t time, sequence, order_id, identity;
    Side side;
    std::size_t slot;
};

struct Component {
    std::vector<Position> left, right;
    bool whole_dense = false;

    bool dense() const { return whole_dense || std::max(left.size(), right.size()) <= 128; }
};

struct Edge {
    double weight;
    Position right;
};
static_assert(sizeof(Edge) == 16 && offsetof(Edge, weight) == 0 && offsetof(Edge, right) == 8);

Position root(std::span<Position> parent, Position node) {
    while (parent[node] != node) {
        parent[node] = parent[parent[node]];
        node = parent[node];
    }
    return node;
}

Component& component_at(std::span<Position> indices, std::vector<Component>& components, Position key) {
    auto& index = indices[key];
    if (index < 0) {
        index = static_cast<Position>(components.size());
        components.emplace_back();
    }
    return components[index];
}

class IdleWorkers {
public:
    IdleWorkers(std::counting_semaphore<16>* slots, std::int64_t edges, std::int64_t threshold) : slots_(slots) {
        if (!slots_ || edges < threshold) return;
        while (workers_ < f40_assignment::maximum_workers && slots_->try_acquire()) ++workers_;
    }
    ~IdleWorkers() { if (workers_ > 1) slots_->release(workers_-1); }
    IdleWorkers(const IdleWorkers&) = delete;
    IdleWorkers& operator=(const IdleWorkers&) = delete;
    int count() const { return workers_; }

private:
    std::counting_semaphore<16>* slots_;
    int workers_ = 1;
};

template<class WriteRow>
void solve_dense(std::int64_t rows, std::int64_t actual_columns, WriteRow write_row,
        std::span<std::int64_t> solution) {
    const auto columns = actual_columns + rows;
    std::vector<double> objective(rows*columns, -std::numeric_limits<double>::infinity());
    for (std::int64_t row = 0; row < rows; ++row) {
        auto costs = std::span(objective).subspan(row*columns, columns);
        write_row(row, costs);
        costs[actual_columns+row] = 0.0;
    }
    std::vector<std::int64_t> row_order(rows);
    if (solve_rectangular_linear_sum_assignment(rows, columns, objective.data(), true,
            row_order.data(), solution.data())) {
        throw std::runtime_error("dense assignment failed");
    }
    for (std::int64_t row = 0; row < rows; ++row) {
        if (row_order[row] != row) throw std::logic_error("dense assignment row axis differs");
    }
}

std::vector<std::int64_t> solve_component(const Component& component, std::span<const std::int64_t> offsets,
        std::span<const Edge> graph, double penalty) {
    const auto rows = static_cast<std::int64_t>(component.left.size());
    const auto actual_columns = static_cast<std::int64_t>(component.right.size());
    std::vector<std::int64_t> solution(rows, -1);
    if (component.dense()) {
        solve_dense(rows, actual_columns, [&](auto row, auto costs) {
            const auto left = component.left[row];
            for (auto edge = offsets[left]; edge < offsets[left+1]; ++edge) {
                costs[graph[edge].right] = graph[edge].weight-penalty;
            }
        }, solution);
    } else if (pair_sparse_assignment_packed(rows, actual_columns, component.left.data(), offsets.data(),
            graph.data(), penalty, solution.data())) {
        throw std::runtime_error("sparse assignment failed");
    }
    return solution;
}
}  // namespace

std::vector<std::int64_t> match_ranked_positive_graph(std::span<const RankedMatchingEdge> edges,
    Position left_count, Position right_count, double penalty) {
    if (left_count < 0 || right_count < 0 || left_count > INT32_MAX - right_count
            || !std::isfinite(penalty) || penalty < 0.0) {
        throw std::invalid_argument("invalid positive assignment axes or penalty");
    }
    if (edges.empty()) return {};
    const auto total = left_count + right_count;
    std::vector<Position> parent(total);
    std::iota(parent.begin(), parent.end(), 0);
    std::vector<std::int64_t> offsets(left_count + 1);
    std::vector<bool> active_right(right_count);
    for (const auto& edge : edges) {
        if (edge.left < 0 || edge.left >= left_count || edge.right < 0 || edge.right >= right_count
                || !std::isfinite(edge.score) || edge.score <= penalty) {
            throw std::invalid_argument("invalid ranked positive edge");
        }
        ++offsets[edge.left + 1];
        active_right[edge.right] = true;
        const auto a = root(parent, edge.left), b = root(parent, left_count + edge.right);
        parent[std::max(a, b)] = std::min(a, b);
    }
    const bool whole_dense = std::count_if(offsets.begin(), offsets.end(), [](auto n) { return n > 0; }) <= 256
        && std::count(active_right.begin(), active_right.end(), true) <= 256;
    std::vector<Component> components;
    std::vector<Position> component_indices(total, -1);
    std::vector<Position> local_right(right_count, -1);
    for (Position i = 0; i < total; ++i) {
        const bool source = i < left_count;
        if (!(source ? offsets[i + 1] > 0 : active_right[i - left_count])) continue;
        auto& component = component_at(component_indices, components, whole_dense ? 0 : root(parent, i));
        component.whole_dense = whole_dense;
        if (source) component.left.push_back(i);
        else {
            local_right[i - left_count] = static_cast<Position>(component.right.size());
            component.right.push_back(i - left_count);
        }
    }
    std::partial_sum(offsets.begin(), offsets.end(), offsets.begin());
    std::vector<std::int64_t> next(offsets.begin(), offsets.end() - 1), identities(edges.size());
    std::vector<Edge> graph(edges.size());
    for (const auto& edge : edges) {
        auto& cursor = next[edge.left];
        const auto right = local_right[edge.right];
        if (cursor > offsets[edge.left] && graph[cursor - 1].right >= right) {
            throw std::invalid_argument("positive graph edges must be unique and sorted within each left row");
        }
        identities[cursor] = edge.identity;
        graph[cursor++] = {edge.score, right};
    }
    std::vector<std::int64_t> output;
    for (const auto& component : components) {
        const auto selected = solve_component(component, offsets, graph, penalty);
        for (std::size_t row = 0; row < selected.size(); ++row) {
            const auto j = selected[row];
            if (j < 0) throw std::logic_error("assignment omitted a left node");
            if (j >= static_cast<std::int64_t>(component.right.size())) continue;
            const auto left = component.left[row];
            const auto last = graph.begin() + offsets[left + 1];
            const auto edge = std::lower_bound(graph.begin() + offsets[left], last, j,
                [](const Edge& value, auto column) { return value.right < column; });
            if (edge == last || edge->right != j) throw std::logic_error("assignment selected an absent edge");
            output.push_back(identities[edge - graph.begin()]);
        }
    }
    return output;
}

F40Matching match_f40_opening(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const F40Episode> episodes, const F40CandidateOptions& options, std::int64_t graph_budget_bytes,
    std::counting_semaphore<16>* idle_slots) {
    using Clock = std::chrono::steady_clock;
    const auto started = Clock::now();
    const auto duration = [](auto begin, auto finish) {
        return std::chrono::duration_cast<std::chrono::nanoseconds>(finish - begin).count();
    };
    if (graph_budget_bytes <= 0) throw std::invalid_argument("F40 graph requires a positive byte budget");
    // Retain the existing admission limit. Compact CSR uses 12 bytes per edge;
    // the remaining allowance covers staging and the certified solver workspace.
    constexpr std::int64_t edge_bytes = 32;
    constexpr std::int64_t node_bytes = 256;
    if (episodes.size()+plan.orders.size() > static_cast<std::uint64_t>(graph_budget_bytes/node_bytes)) {
        throw std::runtime_error("F40 node workspace exceeds the recorded byte budget");
    }
    std::vector<Node> left, right;
    for (std::size_t i = 0; i < episodes.size(); ++i) {
        const auto& row = episodes[i];
        left.push_back({row.end_time, row.end_sequence, row.order_id, static_cast<std::int64_t>(i), row.side,
            row.order_slot});
    }
    for (std::size_t slot = 0; slot < plan.orders.size(); ++slot) {
        const auto& order = plan.orders[slot];
        if (order.type != OrderType::limit) continue;
        const auto& row = events[order.event];
        right.push_back({row.timestamp, row.sequence, row.id, row.id, order.side, slot});
    }
    const auto node_order = [](const Node& a, const Node& b) {
        return std::tie(a.time, a.sequence, a.order_id, a.identity) < std::tie(b.time, b.sequence, b.order_id, b.identity);
    };
    std::sort(left.begin(), left.end(), node_order);
    std::sort(right.begin(), right.end(), node_order);
    if (left.size()+right.size() > static_cast<std::size_t>(std::numeric_limits<Position>::max())) {
        throw std::range_error("F40 graph exceeds the native node axis");
    }
    const auto left_count = static_cast<Position>(left.size());
    const auto edge_limit = (graph_budget_bytes-static_cast<std::int64_t>(left.size()+right.size())*node_bytes)/edge_bytes;
    std::vector<Position> episodes_to_left(left.size()), parent(left.size()+right.size());
    for (std::size_t i = 0; i < left.size(); ++i) episodes_to_left[left[i].identity] = static_cast<Position>(i);
    std::vector<Position> order_positions(plan.orders.size(), -1);
    for (std::size_t i = 0; i < right.size(); ++i) order_positions[right[i].slot] = static_cast<Position>(i);
    std::iota(parent.begin(), parent.end(), 0);
    std::optional<f40_assignment::CsrBuilderV1> builder(std::in_place, left_count, edge_limit);
    constexpr std::int64_t chunk_page_size = 4096;
    struct ChunkEdgeStore {
        struct Page {
            Position columns[chunk_page_size];
            double weights[chunk_page_size];
        };
        struct RowSpan {
            Position row;
            std::int64_t count;
        };
        std::vector<RowSpan> rows;
        std::vector<std::unique_ptr<Page>> pages;
        std::int64_t count = 0;

        void append(Position row, Position col, double weight) {
            if (rows.empty() || rows.back().row != row) rows.push_back({row, 1});
            else ++rows.back().count;
            const auto pos = count % chunk_page_size;
            if (!pos) pages.push_back(std::make_unique_for_overwrite<Page>());
            auto& page = *pages.back();
            page.columns[pos] = col;
            page.weights[pos] = weight;
            ++count;
        }
    };
    struct WorkerDsu {
        std::vector<Position> parent;
        Position current_left = -1, current_root = -1;
    };
    bool parallel_scan = false;
    std::vector<ChunkEdgeStore> chunk_stores;
    std::vector<WorkerDsu> worker_dsus;
    std::atomic<std::int64_t> global_edges{0};
    Position current_left = -1, current_root = -1;
    const auto union_edge = [&](std::span<Position> dsu_parent, Position& active_left, Position& active_root,
            Position i, Position j) {
        if (active_left != i) {
            active_left = i;
            active_root = root(dsu_parent, i);
        }
        if (dsu_parent[j] == active_root) return;
        const auto other = root(dsu_parent, j);
        if (other != active_root) {
            const auto merged = std::min(active_root, other);
            dsu_parent[std::max(active_root, other)] = merged;
            active_root = merged;
        }
    };
    const auto scans = visit_f40_positions_parallel(events, plan, day, episodes, options, idle_slots,
        [&](std::size_t workers, std::size_t chunk_count) {
            parallel_scan = workers > 1;
            if (parallel_scan) {
                chunk_stores.resize(chunk_count);
                worker_dsus.resize(workers);
            }
        },
        [&](std::size_t worker_id, std::size_t chunk_id, Side, std::span<const F40PositiveEdge> batch) {
            if (!parallel_scan) {
                for (const auto& edge : batch) {
                    const auto i = episodes_to_left[edge.episode];
                    const auto rank = order_positions[edge.order];
                    builder->append(i, rank, edge.weight);
                    union_edge(parent, current_left, current_root, i, left_count + rank);
                }
                return;
            }
            const auto batch_count = static_cast<std::int64_t>(batch.size());
            if (batch_count > 0 && global_edges.fetch_add(batch_count, std::memory_order_relaxed) + batch_count > edge_limit) {
                throw std::runtime_error("F40 graph exceeds the recorded edge budget");
            }
            auto& dsu = worker_dsus[worker_id];
            if (dsu.parent.empty()) {
                dsu.parent.resize(parent.size());
                std::iota(dsu.parent.begin(), dsu.parent.end(), 0);
            }
            auto& store = chunk_stores[chunk_id];
            for (const auto& edge : batch) {
                const auto i = episodes_to_left[edge.episode];
                const auto rank = order_positions[edge.order];
                store.append(i, rank, edge.weight);
                union_edge(dsu.parent, dsu.current_left, dsu.current_root, i, left_count + rank);
            }
        });
    if (parallel_scan) {
        for (auto& dsu : worker_dsus) {
            if (dsu.parent.empty()) continue;
            for (Position node = 0; node < static_cast<Position>(parent.size()); ++node) {
                const auto p = dsu.parent[node];
                if (p == node) continue;
                const auto a = root(parent, node), b = root(parent, p);
                if (a != b) parent[std::max(a, b)] = std::min(a, b);
            }
            std::vector<Position>().swap(dsu.parent);
        }
        std::vector<WorkerDsu>().swap(worker_dsus);
        for (auto& store : chunk_stores) {
            std::int64_t cursor = 0;
            for (const auto& span : store.rows) {
                for (std::int64_t k = 0; k < span.count; ++k) {
                    const auto page_index = cursor / chunk_page_size;
                    const auto pos = cursor % chunk_page_size;
                    const auto& page = *store.pages[page_index];
                    builder->append(span.row, page.columns[pos], page.weights[pos]);
                    ++cursor;
                    if (pos + 1 == chunk_page_size || cursor == store.count) {
                        store.pages[page_index].reset();
                    }
                }
            }
            std::vector<ChunkEdgeStore::RowSpan>().swap(store.rows);
            std::vector<std::unique_ptr<ChunkEdgeStore::Page>>().swap(store.pages);
        }
        std::vector<ChunkEdgeStore>().swap(chunk_stores);
    }
    const auto scanned = Clock::now();
    const auto edge_count = scans[0].positive + scans[1].positive;
    F40Matching result{scans, {}, 0, 0};
    result.candidate_nanoseconds = duration(started, scanned);
    if (!edge_count) return result;
    if (edge_count != builder->size()) throw std::logic_error("F40 candidate and positive graph counts differ");
    const auto active_node = [&](Position i) {
        // A connected right node always has a smaller left node as an ancestor.
        return i < left_count ? builder->degree(i) != 0 : parent[i] != i;
    };
    std::array<std::array<std::size_t, 2>, 2> active{};
    for (Position i = 0; i < static_cast<Position>(parent.size()); ++i) {
        if (!active_node(i)) continue;
        const auto side = (i < left_count ? left[i].side : right[i-left_count].side) == Side::buy ? 0 : 1;
        ++active[side][i < left_count ? 0 : 1];
    }
    const std::array whole_side_dense{std::max(active[0][0], active[0][1]) <= 256,
                                     std::max(active[1][0], active[1][1]) <= 256};
    std::vector<Component> components;
    std::vector<Position> component_indices(parent.size(), -1);
    std::array<Position, 2> side_indices{-1, -1};
    std::vector<Position> local_right(right.size(), -1);
    for (Position i = 0; i < static_cast<Position>(parent.size()); ++i) {
        if (!active_node(i)) continue;
        const bool source = i < left_count;
        const auto side = (source ? left[i].side : right[i-left_count].side) == Side::buy ? 0 : 1;
        auto& component = whole_side_dense[side]
            ? component_at(side_indices, components, side)
            : component_at(component_indices, components, root(parent, i));
        component.whole_dense = whole_side_dense[side];
        if (source) component.left.push_back(i);
        else {
            local_right[i-left_count] = static_cast<Position>(component.right.size());
            component.right.push_back(i-left_count);
        }
    }
    result.components = components.size();
    std::vector<f40_assignment::Csr> graphs;
    graphs.reserve(components.size());
    for (const auto& component : components) {
        std::int64_t component_edges = 0;
        for (auto i : component.left) component_edges += builder->degree(i);
        result.maximum_component_edges = std::max(result.maximum_component_edges, component_edges);
        const IdleWorkers workers(idle_slots, component_edges, f40_assignment::reverse_threshold);
        graphs.push_back(builder->compact(component.left, local_right, workers.count()));
    }
    builder.reset();
    const auto built = Clock::now();
    result.graph_nanoseconds = duration(scanned, built);
    for (std::size_t index = 0; index < components.size(); ++index) {
        const auto& component = components[index];
        const auto graph = graphs[index].view();
        const auto rows = static_cast<std::int64_t>(component.left.size());
        const auto columns = static_cast<std::int64_t>(component.right.size());
        std::vector<std::int64_t> selected(rows, -1);
        if (component.dense()) {
            solve_dense(rows, columns, [&](auto row, auto costs) {
                for (auto edge = graph.offsets[row]; edge < graph.offsets[row+1]; ++edge) {
                    costs[graph.columns[edge]] = graph.weights[edge]-options.penalty;
                }
            }, selected);
        } else if (!graphs[index].select_unique_row_maxima(columns, options.penalty, selected)) {
            const IdleWorkers workers(idle_slots, graph.offsets.back(), f40_assignment::parallel_priced_threshold);
            const auto method = f40_assignment::solve_v1(graph, columns, options.penalty, selected, workers.count());
            if (workers.count() > 1 && std::getenv("SIRUI_SZSE344_TRACE_STAGES")) {
                std::osyncstream(std::clog) << "SZSE344_F40_ASSIGNMENT_WORKERS " << workers.count() << ' '
                    << graph.offsets.back() << ' ' << static_cast<int>(method) << std::endl;
            }
        }
        for (std::size_t row = 0; row < selected.size(); ++row) {
            const auto column = selected[row];
            if (column < 0) throw std::logic_error("F40 assignment did not account for a left node");
            if (column >= columns) continue;
            const auto& source = left[component.left[row]];
            const auto& target = right[component.right[column]];
            const auto last = graph.columns.begin()+graph.offsets[row+1];
            const auto edge = std::lower_bound(graph.columns.begin()+graph.offsets[row], last, column);
            if (edge == last || *edge != column) {
                throw std::logic_error("F40 optimal edge is missing from the graph");
            }
            result.selected.push_back({source.identity, source.sequence, target.identity, target.sequence,
                graph.weights[edge-graph.columns.begin()], target.slot});
        }
    }
    std::stable_sort(result.selected.begin(), result.selected.end(), [](const auto& a, const auto& b) {
        return std::tie(a.episode_end_seq, a.replacement_submit_seq, a.replacement_order_id)
             < std::tie(b.episode_end_seq, b.replacement_submit_seq, b.replacement_order_id);
    });
    result.assignment_nanoseconds = duration(built, Clock::now());
    return result;
}

OpeningF40Factors score_f40_opening(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const F40Episode> episodes, const F40Matching& matching, double length_scale, std::int64_t horizon_ns,
    const OpeningOrderScoreSink& score_sink) {
    if (!std::isfinite(length_scale) || length_scale <= 0 || horizon_ns < 0 || horizon_ns > 300000000001LL) {
        throw std::invalid_argument("invalid frozen F40 path scale or horizon");
    }
    const auto start = day + (9 * 3600 + 30 * 60) * 1000000000LL;
    const auto end = start + 300000000000LL;
    if (plan.orders.size() > static_cast<std::size_t>(INT32_MAX)) {
        throw std::range_error("F40 path exceeds the native order axis");
    }
    std::vector<std::int64_t> anchors(plan.orders.size(), -1);
    std::int64_t denominator = 0;
    for (std::size_t i = 0; i < plan.orders.size(); ++i) {
        const auto& order = plan.orders[i];
        const auto& event = events[order.event];
        const bool projected = order.terminal || order.visibility == Visibility::immediate_no_residual;
        if (event.timestamp >= start && (!projected || order.initial_quantity > 0)) {
            anchors[i] = event.timestamp;
            ++denominator;
        }
    }
    // Normal replay carries both endpoint slots. A caller supplying only order
    // identities can still score the same matching with a sorted lookup table.
    std::optional<std::vector<std::pair<std::int64_t, Position>>> order_index;
    const auto owner_slot = [&](std::int64_t id, std::size_t slot) -> Position {
        if (slot < anchors.size() && anchors[slot] != -1 && events[plan.orders[slot].event].id == id) {
            return static_cast<Position>(slot);
        }
        if (!order_index) {
            order_index.emplace();
            order_index->reserve(denominator);
            for (std::size_t i = 0; i < anchors.size(); ++i) {
                if (anchors[i] != -1) order_index->emplace_back(events[plan.orders[i].event].id, i);
            }
            std::sort(order_index->begin(), order_index->end());
        }
        const auto found = std::lower_bound(order_index->begin(), order_index->end(), id,
            [](const auto& entry, auto key) { return entry.first < key; });
        if (found == order_index->end() || found->first != id) throw std::out_of_range("F40 order has no eligible slot");
        return found->second;
    };
    struct Path {
        std::vector<Position> nodes;
        std::vector<double> strengths;
        std::int64_t end = -1;
    };
    std::vector<Position> parent(plan.orders.size());
    std::iota(parent.begin(), parent.end(), 0);
    std::vector<std::size_t> incoming(parent.size()), outgoing(parent.size());
    std::vector<std::pair<Position, Position>> endpoints;
    endpoints.reserve(matching.selected.size());
    for (const auto& edge : matching.selected) {
        const auto& episode = episodes[edge.episode_id];
        const auto from = owner_slot(episode.order_id, episode.order_slot);
        const auto to = owner_slot(edge.replacement_order_id, edge.replacement_slot);
        endpoints.emplace_back(from, to);
        const auto a = root(parent, from), b = root(parent, to);
        parent[std::max(a, b)] = std::min(a, b);
        ++incoming[to];
        ++outgoing[from];
    }
    std::vector<Position> path_indices(parent.size(), -1);
    std::vector<Path> paths;
    for (std::size_t i = 0; i < endpoints.size(); ++i) {
        const auto [from, to] = endpoints[i];
        auto& index = path_indices[root(parent, from)];
        if (index < 0) {
            index = static_cast<Position>(paths.size());
            paths.emplace_back();
        }
        auto& path = paths[index];
        path.strengths.push_back(matching.selected[i].weight);
        path.end = std::max(path.end, anchors[to]);
    }
    for (std::size_t i = 0; i < parent.size(); ++i) {
        if (incoming[i] || outgoing[i]) {
            paths[path_indices[root(parent, static_cast<Position>(i))]].nodes.push_back(static_cast<Position>(i));
        }
    }
    OpeningF40Factors result{denominator, 0, {}};
    std::vector<double> scores(parent.size());
    for (auto& path : paths) {
        if (path.strengths.size()+1 != path.nodes.size()
                || !std::all_of(path.nodes.begin(), path.nodes.end(), [&](auto slot) {
                    return incoming[slot] <= 1 && outgoing[slot] <= 1;
                })) continue;
        ++result.valid_paths;
        opening_math::depth_log(path.strengths);
        const auto n = static_cast<double>(path.strengths.size());
        double quality = (0.0 + opening_math::numpy_pairwise_sum(path.strengths)) / n;
        double length = -n / length_scale;
        opening_math::phase_exp({&quality, 1});
        opening_math::numpy_expm1({&length, 1});
        const auto value = quality * -length;
        for (auto slot : path.nodes) {
            anchors[slot] = path.end;
            scores[slot] = value;
        }
    }
    std::array<std::vector<double>, 2> contributions;
    for (std::size_t slot = 0; slot < parent.size(); ++slot) {
        const auto anchor = anchors[slot];
        if (anchor < start) continue;
        const auto side = plan.orders[slot].side == Side::buy ? 0 : 1;
        const bool observed = anchor < end && anchor <= end-horizon_ns;
        if (score_sink) score_sink(events[plan.orders[slot].event].id, 0, observed ? scores[slot] : 0.0, observed);
        ++result.sides[side].orders;
        result.sides[side].observable += observed;
        contributions[side].push_back(observed ? scores[slot] : 0.0);
    }
    for (std::size_t side = 0; side < result.sides.size(); ++side) {
        auto& factor = result.sides[side];
        factor.numerator = 0.0 + opening_math::numpy_pairwise_sum(contributions[side]);
        factor.value = result.denominator ? factor.numerator / static_cast<double>(result.denominator)
            : std::numeric_limits<double>::quiet_NaN();
    }
    return result;
}

}  // namespace szse344
