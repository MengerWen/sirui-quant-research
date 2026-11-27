#pragma once

#include "v2_stage1_factors.hpp"
#include "../../因子/algobench/native/intraday_ml/engine.hpp"

namespace stage1 {

inline double dot(const std::vector<double>& left, const std::vector<double>& right) {
    return std::inner_product(left.begin(), left.end(), right.begin(), 0.);
}

inline void center(std::vector<double>& values) {
    const double mean = std::accumulate(values.begin(), values.end(), 0.) / values.size();
    for (double& value : values) value -= mean;
}

inline Value centered_correlation(const std::vector<double>& left, const std::vector<double>& right) {
    const double denominator = std::sqrt(dot(left, left) * dot(right, right));
    if (denominator <= 1e-12) return {};
    return std::clamp(dot(left, right) / denominator, -1., 1.);
}

inline Value correlation(std::vector<double> left, std::vector<double> right) {
    if (left.size() < 3) return {};
    center(left);
    center(right);
    return centered_correlation(left, right);
}

inline Value rank_ic(const std::vector<double>& x, const std::vector<double>& y) {
    return correlation(c1::average_rank(x), c1::average_rank(y));
}

inline void project_out(std::vector<double>& values, const std::vector<double>& direction) {
    const double beta = dot(values, direction);
    for (std::size_t i = 0; i < values.size(); ++i) values[i] -= beta * direction[i];
}

// This is a same-date diagnostic on ranks of the feature, label and controls.
// Neither the fitted projection nor its label residual is a tradeable signal.
inline Value partial_rank_ic(const std::vector<double>& x, const std::vector<double>& y,
                             const std::vector<std::vector<double>>& controls) {
    if (x.size() <= controls.size() + 2) return {};
    auto left = c1::average_rank(x), right = c1::average_rank(y);
    center(left);
    center(right);
    std::vector<std::vector<double>> basis;
    for (const auto& column : controls) {
        auto direction = c1::average_rank(column);
        center(direction);
        for (const auto& unit : basis) project_out(direction, unit);
        const double norm = std::sqrt(dot(direction, direction));
        if (norm <= 1e-8) continue;
        for (double& value : direction) value /= norm;
        project_out(left, direction);
        project_out(right, direction);
        basis.push_back(std::move(direction));
    }
    if (dot(left, left) < 1e-12 || dot(right, right) < 1e-12) return {};
    return centered_correlation(left, right);
}

struct Label { Value gross, net; };

struct Head {
    std::size_t selected = 0;
    std::size_t active = 0;
    Value gross, net;
};

inline Head head(const std::vector<double>& scores, const std::vector<Label>& returns, double fraction,
                 const std::vector<double>* gate = nullptr) {
    if (scores.empty()) return {};
    auto ranked = scores;
    auto boundary = ranked.begin() + std::size_t(std::ceil(fraction * ranked.size())) - 1;
    std::nth_element(ranked.begin(), boundary, ranked.end(), std::greater<double>{});
    const double cutoff = *boundary;
    Head result;
    std::size_t gross_n = 0, net_n = 0;
    double gross = 0, net = 0;
    for (std::size_t i = 0; i < scores.size(); ++i) {
        if (scores[i] < cutoff) continue;
        ++result.selected;
        if (gate && (*gate)[i] <= 0) continue;
        ++result.active;
        if (returns[i].gross) {
            gross += *returns[i].gross;
            ++gross_n;
        }
        if (returns[i].net) {
            net += *returns[i].net;
            ++net_n;
        }
    }
    if (gross_n == result.active) result.gross = gross / result.selected;
    if (net_n == result.active) result.net = net / result.selected;
    return result;
}

struct DailySeries {
    std::vector<std::pair<int, double>> values;
    void add(int day, Value value) { if (value) values.emplace_back(day, *value); }
    Value mean() const {
        if (values.empty()) return {};
        double sum = 0;
        for (const auto& [day, value] : values) sum += value;
        return sum / values.size();
    }
    Value hac_se(int lag) const {
        if (values.size() <= std::size_t(lag + 1)) return {};
        const double average = *mean();
        double variance = 0;
        // Use calendar-index distance. An unavailable date does not collapse lags.
        for (std::size_t i = 0; i < values.size(); ++i) {
            const double error = values[i].second - average;
            variance += error * error;
            for (std::size_t j = i; j-- > 0;) {
                const int gap = values[i].first - values[j].first;
                if (gap > lag) break;
                variance += 2. * (1. - double(gap) / (lag + 1)) *
                    error * (values[j].second - average);
            }
        }
        return std::sqrt(std::max(variance, 0.)) / values.size();
    }
};

}  // namespace stage1
