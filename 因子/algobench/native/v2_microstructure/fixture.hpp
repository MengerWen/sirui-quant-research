#pragma once

#include "probes.hpp"

namespace algobench::v2_microstructure::fixture {

inline Book book(Integer bid_price, Integer bid_qty, Integer ask_price, Integer ask_qty) {
    Book result;
    if (bid_qty) result.levels[0][0] = {bid_price, bid_qty};
    if (ask_qty) result.levels[1][0] = {ask_price, ask_qty};
    return result;
}

inline Book mirror(const Book& before) {
    Book result;
    for (std::size_t side = 0; side < 2; ++side) {
        for (std::size_t rank = 0; rank < ranks; ++rank) {
            const auto level = before.levels[side][rank];
            if (level.price) result.levels[1 - side][rank] = {200 - level.price, level.quantity};
        }
    }
    return result;
}

inline Frame mirror(Frame frame) {
    if (frame.event.kind != Kind::quote) {
        frame.event.resting_side = frame.event.resting_side == Side::bid ? Side::ask : Side::bid;
        frame.event.price = 200 - frame.event.price;
    }
    frame.after = mirror(frame.after);
    return frame;
}

inline Book demo_book() {
    auto result = book(99, 200, 101, 100);
    result.levels[1][1] = {103, 100};
    return result;
}

inline auto demo_frames() {
    return std::array{
        Frame{{morning_open + 1, 1, Kind::trade, Side::ask, 10, 101, 100, 100}, book(99, 200, 103, 100)},
        Frame{{morning_open + 501, 2, Kind::add, Side::ask, 11, 101, 60}, [] {
            auto result = book(99, 200, 101, 60);
            result.levels[1][1] = {103, 100};
            return result;
        }()},
        Frame{{morning_open + 1'501, 3, Kind::trade, Side::ask, 11, 101, 60, 60}, book(99, 200, 103, 100)},
        Frame{{morning_open + 30'000, 4, Kind::add, Side::ask, 12, 103, 50}, book(99, 200, 103, 150)},
        Frame{{morning_open + 59'900, 5, Kind::trade, Side::ask, 12, 103, 10, 150}, book(99, 200, 103, 140)},
    };
}

}  // namespace algobench::v2_microstructure::fixture
