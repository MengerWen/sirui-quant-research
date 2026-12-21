#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>
#include <vector>

namespace intent {

constexpr int start = 34500000;  // 09:35 in exchange milliseconds
constexpr int wait_ms = 180000;

struct Level {
    double price{}, shares{};
    bool operator==(const Level&) const = default;
};
struct Book {
    int time{};
    double last{};
    std::array<Level, 5> bids{}, asks{};
    bool operator==(const Book&) const = default;
};
struct Trade {
    int time;
    double price, shares;
    bool sell;
};
struct Fill {
    double shares{}, amount{};
};

inline void normalize(std::array<Level, 5>& side, int direction) {
    bool valid = true, malformed = false;
    double previous = 0;
    for (auto& level : side) {
        const bool good = level.price > 0 && level.shares > 0;
        if (good && previous && direction * (level.price - previous) <= 0) malformed = true;
        previous = good ? level.price : 0;
        valid = valid && good;
        if (!valid) level = {};
    }
    if (malformed) side = {};
}

inline void canonicalize(std::vector<Book>& books) {
    std::sort(books.begin(), books.end(), [](auto& a, auto& b) { return a.time < b.time; });
    size_t count = 0;
    for (size_t i = 0; i < books.size();) {
        Book b = books[i++];
        bool conflict = false;
        while (i < books.size() && books[i].time == b.time) {
            if (books[i++] != b) conflict = true;
        }
        if (conflict) b = Book{b.time};
        normalize(b.bids, -1);
        normalize(b.asks, 1);
        if (b.asks[0].price && b.bids[0].price > b.asks[0].price) b.bids = b.asks = {};
        books[count++] = b;
    }
    books.resize(count);
}

inline Book asof(const std::vector<Book>& books, int time, int age = 3010) {
    auto it = std::upper_bound(books.begin(), books.end(), time,
                               [](int t, const Book& b) { return t < b.time; });
    if (it == books.begin() || time - (--it)->time > age) return {};
    return *it;
}

inline double mid(const Book& b) {
    const double bid = b.bids[0].price, ask = b.asks[0].price;
    return bid && ask ? (bid + ask) / 2 : 0;
}

inline Fill sweep(const Book& b, double target) {
    Fill f;
    for (auto level : b.asks) {
        const double take = std::min(level.shares, target - f.shares);
        f.shares += take;
        f.amount += take * level.price;
    }
    return f;
}

struct Execution {
    Fill active, passive, chase;
    bool unavailable{};
};

// Trades at the placement timestamp cannot establish queue precedence.
// Strict crossing assumes a complete fill. The queue variant credits only
// classified sales at our bid after the displayed queue has been consumed.
inline Execution execute(const Book& opening, const Book& expiry, const std::vector<Trade>& trades,
                         int placed, double target, bool credit_same) {
    if (!mid(opening)) return {{}, {}, {}, true};
    const auto bid = opening.bids[0];
    double sales = 0;
    bool through = false;
    for (const auto& t : trades) {
        if (t.time <= placed || t.time > placed + wait_ms) continue;
        if (t.price < bid.price - 1e-8) through = true;
        if (credit_same && t.sell && std::abs(t.price - bid.price) < 1e-8) sales += t.shares;
    }
    const double filled = through ? target : std::clamp(sales - bid.shares, 0., target);
    const Fill passive{filled, filled * bid.price};
    const Fill rest = sweep(expiry, target - filled);
    return {sweep(opening, target), passive, {filled + rest.shares, passive.amount + rest.amount}};
}

// Uninvested cash has zero P&L. Separate the difference on common shares
// from the contribution of the unpaired tail of the larger fill.
struct Delta {
    double common{}, residual{}, total{};
};
inline Delta compare(Fill branch, Fill active, double target, double entry_mid, double mark) {
    const double scale = 10000 / (entry_mid * target);
    const double a = active.shares ? active.amount / active.shares : 0;
    const double b = branch.shares ? branch.amount / branch.shares : 0;
    const double common = std::min(branch.shares, active.shares) * (a - b) * scale;
    const double residual = (branch.shares - active.shares)
        * (mark - (branch.shares > active.shares ? b : a)) * scale;
    const double total = ((branch.shares - active.shares) * mark + active.amount - branch.amount) * scale;
    if (!std::isfinite(total) || std::abs(common + residual - total) > 1e-7)
        throw std::runtime_error("inconsistent allocation of execution difference");
    return {common, residual, total};
}

inline void test_execution() {
    Book b{start, 10, {{{9.99, 1000}}}, {{{10.01, 50}, {10.02, 100}}}};
    const std::vector<Trade> trades{{start, 9.98, 500, true}, {start+1, 9.99, 1100, true},
                                    {start+2, 9.99, 500, false}, {start+wait_ms+1, 9.98, 500, true}};
    auto strict = execute(b, b, trades, start, 200, false);
    auto queue = execute(b, b, trades, start, 200, true);
    auto crossed = execute(b, {}, {{start+wait_ms, 9.98, 1, true}}, start, 200, false);
    auto worse = compare({}, strict.active, 200, 10, 10.1);
    auto better = compare(crossed.passive, strict.active, 200, 10, 10.1);
    if (strict.passive.shares || strict.active.shares != 150 || strict.chase.shares != 150
        || queue.passive.shares != 100 || queue.chase.shares != 200 || crossed.chase.shares != 200
        || std::abs(worse.total + 62.5) > 1e-8 || std::abs(better.total - 47.5) > 1e-8)
        throw std::runtime_error("fill and valuation fixture failed");
    Book different = b;
    different.asks[0].price += 0.5;
    std::vector<Book> books{b, different};
    canonicalize(books);
    if (mid(asof(books, start)) || mid(asof({b}, start - 1)) || mid(asof({b}, start + 3011)))
        throw std::runtime_error("event time fixture failed");
}

}  // namespace intent
