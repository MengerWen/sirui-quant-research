#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <exception>
#include <limits>
#include <set>
#include <vector>

#if defined(_WIN32)
#define LEDGER_API extern "C" __declspec(dllexport)
#else
#define LEDGER_API extern "C" __attribute__((visibility("default")))
#endif
#define LEDGER_HASH_VALUE(value) #value
#define LEDGER_HASH(value) LEDGER_HASH_VALUE(value)

namespace {
using Index = std::int64_t;
constexpr Index missing_integer = std::numeric_limits<Index>::min();
enum Field {
    first, added, observed, remaining, closed, exhausted, initial_quantity,
    last_initial, extreme, first_in_window, window_extreme, last_in_window, fields
};

struct Order {
    Index traded = 0, cancelled = 0, price = -1, next = -1;
    Index last_trade_seq = 0, latest_cancel_ts = missing_integer;
};

struct Level {
    Index head = -1, tail = -1, depth = 0;
};

struct Book {
    Book(Index prices, bool capture) : levels{std::vector<Level>(prices), std::vector<Level>(prices)},
                                      best{-1, prices}, capture_(capture) {}

    void change(Index leg, Index price, Index delta) {
        auto& depth = levels[leg][price].depth;
        const auto updated = depth + delta;
        if (capture_) {
            if (!depth && updated) active_[leg].insert(price);
            else if (depth && !updated) active_[leg].erase(price);
        }
        depth = updated;
    }

    void checkpoint(const Index* prices, Index* output) const {
        std::fill_n(output, 8, Index{0});
        auto write = [&](Index leg, auto at, auto end) {
            for (Index level = 0; level < 2 && at != end; ++level, ++at) {
                output[4 * leg + 2 * level] = prices[*at];
                output[4 * leg + 2 * level + 1] = levels[leg][*at].depth;
            }
        };
        write(0, active_[0].rbegin(), active_[0].rend());
        write(1, active_[1].begin(), active_[1].end());
    }

    std::array<Index, 2> top_depth(Index leg) const {
        const auto read = [&](auto at, auto end) {
            std::array<Index, 2> depth{};
            for (auto& qty : depth) {
                if (at == end) break;
                qty = levels[leg][*at++].depth;
            }
            return depth;
        };
        const auto& prices = active_[leg];
        return leg == 0 ? read(prices.rbegin(), prices.rend()) : read(prices.begin(), prices.end());
    }

    std::array<std::vector<Level>, 2> levels;
    std::array<Index, 2> best;

private:
    bool capture_;
    std::array<std::set<Index>, 2> active_;
};

// Optional independent int64 row ABI, indexed by the dense input order slots.
enum AggressivenessField {
    sweep_levels, pre_d1, pre_d2, trade_legs, first_price, farthest_price,
    executed_qty, episode_closed, aggressiveness_width
};

Index lane(std::int8_t side) { return side == 1 ? 0 : 1; }

class QuantityPrefix {
public:
    explicit QuantityPrefix(Index count) : quantities_(count + 1, 0) {}

    void change(Index rank, Index delta) {
        for (Index index = rank + 1; index < static_cast<Index>(quantities_.size()); index += index & -index)
            quantities_[index] += delta;
    }

    Index before(Index rank) const {
        Index total = 0;
        for (Index index = rank; index > 0; index -= index & -index)
            total += quantities_[index];
        return total;
    }

private:
    std::vector<Index> quantities_;
};

bool fifo_prestate(Index event_count, Index order_count, Index row_count,
                   const std::int8_t* kind, const std::int8_t* side,
                   const Index* const* columns, const std::int8_t* leg, Index* output) {
    const auto qty = columns[0], price = columns[1], owner = columns[2];
    const auto bid = columns[3], ask = columns[4], source = columns[5];
    std::array<std::vector<Index>, 2> entries;
    std::vector<Index> submit(order_count, event_count), ranks(order_count), remaining(order_count);
    for (Index pos = 0; pos < event_count; ++pos) {
        if (kind[pos] != 0) continue;
        const auto slot = owner[pos];
        if (slot < 0 || slot >= order_count || submit[slot] != event_count ||
                (side[pos] != 1 && side[pos] != -1) || price[pos] <= 0) return false;
        submit[slot] = pos;
        entries[lane(side[pos])].push_back(pos);
    }
    // Native adds determine queue order, including the residual of an active order.
    for (Index book_side = 0; book_side < 2; ++book_side) {
        auto& positions = entries[book_side];
        std::stable_sort(positions.begin(), positions.end(), [&](Index lhs, Index rhs) {
            return book_side == 0 ? price[lhs] > price[rhs] : price[lhs] < price[rhs];
        });
        for (Index rank = 0; rank < static_cast<Index>(positions.size()); ++rank)
            ranks[owner[positions[rank]]] = rank;
    }
    std::array<QuantityPrefix, 2> books{
        QuantityPrefix(entries[0].size()), QuantityPrefix(entries[1].size())};
    const auto book_for = [&](Index slot) -> QuantityPrefix& { return books[lane(side[submit[slot]])]; };
    const auto deduct = [&](Index pos, Index slot) {
        if (slot < 0 || submit[slot] >= pos) return;
        const auto reduction = std::min(qty[pos], remaining[slot]);
        remaining[slot] -= reduction;
        book_for(slot).change(ranks[slot], -reduction);
    };
    Index row = 0;
    for (Index pos = 0; pos < event_count; ++pos) {
        while (row < row_count && source[row] == pos) {
            const auto row_leg = leg[row];
            const auto slot = row_leg == 1 ? bid[pos] : row_leg == 2 ? ask[pos] : owner[pos];
            output[row++] = slot >= 0 && submit[slot] <= pos
                ? book_for(slot).before(ranks[slot]) : missing_integer;
        }
        if (kind[pos] == 0) {
            const auto slot = owner[pos];
            remaining[slot] = qty[pos];
            book_for(slot).change(ranks[slot], qty[pos]);
        } else if (kind[pos] == 1) {
            deduct(pos, bid[pos]);
            deduct(pos, ask[pos]);
        } else {
            deduct(pos, owner[pos]);
        }
    }
    return row == row_count;
}

void extend_extreme(Index& extreme_price, Index price, std::int8_t side) {
    if (!extreme_price) extreme_price = price;
    else if (side == 1) extreme_price = std::max(extreme_price, price);
    else extreme_price = std::min(extreme_price, price);
}

template<bool CaptureAggressiveness = false>
bool scan(Index count, Index order_count, Index price_count,
          const std::int8_t* kind, const std::int8_t* side, const std::uint8_t* continuous,
          const Index* const* columns, const Index* prices, Index window_start, bool close_initial,
          Index* data, std::int8_t* order_side, std::int8_t* initial_legs, Index& proof,
          Index* checkpoints, std::int8_t* public_excess_cancel, Index* aggressiveness = nullptr) {
    const auto seq = columns[0], ts = columns[1], quantity = columns[2], event_price = columns[3];
    const auto owner = columns[4], bid = columns[5], ask = columns[6];
    const auto row = [&](Index slot) { return data + slot * fields; };
    const auto price_slot = [&](Index price) {
        return static_cast<Index>(std::lower_bound(prices, prices + price_count, price) - prices);
    };
    std::vector<Order> orders(order_count);
    Book book(price_count, checkpoints || CaptureAggressiveness);
    std::fill_n(data, order_count * fields, Index{0});
    if constexpr (CaptureAggressiveness)
        std::fill_n(aggressiveness, order_count * aggressiveness_width, Index{0});
    for (Index slot = 0; slot < order_count; ++slot)
        for (const auto field : {first, added, closed, exhausted, last_initial, first_in_window, last_in_window})
            row(slot)[field] = -1;
    std::fill_n(order_side, order_count, std::int8_t{0});
    std::fill_n(initial_legs, count, std::int8_t{0});
    Index pending = -1;

    for (Index pos = 0; pos < count; ++pos) {
        const auto qty = quantity[pos], price = event_price[pos];
        const auto direction = side[pos];
        const auto event_kind = kind[pos];
        const Index trade_slots[] = {bid[pos], ask[pos]};
        Index active = -1;
        if (event_kind == 1) {
            if (trade_slots[0] < 0 || trade_slots[1] < 0 || trade_slots[0] >= order_count
                    || trade_slots[1] >= order_count || trade_slots[0] == trade_slots[1]) return false;
            if (continuous[pos] && direction) active = trade_slots[lane(direction)];
            for (Index leg = 0; leg < 2; ++leg) {
                const auto slot = trade_slots[leg];
                const auto* order = row(slot);
                if (slot == active) {
                    if (order[added] >= 0) return false;
                    continue;
                }
                if (order[added] < 0 || order_side[slot] != (leg == 0 ? 1 : -1)
                        || qty > order[remaining]) return false;
                const auto coordinate = orders[slot].price;
                if (active >= 0) {
                    if (coordinate != book.best[leg] || prices[coordinate] != price || order[remaining] <= 0)
                        return false;
                    auto& head = book.levels[leg][coordinate].head;
                    while (head >= 0 && row(head)[remaining] == 0) head = orders[head].next;
                    if (head != slot) return false;
                } else if (leg == 0 ? prices[coordinate] < price : prices[coordinate] > price) {
                    return false;
                }
            }
        }
        if (pending >= 0 && active != pending && !(event_kind == 0 && owner[pos] == pending)) {
            row(pending)[closed] = seq[pos];
            pending = -1;
        }
        if (event_kind == 0) {
            const auto slot = owner[pos];
            if (slot < 0 || slot >= order_count || !direction) return false;
            auto* order = row(slot);
            const bool known = order[first] >= 0;
            if (order[added] >= 0 || (known && (order_side[slot] != direction
                    || order[closed] >= 0 || order[exhausted] == 0))) return false;
            if (!known) {
                order[first] = pos;
                order_side[slot] = direction;
            }
            order[added] = pos;
            order[observed] += qty;
            order[remaining] = qty;
            order[closed] = seq[pos];
            const auto coordinate = price_slot(price);
            if (coordinate == price_count) return false;
            orders[slot].price = coordinate;
            const auto leg = lane(direction);
            auto& level = book.levels[leg][coordinate];
            if (level.head < 0) level.head = slot;
            else orders[level.tail].next = slot;
            level.tail = slot;
            book.change(leg, coordinate, qty);
            if (leg == 0) book.best[0] = std::max(book.best[0], coordinate);
            else book.best[1] = std::min(book.best[1], coordinate);
            pending = -1;
        } else if (event_kind == 1) {
            if (active >= 0) {
                auto* order = row(active);
                if (order[first] < 0) {
                    order[first] = pos;
                    order_side[active] = direction;
                } else if (order_side[active] != direction || order[closed] >= 0) {
                    return false;
                }
                if constexpr (CaptureAggressiveness) {
                    auto* atoms = aggressiveness + active * aggressiveness_width;
                    const auto prior = order[last_initial];
                    if (prior < 0) {
                        const auto depth = book.top_depth(1 - lane(direction));
                        atoms[pre_d1] = depth[0];
                        atoms[pre_d2] = depth[1];
                        atoms[first_price] = price;
                    }
                    // A certified initial episode is uninterrupted and consumes FIFO best quotes.
                    // A price can recur only in consecutive legs.
                    atoms[sweep_levels] += prior < 0 || event_price[prior] != price;
                    ++atoms[trade_legs];
                }
                order[observed] += qty;
                order[initial_quantity] += qty;
                order[last_initial] = pos;
                extend_extreme(order[extreme], price, direction);
                if (ts[pos] >= window_start) {
                    if (order[first_in_window] < 0) order[first_in_window] = pos;
                    extend_extreme(order[window_extreme], price, direction);
                    order[last_in_window] = pos;
                }
                initial_legs[pos] = direction;
                pending = active;
            }
            for (Index leg = 0; leg < 2; ++leg) {
                const auto slot = trade_slots[leg];
                if (slot != active) {
                    row(slot)[remaining] -= qty;
                    book.change(leg, orders[slot].price, -qty);
                }
                orders[slot].traded += qty;
                if (public_excess_cancel) orders[slot].last_trade_seq = std::max(orders[slot].last_trade_seq, seq[pos]);
            }
            if (active >= 0) {
                const auto coordinate = price_slot(price);
                if (coordinate == price_count) return false;
                row(active)[exhausted] = book.levels[1 - lane(direction)][coordinate].depth == 0;
            }
        } else {
            const auto slot = owner[pos];
            if (event_kind != 2 || slot < 0 || slot >= order_count) return false;
            auto* order = row(slot);
            if (order[added] < 0 || qty > order[remaining] || (direction && direction != order_side[slot]))
                return false;
            order[remaining] -= qty;
            book.change(lane(order_side[slot]), orders[slot].price, -qty);
            orders[slot].cancelled += qty;
            if (public_excess_cancel) orders[slot].latest_cancel_ts = std::max(orders[slot].latest_cancel_ts, ts[pos]);
        }
        while (book.best[0] >= 0 && !book.levels[0][book.best[0]].depth) --book.best[0];
        while (book.best[1] < price_count && !book.levels[1][book.best[1]].depth) ++book.best[1];
        if (checkpoints) book.checkpoint(prices, checkpoints + 8 * pos);
    }
    proof = close_initial ? pending : -1;
    if (proof >= 0) row(proof)[closed] = seq[count - 1];
    for (Index slot = 0; slot < order_count; ++slot) {
        const auto& order = orders[slot];
        const auto* facts = row(slot);
        if (facts[observed] != order.traded + order.cancelled + facts[remaining])
            return false;
        if constexpr (CaptureAggressiveness) {
            if (facts[initial_quantity] > 0) {
                auto* atoms = aggressiveness + slot * aggressiveness_width;
                atoms[executed_qty] = facts[initial_quantity];
                atoms[farthest_price] = facts[extreme];
                atoms[episode_closed] = facts[closed] >= 0 && slot != proof;
            }
        }
        if (!public_excess_cancel) continue;
        public_excess_cancel[slot] = 0;
        if (facts[added] < 0 || order.latest_cancel_ts == missing_integer
                || order.cancelled != facts[observed] - facts[initial_quantity]
                || (facts[closed] >= 0 && order.last_trade_seq > facts[closed])) continue;
        const auto last_initial_ts = ts[facts[last_in_window] >= 0 ? facts[last_in_window] : facts[first]];
        if (order.latest_cancel_ts >= last_initial_ts) {
            const auto delay = static_cast<std::uint64_t>(order.latest_cancel_ts) - static_cast<std::uint64_t>(last_initial_ts);
            public_excess_cancel[slot] = delay <= 100'000'000;
        }
    }
    return true;
}
} // namespace

LEDGER_API const char* sse_order_ledger_source() { return LEDGER_HASH(SSE_ORDER_LEDGER_HASH); }

LEDGER_API int sse_fifo_prestate(Index events, Index orders, Index rows,
        const std::int8_t* kind, const std::int8_t* side, const Index* const* columns,
        const std::int8_t* leg, Index* output) noexcept {
    try {
        if (events <= 0 || orders <= 0 || rows < 0) return 1;
        return fifo_prestate(events, orders, rows, kind, side, columns, leg, output) ? 0 : 1;
    } catch (const std::exception&) {
        return 2;
    }
}

LEDGER_API int sse_order_ledger_v3(Index count, Index orders, Index prices,
        const std::int8_t* kind, const std::int8_t* side, const std::uint8_t* continuous,
        const Index* const* columns, const Index* price_axis, Index window_start, int close_initial,
        Index* data, std::int8_t* order_side, std::int8_t* initial_legs, Index* proof,
        Index* checkpoints, std::int8_t* public_excess_cancel) noexcept {
    try {
        if (count <= 0 || orders <= 0 || prices <= 0) return 1;
        return scan(count, orders, prices, kind, side, continuous, columns, price_axis,
                    window_start, close_initial != 0, data, order_side, initial_legs, *proof,
                    checkpoints, public_excess_cancel) ? 0 : 1;
    } catch (const std::exception&) {
        return 2;
    }
}

LEDGER_API int sse_order_ledger_aggressiveness_v1(Index count, Index orders, Index prices,
        const std::int8_t* kind, const std::int8_t* side, const std::uint8_t* continuous,
        const Index* const* columns, const Index* price_axis, Index window_start, int close_initial,
        Index* data, std::int8_t* order_side, std::int8_t* initial_legs, Index* proof,
        Index* checkpoints, std::int8_t* public_excess_cancel, Index* aggressiveness) noexcept {
    try {
        if (count <= 0 || orders <= 0 || prices <= 0 || !aggressiveness) return 1;
        return scan<true>(count, orders, prices, kind, side, continuous, columns, price_axis,
                    window_start, close_initial != 0, data, order_side, initial_legs, *proof,
                    checkpoints, public_excess_cancel, aggressiveness) ? 0 : 1;
    } catch (const std::exception&) {
        return 2;
    }
}

namespace {
Index public_depth_rows(Index count, Index orders, const Index* ts,
        const Index* data, const std::int8_t* sides, const Index* checkpoints,
        const std::int8_t* excess_cancel, Index start, Index end, Index* output,
        bool use_public_quantity, Index* pure_t_counts) noexcept {
    constexpr Index columns = 17;
    constexpr Index one_second = 1'000'000'000;
    Index written = 0, lag_end = 0;
    const Index empty_book[8] = {};
    if (pure_t_counts) std::fill_n(pure_t_counts, 2, Index{0});
    for (Index slot = 0; slot < orders; ++slot) {
        const auto* order = data + slot * fields;
        const auto first_pos = order[first], add_pos = order[added];
        const auto execution_pos = order[first_in_window];
        const auto sign = sides[slot];
        if (first_pos < 0 || first_pos >= count || add_pos >= count || execution_pos >= count
                || (sign != 1 && sign != -1)) return -1;
        const auto origin = ts[first_pos];
        if (origin < start || origin >= end) continue;
        const bool has_add = add_pos >= 0;
        const auto initial = order[initial_quantity];
        const bool origin_known = !has_add || ts[add_pos] == origin;
        const bool pure_t = !has_add && initial > 0;
        const bool quantity_known = has_add || (pure_t && (use_public_quantity || order[exhausted] == 0));
        if (pure_t_counts && pure_t) {
            ++pure_t_counts[0];
            pure_t_counts[1] += order[exhausted] == 1;
        }
        const Index opposite = sign == 1 ? 4 : 0;
        const auto* book = first_pos ? checkpoints + 8 * (first_pos - 1) : empty_book;
        const auto p1 = book[opposite], d1 = book[opposite + 1];
        const auto p2 = book[opposite + 2], d2 = book[opposite + 3];
        // 逻辑订单按首个源消息排列，同时间戳严格排除在一秒滞后截点之外。
        while (lag_end < first_pos && ts[lag_end] < origin - one_second) ++lag_end;
        const auto* previous = lag_end ? checkpoints + 8 * (lag_end - 1) : empty_book;
        const bool lag_known = lag_end && origin_known
            && !(previous[0] > 0 && previous[4] > 0 && previous[0] >= previous[4]);
        const bool two_levels = d1 > 0 && d2 > 0 && initial >= d1 && initial - d1 == d2;
        const bool exact_execution = initial == d1 && initial > 0 && execution_pos >= 0
            && static_cast<double>(order[window_extreme]) == static_cast<double>(p1);
        const Index values[columns] = {sign, order[observed], d1, d2, p1, p2, initial > 0,
            two_levels && !has_add && order[closed] >= 0, has_add && initial == d1 && d1 > 0,
            exact_execution, has_add && initial == d1 ? excess_cancel[slot] : 0,
            execution_pos >= 0 ? ts[execution_pos] : origin,
            previous[opposite + 1], previous[opposite], lag_known, quantity_known, origin_known};
        std::copy_n(values, columns, output + columns * written++);
    }
    return written;
}
} // namespace

LEDGER_API Index sse_public_depth_rows(Index count, Index orders, const Index* ts,
        const Index* data, const std::int8_t* sides, const Index* checkpoints,
        const std::int8_t* excess_cancel, Index start, Index end, Index* output) noexcept {
    return public_depth_rows(count, orders, ts, data, sides, checkpoints, excess_cancel,
                             start, end, output, false, nullptr);
}

LEDGER_API Index sse_public_depth_rows_v2(Index count, Index orders, const Index* ts,
        const Index* data, const std::int8_t* sides, const Index* checkpoints,
        const std::int8_t* excess_cancel, Index start, Index end, Index* output,
        int mode, Index* pure_t_counts) noexcept {
    if (mode != 0 && mode != 1) return -1;
    return public_depth_rows(count, orders, ts, data, sides, checkpoints, excess_cancel,
                             start, end, output, mode == 1, pure_t_counts);
}
