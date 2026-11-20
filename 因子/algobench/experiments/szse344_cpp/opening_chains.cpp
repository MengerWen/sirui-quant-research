#include "opening_chains.hpp"
#include "opening_math.hpp"

#include <cmath>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <tuple>
#include <unordered_map>

namespace szse344 {
namespace {
constexpr auto second = 1000000000LL;
constexpr auto opening_time = (9 * 3600 + 30 * 60) * second;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

struct Ledger {
    std::int64_t remaining = 0, last_cancel = -1, last_child = -1;
    bool eligible = false;
};

std::vector<Ledger> opening_ledger(std::span<const Event> events, const ReplayPlan& plan, std::int64_t start) {
    std::vector<Ledger> ledger(plan.orders.size());
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        const auto [first, second_slot] = plan.slots[i];
        const auto& order = plan.orders[first];
        const bool projected = order.terminal || order.visibility == Visibility::immediate_no_residual;
        if (event.kind == Kind::order) {
            auto& row = ledger[first];
            row.remaining = projected ? order.initial_quantity : event.quantity;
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
        };
        if (event.kind == Kind::trade) {
            apply(first);
            apply(second_slot);
        } else if (!(projected && order.removed_cancel_sequence == event.sequence)) {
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
    bool strict_time = true;
    std::int64_t latest_tail = -1;
};
}  // namespace

OpeningChainFactors opening_chain_factors(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const OpeningPairWinners& matched, const ChainOptions& options) {
    opening_math::require_frozen_svml();
    if (!std::isfinite(options.incident_scale) || options.incident_scale <= 0
            || !std::isfinite(options.length_scale) || options.length_scale <= 0
            || !(options.bottleneck_threshold > 0 && options.bottleneck_threshold < 1)
            || options.horizon_ns < 0 || options.horizon_ns > 300 * second + 1) {
        throw std::invalid_argument("invalid frozen chain parameters");
    }
    const auto start = day + opening_time, end = start + 300 * second;
    const auto ledger = opening_ledger(events, plan, start);
    std::unordered_map<std::int64_t, std::size_t> owner;
    owner.reserve(ledger.size());
    for (std::size_t slot = 0; slot < ledger.size(); ++slot) {
        if (ledger[slot].eligible) owner.emplace(events[plan.orders[slot].event].id, slot);
    }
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
    for (auto index : axis) {
        const auto& edge = matched.rows[index];
        const auto left = owner.at(edge.old_order_id), right = owner.at(edge.new_order_id);
        const auto a = find_component(parent, left), b = find_component(parent, right);
        parent[std::max(a, b)] = std::min(a, b);
        ++outgoing[left];
        ++incoming[right];
        incident[left] += edge.scores[3];
        incident[right] += edge.scores[3];
    }
    std::unordered_map<std::size_t, Chain> chains;
    for (auto index : axis) {
        const auto& edge = matched.rows[index];
        const auto slot = find_component(parent, owner.at(edge.old_order_id));
        auto& chain = chains[slot];
        chain.strengths.push_back(edge.scores[3]);
        chain.strict_time &= static_cast<double>(edge.new_order_sequence) > static_cast<double>(edge.cancel_sequence);
    }
    const auto terminal = [&](std::size_t slot) -> std::int64_t {
        const auto& order = ledger[slot];
        return order.remaining > 0 || order.last_child < 0 ? end : order.last_child;
    };
    std::vector<std::int64_t> anchor(ledger.size(), -1);
    std::vector<std::array<double, 2>> path(ledger.size());
    for (std::size_t slot = 0; slot < ledger.size(); ++slot) {
        if (!ledger[slot].eligible) continue;
        anchor[slot] = ledger[slot].last_cancel >= 0 ? ledger[slot].last_cancel : terminal(slot);
        if (!(incoming[slot] || outgoing[slot])) continue;
        auto& chain = chains.at(find_component(parent, slot));
        chain.members.push_back(slot);
        if (!outgoing[slot]) chain.latest_tail = std::max(chain.latest_tail, terminal(slot));
    }
    OpeningChainFactors result{static_cast<std::int64_t>(owner.size()), static_cast<std::int64_t>(chains.size()),
        0, static_cast<std::int64_t>(matched.rows.size()), {}};
    for (auto& [root, chain] : chains) {
        static_cast<void>(root);
        const auto edges = chain.strengths.size();
        const bool valid = chain.strict_time && edges >= 2 && edges + 1 == chain.members.size()
            && std::all_of(chain.members.begin(), chain.members.end(), [&](auto slot) {
                return incoming[slot] <= 1 && outgoing[slot] <= 1;
            });
        if (chain.latest_tail < 0) chain.latest_tail = terminal(chain.members.back());
        std::array<double, 2> score{};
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
        auto& side = result.directions[plan.orders[slot].side == Side::buy ? 0 : 1];
        ++side.orders;
        if (anchor[slot] < start || anchor[slot] >= end || anchor[slot] > end - options.horizon_ns) continue;
        const std::array score{1.0 - std::exp(-incident[slot] / options.incident_scale), path[slot][0], path[slot][1]};
        for (std::size_t col = 0; col < score.size(); ++col) {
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
