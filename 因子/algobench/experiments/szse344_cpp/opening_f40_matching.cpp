#include "opening_f40_matching.hpp"
#include "opening_math.hpp"

#include "rectangular_lsap.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdlib>
#include <future>
#include <iostream>
#include <limits>
#include <memory>
#include <numeric>
#include <stdexcept>
#include <syncstream>
#include <tuple>
#include <unordered_map>

extern "C" int pair_sparse_assignment_packed(std::int64_t rows, std::int64_t real_columns,
    const std::int32_t* left, const std::int64_t* offsets, const void* edges,
    double penalty, std::int64_t* selected) noexcept;

namespace szse344 {
namespace {
using Position = std::int32_t;

struct Node {
    std::int64_t time, sequence, order_id, identity;
    Side side;
};

struct Component {
    std::vector<Position> left, right;
};

struct Edge {
    double weight;
    Position right;
};
static_assert(sizeof(Edge) == 16 && offsetof(Edge, weight) == 0 && offsetof(Edge, right) == 8);

struct PendingEdge {
    double weight;
    Position left, right;
};

Position root(std::span<Position> parent, Position node) {
    while (parent[node] != node) {
        parent[node] = parent[parent[node]];
        node = parent[node];
    }
    return node;
}

std::vector<std::int64_t> solve_component(const Component& component, std::span<const std::int64_t> offsets,
        std::span<const Edge> graph, double penalty, bool dense) {
    const auto rows = static_cast<std::int64_t>(component.left.size());
    const auto actual_columns = static_cast<std::int64_t>(component.right.size());
    const auto columns = actual_columns + rows;
    std::vector<std::int64_t> solution(rows, -1);
    if (dense) {
        std::vector<double> objective(rows*columns, -std::numeric_limits<double>::infinity());
        for (std::int64_t row = 0; row < rows; ++row) {
            auto left = component.left[row];
            for (auto edge = offsets[left]; edge < offsets[left+1]; ++edge) {
                objective[row*columns+graph[edge].right] = graph[edge].weight-penalty;
            }
            objective[row*columns+actual_columns+row] = 0.0;
        }
        std::vector<std::int64_t> row_order(rows);
        if (solve_rectangular_linear_sum_assignment(rows, columns, objective.data(), true,
                row_order.data(), solution.data())) {
            throw std::runtime_error("dense assignment failed");
        }
        for (std::int64_t row = 0; row < rows; ++row) {
            if (row_order[row] != row) throw std::logic_error("dense assignment row axis differs");
        }
        return solution;
    }
    if (pair_sparse_assignment_packed(rows, actual_columns, component.left.data(), offsets.data(),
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
    std::unordered_map<Position, Component> components;
    std::vector<Position> local_right(right_count, -1);
    for (Position i = 0; i < total; ++i) {
        const bool source = i < left_count;
        if (!(source ? offsets[i + 1] > 0 : active_right[i - left_count])) continue;
        auto& component = components[whole_dense ? 0 : root(parent, i)];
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
    for (const auto& [_, component] : components) {
        const bool dense = whole_dense || std::max(component.left.size(), component.right.size()) <= 128;
        const auto selected = solve_component(component, offsets, graph, penalty, dense);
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
    constexpr std::int64_t edge_bytes = sizeof(Edge) +
        std::max(sizeof(PendingEdge), sizeof(std::int64_t) + sizeof(double));
    constexpr std::int64_t node_bytes = 256;
    if (episodes.size()+plan.orders.size() > static_cast<std::uint64_t>(graph_budget_bytes/node_bytes)) {
        throw std::runtime_error("F40 node workspace exceeds the recorded byte budget");
    }
    std::vector<Node> left, right;
    for (std::size_t i = 0; i < episodes.size(); ++i) {
        const auto& row = episodes[i];
        left.push_back({row.end_time, row.end_sequence, row.order_id, static_cast<std::int64_t>(i), row.side});
    }
    for (const auto& order : plan.orders) {
        if (order.type != OrderType::limit) continue;
        const auto& row = events[order.event];
        right.push_back({row.timestamp, row.sequence, row.id, row.id, order.side});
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
    {
        std::unordered_map<std::int64_t, Position> orders_to_right;
        orders_to_right.reserve(right.size());
        // Resolve stock-local order IDs under the graph's frozen rank before scanning any edges.
        for (std::size_t i = 0; i < right.size(); ++i) orders_to_right.emplace(right[i].identity, static_cast<Position>(i));
        for (std::size_t slot = 0; slot < plan.orders.size(); ++slot) {
            if (plan.orders[slot].type == OrderType::limit) {
                order_positions[slot] = orders_to_right.at(events[plan.orders[slot].event].id);
            }
        }
    }
    std::iota(parent.begin(), parent.end(), 0);
    std::vector<std::int64_t> degrees(left.size());
    constexpr std::int64_t block_size = 4096;
    std::vector<std::vector<PendingEdge>> pending;
    std::int64_t pending_count = 0;
    Position current_left = -1, current_root = -1;
    const auto retain_edge = [&](Side, std::size_t episode, std::size_t order, double weight) {
        const auto i = episodes_to_left[episode];
        const auto rank = order_positions[order];
        const auto j = left_count+rank;
        if (pending_count == edge_limit) {
            throw std::runtime_error("F40 graph and assignment workspace exceed the recorded byte budget");
        }
        if (pending_count % block_size == 0) {
            pending.emplace_back();
            pending.back().reserve(std::min(block_size, edge_limit-pending_count));
        }
        pending.back().push_back({weight, i, rank});
        ++pending_count;
        ++degrees[i];
        if (current_left != i) {
            current_left = i;
            current_root = root(parent, i);
        }
        if (parent[j] == current_root) return;
        const auto other = root(parent, j);
        if (other != current_root) {
            const auto merged = std::min(current_root, other);
            parent[std::max(current_root, other)] = merged;
            current_root = merged;
        }
    };
    const auto scans = visit_f40_positions(events, plan, day, episodes, options, retain_edge);
    const auto scanned = Clock::now();
    const auto edge_count = scans[0].positive + scans[1].positive;
    F40Matching result{scans, {}, 0, 0};
    result.candidate_nanoseconds = duration(started, scanned);
    if (!edge_count) return result;
    if (edge_count != pending_count) throw std::logic_error("F40 candidate and positive graph counts differ");
    const auto active_node = [&](Position i) {
        // A connected right node always has a smaller left node as an ancestor.
        return i < left_count ? degrees[i] != 0 : parent[i] != i;
    };
    std::array<std::array<std::size_t, 2>, 2> active{};
    for (Position i = 0; i < static_cast<Position>(parent.size()); ++i) {
        if (!active_node(i)) continue;
        const auto side = (i < left_count ? left[i].side : right[i-left_count].side) == Side::buy ? 0 : 1;
        ++active[side][i < left_count ? 0 : 1];
    }
    const std::array whole_side_dense{std::max(active[0][0], active[0][1]) <= 256,
                                     std::max(active[1][0], active[1][1]) <= 256};
    std::unordered_map<Position, Component> components;
    std::vector<Position> local_right(right.size(), -1);
    for (Position i = 0; i < static_cast<Position>(parent.size()); ++i) {
        if (!active_node(i)) continue;
        const bool source = i < left_count;
        const auto side = (source ? left[i].side : right[i-left_count].side) == Side::buy ? 0 : 1;
        auto& component = components[whole_side_dense[side] ? -1-side : root(parent, i)];
        if (source) component.left.push_back(i);
        else {
            local_right[i-left_count] = static_cast<Position>(component.right.size());
            component.right.push_back(i-left_count);
        }
    }
    std::vector<std::int64_t> offsets(left.size()+1);
    std::partial_sum(degrees.begin(), degrees.end(), offsets.begin()+1);
    std::vector<std::int64_t> cursor(offsets.begin(), offsets.end()-1);
    std::vector<Edge> graph(edge_count);
    for (auto& block : pending) {
        for (const auto& row : block) {
            const auto i = row.left;
            const auto j = local_right[row.right];
            auto& at = cursor[i];
            if (j < 0 || at >= offsets[i+1] || (at > offsets[i] && graph[at-1].right >= j)) {
                throw std::logic_error("F40 CSR coverage or edge order differs from the candidate stream");
            }
            graph[at++] = {row.weight, j};
        }
        std::vector<PendingEdge>().swap(block);
    }
    if (!std::equal(cursor.begin(), cursor.end(), offsets.begin()+1)) {
        throw std::logic_error("F40 CSR replay left rows are incomplete");
    }
    const auto built = Clock::now();
    result.graph_nanoseconds = duration(scanned, built);
    result.components = components.size();
    const Component* largest = nullptr;
    std::int64_t second_largest = 0;
    for (const auto& entry : components) {
        const auto& component = entry.second;
        std::int64_t component_edges = 0;
        for (auto i : component.left) component_edges += offsets[i+1]-offsets[i];
        if (component_edges > result.maximum_component_edges) {
            second_largest = result.maximum_component_edges;
            result.maximum_component_edges = component_edges;
            largest = &component;
        } else {
            second_largest = std::max(second_largest, component_edges);
        }
    }
    const auto append = [&](const Component& component, std::span<const std::int64_t> selected) {
        for (std::size_t index = 0; index < selected.size(); ++index) {
            if (selected[index] < 0) throw std::logic_error("F40 assignment did not account for a left node");
            if (selected[index] >= static_cast<std::int64_t>(component.right.size())) continue;
            const auto i = component.left[index], j = component.right[selected[index]];
            const auto edge = std::lower_bound(graph.begin()+offsets[i], graph.begin()+offsets[i+1], selected[index],
                [](const Edge& value, auto position) { return value.right < position; });
            if (edge == graph.begin()+offsets[i+1] || edge->right != selected[index]) {
                throw std::logic_error("F40 optimal edge is missing from the graph");
            }
            result.selected.push_back({left[i].identity, left[i].sequence, right[j].identity, right[j].sequence, edge->weight});
        }
    };
    std::future<std::vector<std::int64_t>> primary_assignment;
    // The two sparse solves fit in the edge workspace already released after creating CSR.
    if (idle_slots && result.maximum_component_edges >= 32'000'000 && second_largest >= 8'000'000
            && idle_slots->try_acquire()) {
        const auto release = [](auto* slots) { slots->release(); };
        std::unique_ptr<std::counting_semaphore<16>, decltype(release)> permit(idle_slots, release);
        primary_assignment = std::async(std::launch::async, [&, permit = std::move(permit)]() mutable {
            auto selected = solve_component(*largest, offsets, graph, options.penalty, false);
            permit.reset();
            return selected;
        });
        if (std::getenv("SIRUI_SZSE344_TRACE_STAGES")) {
            std::osyncstream(std::clog) << "SZSE344_F40_ASSIGNMENT_WORKERS 2 " << result.maximum_component_edges
                << ' ' << second_largest << std::endl;
        }
    }
    const bool parallel_assignment = primary_assignment.valid();
    std::vector<std::vector<std::int64_t>> deferred(parallel_assignment ? components.size() : 0);
    std::size_t component_index = 0;
    for (const auto& [key, component] : components) {
        if (!parallel_assignment || &component != largest) {
            const auto dense = key < 0 || std::max(component.left.size(), component.right.size()) <= 128;
            auto selected = solve_component(component, offsets, graph, options.penalty, dense);
            if (parallel_assignment) deferred[component_index] = std::move(selected);
            else append(component, selected);
        }
        ++component_index;
    }
    if (parallel_assignment) {
        // Emit components in their original order before the stable match-key sort.
        component_index = 0;
        for (const auto& entry : components) {
            const auto& component = entry.second;
            if (&component == largest) deferred[component_index] = primary_assignment.get();
            append(component, deferred[component_index++]);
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
    std::vector<std::int64_t> anchors(plan.orders.size(), -1);
    std::unordered_map<std::int64_t, Position> owner;
    for (std::size_t i = 0; i < plan.orders.size(); ++i) {
        const auto& order = plan.orders[i];
        const auto& event = events[order.event];
        const bool projected = order.terminal || order.visibility == Visibility::immediate_no_residual;
        if (event.timestamp >= start && (!projected || order.initial_quantity > 0)) {
            owner.emplace(event.id, static_cast<Position>(i));
            anchors[i] = event.timestamp;
        }
    }
    struct Path {
        std::vector<Position> nodes;
        std::vector<double> strengths;
        std::int64_t end = -1;
    };
    std::vector<Position> parent(plan.orders.size());
    std::iota(parent.begin(), parent.end(), 0);
    std::vector<std::size_t> incoming(parent.size()), outgoing(parent.size());
    for (const auto& edge : matching.selected) {
        const auto from = owner.at(episodes[edge.episode_id].order_id);
        const auto to = owner.at(edge.replacement_order_id);
        const auto a = root(parent, from), b = root(parent, to);
        parent[std::max(a, b)] = std::min(a, b);
        ++incoming[to];
        ++outgoing[from];
    }
    std::unordered_map<Position, Path> paths;
    for (const auto& edge : matching.selected) {
        const auto from = owner.at(episodes[edge.episode_id].order_id);
        const auto to = owner.at(edge.replacement_order_id);
        auto& path = paths[root(parent, from)];
        path.strengths.push_back(edge.weight);
        path.end = std::max(path.end, anchors[to]);
    }
    for (std::size_t i = 0; i < parent.size(); ++i) {
        if (incoming[i] || outgoing[i]) {
            paths.at(root(parent, static_cast<Position>(i))).nodes.push_back(static_cast<Position>(i));
        }
    }
    OpeningF40Factors result{static_cast<std::int64_t>(owner.size()), 0, {}};
    std::vector<double> scores(parent.size());
    for (auto& entry : paths) {
        auto& path = entry.second;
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
