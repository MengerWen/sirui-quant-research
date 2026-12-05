#pragma once

#include "n2_model.hpp"

namespace stage1c::n2 {

struct Moments {
    std::int64_t n{};
    double x{}, y{}, xx{}, yy{}, xy{};

    void add(double a, double b) {
        ++n;
        x += a;
        y += b;
        xx += a*a;
        yy += b*b;
        xy += a*b;
    }

    double correlation() const {
        if (n < 2) return missing;
        const double a = xx - x*x/n;
        const double b = yy - y*y/n;
        return a > 0 && b > 0 ? std::clamp((xy - x*y/n) / std::sqrt(a*b), -1., 1.) : missing;
    }
};

inline std::vector<std::size_t> arm_columns(const std::vector<FeatureSpec>& ordered,
                                            const std::vector<std::string>& additions) {
    std::vector<std::size_t> result(378);
    std::iota(result.begin(), result.end(), 0);
    std::set<std::string> requested(additions.begin(), additions.end());
    for (std::size_t c = 34; c < ordered.size(); ++c)
        if (requested.erase(ordered[c].id)) result.push_back(344 + c);
    require(requested.empty(), "Model arm mentions an unavailable or duplicate base feature");
    return result;
}

inline std::pair<std::vector<std::string>, Json> choose_arm2(const InputData& input,
    const std::vector<MatrixDay>& data, const std::vector<FeatureSpec>& columns, int h, int workers,
    const std::string& group = "eligible_arm2") {
    const auto& contract = input.spec.at("n2");
    const auto options = contract.at("groups").at(group).get<std::vector<std::string>>();
    const auto& thresholds = contract.at("arm2_thresholds");
    const auto width = input.base_cols.size() + columns.size();
    const std::size_t first = 117;
    require(data.size() == 425 && data[first].day.date == oof_start && data.back().day.date == dev_end,
            "Arm 2 selection must use the 308-day Development OOF pool");
    std::vector<std::size_t> indices;
    for (const auto& option : options) indices.push_back(arm_columns(columns, {option}).back());
    std::vector<std::vector<Moments>> pairs(indices.size());
    std::vector<Json> diagnostics(options.size());
    t2::parallel_work(indices.size(), workers, [&](std::size_t k) {
        const auto index = indices[k];
        auto& result = pairs[k];
        result.resize(width);
        std::size_t observed = 0, eligible = 0, cross_section_varies = 0;
        std::vector<double> pic;
        for (std::size_t t = first; t < data.size(); ++t) {
            const auto& [day, matrix] = data[t];
            Moments intraday;
            double min = std::numeric_limits<double>::infinity(), max = -min;
            for (std::size_t row = 0; row < day.stocks.size(); ++row) {
                const auto& label = day.stocks[row].labels[h];
                if (!label.eligible) continue;
                ++eligible;
                const auto* x = &matrix[row * width];
                const auto v = x[index];
                if (!std::isfinite(v)) continue;
                ++observed;
                min = std::min(min, v);
                max = std::max(max, v);
                if (std::isfinite(label.raw)) intraday.add(v, label.raw);
                for (std::size_t c = 0; c < 378; ++c)
                    if (std::isfinite(x[c])) result[c].add(v, x[c]);
                for (const auto c : indices)
                    if (std::isfinite(x[c])) result[c].add(v, x[c]);
            }
            cross_section_varies += max > min;
            pic.push_back(intraday.correlation());
        }
        const auto min_pairs = thresholds.at("min_pair_count").get<std::int64_t>();
        double maximum = 0.;
        std::size_t comparable = 0, strongest = 0;
        for (std::size_t c = 0; c < 378; ++c) {
            if (result[c].n < min_pairs) continue;
            const auto value = std::abs(result[c].correlation());
            if (!std::isfinite(value)) continue;
            ++comparable;
            if (value > maximum) {
                maximum = value;
                strongest = c;
            }
        }
        diagnostics[k] = {{"id", options[k]}, {"family", columns[index-344].family},
            {"coverage", static_cast<double>(observed)/eligible}, {"eligible", eligible}, {"observed", observed},
            {"days_with_cross_sectional_variation", cross_section_varies}, {"comparable_base_columns", comparable},
            {"max_abs_pearson_vs_g2", comparable ? maximum : missing},
            {"strongest_g2_column", comparable ? (strongest < 344 ? input.base_cols[strongest] : columns[strongest-344].id) : ""},
            {"daily_pic", estimate(hac(pic))}};
    });
    if (group != "eligible_arm2")
        return {options, {{"columns", options}, {"diagnostics", diagnostics}, {"used_for_screening", false},
                          {"dev_sessions", 308}, {"earliest", oof_start}, {"latest", dev_end}}};
    std::vector<std::size_t> order(indices.size());
    std::iota(order.begin(), order.end(), 0);
    const auto distance = [&](std::size_t i) {
        const auto value = diagnostics[i]["max_abs_pearson_vs_g2"].get<double>();
        return std::isfinite(value) ? value : std::numeric_limits<double>::infinity();
    };
    std::stable_sort(order.begin(), order.end(), [&](std::size_t a, std::size_t b) {
        return distance(a) < distance(b);
    });
    const auto correlation_cap = thresholds.at("max_abs_cross_section_pooled_pearson").get<double>();
    const auto minimum = thresholds.at("min_coverage").get<double>();
    const auto min_pairs = thresholds.at("min_pair_count").get<std::int64_t>();
    const auto max_families = thresholds.at("max_families").get<std::size_t>();
    std::set<std::string> families;
    std::vector<std::string> chosen;
    std::vector<std::size_t> kept;
    for (const auto k : order) {
        auto& diag = diagnostics[k];
        const std::string family = diag.at("family");
        const bool covered = diag.at("coverage").get<double>() >= minimum &&
            diag.at("days_with_cross_sectional_variation").get<std::size_t>() >= 60;
        const bool close_to_base = distance(k) > correlation_cap;
        const bool overlaps = std::any_of(kept.begin(), kept.end(), [&](std::size_t i) {
            const auto& p = pairs[k][indices[i]];
            return p.n < min_pairs || !std::isfinite(p.correlation()) || std::abs(p.correlation()) > correlation_cap;
        });
        if (!covered) diag["result"] = "insufficient_stock_coverage";
        else if (close_to_base) diag["result"] = "g2_similarity_or_undefined_pairs";
        else if (families.contains(family)) diag["result"] = "one_per_family";
        else if (overlaps) diag["result"] = "overlap_with_selected_stock_feature";
        else if (chosen.size() == max_families) diag["result"] = "family_limit";
        else {
            diag["result"] = "retained";
            families.insert(family);
            kept.push_back(k);
            chosen.push_back(options[k]);
        }
    }
    return {chosen, {{"columns", chosen}, {"diagnostics", diagnostics}, {"thresholds", thresholds},
                     {"dev_sessions", 308}, {"earliest", oof_start}, {"latest", dev_end}}};
}

}  // namespace stage1c::n2
