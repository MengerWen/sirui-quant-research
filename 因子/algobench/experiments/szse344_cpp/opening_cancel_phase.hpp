#pragma once

#include "opening_replay.hpp"
#include "../../native/opening_cpp/opening_cancel_phase.hpp"

#include <array>

namespace szse344 {

using opening_cpp::CancelPhaseSide;
using opening_cpp::PhasePeriodAudit;

std::array<CancelPhaseSide, 2> opening_cancel_phase(std::span<const Event> events,
    const ReplayPlan& plan, std::int64_t day);

}  // namespace szse344
