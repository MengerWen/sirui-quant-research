#include "portfolio.hpp"
#include "replay.hpp"

#include <set>
#include <tuple>

namespace n04::v2 {
namespace {
constexpr double tolerance = 2e-6;

void near(double actual, double expected, Text field) {
    require(std::isfinite(actual) && std::isfinite(expected) && std::abs(actual - expected) <= tolerance,
            "v2 audit mismatch: " + std::string(field));
}

using Key = std::tuple<std::string, std::string, std::string>;

class Stream {
public:
    Stream(const fs::path& root, const Json& artifacts, const char* name)
        : stream_({root / (std::string(name) + ".parquet"), artifacts.at(name).at("sha256").get<std::string>(),
                   artifacts.at(name).at("bytes").get<std::uintmax_t>()}),
          expected_(artifacts.at(name).at("rows").get<Row>()) {
        step();
    }

    explicit operator bool() const { return rows_.has_value(); }
    void step() {
        if (rows_) {
            ++seen_;
            if (++row_ < rows_->size) return;
        }
        rows_.reset();
        while (const auto batch = stream_.next()) {
            if (batch->num_rows() == 0) continue;
            rows_.emplace(checked(arrow::Table::FromRecordBatches({batch})));
            row_ = 0;
            return;
        }
        require(expected_ == seen_, "v2 artifact row count differs");
    }

    bool has(Text key) const { return rows_->present(key, row_); }
    Text s(Text key) const { return rows_->text(key, row_); }
    Text optional(Text key) const { return has(key) ? s(key) : Text{}; }
    Row i(Text key) const { return rows_->integer(key, row_); }
    double f(Text key) const { return rows_->number(key, row_); }
    bool at(const Key& key) const {
        const auto& [date, account, scenario] = key;
        return rows_ && s("date") == date && s("account") == account && s("scenario") == scenario;
    }
private:
    BatchStream stream_;
    Row expected_, seen_ = 0, row_ = 0;
    std::optional<Rows> rows_;
};

struct Hold { double old = 0., locked = 0., factor = 1.; Row reserved = 0; };
struct Account {
    Sum cash, principal, fee, commission, duty;
    std::map<std::string, Hold, std::less<>> stocks;
    Row last_id = 0, last_sequence = 0, day = 0;
    double margin = 0., settle = 0., multiplier = 0.;
    double benchmark_nav = 1.;
    Row contracts = 0;
    std::string contract;
    std::vector<std::pair<Row, double>> nav;
};

struct Order {
    std::string code, reason;
    Row side, decision, arrival, end, admitted, expected, replacement;
    double reference, minimum, maximum, budget, amount, commission, duty;
    Row remaining = 0, filled = 0;
    Sum principal, fee, traded, charged, taxed;
    bool submitted = false, closed = false;
};

struct Tape {
    Row clock = -1, left = -1, volume = 0, remaining = 0;
    double vwap = 0.;
    std::map<std::pair<Row, Row>, std::pair<double, Row>> depth;
    std::map<Row, std::array<Row, 4>> queue;
};

Row snapshot_time(const Stream& row, Row decision) {
    require(decision >= 0 && decision < day_ns, "v2 decision clock out of range");
    if (!row.has("snapshot_clock")) return -1;
    const auto clock = row.i("snapshot_clock");
    require(clock >= 0 && clock < decision, "PIT violation: v2 snapshot clock");
    return clock;
}

Row audit_pit(Stream& rows, Text date) {
    Row count = 0;
    std::set<std::tuple<Row, std::string, std::string, std::string>> unique;
    Row last_clock = -1;
    while (rows && rows.s("date") == date) {
        const auto clock = rows.i("decision_ns");
        snapshot_time(rows, clock);
        const auto role = rows.s("role");
        require((role == "entry" || role == "exit" || role == "gate" || role == "calibration") && !rows.s("code").empty() &&
            !rows.s("horizon_id").empty() && clock >= last_clock &&
            unique.emplace(clock, rows.s("code"), role, rows.s("horizon_id")).second, "Invalid PIT signal identity");
        last_clock = clock;
        const bool label = rows.has("label_available_date");
        require(rows.has("label_available_at_ns") == label && rows.has("settled_return") == label,
            "Incomplete v2 PIT label");
        require(role != "calibration" || label, "Calibration row missing its settled label");
        if (label) SettledLabel{rows.f("settled_return"), rows.i("label_available_at_ns"),
            std::string(rows.s("label_available_date"))}.before({date, clock});
        ++count;
        rows.step();
    }
    require(!rows || rows.s("date") > date, "v2 signal date outside daily calendar");
    return count;
}

Order read_order(const Stream& row, Text date, Row day, const AccountConfig& cfg) {
    const auto side = row.i("side"), decision = row.i("decision_ns"), planned = row.i("planned");
    snapshot_time(row, decision);
    Order order{std::string(row.s("code")), std::string(row.s("reason")), side, decision, row.i("arrival_ns"),
        row.i("end_ns"), row.i("admitted"), row.i("filled"), row.i("replacement_id"), row.f("reference"),
        row.has("min_price") ? row.f("min_price") : 0.,
        row.has("max_price") ? row.f("max_price") : std::numeric_limits<double>::infinity(),
        row.f("budget"), row.f("amount"), row.f("commission"), row.f("stamp_duty"),
        0, 0, {}, {}, {}, {}, {}, false, false};
    require(!order.code.empty() && (side == 1 || side == -1) && order.arrival == decision + cfg.execution.latency_ns &&
        order.end == std::min(day_ns, decision + cfg.execution.window_ns) && order.end > order.arrival &&
        planned >= order.admitted && order.admitted >= order.expected && order.expected >= 0 &&
        positive(order.reference) && order.minimum >= 0. && order.maximum > 0. && order.minimum <= order.maximum &&
        std::isfinite(order.budget) && order.budget >= 0. && order.replacement >= 0, "Invalid v2 order");
    require(side < 0 || order.admitted % cfg.execution.buy_lot == 0, "v2 buy does not match lot size");
    const auto expiry = row.i("expiry_day");
    require(expiry == 0 || (side == 1 && expiry > day), "Invalid v2 order expiry");
    if (row.has("expiry_date")) {
        check_date(row.s("expiry_date"));
        require(expiry > 0 && row.s("expiry_date") > date, "Invalid v2 order expiry date");
    }
    const bool replacement = order.reason == (side == 1 ? "cross_replace_buy" : "cross_replace_sell") ||
        order.reason == (side == 1 ? "weak_buy" : "weak_sell");
    require((order.replacement != 0) == replacement, "Invalid v2 replacement order role");
    return order;
}

void fill_market(const Stream& row, const Order& o, const AccountConfig& cfg, Scenario scenario, Tape& tape,
                 Row clock, Row qty, double price) {
    const auto left = row.i("tape_left_ns"), volume = row.i("bucket_volume"), cap = row.i("tape_cap");
    const auto released = row.i("released"), level = row.i("level"), displayed = row.i("displayed");
    const auto bid = row.f("best_bid"), ask = row.f("best_ask"), vwap = row.f("tape_vwap");
    require(left >= o.arrival && left < clock && clock - left <= max_gap && volume > 0 && positive(vwap) &&
        qty <= released && cap == shares_floor(static_cast<double>(volume) * cfg.execution.participation),
        "Invalid v2 fill tape or release bounds");
    if (tape.clock != clock) tape = Tape{clock, left, volume, cap, vwap, {}, {}};
    near(tape.vwap, vwap, "shared tape VWAP");
    require(tape.left == left && tape.volume == volume && row.i("tape_before") == tape.remaining &&
            qty <= tape.remaining, "Shared v2 tape participation exceeded");
    tape.remaining -= qty;
    if (scenario == Scenario::neutral_vwap) {
        require(level == 0 && released == o.remaining && positive(o.side > 0 ? ask : bid), "Invalid VWAP evidence");
        near(price, vwap, "VWAP fill price");
        return;
    }
    const auto level_price = row.f("level_price");
    auto max_released = released_shares(o.admitted, clock + cfg.execution.slice_ns - o.arrival, o.end - o.arrival);
    require(level >= 1 && level <= 10 && displayed > 0, "Invalid v2 quote level");
    near(price, level_price, "level execution price");
    if (scenario == Scenario::pessimistic_sweep) {
        const double touch = o.side > 0 ? ask : bid;
        require(positive(touch) || level > 1, "Invalid opposite quote");
        require(!positive(touch) || (level == 1 ? price == touch :
            static_cast<double>(o.side) * (price - touch) > 0.), "Sweep moved through incorrect side/level");
        const auto before = row.i("depth_before");
        auto& depth = tape.depth.try_emplace({o.side, level}, price, before).first->second;
        const auto effective = shares_floor(static_cast<double>(displayed) * cfg.execution.level_depth_fraction);
        require(depth.first == price && depth.second == before && before >= 0 && before <= effective && qty <= before,
                "Shared v2 sweep depth exceeded");
        depth.second -= qty;
    } else {
        const auto ahead = row.i("queue_ahead"), cleared = row.i("queue_cleared");
        const auto ready = row.i("queue_ready_ns"), before = row.i("queue_volume_before");
        max_released = std::min(max_released,
            released_shares(o.admitted, left + cfg.execution.slice_ns - o.arrival, o.end - o.arrival));
        require(std::cmp_less_equal(level, cfg.execution.queue_level) && positive(bid) && positive(ask) && bid < ask &&
            (o.side > 0 ? price <= bid : price >= ask) && ready >= 0 && ready <= left && ahead >= 0 &&
            cleared == ahead && cleared <= volume && static_cast<double>(o.side) * (vwap - price) <= 0.,
            "Invalid v2 passive queue clearing evidence");
        auto& flow = tape.queue.try_emplace(o.side, std::array<Row, 4>{ahead, cleared, ready, volume - cleared}).first->second;
        require(flow[0] == ahead && flow[1] == cleared && flow[2] == ready && flow[3] == before && qty <= before,
                "Shared v2 passive queue volume exceeded");
        flow[3] -= qty;
    }
    require(released == max_released - o.filled, "Incorrect v2 post-arrival slice release");
}

void mark_hedge(const Stream& row, Account& a, const AccountConfig& cfg, double beta, bool full) {
    const auto next = row.i("contracts"), prior = row.i("prior_contracts");
    const auto symbol = row.optional("contract"), previous = row.optional("prior_contract");
    const auto settle = row.f("settle"), prior_settle = row.f("prior_settle"), old_mark = row.f("old_mark");
    const auto multiplier = row.f("multiplier"), prior_multiplier = row.f("prior_multiplier"), rate = row.f("margin_rate");
    require(previous == a.contract && next >= 0 && prior == a.contracts, "v2 futures contract continuity");
    near(prior_settle, a.settle, "prior futures settle");
    near(prior_multiplier, a.multiplier, "prior futures multiplier");
    if (cfg.futures.ratio > 0.) {
        require(!symbol.empty() && positive(settle) && positive(old_mark) && positive(multiplier) && rate > 0. &&
            rate <= 1., "Invalid v2 futures mark");
    } else {
        require(symbol.empty() && next == 0, "Unexpected v2 hedge");
        near(multiplier, 0., "disabled hedge multiplier");
        near(settle, 0., "disabled hedge settle");
    }
    const bool roll = !previous.empty() && symbol != previous;
    if (!roll) {
        near(old_mark, settle, "same-contract mark");
        near(row.f("roll_bp"), 0., "roll charge without roll");
        if (!previous.empty()) near(multiplier, prior_multiplier, "same-contract multiplier");
    } else require(row.f("roll_bp") >= 0., "Invalid v2 futures roll basis");
    const double old_notional = static_cast<double>(prior) * old_mark * prior_multiplier;
    const double unit = settle * multiplier;
    const auto net = static_cast<double>(next) * unit;
    const auto existing = roll ? Row{0} : prior;
    const auto traded = static_cast<double>(std::abs(next - existing)) * unit + (roll ? old_notional : 0.);
    const auto mtm = static_cast<double>(prior) * prior_multiplier * (prior_settle - old_mark);
    const auto roll_cost = old_notional * row.f("roll_bp") / 10000.;
    const auto fee = traded * cfg.futures.fee_bp / 10000.;
    const auto margin = net * rate;
    if (full) near(row.f("stock_beta_yuan"), beta, "stock beta from positions");
    const auto target = std::max(0., row.f("stock_beta_yuan")) * cfg.futures.ratio;
    require(net <= target + tolerance, "Futures position exceeds target hedge");
    near(row.f("margin"), margin, "margin");
    near(row.f("mtm"), mtm, "futures MTM");
    near(row.f("roll_cost"), roll_cost, "roll cash drag");
    near(row.f("futures_fee"), fee, "futures fees");
    near(row.f("futures_traded_notional"), traded, "futures turnover");
    near(row.f("net_beta_yuan"), row.f("stock_beta_yuan") - net, "net beta");
    if (full) {
        const auto cash_before_fee = a.cash.value + mtm - roll_cost;
        if (net + unit <= target && positive(unit)) {
            const auto next_fee = (static_cast<double>(std::abs(next + 1 - existing)) * unit +
                (roll ? old_notional : 0.)) * cfg.futures.fee_bp / 10000.;
            require((net + unit) * rate + next_fee > cash_before_fee - tolerance, "Affordable target hedge omitted");
        }
        a.cash.add(mtm);
        a.cash.add(-roll_cost);
        a.cash.add(-fee);
        near(row.f("cash"), a.cash.value, "daily cash");
    }
    a.margin = margin;
    a.contract = symbol;
    a.contracts = next;
    a.settle = settle;
    a.multiplier = multiplier;
}

void daily_risk(const Stream& row, Account& a, const AccountConfig& cfg, Text date, Row trading_day) {
    double macro = 1.;
    if (row.has("regime_prior_date")) {
        const auto prior = row.s("regime_prior_date");
        check_date(prior);
        require(prior < date, "PIT violation: v2 regime date");
        const double activity = row.f("activity"), vol = row.f("volatility"), crowd = row.f("crowding");
        for (double value : {activity, vol, crowd})
            require(value >= 0. && value <= 1., "Invalid v2 regime");
        if (cfg.risk.regime) macro = activity * (1. - vol) * (1. - crowd);
    } else require(!cfg.risk.regime, "v2 regime witness missing");
    near(row.f("regime_scale"), macro, "regime scale");
    if (cfg.risk.drawdown_lookback > 0)
        std::erase_if(a.nav, [&](const auto& point) {
            return trading_day - point.first > static_cast<Row>(cfg.risk.drawdown_lookback);
        });
    const auto drawdown = a.nav.empty() ? 0. : a.nav.front().second > 0. ?
        std::clamp(1. - a.nav.back().second / a.nav.front().second, 0., 1.) : 1.;
    double scale = 1.;
    for (const auto& [threshold, factor] : cfg.risk.drawdown_tiers)
        if (drawdown >= threshold) scale = factor;
    near(row.f("drawdown"), drawdown, "prior NAV drawdown");
    near(row.f("drawdown_scale"), scale, "drawdown scale");
    if (!cfg.risk.drawdown_tiers.empty()) {
        if (a.nav.empty()) a.nav.emplace_back(trading_day - 1, cfg.capital);
        const auto nav = row.f("nav");
        while (!a.nav.empty() && a.nav.back().second <= nav) a.nav.pop_back();
        a.nav.emplace_back(trading_day, nav);
    }
}

Row journal(Stream& events, const Key& key, Account& a, const AccountConfig& cfg, Scenario scenario,
            std::map<Row, Order>& orders) {
    std::map<std::string, Tape, std::less<>> tape;
    std::map<Row, Order*> replacement_sales;
    std::set<Row> replacement_buys;
    Row fills = 0, last_clock = 0, last_submit = 0;
    while (events.at(key)) {
        const auto clock = events.i("clock_ns"), qty = events.i("shares");
        require(events.i("sequence") == ++a.last_sequence && clock >= last_clock && clock <= day_ns && qty >= 0,
            "v2 event sequence, clock or shares");
        last_clock = clock;
        const auto code = events.s("code"), kind = events.s("event");
        require(!code.empty(), "v2 event stock missing");
        auto& hold = a.stocks[std::string(code)];
        double cash = 0., principal = 0., fee = 0., old = 0., locked = 0., commission = 0., duty = 0., amount = 0.;
        Row held = 0, remaining = 0;
        if (events.has("order_id")) {
            const auto id = events.i("order_id");
            auto& o = orders.at(id);
            require(o.code == code && !o.closed, "v2 event has wrong order or released order");
            const bool buy = o.side == 1;
            if (kind == "submit") {
                require(!o.submitted && clock == o.decision && id > last_submit && qty == 0, "Invalid v2 submit");
                last_submit = id;
                o.submitted = true;
                o.remaining = o.admitted;
                const auto available = std::max(0., a.cash.value - a.principal.value - a.fee.value - a.margin);
                if (buy && o.admitted) {
                    principal = std::min(o.budget, available) / (1. + cfg.commission_rate);
                    fee = principal * cfg.commission_rate;
                    require(static_cast<double>(o.admitted) * o.reference <= principal + tolerance,
                        "v2 buy admission exceeds reservation");
                } else if (!buy) {
                    held = o.admitted;
                    const Row sellable = shares_floor(hold.old + 1e-8) - hold.reserved;
                    require(held <= sellable && (held == sellable || held % cfg.execution.buy_lot == 0),
                        "v2 sell admission exceeds old shares or violates lot size");
                }
                if (o.replacement && !buy)
                    require(replacement_sales.emplace(o.replacement, &o).second, "Duplicate v2 replacement sale");
                if (o.replacement && buy) {
                    const auto* sale = replacement_sales.at(o.replacement);
                    require(sale->closed && sale->filled > 0 && sale->end <= clock && sale->code != code &&
                        sale->reason == (o.reason == "weak_buy" ? "weak_sell" : "cross_replace_sell") &&
                        replacement_buys.insert(o.replacement).second &&
                        o.budget <= sale->traded.value - sale->charged.value - sale->taxed.value + tolerance,
                        "v2 replacement buy exceeds preceding sale proceeds or has incorrect leg");
                }
            } else if (kind == "fill") {
                const auto price = events.f("price");
                require(o.submitted && qty > 0 && qty <= o.remaining && clock >= o.arrival && clock < o.end &&
                        positive(price) && price >= o.minimum && price <= o.maximum, "Invalid v2 fill");
                fill_market(events, o, cfg, scenario, tape[o.code], clock, qty, price);
                amount = static_cast<double>(qty) * price;
                commission = amount * cfg.commission_rate;
                duty = buy ? 0. : amount * cfg.duty_rate;
                cash = (buy ? -amount : amount) - commission - duty;
                if (buy) {
                    principal = -amount;
                    fee = -commission;
                    locked = static_cast<double>(qty);
                    require(amount <= o.principal.value + tolerance, "v2 order exhausted principal");
                } else {
                    old = -static_cast<double>(qty);
                    held = -qty;
                    require(qty <= hold.reserved, "v2 fill exceeds sell reservation");
                }
                o.remaining -= qty;
                o.filled += qty;
                o.traded.add(amount);
                o.charged.add(commission);
                o.taxed.add(duty);
                ++fills;
            } else {
                require(kind == "release" && o.submitted && clock >= o.decision && clock <= o.end &&
                    qty == o.remaining && (qty == 0 || clock == o.end), "Invalid v2 release");
                principal = -o.principal.value;
                fee = -o.fee.value;
                if (!buy) held = -qty;
                o.remaining = 0;
                o.closed = true;
                require(o.filled == o.expected, "v2 mother order fill count");
                near(o.traded.value, o.amount, "order traded amount");
                near(o.charged.value, o.commission, "order commission");
                near(o.taxed.value, o.duty, "order stamp duty");
            }
            o.principal.add(principal);
            o.fee.add(fee);
            remaining = o.remaining;
        } else {
            require(clock == 0 && qty == 0 && hold.reserved == 0, "Invalid v2 opening inventory event");
            if (kind == "unlock") {
                require(hold.locked > 0., "v2 unlock without T+1 inventory");
                old = hold.locked;
                locked = -hold.locked;
            } else if (kind == "retire") {
                require(hold.old > 0. && hold.locked == 0., "Invalid v2 retirement");
                old = -hold.old;
            } else {
                const double ratio = events.f("factor_ratio");
                require(kind == "corporate_action" && positive(ratio) && ratio != 1. &&
                    hold.old + hold.locked > 0., "Invalid v2 corporate action");
                old = hold.old * ratio - hold.old;
                locked = hold.locked * ratio - hold.locked;
                hold.factor *= ratio;
            }
        }
        for (const auto& [key_name, value] : {std::pair{"amount", amount}, {"commission", commission}, {"stamp_duty", duty},
              {"cash_delta", cash}, {"reserve_delta", principal}, {"fee_hold_delta", fee}, {"old_delta", old},
              {"locked_delta", locked}, {"sell_hold_delta", static_cast<double>(held)}}) near(events.f(key_name), value, key_name);
        require(events.i("remaining") == remaining, "v2 order remaining differs");
        if (kind == "fill") {
            a.cash.add(locked > 0. ? -amount : amount);
            a.cash.add(-commission);
            a.cash.add(-duty);
        }
        a.principal.add(principal);
        a.fee.add(fee);
        a.commission.add(commission);
        a.duty.add(duty);
        hold.old += old;
        hold.locked += locked;
        hold.reserved += held;
        const auto available = a.cash.value - a.principal.value - a.fee.value - a.margin;
        require(hold.old >= -tolerance && hold.locked >= -tolerance && hold.reserved >= 0 &&
            static_cast<double>(hold.reserved) <= hold.old + tolerance && available >= -tolerance &&
            a.principal.value >= -tolerance && a.fee.value >= -tolerance, "v2 journal balance underflow");
        for (const auto& [key_name, value] : {std::pair{"cash_after", a.cash.value}, {"reserved_after", a.principal.value},
            {"fee_held_after", a.fee.value}, {"available_after", std::max(0., available)}, {"old_after", hold.old},
            {"locked_after", hold.locked}, {"sell_held_after", static_cast<double>(hold.reserved)}})
            near(events.f(key_name), value, key_name);
        events.step();
    }
    near(a.principal.value, 0., "end-of-day reservations");
    near(a.fee.value, 0., "end-of-day fee holds");
    for (const auto& [id, order] : orders) {
        (void)id;
        require(order.closed, "Missing v2 order events");
    }
    return fills;
}

double positions(Stream& rows, Stream& lots, const Key& key, Account& a, const AccountConfig& cfg, const Stream& daily) {
    const auto& date = std::get<0>(key);
    std::map<std::string, std::pair<Sum, Sum>, std::less<>> batches;
    const auto ordinal = daily.i("trading_day");
    while (lots.at(key)) {
        const auto entry = lots.s("entry_date");
        const auto start = lots.i("entry_day"), expiry = lots.i("expiry_day");
        const auto strategy = lots.optional("strategy_id"), end = lots.optional("expiry_date");
        check_date(entry);
        require((entry == date && start == ordinal) || (entry < date && start < ordinal), "Invalid lot entry date");
        require(start > 0 && positive(lots.f("shares")) && (strategy.empty() ? expiry == 0 : expiry > start),
            "Invalid v2 lot holding metadata");
        if (!end.empty()) { check_date(end); require(end > entry && expiry > 0, "Invalid lot expiry date"); }
        auto& group = batches[std::string(lots.s("code"))];
        (start == ordinal ? group.second : group.first).add(lots.f("shares"));
        lots.step();
    }
    Sum old, locked, marked, beta;
    std::string prior_code;
    std::map<std::string, Hold, std::less<>> next;
    while (rows.at(key)) {
        const auto code = rows.s("code");
        const auto p = a.stocks.find(code);
        auto state = p == a.stocks.end() ? Hold{} : p->second;
        require(code > prior_code && state.reserved == 0, "Invalid v2 closing stock identity or reservation");
        near(rows.f("old"), state.old, "closing old shares");
        near(rows.f("locked"), state.locked, "closing locked shares");
        require(positive(rows.f("factor")), "Invalid v2 position factor");
        if (p != a.stocks.end() && state.old + state.locked > 0. && p->second.factor != 1.)
            near(rows.f("factor"), state.factor, "closing adjustment factor");
        state.factor = rows.f("factor");
        if (cfg.exit != ExitMode::explicit_signal) {
            const auto group = batches.find(code);
            near(state.old, group == batches.end() ? 0. : group->second.first.value, "old holding batch shares");
            near(state.locked, group == batches.end() ? 0. : group->second.second.value, "locked holding batch shares");
            if (group != batches.end()) batches.erase(group);
        }
        old.add(state.old);
        locked.add(state.locked);
        if (state.old + state.locked > 0.) {
            const auto close = rows.f("close");
            require(std::isfinite(close) && close >= 0., "v2 holding missing close mark");
            const auto value = (state.old + state.locked) * close;
            marked.add(value);
            if (cfg.futures.ratio > 0.) {
                const auto prior = rows.s("risk_date");
                check_date(prior);
                require(prior < date && std::isfinite(rows.f("beta")), "PIT violation: v2 prior beta");
                beta.add(value * rows.f("beta"));
            }
            next.emplace(code, state);
        } else {
            // A later first purchase can establish its factor without an adjustment event.
            state.factor = 1.;
            next.emplace(code, state);
        }
        if (p != a.stocks.end()) a.stocks.erase(p);
        prior_code = code;
        rows.step();
    }
    require(batches.empty(), "v2 lots outside closing positions");
    for (const auto& [code, held] : a.stocks) {
        (void)code;
        require(held.old + held.locked == 0. && held.reserved == 0, "v2 closing position missing");
    }
    a.stocks = std::move(next);
    near(daily.f("old"), old.value, "daily old rollup");
    near(daily.f("locked"), locked.value, "daily locked rollup");
    near(daily.f("holding_value"), marked.value, "daily holding value");
    return beta.value;
}

Scenario as_scenario(Text value, const AccountConfig& cfg) {
    for (auto scenario : cfg.scenarios) if (name(scenario) == value) return scenario;
    throw std::invalid_argument("Unknown v2 account scenario");
}
}  // namespace

Json audit_output(const fs::path& root, const Json& receipt) {
    const auto cfg = parse_config(receipt.at("configuration"));
    const bool full = cfg.emit_events;
    require(receipt.at("emit_events") == (full ? "full" : "summary_only"), "v2 receipt output mode mismatch");
    const auto& artifacts = receipt.at("artifacts");
    require(artifacts.is_object() && artifacts.size() == (full ? 6U : 1U), "Invalid v2 receipt artifact set");
    Stream daily(root, artifacts, "daily");
    std::optional<Stream> orders, events, held, batches, pit;
    if (full) {
        orders.emplace(root, artifacts, "orders");
        events.emplace(root, artifacts, "events");
        held.emplace(root, artifacts, "positions");
        batches.emplace(root, artifacts, "lots");
        pit.emplace(root, artifacts, "pit");
    }
    std::vector<std::pair<const AccountConfig*, Scenario>> accounts;
    for (const auto& account : cfg.accounts)
        for (const auto scenario : account.scenarios) accounts.emplace_back(&account, scenario);
    require(accounts.size() == receipt.at("account_scenarios").get<std::size_t>(), "v2 receipt account count");
    std::vector<Account> balances(accounts.size());
    for (std::size_t i = 0; i < balances.size(); ++i) balances[i].cash.add(accounts[i].first->capital);
    Row days = 0, fills = 0, orders_count = 0, account_days = 0, signals = 0;
    std::string date;
    while (daily) {
        const auto next_date = daily.s("date");
        check_date(next_date);
        require(date < next_date, "v2 daily order or date gap");
        date = next_date;
        ++days;
        if (pit) signals += audit_pit(*pit, date);
        const auto ordinal = daily.i("trading_day");
        for (std::size_t index = 0; index < accounts.size(); ++index) {
            const auto& [account, scenario] = accounts[index];
            const Key key{date, account->id, name(scenario)};
            require(daily.at(key) && daily.i("trading_day") == ordinal, "V2 account day grid mismatch");
            require(as_scenario(daily.s("scenario"), *account) == scenario, "v2 scenario mismatch");
            auto& balance = balances[index];
            require(ordinal > balance.day, "v2 trading date ordinal order");
            balance.day = ordinal;
            const auto day_orders = daily.i("orders"), day_fills = daily.i("fills");
            require(day_orders >= 0 && day_fills >= 0, "Invalid v2 daily counts");
            double beta = 0.;
            if (full) {
                std::map<Row, Order> mother;
                while (orders->at(key)) {
                    const auto id = orders->i("order_id");
                    require(id == ++balance.last_id, "v2 order ID sequence differs");
                    mother.emplace(id, read_order(*orders, date, ordinal, *account));
                    orders->step();
                }
                require(std::cmp_equal(mother.size(), day_orders) &&
                        journal(*events, key, balance, *account, scenario, mother) == day_fills, "v2 daily order/fill rollup");
                beta = positions(*held, *batches, key, balance, *account, daily);
                near(daily.f("commission_to_date"), balance.commission.value, "total commission");
                near(daily.f("stamp_duty_to_date"), balance.duty.value, "total stamp duty");
            }
            mark_hedge(daily, balance, *account, beta, full);
            daily_risk(daily, balance, *account, date, ordinal);
            if (daily.has("base_benchmark_return")) {
                const auto ret = daily.f("base_benchmark_return");
                require(ret >= -1. - tolerance, "Invalid base benchmark return");
                balance.benchmark_nav *= 1. + ret;
                near(daily.f("base_benchmark_nav"), balance.benchmark_nav, "base benchmark NAV");
            } else require(!daily.has("base_benchmark_nav"), "Incomplete base benchmark mark");
            const auto cash = daily.f("cash"), available = daily.f("available");
            require(cash >= -tolerance && cash - balance.margin >= -tolerance && daily.f("holding_value") >= 0. &&
                daily.f("old") >= -tolerance && daily.f("locked") >= -tolerance, "v2 day-end balance underflow");
            near(available, std::max(0., cash - balance.margin), "daily available cash");
            near(daily.f("nav"), cash + daily.f("holding_value"), "daily NAV");
            ++account_days;
            orders_count += day_orders;
            fills += day_fills;
            daily.step();
        }
    }
    require(!full || (!*orders && !*events && !*held && !*batches && !*pit), "v2 detail row without matching daily key");
    require(days > 0 && days == receipt.at("days").get<Row>() && account_days == receipt.at("account_days").get<Row>() &&
        orders_count == receipt.at("orders").get<Row>() && fills == receipt.at("fills").get<Row>() &&
        (!full || signals == receipt.at("signals").get<Row>()), "v2 receipt totals differ");
    return {{"days", days}, {"account_days", account_days}, {"orders", orders_count}, {"fills", fills},
        {"signals_verified", signals}, {"mode", full ? "full" : "summary_only"}};
}
}  // namespace n04::v2
