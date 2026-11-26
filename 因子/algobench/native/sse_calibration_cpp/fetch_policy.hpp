#pragma once

#include "opening_source_priority.hpp"

namespace sse_calibration {

inline auto calibration_priorities(sirui::doris_stream::Plan& plan, unsigned workers, bool live) {
    auto prioritized = plan;
    sse340::prioritize_opening_workload(prioritized, workers);
    if (!live || !plan.adaptive) {
        plan.priority = prioritized.priority;
    } else if (!plan.l1_trade_counts.empty()) {
        // An isolated moderate outlier can set the upper density for the
        // entire date. Promote its computation without making it a SQL page.
        const auto order_budget = plan.l1_page_budgets.at("order");
        for (const auto& code : prioritized.priority)
            if (plan.l1_trade_counts.at(code) >= order_budget
                    && std::ranges::find(plan.priority, code) == plan.priority.end())
                plan.priority.push_back(code);
    }
    return prioritized.priority;
}

struct StockInputBytes {
    std::uint64_t arrow, workspace;
};

inline StockInputBytes stock_input_bytes(std::uint64_t rows, std::uint64_t arrow_bytes) {
    // Live Arrow columns grow geometrically. Include spare capacity and
    // descriptors. The prior whole-stock replay envelope still applies
    // while the stock is running, including during Arrow-to-replay conversion.
    constexpr auto overhead = 1ULL << 20;
    const auto input = overhead + 2 * arrow_bytes;
    const auto workspace = 2048 * rows;
    return {input, workspace};
}

}  // namespace sse_calibration
