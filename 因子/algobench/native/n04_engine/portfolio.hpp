#pragma once

#include "market.hpp"

namespace n04::v2 {
struct OrderIntent {
    std::size_t stock;
    Row side, decision, arrival, end, planned;
    double reference, budget, min_price, max_price;
    std::string reason, horizon;
    std::optional<Row> snapshot_clock;
    Row batch_expiry = 0, replacement_id = 0;
    std::string expiry_date{};
};

struct LedgerOrder {
    OrderIntent intent;
    Row id, admitted = 0, remaining = 0, filled = 0;
    Sum funds, fee_hold, amount, commission, duty;
    bool closed = false;
};

struct FillEvidence {
    Row tape_left_ns, bucket_volume, tape_cap, tape_before;
    Row level = 0, depth_before = 0, displayed = 0;
    Row queue_ahead = 0, queue_cleared = 0, queue_ready_ns = 0, queue_volume_before = 0;
    Row released = 0;
    double tape_vwap = 0., level_price = 0., best_bid = 0., best_ask = 0.;
};

struct LedgerEvent {
    Text kind;
    Row clock, sequence = 0, order_id = 0, shares = 0, remaining = 0;
    std::optional<std::size_t> stock;
    double price = 0., amount = 0., commission = 0., duty = 0., ratio = 1.;
    double cash_delta = 0., reserve_delta = 0., fee_hold_delta = 0.;
    double old_delta = 0., locked_delta = 0., sell_hold_delta = 0.;
    double cash = 0., reserved = 0., fee_held = 0., available = 0., old = 0., locked = 0., sell_held = 0.;
    std::optional<FillEvidence> evidence;
};

struct StockBalance {
    Sum old, locked;
    Row held = 0;
    double factor = 1.;
    struct Lot {
        double shares;
        Row entry_day, expiry_day;
        std::string entry_date, strategy_id, expiry_date;
    };
    std::vector<Lot> lots{};
};

struct HedgeBalance {
    std::string contract, prior_contract;
    Row contracts = 0, prior_contracts = 0;
    double settle = 0., prior_settle = 0., old_mark = 0., multiplier = 0., prior_multiplier = 0.;
    double margin = 0., margin_rate = 0., mtm = 0., roll_cost = 0., fee = 0., roll_bp = 0.;
    double cash_traded_notional = 0., stock_beta_yuan = 0., net_beta_yuan = 0.;
};

struct DailyBalance {
    double cash, available, value, nav, old, locked, commission, duty;
    Row orders, fills;
    double regime_scale = 1., drawdown = 0., drawdown_scale = 1., benchmark_close = nan;
    double base_benchmark_nav = nan, base_benchmark_return = nan;
};

class AccountBook {
public:
    AccountBook(const AccountConfig& config, Scenario scenario, bool emit_events);
    void start(const DayInput& day);
    std::size_t submit(const OrderIntent& intent, Row lot);
    Row fill(std::size_t id, Row clock, double price, Row quantity, const FillEvidence& evidence);
    void release(std::size_t id, Row clock);
    DailyBalance settle(const DayInput& day);
    void discard_journal();

    const AccountConfig& config() const { return config_; }
    Scenario scenario() const { return scenario_; }
    double available() const;
    Row sellable(std::size_t stock) const;
    Row exit_quantity(std::size_t stock, Text reason, Text strategy = {}) const;
    double strategy_shares(std::size_t stock) const;
    double todays_strategy_shares(std::size_t stock) const;
    double regime_scale() const { return regime_scale_; }
    double drawdown_scale() const { return drawdown_scale_; }
    const HedgeBalance& hedge() const { return hedge_; }
    const StockBalance& position(std::size_t stock) const { return positions_.at(stock); }
    const LedgerOrder& order(std::size_t id) const { return orders_.at(id); }
    const std::vector<LedgerOrder>& orders() const { return orders_; }
    const std::vector<LedgerEvent>& events() const { return events_; }
private:
    void record(LedgerEvent event, const LedgerOrder* order = nullptr);
    void check_funds() const;
    void consume(std::size_t stock, Row shares, const OrderIntent& intent);
    bool eligible_lot(const StockBalance::Lot& lot, Text reason, Text strategy) const;
    void settle_hedge(const DayInput& day, double stock_beta_yuan);

    const AccountConfig& config_;
    Scenario scenario_;
    bool emit_events_;
    std::vector<std::string> codes_;
    std::vector<StockBalance> positions_;
    std::vector<LedgerOrder> orders_;
    std::vector<LedgerEvent> events_;
    std::string date_;
    Row day_number_ = 0;
    HedgeBalance hedge_;
    std::vector<std::pair<Row, double>> nav_peaks_;
    double drawdown_ = 0., drawdown_scale_ = 1., regime_scale_ = 1.;
    Row next_id_ = 0, sequence_ = 0, fills_ = 0;
    Sum cash_, reserved_, fee_held_, commission_, duty_;
};
}  // namespace n04::v2
