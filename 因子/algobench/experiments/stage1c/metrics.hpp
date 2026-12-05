#pragma once

#include "inputs.hpp"

namespace stage1c {
constexpr double fee_bp = 6.8;
constexpr std::array<int,3> widths{10,25,50};
constexpr std::array<const char*, 4> pool_names{"all","csi1000","csi2000","high_liquidity"};

inline double pearson(const std::vector<double>& x, const std::vector<double>& y) {
    if (x.size() < 3 || x.size() != y.size()) return missing;
    const double mx = mean(x), my = mean(y);
    double product = 0, vx = 0, vy = 0;
    for (std::size_t i = 0; i < x.size(); ++i) {
        product += (x[i] - mx) * (y[i] - my);
        vx += (x[i] - mx) * (x[i] - mx);
        vy += (y[i] - my) * (y[i] - my);
    }
    return vx > 0 && vy > 0 ? product / std::sqrt(vx * vy) : missing;
}
inline std::vector<double> ranks(const std::vector<double>& v) {
    std::vector<std::size_t> order(v.size());
    std::iota(order.begin(), order.end(), 0);
    std::sort(order.begin(), order.end(), [&](auto x, auto y) { return v[x] < v[y]; });
    std::vector<double> result(v.size());
    for (std::size_t beg = 0, end = 0; beg < order.size(); beg = end) {
        end = beg + 1;
        while (end < order.size() && v[order[end]] == v[order[beg]]) ++end;
        for (auto i = beg; i < end; ++i) result[order[i]] = (beg + end - 1) / 2.;
    }
    return result;
}
struct Estimate {
    int n = 0;
    double m = missing, sd = missing, se = missing, t = missing, lower = missing, upper = missing;
};
inline Estimate hac(const std::vector<double>& calendar, int lag = 5) {
    std::vector<double> values;
    for (auto v : calendar) if (std::isfinite(v)) values.push_back(v);
    Estimate result;
    result.n = values.size();
    result.m = mean(values);
    result.sd = sample_sd(values);
    if (values.size() < 2) return result;
    std::vector<double> residual;
    for (auto v : calendar)
        residual.push_back(std::isfinite(v) ? v - result.m : 0.);
    double variance = std::inner_product(residual.begin(), residual.end(), residual.begin(), 0.);
    for (int k = 1; k <= lag && k < static_cast<int>(calendar.size()); ++k)
        variance += 2 * (1. - double(k)/(lag+1))
                    * std::inner_product(residual.begin()+k, residual.end(), residual.begin(), 0.);
    result.se = std::sqrt(std::max(variance, 0.) / (double(result.n) * (result.n-1)));
    if (result.se > 0) result.t = result.m / result.se;
    result.lower = result.m - 1.959963984540054 * result.se;
    result.upper = result.m + 1.959963984540054 * result.se;
    return result;
}
inline Json estimate(const Estimate& s) {
    return {{"n",s.n},{"mean",s.m},{"daily_sd",s.sd},{"hac5_se",s.se},{"hac5_t",s.t},
            {"ci95",{s.lower,s.upper}}};
}

struct Portfolio {
    int pool_n=0, ranked=0, selected=0, admitted=0, valued=0, missing_exit=0, ties=0;
    double gross=missing, net=missing, mid=missing, same_fill_mid=missing;
    double benchmark=missing, benchmark_quote=missing, ic=missing;
    std::array<double,4> styles{missing,missing,missing,missing};
    std::map<int,double> industry;
};
inline std::array<Portfolio,3> portfolios(const Day& day, int h, const std::vector<double>& score,
                                          int pool) {
    std::vector<std::size_t> order, universe;
    std::vector<double> x,y, benchmark, benchmark_quote;
    for (std::size_t i = 0; i < day.stocks.size(); ++i) {
        const auto& stock = day.stocks[i];
        const auto& label = stock.labels[h];
        if (!(stock.pools & (1 << pool)) || !label.eligible) continue;
        universe.push_back(i);
        if (std::isfinite(label.mid)) benchmark.push_back(label.mid * 10'000);
        if (!label.no_long && std::isfinite(label.raw)) benchmark_quote.push_back(label.raw * 10'000);
        if (!std::isfinite(score[i])) continue;
        order.push_back(i);
        if (std::isfinite(label.raw)) {
            x.push_back(score[i]);
            y.push_back(label.raw);
        }
    }
    std::sort(order.begin(), order.end(), [&](auto a, auto b) { return score[a] > score[b]; });
    const auto reference = mean(benchmark);
    const auto ref_quote = mean(benchmark_quote);
    const auto ic = pearson(ranks(x), ranks(y));
    std::map<int,int> base_industry;
    std::array<std::vector<double>,4> base_styles;
    for (const auto i : universe) {
        const auto& style = day.stocks[i].style;
        ++base_industry[style.industry];
        for (int s = 0; s < 4; ++s)
            if (std::isfinite(style.x[s])) base_styles[s].push_back(style.x[s]);
    }
    std::array<Portfolio,3> result;
    for (std::size_t k=0; k<widths.size(); ++k) {
        auto& p = result[k];
        p.pool_n = universe.size();
        p.ranked = order.size();
        p.benchmark = reference;
        p.benchmark_quote = ref_quote;
        p.ic = ic;
        if (order.empty()) continue;
        const auto depth = (widths[k] * order.size() + 999) / 1000;
        const auto boundary = score[order[depth-1]];
        std::map<int,int> exposure;
        std::array<std::vector<double>,4> style_values;
        std::vector<double> gross, mid, mid_matched;
        for (auto i : order) {
            if (score[i] < boundary) break;
            ++p.selected;
            const auto& stock = day.stocks[i];
            const auto& label = stock.labels[h];
            if (label.no_long) continue;
            ++p.admitted;
            if (std::isfinite(label.mid)) mid.push_back(label.mid * 10'000);
            if (!std::isfinite(label.raw)) continue;
            gross.push_back(label.raw * 10'000);
            if (std::isfinite(label.mid)) mid_matched.push_back(label.mid * 10'000);
            ++exposure[stock.style.industry];
            for (int s=0;s<4;++s)
                if (std::isfinite(stock.style.x[s])) style_values[s].push_back(stock.style.x[s]);
        }
        p.valued = gross.size();
        p.missing_exit = p.admitted - p.valued;
        p.ties = p.selected - depth;
        p.gross = p.admitted ? mean(gross) : 0.;
        p.mid = p.admitted ? mean(mid) : 0.;
        p.same_fill_mid = p.admitted ? mean(mid_matched) : 0.;
        p.net = p.gross - (p.valued > 0 ? fee_bp : 0.);
        for (int s=0;s<4;++s) p.styles[s] = mean(style_values[s]) - mean(base_styles[s]);
        if (p.valued)
            for (const auto& [industry, count] : base_industry)
                p.industry[industry] = double(exposure[industry])/p.valued - double(count)/p.pool_n;
    }
    return result;
}
using DayMetrics = std::array<std::array<Portfolio,3>,4>;
inline DayMetrics evaluate(const Day& day, int h, const std::vector<double>& score) {
    require(day.stocks.size() == score.size(), "Evaluation keys do not match");
    DayMetrics result;
    for (int pool=0;pool<4;++pool) result[pool] = portfolios(day,h,score,pool);
    return result;
}
inline Json summarize(const std::vector<const Portfolio*>& data, const std::vector<const Portfolio*>& base,
                       const std::vector<const Portfolio*>& g2, const std::map<int,std::string>& industries) {
    std::vector<double> gross, net, mids, spreads, excess, gross_excess, quote_excess, ic, delta, delta_g2;
    std::array<std::vector<double>,4> style;
    std::map<int,double> industry_sum;
    int exposure_days=0;
    double trade_pnl=0;
    std::int64_t selected=0, admitted=0, valued=0, missing_exit=0, ties=0, ranked=0, pool_n=0;
    for (std::size_t i=0;i<data.size();++i) {
        const auto& p=*data[i];
        gross.push_back(p.gross);
        net.push_back(p.net);
        mids.push_back(p.mid);
        spreads.push_back(p.same_fill_mid-p.gross);
        gross_excess.push_back(p.gross-p.benchmark);
        excess.push_back(p.net-p.benchmark);
        quote_excess.push_back(p.net-p.benchmark_quote);
        ic.push_back(p.ic);
        delta.push_back(base.empty()?missing:p.net-base[i]->net);
        delta_g2.push_back(g2.empty()?missing:p.net-g2[i]->net);
        if (p.valued) {
            ++exposure_days;
            trade_pnl += p.valued * p.net;
            for (const auto& [id,value] : p.industry) industry_sum[id]+=value;
        }
        for (int j=0;j<4;++j) if (std::isfinite(p.styles[j])) style[j].push_back(p.styles[j]);
        selected+=p.selected;admitted+=p.admitted;valued+=p.valued;missing_exit+=p.missing_exit;
        ties+=p.ties;ranked+=p.ranked;pool_n+=p.pool_n;
    }
    auto ic_stat=hac(ic);
    auto net_stat=hac(net);
    auto ex_stat=hac(excess);
    Json weights=Json::object();
    for (const auto& [id,value]:industry_sum)
        weights[id<0?"（行业缺失）":industries.at(id)] = value/exposure_days*100;
    return {{"calendar_days",data.size()},
        {"pool_stock_days",pool_n},{"ranked_stock_days",ranked},{"selected",selected},
        {"admitted",admitted},{"priced",valued},{"missing_exit",missing_exit},{"boundary_ties",ties},
        {"gross_opposite_bp",estimate(hac(gross))},{"gross_mid_bp",estimate(hac(mids))},
        {"matched_quote_spread_bp",estimate(hac(spreads))},
        {"gross_excess_vs_pool_mid_bp",estimate(hac(gross_excess))},
        {"net_opposite_bp",estimate(net_stat)},{"net_excess_vs_pool_mid_bp",estimate(ex_stat)},
        {"net_excess_vs_pool_opposite_bp",estimate(hac(quote_excess))},
        {"net_per_priced_stock_day_bp",valued?trade_pnl/valued:missing},
        {"rank_ic",estimate(ic_stat)},{"icir",ic_stat.sd>0?ic_stat.m/ic_stat.sd:missing},
        {"net_excess_sharpe",ex_stat.sd>0?std::sqrt(252.)*ex_stat.m/ex_stat.sd:missing},
        {"paired_net_vs_retrained_raw_bp",estimate(hac(delta))},
        {"paired_net_vs_frozen_g2_bp",estimate(hac(delta_g2))},
        {"style_exposure_vs_pool",{{"log_float_a_cap",mean(style[0])},{"log_median_turnover",mean(style[1])},
            {"volatility",mean(style[2])},{"beta",mean(style[3])},{"industry_percentage_points",weights},
            {"industry_valued_days",exposure_days}}}};
}
}  // namespace stage1c
