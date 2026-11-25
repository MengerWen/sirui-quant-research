#pragma once

#include <algorithm>
#include <cmath>
#include <limits>

namespace opening_cpp {

template<bool RequireFiniteQueue, class Action, class Event, class Profile>
double template_action_strength(const Action& action, const Event& event, Profile profile, bool market) {
    constexpr double missing = std::numeric_limits<double>::quiet_NaN();
    if (profile == Profile::chase) return action.chase;
    if (profile == Profile::active_priority) return action.active_priority;
    if (profile == Profile::retreat) return action.retreat;
    if (profile == Profile::priority) {
        if (!action.replacement || !std::isfinite(action.chase) || (RequireFiniteQueue ? !(action.new_ahead >= 0.0) : action.new_ahead < 0)
                || !std::isfinite(event.trigger_price) || (RequireFiniteQueue ? !(event.trigger_quantity >= 0.0) : event.trigger_quantity < 0)
                || action.side != event.trigger_side) return missing;
        const auto sign = static_cast<int>(action.side);
        if (sign * (event.trigger_price - action.old_price) <= 0) return 0.0;
        const auto old_ahead = action.new_ahead + event.trigger_quantity;
        const auto queue = (old_ahead - action.new_ahead) / std::max(old_ahead, 1.0);
        return std::max(action.chase, std::clamp(queue, 0.0, 1.0));
    }
    if (!action.replacement || market || !std::isfinite(action.new_price)) return missing;
    const bool bid = (profile == Profile::repair_own) == (static_cast<int>(action.side) == 1);
    const auto before = bid ? event.before_bid : event.before_ask;
    const auto after = bid ? event.after_bid : event.after_ask;
    const auto target = after + (action.old_price - before);
    const auto old_error = std::abs(action.old_price - target);
    if (old_error < 1.0) return 0.0;
    return std::clamp((old_error - std::abs(action.new_price - target)) / std::max(old_error, 1.0), 0.0, 1.0);
}

}  // namespace opening_cpp
