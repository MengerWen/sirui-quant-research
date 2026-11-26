#pragma once

#include "opening_source_priority.hpp"

namespace sse_calibration {

// The signed channel-clock inventory records opening rows across the three
// L2 streams. These weights are distinct from whole-day L1 trade counts.
inline std::size_t opening_workload(sirui::doris_stream::Json& plan, const sirui::doris_stream::Json& inventory) {
    if (inventory.at("date") != plan.at("date"))
        throw std::invalid_argument("opening workload date differs from the plan");
    const auto& rows = inventory.at("stock_rows");
    if (!rows.is_object()) throw std::invalid_argument("opening workload must be a stock inventory");
    sirui::doris_stream::Json selected = sirui::doris_stream::Json::object();
    std::vector<std::uint64_t> observed;
    for (const auto& code : plan.at("codes")) {
        const auto key = code.get<std::string>();
        const auto count = rows.find(key);
        if (count == rows.end()) continue;
        if (!count->is_number_integer() || *count < 0)
            throw std::invalid_argument("invalid opening workload row count");
        selected[key] = *count;
        observed.push_back(count->get<std::uint64_t>());
    }
    if (observed.empty()) throw std::invalid_argument("opening workload does not cover any requested stock");
    // The clock inventory can omit inactive names from the calibration pool.
    // Give unknown stocks a neutral paging weight, keeping observed coverage
    // separate. The gateway continues enforcing per-query hard caps.
    const auto middle = observed.begin() + observed.size() / 2;
    std::ranges::nth_element(observed, middle);
    for (const auto& code : plan.at("codes")) {
        const auto key = code.get<std::string>();
        if (!selected.contains(key)) selected[key] = *middle;
    }
    plan["workload_by_code"] = std::move(selected);
    plan["workload_target"] = 2'400'000;
    return observed.size();
}

inline auto calibration_priorities(sirui::doris_stream::Plan& plan, unsigned workers, bool live) {
    auto prioritized = plan;
    sse340::prioritize_opening_workload(prioritized, workers);
    if (!live || !plan.adaptive || !plan.workload.empty()) {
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

inline std::uint64_t stock_work(std::uint64_t rows, std::uint64_t activity) {
    return rows + activity * rows / 512;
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
