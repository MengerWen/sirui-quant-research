#include "v2_stage1_metrics.hpp"

#include <array>
#include <chrono>
#include <cstdint>
#include <exception>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <random>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_map>

namespace {
using stage1::Value;
using stage1::DailySeries;
using Vector = std::vector<double>;
using Index = std::vector<std::size_t>;
constexpr auto missing = std::numeric_limits<double>::quiet_NaN();
constexpr int start = 20240701, end = 20261030;
constexpr std::array<double, 3> fractions{.01, .025, .05};
constexpr std::array<const char*, 4> horizons{"morning", "close", "t1", "t3"};
constexpr std::array<const char*, 4> periods{"full", "oof", "seen", "late82"};
constexpr std::array<const char*, 27> names{
    "auction_f54_product", "auction_f54_agree", "auction_f54_difference",
    "auction_f70_product", "auction_f70_agree", "auction_f70_difference",
    "auction_f72_product", "auction_f72_agree", "auction_f72_difference",
    "relay_lag", "relay_product", "relay_run_days", "relay_acceleration", "relay_impact_decay",
    "crowd_residual", "crowd_market", "crowd_industry", "crowd_old_direction",
    "load_cancel_order_slope", "load_cancel_submit_acceleration", "load_prior_lunch_restart",
    "load_prior_lunch_to_close", "price_prior_intraday_reversal", "price_prior_range",
    "price_prior_volume_surprise", "price_prior_close_location", "price_prior_5d_reversal"};
enum Column : std::size_t {
    code, industry, i25, f54, f70, f72, b0morning, b0close,
    open, high, low, close, prev_close, volume, midmorning, midclose,
    ask_entry, mid_entry, bid_morning, bid_close, entry_fraction, morning_fraction, close_fraction,
    morning_quote_mark, base_width,
};

Value optional(double value) { return std::isfinite(value) ? Value(value) : std::nullopt; }
double number(Value value) { return value.value_or(missing); }
double ratio(double a, double b) { return a >= 0 && b > 0 ? a / b : missing; }
double returned(double a, double b) { return ratio(a, b) - 1; }
double net(double a, double b) { return a > 0 ? ratio(a, b) * (1 - .00059) - (1 + .00009) : missing; }

double valued_window(double entry_price, double bought, double exit_price, double sold, double mark) {
    if (bought == 0) return 0;
    if (!(bought > 0 && bought <= 1 && sold >= 0 && sold <= 1 && entry_price > 0)) return missing;
    const double paired = sold > 0 ? sold * net(exit_price, entry_price) : 0.;
    const double held = sold < 1 && mark > 0 ? (1 - sold) * (returned(mark, entry_price) - .00009)
                          : sold == 1 ? 0. : missing;
    return bought * (paired + held);
}

template <class T> T read(std::istream& input) {
    T value{};
    if (!input.read(reinterpret_cast<char*>(&value), sizeof value)) throw std::runtime_error("short input");
    return value;
}

struct Day {
    int date{};
    std::vector<Vector> columns;
    std::vector<std::vector<std::uint16_t>> ordinal;
    std::unordered_map<int, std::size_t> by_code;

    std::size_t size() const { return columns[code].size(); }

    double by_name(int security, std::size_t column) const {
        const auto found = by_code.find(security);
        return found == by_code.end() ? missing : columns[column][found->second];
    }
};

struct Panel {
    std::vector<std::string> columns;
    std::vector<Day> days;
    std::size_t legacy{}, ordinal{};
};

Panel load(std::istream& input, bool fixture) {
    if (read<std::array<char, 8>>(input) != std::array{'S','1','E','C','0','0','0','1'}) {
        throw std::runtime_error("invalid input signature");
    }
    const auto days = read<std::uint32_t>(input), width = read<std::uint32_t>(input);
    if (!days || days > 586 || width < base_width || width > 500) throw std::runtime_error("invalid input size");
    Panel panel;
    panel.legacy = read<std::uint32_t>(input);
    panel.ordinal = width;
    if (panel.legacy < base_width || panel.legacy > width) throw std::runtime_error("invalid legacy boundary");
    for (std::uint32_t col = 0; col < width; ++col) {
        const auto length = read<std::uint32_t>(input);
        if (!length || length > 512) throw std::runtime_error("invalid column name");
        std::string name(length, '\0');
        if (!input.read(name.data(), length)) throw std::runtime_error("short column header");
        if (name.starts_with("ord__")) {
            panel.ordinal = std::min(std::size_t(col), panel.ordinal);
            name.erase(0, 5);
        } else if (panel.ordinal != width) {
            throw std::runtime_error("ordinary column after ordinal block");
        }
        panel.columns.push_back(std::move(name));
    }
    int previous = 0;
    std::array<int, 3> counts{};
    for (std::uint32_t i = 0; i < days; ++i) {
        Day day;
        day.date = read<std::uint32_t>(input);
        if (day.date <= previous || day.date < 20240501 || day.date > end) throw std::runtime_error("date outside signed span");
        previous = day.date;
        if (day.date >= start) ++counts[day.date <= 20250930 ? 0 : day.date <= 20260630 ? 1 : 2];
        const auto rows = read<std::uint32_t>(input);
        if (!rows || rows > 4500) throw std::runtime_error("invalid daily rows");
        Vector values(rows * panel.ordinal);
        if (!input.read(reinterpret_cast<char*>(values.data()), values.size() * sizeof(double))) {
            throw std::runtime_error("short daily matrix");
        }
        day.columns.assign(panel.ordinal, Vector(rows));
        for (std::size_t r = 0; r < rows; ++r) {
            for (std::size_t c = 0; c < panel.ordinal; ++c) day.columns[c][r] = values[r * panel.ordinal + c];
            double security = day.columns[code][r];
            if (!(security >= 0 && security < 1000000 && std::floor(security) == security) ||
                !day.by_code.emplace(int(security), r).second) throw std::runtime_error("invalid or duplicate stock");
        }
        const auto extra = width - panel.ordinal;
        if (extra) {
            std::vector<std::uint16_t> encoded(rows * extra);
            if (!input.read(reinterpret_cast<char*>(encoded.data()), encoded.size() * sizeof(encoded[0]))) {
                throw std::runtime_error("short daily ordinal block");
            }
            day.ordinal.assign(extra, std::vector<std::uint16_t>(rows));
            for (std::size_t r = 0; r < rows; ++r) {
                for (std::size_t c = 0; c < extra; ++c) day.ordinal[c][r] = encoded[r * extra + c];
            }
        }
        panel.days.push_back(std::move(day));
    }
    if (!fixture && (counts != std::array{308, 176, 82} || panel.days.back().date != end)) {
        throw std::runtime_error("frozen segment count differs");
    }
    if (input.peek() != EOF) throw std::runtime_error("trailing input data");
    return panel;
}

struct CenterScale {
    double sum{}, squares{};
    int n{};
    void add(double x) {
        if (!std::isfinite(x)) return;
        sum += x;
        squares += x * x;
        ++n;
    }
    double mean() const { return n ? sum / n : missing; }
    double sd() const { return n ? std::sqrt(std::max(0., squares / n - mean() * mean())) : missing; }
    double z(double x) const { return sd() > 1e-12 ? (x - mean()) / sd() : missing; }
};

struct Features {
    std::vector<Vector> x;
    Vector gap, prior_ret, old_relay, old_crowd;
    std::array<double, 3> crowd{};
};

double lag(const Panel& p, std::size_t t, int security, std::size_t offset, std::size_t field) {
    return offset <= t ? p.days[t-offset].by_name(security, field) : missing;
}

double reference_gap(const Day& day, std::size_t row) {
    return returned(day.columns[open][row], day.columns[prev_close][row]);
}

double leave_one_out(const stage1::CrossSection& group, double value) {
    return number(group.excluding(value, 1, 5));
}

std::uint32_t industry_for(const Day& day, std::size_t row) {
    const auto value = day.columns[industry][row];
    return std::isfinite(value) ? std::uint32_t(value) : 0;
}

struct CommonFlow { Vector stock, market, sector; };

CommonFlow common_flow(const Day& day, const Panel& p, std::size_t t) {
    CommonFlow flow{Vector(day.size(), missing), Vector(day.size(), missing), Vector(day.size(), missing)};
    stage1::CrossSection market;
    std::unordered_map<std::uint32_t, stage1::CrossSection> industry_flow;
    for (std::size_t r = 0; r < day.size(); ++r) {
        const auto security = int(day.columns[code][r]);
        const double value = day.columns[f54][r];
        CenterScale scale;
        for (std::size_t k = 1; k <= 20; ++k) scale.add(lag(p, t, security, k, f54));
        if (scale.n < 10 || scale.sd() <= 1e-10 || !std::isfinite(value)) continue;
        const double z = std::clamp(value / scale.sd(), -8., 8.);
        flow.stock[r] = z;
        market.add(z, 1);
        if (const auto g = industry_for(day, r)) industry_flow[g].add(z, 1);
    }
    for (std::size_t r = 0; r < day.size(); ++r) {
        const auto g = industry_for(day, r);
        const double z = flow.stock[r];
        if (!g || !std::isfinite(z)) continue;
        flow.market[r] = leave_one_out(market, z);
        flow.sector[r] = leave_one_out(industry_flow.at(g), z) - flow.market[r];
    }
    return flow;
}

double past_neutralized(const Panel& p, const std::vector<CommonFlow>& history, std::size_t t, std::size_t r) {
    const auto& current = history[t];
    const double market = current.market[r], sector = current.sector[r];
    if (!std::isfinite(market) || !std::isfinite(sector)) return missing;
    const auto security = int(p.days[t].columns[code][r]);
    CenterScale a, b, y;
    double ab = 0, ay = 0, by = 0;
    for (std::size_t k = t > 20 ? t - 20 : 0; k < t; ++k) {
        const auto pos = p.days[k].by_code.find(security);
        if (pos == p.days[k].by_code.end()) continue;
        const auto j = pos->second;
        const auto& previous = history[k];
        const double x = previous.market[j], z = previous.sector[j], f = previous.stock[j];
        if (!std::isfinite(x) || !std::isfinite(z) || !std::isfinite(f)) continue;
        a.add(x); b.add(z); y.add(f);
        ab += x * z; ay += x * f; by += z * f;
    }
    if (y.n < 10) return missing;
    // Fixed ridge regularizes only the two common-flow slopes.
    const double aa = a.squares - a.sum * a.mean() + .05 * y.n;
    const double bb = b.squares - b.sum * b.mean() + .05 * y.n;
    ab -= a.sum * b.mean(); ay -= a.sum * y.mean(); by -= b.sum * y.mean();
    const double determinant = aa * bb - ab * ab;
    const double a_beta = (ay * bb - by * ab) / determinant;
    const double b_beta = (by * aa - ay * ab) / determinant;
    return current.stock[r] - y.mean() - a_beta * (market - a.mean()) - b_beta * (sector - b.mean());
}

std::array<double, 3> crowd_signals(const Day& day, const Panel& p, const std::vector<CommonFlow>& history,
                                    std::size_t t, Features& out) {
    stage1::CrossSection raw_market;
    for (const auto raw : day.columns[f54]) if (std::isfinite(raw)) raw_market.add(raw, 1);
    stage1::CrossSection residual;
    std::unordered_map<std::uint32_t, stage1::CrossSection> industry_residual;
    Vector weights(day.size(), missing);
    for (std::size_t r = 0; r < day.size(); ++r) {
        const double raw = day.columns[f54][r];
        if (std::isfinite(raw) && raw_market.count > 5) {
            const auto same = raw > 0 ? raw_market.positive - 1 : raw < 0 ? raw_market.negative - 1 : 0;
            out.old_crowd[r] = double(same) / (raw_market.count - 1);
            out.x[17][r] = out.old_crowd[r];
        }
        const auto g = industry_for(day, r);
        if (!g) continue;
        const double e = past_neutralized(p, history, t, r);
        if (!std::isfinite(e)) continue;
        out.x[14][r] = e;
        const auto security = int(day.columns[code][r]);
        const double amount = lag(p, t, security, 1, volume) * lag(p, t, security, 1, close);
        if (!(amount > 0)) continue;
        const double weight = std::sqrt(amount);
        weights[r] = weight;
        residual.add(e, weight);
        industry_residual[g].add(e, weight);
    }
    CenterScale sector_sync;
    for (const auto& [g, group] : industry_residual) {
        (void)g;
        sector_sync.add(number(group.synchronization()));
    }
    for (std::size_t r = 0; r < day.size(); ++r) {
        const auto e = out.x[14][r];
        const auto w = weights[r];
        if (!std::isfinite(w)) continue;
        out.x[15][r] = e * number(residual.excluding(e, w, 5));
        out.x[16][r] = e * number(industry_residual.at(industry_for(day, r)).excluding(e, w, 5));
    }
    return {number(residual.synchronization()), sector_sync.mean(), number(raw_market.same_sign())};
}

void load_features(const Panel& p, std::size_t t, std::size_t r, Features& out) {
    const auto& d = p.days[t];
    const auto at = [&](std::size_t cut, std::size_t metric) { return d.columns[base_width + 4*cut + metric][r]; };
    std::array<double, 6> x{};
    for (std::size_t k = 1; k < x.size(); ++k) x[k] = ratio(at(k, 2)-at(0, 2), at(k, 0)-at(0, 0));
    if (std::all_of(x.begin() + 1, x.end(), [](double v) { return std::isfinite(v); })) {
        // Regression on equally spaced minutes 1..5, centered at minute 3.
        out.x[18][r] = (-2*x[1] - x[2] + x[4] + 2*x[5]) / 10.;
    }
    out.x[19][r] = number(stage1::acceleration({stage1::open, optional(at(0, 3))},
                                    {stage1::clock(9, 32), optional(at(2, 3))},
                                    {stage1::open5, optional(at(5, 3))}));
    const auto security = int(d.columns[code][r]);
    const auto orders = [&](std::size_t cut) { return lag(p, t, security, 1, base_width + 4*cut); };
    out.x[20][r] = ratio(orders(9)-orders(8), orders(7)-orders(6));
    out.x[21][r] = ratio(orders(9)-orders(8), orders(11)-orders(10));
}

Features features(const Panel& p, const std::vector<CommonFlow>& history, std::size_t t) {
    const auto& d = p.days[t];
    Features out{std::vector<Vector>(names.size(), Vector(d.size(), missing)), Vector(d.size(), missing),
                 Vector(d.size(), missing), Vector(d.size(), missing), Vector(d.size(), missing), {}};
    std::array<CenterScale, 4> scale{};
    std::unordered_map<std::uint32_t, CenterScale> gap_industry;
    CenterScale gap_market;
    for (std::size_t r = 0; r < d.size(); ++r) {
        for (std::size_t k = 0; k < scale.size(); ++k) scale[k].add(d.columns[i25+k][r]);
        out.gap[r] = reference_gap(d, r);
        gap_market.add(out.gap[r]);
        const double group = d.columns[industry][r];
        if (std::isfinite(group) && group > 0) gap_industry[std::uint32_t(group)].add(out.gap[r]);
    }
    for (std::size_t r = 0; r < d.size(); ++r) {
        const double auction = d.columns[i25][r];
        for (std::size_t k = 0; k < 3; ++k) {
            const double flow = d.columns[f54+k][r];
            if (!std::isfinite(flow) || !std::isfinite(auction)) continue;
            const double a = scale[0].z(auction), f = scale[k+1].z(flow);
            out.x[3*k][r] = a * f;
            out.x[3*k+1][r] = stage1::sign(auction) == stage1::sign(flow);
            out.x[3*k+2][r] = f - a;
        }
        const auto security = int(d.columns[code][r]);
        const auto prior = [&](std::size_t k, std::size_t field) { return lag(p, t, security, k, field); };
        const double current = d.columns[f54][r];
        const std::array<Value, 3> hist{optional(prior(1, f54)), optional(prior(2, f54)), optional(prior(3, f54))};
        const auto relay = stage1::relay(optional(current), hist);
        out.x[9][r] = number(relay.weighted_flow);
        out.x[10][r] = number(relay.interaction);
        if (relay.weighted_flow) {
            int length = 0;
            for (const auto x : hist) {
                if (!stage1::sign(current) || stage1::sign(*x) != stage1::sign(current)) break;
                ++length;
            }
            out.x[11][r] = length;
            out.x[12][r] = current - *relay.weighted_flow;
        }
        const double group = d.columns[industry][r];
        const auto sector = std::isfinite(group) ? gap_industry.find(std::uint32_t(group)) : gap_industry.end();
        const double gap_ref = sector != gap_industry.end() && sector->second.n >= 6 ? sector->second.mean() : gap_market.mean();
        if (hist[0]) out.x[13][r] = stage1::sign(*hist[0]) * (out.gap[r] - gap_ref);
        out.prior_ret[r] = returned(prior(1, close), prior(1, prev_close));
        double old = 0, carry = 1;
        CenterScale volumes;
        for (std::size_t k = 1; k <= 5; ++k) {
            old += prior(k, f54) / 5;
            carry *= ratio(prior(k, close), prior(k, prev_close));
        }
        for (std::size_t k = 2; k <= 20; ++k) volumes.add(std::log(prior(k, volume)));
        out.old_relay[r] = old;
        if (p.legacy > base_width) load_features(p, t, r, out);
        out.x[22][r] = -returned(prior(1, close), prior(1, open));
        out.x[23][r] = returned(prior(1, high), prior(1, low));
        if (volumes.n >= 10) out.x[24][r] = std::log(prior(1, volume)) - volumes.mean();
        out.x[25][r] = ratio(prior(1, close)-prior(1, low), prior(1, high)-prior(1, low));
        out.x[26][r] = 1 - carry;
    }
    out.crowd = crowd_signals(d, p, history, t, out);
    return out;
}

struct Outcomes { std::array<Vector, 4> gross, net_return; };

Outcomes outcomes(const Panel& p, std::size_t t) {
    const auto& d = p.days[t];
    Outcomes result;
    for (std::size_t h = 0; h < horizons.size(); ++h) {
        result.gross[h].resize(d.size(), missing);
        result.net_return[h].resize(d.size(), missing);
        for (std::size_t r = 0; r < d.size(); ++r) {
            const double entry = d.columns[ask_entry][r];
            const double bought = d.columns[entry_fraction][r];
            if (h < 2) {
                result.gross[h][r] = d.columns[midmorning+h][r];
                const double mid_mark = d.columns[mid_entry][r] * (1 + result.gross[h][r]);
                const double morning_mark = mid_mark > 0 ? mid_mark : d.columns[morning_quote_mark][r];
                const double mark = h == 0 ? morning_mark : d.columns[close][r];
                result.net_return[h][r] = valued_window(entry, bought, d.columns[bid_morning+h][r],
                                                        d.columns[morning_fraction+h][r], mark);
                continue;
            }
            const std::size_t duration = h == 2 ? 1 : 3;
            if (t + duration >= p.days.size()) continue;
            const int security = int(d.columns[code][r]);
            double adjusted = d.columns[close][r];
            for (std::size_t j = 1; j <= duration; ++j) {
                const auto& day = p.days[t+j];
                adjusted *= ratio(day.by_name(security, close), day.by_name(security, prev_close));
            }
            result.gross[h][r] = returned(adjusted, d.columns[mid_entry][r]);
            result.net_return[h][r] = bought == 0 ? 0. : bought * net(adjusted, entry);
        }
    }
    return result;
}

struct RankedColumn {
    const Vector& values;
    Index sorted;
    Index ends;
    Vector marginal;
    RankedColumn(const Vector& input, const Index& pool) : values(input), marginal(input.size(), missing) {
        for (const auto i : pool) if (std::isfinite(values[i])) sorted.push_back(i);
        std::sort(sorted.begin(), sorted.end(), [&](auto a, auto b) { return values[a] < values[b]; });
        for (std::size_t first = 0; first < sorted.size();) {
            std::size_t last = first + 1;
            while (last < sorted.size() && values[sorted[first]] == values[sorted[last]]) ++last;
            ends.push_back(last);
            const double average = (first + last + 1) / 2.;
            for (auto k = first; k < last; ++k) marginal[sorted[k]] = average;
            first = last;
        }
    }

    int common_ranks(const Vector& other, Vector& ranks) const {
        int count = 0;
        std::size_t first = 0;
        for (const auto last : ends) {
            int tied = 0;
            for (auto k = first; k < last; ++k) tied += std::isfinite(other[sorted[k]]);
            const double average = count + (tied + 1) / 2.;
            for (auto k = first; k < last; ++k) if (std::isfinite(other[sorted[k]])) ranks[sorted[k]] = average;
            count += tied;
            first = last;
        }
        return count;
    }
};

Value pair_rank(const RankedColumn& a, const RankedColumn& b, std::size_t pool_n, Vector& x, Vector& y) {
    const bool a_full = a.sorted.size() == pool_n, b_full = b.sorted.size() == pool_n;
    const int n = b_full ? int(a.sorted.size()) : a.common_ranks(b.values, x);
    if (n < 20) return {};
    if (n != (a_full ? int(b.sorted.size()) : b.common_ranks(a.values, y))) {
        throw std::logic_error("pair coverage mismatch");
    }
    const auto& xr = b_full ? a.marginal : x;
    const auto& yr = a_full ? b.marginal : y;
    const double center = (n + 1) / 2.;
    double cross = 0, xx = 0, yy = 0;
    for (auto r : a.sorted) {
        if (!std::isfinite(b.values[r])) continue;
        const double dx = xr[r] - center, dy = yr[r] - center;
        cross += dx * dy;
        xx += dx * dx;
        yy += dy * dy;
    }
    return xx > 0 && yy > 0 ? optional(cross / std::sqrt(xx * yy)) : std::nullopt;
}

struct HeadResult { double base, combined, equal_random, random_draw; std::size_t base_n, active_n; };

Index shortlist(const Vector& scores, double fraction) {
    auto sorted = scores;
    const auto rank = std::size_t(std::ceil(fraction * double(scores.size()))) - 1;
    std::nth_element(sorted.begin(), sorted.begin() + rank, sorted.end(), std::greater<double>{});
    Index indices;
    for (std::size_t i = 0; i < scores.size(); ++i) if (scores[i] >= sorted[rank]) indices.push_back(i);
    return indices;
}

double portfolio(const Vector& net_returns, const Index& head, std::size_t denom) {
    double total = 0;
    for (auto r : head) total += net_returns[r];
    return total * 10000. / denom;
}

HeadResult head_result(const Vector& base, const Vector& factor, const Vector& net_returns,
                       double fraction, bool gate, std::uint32_t seed) {
    const auto original = shortlist(base, fraction);
    const double before = portfolio(net_returns, original, original.size());
    if (gate) {
        auto offered = original;
        std::stable_sort(offered.begin(), offered.end(), [&](auto a, auto b) {
            const double x = std::isfinite(factor[a]) ? factor[a] : -std::numeric_limits<double>::infinity();
            const double y = std::isfinite(factor[b]) ? factor[b] : -std::numeric_limits<double>::infinity();
            return x > y;
        });
        const auto known = std::count_if(offered.begin(), offered.end(), [&](auto i) { return std::isfinite(factor[i]); });
        const auto remove = std::min(std::size_t(known), std::size_t(std::floor(.2 * offered.size())));
        if (!remove) return {before, missing, missing, missing, original.size(), original.size()};
        offered.erase(offered.begin(), offered.begin() + remove);
        auto random = original;
        std::mt19937 generator(seed);
        std::shuffle(random.begin(), random.end(), generator);
        random.resize(offered.size());
        return {before, portfolio(net_returns, offered, original.size()),
                before * (double(offered.size()) / original.size()), portfolio(net_returns, random, original.size()),
                original.size(), offered.size()};
    }
    auto blend = c1::average_rank(base);
    const auto rank = c1::average_rank(factor);
    for (std::size_t i = 0; i < blend.size(); ++i) blend[i] += rank[i];
    const auto modified = shortlist(blend, fraction);
    return {before, portfolio(net_returns, modified, modified.size()), missing, missing, original.size(), modified.size()};
}

struct Top {
    DailySeries base, added, delta, equal_random, uplift_vs_random, random_draw;
    std::size_t base_n{}, active_n{}, intended_days{};
    void add(int t, HeadResult head) {
        base_n += head.base_n;
        active_n += head.active_n;
        ++intended_days;
        if (!std::isfinite(head.base) || !std::isfinite(head.combined)) return;
        base.add(t, head.base);
        added.add(t, head.combined);
        delta.add(t, head.combined - head.base);
        equal_random.add(t, optional(head.equal_random));
        uplift_vs_random.add(t, optional(head.combined - head.equal_random));
        random_draw.add(t, optional(head.random_draw));
    }
};

struct Overlap {
    double sum{};
    std::size_t n{};
    void add(Value value) {
        if (value) { sum += *value; ++n; }
    }
};

struct Metric {
    std::size_t rows{}, days{};
    std::array<DailySeries, 4> rank, pic;
    std::array<std::array<Top, 3>, 4> head;
    std::vector<Overlap> peers;
};

struct Group {
    std::string name;
    std::array<std::array<Metric, names.size()>, 4> periods;
    std::array<std::array<DailySeries, 3>, 4> sync;
    std::array<std::size_t, 4> stocks{};
};

int period(int day) { return day <= 20250930 ? 1 : day <= 20260630 ? 2 : 3; }

Vector sector_residual(const Day& d, const Index& pool, const Vector& y) {
    CenterScale market;
    std::unordered_map<std::uint32_t, CenterScale> industry_y;
    for (auto r : pool) {
        market.add(y[r]);
        const auto g = d.columns[industry][r];
        if (std::isfinite(g) && g > 0) industry_y[std::uint32_t(g)].add(y[r]);
    }
    Vector residual(d.size(), missing);
    for (const auto r : pool) {
        const auto g = d.columns[industry][r];
        const auto sector = std::isfinite(g) ? industry_y.find(std::uint32_t(g)) : industry_y.end();
        residual[r] = y[r] - (sector != industry_y.end() && sector->second.n >= 6 ? sector->second.mean() : market.mean());
    }
    return residual;
}

void overlap(Group& group, const Panel& p, const Day& d, const Features& f, const Index& pool) {
    std::vector<const Vector*> controls{&d.columns[b0morning], &d.columns[b0close], &d.columns[i25],
        &d.columns[f54], &d.columns[f70], &d.columns[f72], &f.gap, &f.prior_ret, &f.old_relay, &f.old_crowd};
    for (std::size_t c = p.legacy; c < p.ordinal; ++c) controls.push_back(&d.columns[c]);
    std::vector<Vector> decoded;
    decoded.reserve(d.ordinal.size());
    for (const auto& c : d.ordinal) {
        auto& values = decoded.emplace_back(d.size(), missing);
        for (const auto r : pool) if (c[r] != 65535) values[r] = c[r];
        controls.push_back(&values);
    }
    std::vector<RankedColumn> ordered;
    ordered.reserve(controls.size());
    for (const auto* column : controls) ordered.emplace_back(*column, pool);
    Vector x(d.size()), y(d.size());
    for (std::size_t c = 0; c < names.size(); ++c) {
        if (c == 17) continue;
        RankedColumn candidate(f.x[c], pool);
        if (candidate.sorted.size() < 20) continue;
        auto& full = group.periods[0][c].peers;
        auto& segment = group.periods[period(d.date)][c].peers;
        full.resize(controls.size());
        segment.resize(controls.size());
        for (std::size_t j = 0; j < controls.size(); ++j) {
            const auto rho = pair_rank(candidate, ordered[j], pool.size(), x, y);
            full[j].add(rho);
            segment[j].add(rho);
        }
    }
}

void evaluate(Group& group, const Panel& p, const Features& f, const Outcomes& y, const Index& pool, int t) {
    const Day& d = p.days[t];
    auto& full = group.periods[0];
    const int split = period(d.date);
    auto& segment = group.periods[split];
    group.stocks[0] += pool.size();
    group.stocks[split] += pool.size();
    std::array<Vector, 4> target;
    for (std::size_t h = 0; h < horizons.size(); ++h) target[h] = sector_residual(d, pool, y.gross[h]);
    for (std::size_t c = 0; c < names.size(); ++c) {
        const auto& feature = f.x[c];
        const auto valid = std::count_if(pool.begin(), pool.end(), [&](auto r) { return std::isfinite(feature[r]); });
        if (!valid) continue;
        for (auto* stats : {&full[c], &segment[c]}) {
            stats->rows += valid;
            ++stats->days;
        }
        for (std::size_t h = 0; h < horizons.size(); ++h) {
            const auto& base = d.columns[h == 0 ? b0morning : b0close];
            const bool gate = 15 <= c && c <= 17;
            const auto f_col = c < 9 ? f54 + c / 3 : f54;
            const std::array<const Vector*, 6> controls{&base, &f.gap, &f.prior_ret, &d.columns[f_col],
                c < 9 ? &d.columns[i25] : nullptr, 9 <= c && c <= 13 ? &f.old_relay : nullptr};
            Vector vx, vy, px, py, score, head_values, net_returns;
            std::vector<Vector> adjustment(std::count_if(controls.begin(), controls.end(), [](auto v) { return v; }));
            for (auto r : pool) {
                const bool given = std::isfinite(feature[r]);
                if (given && std::isfinite(target[h][r])) {
                    vx.push_back(feature[r]);
                    vy.push_back(target[h][r]);
                    if (std::all_of(controls.begin(), controls.end(), [&](auto column) {
                            return !column || std::isfinite((*column)[r]); })) {
                        px.push_back(feature[r]);
                        py.push_back(target[h][r]);
                        std::size_t pos = 0;
                        for (auto column : controls) if (column) adjustment[pos++].push_back((*column)[r]);
                    }
                }
                if ((given || gate) && std::isfinite(base[r])) {
                    score.push_back(base[r]);
                    head_values.push_back(feature[r]);
                    net_returns.push_back(y.net_return[h][r]);
                }
            }
            const auto rank = vx.size() >= 20 ? stage1::rank_ic(vx, vy) : std::nullopt;
            const auto pic = px.size() >= 20 ? stage1::partial_rank_ic(px, py, adjustment) : std::nullopt;
            const int maturity = h < 2 ? 0 : h == 2 ? 1 : 3;
            const bool same_period = std::size_t(t + maturity) < p.days.size() && period(p.days[t+maturity].date) == split;
            for (auto* stats : {&full[c], &segment[c]}) {
                if (stats == &segment[c] && !same_period) continue;
                stats->rank[h].add(t, rank);
                stats->pic[h].add(t, pic);
            }
            if (score.size() < 20) continue;
            for (std::size_t k = 0; k < fractions.size(); ++k) {
                const auto seed = std::uint32_t(d.date) * 1103515245u + std::uint32_t(3*h + k);
                const auto result = head_result(score, head_values, net_returns, fractions[k], gate, seed);
                full[c].head[h][k].add(t, result);
                if (same_period) segment[c].head[h][k].add(t, result);
            }
        }
    }
}

std::string quote(const std::string& value) {
    std::string out = "\"";
    for (const auto c : value) {
        if (c == '"' || c == '\\') out += '\\';
        out += c;
    }
    return out + '"';
}

void numeric(std::ostream& out, Value value) {
    if (value && std::isfinite(*value)) out << *value;
    else out << "null";
}

Value tail(const DailySeries& ds) {
    if (ds.values.size() < 20) return {};
    Vector values;
    for (const auto& [t, value] : ds.values) { (void)t; values.push_back(value); }
    const std::size_t n = std::size_t(std::ceil(.05 * values.size()));
    std::nth_element(values.begin(), values.begin() + n - 1, values.end());
    return std::accumulate(values.begin(), values.begin() + n, 0.) / n;
}

Value win(const DailySeries& ds) {
    if (ds.values.empty()) return {};
    return double(std::count_if(ds.values.begin(), ds.values.end(), [](auto row) { return row.second > 0; })) / ds.values.size();
}

void summary(std::ostream& out, const DailySeries& series) {
    out << "[" << series.values.size() << ',';
    numeric(out, series.mean());
    out << ',';
    numeric(out, series.hac_se(5));
    out << ']';
}

void head_json(std::ostream& out, const Top& head) {
    out << "{\"eligible_days\":" << head.intended_days << ",\"slots\":[" << head.base_n << ',' << head.active_n
        << "],\"base\":";
    summary(out, head.base);
    out << ",\"candidate\":";
    summary(out, head.added);
    out << ",\"delta\":";
    summary(out, head.delta);
    if (!head.equal_random.values.empty()) {
        out << ",\"random_expected\":";
        summary(out, head.equal_random);
        out << ",\"delta_random\":";
        summary(out, head.uplift_vs_random);
        out << ",\"random_draw\":";
        summary(out, head.random_draw);
        for (const auto& [key, series] : std::array<std::pair<const char*, const DailySeries*>, 3>{
                std::pair{"base", &head.base}, {"candidate", &head.added}, {"random_draw", &head.random_draw}}) {
            out << ',' << quote(std::string(key) + "_risk") << ":[";
            numeric(out, win(*series));
            out << ',';
            numeric(out, tail(*series));
            out << ']';
        }
    }
    out << '}';
}

void overlap_json(std::ostream& out, const Metric& m, const Panel& p) {
    const std::array<std::string, 10> keys{"b0_morning", "b0_close", "i25", "f54", "f70", "f72",
        "overnight_gap", "prior_return", "FAM-EXEC-CROSSDAY-001", "FAM-CROWD-SYNC-001_direction_only"};
    bool first = true;
    out << '{';
    for (std::size_t j = 0; j < m.peers.size(); ++j) {
        if (!m.peers[j].n) continue;
        if (!first) out << ',';
        first = false;
        out << quote(j < keys.size() ? keys[j] : p.columns[p.legacy + j - keys.size()]) << ":[";
        out << m.peers[j].n << ',' << m.peers[j].sum / m.peers[j].n;
        out << ']';
    }
    out << '}';
}

void metric_json(std::ostream& out, const Metric& m, const Panel& p) {
    out << "{\"rows\":" << m.rows << ",\"days\":" << m.days << ",\"overlap\":";
    overlap_json(out, m, p);
    out << ",\"quality\":{";
    for (std::size_t h = 0; h < horizons.size(); ++h) {
        if (h) out << ',';
        out << quote(horizons[h]) << ":{\"rank\":";
        summary(out, m.rank[h]);
        out << ",\"pic\":";
        summary(out, m.pic[h]);
        out << ",\"heads\":[";
        for (std::size_t k = 0; k < fractions.size(); ++k) {
            if (k) out << ',';
            head_json(out, m.head[h][k]);
        }
        out << "]}";
    }
    out << "}}";
}

void group_json(std::ostream& out, const Group& group, const Panel& p) {
    out << quote(group.name) << ":{";
    for (std::size_t s = 0; s < periods.size(); ++s) {
        if (s) out << ',';
        out << quote(periods[s]) << ":{\"denominator_rows\":" << group.stocks[s] << ",\"candidates\":{";
        bool first = true;
        for (std::size_t c = 0; c < names.size(); ++c) {
            const auto& m = group.periods[s][c];
            if (!m.rows && m.peers.empty()) continue;
            if (!first) out << ',';
            first = false;
            out << quote(names[c]) << ':';
            metric_json(out, m, p);
        }
        out << "}}";
    }
    out << '}';
}

std::size_t board(int security) {
    if (security >= 600000 && security < 610000) return 1;
    if (security >= 688000 && security < 689000) return 2;
    if (security < 10000) return 1;
    if (security >= 300000 && security < 310000) return 2;
    throw std::runtime_error("unexpected board code: " + std::to_string(security));
}

void inspect(const Panel& p, int date) {
    const auto found = std::find_if(p.days.begin(), p.days.end(), [&](const auto& d) { return d.date == date; });
    if (found == p.days.end()) throw std::runtime_error("unknown inspection date");
    const auto t = std::size_t(found - p.days.begin());
    std::vector<CommonFlow> history;
    for (std::size_t k = 0; k <= t; ++k) history.push_back(common_flow(p.days[k], p, k));
    const auto f = features(p, history, t);
    const auto y = outcomes(p, t);
    std::cout << "{\"names\":[";
    for (std::size_t c = 0; c < names.size(); ++c) {
        if (c) std::cout << ',';
        std::cout << quote(names[c]);
    }
    std::cout << "],\"rows\":[";
    for (std::size_t r = 0; r < found->size(); ++r) {
        if (r) std::cout << ',';
        std::cout << '[' << int(found->columns[code][r]);
        for (const auto& col : f.x) { std::cout << ','; numeric(std::cout, optional(col[r])); }
        for (const auto& col : y.gross) { std::cout << ','; numeric(std::cout, optional(col[r])); }
        std::cout << ']';
    }
    std::cout << "]}\n";
}

void run(const Panel& p, bool sz, bool peers_only) {
    std::array<Group, 3> groups{};
    groups[0].name = sz ? "szse" : "sse";
    groups[1].name = sz ? "sz_main" : "sh_main";
    groups[2].name = sz ? "chinext" : "star";
    const auto started = std::chrono::steady_clock::now();
    std::vector<CommonFlow> history;
    for (std::size_t t = 0; t < p.days.size(); ++t) {
        const auto& day = p.days[t];
        history.push_back(common_flow(day, p, t));
        if (day.date < start) continue;
        const auto x = features(p, history, t);
        const auto y = peers_only ? Outcomes{} : outcomes(p, t);
        std::array<Index, 3> indices;
        for (std::size_t r = 0; r < day.size(); ++r) {
            const int security = int(day.columns[code][r]);
            if (sz == (security >= 600000)) throw std::runtime_error("exchange and code differ");
            indices[0].push_back(r);
            indices[board(security)].push_back(r);
        }
        std::array<std::exception_ptr, 3> errors{};
        const auto evaluate_group = [&](std::size_t j) {
            try {
                overlap(groups[j], p, day, x, indices[j]);
                if (!peers_only) evaluate(groups[j], p, x, y, indices[j], int(t));
            } catch (...) {
                errors[j] = std::current_exception();
            }
        };
        {
            std::jthread main_board(evaluate_group, 1);
            std::jthread growth_board(evaluate_group, 2);
            evaluate_group(0);
        }
        for (const auto& error : errors) if (error) std::rethrow_exception(error);
        for (std::size_t k = 0; k < x.crowd.size(); ++k) {
            groups[0].sync[0][k].add(int(t), optional(x.crowd[k]));
            groups[0].sync[period(day.date)][k].add(int(t), optional(x.crowd[k]));
        }
        if (t % 40 == 0) std::cerr << groups[0].name << ' ' << day.date << '\n';
    }
    std::cout << "{\"schema\":\"sirui.stage1.eclock.market.v1\",\"peers_only\":" << (peers_only ? "true" : "false")
              << ",\"precision\":\"binary64\",\"legacy_columns\":"
              << p.columns.size() - p.legacy << ",\"legacy_names\":[";
    for (std::size_t c = p.legacy; c < p.columns.size(); ++c) {
        if (c != p.legacy) std::cout << ',';
        std::cout << quote(p.columns[c]);
    }
    std::cout << "],\"groups\":{";
    for (std::size_t j = 0; j < groups.size(); ++j) {
        if (j) std::cout << ',';
        group_json(std::cout, groups[j], p);
    }
    std::cout << "},\"market_sync\":{";
    for (std::size_t s = 0; s < periods.size(); ++s) {
        if (s) std::cout << ',';
        std::cout << quote(periods[s]) << ":[";
        for (std::size_t k = 0; k < groups[0].sync[s].size(); ++k) {
            if (k) std::cout << ',';
            summary(std::cout, groups[0].sync[s][k]);
        }
        std::cout << ']';
    }
    std::cout << "},\"compute_wall_seconds\":"
              << std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count() << "}\n";
}
}

int main(int argc, char** argv) {
    try {
        if (argc != 3 && argc != 4) throw std::runtime_error("usage: stage1_eclock INPUT sz|sh [INSPECT_DATE|--peers-only]");
        const std::string market = argv[2];
        if (market != "sz" && market != "sh") throw std::runtime_error("market must be sz or sh");
        std::ifstream input(argv[1], std::ios::binary);
        if (!input) throw std::runtime_error("cannot open input");
        const std::string mode = argc == 4 ? argv[3] : "";
        const auto p = load(input, !mode.empty() && mode != "--peers-only");
        if ((market == "sz" && p.legacy != base_width+48) || (market == "sh" && p.legacy != base_width)) {
            throw std::runtime_error("market and workload columns differ");
        }
        std::cout << std::setprecision(12);
        if (!mode.empty() && mode != "--fixture-screen" && mode != "--peers-only") inspect(p, std::stoi(mode));
        else run(p, market == "sz", mode == "--peers-only");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
