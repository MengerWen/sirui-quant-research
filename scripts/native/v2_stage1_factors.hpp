#pragma once

#include <algorithm>
#include <cmath>
#include <map>
#include <numeric>
#include <optional>
#include <span>
#include <vector>

namespace stage1 {

using Value = std::optional<double>;

constexpr int clock(int hour, int minute) { return 3600 * hour + 60 * minute; }
constexpr int open = clock(9, 30), open5 = clock(9, 35);
constexpr int lunch = clock(11, 30), restart = clock(13, 0);
constexpr int continuous_end = clock(14, 57), close = clock(15, 0);

inline Value trading_minutes(int second) {
    if (second < open || second > close) return {};
    return (std::min(second, lunch) - open + std::max(second - restart, 0)) / 60.;
}

struct Point {
    int cut;
    Value value;
};

inline Value difference(Value last, Value first) {
    return last && first ? Value(*last - *first) : std::nullopt;
}

inline Value product(Value x, Value y) {
    return x && y ? Value(*x * *y) : std::nullopt;
}

inline Value slope(Point first, Point last) {
    auto left = trading_minutes(first.cut), right = trading_minutes(last.cut);
    if (!left || !right || *right <= *left || !first.value || !last.value) return {};
    return (*last.value - *first.value) / (*right - *left);
}

inline Value acceleration(Point first, Point middle, Point last) {
    auto before = slope(first, middle), after = slope(middle, last);
    if (!before || !after) return {};
    return 2 * (*after - *before) / (*trading_minutes(last.cut) - *trading_minutes(first.cut));
}

inline Value restart_impulse(Value before5, Value before_close, Value after_open, Value after5) {
    return difference(difference(after5, after_open), difference(before_close, before5));
}

inline Value median(std::vector<double> values) {
    if (values.empty()) return {};
    std::sort(values.begin(), values.end());
    return std::midpoint(values[(values.size() - 1) / 2], values[values.size() / 2]);
}

struct Progress {
    Value ratio;
    Value remaining;
    Value remaining_slope;
};

inline Progress progress(Value quantity, std::vector<double> past_totals, Value latest_slope,
                         std::size_t minimum) {
    if (!quantity || *quantity < 0 || past_totals.size() < minimum) return {};
    auto total = median(std::move(past_totals));
    if (!total || *total <= 0) return {};
    const double remaining = std::max(*total - *quantity, 0.);
    return {*quantity / *total, remaining, product(remaining, latest_slope)};
}

inline int sign(double x) { return (0. < x) - (x < 0.); }

struct Relay {
    Value weighted_flow;
    Value interaction;
    Value sign_agreement;
};

inline Relay relay(Value opening, std::span<const Value> recent_first) {
    if (!opening || recent_first.empty()) return {};
    double numerator = 0, weight = 0, same = 0;
    for (std::size_t i = 0; i < recent_first.size(); ++i) {
        if (!recent_first[i]) return {};
        const double w = std::ldexp(1., -static_cast<int>(i));
        const double flow = *recent_first[i];
        numerator += w * flow;
        weight += w;
        same += sign(flow) != 0 && sign(flow) == sign(*opening);
    }
    return {numerator / weight, *opening * numerator / weight, same / recent_first.size()};
}

inline Value impact_decay(Value impact, Value log_mid, Value previous_log_close, Value reference) {
    auto residual = difference(difference(log_mid, previous_log_close), reference);
    return impact && residual ? Value(sign(*impact) * *residual) : std::nullopt;
}

struct CrossSection {
    double weight = 0, weight2 = 0, sum = 0, sum2 = 0;
    std::size_t count = 0, positive = 0, negative = 0;

    void add(double value, double w) {
        weight += w;
        weight2 += w * w;
        sum += w * value;
        sum2 += w * w * value * value;
        ++count;
        positive += value > 0;
        negative += value < 0;
    }

    Value excluding(double value, double w, std::size_t minimum) const {
        if (count <= minimum || weight <= w) return {};
        return (sum - w * value) / (weight - w);
    }

    Value synchronization() const {
        const double denominator = weight * weight - weight2;
        if (count < 2 || denominator <= 0) return {};
        return (sum * sum - sum2) / denominator;
    }

    Value same_sign() const {
        if (count < 2) return {};
        return (double(positive) * (double(positive) - 1) +
                double(negative) * (double(negative) - 1)) / (double(count) * (count - 1));
    }
};

}  // namespace stage1
