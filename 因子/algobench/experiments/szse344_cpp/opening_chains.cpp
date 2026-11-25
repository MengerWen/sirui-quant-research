#include "opening_chains.hpp"
#include "opening_math.hpp"

#include <cmath>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <tuple>

namespace szse344 {
namespace {
constexpr auto second = 1000000000LL;
constexpr auto opening_time = (9 * 3600 + 30 * 60) * second;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

struct Ledger {
    std::int64_t remaining = 0, last_cancel = -1, last_child = -1;
    std::int64_t submitted = 0, traded = 0;
    bool eligible = false;
};

std::vector<Ledger> opening_ledger(std::span<const Event> events, const ReplayPlan& plan, std::int64_t start) {
    std::vector<Ledger> ledger(plan.orders.size());
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        const auto [first, second_slot] = plan.slots[i];
        const auto& order = plan.orders[first];
        if (event.kind == Kind::order) {
            auto& row = ledger[first];
            row.remaining = projects_opening_quantity(order) ? order.initial_quantity : event.quantity;
            row.submitted = row.remaining;
            row.eligible = event.timestamp >= start && row.remaining > 0;
            continue;
        }
        const auto apply = [&](std::size_t slot) {
            auto& row = ledger[slot];
            if (!row.eligible) return;
            if (row.remaining < event.quantity) throw std::runtime_error("chain lifecycle quantity is not conserved");
            row.remaining -= event.quantity;
            row.last_child = event.timestamp;
            if (event.kind == Kind::cancel) row.last_cancel = event.timestamp;
            else row.traded += event.quantity;
        };
        if (event.kind == Kind::trade) {
            apply(first);
            apply(second_slot);
        } else if (is_observable_opening_event(event, order)) {
            apply(first);
        }
    }
    return ledger;
}

std::size_t find_component(std::span<std::size_t> parent, std::size_t slot) {
    while (parent[slot] != slot) {
        parent[slot] = parent[parent[slot]];
        slot = parent[slot];
    }
    return slot;
}

struct Chain {
    std::vector<std::size_t> members;
    std::vector<double> strengths;
    std::vector<double> quantity_strengths, directed;
    double improvement_sum = 0.0;
    double response_sum = 0.0;
    std::size_t improvement_count = 0;
    bool strict_time = true;
    std::int64_t latest_tail = -1;
};

double saturation(double value, double scale) { return 1.0 - std::exp(-value / scale); }

double nonperiodicity(std::span<const double> intervals) {
    if (intervals.size() < 2) return 0.0;
    opening_math::CompensatedSum total, squared_deviation;
    for (auto value : intervals) total.add(value);
    const auto mean = total.value() / static_cast<double>(intervals.size());
    if (!(mean > 0.0)) return 0.0;
    const volatile double exponent = 2.0;
    for (auto value : intervals) {
        const auto delta = value - mean;
        squared_deviation.add(std::pow(delta, exponent));
    }
    const auto spread = std::sqrt(std::max(squared_deviation.value() / static_cast<double>(intervals.size()), 0.0));
    const auto cv = spread / mean;
    return std::clamp(cv / (1.0 + cv), 0.0, 1.0);
}

std::array<double, 9> chain_statistics(Chain& chain, std::span<const Ledger> ledger,
        std::span<const std::size_t> incoming, std::span<const ChainOrderPrestate> observations,
        std::span<const Event> events, const ReplayPlan& plan, const ChainOptions& options) {
    opening_math::CompensatedSum quality, log_qty, absolute_change, saving, aggressive, targets, fills;
    std::int64_t positive = 0, negative = 0;
    for (auto strength : chain.strengths) quality.add(strength);
    for (auto strength : chain.quantity_strengths) if (strength > 0.0) log_qty.add(std::log(strength));
    for (auto change : chain.directed) {
        absolute_change.add(std::abs(change));
        saving.add(std::max(-change, 0.0));
        aggressive.add(std::max(change, 0.0));
        positive += change > 0;
        negative += change < 0;
    }
    bool has_root = false;
    for (auto slot : chain.members) {
        if (!incoming[slot]) {
            targets.add(static_cast<double>(ledger[slot].submitted));
            has_root = true;
        }
        fills.add(static_cast<double>(ledger[slot].traded));
    }
    if (!has_root) targets.add(static_cast<double>(ledger[chain.members.front()].submitted));
    const auto completion = std::min(fills.value() / targets.value(), 1.0);
    const auto nonzero = positive + negative;
    const auto consistency = nonzero ? static_cast<double>(std::abs(positive-negative)) / nonzero : 0.0;
    const auto length = saturation(static_cast<double>(chain.members.size()-1), options.length_scale);
    const auto mean = quality.value() / static_cast<double>(chain.strengths.size());
    const auto common = mean * length;
    const auto conservation = chain.quantity_strengths.empty() ? missing
        : std::find(chain.quantity_strengths.begin(), chain.quantity_strengths.end(), 0.0) != chain.quantity_strengths.end()
            ? 0.0 : std::exp(log_qty.value() / static_cast<double>(chain.quantity_strengths.size()));
    const auto repricing = chain.directed.empty() ? missing
        : (common * (static_cast<double>(nonzero) / chain.directed.size())) * consistency
            * saturation(absolute_change.value() / static_cast<double>(chain.directed.size()), options.price_scale);
    auto ordered = chain.strengths;
    std::sort(ordered.begin(), ordered.end());
    const auto location = static_cast<double>(ordered.size()-1) * 0.2;
    const auto lower = static_cast<std::size_t>(location);
    const auto fraction = location - static_cast<double>(lower);
    const auto a = ordered[lower], b = ordered[std::min(lower+1, ordered.size()-1)];
    const auto quality_q20 = fraction < 0.5 ? a + (b-a)*fraction : b - (b-a)*(1.0-fraction);
    const auto queue = chain.improvement_count ? (quality_q20 * length) * conservation
        * (chain.improvement_sum / static_cast<double>(chain.improvement_count)) : missing;
    opening_math::CompensatedSum marketability_gain, bbo_residual;
    bool marketability_known = true, bbo_known = true;
    double finish = 0.0;
    std::vector<double> intervals;
    intervals.reserve(chain.members.size() - 1);
    const auto& first = observations[chain.members.front()];
    for (std::size_t i = 0; i < chain.members.size(); ++i) {
        const auto& order = observations[chain.members[i]];
        marketability_known &= std::isfinite(order.marketability);
        bbo_known &= order.price > 0.0 && order.best_own > 0.0;
        if (!i) continue;
        const auto& previous = observations[chain.members[i - 1]];
        const auto time = events[plan.orders[chain.members[i]].event].timestamp;
        const auto earlier = events[plan.orders[chain.members[i - 1]].event].timestamp;
        const auto delta = std::max<std::int64_t>(time - earlier, 0);
        intervals.push_back(static_cast<double>(delta / 1000000000LL)
            + static_cast<double>((delta % 1000000000LL) / 1000) / 1000000.0);
        marketability_gain.add(std::max(order.marketability - previous.marketability, 0.0));
        finish = std::max(finish, order.marketability);
        bbo_residual.add(std::abs((order.price - previous.price) - (order.best_own - previous.best_own)));
    }
    const auto gain = marketability_known ? saturation(marketability_gain.value(), options.marketability_gain_scale) : 0.0;
    const auto switching = marketability_known ? (quality_q20 * length) * opening_math::geometric_mean(
        {1.0 - first.marketability, finish, gain, completion}) : missing;
    const auto follows = bbo_known && chain.members.size() > 1 && !chain.directed.empty()
        ? ((quality_q20 * length) * (static_cast<double>(nonzero) / chain.directed.size()))
            * std::exp(-(bbo_residual.value() / static_cast<double>(chain.members.size() - 1)) / options.bbo_scale)
        : missing;
    const auto urgency = std::max(saturation(aggressive.value(), options.price_scale), gain);
    const auto escalation = common * conservation * consistency * urgency;
    const auto adaptation = (quality_q20 * length) * (chain.response_sum / chain.strengths.size());
    return {repricing, queue, common * conservation * completion * consistency * saturation(saving.value(), options.price_scale),
        common * conservation * completion, switching, follows, escalation, adaptation, adaptation * nonperiodicity(intervals)};
}
}  // namespace

OpeningChainFactors opening_chain_factors(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const OpeningPairWinners& matched, const ChainOptions& options,
    const OpeningOrderScoreSink& scores) {
    opening_math::require_frozen_svml();
    if (!std::isfinite(options.incident_scale) || options.incident_scale <= 0
            || !std::isfinite(options.length_scale) || options.length_scale <= 0
            || !std::isfinite(options.price_scale) || options.price_scale <= 0
            || !std::isfinite(options.queue_scale) || options.queue_scale <= 0
            || !std::isfinite(options.bbo_scale) || options.bbo_scale <= 0
            || !std::isfinite(options.marketability_gain_scale) || options.marketability_gain_scale <= 0
            || !(options.bottleneck_threshold > 0 && options.bottleneck_threshold < 1)
            || options.horizon_ns < 0 || options.horizon_ns > 300 * second + 1) {
        throw std::invalid_argument("invalid frozen chain parameters");
    }
    const auto start = day + opening_time, end = start + 300 * second;
    const auto ledger = opening_ledger(events, plan, start);
    const auto eligible = std::count_if(ledger.begin(), ledger.end(), [](const auto& row) { return row.eligible; });
    const auto owner = [&](std::int64_t id) {
        const auto slot = plan.find_order(events, id);
        if (slot == OrderSlotIndex::missing || !ledger[slot].eligible) {
            throw std::out_of_range("unknown opening chain order");
        }
        return slot;
    };
    if (matched.order_prestate.size() != static_cast<std::size_t>(eligible)) {
        throw std::logic_error("chain missing order prestate");
    }
    std::vector<ChainOrderPrestate> observations(ledger.size());
    for (const auto& row : matched.order_prestate) observations[owner(row.id)] = row;
    std::vector<std::size_t> axis(matched.rows.size()), parent(ledger.size());
    std::iota(axis.begin(), axis.end(), 0);
    std::iota(parent.begin(), parent.end(), 0);
    std::sort(axis.begin(), axis.end(), [&](auto lhs, auto rhs) {
        const auto& left = matched.rows[lhs];
        const auto& right = matched.rows[rhs];
        return std::tie(left.old_order_id, left.cancel_sequence, left.new_order_id)
             < std::tie(right.old_order_id, right.cancel_sequence, right.new_order_id);
    });
    std::vector<std::size_t> incoming(ledger.size()), outgoing(ledger.size());
    std::vector<double> incident(ledger.size());
    std::vector<double> revision(ledger.size());
    std::vector<std::int64_t> revision_anchor(ledger.size());
    std::vector<std::size_t> left_slots(matched.rows.size());
    for (std::size_t slot = 0; slot < ledger.size(); ++slot) revision_anchor[slot] = ledger[slot].last_cancel;
    for (auto index : axis) {
        const auto& edge = matched.rows[index];
        const auto left = owner(edge.old_order_id), right = owner(edge.new_order_id);
        left_slots[index] = left;
        const auto a = find_component(parent, left), b = find_component(parent, right);
        parent[std::max(a, b)] = std::min(a, b);
        ++outgoing[left];
        ++incoming[right];
        incident[left] += edge.scores[3];
        incident[right] += edge.scores[3];
        for (auto slot : {left, right}) {
            if (!std::isfinite(edge.revision_cycle)) {
                revision[slot] = missing;
            } else if (edge.revision_cycle > revision[slot]
                || (edge.revision_cycle == revision[slot] && edge.cancel_timestamp > revision_anchor[slot])) {
                revision[slot] = edge.revision_cycle;
                revision_anchor[slot] = edge.cancel_timestamp;
            }
        }
    }
    std::vector<std::size_t> chain_index(ledger.size(), OrderSlotIndex::missing);
    std::vector<Chain> chains;
    for (auto index : axis) {
        const auto& edge = matched.rows[index];
        const auto slot = find_component(parent, left_slots[index]);
        auto& position = chain_index[slot];
        if (position == OrderSlotIndex::missing) {
            position = chains.size();
            chains.emplace_back();
        }
        auto& chain = chains[position];
        chain.strengths.push_back(edge.scores[3]);
        chain.response_sum += edge.unified_response;
        if (std::isfinite(edge.scores[1])) chain.quantity_strengths.push_back(edge.scores[1]);
        if (std::isfinite(edge.directed_price_ticks)) chain.directed.push_back(edge.directed_price_ticks);
        if (edge.old_queue_ahead >= 0 && edge.new_queue_ahead >= 0) {
            const auto old = static_cast<double>(edge.old_queue_ahead), next = static_cast<double>(edge.new_queue_ahead);
            chain.improvement_sum += old > 0 ? saturation(std::max(old-next, 0.0) / old, options.queue_scale) : 0.0;
            ++chain.improvement_count;
        }
        chain.strict_time &= static_cast<double>(edge.new_order_sequence) > static_cast<double>(edge.cancel_sequence);
    }
    const auto terminal = [&](std::size_t slot) -> std::int64_t {
        const auto& order = ledger[slot];
        return order.remaining > 0 || order.last_child < 0 ? end : order.last_child;
    };
    std::vector<std::int64_t> anchor(ledger.size(), -1);
    std::vector<std::array<double, 11>> path(ledger.size());
    for (std::size_t slot = 0; slot < ledger.size(); ++slot) {
        if (!ledger[slot].eligible) continue;
        anchor[slot] = ledger[slot].last_cancel >= 0 ? ledger[slot].last_cancel : terminal(slot);
        if (!(incoming[slot] || outgoing[slot])) continue;
        auto& chain = chains[chain_index[find_component(parent, slot)]];
        chain.members.push_back(slot);
        if (!outgoing[slot]) chain.latest_tail = std::max(chain.latest_tail, terminal(slot));
    }
    OpeningChainFactors result{static_cast<std::int64_t>(eligible), static_cast<std::int64_t>(chains.size()),
        0, static_cast<std::int64_t>(matched.rows.size()), {}};
    for (auto& chain : chains) {
        const auto edges = chain.strengths.size();
        const bool valid = chain.strict_time && edges >= 2 && edges + 1 == chain.members.size()
            && std::all_of(chain.members.begin(), chain.members.end(), [&](auto slot) {
                return incoming[slot] <= 1 && outgoing[slot] <= 1;
            });
        if (chain.latest_tail < 0) chain.latest_tail = terminal(chain.members.back());
        std::array<double, 11> score{};
        const auto extra = chain_statistics(chain, ledger, incoming, observations, events, plan, options);
        std::copy(extra.begin(), extra.end(), score.begin()+2);
        if (valid) {
            ++result.valid_paths;
            const auto minimum = *std::min_element(chain.strengths.begin(), chain.strengths.end());
            const auto length = -std::expm1(-static_cast<double>(edges) / options.length_scale);
            if (minimum > 0) {
                opening_math::depth_log(chain.strengths);
                double mean = (0.0 + opening_math::numpy_pairwise_sum(chain.strengths)) / static_cast<double>(edges);
                opening_math::phase_exp({&mean, 1});
                score[0] = mean * length;
            }
            score[1] = (std::max(minimum - options.bottleneck_threshold, 0.0)
                / (1.0 - options.bottleneck_threshold)) * length;
        }
        for (auto slot : chain.members) {
            anchor[slot] = chain.latest_tail;
            path[slot] = score;
        }
    }
    for (std::size_t slot = 0; slot < ledger.size(); ++slot) {
        if (!ledger[slot].eligible) continue;
        const auto id = events[plan.orders[slot].event].id;
        auto& side = result.directions[plan.orders[slot].side == Side::buy ? 0 : 1];
        ++side.orders;
        const bool revision_observed = std::isfinite(revision[slot]) && revision_anchor[slot] >= start
            && revision_anchor[slot] < end && revision_anchor[slot] <= end - options.horizon_ns;
        if (scores) scores(id, side.value.size() - 1, revision_observed ? revision[slot] : 0.0, revision_observed);
        if (revision_observed) {
            side.numerator.back() += revision[slot];
            ++side.observable.back();
        }
        const bool timely = anchor[slot] >= start && anchor[slot] < end && anchor[slot] <= end - options.horizon_ns;
        const auto& values = path[slot];
        std::array<double, 12> score;
        score[0] = saturation(incident[slot], options.incident_scale);
        std::copy(values.begin(), values.end(), score.begin() + 1);
        for (std::size_t col = 0; col < score.size(); ++col) {
            const bool observed = timely && std::isfinite(score[col]);
            if (scores) scores(id, col, observed ? score[col] : 0.0, observed);
            if (!observed) continue;
            side.numerator[col] += score[col];
            ++side.observable[col];
        }
    }
    for (auto& side : result.directions) {
        for (std::size_t col = 0; col < side.value.size(); ++col) {
            side.value[col] = result.denominator ? side.numerator[col] / static_cast<double>(result.denominator) : missing;
        }
    }
    return result;
}

}  // namespace szse344
