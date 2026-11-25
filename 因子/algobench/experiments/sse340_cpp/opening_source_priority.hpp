#pragma once

#include "doris_stream.hpp"

#include <algorithm>
#include <numeric>
#include <span>
#include <type_traits>

namespace sse340 {

inline void prioritize_opening_workload(sirui::doris_stream::Plan& plan, std::size_t workers) {
    const auto promote = [&](const auto& counts) {
        if (counts.empty()) return;
        using Entry = typename std::decay_t<decltype(counts)>::value_type;
        const auto total = std::accumulate(counts.begin(), counts.end(), 0.0,
            [](double sum, const Entry& row) { return sum + row.second; });
        const auto threshold = 4 * (total / counts.size());
        std::vector<const Entry*> outliers;
        for (const auto& row : counts)
            if (row.second > threshold) outliers.push_back(&row);
        const auto largest_first = [](const Entry* a, const Entry* b) {
            return a->second != b->second ? a->second > b->second : a->first < b->first;
        };
        const auto limit = std::min(workers, outliers.size());
        std::partial_sort(outliers.begin(), outliers.begin() + limit, outliers.end(), largest_first);
        for (auto row : std::span(outliers).first(limit))
            if (std::ranges::find(plan.priority, row->first) == plan.priority.end())
                plan.priority.push_back(row->first);
    };
    if (plan.l1_trade_counts.empty()) promote(plan.workload);
    else promote(plan.l1_trade_counts);
}

}  // namespace sse340
