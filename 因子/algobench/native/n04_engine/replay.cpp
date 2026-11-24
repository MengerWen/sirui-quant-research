#include "replay.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <numeric>
#include <queue>
#include <set>
#include <sstream>

namespace n04 {
namespace {
constexpr Row minute = 60 * second;
constexpr Row opening = (9 * 60 + 30) * minute;
constexpr Row slice = 3 * second;
constexpr Row max_gap = 9 * second;
constexpr double tolerance = 1e-6;
struct Window { Row start, end; };
constexpr Window entry{opening + 5 * minute, opening + 6 * minute};
constexpr Window morning{11 * 60 * minute, (11 * 60 + 30) * minute};
constexpr Window close{(14 * 60 + 27) * minute, (14 * 60 + 57) * minute};

constexpr Text events_schema = R"(
    s:account s:date s:code i:sequence i:clock_ns s:event i:order_id s:price_evidence s:round
    i:candidates f:round_budget f:cash_after f:reserved_after f:fee_held_after f:available_after
    f:old_after f:locked_after f:sell_held_after f:cash_delta f:reserve_delta f:fee_hold_delta
    f:sell_hold_delta f:delta_old f:delta_locked f:factor_ratio f:order_cash_after f:order_fee_hold_after
    i:order_remaining_after i:planned_shares i:admitted_shares f:planned_budget i:cancelled_shares
    i:shares f:price f:amount f:fee i:bucket_volume i:tape_limit i:volume_left_before i:depth_left_before
    i:displayed i:released_available i:cash_shares_before i:old_reserved_before)";
constexpr Text orders_schema = R"(
    s:account s:date s:code i:order_id s:reason i:start_ns i:end_ns i:side f:score f:reference
    i:planned f:planned_yuan f:budget i:admitted i:shares f:amount f:fee i:unfilled
    i:cash_shortfall i:cash_clip_max i:old_shortfall i:admitted_unfilled s:unfilled_reason
    i:observed i:counterparty i:market_cap_seen)";
constexpr Text positions_schema = R"(
    s:account s:date s:code b:member f:old f:locked f:close
    f:plan_buy_shares f:plan_buy_yuan f:buy_shares f:buy_yuan
    f:plan_sell_shares f:plan_sell_yuan f:sell_shares f:sell_yuan
    i:round_trip_shares f:round_trip_yuan f:buy_plan_gap_yuan f:active_carry f:passive_carry
    f:active_carry_yuan f:passive_carry_yuan)";
constexpr Text daily_schema = R"(
    s:account s:date s:stage f:cash_pct i:strategy_fills i:strategy_orders f:open_nav f:cash
    f:holding_value f:nav f:fee_to_date f:active_carry_shares f:passive_carry_shares
    f:sellable_shares f:locked_shares i:round_trip_shares f:round_trip_yuan)";
constexpr Text costs_schema = R"(
    s:account s:date s:code i:sequence i:order_id f:execution_fee f:stamp_duty f:slippage)";

struct Output {
    explicit Output(const fs::path& root)
        : events(root / "events.parquet", events_schema), orders(root / "orders.parquet", orders_schema),
          positions(root / "positions.parquet", positions_schema), daily(root / "daily.parquet", daily_schema),
          costs(root / "costs.parquet", costs_schema) {}
    TableWriter events, orders, positions, daily, costs;
    void flush_day() { events.flush(); orders.flush(); positions.flush(); costs.flush(); }
    void close_files() { events.close(); orders.close(); positions.close(); daily.close(); costs.close(); }
};

Cell optional_number(double value) { return std::isnan(value) ? Cell{} : Cell{value}; }
Cell optional_text(Text value) { return value.empty() ? Cell{} : Cell{value}; }
bool positive(double value) { return std::isfinite(value) && value > 0.; }

Row shares_floor(double quantity) {
    require(std::isfinite(quantity) && quantity >= -tolerance &&
            quantity < static_cast<double>(std::numeric_limits<Row>::max()), "Invalid share quantity");
    return static_cast<Row>(std::floor(std::max(0., quantity)));
}

Row released_shares(Row shares, Row elapsed, Row duration) {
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

struct Price {
    double factor, open, close, weight, reference, prior;
    bool executable, member, retired;
};
using Candidate = std::pair<std::size_t, double>;
struct Day {
    std::string date;
    std::vector<Price> prices;
    std::vector<Candidate> morning_candidates, close_candidates;
    bool rebalance = false;
};
struct Inputs {
    std::vector<std::string> codes;
    std::vector<Day> days;
};

Inputs read_days(const Rows& rows) {
    require(rows.size > 0, "No price days");
    Inputs result;
    const auto first = rows.text("date", 0);
    for (Row row = 0; row < rows.size && rows.text("date", row) == first; ++row)
        result.codes.emplace_back(rows.text("code", row));
    require(std::adjacent_find(result.codes.begin(), result.codes.end(), std::greater_equal<>()) == result.codes.end(),
            "Price-day codes must be unique and sorted");
    const auto count = static_cast<Row>(result.codes.size());
    require(rows.size % count == 0, "Incomplete price-day grid");
    for (Row offset = 0; offset < rows.size; offset += count) {
        Day day;
        day.date = rows.text("date", offset);
        require(day.date.size() == 10 && day.date[4] == '-' && day.date[7] == '-' &&
                (result.days.empty() || result.days.back().date < day.date), "Price dates must be unique and sorted");
        day.rebalance = rows.present("weight", offset);
        for (Row i = 0; i < count; ++i) {
            const auto row = offset + i;
            require(rows.text("date", row) == day.date && rows.text("code", row) == result.codes[i],
                    "Inconsistent price-day grid");
            require(rows.present("weight", row) == day.rebalance, "Incomplete rebalance weights");
            const Price price{rows.number("factor", row), rows.number("open", row), rows.number("close", row),
                              rows.number("weight", row), rows.number("reference", row), rows.number("prev_close", row),
                              rows.flag("executable", row), rows.flag("member", row), rows.flag("retired", row)};
            require(positive(price.factor) && (!day.rebalance || (std::isfinite(price.weight) && price.weight >= 0.)),
                    "Invalid factor or rebalance weight");
            day.prices.push_back(price);
            for (auto [field, target] : {std::pair{"morning_score", &day.morning_candidates},
                                        std::pair{"close_score", &day.close_candidates}}) {
                if (!rows.present(field, row)) continue;
                const auto score = rows.number(field, row);
                require(std::isfinite(score), "Non-finite selected score");
                target->emplace_back(static_cast<std::size_t>(i), score);
            }
        }
        result.days.push_back(std::move(day));
    }
    require(result.days.front().rebalance, "First day must initialize the base target");
    return result;
}

struct Quote { double price = nan; Row displayed = 0; };
struct Touch { Quote quote; Row remaining = 0; };

void refresh(Touch& touch, const Quote& quote, bool continuous) {
    if (continuous && touch.quote.price == quote.price) {
        const auto increase = std::max<Row>(0, quote.displayed - touch.quote.displayed);
        // The old remaining size is at most the old displayed size.
        touch.remaining = std::min(quote.displayed, touch.remaining + increase);
    } else {
        touch.remaining = quote.displayed;
    }
    touch.quote = quote;
}

struct Tick {
    Row clock, left, volume = 0;
    double last, cumulative_volume, cumulative_amount, vwap = nan;
    Quote bid, ask;
};
using Market = std::vector<std::vector<Tick>>;

Quote quote(const Rows& market, Row row, Text price_name, Text size_name) {
    const double price = market.number(price_name, row), size = market.number(size_name, row);
    return positive(price) && positive(size) ? Quote{price, shares_floor(size)} : Quote{};
}

Market market_day(const Rows& rows, Row offset, Row end, const std::vector<std::string>& codes) {
    Market market(codes.size());
    for (Row row = offset; row < end; ++row) {
        const auto code = rows.text("code", row);
        const auto i = std::lower_bound(codes.begin(), codes.end(), code);
        require(i != codes.end() && *i == code, "Market stock outside price-day grid");
        const auto clock = rows.integer("clock", row);
        require(clock >= 0 && clock < 24 * 60 * minute, "Market clock outside day");
        market[i - codes.begin()].push_back(Tick{
            clock, clock, 0, rows.number("last_price", row), rows.number("total_volume", row),
            rows.number("total_turnover", row), nan, quote(rows, row, "bid_price_1", "bid_qty_1"),
            quote(rows, row, "ask_price_1", "ask_qty_1")});
    }
    for (auto& ticks : market) {
        std::sort(ticks.begin(), ticks.end(), [](const Tick& a, const Tick& b) { return a.clock < b.clock; });
        for (std::size_t i = 1; i < ticks.size(); ++i) {
            auto& tick = ticks[i];
            const auto& prev = ticks[i - 1];
            require(tick.clock > prev.clock, "Duplicate market date/code/clock");
            if (tick.clock - prev.clock > max_gap) continue;
            const double volume = tick.cumulative_volume - prev.cumulative_volume;
            const double amount = tick.cumulative_amount - prev.cumulative_amount;
            if (!positive(volume) || !positive(amount) || volume != std::floor(volume) ||
                !positive(prev.last) || !positive(tick.last)) continue;
            const double vwap = amount / volume;
            if (vwap < std::min(prev.last, tick.last) * .8 || vwap > std::max(prev.last, tick.last) * 1.2) continue;
            tick.left = prev.clock;
            tick.volume = shares_floor(volume);
            tick.vwap = vwap;
        }
    }
    return market;
}

struct Inventory {
    double old = 0., locked = 0., held = 0., factor = 1., active = 0., passive = 0.;
};
struct Order {
    std::size_t stock;
    Text reason;
    Row side, planned;
    double reference, budget = 0., score = nan;
    Row id = 0, start = 0, end = 0, admitted = 0, remaining = 0, observed = 0,
        counterparty = 0, market_cap = 0, cash_clip = 0, shares = 0;
    double funds = 0., fee_hold = 0., amount = 0., fee = 0.;
};
struct Event {
    Event(Row timestamp, Text event, const Order* parent = nullptr)
        : clock(timestamp), kind(event), order(parent) {}

    Row clock;
    Text kind;
    const Order* order = nullptr;
    const std::size_t* stock = nullptr;
    Cell evidence, round, candidates, budget;
    Cell cash, reserve, fee_hold, sell_hold, old, locked, ratio;
    Cell order_funds, order_fee_hold, remaining, planned, admitted, planned_budget, cancelled;
    Cell shares, price, amount, fee, volume, tape, tape_left, depth, displayed, released, buy_cap, sell_cap;
};
struct Capacity {
    Text evidence;
    Row volume, tape, tape_left, depth, displayed, released;
};
struct Intent {
    std::size_t stock;
    Text reason;
    Row quantity;
    double reference, factor;
};
struct Plan {
    std::array<double, 8> orders{};
    Row paired_shares = 0;
    double paired_yuan = 0.;
    bool made_orders = false;
};

class Book {
public:
    Book(const std::vector<std::string>& codes, Output& out, double pct, Text scenario)
        : pct_(pct), scenario_(scenario), codes_(codes), out_(out), stocks_(codes.size()) {
        // Python's :g formatting is part of the account key.
        std::ostringstream name;
        name.imbue(std::locale::classic());
        name << pct << '-' << scenario;
        name_ = name.str();
    }
    bool passive() const { return scenario_ == "passive"; }
    void start(const Day& day);
    std::vector<double> base_target(const Day& day, std::vector<double>& previous) const;
    void rebalance(const Day& day, const std::vector<double>& target);
    void strategy_day(const Day& day, const Market& market, Text following, bool signal);
    void settle(const Day& day, Text stage);
private:
    double free() const { return std::max(0., cash_ - reserved_ - fee_hold_); }
    double market_value(const Day& day, bool at_close) const;
    void record(const Event& event);
    void submit(Order& order, Row clock);
    Row fill(Order& order, Row clock, double price, Row quantity, const Capacity* capacity = nullptr);
    void release(Order& order, Row clock);
    void execute(std::vector<Order>& batch, const Market& market, Window window);
    std::vector<Order> buy_orders(const std::vector<Candidate>& candidates, const Day& day, Text reason, Row clock);
    void order_row(const Order& o);

    std::string name_;
    double pct_;
    Text scenario_;
    const std::vector<std::string>& codes_;
    Output& out_;
    std::vector<Inventory> stocks_;
    std::vector<Order> orders_;
    std::map<std::string, std::vector<Intent>, std::less<>> exits_;
    std::map<std::size_t, Plan> plans_;
    Text date_;
    Row sequence_ = 0, order_id_ = 0;
    double cash_ = capital, reserved_ = 0., fee_hold_ = 0., total_fee_ = 0., open_nav_ = capital;
};

void Book::record(const Event& e) {
    const auto* i = e.order ? &e.order->stock : e.stock;
    const auto* p = i ? &stocks_[*i] : nullptr;
    out_.events.append({
        Text{name_}, date_, i ? Cell{Text{codes_[*i]}} : Cell{}, ++sequence_, e.clock, e.kind,
        e.order ? Cell{e.order->id} : Cell{}, e.evidence, e.round, e.candidates, e.budget,
        cash_, reserved_, fee_hold_, free(), p ? Cell{p->old} : Cell{}, p ? Cell{p->locked} : Cell{},
        p ? Cell{p->held} : Cell{}, e.cash, e.reserve, e.fee_hold, e.sell_hold, e.old, e.locked, e.ratio,
        e.order_funds, e.order_fee_hold, e.remaining, e.planned, e.admitted, e.planned_budget, e.cancelled,
        e.shares, e.price, e.amount, e.fee, e.volume, e.tape, e.tape_left, e.depth, e.displayed, e.released,
        e.buy_cap, e.sell_cap});
}

double Book::market_value(const Day& day, bool at_close) const {
    double result = 0.;
    for (std::size_t i = 0; i < stocks_.size(); ++i) {
        const auto& s = stocks_[i];
        if (s.old + s.locked == 0.) continue;
        const auto& p = day.prices[i];
        const auto mark = at_close ? p.close : p.open;
        require(std::isfinite(mark) && mark >= 0., "Missing mark for held stock: " + codes_[i]);
        result += (s.old + s.locked) / s.factor * mark;
    }
    return result;
}

void Book::start(const Day& day) {
    date_ = day.date;
    orders_.clear();
    plans_.clear();
    for (std::size_t i = 0; i < stocks_.size(); ++i) {
        auto& s = stocks_[i];
        const double factor = day.prices[i].factor, ratio = factor / s.factor;
        s.factor = factor;
        if (ratio == 1. || s.old + s.locked == 0.) continue;
        const double old = s.old * (ratio - 1.), locked = s.locked * (ratio - 1.);
        s.old += old;
        s.locked += locked;
        s.active *= ratio;
        s.passive *= ratio;
        Event e{opening, "corporate_action"};
        e.stock = &i;
        e.old = old;
        e.locked = locked;
        e.ratio = ratio;
        record(e);
    }
    for (std::size_t i = 0; i < stocks_.size(); ++i) {
        auto& s = stocks_[i];
        if (s.locked == 0.) continue;
        const auto quantity = s.locked;
        s.old += quantity;
        s.locked = 0.;
        Event e{opening, "unlock"};
        e.stock = &i;
        e.old = quantity;
        e.locked = -quantity;
        record(e);
    }
    for (std::size_t i = 0; i < stocks_.size(); ++i) {
        auto& s = stocks_[i];
        if (!day.prices[i].retired || s.old == 0.) continue;
        const auto quantity = s.old;
        s.old = s.active = s.passive = 0.;
        Event e{opening, "retire"};
        e.stock = &i;
        e.old = -quantity;
        record(e);
    }
    open_nav_ = cash_ + market_value(day, false);
}

std::vector<double> Book::base_target(const Day& day, std::vector<double>& previous) const {
    std::vector<double> target(stocks_.size());
    if (!day.rebalance) {
        for (std::size_t i = 0; i < target.size(); ++i) {
            if (day.prices[i].retired) previous[i] = 0.;
            target[i] = previous[i] * day.prices[i].factor;
            previous[i] = target[i] / day.prices[i].factor;
        }
        return target;
    }
    double allocation = capital * (pct_ / 100.);
    if (!previous.empty()) {
        double deferred = 0.;
        for (std::size_t i = 0; i < stocks_.size(); ++i) {
            const auto& p = day.prices[i];
            if (positive(p.open))
                deferred += std::max(0., previous[i] * p.factor - stocks_[i].old) * (p.open / p.factor);
        }
        allocation = (open_nav_ - cash_) + deferred;
    }
    allocation = std::min(open_nav_, allocation);
    if (allocation > tolerance) {
        double normalization = 0.;
        for (const auto& p : day.prices) {
            if (p.weight == 0.) continue;
            require(positive(p.reference) && positive(p.open), "Missing base sizing marks");
            normalization += p.weight / p.reference * p.open;
        }
        require(positive(normalization), "Missing positive base allocation");
        for (std::size_t i = 0; i < target.size(); ++i) {
            const auto& p = day.prices[i];
            if (p.weight > 0.)
                target[i] = static_cast<double>(shares_floor((p.weight / p.reference * (allocation / normalization)) *
                                                              p.factor + 1e-8));
        }
    }
    previous.resize(target.size());
    for (std::size_t i = 0; i < target.size(); ++i) previous[i] = target[i] / day.prices[i].factor;
    return target;
}

void Book::submit(Order& o, Row clock) {
    o.id = ++order_id_;
    auto& s = stocks_[o.stock];
    if (o.side == 1) {
        const auto gross = std::min(o.budget, free()) / (1 + buy_fee);
        o.admitted = std::min(o.planned, shares_floor(gross / o.reference + 1e-10));
        if (o.admitted) {
            o.funds = gross;
            o.fee_hold = gross * buy_fee;
        }
        reserved_ += o.funds;
        fee_hold_ += o.fee_hold;
    } else {
        o.admitted = std::min(o.planned, shares_floor(s.old - s.held + 1e-8));
        s.held += static_cast<double>(o.admitted);
    }
    o.remaining = o.admitted;
    o.start = clock;
    Event e{clock, "submit", &o};
    e.reserve = o.funds;
    e.fee_hold = o.fee_hold;
    e.sell_hold = o.side < 0 ? static_cast<double>(o.admitted) : 0.;
    e.order_funds = o.funds;
    e.order_fee_hold = o.fee_hold;
    e.planned = o.planned;
    e.admitted = e.remaining = o.admitted;
    e.planned_budget = o.budget;
    record(e);
}

Row Book::fill(Order& o, Row clock, double price, Row quantity, const Capacity* cap) {
    if (quantity <= 0) return 0;
    require(positive(price), "Invalid fill price");
    Row cash_cap = 0;
    if (o.side == 1) {
        cash_cap = shares_floor(o.funds / price + 1e-9);
        o.cash_clip = std::max(o.cash_clip, std::max<Row>(0, quantity - cash_cap));
        quantity = std::min(quantity, cash_cap);
    }
    if (!quantity) return 0;
    const double shares = static_cast<double>(quantity);
    const double amount = price * shares, fee = amount * (o.side == 1 ? buy_fee : sell_fee);
    const auto cash_delta = -static_cast<double>(o.side) * amount - fee;
    double reserve = 0., held = 0., old = 0., locked = 0.;
    auto& s = stocks_[o.stock];
    Event e{clock, "fill", &o};
    e.evidence = cap ? cap->evidence : Text{"l1_open_proxy"};
    if (cap) {
        e.volume = cap->volume;
        e.tape = cap->tape;
        e.tape_left = cap->tape_left;
        e.depth = cap->depth;
        e.displayed = cap->displayed;
        e.released = cap->released;
        if (o.side == 1) e.buy_cap = cash_cap;
        else e.sell_cap = o.remaining;
    }
    if (o.side == 1) {
        reserve = -amount;
        held = -fee;
        reserved_ -= amount;
        fee_hold_ -= fee;
        o.funds -= amount;
        o.fee_hold -= fee;
        locked = shares;
        s.locked += shares;
    } else {
        old = -shares;
        s.old -= shares;
        s.held -= shares;
    }
    cash_ += cash_delta;
    total_fee_ += fee;
    o.shares += quantity;
    o.amount += amount;
    o.fee += fee;
    o.remaining -= quantity;
    e.shares = quantity;
    e.price = price;
    e.amount = amount;
    e.fee = fee;
    e.cash = cash_delta;
    e.reserve = reserve;
    e.fee_hold = held;
    e.old = old;
    e.locked = locked;
    e.sell_hold = old;
    e.order_funds = o.funds;
    e.order_fee_hold = o.fee_hold;
    e.remaining = o.remaining;
    record(e);
    const double duty = o.side < 0 ? amount * stamp_duty : 0.;
    out_.costs.append({Text{name_}, date_, Text{codes_[o.stock]}, sequence_, o.id,
                      fee - duty, duty, static_cast<double>(o.side) * shares * (price - o.reference)});
    return quantity;
}

void Book::release(Order& o, Row clock) {
    const auto held = o.side < 0 ? -static_cast<double>(o.remaining) : 0.;
    reserved_ -= o.funds;
    fee_hold_ -= o.fee_hold;
    stocks_[o.stock].held += held;
    Event e{clock, "release", &o};
    e.reserve = -o.funds;
    e.fee_hold = -o.fee_hold;
    e.sell_hold = held;
    e.cancelled = o.remaining;
    e.order_funds = e.order_fee_hold = 0.;
    e.remaining = Row{0};
    record(e);
    o.funds = o.fee_hold = 0.;
    o.end = clock;
}

void Book::rebalance(const Day& day, const std::vector<double>& target) {
    std::vector<double> gaps(stocks_.size());
    for (std::size_t i = 0; i < gaps.size(); ++i) {
        const auto& s = stocks_[i];
        gaps[i] = target[i] - (s.old + s.locked - s.active - s.passive);
    }
    for (Row side : {-1, 1}) {
        std::vector<std::size_t> trades;
        double nominal = 0.;
        for (std::size_t i = 0; i < gaps.size(); ++i) {
            const auto& p = day.prices[i];
            if (gaps[i] * static_cast<double>(side) < 1 - 1e-8 || !p.executable || !positive(p.open)) continue;
            trades.push_back(i);
            nominal += gaps[i] * static_cast<double>(side) * (p.open / p.factor);
        }
        const double scale = side > 0 && nominal ? std::min(1., free() / (nominal * (1 + buy_fee))) : 1.;
        for (const auto i : trades) {
            const auto& p = day.prices[i];
            const double reference = p.open / p.factor;
            const Row qty = shares_floor(std::abs(gaps[i]) + 1e-8);
            const double budget = side == 1 ? static_cast<double>(qty) * reference * (1 + buy_fee) * scale : 0.;
            Order o{i, "base", side, qty, reference, budget};
            submit(o, opening);
            fill(o, opening, reference, o.remaining);
            release(o, opening);
            orders_.push_back(o);
        }
    }
}

std::vector<Order> Book::buy_orders(const std::vector<Candidate>& candidates, const Day& day, Text reason, Row clock) {
    const auto count = static_cast<double>(candidates.size());
    const double budget = candidates.empty() ? 0. : free() / count;
    Event e{clock, "decision"};
    e.round = reason;
    e.budget = budget * count;
    e.candidates = static_cast<Row>(candidates.size());
    record(e);
    std::vector<Order> orders;
    for (const auto& [i, score] : candidates) {
        const auto& p = day.prices[i];
        const double reference = positive(p.prior) ? p.prior : p.open / p.factor;
        require(positive(reference), "Missing buy reference");
        orders.push_back(Order{i, reason, 1, shares_floor(budget / ((1 + buy_fee) * reference)),
                               reference, budget, score});
    }
    return orders;
}

void Book::execute(std::vector<Order>& batch, const Market& market, Window window) {
    for (auto& order : batch) submit(order, window.start);
    const Row arrival = window.start + second;
    struct StockWindow {
        std::vector<Order*> orders;
        std::array<Touch, 2> touches;
        Row prior_clock = -max_gap;
    };
    std::map<std::size_t, StockWindow> active;
    for (auto& order : batch) active[order.stock].orders.push_back(&order);
    using Cursor = std::tuple<Row, std::size_t, std::size_t>;
    std::priority_queue<Cursor, std::vector<Cursor>, std::greater<>> ticks;
    for (const auto& [i, state] : active) {
        const auto& quotes = market[i];
        const auto start = std::lower_bound(quotes.begin(), quotes.end(), arrival,
                                            [](const Tick& tick, Row clock) { return tick.clock < clock; });
        if (start != quotes.end() && start->clock < window.end)
            ticks.emplace(start->clock, i, start - quotes.begin());
    }
    const bool aggressive = scenario_ == "opposite_twap";
    while (!ticks.empty()) {
        const auto [clock, i, index] = ticks.top();
        ticks.pop();
        const auto& tick = market[i][index];
        if (index + 1 < market[i].size() && market[i][index + 1].clock < window.end)
            ticks.emplace(market[i][index + 1].clock, i, index + 1);
        auto& state = active.at(i);
        const bool continuous = clock - state.prior_clock <= max_gap;
        refresh(state.touches[0], tick.bid, continuous);
        refresh(state.touches[1], tick.ask, continuous);
        state.prior_clock = clock;
        const auto limit = shares_floor(static_cast<double>(tick.volume) * participation);
        auto volume_left = limit;
        for (auto* o : state.orders) {
            auto& touch = state.touches[o->side == 1 ? 1 : 0];
            ++o->observed;
            if (!positive(touch.quote.price)) continue;
            ++o->counterparty;
            const auto top = aggressive ? std::min(touch.remaining, volume_left)
                : (tick.left >= arrival && positive(tick.vwap) ? volume_left : 0);
            const auto released = aggressive ? std::max<Row>(0,
                released_shares(o->admitted, clock + slice - arrival, window.end - arrival) - o->shares)
                : o->remaining;
            o->market_cap += top;
            const auto opportunity = std::min({o->remaining, top, released});
            const Capacity cap{scenario_, tick.volume, limit, volume_left, touch.remaining,
                               touch.quote.displayed, released};
            const auto filled = fill(*o, clock, aggressive ? touch.quote.price : tick.vwap, opportunity, &cap);
            volume_left -= filled;
            if (aggressive) touch.remaining -= filled;
        }
    }
    for (auto& order : batch) release(order, window.end);
    orders_.insert(orders_.end(), batch.begin(), batch.end());
}

void Book::strategy_day(const Day& day, const Market& market, Text following, bool signal) {
    if (const auto previous = exits_.find(date_); previous != exits_.end()) {
        std::vector<Order> batch;
        for (const auto& intent : previous->second) {
            const auto& p = day.prices[intent.stock];
            const Row shares = shares_floor(static_cast<double>(intent.quantity) * p.factor / intent.factor + 1e-8);
            if (shares && !p.retired) {
                const auto reference = positive(p.prior) ? p.prior : p.open / p.factor;
                batch.push_back(Order{intent.stock, intent.reason, -1, shares,
                                      reference > 0. ? reference : intent.reference * intent.factor / p.factor});
            }
        }
        execute(batch, market, entry);
        for (const auto& o : batch) {
            auto& s = stocks_[o.stock];
            (o.reason == "active_exit" ? s.active : s.passive) -= static_cast<double>(o.shares);
        }
        exits_.erase(previous);
    }
    if (!signal) return;

    auto buys = buy_orders(day.morning_candidates, day, "morning_buy", entry.start);
    execute(buys, market, entry);
    std::vector<Order> restores;
    for (const auto& buy : buys)
        restores.push_back(Order{buy.stock, "morning_restore", -1, buy.shares, buy.reference, 0., buy.score});
    execute(restores, market, morning);
    std::vector<Intent> next;
    for (std::size_t i = 0; i < restores.size(); ++i) {
        const auto& sell = restores[i];
        const auto& buy = buys[i];
        auto& plan = plans_[sell.stock];
        plan.paired_shares = sell.shares;
        plan.paired_yuan = static_cast<double>(sell.shares) * buy.reference;
        const Row residual = buy.shares - sell.shares;
        stocks_[sell.stock].passive += static_cast<double>(residual);
        if (residual) next.push_back({sell.stock, "passive_exit", residual, buy.reference, day.prices[sell.stock].factor});
    }
    auto overnight = buy_orders(day.close_candidates, day, "active_overnight_buy", close.start);
    execute(overnight, market, close);
    for (const auto& o : overnight) {
        stocks_[o.stock].active += static_cast<double>(o.shares);
        if (o.shares) next.push_back({o.stock, "active_exit", o.shares, o.reference, day.prices[o.stock].factor});
    }
    if (!next.empty()) exits_[std::string(following)] = std::move(next);
}

void Book::order_row(const Order& o) {
    const auto rest = o.admitted - o.shares;
    Text missing;
    if (o.planned > o.shares) {
        if (!rest) missing = o.side == 1 ? "cash" : "old_stock";
        else if (!o.observed) missing = "missing_snapshots";
        else if (!o.counterparty) missing = "missing_counterparty";
        else if (o.cash_clip) missing = rest > o.cash_clip ? "cash_and_market" : "cash_at_quote";
        else missing = "depth_participation_or_timing";
    }
    out_.orders.append({Text{name_}, date_, Text{codes_[o.stock]}, o.id, o.reason, o.start, o.end, o.side,
                        optional_number(o.score), o.reference, o.planned, static_cast<double>(o.planned) * o.reference,
                        o.budget, o.admitted, o.shares, o.amount, o.fee, o.planned - o.shares,
                        o.side == 1 ? o.planned - o.admitted : Row{0}, o.cash_clip,
                        o.side == -1 ? o.planned - o.admitted : Row{0}, o.reason == "base" ? Cell{} : Cell{rest},
                        optional_text(missing), o.observed, o.counterparty, o.market_cap});
}

void Book::settle(const Day& day, Text stage) {
    require(std::abs(reserved_) < tolerance && std::abs(fee_hold_) < tolerance && cash_ > -tolerance,
            "End-of-day cash or reserves");
    Row strategy_fills = 0, strategy_orders = 0, paired_shares = 0;
    double active = 0., passive = 0., old = 0., locked = 0., paired_yuan = 0.;
    for (const auto& o : orders_) {
        order_row(o);
        if (o.reason == "base") continue;
        ++strategy_orders;
        strategy_fills += o.shares > 0;
        auto& plan = plans_[o.stock];
        plan.made_orders = true;
        const auto offset = o.side == 1 ? 0 : 4;
        plan.orders[offset] += static_cast<double>(o.planned);
        plan.orders[offset + 1] += static_cast<double>(o.planned) * o.reference;
        plan.orders[offset + 2] += static_cast<double>(o.shares);
        plan.orders[offset + 3] += o.amount;
    }
    for (std::size_t i = 0; i < stocks_.size(); ++i) {
        const auto& s = stocks_[i];
        const auto& p = day.prices[i];
        require(std::abs(s.held) < tolerance && s.active + s.passive <= s.old + s.locked + tolerance,
                "End-of-day inventory or carry");
        active += s.active;
        passive += s.passive;
        old += s.old;
        locked += s.locked;
        const auto found = plans_.find(i);
        const Plan plan = found == plans_.end() ? Plan{} : found->second;
        if (!p.member && s.old + s.locked == 0. && !plan.made_orders) continue;
        paired_shares += plan.paired_shares;
        paired_yuan += plan.paired_yuan;
        const double mark = p.close / p.factor;
        const auto& a = plan.orders;
        out_.positions.append({Text{name_}, date_, Text{codes_[i]}, p.member, s.old, s.locked, mark,
            a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7], plan.paired_shares, plan.paired_yuan,
            a[1] - plan.paired_yuan, s.active, s.passive, s.active != 0. ? s.active * mark : 0.,
            s.passive != 0. ? s.passive * mark : 0.});
    }
    const double held = market_value(day, true);
    out_.daily.append({Text{name_}, date_, stage, 100. - pct_, strategy_fills, strategy_orders, open_nav_,
                       cash_, held, cash_ + held, total_fee_, active, passive, old, locked, paired_shares, paired_yuan});
}

std::shared_ptr<arrow::Table> signed_table(const Json& manifest, const fs::path& root, const std::string& name) {
    const auto& entry = manifest.at("artifacts").at(name);
    const auto length = entry.at("bytes").get<std::uintmax_t>();
    require(length > 0 && length <= (256ULL << 20), "Signed source exceeds the input envelope: " + name);
    auto file = open_table(signed_payload(root / (name + ".parquet"), entry.at("sha256").get<std::string>(), length));
    return checked(checked(file->ReadTable())->CombineChunks());
}

struct FixedOrder {
    Text id;
    Row side, shares, sellable;
    Window window;
};
struct FixedFill { Row shares = 0; double amount = 0.; };

std::vector<FixedFill> fixed_orders(const std::vector<Tick>& ticks, const std::vector<FixedOrder>& orders,
                                    Text scenario) {
    const bool aggressive = scenario == "opposite_twap", queued = scenario == "own_queue_twap";
    struct Queue { double price = nan; Row ahead = 0, ready = 0; };
    std::array<Queue, 2> posted{};
    std::array<Touch, 2> book{};
    std::vector<FixedFill> totals(orders.size());
    Row sellable = 0, previous = -max_gap;
    for (const auto& o : orders) {
        if (o.side != -1) continue;
        require(!sellable || sellable == o.sellable, "R02 orders disagree on opening sellable shares");
        sellable = o.sellable;
    }
    for (const auto& tick : ticks) {
        const bool continuous = tick.clock - previous <= max_gap;
        if (!continuous) posted = {};
        previous = tick.clock;
        refresh(book[0], tick.bid, continuous);
        refresh(book[1], tick.ask, continuous);
        Row tape = shares_floor(static_cast<double>(tick.volume) * participation);
        std::array<Row, 2> eligible{-1, -1};
        std::array<bool, 2> still_queued{};
        for (std::size_t i = 0; i < orders.size(); ++i) {
            const auto& o = orders[i];
            auto& fill = totals[i];
            const Row arrival = o.window.start + second;
            if (tick.clock < arrival || tick.clock >= o.window.end || fill.shares == o.shares) continue;
            const auto own = o.side == 1 ? 0 : 1;
            auto& touch = book[aggressive ? 1 - own : own];
            double price = touch.quote.price;
            Row size = o.shares - fill.shares;
            if (aggressive || queued)
                size = std::max<Row>(0, released_shares(o.shares, tick.clock + slice - arrival,
                                                        o.window.end - arrival) - fill.shares);
            if (o.side == -1) size = std::min(size, sellable);
            if (aggressive) {
                size = std::min(size, touch.remaining);
            } else if (queued) {
                auto& queue = posted[own];
                const bool same_price = queue.price == price;
                if (eligible[own] < 0) {
                    const bool compatible = positive(tick.bid.price) && positive(tick.ask.price) &&
                        tick.bid.price < tick.ask.price && same_price && positive(tick.vwap) &&
                        queue.ready <= tick.left && static_cast<double>(o.side) * (tick.vwap - price) <= 0.;
                    const Row cleared = compatible ? std::min(queue.ahead, tick.volume) : 0;
                    eligible[own] = compatible ? tick.volume - cleared : 0;
                    queue = Queue{price, same_price ? queue.ahead - cleared : touch.quote.displayed,
                                  same_price ? queue.ready : tick.clock};
                }
                size = std::min(size, eligible[own]);
                if (tick.left < arrival) size = 0;
                else size = std::min(size, std::max<Row>(0, released_shares(o.shares, tick.left + slice - arrival,
                                                                          o.window.end - arrival) - fill.shares));
            } else {
                price = tick.vwap;
                if (tick.left < arrival) size = 0;
            }
            if (!positive(book[1 - own].quote.price) || !positive(price)) size = 0;
            const Row shares = std::min(size, tape);
            fill.shares += shares;
            if (shares) fill.amount += static_cast<double>(shares) * price;
            tape -= shares;
            if (aggressive) touch.remaining -= shares;
            if (queued) eligible[own] -= shares;
            if (o.side == -1) sellable -= shares;
            still_queued[own] |= fill.shares != o.shares;
        }
        for (std::size_t side = 0; side < posted.size(); ++side)
            if (!still_queued[side]) posted[side] = {};
    }
    return totals;
}

Json fixed_crosscheck(const Rows& rows, Row start, Row end, const Day& day, const Market& market,
                      const std::vector<std::string>& codes) {
    constexpr std::array scenarios{Text{"opposite_twap"}, Text{"interval_vwap"}, Text{"own_queue_twap"}};
    struct StockOrders {
        std::vector<FixedOrder> replay;
        std::map<std::pair<Text, Text>, FixedFill> expected;
    };
    std::map<std::size_t, StockOrders> stocks;
    for (Row row = start; row < end; ++row) {
        const auto code = rows.text("code", row);
        const auto i = std::lower_bound(codes.begin(), codes.end(), code);
        if (i == codes.end() || *i != code) continue;
        const auto stock = static_cast<std::size_t>(i - codes.begin());
        if (market[stock].empty()) continue;
        auto& group = stocks[stock];
        const auto id = rows.text("order_id", row), scenario = rows.text("scenario", row);
        const auto shares = rows.integer("filled_shares", row);
        const auto amount = rows.number("fill_amount", row);
        require(std::find(scenarios.begin(), scenarios.end(), scenario) != scenarios.end() &&
                shares >= 0 && std::isfinite(amount) && amount >= 0., "Invalid R02 expected fill");
        require(group.expected.emplace(std::pair{id, scenario}, FixedFill{shares, amount}).second,
                "Duplicate R02 order scenario");
        if (scenario != scenarios.front()) continue;
        const auto side = rows.integer("side", row);
        const auto planned = rows.integer("target_shares", row);
        const auto basis = rows.number("sizing_price", row);
        const Window window{rows.integer("start_ns", row), rows.integer("end_ns", row)};
        require((side == -1 || side == 1) && planned > 0 && positive(basis) &&
                window.start >= 0 && window.end <= 24 * 60 * minute && window.end > window.start + second,
                "Invalid R02 fixed order");
        group.replay.push_back({id, side, planned, shares_floor(500'000. / basis), window});
    }
    Row count = 0, exact = 0, share_gap = 0;
    double amount_gap = 0.;
    for (auto& [stock, group] : stocks) {
        std::sort(group.replay.begin(), group.replay.end(), [](const FixedOrder& a, const FixedOrder& b) {
            return std::tie(a.window.start, a.id) < std::tie(b.window.start, b.id);
        });
        require(group.expected.size() == group.replay.size() * scenarios.size(), "Incomplete R02 scenarios");
        for (const Text scenario : scenarios) {
            const auto actual = fixed_orders(market[stock], group.replay, scenario);
            for (std::size_t i = 0; i < actual.size(); ++i) {
                const auto expected = group.expected.at({group.replay[i].id, scenario});
                const auto qty = std::abs(actual[i].shares - expected.shares);
                const auto amount = std::abs(actual[i].amount - expected.amount);
                ++count;
                exact += qty == 0 && amount < .0001;
                share_gap = std::max(share_gap, qty);
                amount_gap = std::max(amount_gap, amount);
            }
        }
    }
    require(count > 0, "No comparable signed R02 orders on " + day.date);
    return {{"day", day.date}, {"orders", count}, {"exact", exact},
            {"max_abs_share_gap", share_gap}, {"max_abs_amount_gap", amount_gap}};
}
}  // namespace

Json replay(const Json& manifest, const fs::path& source, const fs::path& output) {
    const auto input = read_days(Rows(signed_table(manifest, source, "days")));
    const auto market_table = signed_table(manifest, source, "market");
    const Rows rows(market_table);
    const auto following = manifest.at("exit_days").get<std::map<std::string, std::string, std::less<>>>();
    const Rows baseline(following.empty() ? arrow::Table::Make(arrow::schema({}),
        std::vector<std::shared_ptr<arrow::Array>>{}, 0) : signed_table(manifest, source, "r02"));
    const auto pcts = manifest.at("stock_pct").get<std::vector<double>>();
    std::set<double> seen;
    for (auto pct : pcts)
        require(std::isfinite(pct) && pct >= 0. && pct <= 100. && seen.insert(pct).second, "Invalid stock percentage");
    require(!pcts.empty(), "No account configuration");
    std::set<std::string> requested;
    for (const auto& [start, end] : following) {
        const auto first = std::lower_bound(input.days.begin(), input.days.end(), start,
                                           [](const Day& day, Text date) { return day.date < date; });
        require(first != input.days.end() && first->date == start && first + 1 != input.days.end() &&
                (first + 1)->date == end, "Exit must be on the next price day");
        require(!following.contains(end), "A signal day cannot reuse the prior day's exit window");
        requested.insert(start);
        requested.insert(end);
    }
    Output out(output);
    std::vector<Book> accounts;
    std::vector<std::vector<double>> base_goals(pcts.size());
    for (auto pct : pcts) accounts.emplace_back(input.codes, out, pct, "passive");
    for (auto pct : pcts)
        for (Text scenario : {Text{"opposite_twap"}, Text{"interval_vwap"}})
            accounts.emplace_back(input.codes, out, pct, scenario);
    Row offset = 0, fixed_offset = 0;
    std::vector<std::pair<Row, Row>> ranges;
    Json reference_audit = Json::array();
    for (const auto& day : input.days) {
        const auto start = offset;
        while (offset < rows.size && rows.text("date", offset) == day.date) ++offset;
        const auto follow = following.find(day.date);
        const bool signal = follow != following.end();
        const bool execute = requested.contains(day.date);
        require(execute || offset == start, "Snapshot outside signed execution days");
        require(signal || (day.morning_candidates.empty() && day.close_candidates.empty()),
                "Candidates outside signed signal days");
        require(!signal || (!day.morning_candidates.empty() && !day.close_candidates.empty()),
                "Missing signed candidates on a signal day");
        if (offset != start) ranges.emplace_back(start, offset - start);
        const auto market = market_day(rows, start, offset, input.codes);
        if (signal) {
            const auto fixed_start = fixed_offset;
            while (fixed_offset < baseline.size && baseline.text("date", fixed_offset) == day.date) ++fixed_offset;
            reference_audit.push_back(fixed_crosscheck(baseline, fixed_start, fixed_offset, day, market, input.codes));
        }
        std::vector<std::vector<double>> targets;
        for (std::size_t i = 0; i < accounts.size(); ++i) {
            auto& book = accounts[i];
            book.start(day);
            if (i < pcts.size()) targets.push_back(book.base_target(day, base_goals[i]));
            book.rebalance(day, targets[i < pcts.size() ? i : (i - pcts.size()) / 2]);
            if (!book.passive() && execute) book.strategy_day(day, market, signal ? Text{follow->second} : Text{}, signal);
            const Text stage = book.passive() ? "passive" : signal ? "signal_and_execution"
                : execute ? "exit_only" : "no_strategy_evidence";
            book.settle(day, stage);
        }
        out.flush_day();
    }
    require(offset == rows.size, "Market dates must match the sorted price-day calendar");
    require(fixed_offset == baseline.size, "R02 dates must match the sorted signal calendar");
    out.close_files();
    write_market(output / "market.parquet", market_table, ranges);
    return reference_audit;
}
}  // namespace n04
