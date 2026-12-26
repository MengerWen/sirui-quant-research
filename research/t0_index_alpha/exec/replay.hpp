#pragma once
#include "t0_stage0/panel.hpp"
#include <map>
#include <set>

namespace execution {
using namespace t0;
constexpr I latency = 3 * sec, ack_delay = 50 * ms;
constexpr I anchor = open5m_timely_cutoff_ns;
constexpr I never = 0;

inline I end_of_session(I t) {
    if (am_open_ns <= t && t < am_close_ns) return am_close_ns;
    if (pm_open_ns <= t && t < pm_auction_ns) return pm_auction_ns;
    return never;
}

struct Request {
    I decision, shares, side, id;
    I received, available;
    bool proven() const {
        return received > 0 && received <= available && available <= decision;
    }
};

struct Leg {
    I requested{}, arrival{}, e{}, r{}, price{}, ahead{}, shares{}, cash{}, impact{}, fill{}, prints{};
    // Price and cash in cents. Fractional-cent fees use millionths of a yuan.
    I fee(int side) const { return cash * (side ? 59 : 9); }
    I net(int side) const { return (side ? cash : -cash) * 10000 - fee(side); }
    I ack() const { return fill ? fill + ack_delay : 0; }
    void add(I n, I cents, int side, I when) {
        require(n > 0 && n <= requested - shares && when >= arrival, "invalid fill");
        require(cents > 0 && cents <= 10000000 && requested <= 10000000, "cash domain");
        shares += n;
        cash += cents * n;
        impact += (side ? price - cents : cents - price) * n;
        fill = when;
        ++prints;
    }
};

inline bool valid(Level l) {
    return l.price > 0 && l.price % 10000 == 0 && l.qty > 0 && l.qty % scale == 0;
}

struct Tape {
    std::vector<Snapshot> books;
    std::vector<Event> trades;
    I raw_books{}, raw_ticks{}, equal_r{}, invalid_ticks{}, ambiguous{}, duplicates{};
    explicit Tape(std::vector<Snapshot> rows, std::vector<Event> ticks, bool shanghai)
        : raw_books(rows.size()), raw_ticks(ticks.size()) {
        auto order = [](const auto& a, const auto& b) {
            return std::tie(a.r,a.e) < std::tie(b.r,b.e);
        };
        std::sort(rows.begin(), rows.end(), order);
        for (size_t i = 0; i < rows.size();) {
            const auto& b = rows[i++];
            bool conflict = false;
            while (i < rows.size() && rows[i].e == b.e && rows[i].r == b.r)
                if (rows[i++] != b) conflict = true;
            ambiguous += conflict;
            if (conflict || !b.official || b.r <= b.e || !end_of_session(b.e)
                || b.r >= end_of_session(b.e)) continue;
            if (!books.empty() && b.e <= books.back().e) continue;
            const auto ask = b.levels[0][0], bid = b.levels[1][0];
            if (valid(ask) && valid(bid) && ask.price <= bid.price) continue;
            books.push_back(b);
        }

        std::sort(ticks.begin(), ticks.end(), [](const Event& a, const Event& b) {
            return std::tie(a.r,a.e,a.channel,a.seq) < std::tie(b.r,b.e,b.channel,b.seq);
        });
        std::set<std::pair<I,I>> seen;
        for (auto t : ticks) {
            equal_r += t.e == t.r;
            if (t.r <= t.e || !end_of_session(t.e) || t.r >= end_of_session(t.e) ||
                t.kind != Kind::trade || t.qty <= 0 || t.seq <= 0 || t.price <= 0 ||
                t.channel <= 0 || t.price % 10000) {
                ++invalid_ticks;
                continue;
            }
            if (!seen.emplace(t.channel,t.seq).second) {
                ++duplicates;
                continue;
            }
            if (!shanghai && t.id > 0 && t.ask > 0 && t.id != t.ask)
                t.side = t.id > t.ask ? 0 : 1;
            if (t.side == 0 || t.side == 1) trades.push_back(t);
        }
    }

    I observed(I decision) const {
        auto it = std::upper_bound(books.begin(), books.end(), decision,
                                   [](I t, const Snapshot& b){ return t < b.r; });
        if (it == books.begin()) return never;
        const auto& b = *--it;
        return end_of_session(b.e) == end_of_session(decision) ? b.r : never;
    }

    size_t first(I decision) const {
        auto it = std::lower_bound(books.begin(), books.end(), decision + latency,
                                   [](const Snapshot& b, I t){ return b.r < t; });
        const I end = end_of_session(decision);
        for (; it != books.end() && it->r < end && it->r <= decision + 2 * latency; ++it)
            if (it->e > decision) return it - books.begin();
        return books.size();
    }
};

struct Account {
    const Tape& tape;
    std::map<std::pair<size_t,int>, Ladder> depth;
    // Each resting order consumes the original prints once, after the displayed queue.
    std::map<size_t,I> consumed;
    I last_decision{};
    explicit Account(const Tape& t): tape(t) {}

    Leg execute(const Request& q, bool post = false) {
        require(q.decision >= last_decision && q.shares > 0 && q.shares <= 10000000 &&
                (q.side == 0 || q.side == 1), "invalid order or priority");
        last_decision = q.decision;
        Leg out{q.shares, q.decision + latency};
        if (!q.proven()) return out;
        auto k = tape.first(q.decision);
        if (k == tape.books.size()) return out;
        const Snapshot& book = tape.books[k];
        out.e = book.e;
        out.r = book.r;
        const int side = post ? 1 - q.side : q.side;
        const auto& original = book.levels[side];
        if (!valid(original[0])) return out;
        out.price = original[0].price / 10000;
        if (!post) {
            auto& left = depth.try_emplace({k,side}, original).first->second;
            for (size_t i = 0; i < left.size() && out.shares < q.shares; ++i) {
                if (!valid(original[i])) break;
                if (i && (side ? original[i].price >= original[i-1].price
                               : original[i].price <= original[i-1].price)) break;
                auto& level = left[i];
                I take = std::min(q.shares - out.shares, level.qty / scale);
                if (take) out.add(take, level.price / 10000, side, book.r);
                level.qty -= take * scale;
            }
            return out;
        }
        I ahead = out.ahead = original[0].qty / scale;
        auto it = std::upper_bound(tape.trades.begin(), tape.trades.end(), book.r,
                                   [](I t, const Event& x){ return t < x.r; });
        for (; it != tape.trades.end() && it->r <= book.r + latency &&
               it->r < end_of_session(q.decision) && out.shares < q.shares; ++it) {
            if (it->e <= book.r || it->side != side || it->price != original[0].price) continue;
            auto& used = consumed[it - tape.trades.begin()];
            const I queue = std::min(ahead, it->qty);
            ahead -= queue;
            const I take = std::min(q.shares - out.shares, std::max<I>(0, it->qty - queue - used));
            if (take) out.add(take, out.price, q.side, it->r);
            used += take;
        }
        return out;
    }
};

struct Pair {
    Leg open, close;
    I pending() const { return open.shares - close.shares; }
    I matched_cash() const { return open.shares ? static_cast<I>(
        __int128_t(open.cash) * close.shares / open.shares) : 0; }
};

inline double opportunity(const Pair& active, const Pair& passive, int side) {
    if (!active.open.shares || !active.close.shares) return 0;
    const double missed = std::max<I>(0, active.open.shares - passive.open.shares);
    return missed / active.open.shares *
        (active.open.net(side) * (double(active.close.shares) / active.open.shares)
         + active.close.net(1-side)) / 1e6;
}

inline I closing_size(I n, bool star) {
    return star ? (n >= 200 ? n : 0) : n / 100 * 100;
}
} // namespace execution
