#include "evaluate_ofi.hpp"
#include "arrow_io.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <iomanip>
#include <limits>
#include <numeric>
#include <span>

namespace factor_lab {
namespace {
using namespace research;
using Integer = std::int64_t;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

std::vector<double> doubles(const arrow::Table& data, const std::string& name) {
    const auto values = column_as<arrow::DoubleArray>(data, name, arrow::float64());
    std::vector<double> result;
    result.reserve(static_cast<std::size_t>(data.num_rows()));
    for (Integer i = 0; i < data.num_rows(); ++i)
        result.push_back(values->IsNull(i) ? missing : values->Value(i));
    return result;
}

std::shared_ptr<arrow::Array> nullable_doubles(const std::vector<double>& numbers) {
    arrow::DoubleBuilder builder;
    check(builder.Reserve(static_cast<Integer>(numbers.size())));
    for (const auto number : numbers) check(std::isnan(number) ? builder.AppendNull() : builder.Append(number));
    return take(builder.Finish());
}

double quantile(const std::vector<double>& sorted, double probability) {
    const auto index = static_cast<double>(sorted.size() - 1) * probability;
    const auto lo = static_cast<std::size_t>(index);
    const auto hi = static_cast<std::size_t>(std::ceil(index));
    return std::lerp(sorted[lo], sorted[hi], index - static_cast<double>(lo));
}

struct RollingVariance {
    std::size_t count = 0;
    double mean = 0, sum_squares = 0;
    void add(double x) {
        const auto deviation = x - mean;
        mean += deviation / static_cast<double>(++count);
        sum_squares += deviation * (x - mean);
    }
    void remove(double x) {
        if (count == 1) {
            *this = {};
            return;
        }
        const auto deviation = x - mean;
        mean -= deviation / static_cast<double>(--count);
        sum_squares -= deviation * (x - mean);
    }
};

std::vector<double> average_ranks(const std::vector<double>& values) {
    std::vector<std::size_t> order;
    for (std::size_t i = 0; i < values.size(); ++i)
        if (std::isfinite(values[i])) order.push_back(i);
    std::sort(order.begin(), order.end(), [&](auto a, auto b) { return values[a] < values[b]; });
    std::vector<double> result(values.size(), missing);
    for (std::size_t i = 0; i < order.size();) {
        auto end = i + 1;
        while (end < order.size() && values[order[end]] == values[order[i]]) ++end;
        const auto rank = (static_cast<double>(i + 1) + static_cast<double>(end)) / 2;
        for (; i < end; ++i) result[order[i]] = rank;
    }
    return result;
}

template<class Function>
void grouped_times(const arrow::TimestampArray& timestamps, Function function) {
    for (Integer begin = 0; begin < timestamps.length();) {
        Integer end = begin + 1;
        while (end < timestamps.length() && timestamps.Value(end) == timestamps.Value(begin)) ++end;
        function(static_cast<std::size_t>(begin), static_cast<std::size_t>(end));
        begin = end;
    }
}

double mean_of(const std::vector<double>& values) {
    return values.empty() ? missing :
        std::accumulate(values.begin(), values.end(), 0.0) / static_cast<double>(values.size());
}

double correlation(const std::vector<double>& x, const std::vector<double>& y) {
    if (x.size() < 2) return missing;
    const auto mean_x = mean_of(x), mean_y = mean_of(y);
    double product = 0, size_x = 0, size_y = 0;
    for (std::size_t i = 0; i < x.size(); ++i) {
        const auto dx = x[i] - mean_x, dy = y[i] - mean_y;
        product += dx * dy;
        size_x += dx * dx;
        size_y += dy * dy;
    }
    if (*std::min_element(x.begin(), x.end()) == *std::max_element(x.begin(), x.end()) ||
        *std::min_element(y.begin(), y.end()) == *std::max_element(y.begin(), y.end()))
        return missing;
    return std::clamp(product / std::sqrt(size_x) / std::sqrt(size_y), -1.0, 1.0);
}

double ir(const std::vector<double>& values) {
    if (values.size() < 2) return missing;
    const double mean = mean_of(values);
    double squares = 0;
    for (const auto value : values) squares += (value - mean) * (value - mean);
    return squares > 0 ? mean / std::sqrt(squares / static_cast<double>(values.size() - 1)) : missing;
}

double newey_west_t(const std::vector<double>& values) {
    if (values.size() < 5) return missing;
    const auto mean = mean_of(values);
    const auto maxlag = std::min<std::size_t>(50, static_cast<std::size_t>(std::sqrt(values.size())));
    double variance = 0;
    for (std::size_t lag = 0; lag <= maxlag; ++lag) {
        double covariance = 0;
        for (std::size_t i = lag; i < values.size(); ++i)
            covariance += (values[i] - mean) * (values[i - lag] - mean);
        variance += lag == 0 ? covariance :
            2 * (1 - static_cast<double>(lag) / static_cast<double>(maxlag + 1)) * covariance;
    }
    return variance >= 0 ? mean * static_cast<double>(values.size()) / std::sqrt(variance) : missing;
}

struct Observation {
    std::string_view date, code;
    Integer time;
    double z, rank, future;
};

using Observations = std::vector<const Observation*>;

std::pair<double, double> corr_pair(const Observations& rows, bool use_z_if_constant) {
    std::vector<double> x, rank, y;
    for (const auto* row : rows) {
        x.push_back(row->z);
        rank.push_back(row->rank);
        y.push_back(row->future);
    }
    if (!rank.empty() && use_z_if_constant &&
        *std::min_element(rank.begin(), rank.end()) == *std::max_element(rank.begin(), rank.end()))
        rank = x;
    const auto ic = correlation(x, y);
    const auto ranked_ic = correlation(average_ranks(rank), average_ranks(y));
    return {ic, ranked_ic};
}

struct Metric {
    double ic = missing, rank_ic = missing, raw_ir = missing, daily_ir = missing;
    double positive = missing, nw = missing;
    std::size_t observations = 0;
};

struct TimedCorrelations {
    std::vector<double> ic, rank;
    std::map<std::string_view, std::vector<double>> daily;

    void add(std::string_view date, const std::pair<double, double>& values) {
        if (std::isfinite(values.first)) {
            ic.push_back(values.first);
            daily[date].push_back(values.first);
        }
        if (std::isfinite(values.second)) rank.push_back(values.second);
    }
    Metric summarize() const {
        std::vector<double> means;
        for (const auto& [date, values] : daily) {
            (void)date;
            means.push_back(mean_of(values));
        }
        const auto npos = std::count_if(ic.begin(), ic.end(), [](auto v) { return v > 0; });
        return {mean_of(ic), mean_of(rank), ir(ic), ir(means),
            ic.empty() ? missing : static_cast<double>(npos) / static_cast<double>(ic.size()),
            newey_west_t(ic), ic.size()};
    }
};

bool accumulate_groups(Observations rows, std::map<int, std::vector<double>>& groups) {
    if (rows.size() < 2) return false;
    std::stable_sort(rows.begin(), rows.end(), [](auto* a, auto* b) { return a->z < b->z; });
    std::size_t bins = 1;
    for (std::size_t i = 1; i < rows.size() && bins < 10; ++i)
        bins += rows[i]->z != rows[i - 1]->z;
    if (bins < 2) return false;
    for (std::size_t i = 0; i < rows.size(); ++i) {
        const auto bucket = std::max<std::size_t>(1, (i * bins + rows.size() - 2) / (rows.size() - 1));
        const auto group = static_cast<int>((bucket * 10 + bins - 1) / bins);
        groups[group].push_back(rows[i]->future);
    }
    return true;
}

void emit_metric(std::ostream& out, const Metric& metric, const std::string& prefix,
                 double ls_bps, double monotonic, double cost_bps) {
    auto append = [&](double value) {
        out << ',';
        if (!std::isnan(value)) out << value;
    };
    out << prefix;
    for (const auto number : {metric.ic, metric.rank_ic, metric.raw_ir, metric.daily_ir, metric.positive, metric.nw})
        append(number);
    out << ',' << metric.observations;
    append(ls_bps);
    append(ls_bps - cost_bps);
    out << ',';
    append(monotonic);
    out << '\n';
}

void evaluate(std::ostream& out, const std::vector<Observation>& rows, const std::string& prefix,
              int min_xs_names, double cost_bps) {
    Observations pooled;
    std::map<std::string_view, Observations> by_code;
    for (const auto& row : rows) {
        pooled.push_back(&row);
        by_code[row.code].push_back(&row);
    }
    TimedCorrelations cross_section, time_series;
    std::map<int, std::vector<double>> groups;
    if (by_code.size() > 1 || static_cast<int>(by_code.size()) >= min_xs_names) {
        for (std::size_t start = 0; start < rows.size();) {
            auto end = start + 1;
            while (end < rows.size() && rows[end].time == rows[start].time) ++end;
            const Observations at_time(pooled.begin() + start, pooled.begin() + end);
            std::set<std::string_view> names;
            for (const auto* row : at_time) names.insert(row->code);
            if (static_cast<int>(names.size()) >= min_xs_names)
                cross_section.add(rows[start].date, corr_pair(at_time, false));
            if (by_code.size() > 1) accumulate_groups(at_time, groups);
            start = end;
        }
    }
    if (groups.empty()) accumulate_groups(pooled, groups);
    std::vector<double> group_names, group_returns;
    for (const auto& [group, returns] : groups) {
        group_names.push_back(group);
        group_returns.push_back(mean_of(returns));
    }
    const auto spread = group_returns.size() >= 2 ? (group_returns.back() - group_returns.front()) * 10000 : missing;
    const auto monotonic = correlation(group_names, average_ranks(group_returns));
    const auto [ic, rank] = corr_pair(pooled, true);
    for (const auto& [code, stock] : by_code) {
        (void)code;
        time_series.add("ALL", corr_pair(stock, true));
    }
    const Metric pooled_metric{ic, rank, missing, missing,
        std::isfinite(ic) ? static_cast<double>(ic > 0) : missing, missing, pooled.size()};
    emit_metric(out, cross_section.summarize(), prefix + "cross_section", spread, monotonic, cost_bps);
    emit_metric(out, pooled_metric, prefix + "pooled", spread, monotonic, cost_bps);
    emit_metric(out, time_series.summarize(), prefix + "time_series", spread, monotonic, cost_bps);
}
} // namespace

std::shared_ptr<arrow::Table> preprocess(const std::vector<std::shared_ptr<arrow::Table>>& stocks,
    double winsor_low, double winsor_high, int zscore_minutes) {
    auto combined = take(arrow::ConcatenateTables(stocks, arrow::ConcatenateTablesOptions::Defaults()));
    if (!combined->num_rows()) throw std::runtime_error("no sampled OFI rows");
    auto sorted = take(arrow::compute::SortIndices(combined, arrow::compute::SortOptions({
        arrow::compute::SortKey("dt"), arrow::compute::SortKey("code")})));
    auto panel = take(arrow::compute::Take(combined, sorted)).table();
    const auto timestamps = column_as<arrow::TimestampArray>(*panel, "dt", column(*panel, "dt")->type());
    const auto codes = column_as<arrow::StringArray>(*panel, "code", arrow::utf8());
    const auto dates = column_as<arrow::StringArray>(*panel, "date", arrow::utf8());
    const auto raw = doubles(*panel, "raw_factor");
    auto winsor = raw;
    auto zscore = std::vector<double>(raw.size(), missing);
    auto rank = std::vector<double>(raw.size(), stocks.size() == 1 ? 1.0 : missing);
    if (stocks.size() > 1) {
        grouped_times(*timestamps, [&](std::size_t start, std::size_t end) {
            std::vector<double> valid;
            for (auto i = start; i < end; ++i)
                if (std::isfinite(raw[i])) valid.push_back(raw[i]);
            if (valid.empty()) return;
            std::sort(valid.begin(), valid.end());
            const auto low = quantile(valid, winsor_low), high = quantile(valid, winsor_high);
            for (auto i = start; i < end; ++i) winsor[i] = std::clamp(raw[i], low, high);
        });
    }
    std::map<std::pair<std::string_view, std::string_view>, std::vector<std::size_t>> by_stock_day;
    for (std::size_t i = 0; i < raw.size(); ++i) by_stock_day[{codes->GetView(i), dates->GetView(i)}].push_back(i);
    const auto unit = static_cast<const arrow::TimestampType&>(*timestamps->type()).unit();
    const auto units_per_second = std::array{1.0, 1000.0, 1000000.0, 1000000000.0}.at(unit);
    for (const auto& [key, indices] : by_stock_day) {
        (void)key;
        std::vector<double> steps;
        for (std::size_t i = 1; i < indices.size(); ++i) {
            const auto elapsed = timestamps->Value(indices[i]) - timestamps->Value(indices[i - 1]);
            if (elapsed > 0) steps.push_back(static_cast<double>(elapsed));
        }
        std::sort(steps.begin(), steps.end());
        const auto length = steps.empty() ? 2.0 :
            std::max(2.0, std::ceil(zscore_minutes * 60.0 * units_per_second / quantile(steps, 0.5)));
        if (length >= static_cast<double>(indices.size())) continue;
        const auto window = static_cast<std::size_t>(length);
        RollingVariance rolling;
        std::map<double, std::size_t> frequencies;
        for (std::size_t i = 0; i < indices.size(); ++i) {
            const auto x = winsor[indices[i]];
            if (rolling.count == window && frequencies.size() > 1 && rolling.sum_squares > 0 && std::isfinite(x))
                zscore[indices[i]] = (x - rolling.mean) /
                    std::sqrt(rolling.sum_squares / static_cast<double>(rolling.count - 1));
            if (i >= window && std::isfinite(winsor[indices[i - window]])) {
                const auto old = winsor[indices[i - window]];
                rolling.remove(old);
                if (--frequencies.at(old) == 0) frequencies.erase(old);
            }
            if (std::isfinite(x)) {
                rolling.add(x);
                ++frequencies[x];
            }
        }
    }
    if (stocks.size() > 1) {
        grouped_times(*timestamps, [&](std::size_t start, std::size_t end) {
            const std::vector<double> group(zscore.begin() + start, zscore.begin() + end);
            const auto ranks = average_ranks(group);
            const auto valid = static_cast<double>(std::count_if(group.begin(), group.end(), [](auto x) {
                return std::isfinite(x);
            }));
            for (auto i = start; i < end; ++i)
                if (std::isfinite(ranks[i - start])) rank[i] = ranks[i - start] / valid;
        });
    }
    for (const auto& [name, values] : {
        std::pair{"factor_winsor", &winsor}, {"factor_z", &zscore}, {"factor_rank", &rank}})
        panel = take(panel->AddColumn(panel->num_columns(), arrow::field(name, arrow::float64()),
            std::make_shared<arrow::ChunkedArray>(nullable_doubles(*values))));
    return panel;
}

void write_metrics_header(std::ostream& output) {
    output << "\xef\xbb\xbf" "factor,delta_s,W_s,h_s,label,ic_mode,IC,Rank_IC,ICIR_raw,daily_ICIR,"
        "positive_IC_ratio,Newey_West_t,n_obs,LS_ret_bps,net_LS_bps,turnover,monotonic\n";
    output << std::setprecision(std::numeric_limits<double>::max_digits10);
}

void write_metrics(std::ostream& output, const arrow::Table& panel, Integer delta, Integer window,
    const std::vector<Integer>& horizons, const std::vector<std::string>& labels, int min_xs_names, double cost_bps) {
    const auto dt = column_as<arrow::TimestampArray>(panel, "dt", column(panel, "dt")->type());
    const auto dates = column_as<arrow::StringArray>(panel, "date", arrow::utf8());
    const auto codes = column_as<arrow::StringArray>(panel, "code", arrow::utf8());
    const auto z = doubles(panel, "factor_z"), rank = doubles(panel, "factor_rank");
    for (auto horizon : horizons) {
        for (const auto& label : labels) {
            const auto future = doubles(panel, "ret_" + label + '_' + std::to_string(horizon));
            std::vector<Observation> observations;
            for (std::size_t i = 0; i < z.size(); ++i)
                if (std::isfinite(z[i]) && std::isfinite(rank[i]) && std::isfinite(future[i]))
                    observations.push_back({dates->GetView(i), codes->GetView(i), dt->Value(i), z[i], rank[i], future[i]});
            const auto prefix = "OFI_L1," + std::to_string(delta) + ',' + std::to_string(window) + ',' +
                std::to_string(horizon) + ',' + label + ',';
            evaluate(output, observations, prefix, min_xs_names, cost_bps);
        }
    }
}
} // namespace factor_lab
