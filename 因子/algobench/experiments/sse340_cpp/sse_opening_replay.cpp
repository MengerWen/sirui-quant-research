#include "sse_opening_replay.hpp"
#include "sse_opening_depth.hpp"
#include "sse_native.hpp"
#include "stage2_native_probes.hpp"

#include <algorithm>
#include <map>
#include <stdexcept>
#include <type_traits>

namespace sse340 {
namespace {

enum Field {
    first, added, observed, remaining, closed, exhausted, initial_quantity,
    last_initial, extreme, first_in_window, window_extreme, last_in_window, field_count
};
using LedgerRow = std::array<Integer, field_count>;
static_assert(sizeof(LedgerRow) == field_count * sizeof(Integer));
static_assert(sizeof(DepthRow) == 17 * sizeof(Integer));

std::size_t lane(Side side) { return side == Side::buy ? 0 : 1; }

struct Ledger {
    std::vector<Integer> sequence, time, quantity, price, owner, bid, ask, ids, prices;
    std::vector<std::int8_t> kind, side, order_side, initial_leg, excess;
    std::vector<std::uint8_t> continuous;
    std::vector<Integer> rows, checkpoints;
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
            std::sort(axis.begin(), axis.end());
            axis.erase(std::unique(axis.begin(), axis.end()), axis.end());
        };
        unique(ids);
        unique(prices);
        const auto slot = [&](Integer id) -> Integer {
            return id > 0 ? std::lower_bound(ids.begin(), ids.end(), id) - ids.begin() : absent;
        };
        for (const auto& event : source) {
            sequence.push_back(event.seq);
            time.push_back(event.ts);
            quantity.push_back(event.qty);
            price.push_back(event.price);
            owner.push_back(slot(event.order));
            bid.push_back(slot(event.bid));
            ask.push_back(slot(event.ask));
            kind.push_back(static_cast<std::int8_t>(event.kind));
            side.push_back(static_cast<std::int8_t>(event.side));
            continuous.push_back(window.evidence(event.ts));
        }
        rows.resize(ids.size() * field_count);
        order_side.resize(ids.size());
        excess.resize(ids.size());
        initial_leg.resize(source.size());
        checkpoints.resize(source.size() * 8, absent);
    }

    bool scan(const Window& window, bool phase_present, std::vector<Integer>* atoms) {
        const std::array columns{sequence.data(), time.data(), quantity.data(), price.data(),
            owner.data(), bid.data(), ask.data()};
        const std::array<const Integer*, 7> input{columns[0], columns[1], columns[2], columns[3],
            columns[4], columns[5], columns[6]};
        const auto invoke = [&](auto kernel, auto... optional) {
            return kernel(sequence.size(), ids.size(), prices.size(), kind.data(), side.data(),
                continuous.data(), input.data(), prices.data(), window.start, 1, rows.data(),
                order_side.data(), initial_leg.data(), &proof, checkpoints.data(), excess.data(), optional...);
        };
        if (atoms) atoms->resize(ids.size() * AggressiveAtom::width);
        const auto status = atoms ? invoke(sse_order_ledger_aggressiveness_v1, atoms->data())
                                  : invoke(sse_order_ledger_v3);
        if (status == 0) return true;
        // The native ledger writes a complete checkpoint after each accepted message.
        // On input rejection, the first untouched checkpoint locates the failed message.
        if (status == 1 && !phase_present) {
            for (std::size_t pos = 0; pos < sequence.size(); ++pos) {
                if (checkpoints[8 * pos] != absent) continue;
                if (kind[pos] == static_cast<std::int8_t>(Kind::order)) {
                    const auto slot = owner[pos];
                    const auto order = row(slot);
                    if (order[first] != absent && order[added] == absent && order[closed] == absent
                        && order_side[slot] == side[pos] && order[exhausted] == 0)
                        return false;
                }
                break;
            }
        }
        throw std::invalid_argument("source fails SSE native resting ledger certification");
    }

    LedgerRow row(Integer slot) const {
        LedgerRow result;
        std::copy_n(rows.data() + slot * field_count, field_count, result.data());
        return result;
    }
};

struct NativeBooks {
    std::array<std::map<Integer, Integer>, 2> levels;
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
                    *at++ = {first->first, first->second};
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
        const auto position = book.try_emplace(price, 0).first;
        position->second += delta;
        totals[i] += delta;
        changed |= 1U << i;
        if (position->second == 0) book.erase(position);
    }
};

void project_depth(const Ledger& ledger, std::span<const Integer> order_slots, const Window& window,
    std::vector<DepthRow>& output, DepthObservabilityMode mode, PublicDepthDiagnostics* diagnostics) {
    std::vector<Integer> data, projected(order_slots.size() * 17);
    std::vector<std::int8_t> sides, excess;
    data.reserve(order_slots.size() * field_count);
    for (auto slot : order_slots) {
        const auto row = ledger.row(slot);
        data.insert(data.end(), row.begin(), row.end());
        sides.push_back(ledger.order_side[slot]);
        excess.push_back(ledger.excess[slot]);
    }
    std::array<Integer, 2> pure_t{};
    const auto count = sse_public_depth_rows_v2(ledger.time.size(), order_slots.size(), ledger.time.data(),
        data.data(), sides.data(), ledger.checkpoints.data(), excess.data(), window.start, window.end,
        projected.data(), static_cast<int>(mode), diagnostics ? pure_t.data() : nullptr);
    if (count < 0) throw std::logic_error("invalid coordinates in certified public depth projection");
    if (diagnostics) *diagnostics = {pure_t[0], pure_t[1]};
    output.reserve(count);
    for (Integer i = 0; i < count; ++i) {
        const auto* p = projected.data() + 17 * i;
        output.push_back({p[0],p[1],p[2],p[3],p[4],p[5],p[6],p[7],p[8],p[9],p[10],
            p[11],p[12],p[13],p[14],p[15],p[16]});
    }
}

std::vector<Integer> capture_fifo(std::span<const Event> source, const Ledger& ledger,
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

void public_levels(OpeningReplay& replay) {
    std::array<std::vector<Integer>, 4> facts;
    std::vector<std::int8_t> sides;
    for (const auto& order : replay.orders) {
        if (!order.has_add()) continue;
        facts[0].push_back(order.id);
        facts[1].push_back(order.initial_end_seq);
        facts[2].push_back(order.display_price);
        facts[3].push_back(order.quantity - order.initial_quantity);
        sides.push_back(static_cast<std::int8_t>(order.side));
    }
    std::array<std::vector<Integer>, 5> messages;
    std::vector<std::int8_t> kinds;
    for (const auto& item : replay.events) {
        const auto& e = item.event;
        messages[0].push_back(e.seq);
        messages[1].push_back(e.qty);
        messages[2].push_back(e.bid);
        messages[3].push_back(e.ask);
        messages[4].push_back(e.order);
        kinds.push_back(static_cast<std::int8_t>(e.kind));
    }
    std::array<std::vector<Integer>, 2> requests;
    std::vector<std::int8_t> directions;
    for (const auto& state : replay.states) {
        requests[0].push_back(replay.events[state.event_pos].event.seq);
        requests[1].push_back(state.action_price);
        directions.push_back(static_cast<std::int8_t>(state.side));
    }
    const std::array<const Integer*, 4> f{facts[0].data(), facts[1].data(), facts[2].data(), facts[3].data()};
    const std::array<const Integer*, 5> m{messages[0].data(), messages[1].data(), messages[2].data(),
        messages[3].data(), messages[4].data()};
    const std::array<const Integer*, 2> r{requests[0].data(), requests[1].data()};
    std::vector<Integer> output(replay.states.size());
    if (sse_public_level_before(sides.size(), f.data(), sides.data(), kinds.size(), m.data(), kinds.data(),
        output.size(), r.data(), directions.data(), output.data()))
        throw std::logic_error("invalid public level conservation");
    for (std::size_t i = 0; i < output.size(); ++i) replay.states[i].public_level_before = output[i];
}

void build_lifecycle(OpeningReplay& replay, const Window& window, const Ledger& ledger,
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

}  // namespace

OpeningReplay replay_opening(std::span<const Event> source, std::span<const ClockPosition> clock,
    const Window& window, bool phase_present, bool capture_states) {
    return replay_opening(source, clock, window, phase_present, capture_states, DepthObservabilityMode::Strict);
}

OpeningReplay replay_opening(std::span<const Event> source, std::span<const ClockPosition> clock,
    const Window& window, bool phase_present, bool capture_states,
    DepthObservabilityMode depth_mode, PublicDepthDiagnostics* depth_diagnostics) {
    return replay_opening(source, clock, window, phase_present, capture_states, depth_mode, depth_diagnostics, nullptr);
}

OpeningReplay replay_opening(std::span<const Event> source, std::span<const ClockPosition> clock,
    const Window& window, bool phase_present, bool capture_states,
    DepthObservabilityMode depth_mode, PublicDepthDiagnostics* depth_diagnostics, NativeProbeResult* probes) {
    OpeningReplay result;
    if (depth_diagnostics) *depth_diagnostics = {};
    if (source.empty()) return result;
    if (source.size() != clock.size()) throw std::invalid_argument("source and clock sizes differ");
    Ledger ledger(source, window);
    std::vector<Integer> atoms;
    if (!ledger.scan(window, phase_present, probes ? &atoms : nullptr)) {
        result.excluded = true;
        return result;
    }
    if (ledger.proof != absent) result.cutoff_proof_order = ledger.ids[ledger.proof];
    std::vector<Integer> born_slots, by_slot(ledger.ids.size(), absent);
    std::vector<Integer> births(source.size(), absent);
    for (std::size_t i = 0; i < ledger.ids.size(); ++i) {
        if (ledger.row(i)[first] != absent) born_slots.push_back(i);
    }
    std::stable_sort(born_slots.begin(), born_slots.end(), [&](auto lhs, auto rhs) {
        return ledger.row(lhs)[first] < ledger.row(rhs)[first];
    });
    result.orders.reserve(born_slots.size());
    // 在已存在的逻辑委托遍历中计数，避免回放期间反复搬移盘口快照。
    auto event_capacity = std::ssize(source);
    Integer state_adjustment = 0;
    for (auto slot : born_slots) {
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
            births[begin] = slot;
            ++event_capacity;
            if (capture_states) state_adjustment += window.evidence(source[begin].ts);
        }
        if (add != absent && row[initial_quantity] > 0) {
            --event_capacity;
            if (capture_states) state_adjustment -= window.evidence(source[add].ts);
        }
        by_slot[slot] = result.orders.size();
        result.orders.push_back(fact);
    }
    result.events.reserve(event_capacity);
    const auto fact_of = [&](Integer slot) -> const PublicOrder& {
        if (slot < 0 || by_slot[slot] < 0) throw std::logic_error("source leg has no certified public order");
        return result.orders[by_slot[slot]];
    };
    if (!phase_present) {
        for (std::size_t i = 0; i < source.size(); ++i) {
            const auto* cp = ledger.checkpoints.data() + 8 * i;
            if (window.evidence(source[i].ts) && cp[0] > 0 && cp[4] > 0 && cp[0] >= cp[4]) {
                result = {};
                result.excluded = true;
                return result;
            }
        }
    }
    if (probes) {
        for (const auto slot : born_slots) {
            const auto row = ledger.row(slot);
            const auto& entry = source[row[first]];
            const auto* values = atoms.data() + slot * AggressiveAtom::width;
            if (!window.evidence(entry.ts) || values[AggressiveAtom::legs] == 0) continue;
            AggressiveAtom atom;
            std::copy_n(values, AggressiveAtom::width, atom.values.begin());
            atom.order_id = ledger.ids[slot];
            atom.first_seq = entry.seq;
            atom.first_ts = entry.ts;
            atom.side = static_cast<Side>(ledger.order_side[slot]);
            atom.has_add = row[added] != absent;
            probes->aggressive(atom);
        }
        std::vector<Integer>().swap(atoms);
    }
    project_depth(ledger, born_slots, window, result.depth, depth_mode, depth_diagnostics);
    NativeBooks book;
    BookState book_state;
    Integer deferred_first = absent, deferred_until = absent;
    std::vector<Integer> fifo_index;
    std::vector<Integer> fifo;
    if (capture_states) {
        fifo_index.resize(source.size());
        fifo = capture_fifo(source, ledger, window, fifo_index);
        result.states.reserve(std::ssize(fifo) + state_adjustment);
    }
    Integer prior_trade = absent;
    Integer last_native_trade = 0, last_trade_before_episode = 0;
    const std::array<Integer, 8> empty_book{};
    const auto checkpoint_before = [&](Integer pos) {
        return pos == 0 ? empty_book.data() : ledger.checkpoints.data() + 8 * (pos - 1);
    };
    const auto append = [&](Event e, Side vendor, Integer pos, bool birth) -> Integer {
        if (!result.events.empty() && result.events.back().event.seq >= e.seq)
            throw std::invalid_argument("public logical sequence overlaps another message");
        result.events.push_back({e, vendor, pos, birth});
        return result.events.size() - 1;
    };
    const auto add_state = [&](Integer event_pos, Integer source_pos, const PublicOrder& fact,
        Leg leg, Integer ahead, const BookState& before, const BookState& after) {
        if (!capture_states || !window.evidence(source[source_pos].ts)) return;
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
    for (Integer pos = 0; pos < Integer(source.size()); ++pos) {
        auto e = source[pos];
        const auto& mapped = clock[pos];
        if (probes) {
            if (e.kind == Kind::trade) {
                if (births[pos] != absent) last_trade_before_episode = last_native_trade;
                if (ledger.initial_leg[pos] != 0)
                    probes->follow.trade(e.ts, probes->channel, e.seq, e.side, e.price);
                last_native_trade = e.price;
            } else if (e.kind == Kind::cancel && window.evidence(e.ts)) {
                const auto& resting = fact_of(ledger.owner[pos]);
                const auto* cp = checkpoint_before(pos) + 4 * lane(resting.side);
                probes->follow.cancel(e.ts, probes->channel, e.seq, resting.side, resting.display_price,
                    e.qty, cp[1] + cp[3]);
            } else if (e.kind == Kind::order && window.evidence(e.ts)) {
                const auto& fact = fact_of(ledger.owner[pos]);
                probes->observe_add(e, source[fact.first_source], fact.deepest_price,
                    checkpoint_before(fact.first_source),
                    fact.first_source == pos ? last_native_trade : last_trade_before_episode);
            }
        }
        const auto before = book_state;
        if (capture_states) {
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
            book.update(book_state);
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
            const auto ahead = capture_states && window.evidence(e.ts) ? fifo[fifo_index[pos]] : missing_integer;
            add_state(p, pos, fact, Leg::order, ahead, before, book_state);
        } else {
            const auto vendor = e.side;
            e.side = Side::unknown;
            const auto p = append(e, vendor, pos, false);
            if (capture_states && window.evidence(e.ts)) {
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
            if (e.kind == Kind::trade && window.evidence(e.ts)) prior_trade = pos;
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
    public_levels(result);
    build_lifecycle(result, window, ledger, births, by_slot);
    return result;
}

}  // namespace sse340
