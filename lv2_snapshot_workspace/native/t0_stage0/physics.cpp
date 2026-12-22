#include "physics.hpp"
#include <deque>
#include <unordered_map>

namespace t0 {
namespace {
using Wide = __int128_t;
constexpr Wide unit = Wide(scale) * scale;

enum class State { present, empty, unknown };
State examine(const Ladder& levels, bool buy) {
    I last = 0;
    bool ended = false;
    for (auto [p,q] : levels) {
        if (p == missing || q == missing) {
            // Padded null levels after a positive quote do not prove zero depth.
            if (p == missing && q == missing && ended) continue;
            return State::unknown;
        }
        if (!p && !q) { ended = true; continue; }
        if (ended || p <= 0 || q <= 0 || (last && (buy ? p <= last : p >= last)))
            return State::unknown;
        last = p;
    }
    return last ? State::present : State::empty;
}

void sweep(const Ladder& levels, bool buy, I bid, I ask, Sweep& out) {
    // Work in exact cash until the fractional last fill. Use a common support
    // (all five tickets fill) for monotonicity across aggregated means.
    Wide cash = 0;
    I quantity = 0;
    std::size_t i = 0;
    std::array<U,5> costs{};
    for (const auto& [price,qty] : levels) {
        if (price <= 0 || qty <= 0) break;
        const Wide next = cash + Wide(price)*qty;
        while (i < tickets.size() && Wide(tickets[i])*unit <= next) {
            if (bid > 0 && ask > 0) {
                const long double shares = quantity + static_cast<long double>(Wide(tickets[i])*unit-cash)/price;
                const long double vwap = tickets[i]*static_cast<long double>(unit)/shares;
                const long double diff = (2*vwap/(static_cast<long double>(ask)+bid)-1)*(buy ? 1 : -1);
                require(diff >= -1e-14L && diff < 1e6L, "invalid sweep cost");
                const U value = std::llround(std::max(0.L,diff)*10000*scale);
                require(!i || value >= costs[i-1], "nonmonotone individual sweep");
                costs[i] = value;
                out.cost[i] += value;
                ++out.count[i];
            }
            ++i;
        }
        if (i == tickets.size()) break;
        require(qty <= INT64_MAX-quantity, "depth overflow");
        quantity += qty;
        cash = next;
    }
    for (std::size_t j=i; j<tickets.size(); ++j) ++out.insufficient[j];
    if (i == tickets.size() && bid > 0 && ask > 0)
        for (auto j=0u; j<i; ++j) out.matched_cost[j] += costs[j];
}

void book(const Stock& stock, const Snapshot& s, Book& b) {
    ++b.sampled;
    const auto& levels = s.levels;
    std::array state{examine(levels[0],true), examine(levels[1],false)};
    for (int d=0; d<2; ++d)
        if (state[d] == State::empty && s.total_qty[d] > 0) state[d] = State::unknown;
    const I ask = levels[0][0].price, bid = levels[1][0].price;
    bool two = state[0] == State::present && state[1] == State::present;
    if (two && bid > ask) { ++b.crossed; return; }
    if (state[0] == State::empty && state[1] == State::empty) {
        ++b.sides[0].unknown;
        ++b.sides[1].unknown;
        return;
    }
    if (two) {
        ++b.valid;
        b.half_spread += std::llround(10000.L*scale*(ask-bid)/(static_cast<long double>(ask)+bid));
    }
    for (int d=0; d<2; ++d) {
        auto& out = b.sides[d];
        if (state[d] == State::unknown) { ++out.unknown; continue; }
        ++out.known;
        if (state[d] == State::empty) {
            ++out.empty;
            const I limit = d ? stock.down : stock.up;
            if (limit > 0 && state[1-d] == State::present && levels[1-d][0].price == limit)
                ++out.locked;
        }
        sweep(levels[d], !d, two ? bid : 0, two ? ask : 0, out);
    }
}

template<class Row, class Select>
void pulses(const std::vector<Row>& rows, Select select) {
    std::vector<std::pair<I,I>> times;
    times.reserve(rows.size());
    for (const auto& row : rows)
        if (row.r >= 0 && row.r < 86400*sec) times.emplace_back(row.r, row.e);
    if (!std::is_sorted(times.begin(),times.end())) std::sort(times.begin(),times.end());
    I last = missing;
    for (auto [r,e] : times) {
        select(e).pulse(last, r);
        last = r;
    }
}

struct Order {
    I first{}, price{}, left{};
    U amount{};
    int side{};
    bool resting{};
    I end = missing;
};

// Retain only the previous 1.5 seconds of same-side cancellations.
struct Window {
    std::deque<I> times;
    std::size_t one = 0;
    void submit(I t, Flow& f) {
        while (!times.empty() && times.front() <= t - 1500*ms) {
            times.pop_front();
            if (one) --one;
        }
        while (one < times.size() && times[one] <= t-sec) ++one;
        const auto right = std::lower_bound(times.begin(),times.end(),t) - times.begin();
        const auto n = static_cast<std::size_t>(right);
        f.pairs_1s += n - one;
        f.pairs_1500ms += n;
        f.with_prior_1s += n > one;
        f.with_prior_1500ms += n > 0;
    }
};

U amount(I p, I q) {
    require(p > 0 && q > 0 && Wide(p)*q <= UINT64_MAX, "invalid SSE amount");
    return U(p)*U(q);
}

void reduce(Order& order, const Event& event, int side) {
    require(order.resting && order.side == side && event.qty > 0 && order.left >= event.qty,
            "unknown or overdrawn SSE passive leg");
    order.left -= event.qty;
    if (!order.left) order.end = event.e;
}

void channel(std::span<const Event> rows, Series<EventStats>& out,
             std::vector<std::pair<I,I>>& pulses) {
    std::unordered_map<I,Order> orders;
    orders.reserve(rows.size()/2);
    I pending = 0;
    const Event* prior = nullptr;
    std::array<Window,2> windows{};
    constexpr std::array<I,5> ages{100*ms,sec,1500*ms,3110*ms,10*sec};
    for (const auto& x : rows) {
        auto& stats = out[bin(x.e)];
        if (prior && prior->seq == x.seq) {
            require(*prior == x, "conflicting SSE sequence");
            ++stats.duplicate;
            continue;
        }
        const auto table = static_cast<unsigned>(x.kind);
        stats.clocks[table].sample(x.e,x.r);
        if (x.r >= 0 && x.r < 86400*sec) pulses.emplace_back(x.r, x.e*3 + table);
        if (prior) {
            const auto dt = x.e-prior->e;
            if (dt < 0) {
                ++stats.reverse_time;
                windows = {};
            } else if (phase(x.e) != phase(prior->e)) {
                ++stats.isolated_gap;
                windows = {};
            } else {
                ++stats.gaps[dt == 0 ? 0 : dt <= 10*ms ? 1 : dt <= 100*ms ? 2 : dt <= sec ? 3 : 4];
            }
        }
        prior = &x;
        require(x.id > 0 && x.qty > 0, "invalid SSE identity or quantity");
        const bool continuous = (x.e >= 570*minute && x.e <= 690*minute)
                             || (x.e >= 780*minute && x.e < 897*minute);
        const bool directed = x.kind == Kind::trade && continuous && x.side < 2;
        const I active = directed ? (x.side == 0 ? x.id : x.ask) : 0;
        bool cage_released = false;
        if (directed) {
            if (auto it = orders.find(active); it != orders.end() && it->second.resting) {
                require(it->second.side == x.side, "SSE price-cage side conflict");
                cage_released = true;
                auto& f = stats.sides[x.side];
                ++f.active_trades;
                f.active_money += amount(x.price,x.qty);
            }
        }
        if (!cage_released && (x.kind == Kind::order || directed)) {
            require(x.side == 0 || x.side == 1, "missing submission side");
            const I id = directed ? active : x.id;
            auto [it,fresh] = orders.try_emplace(id,Order{x.e,0,0,0,x.side,false});
            auto& order = it->second;
            auto& f = stats.sides[x.side];
            require(fresh || (id == pending && !order.resting && order.side == x.side),
                    "discontinuous SSE initial execution");
            if (fresh) {
                ++f.submissions;
                windows[x.side].submit(x.e,f);
            }
            const auto money = amount(x.price,x.qty);
            require(money <= UINT64_MAX-order.amount, "order amount overflow");
            order.amount += money;
            if (directed) {
                ++f.active_trades;
                f.active_money += money;
                order.end = x.e;
            } else {
                order.price = x.price;
                order.left = x.qty;
                order.resting = true;
                order.end = missing;
                f.residual_money += money;
            }
        }
        pending = cage_released ? 0 : active;
        if (x.kind == Kind::trade) {
            require(x.ask > 0 && x.ask != x.id, "invalid SSE trade references");
            if (!directed) {
                ++stats.neutral_trades;
                stats.neutral_money += amount(x.price,x.qty);
            }
            if (cage_released || x.id != active) reduce(orders.at(x.id),x,0);
            if (cage_released || x.ask != active) reduce(orders.at(x.ask),x,1);
        } else if (x.kind == Kind::cancel) {
            auto& order = orders.at(x.id);
            require((x.side == 2 || x.side == order.side) && x.e >= order.first, "SSE cancel conflict");
            reduce(order,x,order.side);
            auto& f = stats.sides[order.side];
            ++f.cancels;
            f.cancel_money += amount(order.price,x.qty);
            ++f.ages[std::upper_bound(ages.begin(),ages.end(),x.e-order.first)-ages.begin()];
            windows[order.side].times.push_back(x.e);
        }
    }
    // A full immediate fill has no native A. Observed consideration is execution
    // cash plus the initial residual at its displayed price, never an inferred limit.
    constexpr std::array<U,3> bands{50000ULL*scale,200000ULL*scale,500000ULL*scale};
    for (const auto& [_,order] : orders) {
        const auto bucket = std::upper_bound(bands.begin(),bands.end(),order.amount)-bands.begin();
        auto& f = out[bin(order.first)].sides[order.side];
        f.observed_money += order.amount;
        ++f.opened[bucket];
        if (order.end != missing) {
            require(order.end >= order.first && !order.left, "invalid SSE end time");
            ++out[bin(order.end)].sides[order.side].ended[bucket];
        }
    }
}
} // namespace

Series<SnapshotStats> snapshots(const Stock& stock, std::vector<Snapshot>& rows) {
    Series<SnapshotStats> out{};
    std::sort(rows.begin(),rows.end(),[](const auto& a,const auto& b) {
        return std::tie(a.e,a.r) < std::tie(b.e,b.r);
    });
    std::array<I,2> last{missing,missing};
    I previous_turnover = missing, previous_volume = missing;
    for (std::size_t i=0; i<rows.size();) {
        const auto& s = rows[i];
        const auto k = bin(s.e);
        auto& stats = out[k];
        bool conflict = false;
        do {
            const auto& row = rows[i++];
            stats.clock.sample(row.e,row.r);
            stats.unofficial += !row.official;
            conflict |= row.levels != s.levels || row.cancel != s.cancel || row.total_qty != s.total_qty
                     || row.turnover != s.turnover || row.volume != s.volume;
        } while (i < rows.size() && rows[i].e == s.e);
        stats.conflicts += conflict;
        if (!conflict && previous_volume >= 0 && s.volume >= 0)
            stats.volume_reset += s.volume < previous_volume;
        if (!conflict && previous_turnover >= 0 && s.turnover >= previous_turnover) {
            stats.turnover_delta += s.turnover - previous_turnover;
            ++stats.turnover_comparisons;
        }
        previous_turnover = conflict ? missing : s.turnover;
        previous_volume = conflict ? missing : s.volume;
        for (int d=0; d<2; ++d) {
            const auto value = conflict ? missing : s.cancel[d];
            if (value == missing) ++stats.absent[d];
            else if (last[d] != missing) {
                if (value >= last[d]) {
                    stats.delta[d] += value-last[d];
                    ++stats.compared[d];
                } else ++stats.reset[d];
            }
            last[d] = value;
        }
        // Last E-clock observation inside the interval only. No stale carry between intervals.
        if (i == rows.size() || bin(rows[i].e) != k) {
            if (conflict) ++stats.book.ambiguous;
            else book(stock,s,stats.book);
        }
    }
    pulses(rows,[&](I e)->Clock& { return out[bin(e)].clock; });
    return out;
}

Series<SnapshotStats> snapshots_split(const Stock& stock, std::vector<SnapshotClock>& clock_rows,
                                      std::vector<SnapshotBook>& book_rows) {
    Series<SnapshotStats> out{};
    std::sort(clock_rows.begin(),clock_rows.end(),[](const auto& a,const auto& b) {
        return std::tie(a.e,a.r) < std::tie(b.e,b.r);
    });
    std::array<I,2> last{missing,missing};
    I previous_turnover = missing, previous_volume = missing;
    for (std::size_t i=0; i<clock_rows.size();) {
        const auto& s = clock_rows[i];
        const auto k = bin(s.e);
        auto& stats = out[k];
        bool conflict = false;
        do {
            const auto& row = clock_rows[i++];
            stats.clock.sample(row.e,row.r);
            stats.unofficial += !row.official;
            conflict |= row.cancel != s.cancel || row.turnover != s.turnover || row.volume != s.volume;
        } while (i < clock_rows.size() && clock_rows[i].e == s.e);
        stats.conflicts += conflict;
        if (!conflict && previous_volume >= 0 && s.volume >= 0)
            stats.volume_reset += s.volume < previous_volume;
        if (!conflict && previous_turnover >= 0 && s.turnover >= previous_turnover) {
            stats.turnover_delta += s.turnover - previous_turnover;
            ++stats.turnover_comparisons;
        }
        previous_turnover = conflict ? missing : s.turnover;
        previous_volume = conflict ? missing : s.volume;
        for (int d=0; d<2; ++d) {
            const auto value = conflict ? missing : s.cancel[d];
            if (value == missing) ++stats.absent[d];
            else if (last[d] != missing) {
                if (value >= last[d]) {
                    stats.delta[d] += value-last[d];
                    ++stats.compared[d];
                } else ++stats.reset[d];
            }
            last[d] = value;
        }
    }
    pulses(clock_rows,[&](I e)->Clock& { return out[bin(e)].clock; });

    std::sort(book_rows.begin(),book_rows.end(),[](const auto& a,const auto& b) {
        return a.e < b.e;
    });
    for (std::size_t i=0; i<book_rows.size();) {
        const auto k = bin(book_rows[i].e);
        std::size_t j = i;
        while (j < book_rows.size() && bin(book_rows[j].e) == k) ++j;
        const auto& target = book_rows[j-1];
        bool book_conflict = false;
        for (std::size_t m = j-1; m > i && book_rows[m-1].e == target.e; --m) {
            book_conflict |= book_rows[m-1].levels != target.levels || book_rows[m-1].total_qty != target.total_qty;
        }
        if (book_conflict) ++out[k].book.ambiguous;
        else {
            Snapshot proxy{};
            proxy.e = target.e;
            proxy.total_qty = target.total_qty;
            proxy.levels = target.levels;
            book(stock, proxy, out[k].book);
        }
        i = j;
    }
    return out;
}

Series<EventStats> events(std::vector<Event>& rows) {
    Series<EventStats> out{};
    auto less = [](auto& a,auto& b) { return std::tie(a.channel,a.seq) < std::tie(b.channel,b.seq); };
    if (!std::is_sorted(rows.begin(),rows.end(),less)) std::sort(rows.begin(),rows.end(),less);
    std::vector<std::pair<I,I>> arrivals;
    arrivals.reserve(rows.size());
    for (std::size_t i=0; i<rows.size();) {
        std::size_t j=i+1;
        while (j<rows.size() && rows[j].channel == rows[i].channel) ++j;
        channel(std::span(rows).subspan(i,j-i),out,arrivals);
        i=j;
    }
    if (!std::is_sorted(arrivals.begin(),arrivals.end())) std::sort(arrivals.begin(),arrivals.end());
    I last = missing;
    for (auto [r,key] : arrivals) {
        out[bin(key/3)].clocks[key%3].pulse(last,r);
        last=r;
    }
    std::array<std::array<U,4>,2> live{};
    for (auto& stats : out) for (int d=0; d<2; ++d) {
        auto& f = stats.sides[d];
        for (int k=0; k<4; ++k) {
            live[d][k] += f.opened[k];
            require(live[d][k] >= f.ended[k], "negative survival");
            live[d][k] -= f.ended[k];
            f.live[k] = live[d][k];
        }
    }
    return out;
}
} // namespace t0
