#pragma once

#include "config.hpp"

#include <array>

namespace n04::v2 {
template <std::size_t Depth>
struct OrderBook {
    std::array<Quote, Depth> bids, asks;
    std::size_t levels = 1;
};

struct Snapshot {
    Row clock;
    double last;
    OrderBook<10> book;
};

struct MarketTick {
    Snapshot quote;
    TapeBucket tape;
};

class MarketDay {
public:
    MarketDay() = default;
    explicit MarketDay(std::vector<std::vector<MarketTick>> stocks) : stocks_(std::move(stocks)) {}
    const Snapshot* before(std::size_t stock, Row decision_ns) const;
    Row snapshot_count() const;
private:
    friend class Matcher;
    std::vector<std::vector<MarketTick>> stocks_;
};

const Snapshot& checked_prior(const Snapshot& snapshot, Row decision_ns);

struct DayPrice {
    double factor, open, close, prev_close, weight, reference, limit_up, limit_down;
    bool executable, member, retired;
    std::string risk_date{};
    Row industry = -1;
    double log_mcap = nan, adv = nan, historical_depth = nan, historical_participation = nan;
    double beta = nan, index_liquidity_weight = nan, market_liquidity_weight = nan;
    std::vector<double> barra{};
    std::map<std::string, double, std::less<>> index_weights{};
};

enum class Role { entry, exit, gate, calibration };

struct DecisionTime {
    Text date;
    Row clock;
};
void check_date(Text date);

struct SettledLabel {
    double value;
    Row available_at;
    std::string available_date{};
    double before(Row decision_ns) const;
    double before(DecisionTime decision) const;
};

struct Signal {
    Row decision_ns;
    std::size_t stock;
    std::string horizon;
    Role role;
    double score, alpha_bp, gate_prob, limit_price;
    std::optional<SettledLabel> label;
    std::optional<Row> snapshot_clock;
};

struct DayInput {
    std::string date;
    std::vector<std::string> codes;
    std::vector<DayPrice> prices;
    std::vector<Signal> signals;
    MarketDay market;
    bool rebalance = false;
    Row trading_day = 0;
    std::span<const std::string> trading_calendar{};
    struct Regime { std::string prior_date; double activity, volatility, crowding, benchmark_close; };
    struct Future {
        std::string contract;
        double close, settle, multiplier, margin_rate, roll_cost_bp, old_settle;
        bool roll;
    };
    std::optional<Regime> regime{};
    std::optional<Future> future{};
};

class DayStreamReader {
public:
    explicit DayStreamReader(InputFiles files);
    ~DayStreamReader();
    std::optional<DayInput> next();
private:
    struct Input;
    std::unique_ptr<Input> input_;
};
}  // namespace n04::v2
