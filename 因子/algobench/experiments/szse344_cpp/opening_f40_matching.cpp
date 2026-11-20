#include "opening_f40_matching.hpp"

#include "rectangular_lsap.h"

#include <algorithm>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <tuple>
#include <unordered_map>

extern "C" int pair_sparse_assignment(std::int64_t rows, std::int64_t columns, std::int64_t edges,
    const std::int64_t* offsets, const std::int64_t* indices, const double* costs, std::int64_t* selected) noexcept;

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
            throw std::runtime_error("F40 dense assignment failed");
        }
        for (std::int64_t row = 0; row < rows; ++row) {
            if (row_order[row] != row) throw std::logic_error("F40 dense row axis differs");
        }
        return solution;
    }
    std::vector<std::int64_t> objective_offsets(rows+1), indices;
    std::vector<double> costs;
    std::int64_t edge_count = rows;
    for (auto left : component.left) edge_count += offsets[left+1]-offsets[left];
    indices.reserve(edge_count);
    costs.reserve(edge_count);
    for (std::int64_t row = 0; row < rows; ++row) {
        auto left = component.left[row];
        for (auto edge = offsets[left]; edge < offsets[left+1]; ++edge) {
            indices.push_back(graph[edge].right);
            costs.push_back(-(graph[edge].weight-penalty));
        }
        indices.push_back(actual_columns+row);
        costs.push_back(-std::numeric_limits<double>::denorm_min());
        objective_offsets[row+1] = indices.size();
    }
    if (pair_sparse_assignment(rows, columns, edge_count, objective_offsets.data(),
            indices.data(), costs.data(), solution.data())) {
        throw std::runtime_error("F40 sparse assignment failed");
    }
    return solution;
}
}  // namespace

F40Matching match_f40_opening(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const F40Episode> episodes, const F40CandidateOptions& options, std::int64_t graph_budget_bytes) {
    if (graph_budget_bytes <= 0) throw std::invalid_argument("F40 graph requires a positive byte budget");
    constexpr std::int64_t edge_bytes = sizeof(Edge) + sizeof(std::int64_t) + sizeof(double);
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
    std::vector<Position> episodes_to_left(left.size()), parent(left.size()+right.size());
    std::unordered_map<std::int64_t, Position> orders_to_right;
    orders_to_right.reserve(right.size());
    for (std::size_t i = 0; i < left.size(); ++i) episodes_to_left[left[i].identity] = static_cast<Position>(i);
    for (std::size_t i = 0; i < right.size(); ++i) orders_to_right.emplace(right[i].identity, static_cast<Position>(i));
    std::iota(parent.begin(), parent.end(), 0);
    std::vector<std::int64_t> degrees(left.size()+right.size());
    auto scans = visit_f40_candidates(events, plan, day, episodes, options, [&](Side, const F40Candidate& row) {
        const auto i = episodes_to_left[row.episode_id];
        const auto j = left_count+orders_to_right.at(row.replacement_order_id);
        ++degrees[i];
        ++degrees[j];
        const auto a = root(parent, i), b = root(parent, j);
        parent[std::max(a,b)] = std::min(a,b);
    });
    const auto edge_count = scans[0].positive + scans[1].positive;
    F40Matching result{scans, {}, 0, 0};
    if (!edge_count) return result;
    if (edge_count > (graph_budget_bytes-static_cast<std::int64_t>(parent.size())*node_bytes)/edge_bytes) {
        throw std::runtime_error("F40 graph and assignment workspace exceed the recorded byte budget");
    }
    std::array<std::array<std::size_t, 2>, 2> active{};
    for (Position i = 0; i < static_cast<Position>(parent.size()); ++i) {
        if (!degrees[i]) continue;
        const auto side = (i < left_count ? left[i].side : right[i-left_count].side) == Side::buy ? 0 : 1;
        ++active[side][i < left_count ? 0 : 1];
    }
    const std::array whole_side_dense{std::max(active[0][0], active[0][1]) <= 256,
                                     std::max(active[1][0], active[1][1]) <= 256};
    std::unordered_map<Position, Component> components;
    std::vector<Position> local_right(right.size(), -1);
    for (Position i = 0; i < static_cast<Position>(parent.size()); ++i) {
        if (!degrees[i]) continue;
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
    std::partial_sum(degrees.begin(), degrees.begin()+left.size(), offsets.begin()+1);
    std::vector<std::int64_t> cursor(offsets.begin(), offsets.end()-1);
    std::vector<Edge> graph(edge_count);
    const auto replayed = visit_f40_candidates(events, plan, day, episodes, options, [&](Side, const F40Candidate& row) {
        const auto i = episodes_to_left[row.episode_id];
        const auto j = local_right[orders_to_right.at(row.replacement_order_id)];
        auto& at = cursor[i];
        if (j < 0 || at >= offsets[i+1] || (at > offsets[i] && graph[at-1].right >= j)) {
            throw std::logic_error("F40 CSR coverage or edge order differs during replay");
        }
        graph[at++] = {row.weight, j};
    });
    for (std::size_t side = 0; side < scans.size(); ++side) {
        if (scans[side].eligible != replayed[side].eligible || scans[side].positive != replayed[side].positive) {
            throw std::logic_error("F40 CSR replay counts differ");
        }
    }
    if (!std::equal(cursor.begin(), cursor.end(), offsets.begin()+1)) {
        throw std::logic_error("F40 CSR replay left rows are incomplete");
    }
    result.components = components.size();
    for (const auto& [key, component] : components) {
        const auto dense = key < 0 || std::max(component.left.size(), component.right.size()) <= 128;
        std::int64_t component_edges = 0;
        for (auto i : component.left) component_edges += offsets[i+1]-offsets[i];
        result.maximum_component_edges = std::max(result.maximum_component_edges, component_edges);
        const auto selected = solve_component(component, offsets, graph, options.penalty, dense);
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
    }
    std::stable_sort(result.selected.begin(), result.selected.end(), [](const auto& a, const auto& b) {
        return std::tie(a.episode_end_seq, a.replacement_submit_seq, a.replacement_order_id)
             < std::tie(b.episode_end_seq, b.replacement_submit_seq, b.replacement_order_id);
    });
    return result;
}

}  // namespace szse344
