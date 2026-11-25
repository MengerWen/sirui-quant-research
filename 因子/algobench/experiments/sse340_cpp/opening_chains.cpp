#include "opening_chains.hpp"
#include "../../native/opening_cpp/opening_chains.hpp"

#include "../../native/opening_cpp/opening_math.hpp"

#include <numeric>
#include <tuple>

extern "C" void factor_active_revision_ring(std::int64_t rows, const double* const* axes,
    const std::uint8_t* available, double (*exp)(double), double (*log)(double),
    double theta_bbo, double queue_scale, double price_scale, double* output) noexcept;

namespace sse340 {
namespace {

namespace math = opening_cpp::opening_math;
constexpr auto chain_columns = opening_chain_ids.size();
constexpr double tick = 100.0;

std::size_t side_index(Side side) { return side == Side::buy ? 0 : 1; }

using opening_cpp::chain_saturation;


struct Component {
    std::vector<std::size_t> members, edges;
};

struct Node {
    std::size_t incoming = 0, outgoing = 0;
    Integer anchor = absent, revision_anchor = absent;
    double incident = 0.0, revision = 0.0, marketability = opening_missing;
    bool revision_missing = false;
    std::size_t component = std::numeric_limits<std::size_t>::max();
};

Integer last_cancel(const OpeningCandidateStock& stock, const Lifecycle& life) {
    return life.last_cancel == absent ? absent : stock.events[life.last_cancel].event.ts;
}

Integer tail_anchor(const OpeningCandidateStock& stock, const Lifecycle& life) {
    if (life.terminal_ts > 0) return life.terminal_ts;
    return life.last_cancel != absent ? last_cancel(stock, life) : life.submit_ts;
}

double marketability(const OpeningCandidateOrder& row, double scale) {
    if (row.life->visible_initial_quantity > 0) return 1.0;
    const auto opposite = row.prestate->before.sides[1 - side_index(row.side)].levels[0].price;
    if (!opposite) return opening_missing;
    const auto gap = std::max(static_cast<int>(row.side) * static_cast<double>(opposite - row.life->price), 0.0) / tick;
    return std::max(std::exp(-gap / scale), std::numeric_limits<double>::denorm_min());
}

double old_to_cancel_urgency(const Lifecycle& old, const OpeningRetreat& cancel, const OpeningPairOptions& pair) {
    const auto elapsed = cancel.timestamp - old.submit_ts;
    const auto dt = static_cast<double>(elapsed / second) + static_cast<double>((elapsed % second) / 1000) / 1e6;
    const auto de = static_cast<double>(std::max<Integer>(cancel.sequence - old.submit_seq - 1, 0));
    return std::sqrt(std::exp(-std::pow(dt / pair.wall_scale, pair.power))
        * std::exp(-std::pow(de / pair.event_scale, pair.power)));
}

double active_revision(const OpeningCandidateStock& stock, const OpeningChainLink& link,
    const OpeningPairOptions& pair, const OpeningChainOptions& options) {
    const auto& candidate = link.winner.candidate;
    const auto& cancel = stock.retreats[candidate.retreat];
    const auto& old = *stock.orders[cancel.owner].life;
    const auto& next = stock.orders[candidate.replacement];
    const auto side = side_index(next.side);
    const auto before = cancel.prestate->before.sides[side].levels[0].price;
    const auto after = next.prestate->before.sides[side].levels[0].price;
    if (!before || !after) return opening_missing;
    const std::array inputs{static_cast<double>(std::abs(old.price - before)) / tick,
        static_cast<double>(std::abs(next.life->price - after)) / tick,
        static_cast<double>(old.cancelled) / static_cast<double>(old.quantity), old_to_cancel_urgency(old, cancel, pair),
        static_cast<double>(cancel.prestate->qty_ahead), static_cast<double>(next.prestate->qty_ahead),
        candidate.directed, link.winner.score, link.unified_response};
    std::array<const double*, inputs.size()> columns;
    for (std::size_t i = 0; i < columns.size(); ++i) columns[i] = &inputs[i];
    const std::uint8_t available = 1;
    double result;
    factor_active_revision_ring(1, columns.data(), &available, std::exp, std::log,
        options.bbo_scale, options.queue_scale, options.price_scale, &result);
    return result;
}

double percentile20(std::vector<double> values) {
    const auto index = static_cast<double>(values.size() - 1) * 0.2;
    const auto lower = static_cast<std::size_t>(index), upper = std::min(lower + 1, values.size() - 1);
    std::nth_element(values.begin(), values.begin() + lower, values.end());
    const auto a = values[lower];
    const auto b = lower == upper ? a : *std::min_element(values.begin() + upper, values.end());
    const auto remainder = index - static_cast<double>(lower);
    return remainder < 0.5 ? a + (b - a) * remainder : b - (b - a) * (1.0 - remainder);
}

struct ComponentScores {
    std::array<double, chain_columns - 1> values{};
    double reactive = 0.0;
    bool valid_path = false;
};

double nonperiodicity(const OpeningCandidateStock& stock, const Component& component) {
    if (component.members.size() < 3) return 0.0;
    std::vector<double> intervals;
    intervals.reserve(component.members.size() - 1);
    for (std::size_t i = 1; i < component.members.size(); ++i) {
        const auto elapsed = stock.orders[component.members[i]].life->submit_ts
            - stock.orders[component.members[i - 1]].life->submit_ts;
        intervals.push_back(static_cast<double>(elapsed / second) + static_cast<double>((elapsed % second) / 1000) / 1e6);
    }
    math::CompensatedSum interval_sum;
    for (const auto interval : intervals) interval_sum.add(interval);
    const auto mean = interval_sum.value() / static_cast<double>(intervals.size());
    if (!(mean > 0.0)) return 0.0;
    math::CompensatedSum variance;
    // The frozen scalar formula calls libm for float ** 2. Even with strict
    // floating-point flags, GCC can fold pow(x, 2.0) to x * x and change a bit.
    double (*volatile scalar_power)(double, double) = std::pow;
    for (const auto interval : intervals) variance.add(scalar_power(interval - mean, 2.0));
    const auto cv = std::sqrt(variance.value() / static_cast<double>(intervals.size())) / mean;
    return cv / (1.0 + cv);
}

ComponentScores score_component(const OpeningCandidateStock& stock, const Component& component,
    std::span<const OpeningChainLink> links, std::span<const Node> nodes, const OpeningChainOptions& options,
    bool compute_reactive) {
    std::vector<double> qualities;
    qualities.reserve(component.edges.size());
    math::CompensatedSum quality, qty_log, price_delta, savings, increases;
    std::size_t positive = 0, negative = 0, known_queue = 0;
    bool strictly_causal = true, positive_quantity = true;
    double responses = 0.0, queue = 0.0;
    for (auto i : component.edges) {
        const auto& link = links[i];
        const auto& edge = link.winner;
        const auto& cancel = stock.retreats[edge.candidate.retreat];
        const auto& next = stock.orders[edge.candidate.replacement];
        qualities.push_back(edge.score);
        quality.add(edge.score);
        responses += link.unified_response;
        strictly_causal &= next.life->submit_seq > cancel.sequence;
        if (edge.quantity > 0.0) qty_log.add(std::log(edge.quantity));
        else positive_quantity = false;
        const auto directed = edge.candidate.directed;
        price_delta.add(std::abs(directed));
        savings.add(std::max(-directed, 0.0));
        increases.add(std::max(directed, 0.0));
        positive += directed > 0.0;
        negative += directed < 0.0;
        const auto old_ahead = cancel.prestate->qty_ahead, new_ahead = next.prestate->qty_ahead;
        if (old_ahead < 0 || new_ahead < 0) continue;
        ++known_queue;
        if (old_ahead > 0)
            queue += chain_saturation(static_cast<double>(std::max<Integer>(old_ahead - new_ahead, 0))
                / static_cast<double>(old_ahead), options.queue_scale);
    }

    bool bbo_known = true, marketability_known = true, unbranched = true;
    math::CompensatedSum target, filled, bbo_residual, switching;
    std::vector<double> gains, absolute_moves;
    gains.reserve(component.members.size() - 1);
    absolute_moves.reserve(component.members.size() - 1);
    Integer previous_price = 0, previous_best = 0;
    double previous_marketability = opening_missing, most_aggressive = 0.0;
    for (auto i : component.members) {
        const auto& node = nodes[i];
        const auto& order = stock.orders[i];
        if (!node.incoming) target.add(static_cast<double>(order.life->quantity));
        filled.add(static_cast<double>(order.life->traded));
        unbranched &= node.incoming <= 1 && node.outgoing <= 1;
        marketability_known &= std::isfinite(node.marketability);
        const auto best = order.prestate->before.sides[side_index(order.side)].levels[0].price;
        bbo_known &= best > 0;
        if (previous_price) {
            bbo_residual.add(std::abs(static_cast<double>(order.life->price - previous_price - (best - previous_best))));
            const auto change = node.marketability - previous_marketability;
            switching.add(std::max(change, 0.0));
            gains.push_back(std::max(change, 0.0));
            absolute_moves.push_back(std::abs(change));
            most_aggressive = std::max(most_aggressive, node.marketability);
        }
        previous_price = order.life->price;
        previous_best = best;
        previous_marketability = node.marketability;
    }
    if (!(target.value() > 0.0)) target.add(static_cast<double>(stock.orders[component.members.front()].life->quantity));
    const auto edge_count = static_cast<double>(qualities.size());
    const auto completion = std::min(filled.value() / target.value(), 1.0);
    const auto quantity = positive_quantity ? std::exp(qty_log.value() / edge_count) : 0.0;
    const auto length = chain_saturation(static_cast<double>(component.members.size() - 1), options.length_scale);
    const auto common = (quality.value() / edge_count) * length;
    const auto lower = percentile20(qualities) * length;
    const auto nonzero = positive + negative;
    const auto repriced = static_cast<double>(nonzero) / edge_count;
    const auto consistency = nonzero ? static_cast<double>(std::max(positive, negative) - std::min(positive, negative))
        / static_cast<double>(nonzero) : 0.0;
    const auto start = nodes[component.members.front()].marketability;
    ComponentScores result;
    auto& values = result.values;
    values[0] = marketability_known ? lower * math::geometric_mean(
        {1.0 - start, most_aggressive, chain_saturation(switching.value(), options.marketability_gain_scale), completion})
        : opening_missing;
    result.valid_path = strictly_causal && unbranched && qualities.size() >= 2 && qualities.size() + 1 == component.members.size();
    if (result.valid_path) {
        const auto minimum = *std::min_element(qualities.begin(), qualities.end());
        const auto path_length = -std::expm1(-edge_count / options.length_scale);
        if (minimum > 0.0) {
            math::depth_log(qualities);
            std::array<double, 1> mean{math::numpy_pairwise_sum(qualities) / edge_count};
            math::phase_exp(mean);
            values[2] = mean[0] * path_length;
        }
        values[3] = std::max(minimum - options.bottleneck_threshold, 0.0)
            / (1.0 - options.bottleneck_threshold) * path_length;
    }
    values[4] = common * repriced * consistency * chain_saturation(price_delta.value() / edge_count, options.price_scale);
    values[5] = bbo_known ? lower * repriced * std::exp(-(bbo_residual.value() /
        static_cast<double>(component.members.size() - 1)) / options.bbo_scale) : opening_missing;
    values[6] = known_queue ? lower * quantity * (queue / static_cast<double>(known_queue)) : opening_missing;
    values[7] = common * quantity * completion * consistency * chain_saturation(savings.value(), options.price_scale);
    double active = 0.0;
    if (marketability_known) {
        const auto movement = math::numpy_pairwise_sum(absolute_moves);
        const auto gain = math::numpy_pairwise_sum(gains);
        if (movement > 0.0) active = (gain / movement) * chain_saturation(gain, options.marketability_gain_scale);
    }
    const auto price = consistency * chain_saturation(increases.value(), options.price_scale);
    values[8] = common * quantity * std::max(price, active);
    values[9] = common * quantity * completion;
    values[10] = lower * (responses / edge_count);
    if (compute_reactive) result.reactive = values[10] * nonperiodicity(stock, component);
    return result;
}

}  // namespace

OpeningChainFactors opening_chain_factors(const OpeningCandidateStock& stock, std::span<const OpeningChainLink> links,
    const OpeningPairOptions& pair, const OpeningChainOptions& options, const OpeningOrderScoreSink& sink,
    const OpeningOrderScoreSink& reactive) {
    for (auto scale : {options.incident_scale, options.length_scale, options.price_scale, options.queue_scale,
            options.bbo_scale, options.marketability_gain_scale, pair.wall_scale, pair.event_scale,
            pair.marketability_scale, pair.power})
        if (!(scale > 0.0) || !std::isfinite(scale)) throw std::invalid_argument("invalid opening chain scale");
    if (!(options.bottleneck_threshold > 0.0 && options.bottleneck_threshold < 1.0) || options.horizon_ns < 0)
        throw std::invalid_argument("invalid opening chain threshold or horizon");
    const auto count = stock.orders.size();
    std::vector<std::size_t> parents(count);
    std::iota(parents.begin(), parents.end(), 0);
    std::vector<Node> nodes(count);
    for (std::size_t i = 0; i < count; ++i) {
        const auto& life = *stock.orders[i].life;
        const auto cancelled = last_cancel(stock, life);
        nodes[i].anchor = cancelled != absent ? cancelled : tail_anchor(stock, life);
        nodes[i].revision_anchor = cancelled;
    }
    for (const auto& link : links) {
        const auto& edge = link.winner;
        const auto& cancel = stock.retreats.at(edge.candidate.retreat);
        const auto replacement = edge.candidate.replacement;
        const auto a = opening_cpp::chain_root(std::span<std::size_t>(parents), cancel.owner), b = opening_cpp::chain_root(std::span<std::size_t>(parents), replacement);
        parents[std::max(a, b)] = std::min(a, b);
        ++nodes[cancel.owner].outgoing;
        ++nodes[replacement].incoming;
        const auto revision = active_revision(stock, link, pair, options);
        for (auto i : {cancel.owner, replacement}) {
            auto& node = nodes[i];
            node.incident += edge.score;
            if (!std::isfinite(revision)) node.revision_missing = true;
            else if (revision > node.revision || (revision == node.revision && cancel.timestamp > node.revision_anchor)) {
                node.revision = revision;
                node.revision_anchor = cancel.timestamp;
            }
        }
    }
    std::vector<Component> components;
    for (std::size_t i = 0; i < count; ++i) {
        auto& node = nodes[i];
        if (!(node.incoming || node.outgoing)) continue;
        auto& index = nodes[opening_cpp::chain_root(std::span<std::size_t>(parents), i)].component;
        if (index == std::numeric_limits<std::size_t>::max()) {
            index = components.size();
            components.emplace_back();
        }
        node.component = index;
        node.marketability = marketability(stock.orders[i], pair.marketability_scale);
        components[index].members.push_back(i);
    }
    for (std::size_t i = 0; i < links.size(); ++i) {
        const auto root = stock.retreats[links[i].winner.candidate.retreat].owner;
        components[nodes[root].component].edges.push_back(i);
    }

    OpeningChainFactors result;
    result.components = static_cast<Integer>(components.size());
    result.edges = static_cast<Integer>(links.size());
    std::vector<ComponentScores> computed;
    computed.reserve(components.size());
    for (auto& component : components) {
        std::sort(component.members.begin(), component.members.end(), [&](auto a, auto b) {
            const auto& x = *stock.orders[a].life;
            const auto& y = *stock.orders[b].life;
            return std::tie(x.submit_seq, x.order_id) < std::tie(y.submit_seq, y.order_id);
        });
        Integer end = absent;
        for (auto i : component.members)
            if (!nodes[i].outgoing) end = std::max(end, tail_anchor(stock, *stock.orders[i].life));
        if (end == absent) end = tail_anchor(stock, *stock.orders[component.members.back()].life);
        for (auto i : component.members) nodes[i].anchor = end;
        computed.push_back(score_component(stock, component, links, nodes, options, bool(reactive)));
        result.valid_paths += computed.back().valid_path;
    }

    std::array<std::array<std::vector<double>, chain_columns>, 2> contributions;
    auto& out = result.factors;
    const auto timely = [&](Integer anchor) {
        return stock.window.evidence(anchor) && anchor <= stock.window.end - options.horizon_ns;
    };
    for (std::size_t i = 0; i < count; ++i) {
        const auto& order = stock.orders[i];
        if (!order.life->count_eligible) continue;
        const auto& node = nodes[i];
        const auto side = side_index(order.side);
        ++out.denominator;
        ++out.orders[side];
        if (reactive) {
            const auto value = node.component < computed.size() ? computed[node.component].reactive : 0.0;
            const auto observed = std::isfinite(value) && timely(node.anchor);
            reactive(order.life->order_id, 0, observed ? value : 0.0, observed);
        }
        auto values = node.component < computed.size() ? computed[node.component].values : ComponentScores{}.values;
        values[1] = chain_saturation(node.incident, options.incident_scale);
        for (std::size_t j = 0; j < chain_columns; ++j) {
            const bool revision = j == chain_columns - 1;
            const auto value = revision ? node.revision : values[j];
            const bool observed = revision ? !node.revision_missing && timely(node.revision_anchor)
                : std::isfinite(value) && timely(node.anchor);
            if (observed) {
                ++out.observed[side][j];
                contributions[side][j].push_back(value);
            }
            if (sink) sink(order.life->order_id, j, observed ? value : 0.0, observed);
        }
    }
    for (std::size_t side = 0; side < 2; ++side) {
        for (std::size_t j = 0; j < chain_columns; ++j) {
            const auto sum = 0.0 + math::numpy_pairwise_sum(contributions[side][j]);
            out.numerators[side][j] = sum;
            out.values[side][j] = out.denominator ? sum / static_cast<double>(out.denominator) : opening_missing;
        }
    }
    return result;
}

}  // namespace sse340
