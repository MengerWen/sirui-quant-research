#include "engine.hpp"

#include <algorithm>
#include <cmath>
#include <iomanip>
#include <numeric>
#include <ostream>
#include <sstream>
#include <stdexcept>

namespace c1 {
namespace {

double pearson(const std::vector<double>& x, const std::vector<double>& y) {
    const double mean_x = std::accumulate(x.begin(), x.end(), 0.0) / x.size();
    const double mean_y = std::accumulate(y.begin(), y.end(), 0.0) / y.size();
    double xx = 0, yy = 0, xy = 0;
    for (std::size_t i = 0; i < x.size(); ++i) {
        const double dx = x[i] - mean_x, dy = y[i] - mean_y;
        xx += dx * dx;
        yy += dy * dy;
        xy += dx * dy;
    }
    return xx > 0 && yy > 0 ? std::clamp(xy / std::sqrt(xx * yy), -1.0, 1.0) : missing;
}

struct Group {
    std::vector<bool> members;
    std::size_t count = 0;
    std::size_t ties = 0;
};

Group select(const std::vector<double>& scores, double quantile, bool top) {
    auto copy = scores;
    const auto depth = static_cast<std::size_t>(std::ceil(quantile * copy.size()));
    auto cutoff = copy.begin() + depth - 1;
    if (top) std::nth_element(copy.begin(), cutoff, copy.end(), std::greater<double>{});
    else std::nth_element(copy.begin(), cutoff, copy.end());
    Group result;
    result.members.reserve(scores.size());
    for (double score : scores) {
        const bool selected = top ? score >= *cutoff : score <= *cutoff;
        result.members.push_back(selected);
        result.count += selected;
    }
    result.ties = result.count - depth;
    return result;
}

Leg leg(const Group& group, const std::vector<Label>& labels,
        bool is_long, const std::vector<bool>* excluded = nullptr) {
    Leg result{group.count, 0, group.ties, 0};
    for (std::size_t i = 0; i < labels.size(); ++i) {
        if (!group.members[i] || (excluded && (*excluded)[i])) continue;
        const auto& label = labels[i];
        if (is_long ? label.no_long : label.no_short) continue;
        if (!std::isfinite(label.raw_return))
            throw std::runtime_error("open positions require a finite realized or marked valuation");
        result.value += label.raw_return;
        ++result.priced;
    }
    result.value *= (is_long ? 1.0 : -1.0) / result.selected;
    return result;
}

double ndcg(const std::vector<double>& score, const std::vector<double>& ranks, double quantile) {
    const auto size = score.size();
    const auto gain = ranking_gain();
    std::vector<double> actual_gain;
    actual_gain.reserve(size);
    for (double rank : ranks) actual_gain.push_back(gain[relevance(rank, size)]);
    auto ideal = actual_gain;
    std::sort(ideal.begin(), ideal.end(), std::greater<double>{});
    std::vector<std::size_t> by_score(size);
    std::iota(by_score.begin(), by_score.end(), 0);
    std::stable_sort(by_score.begin(), by_score.end(),
                     [&](auto a, auto b) { return score[a] > score[b]; });
    const auto depth = static_cast<std::size_t>(std::ceil(quantile * size));
    double dcg = 0, ideal_dcg = 0;
    for (std::size_t i = 0; i < depth; ++i) {
        const double discount = std::log2(static_cast<double>(i) + 2);
        dcg += actual_gain[by_score[i]] / discount;
        ideal_dcg += ideal[i] / discount;
    }
    return ideal_dcg > 0 ? dcg / ideal_dcg : missing;
}

void write_leg(std::ostream& out, const Leg& result) {
    out << "{\"selected\":" << result.selected << ",\"tradable\":" << result.priced
        << ",\"priced\":" << result.priced << ",\"missing_exit\":0,\"tie_inclusions\":"
        << result.ties << ",\"empty\":" << (result.priced ? "false" : "true") << ",\"return\":";
    write_number(out, result.value);
    out << '}';
}

}  // namespace

std::vector<double> average_rank(const std::vector<double>& values) {
    std::vector<std::size_t> order(values.size());
    std::iota(order.begin(), order.end(), 0);
    std::stable_sort(order.begin(), order.end(),
                     [&](auto a, auto b) { return values[a] < values[b]; });
    std::vector<double> rank(values.size());
    for (std::size_t first = 0; first < order.size();) {
        auto last = first + 1;
        while (last < order.size() && values[order[first]] == values[order[last]]) ++last;
        const double average = (static_cast<double>(first) + 1 + last) / 2;
        for (auto i = first; i < last; ++i) rank[order[i]] = average;
        first = last;
    }
    return rank;
}

std::vector<double> ranking_gain() {
    std::vector<double> gain(100);
    for (int i = 90; i < 100; ++i) gain[i] = std::log2(static_cast<double>(i - 88));
    return gain;
}

int relevance(double rank, std::size_t size) {
    return std::min(static_cast<int>((rank - 0.5) / size * 100), 99);
}

DayMetrics evaluate(const std::vector<double>& score, const std::vector<Label>& labels,
                    Side side, double quantile) {
    if (score.empty() || score.size() != labels.size())
        throw std::runtime_error("daily score and label are unaligned");
    if (std::any_of(score.begin(), score.end(), [](double v) { return !std::isfinite(v); }))
        throw std::runtime_error("nonfinite prediction score");
    std::vector<double> returns;
    returns.reserve(labels.size());
    for (const auto& label : labels) {
        const double value = std::isfinite(label.raw_return) ? label.raw_return : 0;
        returns.push_back(side == Side::long_ ? value : -value);
    }

    DayMetrics result;
    const auto score_range = std::minmax_element(score.begin(), score.end());
    result.constant_score = *score_range.second - *score_range.first <= 1e-12;
    const auto return_range = std::minmax_element(returns.begin(), returns.end());
    if (*return_range.first == *return_range.second)
        throw std::runtime_error("every raw return on this date is identical");
    const auto ranks = average_rank(returns);
    if (!result.constant_score) {
        result.ic = pearson(score, returns);
        result.rankic = pearson(average_rank(score), ranks);
    }
    result.ndcg = ndcg(score, ranks, quantile);
    result.long_leg = leg(select(score, 0.20, true), labels, true);
    result.short_leg = leg(select(score, 0.20, side == Side::short_), labels, false);
    const auto long_group = select(score, 0.10, true);
    const auto short_group = select(score, 0.10, false);
    std::vector<bool> overlap(score.size());
    for (std::size_t i = 0; i < score.size(); ++i) {
        overlap[i] = long_group.members[i] && short_group.members[i];
        result.netted += overlap[i];
    }
    result.spread_long = leg(long_group, labels, true, &overlap);
    result.spread_short = leg(short_group, labels, false, &overlap);
    return result;
}

std::string json(const std::string& value) {
    std::ostringstream out;
    out << '"';
    for (const unsigned char byte : value) {
        if (byte == '"' || byte == '\\') out << '\\' << byte;
        else if (byte < 0x20) out << "\\u00" << std::hex << std::setw(2) << std::setfill('0') << int(byte);
        else out << byte;
    }
    out << '"';
    return out.str();
}

void write_number(std::ostream& out, double number) {
    if (std::isfinite(number)) out << std::setprecision(std::numeric_limits<double>::max_digits10) << number;
    else out << "null";
}

void write_metrics(std::ostream& out, const DayMetrics& result) {
    out << "{\"ic\":";
    write_number(out, result.ic);
    out << ",\"rankic\":";
    write_number(out, result.rankic);
    out << ",\"ndcg\":";
    write_number(out, result.ndcg);
    out << ",\"constant_score\":" << (result.constant_score ? "true" : "false")
        << ",\"long\":";
    write_leg(out, result.long_leg);
    out << ",\"short\":";
    write_leg(out, result.short_leg);
    out << ",\"spread_long\":";
    write_leg(out, result.spread_long);
    out << ",\"spread_short\":";
    write_leg(out, result.spread_short);
    out << ",\"netted\":" << result.netted << ",\"long_short_return\":";
    write_number(out, result.spread_long.value + result.spread_short.value);
    out << '}';
}

}  // namespace c1
