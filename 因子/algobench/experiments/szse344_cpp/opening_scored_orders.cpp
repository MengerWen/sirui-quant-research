#include "opening_scored_orders.hpp"

#include <cmath>
#include <stdexcept>
#include <unordered_map>

namespace szse344 {
namespace {
constexpr std::size_t cancel_begin = 0, repost_begin = 7, aggressive_begin = 20, chain_begin = 22,
    iceberg_begin = 35, response_begin = 36;
constexpr std::int64_t open = (9 * 3600 + 30 * 60) * 1000000000LL;
constexpr std::uint64_t all_columns = (1ULL << opening_scored_order_columns.size()) - 1;
}  // namespace

std::vector<OpeningScoredOrder> opening_scored_orders(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const OpeningScoredOrderOptions& options) {
    std::vector<OpeningScoredOrder> rows;
    std::unordered_map<std::int64_t, std::size_t> by_id;
    for (const auto& order : plan.orders) {
        const auto& event = events[order.event];
        if (event.timestamp >= day + open && is_observable_opening_event(event, order)) {
            if (!by_id.emplace(event.id, rows.size()).second) throw std::logic_error("duplicate visible opening order");
            rows.push_back({event.id, order.side, 0, {}});
        }
    }
    std::vector<std::uint64_t> received(rows.size());
    const auto sink = [&](std::size_t offset, std::size_t count) -> OpeningOrderScoreSink {
        return [&, offset, count](std::int64_t order, std::size_t factor, double value, bool observed) {
            if (factor >= count || !std::isfinite(value) || value < 0.0 || value > 1.0 || (!observed && value != 0.0)) {
                throw std::logic_error("invalid order scorer contribution");
            }
            const auto position = by_id.at(order);
            const auto column = offset + factor;
            const auto mask = 1ULL << column;
            if (received[position] & mask) throw std::logic_error("duplicate order scorer contribution");
            received[position] |= mask;
            rows[position].contributions[column] = value;
            if (observed) rows[position].observed |= mask;
        };
    };

    opening_cancel_lifecycle_factors(events, plan, day, options.cancellation, sink(cancel_begin, repost_begin - cancel_begin));
    opening_repost_factors(events, plan, day, options.candidate, options.repost, options.refresh_ticks, options.repost_price_ticks,
        options.priority_price_ticks, options.priority_queue, sink(repost_begin, aggressive_begin - repost_begin));
    opening_aggressive_factors(events, plan, day, options.aggressive, sink(aggressive_begin, chain_begin - aggressive_begin));
    {
        const auto winners = match_opening_candidates(events, plan, day, options.candidate, options.scoring, &options.impact_response);
        opening_chain_factors(events, plan, day, winners, options.chain, sink(chain_begin, iceberg_begin - chain_begin));
    }
    {
        const auto episodes = opening_f40_episodes(events, plan, day, options.episode_wall, options.episode_event_gate);
        const auto matching = match_f40_opening(events, plan, day, episodes, options.iceberg, options.iceberg_graph_budget);
        score_f40_opening(events, plan, day, episodes, matching, options.iceberg_length, options.chain.horizon_ns,
            sink(iceberg_begin, response_begin - iceberg_begin));
    }
    opening_impact_responses(events, plan, day, options.candidate, options.impact_scoring, options.impact_response,
        {}, sink(response_begin, impact_response_factors));
    for (auto mask : received) {
        if (mask != all_columns) throw std::logic_error("incomplete order scorer contribution");
    }
    return rows;
}

}  // namespace szse344
