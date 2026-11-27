// 逐日计算沪市候选的截面体检。输入由签收面板组装为小端 float64。
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <unordered_map>
#include <vector>

namespace {
using Series = std::vector<double>;
using Indices = std::vector<std::size_t>;
constexpr double na = std::numeric_limits<double>::quiet_NaN();
constexpr std::array<double, 3> budgets{.01, .025, .05};
constexpr std::size_t first_candidate = 14;

bool valid(double x) {
    return std::isfinite(x);
}

double average(const Series& values) {
    return values.empty() ? na :
        std::accumulate(values.begin(), values.end(), 0.) / values.size();
}

double correlation(const Series& a, const Series& b) {
    if (a.empty()) return na;
    const double ma = average(a), mb = average(b);
    double aa = 0., bb = 0., ab = 0.;
    for (std::size_t i = 0; i < a.size(); ++i) {
        const double x = a[i] - ma, y = b[i] - mb;
        aa += x * x;
        bb += y * y;
        ab += x * y;
    }
    return aa > 1.e-16 && bb > 1.e-16 ? ab / std::sqrt(aa * bb) : na;
}

Indices ordered(const Series& x, Indices names, bool descending = false) {
    std::stable_sort(names.begin(), names.end(), [&](std::size_t a, std::size_t b) {
        return descending ? x[a] > x[b] : x[a] < x[b];
    });
    return names;
}

Series ranks(const Series& x) {
    Indices positions(x.size());
    std::iota(positions.begin(), positions.end(), 0);
    positions = ordered(x, positions);
    Series result(x.size());
    for (std::size_t first = 0; first < x.size();) {
        std::size_t end = first + 1;
        while (end < x.size() && x[positions[end]] == x[positions[first]]) ++end;
        const double rank = (static_cast<double>(first) + end - 1.) / 2.;
        for (auto i = first; i < end; ++i) result[positions[i]] = rank;
        first = end;
    }
    return result;
}

// Frisch–Waugh–Lovell：两个方向都在同一个有效样本上去掉 B0。
Series residual(const Series& values, const Series& control) {
    const double mx = average(values), mc = average(control);
    double numerator = 0., denominator = 0.;
    for (std::size_t i = 0; i < values.size(); ++i) {
        numerator += (values[i] - mx) * (control[i] - mc);
        denominator += (control[i] - mc) * (control[i] - mc);
    }
    const double slope = denominator > 0. ? numerator / denominator : 0.;
    Series result(values.size());
    for (std::size_t i = 0; i < values.size(); ++i)
        result[i] = values[i] - mx - slope * (control[i] - mc);
    return result;
}

void remove_industry(Series& values, const Series& industry) {
    std::unordered_map<int, std::pair<double, std::size_t>> grouped;
    for (std::size_t i = 0; i < values.size(); ++i) {
        auto& [total, n] = grouped[static_cast<int>(industry[i])];
        total += values[i];
        ++n;
    }
    for (std::size_t i = 0; i < values.size(); ++i) {
        const auto& [total, n] = grouped.at(static_cast<int>(industry[i]));
        values[i] -= total / n;
    }
}

double controlled_ic(const Series& factor, const Series& outcome, const Series& b0,
                     const Series& size, const Series& previous, const Series& industry) {
    Series x, y, control, cap, lag, group;
    for (std::size_t i = 0; i < factor.size(); ++i) {
        if (valid(factor[i]) && valid(outcome[i]) && valid(b0[i])
                && valid(size[i]) && valid(previous[i]) && valid(industry[i])) {
            x.push_back(factor[i]);
            y.push_back(outcome[i]);
            control.push_back(b0[i]);
            cap.push_back(size[i]);
            lag.push_back(previous[i]);
            group.push_back(industry[i]);
        }
    }
    if (x.size() < 30) return na;
    for (auto* values : {&x, &y, &control, &cap, &lag}) {
        *values = ranks(*values);
        remove_industry(*values, group);
    }
    cap = residual(cap, control);
    lag = residual(residual(lag, control), cap);
    for (auto* values : {&x, &y})
        *values = residual(residual(residual(*values, control), cap), lag);
    return correlation(x, y);
}

std::size_t count(std::size_t names, double fraction) {
    return std::max<std::size_t>(1, static_cast<std::size_t>(std::ceil(names * fraction)));
}

Indices upper_with_ties(const Series& values, const Indices& order, std::size_t top) {
    const double cutoff = values[order[top - 1]];
    auto end = order.begin() + top;
    while (end != order.end() && values[*end] == cutoff) ++end;
    return {order.begin(), end};
}

struct Book {
    double gross = na, net = na, win = na;
};

Book book(const Indices& selected, const Series& gross, const Series& net) {
    if (selected.empty()) return {};
    Book result{0., 0., 0.};
    for (const auto i : selected) {
        if (!valid(gross[i]) || !valid(net[i])) return {};
        result.gross += gross[i];
        result.net += net[i];
        result.win += net[i] > 0.;
    }
    result.gross /= selected.size();
    result.net /= selected.size();
    result.win /= selected.size();
    return result;
}

void emit(std::ostream& out, std::size_t day, std::size_t variant, int horizon,
          const char* metric, int budget, int direction, double x, std::size_t n) {
    if (valid(x))
        out << day << ',' << variant << ',' << horizon << ',' << metric << ','
            << budget << ',' << direction << ',' << x << ',' << n << '\n';
}

void signals(std::ostream& out, std::size_t day, std::size_t variant, int horizon,
             const Series& factor, const Series& b0, const Series& outcome,
             const Series& size, const Series& previous, const Series& industry) {
    Series x, y, score;
    for (std::size_t i = 0; i < factor.size(); ++i) {
        if (valid(factor[i]) && valid(b0[i]) && valid(outcome[i])) {
            x.push_back(factor[i]);
            y.push_back(outcome[i]);
            score.push_back(b0[i]);
        }
    }
    const auto n = x.size();
    if (n < 30) return;
    const auto fx = ranks(x), ry = ranks(y), rs = ranks(score);
    const auto rx = residual(fx, rs);
    const auto target_rank = residual(ry, rs);
    const auto target_money = residual(y, rs);
    emit(out, day, variant, horizon, "rank_ic", -1, 0, correlation(fx, ry), n);
    emit(out, day, variant, horizon, "residual_rank_ic", -1, 0,
         correlation(ranks(rx), ry), n);
    emit(out, day, variant, horizon, "pic", -1, 0, correlation(rx, target_rank), n);
    const auto strict = controlled_ic(factor, outcome, b0, size, previous, industry);
    if (valid(strict)) {
        std::size_t controlled_n = 0;
        for (std::size_t i = 0; i < factor.size(); ++i)
            controlled_n += valid(factor[i]) && valid(outcome[i]) && valid(b0[i]) &&
                valid(size[i]) && valid(previous[i]) && valid(industry[i]);
        emit(out, day, variant, horizon, "controlled_pic", -1, 0, strict, controlled_n);
    }
    emit(out, day, variant, horizon, "rank_corr_b0", -1, 0, correlation(fx, rs), n);
    emit(out, day, variant, horizon, "raw_corr_b0", -1, 0, correlation(x, score), n);
    if (!valid(correlation(rx, rx))) return;
    Indices names(n);
    std::iota(names.begin(), names.end(), 0);
    const auto order = ordered(rx, names, true);
    const auto b0_order = ordered(score, names, true);
    for (std::size_t budget = 0; budget < budgets.size(); ++budget) {
        const auto top = count(n, budgets[budget]);
        const Indices same_b0 = upper_with_ties(score, b0_order, top);
        const auto b0_book = book(same_b0, y, y);
        emit(out, day, variant, horizon, "matched_b0_gross", budget, 0, b0_book.gross, top);
        for (int direction : {-1, 1}) {
            const Indices keep = direction > 0 ?
                Indices(order.begin(), order.begin() + top) :
                Indices(order.end() - top, order.end());
            const auto raw = book(keep, y, y);
            const auto adjusted = book(keep, target_money, target_money);
            emit(out, day, variant, horizon, "top_gross", budget, direction, raw.gross, top);
            emit(out, day, variant, horizon, "top_residual", budget, direction, adjusted.gross, top);
            emit(out, day, variant, horizon, "top_vs_b0", budget, direction,
                 raw.gross - b0_book.gross, top);
        }
    }
}

void gate(std::ostream& out, std::size_t day, std::size_t variant, int horizon,
          const Series& factor, const Series& gross, const Series& net,
          const std::array<Indices, 3>& frozen_heads, bool categorical) {
    for (std::size_t budget = 0; budget < budgets.size(); ++budget) {
        const auto& head = frozen_heads[budget];
        if (head.size() < 4) continue;
        const auto reference = book(head, gross, net);
        Indices finite;
        for (const auto i : head)
            if (valid(factor[i])) finite.push_back(i);
        const auto sorted = ordered(factor, finite, true);
        const auto drop = static_cast<std::size_t>(head.size() / 4);
        if (finite.size() < 2 * drop || factor[sorted.front()] == factor[sorted.back()]) continue;
        for (int direction : {-1, 1}) {
            Indices denied;
            if (categorical) {
                const double level = direction > 0 ? 0. : 1.;
                std::copy_if(finite.begin(), finite.end(), std::back_inserter(denied),
                             [&](auto i) { return factor[i] == level; });
                if (denied.empty() || denied.size() > head.size() / 2) continue;
            } else {
                denied = direction > 0 ? Indices(sorted.end() - drop, sorted.end())
                                       : Indices(sorted.begin(), sorted.begin() + drop);
                const double boundary = factor[direction > 0 ? denied.front() : denied.back()];
                if (std::count_if(denied.begin(), denied.end(), [&](auto i) {
                        return factor[i] == boundary;
                    }) != std::count_if(finite.begin(), finite.end(), [&](auto i) {
                        return factor[i] == boundary;
                    })) continue;
            }
            Indices selected;
            for (const auto i : head)
                if (std::find(denied.begin(), denied.end(), i) == denied.end()) selected.push_back(i);
            const auto actual = book(selected, gross, net);
            // 以保留槽位预算归一。等概率删同样多笔的期望恰好为原头部均值。
            emit(out, day, variant, horizon, "gate_gross", budget, direction, actual.gross, selected.size());
            emit(out, day, variant, horizon, "gate_net", budget, direction, actual.net, selected.size());
            emit(out, day, variant, horizon, "gate_ref_net", budget, direction, reference.net, selected.size());
            emit(out, day, variant, horizon, "gate_delta_gross", budget, direction,
                 actual.gross - reference.gross, selected.size());
            emit(out, day, variant, horizon, "gate_delta_net", budget, direction,
                 actual.net - reference.net, selected.size());
            emit(out, day, variant, horizon, "gate_delta_win", budget, direction,
                 actual.win - reference.win, selected.size());
        }
    }
}

void calculate(std::istream& in, std::ostream& out) {
    std::uint32_t days = 0, columns = 0;
    in.read(reinterpret_cast<char*>(&days), sizeof(days));
    in.read(reinterpret_cast<char*>(&columns), sizeof(columns));
    if (!in || days < 1 || days > 566 || columns <= first_candidate || columns > 1024)
        throw std::runtime_error("Invalid panel header");
    std::vector<char> category(columns - first_candidate);
    in.read(category.data(), category.size());
    if (!in) throw std::runtime_error("Truncated candidate types");
    out << "day,variant,horizon,metric,budget,direction,value,n\n" << std::setprecision(12);
    for (std::size_t day = 0; day < days; ++day) {
        std::uint32_t n = 0;
        in.read(reinterpret_cast<char*>(&n), sizeof(n));
        if (!in || n == 0 || n > 10000)
            throw std::runtime_error("Invalid session rows at " + std::to_string(day) +
                                     ": " + std::to_string(n));
        std::vector<Series> data(columns, Series(n));
        for (auto& column : data)
            in.read(reinterpret_cast<char*>(column.data()), n * sizeof(double));
        if (!in) throw std::runtime_error("Truncated session");
        std::array<std::array<Indices, 3>, 2> heads;
        for (int h = 0; h < 2; ++h) {
            Indices names;
            for (std::size_t i = 0; i < n; ++i)
                if (valid(data[h][i])) names.push_back(i);
            names = ordered(data[h], names, true);
            if (names.empty()) continue;
            for (std::size_t j = 0; j < budgets.size(); ++j) {
                const auto top = count(names.size(), budgets[j]);
                auto& head = heads[h][j];
                head = upper_with_ties(data[h], names, top);
                const auto base = book(head, data[2 + h * 2], data[3 + h * 2]);
                emit(out, day, columns, h, "b0_gross", j, 0, base.gross, top);
                emit(out, day, columns, h, "b0_net", j, 0, base.net, top);
                emit(out, day, columns, h, "b0_win", j, 0, base.win, top);
            }
        }
        for (std::size_t j = first_candidate; j < columns; ++j) {
            for (int h = 0; h < 2; ++h) {
                signals(out, day, j - first_candidate, h, data[j], data[h], data[2 + h * 2],
                        data[11], data[12], data[13]);
                gate(out, day, j - first_candidate, h, data[j],
                     data[2 + h * 2], data[3 + h * 2], heads[h], category[j - first_candidate]);
            }
            for (int h = 2; h < 6; ++h)
                signals(out, day, j - first_candidate, h, data[j], data[1], data[4 + h],
                        data[11], data[12], data[13]);
            for (const int horizon : {2, 5, 6}) {
                for (std::size_t budget = 0; budget < budgets.size(); ++budget) {
                    const auto& head = heads[1][budget];
                    if (head.size() < 4) continue;
                    Series factor, outcome;
                    for (const auto i : head) {
                        if (valid(data[j][i]) && valid(data[4 + horizon][i])) {
                            factor.push_back(data[j][i]);
                            outcome.push_back(data[4 + horizon][i]);
                        }
                    }
                    if (factor.size() >= 4)
                        emit(out, day, j - first_candidate, horizon, "exit_head_rank_ic",
                             budget, 0, correlation(ranks(factor), ranks(outcome)), factor.size());
                }
            }
        }
    }
    if (in.peek() != std::char_traits<char>::eof())
        throw std::runtime_error("Unexpected trailing panel bytes");
}
}

int main(int argc, char** argv) {
    if (argc != 3) {
        std::cerr << "usage: sse_role_screen panel.bin daily-metrics.csv\n";
        return 2;
    }
    try {
        std::ifstream input(argv[1], std::ios::binary);
        std::ofstream output(argv[2]);
        if (!input || !output) throw std::runtime_error("Cannot open panel or output");
        calculate(input, output);
        output.close();
        if (!output) throw std::runtime_error("Cannot write metrics");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
