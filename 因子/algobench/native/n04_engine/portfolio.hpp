#pragma once

#include "market.hpp"

namespace n04::v2 {
struct OrderIntent {
    std::size_t stock;
    Row side, decision, arrival, end, planned;
    double reference, budget, min_price, max_price;
    Text reason, horizon;
    std::optional<Row> snapshot_clock;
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
};

struct DailyBalance {
    double cash, available, value, nav, old, locked, commission, duty;
    Row orders, fills;
};

class AccountBook {
public:
    AccountBook(const AccountConfig& config, Scenario scenario, bool emit_events);
    void start(const DayInput& day);
    std::size_t submit(const OrderIntent& intent, Row lot);
    Row fill(std::size_t id, Row clock, double price, Row quantity, const FillEvidence& evidence);
    void release(std::size_t id, Row clock);
    DailyBalance settle(const DayInput& day) const;
    void discard_journal();

    const AccountConfig& config() const { return config_; }
    Scenario scenario() const { return scenario_; }
    double available() const;
    Row sellable(std::size_t stock) const;
    const StockBalance& position(std::size_t stock) const { return positions_.at(stock); }
    const LedgerOrder& order(std::size_t id) const { return orders_.at(id); }
    const std::vector<LedgerOrder>& orders() const { return orders_; }
    const std::vector<LedgerEvent>& events() const { return events_; }
private:
    void record(LedgerEvent event, const LedgerOrder* order = nullptr);
    void check_funds() const;

    const AccountConfig& config_;
    Scenario scenario_;
    bool emit_events_;
    std::vector<std::string> codes_;
    std::vector<StockBalance> positions_;
    std::vector<LedgerOrder> orders_;
    std::vector<LedgerEvent> events_;
    Row next_id_ = 0, sequence_ = 0, fills_ = 0;
    Sum cash_, reserved_, fee_held_, commission_, duty_;
};
}  // namespace n04::v2
