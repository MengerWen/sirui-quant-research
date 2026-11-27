#include "portfolio.hpp"

namespace n04::v2 {
namespace {
constexpr double tolerance = 2e-6;

LedgerEvent event(Text kind, Row clock, std::size_t stock) {
    LedgerEvent result{};
    result.kind = kind;
    result.clock = clock;
    result.stock = stock;
    return result;
}
}  // namespace

AccountBook::AccountBook(const AccountConfig& config, Scenario scenario, bool emit_events)
    : config_(config), scenario_(scenario), emit_events_(emit_events), cash_{config.capital} {}

double AccountBook::available() const {
    return std::max(0., cash_.value - reserved_.value - fee_held_.value - hedge_.margin);
}

Row AccountBook::sellable(std::size_t stock) const {
    const auto& p = position(stock);
    return shares_floor(p.old.value + 1e-8) - p.held;
}

void AccountBook::check_funds() const {
    require(std::isfinite(cash_.value) && std::isfinite(reserved_.value) && std::isfinite(fee_held_.value) &&
            reserved_.value >= -tolerance && fee_held_.value >= -tolerance &&
            cash_.value - reserved_.value - fee_held_.value - hedge_.margin >= -tolerance,
            "Cash, margin or reservation invariant violated");
}

bool AccountBook::eligible_lot(const StockBalance::Lot& lot, Text reason, Text strategy) const {
    if (lot.entry_day >= day_number_) return false;
    if (reason == "same_stock_t0" || reason == "cross_replace_sell" || reason == "base")
        return lot.strategy_id.empty();
    if (reason == "expiry") return !lot.strategy_id.empty() && lot.expiry_day <= day_number_;
    if (reason == "active_exit") return strategy == lot.strategy_id;
    return true;
}

Row AccountBook::exit_quantity(std::size_t stock, Text reason, Text strategy) const {
    if (config_.exit == ExitMode::explicit_signal) return sellable(stock);
    const auto& p = position(stock);
    Sum shares;
    for (const auto& lot : p.lots)
        if (eligible_lot(lot, reason, strategy)) shares.add(lot.shares);
    Row competing = 0;
    if (p.held) {
        for (const auto& order : orders_) {
            const auto& intent = order.intent;
            if (order.closed || intent.side != -1 || intent.stock != stock) continue;
            if (std::any_of(p.lots.begin(), p.lots.end(), [&](const auto& lot) {
                return eligible_lot(lot, reason, strategy) && eligible_lot(lot, intent.reason, intent.horizon);
            })) competing += order.remaining;
        }
    }
    return std::max<Row>(0, std::min(sellable(stock), shares_floor(shares.value + 1e-8) - competing));
}

double AccountBook::strategy_shares(std::size_t stock) const {
    Sum result;
    for (const auto& lot : position(stock).lots)
        if (!lot.strategy_id.empty()) result.add(lot.shares);
    return result.value;
}

double AccountBook::todays_strategy_shares(std::size_t stock) const {
    Sum result;
    for (const auto& lot : position(stock).lots)
        if (!lot.strategy_id.empty() && lot.entry_day == day_number_) result.add(lot.shares);
    return result.value;
}

void AccountBook::consume(std::size_t stock, Row shares, const OrderIntent& intent) {
    auto& lots = positions_[stock].lots;
    auto left = static_cast<double>(shares);
    for (auto& lot : lots) {
        if (!eligible_lot(lot, intent.reason, intent.horizon)) continue;
        const auto taken = std::min(left, lot.shares);
        lot.shares -= taken;
        left -= taken;
        if (left <= 1e-8) break;
    }
    require(left <= 1e-8, "Exit exceeds sellable holding batches");
    std::erase_if(lots, [](const StockBalance::Lot& lot) { return lot.shares <= 0.; });
    if (intent.reason != "same_stock_t0") return;
    // Selling a base lot completes the same-stock rotation for matched new shares.
    left = static_cast<double>(shares);
    std::optional<StockBalance::Lot> converted;
    for (auto& lot : lots) {
        if (lot.entry_day != day_number_ || lot.strategy_id.empty()) continue;
        if (lot.shares <= left) {
            left -= lot.shares;
            lot.strategy_id.clear();
            lot.expiry_day = 0;
            lot.expiry_date.clear();
        } else {
            lot.shares -= left;
            converted = StockBalance::Lot{left, day_number_, 0, date_, {}, {}};
            break;
        }
        if (left <= 0.) break;
    }
    if (converted) lots.push_back(std::move(*converted));
}

void AccountBook::record(LedgerEvent entry, const LedgerOrder* order) {
    if (!emit_events_) return;
    entry.sequence = ++sequence_;
    if (order) {
        entry.order_id = order->id;
        entry.remaining = order->remaining;
    }
    entry.cash = cash_.value;
    entry.reserved = reserved_.value;
    entry.fee_held = fee_held_.value;
    entry.available = available();
    if (entry.stock) {
        const auto& p = position(*entry.stock);
        entry.old = p.old.value;
        entry.locked = p.locked.value;
        entry.sell_held = static_cast<double>(p.held);
    }
    events_.push_back(entry);
}

void AccountBook::start(const DayInput& day) {
    require(std::abs(reserved_.value) <= tolerance && std::abs(fee_held_.value) <= tolerance &&
            std::all_of(orders_.begin(), orders_.end(), [](const LedgerOrder& o) { return o.closed; }),
            "Previous day ended with open orders or funds");
    events_.clear();
    orders_.clear();
    fills_ = 0;
    date_ = day.date;
    day_number_ = day.trading_day > 0 ? day.trading_day : day_number_ + 1;
    regime_scale_ = 1.;
    if (config_.risk.regime) {
        require(day.regime.has_value(), "Missing signed prior regime for trading date");
        const auto& r = *day.regime;
        require(r.prior_date < day.date, "PIT violation: regime requires a prior date");
        regime_scale_ = r.activity * (1. - r.volatility) * (1. - r.crowding);
    }
    if (config_.risk.drawdown_lookback > 0)
        std::erase_if(nav_peaks_, [&](const auto& point) {
            return day_number_ - point.first > static_cast<Row>(config_.risk.drawdown_lookback);
        });
    drawdown_ = nav_peaks_.empty() ? 0. : nav_peaks_.front().second > 0. ?
        std::clamp(1. - nav_peaks_.back().second / nav_peaks_.front().second, 0., 1.) : 1.;
    drawdown_scale_ = 1.;
    for (const auto& [threshold, scale] : config_.risk.drawdown_tiers)
        if (drawdown_ >= threshold) drawdown_scale_ = scale;
    std::vector<StockBalance> current(day.codes.size());
    std::size_t next = 0;
    for (std::size_t i = 0; i < codes_.size(); ++i) {
        const auto& prior = positions_[i];
        while (next < day.codes.size() && day.codes[next] < codes_[i]) ++next;
        if (next < day.codes.size() && day.codes[next] == codes_[i]) current[next] = prior;
        else require(prior.old.value == 0. && prior.locked.value == 0., "Missing price day for held stock: " + codes_[i]);
    }
    codes_ = day.codes;
    positions_ = std::move(current);
    for (std::size_t i = 0; i < positions_.size(); ++i) {
        auto& p = positions_[i];
        const auto& price = day.prices[i];
        const double ratio = price.factor / p.factor;
        p.factor = price.factor;
        require(p.held == 0 && positive(ratio), "Invalid opening inventory or factor ratio");
        if (ratio != 1. && p.old.value + p.locked.value > 0.) {
            auto action = event("corporate_action", 0, i);
            action.ratio = ratio;
            action.old_delta = p.old.value * ratio - p.old.value;
            action.locked_delta = p.locked.value * ratio - p.locked.value;
            require(std::isfinite(action.old_delta) && std::isfinite(action.locked_delta), "Corporate-action quantity overflow");
            p.old.add(action.old_delta);
            p.locked.add(action.locked_delta);
            for (auto& lot : p.lots) lot.shares *= ratio;
            record(action);
        }
        if (p.locked.value > 0.) {
            auto unlock = event("unlock", 0, i);
            unlock.old_delta = p.locked.value;
            unlock.locked_delta = -p.locked.value;
            p.old.add(unlock.old_delta);
            p.locked = {};
            record(unlock);
        }
        if (price.retired && p.old.value > 0.) {
            auto retire = event("retire", 0, i);
            retire.old_delta = -p.old.value;
            p.old = {};
            p.lots.clear();
            record(retire);
        }
    }
}

void AccountBook::discard_journal() {
    std::vector<LedgerEvent>().swap(events_);
    std::vector<LedgerOrder>().swap(orders_);
}

std::size_t AccountBook::submit(const OrderIntent& intent, Row lot) {
    require((intent.side == 1 || intent.side == -1) && intent.planned >= 0 && lot > 0 && positive(intent.reference) &&
            std::isfinite(intent.budget) && intent.budget >= 0., "Invalid order intent");
    auto& o = orders_.emplace_back(LedgerOrder{intent, ++next_id_, 0, 0, 0, {}, {}, {}, {}, {}, false});
    auto& p = positions_.at(intent.stock);
    auto entry = event("submit", intent.decision, intent.stock);
    if (intent.side == 1) {
        const double gross = std::min(intent.budget, available()) / (1. + config_.commission_rate);
        const auto cap = shares_floor(gross / intent.reference + 1e-9);
        o.admitted = std::min(intent.planned, cap) / lot * lot;
        if (o.admitted) {
            entry.reserve_delta = gross;
            entry.fee_hold_delta = gross * config_.commission_rate;
            o.funds.add(entry.reserve_delta);
            o.fee_hold.add(entry.fee_hold_delta);
            reserved_.add(entry.reserve_delta);
            fee_held_.add(entry.fee_hold_delta);
        }
    } else {
        const auto available_old = exit_quantity(intent.stock, intent.reason, intent.horizon);
        o.admitted = std::min(intent.planned, available_old);
        // An odd-lot instruction may clear the entire available old position.
        if (o.admitted != sellable(intent.stock)) o.admitted = o.admitted / lot * lot;
        p.held += o.admitted;
        entry.sell_hold_delta = static_cast<double>(o.admitted);
    }
    o.remaining = o.admitted;
    check_funds();
    record(entry, &o);
    return orders_.size() - 1;
}

Row AccountBook::fill(std::size_t id, Row clock, double price, Row quantity, const FillEvidence& evidence) {
    auto& o = orders_.at(id);
    if (quantity <= 0) return 0;
    require(!o.closed && quantity <= o.remaining && positive(price) && price >= o.intent.min_price &&
            price <= o.intent.max_price && clock >= o.intent.arrival && clock < o.intent.end,
            "Fill violates order price, size or time limits");
    const bool buy = o.intent.side == 1;
    if (buy) quantity = std::min(quantity, shares_floor(std::max(0., o.funds.value) / price + 1e-9));
    if (!quantity) return 0;
    auto& p = positions_[o.intent.stock];
    auto fill = event("fill", clock, o.intent.stock);
    fill.shares = quantity;
    fill.price = price;
    fill.amount = static_cast<double>(quantity) * price;
    fill.commission = fill.amount * config_.commission_rate;
    fill.duty = buy ? 0. : fill.amount * config_.duty_rate;
    fill.evidence = evidence;
    const double amount_delta = buy ? -fill.amount : fill.amount;
    fill.cash_delta = (amount_delta - fill.commission) - fill.duty;
    cash_.add(amount_delta);
    cash_.add(-fill.commission);
    cash_.add(-fill.duty);
    if (buy) {
        fill.reserve_delta = -fill.amount;
        fill.fee_hold_delta = -fill.commission;
        reserved_.add(fill.reserve_delta);
        fee_held_.add(fill.fee_hold_delta);
        o.funds.add(fill.reserve_delta);
        o.fee_hold.add(fill.fee_hold_delta);
        fill.locked_delta = static_cast<double>(quantity);
        p.locked.add(fill.locked_delta);
        if (config_.exit != ExitMode::explicit_signal) {
            const Text strategy = o.intent.reason == "base" || o.intent.reason == "cross_replace_buy" ?
                Text{} : Text{o.intent.horizon};
            const auto expiry = strategy.empty() ? 0 : o.intent.batch_expiry;
            if (!p.lots.empty() && p.lots.back().entry_day == day_number_ && p.lots.back().expiry_day == expiry &&
                p.lots.back().strategy_id == strategy) p.lots.back().shares += static_cast<double>(quantity);
            else p.lots.push_back({static_cast<double>(quantity), day_number_, expiry, date_, std::string(strategy),
                                   expiry ? o.intent.expiry_date : std::string{}});
        }
    } else {
        require(quantity <= p.held && static_cast<double>(quantity) <= p.old.value + 1e-8, "Fill exceeds old shares");
        fill.old_delta = fill.sell_hold_delta = -static_cast<double>(quantity);
        p.old.add(fill.old_delta);
        p.held -= quantity;
        if (config_.exit != ExitMode::explicit_signal) consume(o.intent.stock, quantity, o.intent);
    }
    o.remaining -= quantity;
    o.filled += quantity;
    o.amount.add(fill.amount);
    o.commission.add(fill.commission);
    o.duty.add(fill.duty);
    commission_.add(fill.commission);
    duty_.add(fill.duty);
    ++fills_;
    check_funds();
    record(fill, &o);
    return quantity;
}

void AccountBook::release(std::size_t id, Row clock) {
    auto& o = orders_.at(id);
    require(!o.closed && clock >= o.intent.decision && clock <= o.intent.end, "Invalid order release");
    auto release = event("release", clock, o.intent.stock);
    release.shares = o.remaining;
    release.reserve_delta = -o.funds.value;
    release.fee_hold_delta = -o.fee_hold.value;
    reserved_.add(release.reserve_delta);
    fee_held_.add(release.fee_hold_delta);
    if (o.intent.side < 0) {
        auto& p = positions_[o.intent.stock];
        require(p.held >= o.remaining, "Sell reservation underflow");
        p.held -= o.remaining;
        release.sell_hold_delta = -static_cast<double>(o.remaining);
    }
    o.remaining = 0;
    o.funds = o.fee_hold = {};
    o.closed = true;
    check_funds();
    record(release, &o);
}

void AccountBook::settle_hedge(const DayInput& day, double stock_beta_yuan) {
    if (config_.futures.ratio == 0.) return;
    require(day.future.has_value(), "Missing signed futures settlement for trading date");
    const auto& mark = *day.future;
    HedgeBalance h;
    h.prior_contract = hedge_.contract;
    h.prior_contracts = hedge_.contracts;
    h.prior_settle = hedge_.settle;
    h.prior_multiplier = hedge_.multiplier;
    const bool roll = !h.prior_contract.empty() && h.prior_contract != mark.contract;
    require(h.prior_contract.empty() || mark.roll == roll, "Futures roll flag and contract transition differ");
    require(roll ? positive(mark.old_settle) : (h.prior_contract.empty() || h.prior_multiplier == mark.multiplier),
            "Missing old-contract roll settlement or changed contract multiplier");
    h.old_mark = roll ? mark.old_settle : mark.settle;
    h.contract = mark.contract;
    h.settle = mark.settle;
    h.multiplier = mark.multiplier;
    h.margin_rate = mark.margin_rate;
    h.roll_bp = roll ? mark.roll_cost_bp : 0.;
    const double old_notional = static_cast<double>(h.prior_contracts) * h.old_mark * h.prior_multiplier;
    h.mtm = static_cast<double>(h.prior_contracts) * h.prior_multiplier * (h.prior_settle - h.old_mark);
    h.roll_cost = old_notional * (h.roll_bp / 10000.);
    const double unit = h.settle * h.multiplier;
    const double target = std::max(0., stock_beta_yuan) * config_.futures.ratio;
    const double cash = cash_.value + h.mtm - h.roll_cost;
    const auto fee_rate = config_.futures.fee_bp / 10000.;
    const auto existing = roll ? Row{0} : h.prior_contracts;
    const auto old_fee = roll ? old_notional * fee_rate : 0.;
    const auto affordable = [&](Row contracts) {
        return static_cast<double>(contracts) * unit * h.margin_rate +
            static_cast<double>(std::abs(contracts - existing)) * unit * fee_rate + old_fee <= cash;
    };
    require(affordable(0), "Futures MTM or fees exceed cash on hedge close");
    Row lo = 0, hi = shares_floor(target / unit);
    while (lo < hi) {
        const auto mid = lo + (hi - lo) / 2 + 1;
        if (affordable(mid)) lo = mid;
        else hi = mid - 1;
    }
    h.contracts = lo;
    h.cash_traded_notional = static_cast<double>(std::abs(lo - existing)) * unit + (roll ? old_notional : 0.);
    h.fee = h.cash_traded_notional * fee_rate;
    h.margin = static_cast<double>(lo) * unit * h.margin_rate;
    h.stock_beta_yuan = stock_beta_yuan;
    h.net_beta_yuan = stock_beta_yuan - static_cast<double>(lo) * unit;
    cash_.add(h.mtm);
    cash_.add(-h.roll_cost);
    cash_.add(-h.fee);
    hedge_ = std::move(h);
    check_funds();
}

DailyBalance AccountBook::settle(const DayInput& day) {
    require(std::abs(reserved_.value) <= tolerance && std::abs(fee_held_.value) <= tolerance &&
            std::all_of(orders_.begin(), orders_.end(), [](const LedgerOrder& order) { return order.closed; }),
            "Unreleased orders or funds at day end");
    check_funds();
    Sum value, old, locked, beta;
    for (std::size_t i = 0; i < positions_.size(); ++i) {
        const auto& p = positions_[i];
        require(p.held == 0 && p.old.value >= -tolerance && p.locked.value >= 0., "Inventory invariant violated");
        old.add(p.old.value);
        locked.add(p.locked.value);
        const double shares = p.old.value + p.locked.value;
        if (shares == 0.) continue;
        const double close = day.prices[i].close;
        require(std::isfinite(close) && close >= 0., "Missing close mark for held stock: " + day.codes[i]);
        const double marked = (shares / p.factor) * close;
        require(std::isfinite(marked), "Holding value overflow");
        value.add(marked);
        if (config_.futures.ratio > 0.) {
            require(!day.prices[i].risk_date.empty() && std::isfinite(day.prices[i].beta),
                "Hedge requires signed prior stock beta");
            beta.add(marked * day.prices[i].beta);
        }
        if (config_.exit != ExitMode::explicit_signal) {
            Sum batch_old, batch_locked;
            for (const auto& lot : p.lots)
                (lot.entry_day == day_number_ ? batch_locked : batch_old).add(lot.shares);
            require(std::abs(batch_old.value - p.old.value) < tolerance &&
                    std::abs(batch_locked.value - p.locked.value) < tolerance, "Holding batches do not reconcile");
        }
    }
    settle_hedge(day, beta.value);
    const double nav = cash_.value + value.value;
    require(std::isfinite(nav) && std::isfinite(old.value) && std::isfinite(locked.value), "Account value overflow");
    if (!config_.risk.drawdown_tiers.empty()) {
        if (nav_peaks_.empty()) nav_peaks_.emplace_back(day_number_ - 1, config_.capital);
        while (!nav_peaks_.empty() && nav_peaks_.back().second <= nav) nav_peaks_.pop_back();
        nav_peaks_.emplace_back(day_number_, nav);
    }
    return {cash_.value, available(), value.value, nav, old.value, locked.value,
            commission_.value, duty_.value, static_cast<Row>(orders_.size()), fills_,
            regime_scale_, drawdown_, drawdown_scale_, day.regime ? day.regime->benchmark_close : nan};
}
}  // namespace n04::v2
