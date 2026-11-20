#pragma once

#include "opening_replay.hpp"

#include <array>

namespace szse344 {

struct OpeningImpact {
    std::int64_t sequence, timestamp, event_position, trigger_first, trigger_second;
    Kind kind;
    Side response_side;
    std::array<double, 16> values;
};

using ImpactVisitor = std::function<void(const OpeningImpact&)>;

void visit_opening_impacts(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const ImpactVisitor& visitor);

}  // namespace szse344
