#include "calibration.hpp"
#include "graph_pool.hpp"
#include "opening_f40_matching.hpp"
#include "kernels/f40_assignment/f40_assignment_v1.hpp"
#include "opening_cpp/opening_assignment.hpp"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <limits>
#include <numeric>
#include <tuple>

namespace szse_calibration {
Json StageParameters::json(const Scales& scales) const {
    return {{"theta_wall_seconds", scales.wall}, {"theta_events", scales.events},
            {"theta_qty", scales.quantity}, {"theta_price_ticks", scales.price},
            {"theta_bbo_ticks", scales.bbo}, {"theta_marketability_ticks", scales.marketability},
            {"p", 1.0}, {"f40_episode_wall_seconds", episode_wall}, {"f40_episode_event_gap", episode_gap},
            {"f40_search_wall_seconds", search_wall}, {"f40_search_event_gap", search_gap},
            {"f40_price_upper_ticks", static_cast<std::int64_t>(maximum_price)}, {"lambda40", penalty}};
}

StageParameters StageParameters::from_json(const Json& fields) {
    StageParameters result;
    result.episode_wall = fields.at("f40_episode_wall_seconds").get<double>();
    result.search_wall = fields.at("f40_search_wall_seconds").get<double>();
    result.maximum_price = fields.at("f40_price_upper_ticks").get<double>();
    result.penalty = fields.at("lambda40").get<double>();
    result.episode_gap = fields.at("f40_episode_event_gap").get<std::int64_t>();
    result.search_gap = fields.at("f40_search_event_gap").get<std::int64_t>();
    if (result.episode_wall < 0 || result.episode_wall > 300 || result.search_wall < 0 || result.search_wall > 300
        || result.maximum_price <= 0 || result.maximum_price > INT32_MAX || result.penalty < 0 || result.penalty >= 1
        || result.episode_gap < 0 || result.search_gap < 0)
        throw std::invalid_argument("invalid frozen F40 stage parameters");
    return result;
}

namespace {
// The public matcher takes ownership of its scan. Keep the stock-level
// adapter local so calibration can collect cost support on the same tiles.
// Edge staging, compaction and both assignment solvers are shared.
using opening_cpp::OpeningWorkerLease;
using namespace szse344;
using Position = std::int32_t;

struct Node {
    std::int64_t time, sequence, order_id, identity;
    Side side;
    std::size_t slot;
};

struct Component {
    std::vector<Position> left, right;
    bool whole_dense = false, certified = false;

    bool dense() const { return whole_dense || std::max(left.size(), right.size()) <= 128; }
};

struct RowMaximum {
    double best = 0., next = 0.;
    Position column = -1;

    void add(Position rank, double weight) {
        if (weight > best) {
            next = best;
            best = weight;
            column = rank;
        } else {
            next = std::max(next, weight);
        }
    }
};

struct F40ReservationContended {};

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

F40Matching match_and_collect_cost(const StockDay& day, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, std::int64_t graph_budget_bytes, WorkerSlots* idle_slots,
    Values& best, std::int64_t& cost_positive, GraphPool::Lease& reservation, std::uint64_t initial_bytes) {
    const auto& events = day.events;
    const auto& plan = day.replay;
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
    const auto axis_bytes = static_cast<std::int64_t>(left.size()+right.size())*node_bytes;
    const auto edge_limit = (graph_budget_bytes-axis_bytes)/edge_bytes;
    const bool summarize = edge_limit >= f40_assignment::parallel_priced_threshold;
    std::vector<RowMaximum> maxima(summarize ? left_count : 0);
    std::vector<Position> episodes_to_left(left.size()), parent(left.size()+right.size());
    for (std::size_t i = 0; i < left.size(); ++i) episodes_to_left[left[i].identity] = static_cast<Position>(i);
    std::vector<Position> order_positions(plan.orders.size(), -1);
    for (std::size_t i = 0; i < right.size(); ++i) order_positions[right[i].slot] = static_cast<Position>(i);
    std::iota(parent.begin(), parent.end(), 0);
    std::optional<f40_assignment::CsrBuilderV1> builder;
    std::array<std::optional<f40_assignment::ChunkedCsrBuilderV2>, 2> chunk_builders;
    struct WorkerDsu {
        std::vector<Position> parent;
        Position current_left = -1, current_root = -1;
    };
    std::vector<WorkerDsu> worker_dsus;
    std::atomic<std::int64_t> global_edges{0};
    std::atomic<std::uint64_t> admitted_bytes{initial_bytes};
    const auto admit = [&](const F40ScoredTile& tile) {
        const auto kept = std::count_if(tile.weights.begin(), tile.weights.end(),
            [&](double weight) { return weight > options.penalty; });
        if (!kept) return;
        const auto total = global_edges.fetch_add(kept, std::memory_order_relaxed) + kept;
        if (total > edge_limit) throw std::runtime_error("F40 graph exceeds the recorded edge budget");
        // The scorer makes at most 65 chunks and each partially filled
        // staging page costs at most 192 KiB.
        constexpr std::uint64_t staging_headroom = 16ULL << 20;
        const auto required = std::min<std::uint64_t>(graph_budget_bytes,
            static_cast<std::uint64_t>(axis_bytes + total * edge_bytes) + staging_headroom);
        auto current = admitted_bytes.load(std::memory_order_relaxed);
        if (required <= current) return;
        const auto next = std::min<std::uint64_t>(graph_budget_bytes,
            (required + minimum_graph_bytes - 1) / minimum_graph_bytes * minimum_graph_bytes);
        if (!reservation.try_grow(next)) throw F40ReservationContended{};
        while (current < next && !admitted_bytes.compare_exchange_weak(current, next, std::memory_order_relaxed)) {}
    };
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
    std::vector<std::array<std::int64_t, 2>> positives;
    auto cost_options = options;
    cost_options.penalty = std::numeric_limits<double>::denorm_min();
    auto scans = visit_f40_scored_tiles(events, plan, day.midnight, episodes, cost_options, idle_slots,
        [&](std::size_t workers, std::size_t chunk_count) {
            positives.resize(workers);
            if (workers > 1) {
                chunk_builders[0].emplace(left_count, chunk_count);
                if (summarize) chunk_builders[1].emplace(left_count, chunk_count);
                worker_dsus.resize(workers);
            } else {
                builder.emplace(left_count, edge_limit);
            }
        },
        [&](std::size_t worker_id, std::size_t chunk_id, Side side, const F40ScoredTile& tile) {
            const auto side_index = side == Side::buy ? 0 : 1;
            auto& chunk_builder = chunk_builders[summarize ? side_index : 0];
            admit(tile);
            // Score at the cost threshold. The match-only numerical bounds
            // cannot discard any weight above the actual matching penalty.
            const auto visit = [&](const auto& append) {
                std::int64_t kept = 0;
                tile.visit_positive([&](std::size_t episode, std::size_t order, double weight) {
                    best[episode] = std::max(best[episode], weight);
                    if (weight <= options.penalty) return;
                    const auto row = episodes_to_left[episode], column = order_positions[order];
                    if (summarize) maxima[row].add(column, weight);
                    append(row, column, weight);
                    ++kept;
                });
                positives[worker_id][side_index] += kept;
            };
            if (!chunk_builder) {
                visit([&](Position row, Position rank, double weight) {
                    builder->append(row, rank, weight);
                    union_edge(parent, current_left, current_root, row, left_count + rank);
                });
                return;
            }
            auto& dsu = worker_dsus[worker_id];
            if (dsu.parent.empty()) {
                dsu.parent.resize(parent.size());
                std::iota(dsu.parent.begin(), dsu.parent.end(), 0);
            }
            visit([&](Position row, Position rank, double weight) {
                chunk_builder->append(chunk_id, row, rank, weight);
                union_edge(dsu.parent, dsu.current_left, dsu.current_root, row, left_count + rank);
            });
        });
    cost_positive = scans[0].positive + scans[1].positive;
    scans[0].positive = scans[1].positive = 0;
    for (const auto& counts : positives) {
        scans[0].positive += counts[0];
        scans[1].positive += counts[1];
    }
    if (chunk_builders[0]) {
        for (auto& dsu : worker_dsus) {
            if (dsu.parent.empty()) continue;
            for (Position node = 0; node < static_cast<Position>(parent.size()); ++node) {
                const auto p = dsu.parent[node];
                if (p == node) continue;
                const auto a = root(parent, node), b = root(parent, p);
                if (a != b) parent[std::max(a, b)] = std::min(a, b);
            }
        }
        std::vector<WorkerDsu>().swap(worker_dsus);
    }
    const auto stored_edges = chunk_builders[0]
        ? chunk_builders[0]->index_rows() + (summarize ? chunk_builders[1]->index_rows() : 0)
        : builder ? builder->size() : 0;
    const auto edge_count = scans[0].positive + scans[1].positive;
    F40Matching result{scans, {}, 0, 0};
    if (!edge_count) return result;
    if (edge_count != stored_edges) throw std::logic_error("F40 candidate and positive graph counts differ");
    const auto side_of = [&](Position row) { return left[row].side == Side::buy ? 0U : 1U; };
    const auto degree = [&](Position row) {
        return chunk_builders[0] ? chunk_builders[summarize ? side_of(row) : 0]->degree(row) : builder->degree(row);
    };
    const auto active_node = [&](Position i) {
        // A connected right node always has a smaller left node as an ancestor.
        return i < left_count ? degree(i) != 0 : parent[i] != i;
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
    std::vector<f40_assignment::Csr> graphs(components.size());
    std::vector<std::int64_t> component_edges(components.size());
    std::array<bool, 2> needs_csr{};
    std::vector<bool> used(summarize ? right.size() : 0);
    for (std::size_t i = 0; i < components.size(); ++i) {
        auto& component = components[i];
        for (auto row : component.left) component_edges[i] += degree(row);
        const auto side = summarize ? side_of(component.left.front()) : 0U;
        result.maximum_component_edges = std::max(result.maximum_component_edges, component_edges[i]);
        // Compare the rounded assignment objectives, including the private
        // dummy. A column belongs to one component even if certification fails.
        component.certified = summarize && !component.dense() &&
            std::ranges::all_of(component.left, [&](Position row) {
                const auto [weight, runner_up, column] = maxima[row];
                if (column < 0 || used[column] || !(weight - options.penalty >
                        std::max(runner_up - options.penalty, std::numeric_limits<double>::denorm_min()))) return false;
                used[column] = true;
                return true;
            });
        needs_csr[side] |= !component.certified;
    }
    if (chunk_builders[0]) {
        for (unsigned side = 0; side < chunk_builders.size(); ++side)
            if (!needs_csr[side]) chunk_builders[side].reset();
        for (unsigned side = 0; side < chunk_builders.size(); ++side) {
            auto& stage = chunk_builders[side];
            if (!stage) continue;
            std::vector<f40_assignment::ChunkedCsrBuilderV2::ComponentRows> rows;
            std::vector<std::size_t> indices;
            for (std::size_t i = 0; i < components.size(); ++i) {
                const auto& component = components[i];
                if (summarize && side_of(component.left.front()) != side) continue;
                rows.push_back({component.left, !component.dense() && !component.certified &&
                    component_edges[i] >= f40_assignment::reverse_threshold});
                indices.push_back(i);
            }
            auto compacted = stage->compact(rows, local_right, idle_slots);
            for (std::size_t i = 0; i < indices.size(); ++i) graphs[indices[i]] = std::move(compacted[i]);
            stage.reset();
        }
    } else {
        for (std::size_t i = 0; i < components.size(); ++i) {
            const auto& component = components[i];
            if (component.certified) continue;
            const OpeningWorkerLease workers(idle_slots,
                component_edges[i] >= f40_assignment::reverse_threshold ? f40_assignment::maximum_workers - 1 : 0);
            graphs[i] = builder->compact(component.left, local_right, workers.count());
        }
        builder.reset();
    }
    // Staging has been destroyed. Keep enough room for CSR and the solver,
    // charging only edges in components that still have a graph.
    std::uint64_t retained_edges = 0;
    for (const auto& graph : graphs) {
        const auto offsets = graph.view().offsets;
        if (!offsets.empty()) retained_edges += offsets.back();
    }
    reservation.shrink(std::max(minimum_graph_bytes,
        static_cast<std::uint64_t>(axis_bytes) + edge_bytes * retained_edges));
    for (std::size_t index = 0; index < components.size(); ++index) {
        const auto& component = components[index];
        const auto push = [&](Position row, Position column, double weight) {
            const auto& source = left[row];
            const auto& target = right[column];
            result.selected.push_back({source.identity, source.sequence, target.identity, target.sequence,
                weight, target.slot});
        };
        if (component.certified) {
            for (auto row : component.left) {
                const auto& maximum = maxima[row];
                push(row, maximum.column, maximum.best);
            }
            continue;
        }
        const auto graph = graphs[index].view();
        const auto rows = static_cast<std::int64_t>(component.left.size());
        const auto columns = static_cast<std::int64_t>(component.right.size());
        std::vector<std::int64_t> selected(rows, -1);
        if (component.dense()) {
            opening_cpp::solve_opening_dense(selected, columns, [&](auto row, auto costs) {
                for (auto edge = graph.offsets[row]; edge < graph.offsets[row+1]; ++edge) {
                    costs[graph.columns[edge]] = graph.weights[edge]-options.penalty;
                }
            }, "dense assignment failed", "dense assignment row axis differs");
        } else if (!graphs[index].select_unique_row_maxima(columns, options.penalty, selected)) {
            const OpeningWorkerLease workers(idle_slots,
                graph.offsets.back() >= f40_assignment::parallel_priced_threshold ? f40_assignment::maximum_workers - 1 : 0);
            f40_assignment::solve_v1(graph, columns, options.penalty, selected, workers.count());
        }
        for (std::size_t row = 0; row < selected.size(); ++row) {
            const auto column = selected[row];
            if (column < 0) throw std::logic_error("F40 assignment did not account for a left node");
            if (column >= columns) continue;
            const auto last = graph.columns.begin()+graph.offsets[row+1];
            const auto edge = std::lower_bound(graph.columns.begin()+graph.offsets[row], last, column);
            if (edge == last || *edge != column) {
                throw std::logic_error("F40 optimal edge is missing from the graph");
            }
            push(component.left[row], component.right[column], graph.weights[edge-graph.columns.begin()]);
        }
    }
    std::stable_sort(result.selected.begin(), result.selected.end(), [](const auto& a, const auto& b) {
        return std::tie(a.episode_end_seq, a.replacement_submit_seq, a.replacement_order_id)
             < std::tie(b.episode_end_seq, b.replacement_submit_seq, b.replacement_order_id);
    });
    return result;
}

Observations episode_support(std::span<const szse344::F40Episode> passive) {
    Observations result{{"episode_wall_seconds", {}}, {"episode_event_gate", {}}};
    for (std::size_t i = 1; i < passive.size(); ++i) {
        const auto& a = passive[i - 1];
        const auto& b = passive[i];
        if (a.order_id == b.order_id && a.price == b.price) {
            result.at("episode_wall_seconds").push_back(static_cast<double>(b.end_time - a.end_time) / 1e9);
            result.at("episode_event_gate").push_back(static_cast<double>(b.end_sequence - a.end_sequence));
        }
    }
    return result;
}

Observations anchor_support(const StockDay& day, std::span<const szse344::F40Episode> episodes) {
    using namespace szse344;
    Observations result{{"search_wall_seconds", {}}, {"search_event_gate", {}}, {"price_upper_ticks", {}}};
    std::array<std::vector<const Event*>, 2> orders;
    for (const auto& order : day.replay.orders) {
        const auto& event = day.events[order.event];
        if (event.timestamp < day.midnight + opening || order.type != OrderType::limit
            || event.price <= 0 || (projects_opening_quantity(order) && order.initial_quantity <= 0)) continue;
        orders[order.side == Side::buy ? 0 : 1].push_back(&event);
    }
    for (auto& side : orders) {
        std::sort(side.begin(), side.end(), [](const Event* a, const Event* b) {
            return std::tie(a->timestamp, a->sequence, a->id) < std::tie(b->timestamp, b->sequence, b->id);
        });
    }
    for (const auto& episode : episodes) {
        const auto& side = orders[episode.side == Side::buy ? 0 : 1];
        const auto begin = std::upper_bound(side.begin(), side.end(), episode.end_time,
            [](std::int64_t timestamp, const Event* event) { return timestamp < event->timestamp; });
        const auto next = std::find_if(begin, side.end(), [&](const Event* event) {
            return event->sequence > episode.end_sequence;
        });
        if (next == side.end()) continue;
        const auto& event = **next;
        result.at("search_wall_seconds").push_back(static_cast<double>(event.timestamp - episode.end_time) / 1e9);
        result.at("search_event_gate").push_back(static_cast<double>(event.sequence - episode.end_sequence));
        result.at("price_upper_ticks").push_back(static_cast<double>(std::abs(event.price - episode.price)) / day.tick);
    }
    return result;
}

std::uint64_t candidate_edge_bound(const StockDay& day, std::span<const szse344::F40Episode> episodes,
                                   const F40CandidateOptions& options) {
    using namespace szse344;
    if (episodes.empty()) return 0;
    std::array<std::vector<const Event*>, 2> orders;
    for (const auto& order : day.replay.orders) {
        const auto& submit = day.events[order.event];
        if (order.type == OrderType::limit && submit.timestamp >= day.midnight + opening) {
            orders[order.side == Side::buy ? 0 : 1].push_back(&submit);
        }
    }
    const auto timestamp = [](const Event* event) { return event->timestamp; };
    const auto sequence = [](const Event* event) { return static_cast<double>(event->sequence); };
    std::array<bool, 2> ordered{};
    for (std::size_t i = 0; i < orders.size(); ++i) {
        auto& axis = orders[i];
        if (!std::ranges::is_sorted(axis, {}, timestamp))
            std::ranges::sort(axis, {}, timestamp);
        ordered[i] = std::ranges::is_sorted(axis, {}, sequence);
    }
    std::uint64_t edges = 0;
    const auto wall_ns = options.wall_ns;
    for (const auto& episode : episodes) {
        const auto side = episode.side == Side::buy ? 0 : 1;
        const auto& axis = orders[side];
        const auto first = std::ranges::upper_bound(axis, episode.end_time, {}, timestamp);
        const auto latest = episode.end_time > INT64_MAX - wall_ns ? INT64_MAX : episode.end_time + wall_ns;
        const auto last = std::ranges::upper_bound(first, axis.end(), latest, {}, timestamp);
        if (!ordered[side]) {
            edges += last - first;
            continue;
        }
        // The native scorer compares a rounded double sequence difference.
        // Use that same predicate to bound the reservation on monotone axes.
        const auto end_sequence = static_cast<double>(episode.end_sequence);
        const auto begin = std::ranges::upper_bound(first, last, end_sequence, {}, sequence);
        const auto end = std::partition_point(begin, last, [&](const Event* event) {
            return sequence(event) - end_sequence <= static_cast<double>(options.maximum_event_gap);
        });
        edges += end - begin;
    }
    return edges;
}
template<class Match>
F40Matching with_f40_reservation(const StockDay& day, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, GraphPool& pool, WorkerSlots* idle_slots, bool grow, const Match& match) {
    if (options.wall_ns < 0) throw std::invalid_argument("F40 search window must be nonnegative");
    const auto orders = day.replay.orders.size();
    const auto nodes = episodes.size() + orders;
    std::uint64_t edges = episodes.size() * orders;
    auto bytes = f40_reservation(pool, nodes, edges);
    try {
        if (256 * nodes + 32 * edges > minimum_graph_bytes) {
            edges = candidate_edge_bound(day, episodes, options);
            bytes = f40_reservation(pool, nodes, edges);
        }
        const auto initial = grow ? f40_reservation(pool, nodes, 0) : bytes;
        if (initial < bytes) {
            // Never block while holding a partial lease. A competing graph
            // can finish and return its allocation before the bounded retry.
            try {
                auto reserved = pool.acquire(initial, idle_slots);
                return match(bytes, reserved, initial);
            } catch (const F40ReservationContended&) {
            }
        }
        auto reserved = pool.acquire(bytes, idle_slots);
        return match(bytes, reserved, bytes);
    } catch (const std::exception& failure) {
        throw std::runtime_error(day.date + "/" + day.code + " F40 estimated_edge_upper_bound="
            + std::to_string(edges) + " graph_budget_bytes=" + std::to_string(bytes) + ": " + failure.what());
    }
}

F40CandidateOptions candidate_options(const StockDay& day, const Scales& scales,
    const StageParameters& parameters, bool cost) {
    return {static_cast<std::int64_t>(parameters.search_wall * 1e9), parameters.search_gap,
        day.tick, parameters.maximum_price, scales.wall, scales.events, scales.price, scales.quantity,
        cost ? std::numeric_limits<double>::denorm_min() : parameters.penalty};
}

Observations cost_support(const StockDay& day, std::span<const F40Episode> episodes,
    const F40CandidateOptions& options, Json& audit, WorkerSlots* idle_slots) {
    Values best(episodes.size());
    // The shared scorer assigns each episode's full row to one worker.
    const auto counts = visit_f40_scored_tiles(day.events, day.replay, day.midnight, episodes, options,
        idle_slots, {}, [&](std::size_t, std::size_t, Side, const F40ScoredTile& tile) {
            tile.visit_positive([&](std::size_t episode, std::size_t, double weight) {
                best[episode] = std::max(best[episode], weight);
            });
        });
    audit["candidates"] = counts[0].eligible + counts[1].eligible;
    audit["positive_candidates"] = counts[0].positive + counts[1].positive;
    return {{"lambda40", std::move(best)}};
}

Observations match_support(std::span<const F40Episode> episodes, const F40Matching& matching, Json& audit) {
    std::vector<PathEdge> paths;
    Json selected = Json::array();
    for (const auto& row : matching.selected) {
        const auto& episode = episodes[static_cast<std::size_t>(row.episode_id)];
        paths.push_back({episode.order_id, row.replacement_order_id, row.weight, true});
        selected.push_back(Json::array({row.episode_id, row.episode_end_seq, row.replacement_order_id,
                                       row.replacement_submit_seq, row.weight}));
    }
    auto lengths = path_support(paths, false);
    audit["candidates"] = matching.scans[0].eligible + matching.scans[1].eligible;
    audit["retained_candidates"] = matching.scans[0].positive + matching.scans[1].positive;
    audit["matches"] = selected.size();
    audit["path_count"] = lengths.size();
    audit["single_edge_paths"] = std::count(lengths.begin(), lengths.end(), 1.0);
    audit["matching_sha256"] = hash(selected);
    return {{"theta40_L", std::move(lengths)}};
}
}  // namespace

szse344::F40Matching match_f40_admitted(const StockDay& day, std::span<const szse344::F40Episode> episodes,
                                       const szse344::F40CandidateOptions& options, GraphPool& pool,
                                       WorkerSlots* idle_slots) {
    return with_f40_reservation(day, episodes, options, pool, idle_slots, false, [&](auto bytes, auto&, auto) {
        return szse344::match_f40_opening(day.events, day.replay, day.midnight, episodes, options, bytes, idle_slots);
    });
}

Observations f40_observations(const StockDay& day, const Scales& scales, const StageParameters& parameters,
                              std::string_view stage, GraphPool& pool, Json& audit, WorkerSlots* idle_slots) {
    const auto episodes = szse344::opening_f40_episodes(day.events, day.replay, day.midnight,
                                                        parameters.episode_wall, parameters.episode_gap);
    audit = {{"code", day.code}, {"episodes", episodes.size()}};
    if (stage == "episode") {
        const auto passive = szse344::opening_f40_episodes(day.events, day.replay, day.midnight, 0, 0);
        return episode_support(passive);
    }
    if (stage == "anchor") {
        audit["candidates"] = 0;
        return anchor_support(day, episodes);
    }
    const auto options = candidate_options(day, scales, parameters, stage == "cost");
    if (stage == "cost") return cost_support(day, episodes, options, audit, idle_slots);
    if (stage != "match_1") throw std::invalid_argument("unknown F40 stage");
    return match_support(episodes, match_f40_admitted(day, episodes, options, pool, idle_slots), audit);
}

std::array<Observations, 4> fixed_f40_observations(const StockDay& day, const Scales& scales,
    const std::array<StageParameters, 4>& parameters, GraphPool& pool, std::array<Json, 4>& audit,
    WorkerSlots* idle_slots, std::span<const std::uint8_t> marketable_orders) {
    struct EpisodeSet {
        double wall;
        std::int64_t gap;
        std::vector<F40Episode> episodes;
    };
    std::array<EpisodeSet, 5> sets;
    std::size_t count = 0;
    const auto episodes_for = [&](double wall, std::int64_t gap) -> const std::vector<F40Episode>& {
        for (std::size_t i = 0; i < count; ++i)
            if (sets[i].wall == wall && sets[i].gap == gap) return sets[i].episodes;
        auto& next = sets[count++];
        next = {wall, gap, opening_f40_episodes(day.events, day.replay, day.midnight, wall, gap, marketable_orders)};
        return next.episodes;
    };
    std::array<const std::vector<F40Episode>*, 4> stage_episodes;
    for (std::size_t i = 0; i < parameters.size(); ++i) {
        stage_episodes[i] = &episodes_for(parameters[i].episode_wall, parameters[i].episode_gap);
        audit[i] = {{"code", day.code}, {"episodes", stage_episodes[i]->size()}};
    }
    std::array<Observations, 4> result;
    result[0] = episode_support(episodes_for(0, 0));
    result[1] = anchor_support(day, *stage_episodes[1]);
    audit[1]["candidates"] = 0;
    const auto cost = candidate_options(day, scales, parameters[2], true);
    const auto match = candidate_options(day, scales, parameters[3], false);
    const auto& episodes = *stage_episodes[3];
    if (stage_episodes[2] != stage_episodes[3] || cost.wall_ns != match.wall_ns
        || cost.maximum_event_gap != match.maximum_event_gap || cost.maximum_price_gap != match.maximum_price_gap
        || !(match.penalty > 0.0 && match.penalty < 1.0)) {
        result[2] = cost_support(day, *stage_episodes[2], cost, audit[2], idle_slots);
        result[3] = match_support(episodes, match_f40_admitted(day, episodes, match, pool, idle_slots), audit[3]);
        return result;
    }
    Values best(episodes.size());
    std::int64_t cost_positive = 0;
    const auto matching = with_f40_reservation(day, episodes, match, pool, idle_slots, true,
        [&](auto bytes, GraphPool::Lease& reservation, auto initial) {
            std::ranges::fill(best, 0.0);
            return match_and_collect_cost(day, episodes, match, bytes, idle_slots, best, cost_positive, reservation, initial);
        });
    audit[2]["candidates"] = matching.scans[0].eligible + matching.scans[1].eligible;
    audit[2]["positive_candidates"] = cost_positive;
    result[2] = {{"lambda40", std::move(best)}};
    result[3] = match_support(episodes, matching, audit[3]);
    return result;
}
}  // namespace szse_calibration
