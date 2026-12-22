// 每个截面独立排序。按日并行由调用方控制，内核不再启动线程。
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <vector>

namespace {
double quantile(const std::vector<double>& x, double q) {
    const double pos = (x.size() - 1) * q;
    const auto lo = static_cast<std::size_t>(pos);
    const auto hi = static_cast<std::size_t>(std::ceil(pos));
    return x[lo] + (pos - lo) * (x[hi] - x[lo]);
}
double tails(const std::vector<double>& x, int pct) {
    const auto n = (x.size() * pct + 99) / 100;
    double sum = 0.;
    for (std::size_t j = 0; j < n; ++j) sum += x[x.size()-1-j] - x[j];
    return sum / n;
}
}

extern "C" int t0_surface(int n, int nt, const int32_t* starts, const int32_t* stops,
    const double* close, const double* amount, const uint8_t* down, const uint8_t* up,
    double* output) noexcept {
    if (n <= 0 || nt <= 0 || nt > 240 || !starts || !stops || !close || !amount ||
        !down || !up || !output) return 1;
    try {
        std::vector<double> returns, money;
        returns.reserve(n);
        money.reserve(n);
        for (int i = 0; i < nt; ++i) {
            if (starts[i] < 0 || starts[i] >= stops[i] || stops[i] >= 240) return 2;
            returns.clear();
            money.clear();
            auto* out = output + i*10;
            std::fill_n(out, 10, std::numeric_limits<double>::quiet_NaN());
            const auto t = static_cast<std::size_t>(starts[i])*n;
            const auto u = static_cast<std::size_t>(stops[i])*n;
            double total = 0., down_count = 0., up_count = 0.;
            for (int j = 0; j < n; ++j) {
                const double a = close[t+j], b = close[u+j];
                if (!(a > 0. && b > 0.)) continue;
                double r = (b/a - 1.) * 1e4;
                if (!std::isfinite(r) || !std::isfinite(amount[t+j])) return 3;
                returns.push_back(r);
                money.push_back(amount[t+j]);
                total += r;
                down_count += down[u+j];
                up_count += up[u+j];
            }
            out[0] = static_cast<double>(returns.size());
            if (returns.empty()) continue;
            std::sort(money.begin(), money.end());
            out[5] = down_count/out[0];
            out[6] = up_count/out[0];
            out[7] = quantile(money, .1);
            out[8] = quantile(money, .5);
            out[9] = quantile(money, .9);
            if (returns.size() < 2) continue;
            std::sort(returns.begin(), returns.end());
            out[1] = quantile(returns, .75)-quantile(returns, .25);
            out[2] = tails(returns, 10);
            out[3] = tails(returns, 15);
            double mean = total/out[0], ss = 0.;
            for (double x : returns) ss += (x-mean)*(x-mean);
            out[4] = std::sqrt(ss/out[0]);
        }
    } catch (...) { return 4; }
    return 0;
}
