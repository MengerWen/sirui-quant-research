#include "opening_cancel_phase.hpp"
#include "opening_math.hpp"

#include "../../native/opening_cpp/opening_cancel_phase.cpp"

namespace szse344 {
namespace {
constexpr std::int64_t start_ns = (9 * 3600 + 30 * 60) * 1000000000LL;
using opening_cpp::PhaseEvents;
using opening_cpp::lag_tick_ns;
using opening_cpp::age_min_tick;
using opening_cpp::age_max_tick;
}  // namespace

std::array<CancelPhaseSide, 2> opening_cancel_phase(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day) {
    opening_math::require_frozen_svml();
    std::array<CancelPhaseSide, 2> result{};
    std::array<PhaseEvents, 2> input;
    const auto start = day + start_ns;
    std::vector<std::int64_t> owner(plan.orders.size(), -1);
    for (const auto& order : plan.orders) {
        if (events[order.event].timestamp >= start) ++result[order.side == Side::buy ? 0 : 1].eligible_orders;
    }
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        if (event.kind != Kind::cancel || event.timestamp < start) continue;
        const auto slot = plan.slots[i].first;
        const auto& order = plan.orders[slot];
        const auto submitted = events[order.event].timestamp;
        if (submitted < start) continue;
        const auto delay = event.timestamp - submitted;
        if (delay < 0 || delay % lag_tick_ns) {
            throw std::runtime_error("SZSE cancellation age lies outside the native 10 ms grid");
        }
        const auto tick = delay / lag_tick_ns;
        if (tick < age_min_tick || tick >= age_max_tick) continue;
        auto& side = input[order.side == Side::buy ? 0 : 1];
        if (owner[slot] < 0) {
            owner[slot] = static_cast<std::int64_t>(side.order_counts.size());
            side.order_counts.push_back(0);
        }
        side.owner.push_back(owner[slot]);
        side.lag_ticks.push_back(tick);
        ++side.order_counts[owner[slot]];
    }
    for (std::size_t i = 0; i < input.size(); ++i) result[i] = reduce_phase_events(input[i], result[i].eligible_orders);
    return result;
}

}  // namespace szse344
