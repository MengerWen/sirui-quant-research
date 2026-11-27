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
};

enum class Role { entry, exit, gate };

struct SettledLabel {
    double value;
    Row available_at;
    double before(Row decision_ns) const;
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
