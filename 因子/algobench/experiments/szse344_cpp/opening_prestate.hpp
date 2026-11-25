#pragma once

#include "opening_replay.hpp"

#include <array>

namespace szse344 {

struct OpeningBestQuotes {
    DepthLevel bid{}, ask{};

    const DepthLevel& opposite(Side side) const { return side == Side::buy ? ask : bid; }
};

inline OpeningBestQuotes best_quotes(const DepthState& depth) {
    return {depth.bids.empty() ? DepthLevel{} : depth.bids.front(),
        depth.asks.empty() ? DepthLevel{} : depth.asks.front()};
}

struct OpeningTopLevels {
    std::array<DepthLevel, 5> levels{};
    std::size_t count = 0;

    std::span<const DepthLevel> view() const { return std::span(levels).first(count); }
};

struct OpeningImpactLevel {
    std::int64_t price = 0, quantity = 0, top_quantity = 0;
};

struct OpeningImpactSnapshot {
    OpeningImpactLevel bid, ask;
    double spread, imbalance, microprice;
    std::int64_t recent_quantity, recent_count;
    int trade_direction;
    std::size_t event;
};

// Checkpoint i is before native event i, i+1 is immediately after it. The
// impact axis keeps only observable events and can skip intervening actions.
struct OpeningPrestate {
    using Sides = std::array<std::int64_t, 2>;

    std::vector<Sides> best_prices, best_quantities;
    std::vector<DepthLevel> second_opposite;
    std::vector<std::int64_t> opposite_top_quantity;
    std::vector<std::int64_t> fifo_ahead;
    std::vector<std::array<OpeningTopLevels, 2>> context_levels;
    std::vector<OpeningImpactSnapshot> snapshots;
    std::vector<std::uint8_t> marketable_orders;
    bool has_fifo = false;
    bool has_context_levels = false;

    void append_quotes(const OpeningBestQuotes& quotes) {
        best_prices.push_back({quotes.bid.first, quotes.ask.first});
        best_quantities.push_back({quotes.bid.second, quotes.ask.second});
    }

    OpeningBestQuotes quotes(std::size_t index) const {
        const auto [bid, ask] = best_prices[index];
        const auto [bid_qty, ask_qty] = best_quantities[index];
        return {{bid, bid_qty}, {ask, ask_qty}};
    }
};

}  // namespace szse344
