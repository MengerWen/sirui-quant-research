#pragma once

#include "sse_opening_replay.hpp"

#include <string>

namespace sse340 {

struct CancelPhaseSide {
    // 24 registry slots followed by effective_order_count.
    std::array<double, 25> values{};
    std::array<Integer, 11> counts{};
};

struct CancelPhaseInput {
    std::vector<Integer> lag_ns, owner;
    Integer eligible_orders = 0;
};

std::array<CancelPhaseInput, 2> cancel_phase_inputs(const OpeningReplay& replay, const Window& window);
std::array<CancelPhaseSide, 2> opening_cancel_phase(const OpeningReplay& replay, const Window& window);
std::array<std::string, 24> cancel_phase_columns(std::string_view side);

}  // namespace sse340
