#pragma once

#include "opening_scored_orders.hpp"

#include <string>

namespace szse344 {

struct OpeningAttribution {
    std::int64_t group, side, orders, observable, positive;
    std::string digest;
};

std::vector<OpeningAttribution> opening_attribution(std::span<const OpeningScoredOrder> orders);

}  // namespace szse344
