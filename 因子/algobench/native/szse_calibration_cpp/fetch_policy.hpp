#pragma once

#include "doris_stream.hpp"
#include "opening_replay.hpp"

#include <algorithm>
#include <numeric>

namespace szse_calibration {

inline std::uint64_t normalization_workspace_bytes(std::uint64_t rows) {
    return rows * (3 * sizeof(szse344::Event) + sizeof(szse344::Order) + 5 * sizeof(szse344::EventSlots));
}

// 计算优先级可用相对负载确定。在线自适应的首个范围要能估计常规股票密度。
inline std::string prioritize_calibration_stock(sirui::doris_stream::Plan& plan, bool live) {
    if (!plan.priority.empty()) return {};
    const auto outlier = [](const auto& costs) {
        if (costs.size() < 4) return costs.end();
        const auto largest = std::max_element(costs.begin(), costs.end(), [](const auto& a, const auto& b) {
            return a.second < b.second;
        });
        const auto total = std::accumulate(costs.begin(), costs.end(), 0.0, [](double sum, const auto& row) {
            return sum + static_cast<double>(row.second);
        });
        return largest->second > 4 * (total / costs.size()) ? largest : costs.end();
    };
    if (!plan.l1_trade_counts.empty()) {
        const auto stock = outlier(plan.l1_trade_counts);
        if (stock == plan.l1_trade_counts.end()) return {};
        // 超过既有委托页的整页权重时，仍给真正的重股独立 SQL。
        if (!live || !plan.adaptive || stock->second >= plan.l1_page_budgets.at("order"))
            plan.priority.push_back(stock->first);
        return stock->first;
    }
    const auto stock = outlier(plan.workload);
    if (stock == plan.workload.end()) return {};
    plan.priority.push_back(stock->first);
    return stock->first;
}

}  // namespace szse_calibration
