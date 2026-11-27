#include "v2_stage1_metrics.hpp"
#include "../../third_party/nlohmann-json/json.hpp"

#include <array>
#include <chrono>
#include <deque>
#include <iostream>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>

namespace stage1 {
using Json = nlohmann::json;
using Fields = std::map<std::string, double>;

constexpr std::array cuts{
    open, open5, clock(9, 45), clock(11, 25), lunch, restart, clock(13, 5),
    clock(14, 30), continuous_end, close};
constexpr std::array periods{"oof", "seen", "late82", "full"};
constexpr std::array<double, 3> fractions{.01, .025, .05};
constexpr std::array horizons{"lunch", "close", "t1", "t2", "t3"};
constexpr int history_days = 20, min_history = 10;
constexpr double min_common_coverage = .80;

void require(bool condition, std::string_view message) {
    if (!condition) throw std::runtime_error(std::string(message));
}

bool finite(double value) { return std::isfinite(value); }

Value get(const Fields& fields, const std::string& key) {
    auto it = fields.find(key);
    return it == fields.end() ? Value{} : Value(it->second);
}

Value number(const Json& value) {
    if (value.is_null()) return {};
    const double result = value.get<double>();
    require(finite(result), "nonfinite input");
    return result;
}

void set(Fields& fields, const std::string& key, Value value) {
    if (value && finite(*value)) fields.emplace(key, *value);
}

Json nullable(Value value) { return value ? Json(*value) : Json(nullptr); }

int period(const std::string& date) {
    using namespace std::chrono;
    require(date.size() == 10 && date[4] == '-' && date[7] == '-', "invalid date");
    for (std::size_t i = 0; i < date.size(); ++i)
        if (i != 4 && i != 7) require(date[i] >= '0' && date[i] <= '9', "invalid date");
    const year_month_day parsed{year(std::stoi(date.substr(0, 4))),
                               month(std::stoi(date.substr(5, 2))), day(std::stoi(date.substr(8, 2)))};
    require(parsed.ok() && date >= "2024-07-01" && date <= "2026-10-30", "date outside research period");
    require(weekday(sys_days(parsed)) != Saturday && weekday(sys_days(parsed)) != Sunday,
            "calendar contains a weekend");
    if (date <= "2025-09-30") return 0;
    if (date >= "2026-07-01") return 2;
    require(date >= "2025-10-09", "date outside the frozen evaluation segments");
    return 1;
}

std::string board(const std::string& code) {
    require(code.size() == 6 && code.find_first_not_of("0123456789") == std::string::npos,
            "expected a six-digit code");
    if (code.starts_with("00")) return "sz_main";
    if (code.starts_with("30")) return "chinext";
    if (code.starts_with("60")) return "sh_main";
    if (code.starts_with("688")) return "star";
    throw std::runtime_error("security is outside the four boards");
}

std::string market(const std::string& board_name) {
    return board_name == "sz_main" || board_name == "chinext" ? "szse" : "sse";
}

struct Stock {
    std::string code, board_name, market_name, industry, bucket;
    double weight = 1;
    std::map<int, Fields> observations;
    std::map<int, const Json*> outcomes;
    Fields closed;

    Value at(int cut, const std::string& field) const {
        auto it = observations.find(cut);
        return it == observations.end() ? Value{} : get(it->second, field);
    }
};

struct History {
    int day;
    std::string bucket;
    Fields closed;
    std::map<int, double> flows;
    std::map<int, std::array<double, 3>> common;
};

using StockHistory = std::deque<History>;
using HistoryBook = std::map<std::string, StockHistory>;

const History* lag(const StockHistory& past, int day) {
    for (auto it = past.rbegin(); it != past.rend(); ++it)
        if (it->day == day) return &*it;
    return nullptr;
}

void add_dynamics(Fields& current, const Stock& stock, std::size_t pos) {
    const auto endpoint = cuts[pos];
    if (endpoint == restart || endpoint == close) return;
    const auto previous = pos - (endpoint == clock(13, 5) ? 2 : 1);
    for (const std::string field : {"flow", "price_response", "cancel_intensity"}) {
        const Point first{cuts[previous], stock.at(cuts[previous], field)};
        const Point last{endpoint, stock.at(endpoint, field)};
        set(current, "velocity." + field, slope(first, last));
        set(current, "opening." + field, stock.at(open5, field));
        if (previous > 0) {
            const Point earlier{cuts[previous - 1], stock.at(cuts[previous - 1], field)};
            set(current, "acceleration." + field, acceleration(earlier, first, last));
        }
    }
    if (endpoint == clock(13, 5))
        set(current, "restart.flow",
            restart_impulse(stock.at(clock(11, 25), "flow"), stock.at(lunch, "flow"),
                            stock.at(restart, "flow"), stock.at(endpoint, "flow")));
}

void add_execution(Fields& current, const Stock& stock, const StockHistory& history, int day, int cut) {
    for (const std::string side : {"buy", "sell"}) {
        std::vector<double> totals;
        for (const auto& past : history) {
            if (past.day < day - history_days || stock.bucket.empty() || past.bucket != stock.bucket) continue;
            auto value = get(past.closed, "quantity_" + side);
            if (value && *value >= 0) totals.push_back(*value);
        }
        auto velocity = get(current, "velocity.flow");
        if (velocity && side == "sell") *velocity = -*velocity;
        const auto progress_value = progress(stock.at(cut, "quantity_" + side), std::move(totals),
                                             velocity, min_history);
        set(current, "progress." + side, progress_value.ratio);
        set(current, "remaining." + side, progress_value.remaining);
        set(current, "remaining_slope." + side, progress_value.remaining_slope);
    }
    std::array<Value, 3> recent;
    for (std::size_t i = 0; i < recent.size(); ++i) {
        if (auto previous = lag(history, day - 1 - static_cast<int>(i)))
            recent[i] = get(previous->closed, "flow");
    }
    const auto continuation = relay(stock.at(open5, "flow"), recent);
    set(current, "closed_lag_flow", continuation.weighted_flow);
    set(current, "relay", continuation.interaction);
    set(current, "relay_sign_agreement", continuation.sign_agreement);
    if (auto previous = lag(history, day - 1))
        set(current, "impact_decay", impact_decay(get(previous->closed, "impact"),
            stock.at(cut, "log_mid"), get(previous->closed, "log_close"),
            stock.at(cut, "ref_overnight_to_cut")));
}

void add_auction(Fields& current, int cut) {
    if (cut != open5) return;
    const auto imbalance = get(current, "auction_i25"), flow = get(current, "flow");
    set(current, "auction_alignment", product(imbalance, flow));
    set(current, "auction_lock_alignment",
        product(difference(imbalance, get(current, "auction_i20")), flow));
    set(current, "auction_price_response", product(get(current, "auction_alignment"),
                                                   get(current, "concurrent_return")));
}

Value historical_scale(const StockHistory& history, int day, int cut) {
    std::vector<double> flow;
    for (const auto& previous : history) {
        auto it = previous.flows.find(cut);
        if (previous.day >= day - history_days && it != previous.flows.end()) flow.push_back(it->second);
    }
    if (flow.size() < min_history) return {};
    center(flow);
    const double stddev = std::sqrt(dot(flow, flow) / (flow.size() - 1));
    return stddev > 1e-12 ? Value(stddev) : Value{};
}

Value crowd_residual(const StockHistory& history, int day, int cut, const std::array<double, 3>& current) {
    std::vector<double> flow, markets, industries;
    for (const auto& previous : history) {
        auto it = previous.common.find(cut);
        if (previous.day < day - history_days || it == previous.common.end()) continue;
        flow.push_back(it->second[0]);
        markets.push_back(it->second[1]);
        industries.push_back(it->second[2]);
    }
    if (flow.size() < min_history) return {};
    const double n = flow.size();
    const double y_bar = std::accumulate(flow.begin(), flow.end(), 0.) / n;
    const double m_bar = std::accumulate(markets.begin(), markets.end(), 0.) / n;
    const double i_bar = std::accumulate(industries.begin(), industries.end(), 0.) / n;
    center(flow);
    center(markets);
    center(industries);
    const double mm = dot(markets, markets), mi = dot(markets, industries);
    const double ii = dot(industries, industries), det = mm * ii - mi * mi;
    if (mm <= 1e-12 || ii <= 1e-12 || det <= 1e-10 * mm * ii) return {};
    const double ym = dot(flow, markets), yi = dot(flow, industries);
    return current[0] - y_bar - (ym * ii - yi * mi) / det * (current[1] - m_bar)
        - (yi * mm - ym * mi) / det * (current[2] - i_bar);
}

struct CrowdGroup {
    std::size_t eligible = 0;
    CrossSection common, residual;
};

void add_crowding(const std::vector<Stock>& stocks, std::vector<Fields>& fields, const HistoryBook& past,
                  std::vector<History>& today, int day, int cut, const std::set<int>& synchronized) {
    if (!synchronized.contains(cut)) return;
    using GroupKey = std::pair<std::string, std::string>;
    std::map<GroupKey, CrowdGroup> groups;
    std::vector<Value> scaled(stocks.size()), residuals(stocks.size());
    auto group_keys = [](const Stock& row) {
        return std::array<GroupKey, 2>{{{row.market_name, ""}, {row.market_name, row.industry}}};
    };
    for (std::size_t i = 0; i < stocks.size(); ++i) {
        const auto& row = stocks[i];
        auto flow = row.at(cut, "flow");
        auto scale = historical_scale(past.at(row.code), day, cut);
        if (flow && scale) scaled[i] = *flow / *scale;
        const auto [market_group, industry_group] = group_keys(row);
        auto add = [&](CrowdGroup& group) {
            ++group.eligible;
            if (scaled[i]) group.common.add(*scaled[i], row.weight);
        };
        add(groups[market_group]);
        if (!row.industry.empty()) add(groups[industry_group]);
    }
    auto ready = [](const CrowdGroup& group, std::size_t count) {
        return group.eligible && double(count) >= min_common_coverage * group.eligible;
    };
    for (std::size_t i = 0; i < stocks.size(); ++i) {
        const auto& row = stocks[i];
        if (!scaled[i] || row.industry.empty()) continue;
        const auto [market_group, industry_group] = group_keys(row);
        auto& market_stats = groups.at(market_group);
        auto& industry_stats = groups.at(industry_group);
        if (!ready(market_stats, market_stats.common.count) ||
            !ready(industry_stats, industry_stats.common.count)) continue;
        auto market_flow = market_stats.common.excluding(*scaled[i], row.weight, 5);
        auto industry_flow = industry_stats.common.excluding(*scaled[i], row.weight, 5);
        if (!market_flow || !industry_flow) continue;
        const std::array sample{*scaled[i], *market_flow, *industry_flow};
        today[i].common.emplace(cut, sample);
        residuals[i] = crowd_residual(past.at(row.code), day, cut, sample);
        set(fields[i], "common_market", market_flow);
        set(fields[i], "common_industry", industry_flow);
        if (residuals[i]) {
            market_stats.residual.add(*residuals[i], row.weight);
            industry_stats.residual.add(*residuals[i], row.weight);
        }
    }
    for (std::size_t i = 0; i < stocks.size(); ++i) {
        if (!residuals[i]) continue;
        const auto [market_group, industry_group] = group_keys(stocks[i]);
        const auto& market_stats = groups.at(market_group);
        const auto& industry_stats = groups.at(industry_group);
        if (ready(market_stats, market_stats.residual.count)) {
            set(fields[i], "crowd_market", market_stats.residual.synchronization());
            set(fields[i], "residual_common_sign_share", market_stats.residual.same_sign());
        }
        if (ready(industry_stats, industry_stats.residual.count))
            set(fields[i], "crowd_industry", industry_stats.residual.synchronization());
    }
}

struct Candidate {
    std::string name, family;
    std::vector<std::string> controls;
    bool gate = false;
};

std::vector<Candidate> candidates(int cut) {
    std::vector<Candidate> result;
    if (cut == restart || cut == close) return result;
    for (const std::string field : {"flow", "price_response", "cancel_intensity"}) {
        const std::vector<std::string> controls{field, "opening." + field, "volume", "concurrent_return"};
        result.push_back({"velocity." + field, "DIM-CROSS-CLOCK", controls});
        if (cut != open5) result.push_back({"acceleration." + field, "DIM-CROSS-CLOCK", controls});
    }
    if (cut == clock(13, 5))
        result.push_back({"restart.flow", "DIM-CROSS-CLOCK",
            {"flow", "opening.flow", "volume", "concurrent_return"}});
    for (const std::string side : {"buy", "sell"})
        for (const std::string variant : {"progress", "remaining", "remaining_slope"})
            result.push_back({variant + "." + side, "DIM-EXEC-PROGRESS",
                {"quantity_" + side, "share_" + side, "velocity.flow", "seasonality"}});
    for (const std::string variant : {"relay", "relay_sign_agreement", "impact_decay"})
        result.push_back({variant, "DIM-EXEC-CROSSDAY",
            {"old_crossday", "prior_trend", "overnight_gap", "g2", "industry_return", "flow"}});
    for (const std::string variant : {"crowd_market", "crowd_industry"})
        result.push_back({variant, "FAM-CROWD-SYNC",
            {"old_crowd", "old_crowd_sign_share", "common_market", "common_industry",
             "common_withdrawal", "breadth", "spot_futures_flow"}, true});
    if (cut == open5) {
        const std::vector<std::string> controls{"auction_i25", "overnight_gap", "auction_revision", "flow"};
        result.push_back({"auction_alignment", "DIM-AUCTION-CARRY", controls});
        result.push_back({"auction_price_response", "DIM-AUCTION-CARRY", controls});
        auto lock_controls = controls;
        lock_controls.push_back("auction_i20");
        result.push_back({"auction_lock_alignment", "DIM-AUCTION-CARRY", lock_controls});
    }
    return result;
}

struct CorrSummary {
    double rank_sum = 0, pearson_sum = 0, largest_daily = 0;
    std::size_t paired = 0, rank_days = 0, pearson_days = 0, warned_days = 0;
    void add(const std::vector<double>& x, const std::vector<double>& y) {
        paired += x.size();
        if (x.size() < 30) return;
        if (auto r = rank_ic(x, y)) {
            rank_sum += *r;
            ++rank_days;
            largest_daily = std::max(largest_daily, std::abs(*r));
            warned_days += std::abs(*r) >= .95;
        }
        if (auto r = correlation(x, y)) {
            pearson_sum += *r;
            ++pearson_days;
        }
    }
    Json json() const {
        return {{"paired_stock_days", paired}, {"rank_days", rank_days}, {"pearson_days", pearson_days},
            {"mean_rank", nullable(rank_days ? Value(rank_sum / rank_days) : Value{})},
            {"mean_pearson", nullable(pearson_days ? Value(pearson_sum / pearson_days) : Value{})},
            {"max_daily_absolute_rank", nullable(rank_days ? Value(largest_daily) : Value{})},
            {"daily_rank_warnings", warned_days},
            {"warn_mean_absolute_rank_gte_095", rank_days && std::abs(rank_sum / rank_days) >= .95}};
    }
};

Json summary(const DailySeries& series, bool include_daily = false) {
    const auto mean = series.mean(), se = series.hac_se(5);
    Json result{{"days", series.values.size()}, {"mean", nullable(mean)}, {"hac_lag5_se", nullable(se)},
                {"hac_lag5_ci95_low", nullable(mean && se ? Value(*mean - 1.96 * *se) : Value{})}};
    if (include_daily) result["daily_calendar_index_value"] = series.values;
    return result;
}

struct OutcomeMetrics {
    DailySeries rank, pic;
    std::size_t rank_pairs = 0, pic_pairs = 0, portfolio_pairs = 0;
    std::array<DailySeries, fractions.size()> gross, net;
    std::array<std::size_t, fractions.size()> selected_b0{}, selected_plus{};

    Json json() const {
        Json headrooms = Json::array();
        for (std::size_t i = 0; i < fractions.size(); ++i)
            headrooms.push_back({{"fraction", fractions[i]}, {"gross_delta", summary(gross[i])},
                {"net_delta", summary(net[i])}, {"selected_b0", selected_b0[i]},
                {"selected_candidate", selected_plus[i]}});
        return {{"rankic", summary(rank, true)}, {"pic", summary(pic, true)}, {"rank_stock_days", rank_pairs},
            {"pic_stock_days", pic_pairs}, {"portfolio_eligible_stock_days", portfolio_pairs},
            {"heads", headrooms}};
    }
};

struct Metrics {
    std::size_t eligible = 0, present = 0;
    std::map<std::string, CorrSummary> correlations;
    std::map<std::string, OutcomeMetrics> outcomes;

    Json json() const {
        Json corr = Json::object(), labels = Json::object();
        Value peak;
        for (const auto& [peer, stat] : correlations) {
            corr[peer] = stat.json();
            if (stat.rank_days)
                peak = std::max(peak.value_or(0.), std::abs(stat.rank_sum / stat.rank_days));
        }
        for (const auto& [horizon, stat] : outcomes) labels[horizon] = stat.json();
        return {{"eligible_stock_days", eligible}, {"valid_stock_days", present},
            {"coverage", nullable(eligible ? Value(double(present) / eligible) : Value{})},
            {"max_absolute_mean_rank", nullable(peak)}, {"correlations", corr}, {"horizons", labels}};
    }
};

Label label(const Stock& stock, int cut, int decision, int day, std::size_t horizon,
            const std::vector<std::string>& calendar) {
    auto it = stock.outcomes.find(cut);
    if (it == stock.outcomes.end()) return {};
    const auto& values = *it->second;
    if (!values.contains(horizons[horizon])) return {};
    const auto& entry = values.at(horizons[horizon]);
    const int end = horizon < 2 ? day : day + static_cast<int>(horizon) - 1;
    const auto end_date = entry.at("end_date").get<std::string>();
    period(end_date);
    const int end_second = entry.at("end_second").get<int>();
    const int fill_second = entry.at("entry_second").get<int>();
    require(end_second == (horizon == 0 ? lunch : close) && fill_second > decision &&
            fill_second < (horizon == 0 ? lunch : continuous_end) &&
            (fill_second < lunch || fill_second >= restart), "label crosses the entry or exit boundary");
    require(end < static_cast<int>(calendar.size()) && calendar[end] == end_date,
            "label maturity disagrees with the trading calendar");
    return {number(entry.at("gross")), number(entry.at("net"))};
}

void measure(OutcomeMetrics& metrics, const Candidate& candidate, const std::vector<Stock>& stocks,
             const std::vector<Fields>& fields, const std::vector<std::size_t>& group, int cut, int decision,
             int day, std::size_t horizon, const std::vector<std::string>& calendar) {
    std::vector<double> rank_x, rank_y, pic_x, pic_y, baseline, signal;
    std::vector<Label> outcomes;
    std::vector<std::vector<double>> controls(candidate.controls.size() + 1);
    for (auto i : group) {
        const auto factor = get(fields[i], candidate.name);
        if (!factor) continue;
        const auto result = label(stocks[i], cut, decision, day, horizon, calendar);
        if (result.gross) {
            rank_x.push_back(*factor);
            rank_y.push_back(*result.gross);
        }
        const auto b0 = get(fields[i], "b0");
        if (!b0) continue;
        baseline.push_back(*b0);
        signal.push_back(*factor);
        outcomes.push_back(result);
        if (!result.gross) continue;
        std::vector<double> row{*b0};
        for (const auto& control : candidate.controls)
            if (auto value = get(fields[i], control)) row.push_back(*value);
        if (row.size() != controls.size()) continue;
        pic_x.push_back(*factor);
        pic_y.push_back(*result.gross);
        for (std::size_t j = 0; j < row.size(); ++j) controls[j].push_back(row[j]);
    }
    metrics.rank_pairs += rank_x.size();
    metrics.pic_pairs += pic_x.size();
    metrics.portfolio_pairs += baseline.size();
    if (rank_x.size() >= 30) metrics.rank.add(day, rank_ic(rank_x, rank_y));
    if (pic_x.size() >= 30) metrics.pic.add(day, partial_rank_ic(pic_x, pic_y, controls));
    if (baseline.size() < 30) return;
    // Frozen 1:1 rank combination and zero threshold. No same-date labels select holdings.
    const auto baseline_rank = c1::average_rank(baseline);
    auto combined = c1::average_rank(signal);
    for (std::size_t i = 0; i < combined.size(); ++i) combined[i] += baseline_rank[i];
    for (std::size_t i = 0; i < fractions.size(); ++i) {
        const auto b0 = head(baseline, outcomes, fractions[i]);
        const auto plus = candidate.gate ? head(baseline, outcomes, fractions[i], &signal) :
                                           head(combined, outcomes, fractions[i]);
        metrics.selected_b0[i] += b0.selected;
        metrics.selected_plus[i] += plus.active;
        metrics.gross[i].add(day, difference(plus.gross, b0.gross));
        metrics.net[i].add(day, difference(plus.net, b0.net));
    }
}

using MetricKey = std::tuple<int, int, std::string, std::string>;
using Book = std::map<MetricKey, Metrics>;

void score_group(Book& book, const Candidate& candidate, const std::vector<Stock>& stocks,
                 const std::vector<Fields>& fields, const std::vector<std::size_t>& group,
                 const std::string& pool, const std::set<std::string>& legacy, int cut, int decision,
                 int day, int segment, const std::vector<std::string>& calendar) {
    auto peers = legacy;
    peers.insert(candidate.controls.begin(), candidate.controls.end());
    peers.insert("b0");
    auto& part = book[{cut, segment, pool, candidate.name}];
    auto& full = book[{cut, 3, pool, candidate.name}];
    const auto present = std::count_if(group.begin(), group.end(),
        [&](auto i) { return fields[i].contains(candidate.name); });
    for (auto* stats : {&part, &full}) {
        stats->eligible += group.size();
        stats->present += present;
    }
    if (!present) return;
    for (const auto& peer : peers) {
        std::vector<double> x, y;
        for (auto i : group) {
            const auto factor = get(fields[i], candidate.name), reference = get(fields[i], peer);
            if (factor && reference) {
                x.push_back(*factor);
                y.push_back(*reference);
            }
        }
        // Compute each rank pair once. Segment and full use the same statistic.
        CorrSummary daily;
        daily.add(x, y);
        for (auto* stats : {&part, &full}) {
            auto& target = stats->correlations[peer];
            target.paired += daily.paired;
            target.rank_sum += daily.rank_sum;
            target.pearson_sum += daily.pearson_sum;
            target.largest_daily = std::max(target.largest_daily, daily.largest_daily);
            target.rank_days += daily.rank_days;
            target.pearson_days += daily.pearson_days;
            target.warned_days += daily.warned_days;
        }
    }
    for (std::size_t h = 0; h < horizons.size(); ++h) {
        if (h == 0 && cut >= lunch) continue;
        if (h >= 2 && day + static_cast<int>(h) - 1 >= static_cast<int>(calendar.size())) continue;
        auto& selected = part.outcomes[horizons[h]];
        measure(selected, candidate, stocks, fields, group, cut, decision, day, h, calendar);
        // Full metrics are assembled from the three consecutive segments at reporting time.
    }
}

bool sha256(const std::string& value) {
    return value.size() == 64 && value.find_first_not_of("0123456789abcdef") == std::string::npos;
}

bool reserved(const std::string& name) {
    static const auto names = [] {
        std::set<std::string> result{"closed_lag_flow", "common_market", "common_industry",
                                    "residual_common_sign_share", "impact"};
        for (const int cut : cuts)
            for (const auto& candidate : candidates(cut)) result.insert(candidate.name);
        return result;
    }();
    return name.starts_with("opening.") || names.contains(name);
}

Fields read_fields(const Json& values) {
    require(values.is_object(), "expected named fields");
    Fields result;
    for (const auto& [key, value] : values.items()) {
        require(!reserved(key), "normalized input attempts to override a derived field");
        set(result, key, number(value));
    }
    return result;
}

Value day_impact(const Stock& row) {
    double impact = 0;
    for (std::size_t i = 1; i < cuts.size() - 1; ++i) {
        if (cuts[i] == restart) continue;
        auto flow = difference(row.at(cuts[i], "flow"), row.at(cuts[i - 1], "flow"));
        auto price = difference(row.at(cuts[i], "log_mid"), row.at(cuts[i - 1], "log_mid"));
        if (!flow || !price) return {};
        impact += sign(*flow) * *price;
    }
    return impact;
}

Stock read_stock(const Json& record, const std::map<int, int>& decisions) {
    Stock stock{};
    stock.code = record.at("code").get<std::string>();
    stock.board_name = board(stock.code);
    stock.market_name = market(stock.board_name);
    if (record.contains("group_metadata")) {
        const auto& group = record.at("group_metadata");
        if (group.at("frozen_before_date").get<bool>()) {
            stock.industry = group.value("industry", std::string{});
            stock.bucket = group.value("bucket", std::string{});
            stock.weight = group.value("weight", 1.);
        }
    }
    require(finite(stock.weight) && stock.weight > 0, "invalid group weight");
    std::set<int> seen;
    for (const auto& input : record.at("observations")) {
        const int cut = input.at("cut").get<int>();
        require(decisions.contains(cut) && seen.insert(cut).second, "unknown or duplicate observation cutoff");
        const auto& ready = input.at("available_second");
        if (ready.is_null()) continue;
        const int available = ready.get<int>();
        require(available >= cut && available < 86400, "availability outside the same-day causal contract");
        if (available >= decisions.at(cut)) continue;
        if (!input.at("strict_prefix_verified").get<bool>()) continue;
        if (!input.contains("clock_receipt") || input["clock_receipt"].is_null()) continue;
        const auto& receipt = input.at("clock_receipt");
        const int received = receipt.at("max_received_second").get<int>();
        const int watermark = receipt.at("watermark_second").get<int>();
        const int feature_ready = receipt.at("feature_ready_second").get<int>();
        const int parameter_release = receipt.at("parameter_release_second").get<int>();
        const bool received_in_time = cut == close ? received <= watermark : received < cut;
        if (received < 0 || !received_in_time || watermark < cut || feature_ready < watermark ||
            parameter_release < 0 || available != std::max({cut, watermark, feature_ready, parameter_release}))
            continue;
        auto values = read_fields(input.at("values"));
        if (cut == close) stock.closed = std::move(values);
        else stock.observations.emplace(cut, std::move(values));
    }
    if (record.contains("labels")) {
        for (const auto& item : record.at("labels")) {
            const int cut = item.at("cut").get<int>();
            require(decisions.contains(cut) && stock.outcomes.emplace(cut, &item.at("values")).second,
                    "unknown or duplicate label cutoff");
        }
    }
    set(stock.closed, "impact", day_impact(stock));
    return stock;
}

void process_day(const Json& record, const std::vector<std::string>& calendar, int day,
                 const std::map<int, int>& decisions, const std::map<std::string, std::set<std::string>>& legacy,
                 HistoryBook& history, Book& result) {
    const auto& rows = record.at("stocks");
    require(rows.is_array() && rows.size() <= 8000, "expected a bounded stock array");
    const auto synchronized = record.at("synchronized_cuts").get<std::set<int>>();
    for (int cut : synchronized) require(decisions.contains(cut), "unknown synchronized cutoff");
    std::vector<Stock> stocks;
    std::map<std::string, std::vector<std::size_t>> groups;
    std::set<std::string> seen;
    std::vector<History> today;
    for (const auto& row : rows) {
        auto stock = read_stock(row, decisions);
        require(seen.insert(stock.code).second, "duplicate stock-day");
        groups[stock.market_name].push_back(stocks.size());
        groups[stock.board_name].push_back(stocks.size());
        history.try_emplace(stock.code);
        today.push_back({day, stock.bucket, stock.closed, {}, {}});
        stocks.push_back(std::move(stock));
    }
    for (std::size_t pos = 1; pos < cuts.size(); ++pos) {
        const int cut = cuts[pos];
        const auto entries = candidates(cut);
        if (entries.empty() || !decisions.contains(cut)) continue;
        std::vector<Fields> fields(stocks.size());
        for (std::size_t i = 0; i < stocks.size(); ++i) {
            const auto& row = stocks[i];
            if (auto it = row.observations.find(cut); it != row.observations.end()) fields[i] = it->second;
            if (auto flow = row.at(cut, "flow")) today[i].flows.emplace(cut, *flow);
            add_dynamics(fields[i], row, pos);
            add_execution(fields[i], row, history.at(row.code), day, cut);
            add_auction(fields[i], cut);
            for (std::size_t h = 0; h < horizons.size(); ++h) {
                // Validate any supplied label even if every candidate is unavailable.
                label(row, cut, decisions.at(cut), day, h, calendar);
            }
        }
        add_crowding(stocks, fields, history, today, day, cut, synchronized);
        for (const auto& [pool, members] : groups) {
            const auto& mkt = stocks[members.front()].market_name;
            for (const auto& entry : entries)
                score_group(result, entry, stocks, fields, members, pool, legacy.at(mkt), cut,
                            decisions.at(cut), day, period(calendar[day]), calendar);
        }
    }
    for (std::size_t i = 0; i < stocks.size(); ++i) {
        auto& past = history.at(stocks[i].code);
        past.push_back(std::move(today[i]));
    }
    for (auto it = history.begin(); it != history.end();) {
        auto& past = it->second;
        while (!past.empty() && past.front().day <= day - history_days) past.pop_front();
        if (past.empty()) it = history.erase(it);
        else ++it;
    }
}

void append(DailySeries& target, const DailySeries& segment) {
    target.values.insert(target.values.end(), segment.values.begin(), segment.values.end());
}

void append(OutcomeMetrics& target, const OutcomeMetrics& segment) {
    append(target.rank, segment.rank);
    append(target.pic, segment.pic);
    target.rank_pairs += segment.rank_pairs;
    target.pic_pairs += segment.pic_pairs;
    target.portfolio_pairs += segment.portfolio_pairs;
    for (std::size_t i = 0; i < fractions.size(); ++i) {
        append(target.gross[i], segment.gross[i]);
        append(target.net[i], segment.net[i]);
        target.selected_b0[i] += segment.selected_b0[i];
        target.selected_plus[i] += segment.selected_plus[i];
    }
}

Json screen(std::istream& input) {
    std::string line;
    require(bool(std::getline(input, line)), "input requires an NDJSON header");
    const auto header = Json::parse(line);
    require(header.at("schema") == "sirui.stage1.signed-normalized.v1", "wrong normalized schema");
    const auto& sources = header.at("sources");
    require(sources.is_array() && !sources.empty(), "source receipts are required");
    for (const auto& source : sources)
        require(!source.at("path").get<std::string>().empty() && sha256(source.at("sha256").get<std::string>()),
                "invalid source receipt");
    require(header.at("time_contract") == "strict-received-watermark-compute-parameter",
            "unsupported availability contract");
    const auto calendar = header.at("calendar").get<std::vector<std::string>>();
    require(!calendar.empty() && std::is_sorted(calendar.begin(), calendar.end()) &&
            std::adjacent_find(calendar.begin(), calendar.end()) == calendar.end(), "calendar must increase");
    std::array<int, 3> intended{};
    for (const auto& date : calendar) ++intended[period(date)];
    const bool full_calendar = intended == std::array{308, 176, 82};
    require(full_calendar || header.value("allow_subset", false), "expected the frozen 308/176/82 dates");
    std::map<int, int> decisions;
    for (const auto& item : header.at("decisions")) {
        const int cut = item.at("cut").get<int>(), decision = item.at("second").get<int>();
        require(std::find(cuts.begin(), cuts.end(), cut) != cuts.end() && decision > cut && decision < 86400 &&
                decisions.emplace(cut, decision).second, "invalid or duplicate decision time");
    }
    require(!decisions.empty(), "at least one decision is required");
    for (auto it = std::next(decisions.begin()); it != decisions.end(); ++it)
        require(std::prev(it)->second < it->second, "decisions must follow the cutoff order");
    std::map<std::string, std::set<std::string>> legacy;
    for (const std::string exchange : {"sse", "szse"}) {
        auto& names = legacy[exchange];
        for (const auto& value : header.at("legacy_columns").at(exchange)) {
            const auto key = value.get<std::string>();
            require(key.starts_with("old.") && names.insert(key).second, "invalid legacy factor registry");
        }
    }
    Book book;
    HistoryBook history;
    int last = -1;
    std::array<int, 3> observed{};
    while (std::getline(input, line)) {
        require(line.size() <= 32 * 1024 * 1024, "daily row exceeds the 32 MiB input frame");
        const auto record = Json::parse(line);
        const auto date = record.at("date").get<std::string>();
        const int segment = period(date);
        const auto it = std::lower_bound(calendar.begin(), calendar.end(), date);
        require(it != calendar.end() && *it == date && it - calendar.begin() > last,
                "missing calendar identity or duplicate / out-of-order day");
        last = static_cast<int>(it - calendar.begin());
        ++observed[segment];
        process_day(record, calendar, last, decisions, legacy, history, book);
    }
    for (const auto& [key, metrics] : book) {
        const auto& [cut, segment, pool, name] = key;
        if (segment == 3) continue;
        auto& full = book.at({cut, 3, pool, name});
        for (const auto& [horizon, outcome] : metrics.outcomes)
            append(full.outcomes[horizon], outcome);
    }
    Json metrics = Json::array();
    for (const auto& [key, stat] : book) {
        const auto& [cut, segment, pool, name] = key;
        const auto options = candidates(cut);
        const auto& entry = *std::find_if(options.begin(), options.end(),
            [&](const Candidate& candidate) { return name == candidate.name; });
        auto row = stat.json();
        row.update({{"cut", cut}, {"segment", periods[segment]}, {"pool", pool},
            {"factor", name}, {"family", entry.family}});
        metrics.push_back(std::move(row));
    }
    return {{"schema", "sirui.stage1.prescreen.v1"}, {"source_receipts", sources}, {"metrics", metrics},
        {"calendar", calendar}, {"date_counts_expected", intended}, {"date_counts_read", observed},
        {"full_calendar", full_calendar}, {"all_requested_dates_read", intended == observed},
        {"legacy_column_counts", {{"sse", legacy.at("sse").size()}, {"szse", legacy.at("szse").size()}}},
        {"screen_only", true}};
}

}  // namespace stage1

int main() {
    try {
        const auto result = stage1::screen(std::cin);
        std::cout << result.dump() << '\n';
    } catch (const std::exception& error) {
        std::cerr << "v2 stage1: " << error.what() << '\n';
        return 1;
    }
}
