#pragma once

#include "metrics.hpp"

namespace stage1c {

struct Window {
    std::string name;
    std::size_t first;
    std::size_t last;
};

inline std::vector<Window> months(const std::vector<Day>& data, std::size_t first, std::size_t last) {
    std::vector<Window> result;
    for (auto t = first; t < last;) {
        const auto month = data[t].date.substr(0, 7);
        auto end = t + 1;
        while (end < last && data[end].date.starts_with(month)) ++end;
        result.push_back({month, t, end});
        t = end;
    }
    return result;
}

using PortfolioDays = std::vector<std::array<Portfolio, 3>>;

inline Json paired(const PortfolioDays& arm, const PortfolioDays& reference, const Window& window, int width) {
    std::vector<double> net, excess;
    for (auto t = window.first; t < window.last; ++t) {
        const auto& p = arm[t][width];
        const auto& b = reference[t][width];
        net.push_back(p.net - b.net);
        excess.push_back((p.net - p.benchmark) - (b.net - b.benchmark));
    }
    const auto tested = [](const std::vector<double>& rows) {
        const auto s = hac(rows);
        auto result = estimate(s);
        result["p_two_sided"] = std::isfinite(s.t) ? std::erfc(std::abs(s.t) / std::sqrt(2.)) : missing;
        return result;
    };
    return {{"net_opposite_bp", tested(net)}, {"net_excess_vs_pool_mid_bp", tested(excess)}};
}

inline void write_forecast(const fs::path& path, const std::vector<Day>& days, const Scores& scores, int h) {
    arrow::StringBuilder dates, codes;
    arrow::DoubleBuilder values;
    for (std::size_t t = 0; t < days.size(); ++t) {
        std::vector<std::size_t> order;
        for (std::size_t i = 0; i < days[t].stocks.size(); ++i)
            if (days[t].stocks[i].labels[h].eligible) order.push_back(i);
        std::sort(order.begin(), order.end(), [&](auto a, auto b) {
            return days[t].stocks[a].code < days[t].stocks[b].code;
        });
        for (const auto i : order) {
            check(dates.Append(days[t].date));
            check(codes.Append(stock_name(days[t].stocks[i].code)));
            if (std::isfinite(scores[t][i])) check(values.Append(scores[t][i]));
            else check(values.AppendNull());
        }
    }
    publish_table(path, *arrow::Table::Make(arrow::schema({arrow::field("date", arrow::utf8()),
        arrow::field("code", arrow::utf8()), arrow::field("score", arrow::float64())}),
        {finish(dates), finish(codes), finish(values)}));
}

}  // namespace stage1c
