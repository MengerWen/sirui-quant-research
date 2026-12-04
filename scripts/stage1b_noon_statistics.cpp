// Daily rank statistics for the signed Stage 1B probe. All prices and
// event counts have already been checked against the registered sources.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <vector>

namespace {
using Vec = std::vector<double>;
using Ids = std::vector<std::size_t>;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();
constexpr std::size_t signal_count = 8;
constexpr std::size_t signal_start = 11;
constexpr std::size_t input_columns = signal_start + signal_count;
constexpr double min_pool = 30;

double dot(const Vec& a, const Vec& b) {
    return std::inner_product(a.begin(), a.end(), b.begin(), 0.0);
}

double finite_mean(const Vec& x) {
    double sum = 0;
    std::size_t count = 0;
    for (const auto v : x) {
        if (std::isfinite(v)) {
            sum += v;
            ++count;
        }
    }
    return count ? sum / count : missing;
}

Vec subset(const Vec& x, const Ids& ids) {
    Vec out;
    out.reserve(ids.size());
    for (const auto i : ids) out.push_back(x[i]);
    return out;
}

Ids ordered(const Vec& values) {
    Ids order(values.size());
    std::iota(order.begin(), order.end(), 0);
    std::sort(order.begin(), order.end(), [&](auto a, auto b) {
        if (values[a] == values[b]) return a < b;
        return values[a] < values[b];
    });
    return order;
}

Vec ranks(const Vec& values) {
    auto order = ordered(values);
    Vec result(values.size());
    for (std::size_t a = 0; a < order.size();) {
        auto b = a + 1;
        while (b < order.size() && values[order[a]] == values[order[b]]) ++b;
        const double average = (a + b - 1.0) / 2.0;
        for (auto j = a; j < b; ++j) result[order[j]] = average;
        a = b;
    }
    return result;
}

double spearman(const Vec& a, const Vec& b, const Ids& pairs) {
    if (pairs.size() < min_pool) return missing;
    auto x = ranks(subset(a, pairs));
    auto y = ranks(subset(b, pairs));
    const auto center = (pairs.size() - 1.0) / 2.0;
    for (auto& v : x) v -= center;
    for (auto& v : y) v -= center;
    const auto scale = std::sqrt(dot(x, x) * dot(y, y));
    return scale > 0 ? dot(x, y) / scale : missing;
}

class StyleProjection {
public:
    StyleProjection(const std::vector<Vec>& input, const Ids& ids, bool with_noon)
        : groups_(ids.size()) {
        for (std::size_t i = 0; i < ids.size(); ++i) {
            groups_[i] = static_cast<std::size_t>(input[0][ids[i]]);
        }
        for (const auto j : {1u, 2u, 3u, 4u, 18u}) {
            if (j == 18 && !with_noon) continue;
            auto regressor = subset(input[j], ids);
            remove_group_means(regressor);
            const auto initial = dot(regressor, regressor);
            orthogonalize(regressor);
            orthogonalize(regressor);
            const auto residual = dot(regressor, regressor);
            if (residual <= std::max(initial * 1e-20, 1e-22)) continue;
            const auto length = std::sqrt(residual);
            for (auto& v : regressor) v /= length;
            basis_.push_back(std::move(regressor));
        }
    }

    Vec remove(Vec values) const {
        const auto initial = dot(values, values);
        remove_group_means(values);
        orthogonalize(values);
        if (dot(values, values) <= std::max(initial * 1e-20, 1e-24)) {
            std::fill(values.begin(), values.end(), missing);
        }
        return values;
    }

private:
    void remove_group_means(Vec& values) const {
        std::array<double, 128> sums{};
        std::array<unsigned, 128> counts{};
        for (std::size_t i = 0; i < values.size(); ++i) {
            sums.at(groups_[i]) += values[i];
            ++counts.at(groups_[i]);
        }
        for (std::size_t i = 0; i < values.size(); ++i) {
            const auto key = groups_[i];
            values[i] -= sums[key] / counts[key];
        }
    }

    void orthogonalize(Vec& values) const {
        for (const auto& q : basis_) {
            const auto coefficient = dot(q, values);
            for (std::size_t i = 0; i < values.size(); ++i) values[i] -= coefficient * q[i];
        }
    }

    Ids groups_;
    std::vector<Vec> basis_;
};

struct Basket {
    double complete_gross = missing;
    double covered_gross = missing;
    double covered_return = missing;
    double residual_complete_gross = missing;
    double residual_covered_gross = missing;
    double valued_weight = 0;
    double target_weight = 0;
    std::size_t names = 0;
};

Basket top(Vec const& score, Vec const& actual, Vec const& residual, int side, double fraction) {
    Basket result;
    if (score.size() < min_pool || !std::isfinite(score.front())) return result;
    auto order = ordered(score);
    if (score[order.front()] == score[order.back()]) return result;
    if (side > 0) std::reverse(order.begin(), order.end());
    result.target_weight = std::ceil(score.size() * fraction);
    const double raw_benchmark = finite_mean(actual);
    const double residual_benchmark = finite_mean(residual);
    double sum = 0;
    double residual_sum = 0;
    double residual_weight = 0;
    for (std::size_t a = 0; a < order.size() && a < result.target_weight;) {
        auto b = a + 1;
        while (b < order.size() && score[order[a]] == score[order[b]]) ++b;
        const auto weight = std::min(1.0, (result.target_weight - a) / (b - a));
        for (auto j = a; j < b; ++j) {
            const auto k = order[j];
            ++result.names;
            if (std::isfinite(actual[k])) {
                result.valued_weight += weight;
                sum += weight * actual[k];
            }
            if (std::isfinite(residual[k])) {
                residual_weight += weight;
                residual_sum += weight * residual[k];
            }
        }
        a = b;
    }
    if (result.valued_weight > 0) {
        result.covered_return = sum / result.valued_weight;
        result.covered_gross = result.covered_return - raw_benchmark;
        if (result.valued_weight >= result.target_weight - 1e-8) {
            result.complete_gross = result.covered_gross;
        }
    }
    if (residual_weight > 0) {
        result.residual_covered_gross = residual_sum / residual_weight - residual_benchmark;
        if (residual_weight >= result.target_weight - 1e-8) {
            result.residual_complete_gross = result.residual_covered_gross;
        }
    }
    return result;
}

bool style_available(const std::vector<Vec>& input, std::size_t i, bool with_noon) {
    if (!std::isfinite(input[0][i]) || input[0][i] < 1 || input[0][i] >= 128) return false;
    for (const auto j : {1u, 2u, 3u, 4u}) {
        if (!std::isfinite(input[j][i])) return false;
    }
    return !with_noon || std::isfinite(input[18][i]);
}

void emit_basket(const Basket& b) {
    for (const auto v : {b.complete_gross, b.covered_gross, b.covered_return,
                         b.residual_complete_gross, b.residual_covered_gross,
                         b.valued_weight, b.target_weight}) {
        std::cout << '\t' << v;
    }
    std::cout << '\t' << b.names;
}

void evaluate(const std::vector<Vec>& input, const Ids& pool, int pool_id) {
    // Modes are raw on all available scores, raw on the style-complete
    // sample, style-residual, and an extra signed early-afternoon return control.
    for (int mode = 0; mode < 4; ++mode) {
        for (std::size_t feature = 0; feature < signal_count; ++feature) {
            if ((mode >= 2 && feature == 6) || (mode == 3 && feature == 7)) continue;
            Ids ids;
            for (auto i : pool) {
                if (std::isfinite(input[signal_start + feature][i]) &&
                    (mode == 0 || style_available(input, i, mode == 3))) ids.push_back(i);
            }
            auto score = subset(input[signal_start + feature], ids);
            if (mode >= 2 && !ids.empty()) {
                score = StyleProjection(input, ids, mode == 3).remove(std::move(score));
            }
            for (int entry_id = 0; entry_id < 2; ++entry_id) {
                for (int horizon = 0; horizon < 4; ++horizon) {
                    Vec actual(ids.size(), missing);
                    Vec residual(ids.size(), missing);
                    Ids pairs;
                    Ids stock_pairs;
                    for (std::size_t j = 0; j < ids.size(); ++j) {
                        const auto stock = ids[j];
                        const auto entry = input[5 + entry_id][stock];
                        const auto exit = input[7 + horizon][stock];
                        if (!std::isfinite(entry) || !std::isfinite(exit)) continue;
                        actual[j] = (exit / entry - 1) * 10000;
                        pairs.push_back(j);
                        stock_pairs.push_back(stock);
                    }
                    double ic = missing;
                    if (score.size() >= min_pool && std::isfinite(score.front())) {
                        if (mode < 2) {
                            ic = spearman(score, actual, pairs);
                        } else if (pairs.size() >= min_pool) {
                            auto r = StyleProjection(input, stock_pairs, mode == 3).remove(subset(actual, pairs));
                            for (std::size_t k = 0; k < pairs.size(); ++k) residual[pairs[k]] = r[k];
                            if (std::isfinite(r.front())) ic = spearman(score, residual, pairs);
                        }
                    }
                    std::cout << pool_id << '\t' << mode << '\t' << feature << '\t' << entry_id << '\t'
                              << horizon << '\t' << ids.size() << '\t' << pairs.size() << '\t'
                              << ic << '\t' << finite_mean(actual);
                    for (const auto side : {1, -1}) {
                        for (const double fraction : {0.01, 0.05}) {
                            emit_basket(top(score, actual, residual, side, fraction));
                        }
                    }
                    std::cout << '\n';
                }
            }
        }
    }
}
} // namespace

int main() {
    static_assert(sizeof(double) == 8);
    try {
        std::uint32_t n = 0;
        std::cin.read(reinterpret_cast<char*>(&n), sizeof(n));
        if (!std::cin || n == 0 || n > 10000) throw std::runtime_error("invalid daily row count");
        std::vector<Vec> input(input_columns, Vec(n));
        for (auto& col : input) {
            std::cin.read(reinterpret_cast<char*>(col.data()), n * sizeof(double));
        }
        if (!std::cin || std::cin.peek() != std::char_traits<char>::eof()) {
            throw std::runtime_error("invalid matrix length");
        }
        Ids all(n), liquid;
        std::iota(all.begin(), all.end(), 0);
        for (auto i : all) {
            if (std::isfinite(input[2][i])) liquid.push_back(i);
        }
        const auto liq = input[2];
        if (!liquid.empty()) {
            std::sort(liquid.begin(), liquid.end(), [&](auto a, auto b) { return liq[a] > liq[b]; });
            const auto boundary = liq[liquid[(liquid.size() + 2) / 3 - 1]];
            std::erase_if(liquid, [&](auto i) { return liq[i] < boundary; });
        }
        std::cout << std::setprecision(15);
        evaluate(input, all, 0);
        evaluate(input, liquid, 1);
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 2;
    }
}
