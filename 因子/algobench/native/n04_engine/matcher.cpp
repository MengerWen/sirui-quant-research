#include "matcher.hpp"

namespace n04::v2 {
namespace {
std::size_t own_side(Row side) { return side == 1 ? 0 : 1; }

bool allowed(const OrderIntent& intent, double price) {
    return positive(price) && price >= intent.min_price && price <= intent.max_price;
}

Row released(const LedgerOrder& order, Row clock, Row slice) {
    const auto& intent = order.intent;
    return std::max<Row>(0, released_shares(order.admitted, clock + slice - intent.arrival,
                                           intent.end - intent.arrival) - order.filled);
}

void refresh_side(std::array<Touch, 10>& depth, const std::array<Quote, 10>& quotes, std::size_t levels,
                  bool continuous, double level_depth_fraction) {
    const auto previous = depth;
    for (std::size_t i = 0; i < levels; ++i) {
        if (continuous && quotes[i].price != previous[i].quote.price && positive(quotes[i].price)) {
            // Shares consumed at a price stay consumed when that price changes rank.
            const auto found = std::find_if(previous.begin(), previous.end(), [&](const Touch& old) {
                return old.quote.price == quotes[i].price;
            });
            depth[i] = found != previous.end() ? *found : Touch{};
        }
        refresh(depth[i], quotes[i], continuous, level_depth_fraction);
    }
    std::fill(depth.begin() + static_cast<std::ptrdiff_t>(levels), depth.end(), Touch{});
}
}  // namespace

Matcher::Matcher(const MarketDay& market, AccountBook& account)
    : market_(market), account_(account), config_(account.config().execution), stocks_(market.stocks_.size()) {}

void Matcher::schedule(std::size_t stock, std::size_t index) {
    const auto& quotes = market_.stocks_[stock];
    if (index == quotes.size()) return;
    ticks_.emplace(quotes[index].quote.clock, stock, index);
    stocks_[stock].scheduled = true;
}

std::size_t Matcher::submit(const OrderIntent& intent) {
    require(intent.decision == frontier_ && intent.arrival >= frontier_ && intent.end > intent.arrival &&
            intent.end <= day_ns && intent.stock < stocks_.size(), "Invalid order schedule");
    const auto id = account_.submit(intent, config_.buy_lot);
    if (account_.order(id).remaining == 0) {
        account_.release(id, frontier_);
        return id;
    }
    auto& state = stocks_[intent.stock];
    state.live.push_back(id);
    expiries_.emplace(intent.end, id);
    if (!state.scheduled) {
        const auto& quotes = market_.stocks_[intent.stock];
        const auto first = std::lower_bound(quotes.begin(), quotes.end(), frontier_,
            [](const MarketTick& tick, Row clock) { return tick.quote.clock < clock; });
        schedule(intent.stock, static_cast<std::size_t>(first - quotes.begin()));
    }
    return id;
}

void Matcher::advance(Row until) {
    require(until >= frontier_ && until <= day_ns, "Matcher timeline cannot move backwards or outside the day");
    while (true) {
        const Row tick_clock = ticks_.empty() ? day_ns : std::get<0>(ticks_.top());
        if (!expiries_.empty() && expiries_.top().first <= std::min(tick_clock, until)) {
            const auto [end, id] = expiries_.top();
            expiries_.pop();
            if (!account_.order(id).closed) account_.release(id, end);
        } else if (tick_clock < until) {
            const auto [clock, stock, index] = ticks_.top();
            (void)clock;
            ticks_.pop();
            on_tick(stock, index);
        } else {
            break;
        }
    }
    frontier_ = until;
}

void Matcher::refresh_depth(StockOrders& state, const std::vector<MarketTick>& ticks, std::size_t index) const {
    auto previous = state.previous;
    for (std::size_t i = previous ? *previous + 1 : index; i <= index; ++i) {
        const auto& view = ticks[i].quote;
        const bool continuous = previous && view.clock - ticks[*previous].quote.clock <= max_gap;
        refresh_side(state.depth[0], view.book.bids, view.book.levels, continuous, config_.level_depth_fraction);
        refresh_side(state.depth[1], view.book.asks, view.book.levels, continuous, config_.level_depth_fraction);
        previous = i;
    }
}

void Matcher::on_tick(std::size_t stock, std::size_t index) {
    auto& state = stocks_[stock];
    state.scheduled = false;
    auto closed = [this](std::size_t id) { return account_.order(id).closed; };
    std::erase_if(state.live, closed);
    if (state.live.empty()) {
        state.queue = {};
        state.posted = {};
        return;
    }

    const auto& ticks = market_.stocks_[stock];
    const auto& tick = ticks[index];
    const auto clock = tick.quote.clock;
    const auto& book = tick.quote.book;
    const auto scenario = account_.scenario();
    const bool aggressive = scenario == Scenario::pessimistic_sweep;
    const bool passive = scenario == Scenario::optimistic_queue;
    if (aggressive) refresh_depth(state, ticks, index);
    if (passive) {
        const bool gap = !state.previous || clock - ticks[*state.previous].quote.clock > max_gap;
        for (std::size_t side = 0; side < state.queue.size(); ++side) {
            if (gap || std::all_of(state.posted[side].begin(), state.posted[side].end(), closed))
                state.queue[side] = {};
            state.posted[side].clear();
        }
    }
    state.previous = index;

    const Row cap = shares_floor(static_cast<double>(tick.tape.volume) * config_.participation);
    Row tape_left = cap;
    const bool spread = positive(book.bids[0].price) && positive(book.asks[0].price) &&
        book.bids[0].price < book.asks[0].price;
    std::array<QueueFlow, 2> flow{{{-1, 0}, {-1, 0}}};
    std::array<Row, 2> queue_ahead{};

    for (const auto id : state.live) {
        const auto& order = account_.order(id);
        const auto& intent = order.intent;
        if (clock < intent.arrival) continue;
        const auto own = own_side(intent.side);
        const auto& opposite = own == 0 ? book.asks : book.bids;
        Row ready = aggressive || passive ? released(order, clock, config_.slice_ns) : order.remaining;
        auto fill = [&](double price, Row bound, FillEvidence evidence) {
            evidence.tape_before = tape_left;
            evidence.released = ready;
            const auto filled = account_.fill(id, clock, price, std::min({ready, bound, tape_left}), evidence);
            tape_left -= filled;
            ready -= filled;
            return filled;
        };
        FillEvidence base{tick.tape.left, tick.tape.volume, cap, tape_left};
        base.tape_vwap = positive(tick.tape.vwap) ? tick.tape.vwap : 0.;
        base.best_bid = positive(book.bids[0].price) ? book.bids[0].price : 0.;
        base.best_ask = positive(book.asks[0].price) ? book.asks[0].price : 0.;

        if (aggressive && tick.tape.left >= intent.arrival) {
            auto& depth = state.depth[1 - own];
            for (std::size_t i = 0; i < book.levels && ready > 0 && tape_left > 0; ++i) {
                auto& level = depth[i];
                if (!allowed(intent, level.quote.price)) continue;
                auto evidence = base;
                evidence.level = static_cast<Row>(i + 1);
                evidence.depth_before = level.remaining;
                evidence.displayed = level.quote.displayed;
                evidence.level_price = level.quote.price;
                level.remaining -= fill(level.quote.price, level.remaining, evidence);
            }
        } else if (passive && ready > 0) {
            const auto level = std::min(config_.queue_level, book.levels) - 1;
            const auto& quote = (own == 0 ? book.bids : book.asks)[level];
            if (spread && allowed(intent, quote.price)) {
                auto& queue = state.queue[own];
                if (flow[own].eligible < 0) {
                    queue_ahead[own] = queue.price == quote.price ? queue.ahead : quote.displayed;
                    flow[own] = queue_flow(queue, quote, clock, tick.tape, spread, intent.side);
                }
                if (tick.tape.left >= intent.arrival && flow[own].eligible > 0) {
                    ready = std::min(ready, released(order, tick.tape.left, config_.slice_ns));
                    auto evidence = base;
                    evidence.level = static_cast<Row>(level + 1);
                    evidence.displayed = quote.displayed;
                    evidence.level_price = quote.price;
                    evidence.queue_ahead = queue_ahead[own];
                    evidence.queue_cleared = flow[own].cleared;
                    evidence.queue_ready_ns = queue.ready;
                    evidence.queue_volume_before = flow[own].eligible;
                    flow[own].eligible -= fill(quote.price, flow[own].eligible, evidence);
                }
                if (order.remaining > 0) state.posted[own].push_back(id);
            }
        } else if (!aggressive && !passive && tick.tape.left >= intent.arrival &&
                   positive(opposite[0].price) && allowed(intent, tick.tape.vwap)) {
            fill(tick.tape.vwap, order.remaining, base);
        }
        if (order.remaining == 0) account_.release(id, clock);
    }
    std::erase_if(state.live, closed);
    if (!state.live.empty()) schedule(stock, index + 1);
}
}  // namespace n04::v2
