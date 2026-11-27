#pragma once

#include "sse_opening_replay.hpp"
#include "sse_native.hpp"

#include <algorithm>
#include <stdexcept>

namespace sse_calibration::replay_detail {

using namespace sse340;

enum Field {
    first, added, observed, remaining, closed, exhausted, initial_quantity,
    last_initial, extreme, first_in_window, window_extreme, last_in_window, field_count
};
using LedgerRow = std::array<Integer, field_count>;
static_assert(sizeof(LedgerRow) == field_count * sizeof(Integer));

inline std::size_t lane(Side side) { return side == Side::buy ? 0 : 1; }

struct Ledger {
    std::vector<Integer> sequence, time, quantity, price, owner, bid, ask, ids, prices;
    std::vector<std::int8_t> kind, side, order_side, initial_leg;
    std::vector<std::uint8_t> continuous;
    std::vector<Integer> rows;
    Integer proof = absent;

    explicit Ledger(std::span<const Event> source, const Window& window) {
        for (auto* column : {&sequence, &time, &quantity, &price, &owner, &bid, &ask, &ids, &prices})
            column->reserve(source.size());
        kind.reserve(source.size());
        side.reserve(source.size());
        continuous.reserve(source.size());
        const auto maximum_quantity = std::numeric_limits<Integer>::max() / (2 * std::ssize(source));
        for (const auto& event : source) {
            if (event.qty <= 0 || event.qty > maximum_quantity
                || (event.kind != Kind::cancel && event.price <= 0)
                || (event.kind != Kind::trade && event.order <= 0)
                || (event.kind == Kind::order && event.side == Side::unknown)
                || (event.kind == Kind::trade && (event.bid <= 0 || event.ask <= 0)))
                throw std::invalid_argument("source value is outside the native ledger contract");
            for (auto id : {event.order, event.bid, event.ask}) if (id > 0) ids.push_back(id);
            if (event.price > 0) prices.push_back(event.price);
        }
        const auto unique = [](auto& axis) {
            if (!std::ranges::is_sorted(axis)) std::ranges::sort(axis);
            axis.erase(std::unique(axis.begin(), axis.end()), axis.end());
        };
        unique(ids);
        unique(prices);
        const auto slot = [&](Integer id, Integer& last) -> Integer {
            if (id <= 0) return absent;
            if (last != absent && ids[last] == id) return last;
            if (last + 1 < std::ssize(ids) && ids[last + 1] == id) return ++last;
            return last = std::lower_bound(ids.begin(), ids.end(), id) - ids.begin();
        };
        Integer last_order = absent, last_cancel = absent, last_bid = absent, last_ask = absent;
        for (const auto& event : source) {
            sequence.push_back(event.seq);
            time.push_back(event.ts);
            quantity.push_back(event.qty);
            price.push_back(event.price);
            owner.push_back(slot(event.order, event.kind == Kind::order ? last_order : last_cancel));
            bid.push_back(slot(event.bid, last_bid));
            ask.push_back(slot(event.ask, last_ask));
            kind.push_back(static_cast<std::int8_t>(event.kind));
            side.push_back(static_cast<std::int8_t>(event.side));
            continuous.push_back(window.evidence(event.ts));
        }
        rows.resize(ids.size() * field_count);
        order_side.resize(ids.size());
        initial_leg.resize(source.size());
    }

    void certify(const Window& window) {
        const std::array columns{sequence.data(), time.data(), quantity.data(), price.data(),
            owner.data(), bid.data(), ask.data()};
        const std::array<const Integer*, 7> input{columns[0], columns[1], columns[2], columns[3],
            columns[4], columns[5], columns[6]};
        const auto status = sse_order_ledger_v3(sequence.size(), ids.size(), prices.size(), kind.data(), side.data(),
            continuous.data(), input.data(), prices.data(), window.start, 1, rows.data(),
            order_side.data(), initial_leg.data(), &proof, nullptr, nullptr);
        if (status != 0)
            throw std::invalid_argument("source fails SSE native resting ledger certification");
    }

    LedgerRow row(Integer slot) const {
        LedgerRow result;
        std::copy_n(rows.data() + slot * field_count, field_count, result.data());
        return result;
    }
};

struct NativeBooks {
    std::array<std::vector<Level>, 2> levels;
    std::array<Integer, 2> totals{};
    unsigned changed = 0;

    void update(BookState& result) {
        if (!changed) return;
        for (std::size_t i = 0; i < levels.size(); ++i) {
            if (!(changed & (1U << i))) continue;
            auto& dest = result.sides[i];
            dest.depth = totals[i];
            auto at = dest.levels.begin();
            const auto copy = [&](auto first, auto last) {
                while (first != last && at != dest.levels.end()) {
                    *at++ = *first;
                    ++first;
                }
                std::fill(at, dest.levels.end(), Level{});
            };
            if (i == 0) copy(levels[i].rbegin(), levels[i].rend());
            else copy(levels[i].begin(), levels[i].end());
        }
        const auto bid = result.sides[0].levels[0].price, ask = result.sides[1].levels[0].price;
        result.complete = !(bid > 0 && ask > 0 && bid >= ask);
        changed = 0;
    }

    void change(Side side, Integer price, Integer delta) {
        const auto i = lane(side);
        auto& book = levels[i];
        const auto position = std::ranges::lower_bound(book, price, {}, &Level::price);
        if (position == book.end() || position->price != price) {
            if (delta) book.insert(position, {price, delta});
        } else {
            position->quantity += delta;
            if (!position->quantity) book.erase(position);
        }
        totals[i] += delta;
        changed |= 1U << i;
    }
};

inline std::vector<Integer> capture_fifo(std::span<const Event> source, const Ledger& ledger,
    const Window& window, std::vector<Integer>& fifo_index) {
    std::vector<Integer> positions;
    std::vector<std::int8_t> legs;
    for (std::size_t pos = 0; pos < source.size(); ++pos) {
        fifo_index[pos] = positions.size();
        if (!window.evidence(source[pos].ts)) continue;
        positions.push_back(pos);
        switch (source[pos].kind) {
        case Kind::order: legs.push_back(0); break;
        case Kind::cancel: legs.push_back(3); break;
        case Kind::trade:
            legs.push_back(1);
            positions.push_back(pos);
            legs.push_back(2);
            break;
        }
    }
    const std::array columns{ledger.quantity.data(), ledger.price.data(), ledger.owner.data(),
        ledger.bid.data(), ledger.ask.data(), static_cast<const Integer*>(positions.data())};
    std::vector<Integer> values(positions.size());
    if (!values.empty() && sse_fifo_prestate(source.size(), ledger.ids.size(), values.size(),
        ledger.kind.data(), ledger.side.data(), columns.data(), legs.data(), values.data()))
        throw std::logic_error("certified source cannot construct FIFO state");
    return values;
}

inline void build_lifecycle(OpeningReplay& replay, const Window& window, const Ledger& ledger,
    std::span<const Integer> births, std::span<Integer> by_slot) {
    struct PendingChild {
        Integer owner;
        Child child;
    };
    std::vector<PendingChild> pending;
    pending.reserve(replay.events.size() - replay.orders.size());
    replay.lifecycle.reserve(replay.orders.size());
    std::ranges::fill(by_slot, absent);
    const auto consume = [&](Integer slot, const Event& e, Integer position, Leg leg) {
        const auto owner = by_slot[slot];
        if (owner == absent) return;  // Context order, serviced by the native ledger.
        auto& life = replay.lifecycle[owner];
        const auto before = life.remaining;
        life.remaining -= e.qty;
        if (life.remaining < 0) throw std::logic_error("public lifecycle violates integer conservation");
        if (leg == Leg::cancel) {
            life.cancelled += e.qty;
            if (life.first_cancel == absent) life.first_cancel = position;
            life.last_cancel = position;
        } else {
            life.traded += e.qty;
            if (life.first_trade == absent) life.first_trade = position;
            life.last_trade = position;
        }
        if (life.remaining == 0) {
            life.terminal_pos = position;
            life.terminal_ts = e.ts;
        }
        ++life.child_end;
        pending.push_back({owner, {position, before, life.remaining, leg}});
    };
    std::size_t fact = 0;
    for (std::size_t position = 0; position < replay.events.size(); ++position) {
        const auto& item = replay.events[position];
        const auto& e = item.event;
        if (e.kind == Kind::order) {
            if (fact == replay.orders.size() || replay.orders[fact].id != e.order)
                throw std::logic_error("public fact and submit order differ");
            const auto& order = replay.orders[fact++];
            if (window.evidence(e.ts)) {
                const auto slot = item.logical_birth ? births[item.source_pos] : ledger.owner[item.source_pos];
                by_slot[slot] = std::ssize(replay.lifecycle);
                Lifecycle life{e.order, Integer(position), e.seq, e.ts, e.price, e.qty};
                life.remaining = e.qty;
                life.terminal_ts = window.end;
                life.count_eligible = window.evidence(replay.events[position].event.ts);
                life.visible_has_add = order.has_add();
                life.visible_initial_quantity = order.initial_quantity;
                replay.lifecycle.push_back(life);
            }
        } else if (e.kind == Kind::trade) {
            consume(ledger.bid[item.source_pos], e, position, Leg::trade_bid);
            consume(ledger.ask[item.source_pos], e, position, Leg::trade_ask);
        } else {
            consume(ledger.owner[item.source_pos], e, position, Leg::cancel);
        }
    }
    Integer offset = 0;
    for (auto& life : replay.lifecycle) {
        const auto count = life.child_end;
        life.child_begin = life.child_end = offset;
        offset += count;
    }
    // Scatter into each order's contiguous slice in original event/leg order.
    replay.children.resize(offset);
    for (const auto& [owner, child] : pending)
        replay.children[replay.lifecycle[owner].child_end++] = child;
}

// The calibration consumers use FIFO, the best five native levels, and
// public order lifecycles. They do not read the factor depth projection or
// per-action public price-level totals. The shared ledger still certifies all
// source messages, including the context before the opening window.
inline OpeningReplay replay_admitted(std::span<const Event> source, std::span<const ClockPosition> clock,
    const Window& window) {
    OpeningReplay result;
    if (source.empty()) return result;
    if (source.size() != clock.size()) throw std::invalid_argument("source and clock sizes differ");
    Ledger ledger(source, window);
    ledger.certify(window);
    if (ledger.proof != absent) result.cutoff_proof_order = ledger.ids[ledger.proof];
    std::vector<Integer> by_slot(ledger.ids.size(), absent);
    std::vector<Integer> births(source.size(), absent);
    std::size_t order_count = 0;
    for (std::size_t slot = 0; slot < ledger.ids.size(); ++slot) {
        const auto first_position = ledger.row(slot)[first];
        if (first_position == absent) continue;
        births[first_position] = slot;
        ++order_count;
    }
    result.orders.reserve(order_count);
    auto event_capacity = std::ssize(source);
    Integer state_adjustment = 0;
    for (auto& birth : births) {
        const auto slot = birth;
        if (slot == absent) continue;
        const auto row = ledger.row(slot);
        const auto begin = row[first], add = row[added], last = row[last_initial];
        const auto execution = row[first_in_window], last_window = row[last_in_window];
        const auto first_time = source[execution == absent ? begin : execution].ts;
        const auto endpoint = last == absent ? add : last;
        const PublicOrder fact{ledger.ids[slot], row[observed], row[initial_quantity],
            add == absent ? missing_integer : source[add].price,
            execution == absent ? missing_integer : row[window_extreme], first_time,
            last_window == absent ? first_time : source[last_window].ts, clock[endpoint].mapped,
            begin, add, last, row[closed], last == absent ? missing_integer : row[extreme],
            static_cast<Side>(ledger.order_side[slot])};
        if (fact.price() <= 0) throw std::invalid_argument("logical order has no positive public price");
        if (last != absent) {
            ++event_capacity;
            state_adjustment += window.evidence(source[begin].ts);
        } else birth = absent;
        if (add != absent && row[initial_quantity] > 0) {
            --event_capacity;
            state_adjustment -= window.evidence(source[add].ts);
        }
        by_slot[slot] = result.orders.size();
        result.orders.push_back(fact);
    }
    result.events.reserve(event_capacity);
    const auto fact_of = [&](Integer slot) -> const PublicOrder& {
        if (slot < 0 || by_slot[slot] < 0) throw std::logic_error("source leg has no certified public order");
        return result.orders[by_slot[slot]];
    };
    NativeBooks book;
    BookState book_state;
    Integer deferred_first = absent, deferred_until = absent;
    std::vector<Integer> fifo_index(source.size());
    const auto fifo = capture_fifo(source, ledger, window, fifo_index);
    result.states.reserve(std::ssize(fifo) + state_adjustment);
    Integer prior_trade = absent;
    const auto append = [&](Event e, Side vendor, Integer pos, bool birth) -> Integer {
        if (!result.events.empty() && result.events.back().event.seq >= e.seq)
            throw std::invalid_argument("public logical sequence overlaps another message");
        result.events.push_back({e, vendor, pos, birth});
        return result.events.size() - 1;
    };
    const auto add_state = [&](Integer event_pos, Integer source_pos, const PublicOrder& fact,
        Leg leg, Integer ahead, const BookState& before, const BookState& after) {
        if (!window.evidence(source[source_pos].ts)) return;
        const auto& e = result.events[event_pos].event;
        const bool trade = leg == Leg::trade_bid || leg == Leg::trade_ask;
        const bool has_recent = prior_trade != absent && source[source_pos].ts - source[prior_trade].ts <= second;
        result.states.push_back({event_pos, fact.id, ahead, 0, trade ? e.price : fact.price(), e.qty,
            before.sides[0].levels[0].price, before.sides[1].levels[0].price, fact.price(),
            has_recent ? source[prior_trade].price : missing_integer,
            has_recent ? source[prior_trade].ts : missing_integer, e.ts, fact.side,
            prior_trade != absent ? source[prior_trade].side : Side::unknown, leg, true,
            before, after});
    };
    BookState before;
    for (Integer pos = 0; pos < Integer(source.size()); ++pos) {
        auto e = source[pos];
        const auto& mapped = clock[pos];
        const bool in_window = window.evidence(e.ts);
        if (in_window) {
            book.update(book_state);
            before = book_state;
        }
        {
            const auto decrease = [&](Integer slot) {
                const auto& order = fact_of(slot);
                if (order.has_add() && order.add_source < pos)
                    book.change(order.side, order.display_price, -e.qty);
            };
            if (e.kind == Kind::order) book.change(e.side, e.price, e.qty);
            else if (e.kind == Kind::cancel) decrease(ledger.owner[pos]);
            else {
                decrease(ledger.bid[pos]);
                decrease(ledger.ask[pos]);
            }
            if (in_window) book.update(book_state);
            if (pos == deferred_until) {
                result.states[deferred_first].after = book_state;
                result.states[deferred_first + 1].after = book_state;
                deferred_until = absent;
            }
        }
        e.seq = mapped.mapped;
        const auto residual = e.kind == Kind::order && fact_of(ledger.owner[pos]).initial_quantity > 0;
        if (mapped.native != source[pos].seq || mapped.birth != (births[pos] != absent)
            || mapped.residual != residual)
            throw std::invalid_argument("equity clock support differs from native ledger");
        if (births[pos] != absent) {
            const auto& fact = fact_of(births[pos]);
            const Event order{e.seq - 1, fact.first_time, fact.quantity, fact.price(), fact.id, 0, 0,
                Kind::order, fact.side};
            const auto p = append(order, fact.side, pos, true);
            add_state(p, pos, fact, Leg::order, 0, before, before);
        }
        if (residual) continue;
        if (e.kind == Kind::order) {
            const auto& fact = fact_of(ledger.owner[pos]);
            const auto p = append(e, e.side, pos, false);
            const auto ahead = in_window ? fifo[fifo_index[pos]] : missing_integer;
            add_state(p, pos, fact, Leg::order, ahead, before, book_state);
        } else {
            const auto vendor = e.side;
            e.side = Side::unknown;
            const auto p = append(e, vendor, pos, false);
            if (in_window) {
                const auto i = fifo_index[pos];
                if (e.kind == Kind::trade) {
                    const auto& bid = fact_of(ledger.bid[pos]);
                    const auto& ask = fact_of(ledger.ask[pos]);
                    if (const auto leg = ledger.initial_leg[pos]) {
                        const auto& active = leg > 0 ? bid : ask;
                        if (active.last_initial_source == pos && active.has_add()) {
                            // The ledger allows one pending active order. Both
                            // trade legs use the book after its residual add.
                            deferred_first = std::ssize(result.states);
                            deferred_until = active.add_source;
                        }
                    }
                    add_state(p, pos, bid, Leg::trade_bid, fifo[i], before, book_state);
                    add_state(p, pos, ask, Leg::trade_ask, fifo[i + 1], before, book_state);
                } else add_state(p, pos, fact_of(ledger.owner[pos]), Leg::cancel, fifo[i], before, book_state);
            }
            if (e.kind == Kind::trade && in_window) prior_trade = pos;
        }
    }
    for (auto& state : result.states) {
        if (state.leg != Leg::order) continue;
        const auto& event = result.events[state.event_pos];
        if (!event.logical_birth) continue;
        const auto endpoint = fact_of(births[event.source_pos]).initial_end_seq;
        const auto next = std::upper_bound(result.states.begin(), result.states.end(), endpoint,
            [&](Integer seq, const ActionState& row) { return seq < result.events[row.event_pos].event.seq; });
        if (next != result.states.end()) {
            state.display_best_bid = next->before.sides[0].levels[0].price;
            state.display_best_ask = next->before.sides[1].levels[0].price;
        }
    }
    build_lifecycle(result, window, ledger, births, by_slot);
    return result;
}

}  // namespace sse_calibration::replay_detail
