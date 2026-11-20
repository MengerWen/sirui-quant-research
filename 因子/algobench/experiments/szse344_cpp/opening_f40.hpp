#pragma once

#include "opening_replay.hpp"

namespace szse344 {

struct F40Episode {
    std::int64_t order_id, price, end_time, end_sequence;
    Side side;
    double consumed;
};

std::vector<F40Episode> opening_f40_episodes(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, double maximum_seconds, std::int64_t maximum_event_gap);

}  // namespace szse344
