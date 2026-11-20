#include "opening_scored_orders.hpp"
#include "opening_window_states.hpp"
#include "score_probe.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <unordered_map>

namespace szse344 {
namespace {
constexpr std::size_t cancel_begin = 0, repost_begin = 7, aggressive_begin = 20, chain_begin = 22,
    iceberg_begin = 35, response_begin = 36, bbo_begin = 42, templates_begin = opening_base_order_columns.size();
constexpr std::int64_t open = (9 * 3600 + 30 * 60) * 1000000000LL;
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
    std::vector<decltype(OpeningScoredOrder::observed)> received(rows.size());
    const auto sink = [&](std::size_t offset, std::size_t count) -> OpeningOrderScoreSink {
        return [&, offset, count](std::int64_t order, std::size_t factor, double value, bool observed) {
            if (factor >= count || !std::isfinite(value) || value < 0.0 || value > 1.0 || (!observed && value != 0.0)) {
                throw std::logic_error("invalid order scorer contribution");
            }
            const auto position = by_id.at(order);
            const auto column = offset + factor;
            if (received[position].test(column)) throw std::logic_error("duplicate order scorer contribution");
            received[position].set(column);
            rows[position].contributions[column] = value;
            if (observed) rows[position].observed.set(column);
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
    const auto residual = options.repost.last(signature_bytes);
    opening_bbo_matches(events, plan, day, options.candidate, residual, options.impact_response,
        options.bbo_penalty, options.chain.horizon_ns, sink(bbo_begin, templates_begin - bbo_begin));
    opening_response_templates(events, plan, day, options.candidate, residual, options.templates,
        sink(templates_begin, opening_template_columns.size()));
    for (const auto& mask : received) {
        if (!mask.all()) throw std::logic_error("incomplete order scorer contribution");
    }
    return rows;
}

std::vector<MechanismRow> opening_mechanisms(std::span<const OpeningScoredOrder> orders) {
    // F02 and the 3-second F04 are published base columns outside the 63-member union.
    constexpr int pick_family[] = {-1, 0, 0, -1, 0, 0, 0};
    std::vector<MechanismRow> output;
    output.reserve(orders.size());
    for (const auto& order : orders) {
        MechanismRow row{};
        for (std::size_t i = 0; i < order.contributions.size(); ++i) {
            const int family = i < repost_begin ? pick_family[i] : (i < aggressive_begin || i == 34) ? 1
                : i < response_begin ? 2 : 3;
            if (family < 0 || !order.observed.test(i)) continue;
            row.family[family] = std::max(row.family[family], order.contributions[i]);
            row.observed.set(family);
        }
        output.push_back(row);
    }
    return output;
}

#ifdef SZSE344_OPENING_PHASE
ProxyColumns reduce_opening_proxies(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const OpeningScoredOrder> orders, const OpeningContextOptions& context_options, double lambda_rv) {
    const auto mechanisms = opening_mechanisms(orders);
    const auto contexts = build_opening_order_contexts(events, plan, day, context_options);
    const auto windows = opening_window_states(events, plan, day, context_options.tick, lambda_rv);
    if (orders.size() != contexts.size()) throw std::logic_error("opening context axis size differs from scored orders");
    ProxyColumns result{};
    for (std::size_t i = 0; i < orders.size(); ++i) {
        if (orders[i].id != contexts[i].order_id) throw std::logic_error("opening context identity differs from scored order");
        const auto side = orders[i].side == Side::buy ? 0 : 1;
        const auto& mechanism = mechanisms[i];
        auto ranked = mechanism.family;
        std::sort(ranked.begin(), ranked.end(), std::greater<>());
        const auto strength = ranked[0];
        double breadth = 0.0;
        for (auto value : mechanism.family) breadth += value;
        result.consensus[side][0] += strength;
        result.consensus[side][1] += breadth / 4.0;
        result.consensus[side][2] += ranked[1];
        result.consensus[side][3] += ranked[2];
        if (mechanism.observed.none()) continue;
        for (std::size_t j = 0; j < contexts[i].values.size(); ++j) {
            if (contexts[i].observed[j]) result.contexts[side][j] += strength * contexts[i].values[j];
        }
    }
    constexpr auto missing = std::numeric_limits<double>::quiet_NaN();
    const auto count = static_cast<double>(orders.size());
    for (std::size_t side = 0; side < result.consensus.size(); ++side) {
        for (auto& value : result.consensus[side]) value = count ? value / count : missing;
        for (auto& value : result.contexts[side]) value = count ? value / count : missing;
        for (std::size_t i = 0; i < result.windows[side].size(); ++i) {
            result.windows[side][i] = windows.observed[i] ? result.consensus[side][0] * windows.values[i] : missing;
        }
    }
    return result;
}
#endif

}  // namespace szse344
