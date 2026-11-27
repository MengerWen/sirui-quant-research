#pragma once

#include "portfolio.hpp"

#include <queue>
#include <tuple>

namespace n04::v2 {
class Matcher {
public:
    Matcher(const MarketDay& market, AccountBook& account);
    // Market events at the decision timestamp are processed only after the decision.
    void advance(Row until);
    std::size_t submit(const OrderIntent& intent);
private:
    struct StockOrders {
        std::vector<std::size_t> live;
        std::optional<std::size_t> previous;
        bool scheduled = false;
        std::array<std::array<Touch, 10>, 2> depth;
        std::array<Queue, 2> queue;
        std::array<std::vector<std::size_t>, 2> posted;
    };
    using TickKey = std::tuple<Row, std::size_t, std::size_t>;
    using Expiry = std::pair<Row, std::size_t>;

    void schedule(std::size_t stock, std::size_t index);
    void on_tick(std::size_t stock, std::size_t index);
    void refresh_depth(StockOrders& state, const std::vector<MarketTick>& ticks, std::size_t index) const;

    const MarketDay& market_;
    AccountBook& account_;
    const ExecutionConfig& config_;
    std::vector<StockOrders> stocks_;
    std::priority_queue<TickKey, std::vector<TickKey>, std::greater<>> ticks_;
    std::priority_queue<Expiry, std::vector<Expiry>, std::greater<>> expiries_;
    Row frontier_ = 0;
};
}  // namespace n04::v2
