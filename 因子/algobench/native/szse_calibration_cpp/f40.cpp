#include "calibration.hpp"
#include "graph_pool.hpp"
#include "opening_f40_matching.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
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

std::uint64_t time_window_edges(const StockDay& day, std::span<const szse344::F40Episode> episodes,
                               std::int64_t wall_ns) {
    using namespace szse344;
    if (episodes.empty()) return 0;
    std::array<std::vector<std::int64_t>, 2> times;
    for (const auto& order : day.replay.orders) {
        const auto& submit = day.events[order.event];
        if (order.type == OrderType::limit && submit.timestamp >= day.midnight + opening)
            times[order.side == Side::buy ? 0 : 1].push_back(submit.timestamp);
    }
    for (auto& side : times) if (!std::is_sorted(side.begin(), side.end())) std::sort(side.begin(), side.end());
    std::uint64_t edges = 0;
    for (const auto& episode : episodes) {
        const auto& side = times[episode.side == Side::buy ? 0 : 1];
        const auto first = std::upper_bound(side.begin(), side.end(), episode.end_time);
        const auto latest = episode.end_time > INT64_MAX - wall_ns ? INT64_MAX : episode.end_time + wall_ns;
        edges += std::upper_bound(first, side.end(), latest) - first;
    }
    return edges;
}
}  // namespace

szse344::F40Matching match_f40_admitted(const StockDay& day, std::span<const szse344::F40Episode> episodes,
                                       const szse344::F40CandidateOptions& options, GraphPool& pool,
                                       WorkerSlots* idle_slots) {
    if (options.wall_ns < 0) throw std::invalid_argument("F40 search window must be nonnegative");
    const auto orders = day.replay.orders.size();
    const auto nodes = episodes.size() + orders;
    std::uint64_t edges = episodes.size() * orders;
    auto bytes = f40_reservation(pool, nodes, edges);
    try {
        if (256 * nodes + 32 * edges > minimum_graph_bytes) {
            edges = time_window_edges(day, episodes, options.wall_ns);
            bytes = f40_reservation(pool, nodes, edges);
        }
        const auto reserved = pool.acquire(bytes, idle_slots);
        return szse344::match_f40_opening(day.events, day.replay, day.midnight, episodes, options, bytes, idle_slots);
    } catch (const std::exception& failure) {
        throw std::runtime_error(day.date + "/" + day.code + " F40 estimated_edge_upper_bound="
            + std::to_string(edges) + " graph_budget_bytes=" + std::to_string(bytes) + ": " + failure.what());
    }
}

Observations f40_observations(const StockDay& day, const Scales& scales, const StageParameters& parameters,
                              std::string_view stage, GraphPool& pool, Json& audit,
                              WorkerSlots* idle_slots) {
    using namespace szse344;
    const auto episodes = opening_f40_episodes(day.events, day.replay, day.midnight,
                                               parameters.episode_wall, parameters.episode_gap);
    audit = {{"code", day.code}, {"episodes", episodes.size()}};
    if (stage == "episode") {
        const auto passive = opening_f40_episodes(day.events, day.replay, day.midnight, 0, 0);
        return episode_support(passive);
    }
    if (stage == "anchor") {
        audit["candidates"] = 0;
        return anchor_support(day, episodes);
    }
    const F40CandidateOptions options{static_cast<std::int64_t>(parameters.search_wall * 1e9), parameters.search_gap,
        day.tick, parameters.maximum_price, scales.wall, scales.events, scales.price, scales.quantity,
        stage == "cost" ? std::numeric_limits<double>::denorm_min() : parameters.penalty};
    if (stage == "cost") {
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
    if (stage != "match_1") throw std::invalid_argument("unknown F40 stage");
    const auto matching = match_f40_admitted(day, episodes, options, pool, idle_slots);
    std::vector<PathEdge> paths;
    Json selected = Json::array();
    for (const auto& row : matching.selected) {
        const auto& episode = episodes.at(static_cast<std::size_t>(row.episode_id));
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
}  // namespace szse_calibration
