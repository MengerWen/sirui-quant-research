#pragma once

#include "parquet.hpp"

#include <algorithm>
#include <cmath>

namespace n04 {
constexpr double buy_fee = .9e-4;
constexpr double sell_fee = 5.9e-4;
constexpr double stamp_duty = 5.e-4;
constexpr Row second = 1'000'000'000;
constexpr Row max_gap = 9 * second;
constexpr Row day_ns = 86'400 * second;

struct Sum {
    double value = 0.;
    double error = 0.;
    void add(double input) {
        const double adjusted = input - error;
        const double total = value + adjusted;
        error = (total - value) - adjusted;
        value = total;
    }
};

inline bool positive(double value) { return std::isfinite(value) && value > 0.; }

inline Row shares_floor(double quantity) {
    require(std::isfinite(quantity) && quantity >= -1e-6 &&
            quantity < static_cast<double>(std::numeric_limits<Row>::max()), "Invalid share quantity");
    return static_cast<Row>(std::floor(std::max(0., quantity)));
}

inline Row released_shares(Row shares, Row elapsed, Row duration) {
    if (elapsed <= 0) return 0;
    if (elapsed >= duration) return shares;
    if (shares <= std::numeric_limits<Row>::max() / elapsed) return shares * elapsed / duration;
    // Preserve floor(shares * elapsed / duration) without overflowing a 64-bit product.
    Row whole = (shares / duration) * elapsed;
    Row remainder = 0, numerator = elapsed, quotient = 0;
    for (Row multiplier = shares % duration; multiplier; multiplier >>= 1) {
        if (multiplier & 1) {
            whole += quotient + (remainder + numerator) / duration;
            remainder = (remainder + numerator) % duration;
        }
        quotient = 2 * quotient + (2 * numerator) / duration;
        numerator = (2 * numerator) % duration;
    }
    return whole;
}

struct Quote { double price = nan; Row displayed = 0; };
struct Touch { Quote quote; Row remaining = 0; };

inline void refresh(Touch& touch, const Quote& quote, bool continuous) {
    if (continuous && touch.quote.price == quote.price) {
        const auto increase = std::max<Row>(0, quote.displayed - touch.quote.displayed);
        // The old remaining size is at most the old displayed size.
        touch.remaining = std::min(quote.displayed, touch.remaining + increase);
    } else {
        touch.remaining = quote.displayed;
    }
    touch.quote = quote;
}

inline void refresh(Touch& touch, const Quote& quote, bool continuous, double level_depth_fraction) {
    const auto effective = shares_floor(static_cast<double>(quote.displayed) * level_depth_fraction);
    if (continuous && touch.quote.price == quote.price) {
        const auto old_effective = shares_floor(static_cast<double>(touch.quote.displayed) * level_depth_fraction);
        const auto increase = std::max<Row>(0, effective - old_effective);
        touch.remaining = std::min(effective, touch.remaining + increase);
    } else {
        touch.remaining = effective;
    }
    touch.quote = quote;
}

struct TapeBucket { Row left, volume = 0; double vwap = nan; };

inline TapeBucket tape_bucket(Row prev_clock, Row clock, double prev_last, double last,
                              double volume, double amount) {
    if (clock - prev_clock > max_gap || !positive(volume) || !positive(amount) ||
        volume != std::floor(volume) || !positive(prev_last) || !positive(last)) return {clock};
    const double vwap = amount / volume;
    if (vwap < std::min(prev_last, last) * .8 || vwap > std::max(prev_last, last) * 1.2) return {clock};
    return {prev_clock, shares_floor(volume), vwap};
}

struct Queue { double price = nan; Row ahead = 0, ready = 0; };
struct QueueFlow { Row eligible, cleared; };

inline QueueFlow queue_flow(Queue& queue, const Quote& quote, Row clock, const TapeBucket& tape,
                            bool valid_spread, Row side) {
    const bool same_price = queue.price == quote.price;
    const bool compatible = valid_spread && same_price && positive(tape.vwap) &&
        queue.ready <= tape.left && static_cast<double>(side) * (tape.vwap - quote.price) <= 0.;
    const Row cleared = compatible ? std::min(queue.ahead, tape.volume) : 0;
    queue = Queue{quote.price, same_price ? queue.ahead - cleared : quote.displayed,
                  same_price ? queue.ready : clock};
    return {compatible ? tape.volume - cleared : 0, cleared};
}
}  // namespace n04
