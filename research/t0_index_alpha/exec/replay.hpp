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

constexpr I units_per_cent = 100000, units_per_yuan = 10000000;

struct Fill {
    I e, r, shares, cents;
    I ack() const { return r + ack_delay; }
};

struct Leg {
    I requested{}, arrival{}, e{}, r{}, price{}, ahead{}, shares{}, cash{}, impact{}, fill{}, prints{};
    std::vector<Fill> fills{};
    View reason{"not_submitted"};
    I final_ns{};
    // One cent times 0.9 or 5.9 bp equals 9 or 59 tenths of a microyuan.
    I fee(int side) const { return cash * (side ? 59 : 9); }
    I net(int side) const { return (side ? cash : -cash) * units_per_cent - fee(side); }
    I ack() const { return fill ? fill + ack_delay : 0; }
    void add(I n, I cents, int side, I when, I event = 0) {
        require(n > 0 && n <= requested - shares && when >= arrival, "invalid fill");
        require(cents > 0 && cents <= 10000000 && requested <= 10000000, "cash domain");
        require(cash + cents*n <= INT64_MAX / (units_per_cent + 59), "settlement overflow");
        fills.push_back({event ? event : e,when,n,cents});
        shares += n;
        cash += cents * n;
        impact += (side ? price - cents : cents - price) * n;
        fill = when;
        ++prints;
        reason = shares == requested ? "filled" : "partial";
        if (shares == requested) final_ns = ack();
    }
};

inline bool valid(Level l) {
    return l.price > 0 && l.price % 10000 == 0 && l.qty > 0 && l.qty % scale == 0;
}

inline bool within_totals(const Snapshot& b) {
    for (int side : {0,1}) {
        I left = b.total_qty[side];
        if (left == missing) continue;
        for (const auto& level : b.levels[side]) {
            if (level.qty <= 0) continue;
            if (level.qty > left) return false;
            left -= level.qty;
        }
    }
    return true;
}

struct Tape {
    std::vector<Snapshot> books;
    struct RawBatch { I offset, count; };
    std::vector<RawBatch> raw;
    I bundled_receipts{}, bundled_rows{};
    struct Exclusion { I r; View reason; };
    std::vector<Exclusion> excluded;
    I missing_receipts{};
    std::vector<Event> trades;
    I raw_books{}, raw_ticks{}, equal_r{}, invalid_ticks{}, ambiguous{}, duplicates{};
    I independent{}, directed{}, excess_depth{}, ambiguous_ticks{}, repeated_keys{};
    bool passive_clock;
    explicit Tape(std::vector<Snapshot> rows, std::vector<Event> ticks, bool shanghai)
        : raw_books(rows.size()), raw_ticks(ticks.size()), passive_clock(!shanghai) {
        auto order = [](const auto& a, const auto& b) {
            return std::tie(a.r,a.e) < std::tie(b.r,b.e);
        };
        std::sort(rows.begin(), rows.end(), order);
        I frontier = missing, offset = 0;
        for (size_t i = 0; i < rows.size();) {
            size_t j = i+1;
            while (j < rows.size() && rows[j].r == rows[i].r) ++j;
            // Count every row in this receipt before selecting the latest E or validating it.
            const RawBatch batch{offset+1,I(j-i)};
            const auto& b = rows[j-1];
            bool conflict = false;
            while (i < j) {
                const auto& other = rows[i++];
                if (other.e == b.e && other != b) conflict = true;
            }
            if (b.r == missing) { missing_receipts += batch.count; continue; }
            offset += batch.count;
            if (batch.count > 1) { ++bundled_receipts; bundled_rows += batch.count; }
            if (!end_of_session(b.r)) continue;
            if (b.r <= b.e || end_of_session(b.e) != end_of_session(b.r)) {
                excluded.push_back({b.r,"invalid_clock"});
                continue;
            }
            if (b.e <= frontier) {
                excluded.push_back({b.r,"stale_event"});
                continue;
            }
            frontier = b.e;
            if (conflict) { ++ambiguous; excluded.push_back({b.r,"conflict"}); continue; }
            if (!b.official) { excluded.push_back({b.r,"basis"}); continue; }
            if (!within_totals(b)) {
                ++excess_depth;
                excluded.push_back({b.r,"excess_depth"});
                continue;
            }
            const auto ask = b.levels[0][0], bid = b.levels[1][0];
            if (valid(ask) && valid(bid) && ask.price <= bid.price) {
                excluded.push_back({b.r,"crossed"});
                continue;
            }
            raw.push_back(batch);
            books.push_back(b);
        }

        auto batch_key = [](const Event& t) { return std::tie(t.r,t.channel,t.seq); };
        std::sort(ticks.begin(), ticks.end(), [&](const Event& a, const Event& b) {
            return batch_key(a) < batch_key(b);
        });
        std::set<std::pair<I,I>> seen;
        auto eligible = [](const Event& t) {
            return t.r > t.e && end_of_session(t.e) && t.r < end_of_session(t.e) &&
                   t.kind == Kind::trade && t.qty > 0 && t.seq > 0 && t.price > 0 &&
                   t.channel > 0 && t.price % 10000 == 0;
        };
        for (size_t i = 0; i < ticks.size();) {
            auto t = ticks[i];
            I count = 0;
            bool conflict = false;
            do {
                const auto& item = ticks[i++];
                equal_r += item.e == item.r;
                conflict |= item != t;
                if (eligible(item)) ++count;
                else ++invalid_ticks;
            } while (i < ticks.size() && batch_key(ticks[i]) == batch_key(t));
            if (!count) continue;
            independent += count;
            // A reused key at a later receipt cannot revise a previously visible print.
            bool first = seen.emplace(t.channel,t.seq).second;
            if (conflict) { ambiguous_ticks += count; continue; }
            duplicates += count-1;
            if (!first) { ++repeated_keys; continue; }
            if (!shanghai && t.id > 0 && t.ask > 0 && t.id != t.ask)
                t.side = t.id > t.ask ? 0 : 1;
            if (t.side == 0 || t.side == 1) {
                ++directed;
                if (!shanghai) trades.push_back(t);
            }
        }
        std::sort(trades.begin(),trades.end(),[](const Event& a,const Event& b) {
            return std::tie(a.r,a.e,a.channel,a.seq) < std::tie(b.r,b.e,b.channel,b.seq);
        });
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

// Price and size arithmetic only. Order eligibility is checked by the caller.
inline void sweep_levels(Leg& out,int side,const Ladder& original,Ladder& left) {
    for (size_t i = 0; i < left.size() && out.shares < out.requested; ++i) {
        if (!valid(original[i])) break;
        if (i && (side ? original[i].price >= original[i-1].price
                       : original[i].price <= original[i-1].price)) break;
        auto& level = left[i];
        I take = std::min(out.requested - out.shares, level.qty / scale);
        if (take) out.add(take, level.price / 10000, side, out.r);
        level.qty -= take * scale;
    }
}

struct Account {
    const Tape& tape;
    std::map<std::pair<size_t,int>, Ladder> depth;
    // Orders post in time priority. Reserve the prefix of each print that has
    // already served the public queue or earlier account orders at this price.
    struct Used { I public_qty{}, own_qty{}; };
    std::map<size_t,Used> consumed;
    struct Queue { I posted{}, public_ahead{}; };
    std::map<std::pair<int,I>,Queue> queues;
    I last_decision{};
    explicit Account(const Tape& t): tape(t) {}

    Leg execute(const Request& q, bool post = false) {
        require(q.decision >= last_decision && q.shares > 0 && q.shares <= 10000000 &&
                (q.side == 0 || q.side == 1), "invalid order or priority");
        last_decision = q.decision;
        Leg out{q.shares, q.decision + latency};
        out.final_ns = q.decision;
        if (!q.proven()) { out.reason = "unproved"; return out; }
        if (out.arrival >= end_of_session(q.decision)) { out.reason = "session"; return out; }
        out.final_ns = std::min(out.arrival + latency, end_of_session(q.decision)) + ack_delay;
        out.reason = "no_fresh_book";
        if (post && !tape.passive_clock) {
            out.reason = "unverified_trade_clock";
            out.final_ns = q.decision;
            out.arrival = never;
            return out;
        }
        auto k = tape.first(q.decision);
        if (k == tape.books.size()) return out;
        const Snapshot& book = tape.books[k];
        out.e = book.e;
        out.r = book.r;
        const int side = post ? 1 - q.side : q.side;
        const auto& original = book.levels[side];
        out.final_ns = book.r + ack_delay;
        if (!valid(original[0])) { out.reason = "no_quote"; return out; }
        out.reason = "depth_exhausted";
        out.price = original[0].price / 10000;
        if (!post) {
            auto& left = depth.try_emplace({k,side}, original).first->second;
            sweep_levels(out,side,original,left);
            return out;
        }
        out.final_ns = std::min(book.r + latency, end_of_session(q.decision)) + ack_delay;
        out.reason = "queue_unfilled";
        auto& state = queues[{side,original[0].price}];
        const auto after = [&](I r) {
            return std::upper_bound(tape.trades.begin(), tape.trades.end(), r,
                                    [](I t, const Event& x){ return t < x.r; });
        };
        I ahead = original[0].qty / scale;
        if (state.posted && book.r <= state.posted + latency) {
            I left = state.public_ahead;
            for (auto p = after(state.posted); p != tape.trades.end() && p->r <= book.r; ++p)
                if (p->e > state.posted && p->side == side && p->price == original[0].price)
                    left -= std::min(left,p->qty-consumed[p-tape.trades.begin()].own_qty);
            ahead = std::max(ahead,left);
        }
        state = {book.r,ahead};
        out.ahead = ahead;
        auto it = after(book.r);
        for (; it != tape.trades.end() && it->r <= book.r + latency &&
               it->r < end_of_session(q.decision) && out.shares < q.shares; ++it) {
            if (it->e <= book.r || it->side != side || it->price != original[0].price) continue;
            auto& used = consumed[it - tape.trades.begin()];
            const I free = it->qty - used.own_qty;
            const I queue = std::min(ahead,free);
            ahead -= queue;
            used.public_qty = std::max(used.public_qty,queue);
            require(free >= used.public_qty,"print conservation");
            const I take = std::min(q.shares - out.shares,free-used.public_qty);
            if (take) out.add(take, out.price, q.side, it->r, it->e);
            used.own_qty += take;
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
         + active.close.net(1-side)) / units_per_yuan;
}

inline I closing_size(I n, bool star) {
    return star ? (n >= 200 ? n : 0) : n / 100 * 100;
}
} // namespace execution
