#include "calibration.hpp"
#include "opening_f40_matching.hpp"
#include "../szse_calibration_cpp/graph_pool.hpp"

#include <cmath>
#include <numeric>

namespace sse_calibration {

Json StageParameters::json() const {
    return {{"theta_wall_seconds", scales.wall}, {"theta_events", scales.events}, {"theta_qty", scales.quantity},
        {"theta_price_ticks", scales.price}, {"theta_bbo_ticks", scales.bbo},
        {"theta_marketability_ticks", scales.marketability}, {"p", 1.0},
        {"f40_episode_wall_seconds", episode_wall}, {"f40_episode_event_gap", episode_gap},
        {"f40_search_wall_seconds", search_wall}, {"f40_search_event_gap", search_gap},
        {"f40_price_upper_ticks", static_cast<Integer>(maximum_price)}, {"lambda40", penalty}};
}

StageParameters StageParameters::from_json(const Json& value) {
    StageParameters out{Scales::from_json({
        {"theta_wall_seconds", value.at("theta_wall_seconds")}, {"theta_events", value.at("theta_events")},
        {"theta_qty", value.at("theta_qty")}, {"theta_price_ticks", value.at("theta_price_ticks")},
        {"theta_bbo_ticks", value.at("theta_bbo_ticks")}, {"theta_marketability_ticks", value.at("theta_marketability_ticks")}})};
    out.episode_wall = value.at("f40_episode_wall_seconds").get<double>();
    out.search_wall = value.at("f40_search_wall_seconds").get<double>();
    out.episode_gap = value.at("f40_episode_event_gap").get<Integer>();
    out.search_gap = value.at("f40_search_event_gap").get<Integer>();
    out.maximum_price = value.at("f40_price_upper_ticks").get<double>();
    out.penalty = value.at("lambda40").get<double>();
    if (value.at("p") != 1.0 || !(out.episode_wall > 0 && out.episode_wall <= 300)
            || !(out.search_wall > 0 && out.search_wall <= 300)
            || out.episode_gap < 0 || out.search_gap < 0 || !(out.maximum_price > 0 && out.maximum_price <= INT32_MAX)
            || !(out.penalty >= 0 && out.penalty <= 1))
        throw std::invalid_argument("invalid fixed F40 stage parameters");
    return out;
}

void StageParameters::accept(std::size_t stage, const Json& q) {
    const auto ns = [&](const char* key) { return std::ceil(q.at(key).get<double>() * 1e9) / 1e9; };
    const auto integer = [&](const char* key) { return static_cast<Integer>(std::ceil(q.at(key).get<double>())); };
    if (stage == 0) {
        episode_wall = ns("episode_wall_seconds");
        episode_gap = integer("episode_event_gate");
    } else if (stage == 1) {
        search_wall = ns("search_wall_seconds");
        search_gap = integer("search_event_gate");
        maximum_price = integer("price_upper_ticks");
    } else if (stage == 2) penalty = q.at("lambda40").get<double>();
}

namespace {
using namespace sse340;
using Axes = std::array<std::vector<std::size_t>, 2>;

std::size_t lane(Side side) { return side == Side::buy ? 0 : 1; }

Axes eligible_orders(const OpeningCandidateStock& stock) {
    Axes axes;
    for (std::size_t i = 0; i < stock.orders.size(); ++i) {
        const auto& order = stock.orders[i];
        if (order.life->count_eligible && order.life->price > 0 && order.life->quantity > 0)
            axes[lane(order.side)].push_back(i);
    }
    for (auto& axis : axes) std::sort(axis.begin(), axis.end(), [&](auto a, auto b) {
        const auto& x = *stock.orders[a].life;
        const auto& y = *stock.orders[b].life;
        return std::tie(x.submit_ts, x.submit_seq, x.order_id) < std::tie(y.submit_ts, y.submit_seq, y.order_id);
    });
    return axes;
}

}  // namespace

Integer f40_graph_reservation(const sse340::OpeningCandidateStock& stock,
        std::span<const sse340::F40Episode> episodes, const sse340::F40CandidateOptions& options,
        Integer maximum) {
    using namespace sse340;
    const auto nodes = std::ssize(episodes) + std::ssize(stock.orders);
    // Shared matcher: both sides' node arrays, scanner tiles for up to 16
    // workers, and up to two 256 x 512 dense objectives. The CSR charges
    // 12 B per retained edge and the sparse solver at most another 8 B.
    constexpr Integer scratch = 10LL << 20, node_bytes = 332, edge_bytes = 20;
    if (maximum <= scratch || nodes > (maximum - scratch) / node_bytes) return maximum;
    const auto fixed = scratch + node_bytes * nodes;
    const auto edge_limit = (maximum - fixed) / edge_bytes;
    struct Submission { Integer time; double sequence; };
    std::array<std::vector<Submission>, 2> axes;
    for (const auto& order : stock.orders)
        if ((options.public_price || order.order->has_add()) && order.life->count_eligible
                && order.life->price > 0 && order.life->quantity > 0)
            axes[lane(order.side)].push_back({order.life->submit_ts, static_cast<double>(order.life->submit_seq)});
    const auto earlier = [](const Submission& a, const Submission& b) {
        return std::tie(a.time, a.sequence) < std::tie(b.time, b.sequence);
    };
    std::array<bool, 2> ordered;
    for (std::size_t side = 0; side < axes.size(); ++side) {
        auto& axis = axes[side];
        if (!std::ranges::is_sorted(axis, earlier)) std::ranges::sort(axis, earlier);
        ordered[side] = std::ranges::is_sorted(axis, {}, &Submission::sequence);
    }
    const auto event_limit = static_cast<double>(options.maximum_event_gap);
    // Use the shared scan's relaxed log cutoff, with zero contribution
    // from price and size. The margin also covers the fused zero-penalty
    // scan, which only retains graph edges above the actual penalty.
    const auto cutoff = options.penalty > 0.0 ? 3.0 * (1.0 - std::log(options.penalty)) : INFINITY;
    Integer edges = 0;
    for (const auto& episode : episodes) {
        const auto side = lane(stock.orders[episode.order_slot].side);
        const auto& axis = axes[side];
        auto first = std::ranges::upper_bound(axis, episode.end_time, {}, &Submission::time);
        auto last = std::ranges::upper_bound(first, axis.end(), episode.end_time + options.wall_ns, {}, &Submission::time);
        const auto end_sequence = static_cast<double>(episode.end_sequence);
        if (ordered[side]) {
            first = std::ranges::upper_bound(first, last, end_sequence, {}, &Submission::sequence);
            last = std::partition_point(first, last,
                [&](const Submission& value) { return value.sequence - end_sequence <= event_limit; });
        }
        if (std::isfinite(cutoff)) {
            last = std::partition_point(first, last, [&](const Submission& value) {
                const auto wall = static_cast<double>(value.time - episode.end_time) / 1e9;
                const auto gap = ordered[side] ? value.sequence - end_sequence : 0.0;
                return 0.5 * (wall / options.wall_scale) + 0.5 * (gap / options.event_scale) <= cutoff;
            });
        }
        edges += last - first;
        if (edges > edge_limit) return maximum;
    }
    return fixed + edge_bytes * edges;
}

bool same_f40_gates(const StageParameters& a, const StageParameters& b) {
    return std::tie(a.episode_wall, a.episode_gap, a.search_wall, a.search_gap, a.maximum_price,
                    a.scales.wall, a.scales.events, a.scales.price, a.scales.quantity)
        == std::tie(b.episode_wall, b.episode_gap, b.search_wall, b.search_gap, b.maximum_price,
                    b.scales.wall, b.scales.events, b.scales.price, b.scales.quantity);
}

static Observations observe(const StockDay& day, const Evaluation& eval, const StageParameters& parameters,
                              std::size_t stage, const sse340::OpeningScoreResources& resources, Json& audit,
                              bool keep_selected, szse_calibration::GraphPool* pool = nullptr,
                              Observations* cost = nullptr, Json* cost_audit = nullptr) {
    using namespace sse340;
    const auto& stock = eval.candidates;
    const auto episodes = opening_f40_episodes(stock, parameters.episode_wall, parameters.episode_gap, true);
    audit = {{"code", day.code}, {"episodes", episodes.size()}};
    if (stage == 0) {
        const auto legs = opening_f40_episodes(stock, 0, 0, true);
        Observations out{{"episode_wall_seconds", {}}, {"episode_event_gate", {}}};
        for (std::size_t i = 1; i < legs.size(); ++i) {
            const auto& a = legs[i - 1];
            const auto& b = legs[i];
            if (a.order_slot != b.order_slot || a.price != b.price) continue;
            out.at("episode_wall_seconds").push_back(static_cast<double>(b.end_time - a.end_time) / 1e9);
            out.at("episode_event_gate").push_back(static_cast<double>(b.end_sequence - a.end_sequence));
        }
        return out;
    }
    if (stage == 1) {
        const auto columns = eligible_orders(stock);
        Observations out{{"search_wall_seconds", {}}, {"search_event_gate", {}}, {"price_upper_ticks", {}}};
        for (const auto& episode : episodes) {
            const auto& axis = columns[lane(stock.orders[episode.order_slot].side)];
            const auto after = std::upper_bound(axis.begin(), axis.end(), episode.end_time,
                [&](auto time, auto slot) { return time < stock.orders[slot].life->submit_ts; });
            const auto found = std::find_if(after, axis.end(),
                [&](auto slot) { return stock.orders[slot].life->submit_seq > episode.end_sequence; });
            if (found == axis.end()) continue;
            const auto& next = *stock.orders[*found].life;
            out.at("search_wall_seconds").push_back(static_cast<double>(next.submit_ts - episode.end_time) / 1e9);
            out.at("search_event_gate").push_back(static_cast<double>(next.submit_seq - episode.end_sequence));
            out.at("price_upper_ticks").push_back(static_cast<double>(std::abs(next.price - episode.price)) / day.tick);
        }
        audit["candidates"] = 0;
        audit["retained_candidates"] = 0;
        return out;
    }
    const auto& scales = parameters.scales;
    const F40CandidateOptions options{static_cast<Integer>(parameters.search_wall * 1e9), parameters.search_gap,
        parameters.maximum_price, scales.wall, scales.events, scales.price, scales.quantity,
        stage == 2 ? 0.0 : parameters.penalty, static_cast<double>(day.tick), true};
    if (stage == 2) {
        const auto columns = eligible_orders(stock);
        Axes rows;
        for (std::size_t i = 0; i < episodes.size(); ++i) rows[lane(stock.orders[episodes[i].order_slot].side)].push_back(i);
        Values best(episodes.size(), 0.0);
        Integer eligible = 0;
        for (std::size_t side = 0; side < 2; ++side) {
            const auto row_count = rows[side].size();
            const auto bytes_per_worker = row_count * sizeof(double) + (512ULL << 10);
            const auto limit = std::clamp<std::uint64_t>(resources.graph_budget_bytes / bytes_per_worker, 1, 16);
            std::vector<Values> partial;
            const auto scan = visit_f40_positions_parallel(stock, episodes, rows[side], columns[side], options,
                resources.idle_slots, limit, [&](int workers, std::size_t) {
                    if (workers > 1) partial.assign(workers, Values(row_count));
                }, [&](int worker, std::size_t, auto indices, auto, auto scores) {
                    for (std::size_t i = 0; i < scores.size(); ++i) {
                        auto& maximum = partial.empty() ? best[rows[side][indices[i]]] : partial[worker][indices[i]];
                        maximum = std::max(maximum, scores[i]);
                    }
                });
            for (const auto& lane : partial)
                for (std::size_t i = 0; i < lane.size(); ++i)
                    best[rows[side][i]] = std::max(best[rows[side][i]], lane[i]);
            eligible += scan.eligible;
        }
        audit["candidates"] = eligible;
        audit["retained_candidates"] = std::ranges::count_if(best, [](double x) { return x > 0; });
        return {{"lambda40", std::move(best)}};
    }
    if (stage != 3) throw std::logic_error("unknown F40 stage");
    Values maxima(cost ? episodes.size() : 0);
    const auto match = [&](Integer bytes) {
        return match_f40_opening_with_cost(stock, episodes, options, bytes, resources.idle_slots, maxima);
    };
    const auto matching = [&] {
        if (episodes.empty()) return F40Matching{};
        if (!pool) return match(resources.graph_budget_bytes);
        const auto limit = static_cast<Integer>(pool->stock_limit());
        const auto bytes = f40_graph_reservation(stock, episodes, options, limit);
        const auto admitted = [&](Integer size) {
            const auto lease = pool->acquire(size, resources.idle_slots);
            return match(size);
        };
        try {
            return admitted(bytes);
        } catch (const OpeningBudgetExceeded&) {
            if (bytes == limit) throw;
            // The bounded matcher returned all graph storage. Retry against
            // the configured limit if its workspace model changes.
            std::ranges::fill(maxima, 0.0);
            return admitted(limit);
        }
    }();
    if (cost) {
        *cost_audit = {{"code", day.code}, {"episodes", episodes.size()},
            {"candidates", matching.scans[0].eligible + matching.scans[1].eligible},
            {"retained_candidates", std::ranges::count_if(maxima, [](double value) { return value > 0.0; })}};
        *cost = {{"lambda40", std::move(maxima)}};
    }
    std::vector<PathEdge> paths;
    paths.reserve(matching.selected.size());
    Json selected = Json::array();
    for (const auto& edge : matching.selected) {
        const auto& source = episodes[edge.episode];
        const auto& next = *stock.orders[edge.replacement].life;
        paths.push_back({stock.orders[source.order_slot].life->order_id, next.order_id, edge.weight, true});
        selected.push_back(Json::array({edge.episode, source.end_sequence, next.order_id, next.submit_seq, edge.weight}));
    }
    auto lengths = path_support(paths, false);
    audit["candidates"] = matching.scans[0].eligible + matching.scans[1].eligible;
    audit["retained_candidates"] = matching.scans[0].positive + matching.scans[1].positive;
    audit["matches"] = selected.size();
    audit["path_count"] = lengths.size();
    audit["single_edge_paths"] = std::ranges::count(lengths, 1.0);
    const auto simple_path_edges = std::accumulate(lengths.begin(), lengths.end(), Integer{0});
    audit["simple_path_edges"] = simple_path_edges;
    audit["nonzero_orders"] = simple_path_edges + lengths.size();
    audit["matching_sha256"] = hash(selected);
    if (keep_selected) audit["selected"] = std::move(selected);
    return {{"theta40_L", std::move(lengths)}};
}

Observations f40_observations(const StockDay& day, const Evaluation& eval, const StageParameters& parameters,
        std::size_t stage, const sse340::OpeningScoreResources& resources, Json& audit, bool selected) {
    return observe(day, eval, parameters, stage, resources, audit, selected);
}

Observations admitted_f40_observations(const StockDay& day, const Evaluation& eval,
        const StageParameters& parameters, szse_calibration::GraphPool& pool, sse340::OpeningWorkerSlots* slots,
        Json& audit, bool selected, Observations* cost, Json* cost_audit) {
    return observe(day, eval, parameters, 3, {0, slots}, audit, selected, &pool, cost, cost_audit);
}

}  // namespace sse_calibration
