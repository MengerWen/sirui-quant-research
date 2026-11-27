#include "matcher.hpp"
#include "replay.hpp"
#include "optimizer.hpp"

#include <future>

namespace n04::v2 {
namespace {
constexpr Text daily_spec = R"(
    s:account s:scenario s:date f:cash f:available f:holding_value f:nav f:old f:locked
    f:commission_to_date f:stamp_duty_to_date i:orders i:fills i:trading_day
    f:regime_scale f:drawdown f:drawdown_scale f:benchmark_close s:regime_prior_date
    f:activity f:volatility f:crowding f:base_benchmark_nav f:base_benchmark_return
    s:contract s:prior_contract i:contracts i:prior_contracts f:settle f:prior_settle f:old_mark
    f:multiplier f:prior_multiplier f:margin f:margin_rate f:mtm f:roll_cost f:futures_fee f:roll_bp
    f:futures_traded_notional f:stock_beta_yuan f:net_beta_yuan)";
constexpr Text position_spec = R"(
    s:account s:scenario s:date s:code b:member f:factor f:close f:old f:locked s:risk_date f:beta)";
constexpr Text lot_spec = R"(
    s:account s:scenario s:date s:code s:entry_date s:expiry_date s:strategy_id
    i:entry_day i:expiry_day f:shares)";
constexpr Text pit_spec = R"(
    s:date s:code s:role s:horizon_id i:decision_ns i:snapshot_clock s:label_available_date
    i:label_available_at_ns f:settled_return)";
constexpr Text order_spec = R"(
    s:account s:scenario s:date s:code i:order_id s:reason s:horizon_id i:side i:decision_ns i:arrival_ns i:end_ns
    i:snapshot_clock f:reference f:min_price f:max_price f:budget i:planned i:admitted i:filled
    f:amount f:commission f:stamp_duty i:expiry_day s:expiry_date i:replacement_id)";
constexpr Text event_spec = R"(
    s:account s:scenario s:date s:code i:sequence i:clock_ns s:event i:order_id i:shares i:remaining
    f:price f:amount f:commission f:stamp_duty f:factor_ratio
    f:cash_delta f:reserve_delta f:fee_hold_delta f:old_delta f:locked_delta f:sell_hold_delta
    f:cash_after f:reserved_after f:fee_held_after f:available_after f:old_after f:locked_after f:sell_held_after
    i:tape_left_ns i:bucket_volume i:tape_cap i:tape_before i:level i:depth_before i:displayed
    i:queue_ahead i:queue_cleared i:queue_ready_ns i:queue_volume_before i:released
    f:tape_vwap f:level_price f:best_bid f:best_ask)";
constexpr Row write_batch = 8192;

Cell finite_cell(double value) { return std::isfinite(value) ? Cell{value} : Cell{}; }
Cell text_cell(Text value) { return value.empty() ? Cell{} : Cell{value}; }

class Output {
public:
    Output(const fs::path& root, bool full)
        : root_(root), daily_(root / "daily.parquet", daily_spec, write_batch) {
        if (full) {
            events_.emplace(root / "events.parquet", event_spec, write_batch);
            orders_.emplace(root / "orders.parquet", order_spec, write_batch);
            positions_.emplace(root / "positions.parquet", position_spec, write_batch);
            lots_.emplace(root / "lots.parquet", lot_spec, write_batch);
            pit_.emplace(root / "pit.parquet", pit_spec, write_batch);
        }
    }

    void record_pit(const DayInput& day) {
        if (!pit_) return;
        for (const auto& s : day.signals) {
            const auto* view = day.market.before(s.stock, s.decision_ns);
            const Text role = s.role == Role::entry ? "entry" : s.role == Role::exit ? "exit" :
                s.role == Role::gate ? "gate" : "calibration";
            pit_->append({Text{day.date}, Text{day.codes[s.stock]}, role, Text{s.horizon}, s.decision_ns,
                view ? Cell{view->clock} : Cell{}, s.label ? Cell{Text{s.label->available_date}} : Cell{},
                s.label ? Cell{s.label->available_at} : Cell{}, s.label ? Cell{s.label->value} : Cell{}});
            ++pit_rows_;
        }
    }

    void append(const AccountBook& book, const DayInput& day, const DailyBalance& total) {
        const Text account = book.config().id, scenario = name(book.scenario()), date = day.date;
        const auto& f = book.hedge();
        daily_.append({account, scenario, date, total.cash, total.available, total.value, total.nav,
            total.old, total.locked, total.commission, total.duty, total.orders, total.fills, day.trading_day,
            total.regime_scale, total.drawdown, total.drawdown_scale, finite_cell(total.benchmark_close),
            day.regime ? Cell{Text{day.regime->prior_date}} : Cell{}, day.regime ? Cell{day.regime->activity} : Cell{},
            day.regime ? Cell{day.regime->volatility} : Cell{}, day.regime ? Cell{day.regime->crowding} : Cell{},
            finite_cell(total.base_benchmark_nav), finite_cell(total.base_benchmark_return),
            text_cell(f.contract), text_cell(f.prior_contract), f.contracts, f.prior_contracts, f.settle, f.prior_settle,
            f.old_mark, f.multiplier, f.prior_multiplier, f.margin, f.margin_rate, f.mtm, f.roll_cost, f.fee, f.roll_bp,
            f.cash_traded_notional, f.stock_beta_yuan, f.net_beta_yuan});
        ++daily_rows_;
        orders_count_ += total.orders;
        fills_count_ += total.fills;
        if (!events_) return;
        for (const auto& order : book.orders()) {
            const auto& o = order.intent;
            orders_->append({account, scenario, date, Text{day.codes[o.stock]}, order.id, Text{o.reason},
                o.horizon.empty() ? Cell{} : Cell{Text{o.horizon}}, o.side, o.decision, o.arrival, o.end,
                o.snapshot_clock ? Cell{*o.snapshot_clock} : Cell{}, o.reference, finite_cell(o.min_price),
                finite_cell(o.max_price), o.budget, o.planned, order.admitted, order.filled,
                order.amount.value, order.commission.value, order.duty.value, o.batch_expiry, text_cell(o.expiry_date),
                o.replacement_id});
        }
        for (const auto& e : book.events()) {
            const auto evidence = [&e](Row FillEvidence::*field) -> Cell {
                return e.evidence ? Cell{(*e.evidence).*field} : Cell{};
            };
            const auto quote = [&e](double FillEvidence::*field) -> Cell {
                return e.evidence ? Cell{(*e.evidence).*field} : Cell{};
            };
            events_->append({account, scenario, date, e.stock ? Cell{Text{day.codes[*e.stock]}} : Cell{},
                e.sequence, e.clock, e.kind, e.order_id ? Cell{e.order_id} : Cell{}, e.shares, e.remaining,
                e.price, e.amount, e.commission, e.duty, e.ratio, e.cash_delta, e.reserve_delta,
                e.fee_hold_delta, e.old_delta, e.locked_delta, e.sell_hold_delta,
                e.cash, e.reserved, e.fee_held, e.available, e.old, e.locked, e.sell_held,
                evidence(&FillEvidence::tape_left_ns), evidence(&FillEvidence::bucket_volume),
                evidence(&FillEvidence::tape_cap), evidence(&FillEvidence::tape_before), evidence(&FillEvidence::level),
                evidence(&FillEvidence::depth_before), evidence(&FillEvidence::displayed),
                evidence(&FillEvidence::queue_ahead), evidence(&FillEvidence::queue_cleared),
                evidence(&FillEvidence::queue_ready_ns), evidence(&FillEvidence::queue_volume_before),
                evidence(&FillEvidence::released), quote(&FillEvidence::tape_vwap), quote(&FillEvidence::level_price),
                quote(&FillEvidence::best_bid), quote(&FillEvidence::best_ask)});
        }
        events_count_ += static_cast<Row>(book.events().size());
        for (std::size_t i = 0; i < day.codes.size(); ++i) {
            const auto& p = book.position(i);
            positions_->append({account, scenario, date, Text{day.codes[i]}, day.prices[i].member, p.factor,
                finite_cell(day.prices[i].close / p.factor), p.old.value, p.locked.value,
                text_cell(day.prices[i].risk_date), finite_cell(day.prices[i].beta)});
            for (const auto& lot : p.lots) {
                lots_->append({account, scenario, date, Text{day.codes[i]}, Text{lot.entry_date},
                    text_cell(lot.expiry_date), text_cell(lot.strategy_id), lot.entry_day, lot.expiry_day, lot.shares});
                ++lot_rows_;
            }
        }
        positions_count_ += static_cast<Row>(day.codes.size());
    }

    Json close() {
        Json artifacts = Json::object();
        close(artifacts, daily_, "daily", daily_rows_);
        if (events_) {
            close(artifacts, *events_, "events", events_count_);
            close(artifacts, *orders_, "orders", orders_count_);
            close(artifacts, *positions_, "positions", positions_count_);
            close(artifacts, *lots_, "lots", lot_rows_);
            close(artifacts, *pit_, "pit", pit_rows_);
        }
        return {{"artifacts", std::move(artifacts)}, {"account_days", daily_rows_}, {"orders", orders_count_},
                {"fills", fills_count_}, {"emit_events", events_ ? "full" : "summary_only"}};
    }
private:
    void close(Json& records, TableWriter& table, Text key, Row rows) const {
        table.close();
        const auto path = root_ / (std::string(key) + ".parquet");
        require(open_table(path)->parquet_reader()->metadata()->num_rows() == rows, "Output row count differs on readback");
        records[key] = {{"bytes", fs::file_size(path)}, {"sha256", sha256(path)}, {"rows", rows}};
    }

    fs::path root_;
    TableWriter daily_;
    std::optional<TableWriter> events_, orders_, positions_, lots_, pit_;
    Row daily_rows_ = 0, events_count_ = 0, orders_count_ = 0, positions_count_ = 0, fills_count_ = 0,
        lot_rows_ = 0, pit_rows_ = 0;
};

struct DecisionQuote {
    double reference;
    std::optional<Row> clock;
};

DecisionQuote decision_quote(const DayInput& day, std::size_t stock, Row decision) {
    const auto* prior = day.market.before(stock, decision);
    return {prior && positive(prior->last) ? prior->last : day.prices[stock].prev_close,
            prior ? std::optional<Row>{prior->clock} : std::nullopt};
}

OrderIntent order_intent(const DayPrice& price, const ExecutionConfig& config, std::size_t stock, Row side,
                         Row clock, DecisionQuote quote, Text reason, Text horizon = {}, double limit = nan) {
    require(positive(quote.reference), "Missing PIT order reference");
    OrderIntent result{stock, side, clock, clock + config.latency_ns, std::min(day_ns, clock + config.window_ns), 0,
        quote.reference, 0., positive(price.limit_down) ? price.limit_down : 0.,
        positive(price.limit_up) ? price.limit_up : std::numeric_limits<double>::infinity(),
        std::string(reason), std::string(horizon), quote.clock};
    if (config.limit_slippage_bp) {
        const double bound = quote.reference * (1. + static_cast<double>(side) * *config.limit_slippage_bp / 10000.);
        if (side == 1) result.max_price = std::min(result.max_price, bound);
        else result.min_price = std::max(result.min_price, bound);
    }
    if (positive(limit)) {
        if (side == 1) result.max_price = std::min(result.max_price, limit);
        else result.min_price = std::max(result.min_price, limit);
    }
    return result;
}

std::vector<double> base_weights(const DayInput& day, const AccountConfig& config) {
    std::vector<double> weights(day.codes.size());
    std::vector<std::size_t> eligible;
    for (std::size_t i = 0; i < day.codes.size(); ++i) {
        const auto& p = day.prices[i];
        if (p.retired) continue;
        if (config.base_mode == BaseMode::index) {
            if (config.index_weight_column == "weight") weights[i] = p.weight;
            else {
                const auto value = p.index_weights.find(config.index_weight_column);
                require(value != p.index_weights.end(), "Incomplete signed index weights");
                weights[i] = value->second;
            }
            continue;
        }
        if (config.base_mode == BaseMode::index_liquidity && !p.member) continue;
        eligible.push_back(i);
    }
    if (!eligible.empty()) {
        const bool index = config.base_mode == BaseMode::index_liquidity;
        const auto custom = [&](std::size_t i) {
            return index ? day.prices[i].index_liquidity_weight : day.prices[i].market_liquidity_weight;
        };
        if (std::any_of(eligible.begin(), eligible.end(), [&](auto i) { return !std::isnan(custom(i)); })) {
            for (auto i : eligible) {
                const auto weight = custom(i);
                require(std::isfinite(weight) && weight >= 0., "Incomplete signed liquidity weights");
                if (weight == 0.) continue;
                const auto& p = day.prices[i];
                require(!p.risk_date.empty() && positive(p.adv), "Liquidity base requires signed prior ADV");
                require(positive(decision_quote(day, i, config.base_decision_ns).reference),
                    "Missing PIT reference for base rebalance");
                weights[i] = weight;
            }
        } else {
            for (auto i : eligible) {
                const auto& p = day.prices[i];
                require(!p.risk_date.empty() && positive(p.adv), "Liquidity base requires signed prior ADV");
            }
            std::stable_sort(eligible.begin(), eligible.end(), [&](auto a, auto b) {
                return day.prices[a].adv > day.prices[b].adv;
            });
            const auto count = static_cast<std::size_t>(std::ceil(config.liquidity_fraction *
                static_cast<double>(eligible.size())));
            for (std::size_t i = 0; i < count; ++i) weights[eligible[i]] = 1.;
        }
    }
    Sum total;
    for (double weight : weights) total.add(weight);
    require(positive(total.value), "Missing positive base weights");
    for (auto& weight : weights) weight /= total.value;
    return weights;
}

void rebalance(const DayInput& day, AccountBook& account, Matcher& matcher, std::span<const double> weights) {
    const auto& config = account.config();
    const auto clock = config.base_decision_ns;
    const auto allocation = config.capital * (config.stock_pct / 100.);
    for (Row side : {-1, 1}) {
        for (std::size_t stock = 0; stock < day.prices.size(); ++stock) {
            const auto& p = day.prices[stock];
            if (!p.executable || p.retired) continue;
            const auto& position = account.position(stock);
            if (weights[stock] == 0. && position.old.value + position.locked.value == 0.) continue;
            const auto quote = decision_quote(day, stock, clock);
            require(positive(quote.reference), "Missing PIT reference for base rebalance");
            const double gross = allocation * weights[stock];
            const double target = gross / (quote.reference * (1. + config.commission_rate));
            const double gap = target - position.old.value - position.locked.value + account.strategy_shares(stock);
            if (gap * static_cast<double>(side) < 1.) continue;
            auto order = order_intent(p, config.execution, stock, side, clock, quote, "base");
            order.planned = shares_floor(std::abs(gap));
            if (side == 1) order.budget = gap * (quote.reference * (1. + config.commission_rate));
            matcher.submit(order);
        }
    }
}

void legacy_decide(const DayInput& day, std::span<const Signal> signals, AccountBook& account, Matcher& matcher) {
    const auto eligible = [&day](const Signal& signal) {
        const auto& price = day.prices[signal.stock];
        return price.executable && !price.retired;
    };
    const auto buys = std::count_if(signals.begin(), signals.end(), [&](const Signal& signal) {
        return signal.role == Role::entry && eligible(signal);
    });
    const double budget = buys ? account.available() / static_cast<double>(buys) : 0.;
    for (const auto& signal : signals) {
        if (!eligible(signal) || (signal.role != Role::entry && signal.role != Role::exit)) continue;
        const Row side = signal.role == Role::entry ? 1 : -1;
        const auto quote = decision_quote(day, signal.stock, signal.decision_ns);
        auto order = order_intent(day.prices[signal.stock], account.config().execution, signal.stock, side,
                                  signal.decision_ns, quote, side == 1 ? "entry" : "exit", signal.horizon,
                                  signal.limit_price);
        order.budget = side == 1 ? budget : 0.;
        order.planned = side == 1 ? shares_floor(budget / ((1. + account.config().commission_rate) * quote.reference) + 1e-9)
                                 : account.sellable(signal.stock);
        matcher.submit(order);
    }
}

struct StrategyState {
    std::map<std::string, Calibrator, std::less<>> calibration;
    std::map<std::string, double, std::less<>> benchmark_weights;
    std::map<std::string, double, std::less<>> prior_alpha, alpha;
    double benchmark_nav = 1.;
};

struct RiskEnvelope {
    std::vector<ExposureBox> boxes;
    std::vector<std::vector<double>> units;

    Row sell_cap(std::size_t stock, Row shares) const {
        for (std::size_t k = 0; k < boxes.size(); ++k) {
            const double exposure = units[stock][k];
            if (exposure == 0.) continue;
            const double headroom = exposure > 0. ? -boxes[k].lower : boxes[k].upper;
            const double room = std::max(0., headroom) / std::abs(exposure);
            if (room < static_cast<double>(shares)) shares = shares_floor(room);
        }
        return shares;
    }
};

RiskEnvelope risk_envelope(const DayInput& day, const AccountBook& account, const StrategyState& state,
                           Row clock, std::span<const std::size_t> buy_stocks) {
    const auto& config = account.config();
    RiskEnvelope result;
    result.units.resize(day.codes.size());
    if (!config.risk.industry_deviation && config.risk.barra_deviation.empty()) return result;
    std::vector<double> benchmark(day.codes.size());
    std::vector<bool> active(day.codes.size());
    for (auto stock : buy_stocks) active[stock] = true;
    for (const auto& order : account.orders())
        if (!order.closed) active[order.intent.stock] = true;

    std::map<Row, std::size_t> industry;
    for (std::size_t i = 0; i < day.codes.size(); ++i) {
        if (config.stock_pct > 0.) {
            const auto w = state.benchmark_weights.find(day.codes[i]);
            if (w != state.benchmark_weights.end()) benchmark[i] = w->second * config.stock_pct / 100.;
        }
        const auto& position = account.position(i);
        active[i] = active[i] || benchmark[i] != 0. || position.old.value + position.locked.value != 0.;
        const auto& price = day.prices[i];
        if (!active[i] || price.retired || !config.risk.industry_deviation) continue;
        require(price.industry >= 0, "Industry risk requires signed industry_id");
        industry.try_emplace(price.industry, industry.size());
    }
    const auto dimensions = industry.size() + config.risk.barra_deviation.size();
    std::vector<Sum> current(dimensions), target(dimensions), pending_low(dimensions), pending_high(dimensions);
    for (std::size_t i = 0; i < day.codes.size(); ++i) {
        const auto& p = day.prices[i];
        auto& units = result.units[i];
        units.resize(dimensions);
        if (!active[i] || p.retired) continue;
        const auto ref = decision_quote(day, i, clock).reference;
        require(!p.risk_date.empty() && p.barra.size() >= config.risk.barra_deviation.size() && positive(ref),
                "Risk box requires signed prior exposure and PIT reference");
        if (config.risk.industry_deviation) units[industry.at(p.industry)] = 1.;
        for (std::size_t k = 0; k < config.risk.barra_deviation.size(); ++k) {
            require(std::isfinite(p.barra[k]), "Missing Barra exposure");
            units[industry.size() + k] = p.barra[k];
        }
        const auto& balance = account.position(i);
        for (std::size_t k = 0; k < dimensions; ++k) {
            target[k].add(benchmark[i] * units[k]);
            units[k] *= ref / config.capital;
            current[k].add((balance.old.value + balance.locked.value) * units[k]);
        }
    }
    for (const auto& o : account.orders()) {
        if (o.closed) continue;
        const auto& units = result.units[o.intent.stock];
        for (std::size_t k = 0; k < dimensions; ++k) {
            const auto delta = static_cast<double>(o.intent.side * o.remaining) * units[k];
            pending_low[k].add(std::min(0., delta));
            pending_high[k].add(std::max(0., delta));
        }
    }
    for (std::size_t k = 0; k < dimensions; ++k) {
        const double cap = k < industry.size() ? *config.risk.industry_deviation :
            config.risk.barra_deviation[k - industry.size()];
        // Reserve the worst partial-fill exposure of earlier, still-open orders.
        const double lower = target[k].value - cap - current[k].value - pending_low[k].value;
        const double upper = target[k].value + cap - current[k].value - pending_high[k].value;
        result.boxes.push_back({lower, upper});
    }
    return result;
}

double gross_strategy(const DayInput& day, const AccountBook& account, Row clock) {
    Sum gross;
    const bool tracked = account.config().exit != ExitMode::explicit_signal;
    for (std::size_t i = 0; i < day.codes.size(); ++i) {
        const auto& p = account.position(i);
        const auto qty = tracked ? account.strategy_shares(i) : p.old.value + p.locked.value;
        if (qty > 0.) {
            const auto ref = decision_quote(day, i, clock).reference;
            require(positive(ref), "Missing PIT mark for deployed holdings");
            gross.add(qty * ref);
        }
    }
    if (!tracked) gross.value = std::max(0., gross.value - account.config().capital * account.config().stock_pct / 100.);
    for (const auto& o : account.orders())
        if (!o.closed && o.intent.side == 1 && o.intent.reason != "base")
            gross.add(o.funds.value + o.fee_hold.value);
    return gross.value;
}

bool eligible(const DayInput& day, std::size_t stock) {
    return day.prices[stock].executable && !day.prices[stock].retired;
}

struct PendingReplacement {
    Signal signal;
    double alpha, gate;
    std::size_t order_id;
    Row when, id;
    bool cross;
};

struct Entry {
    const Signal* signal;
    double alpha, gate, net, cash_per_lot;
    OrderIntent order;
    std::vector<ImpactSegment> impact;
};

double fees_bp(const AccountConfig& config) {
    return (2. * config.commission_rate + config.duty_rate) * 10000.;
}

std::optional<Entry> prepare_entry(const DayInput& day, const AccountConfig& config, const Signal& signal,
                                   Row clock, double alpha, double gate, bool calibrated) {
    const auto stock = signal.stock;
    const auto quote = decision_quote(day, stock, clock);
    if (!eligible(day, stock) || !positive(quote.reference) || gate <= 0.) return {};
    auto order = order_intent(day.prices[stock], config.execution, stock, 1, clock, quote, "entry",
                              signal.horizon, signal.limit_price);
    if (order.arrival >= order.end || order.min_price > order.max_price) return {};
    std::vector<ImpactSegment> impact;
    double reserve_reference = order.reference;
    if (calibrated) {
        const auto* view = day.market.before(stock, clock);
        if (!view || !std::isfinite(alpha)) return {};
        const auto& allocation = config.allocation;
        if (allocation.alpha_limit_fraction) {
            const auto bid = view->book.bids[0].price, ask = view->book.asks[0].price;
            if (!positive(bid) || !positive(ask) || bid >= ask) return {};
            const double mid = bid + (ask - bid) / 2.;
            const double net_room_bp = alpha * gate - fees_bp(config);
            const double breakeven_bp = net_room_bp - allocation.min_net_bp;
            const double fraction_bp = *allocation.alpha_limit_fraction * net_room_bp;
            const double max_slip_bp = std::min(breakeven_bp, fraction_bp);
            if (!positive(max_slip_bp)) return {};
            const double alpha_max_price = mid * (1. + max_slip_bp / 10000.);
            order.max_price = std::min(order.max_price, alpha_max_price);
            if (!positive(order.max_price) || order.min_price > order.max_price) return {};
        }
        impact = impact_curve(*view, {day.date, clock}, day.prices[stock], 1, allocation,
                              order.min_price, order.max_price, config.execution.level_depth_fraction);
        if (impact.empty()) return {};
        if (allocation.alpha_limit_fraction) {
            // Cover fills up to the limit and preserve admission at the PIT reference.
            reserve_reference = std::max(reserve_reference, order.max_price);
        } else {
            reserve_reference = std::max(reserve_reference, impact.back().price);
            order.max_price = std::min(order.max_price, reserve_reference);
        }
    }
    const auto cost = reserve_reference * (1. + config.commission_rate) * static_cast<double>(config.execution.buy_lot);
    const double net = impact.empty() ? alpha : alpha * gate - impact.front().marginal_bp - fees_bp(config);
    return Entry{&signal, alpha, gate, net, cost, order, std::move(impact)};
}

Row name_cap(const DayInput& day, const AccountBook& book, const Entry& entry, double budget) {
    const auto& x = book.config().allocation;
    const auto stock = entry.order.stock;
    double cap = x.max_name_yuan;
    const auto& p = day.prices[stock];
    if (x.mode == Allocator::residual_return_parity || x.max_adv_fraction < 1.) {
        require(!p.risk_date.empty() && positive(p.adv), "ADV cap requires signed prior ADV");
        cap = std::min(cap, p.adv * x.max_adv_fraction);
    }
    const auto& position = book.position(stock);
    double deployed = (position.old.value + position.locked.value) * entry.order.reference;
    for (const auto& o : book.orders())
        if (!o.closed && o.intent.stock == stock && o.intent.side == 1) deployed += o.funds.value;
    const double gross_lot = entry.cash_per_lot / (1. + book.config().commission_rate);
    return shares_floor(std::min(budget / entry.cash_per_lot, std::max(0., cap - deployed) / gross_lot));
}

bool within_risk(const RiskEnvelope& risk, std::size_t stock, Row shares) {
    for (std::size_t k = 0; k < risk.boxes.size(); ++k) {
        const double delta = risk.units[stock][k] * static_cast<double>(shares);
        if (std::min(0., delta) < risk.boxes[k].lower - 1e-12 ||
            std::max(0., delta) > risk.boxes[k].upper + 1e-12) return false;
    }
    return true;
}

bool replacement(const DayInput& day, AccountBook& book, const StrategyState& state, Matcher& matcher,
                 const RiskEnvelope& risk, const Entry& entry, bool cross, Row clock,
                 std::vector<PendingReplacement>& pending) {
    const auto& cfg = book.config();
    const auto incoming = entry.order.stock;
    const auto& target = day.prices[incoming];
    if (!std::isfinite(entry.net) || entry.net <= cfg.allocation.min_net_bp) return false;
    if (cross)
        require(!target.risk_date.empty() && day.prices[incoming].industry >= 0 &&
            std::isfinite(day.prices[incoming].log_mcap), "Cross replacement requires signed prior industry and size");
    const Text reason = cross ? "cross_replace_sell" : "weak_sell";
    std::optional<OrderIntent> best;
    double worst = std::numeric_limits<double>::infinity();
    int best_preference = -1;
    const Row lot = cfg.execution.buy_lot;
    if (name_cap(day, book, entry, cfg.capital) == 0 || !within_risk(risk, incoming, lot)) return false;
    const auto buy_lot = lot_curve(entry.impact, lot, 1, entry.alpha * entry.gate, fees_bp(cfg), cfg.allocation.min_net_bp);
    if (buy_lot.empty()) return false;
    for (std::size_t i = 0; i < day.codes.size(); ++i) {
        if (i == incoming || !eligible(day, i)) continue;
        const auto qty = book.exit_quantity(i, reason);
        if (qty == 0) continue;
        const auto& p = day.prices[i];
        if (cross)
            require(!p.risk_date.empty() && p.industry >= 0 && std::isfinite(p.log_mcap),
                "Cross replacement requires signed prior industry and size");
        const int preference = !cross ? 0 : (p.industry == target.industry ? 2 : 0) +
            (std::floor(p.log_mcap / cfg.risk.size_bucket_width) ==
             std::floor(target.log_mcap / cfg.risk.size_bucket_width) ? 1 : 0);
        const auto found = state.alpha.find(day.codes[i]);
        if (!cross && found == state.alpha.end()) continue;
        const auto alpha = found == state.alpha.end() ? 0. : found->second;
        if (preference < best_preference) continue;
        const auto quote = decision_quote(day, i, clock);
        const auto* snapshot = day.market.before(i, clock);
        if (!positive(quote.reference) || !snapshot) continue;
        auto order = order_intent(p, cfg.execution, i, -1, clock, quote, reason, entry.signal->horizon);
        const auto impact = impact_curve(*snapshot, {day.date, clock}, p, -1, cfg.allocation,
                                         order.min_price, order.max_price, cfg.execution.level_depth_fraction);
        if (impact.empty() || order.arrival >= order.end || order.end + cfg.execution.latency_ns >= day_ns) continue;
        if (!cross && buy_lot.front().net_bp - alpha <= impact.front().marginal_bp) continue;
        const double existing_net = alpha - impact.front().marginal_bp;
        if (preference == best_preference && existing_net >= worst) continue;
        const double needed = entry.cash_per_lot / (impact.front().price * (1. - cfg.commission_rate - cfg.duty_rate));
        const auto sell = shares_floor(std::ceil(needed / static_cast<double>(lot))) * lot;
        order.planned = std::min({sell, qty, risk.sell_cap(i, qty), impact.front().shares});
        if (order.planned < sell && order.planned != qty) order.planned = order.planned / lot * lot;
        if (order.planned <= 0 || !within_risk(risk, i, -order.planned) ||
            static_cast<double>(order.planned) * impact.front().price * (1. - cfg.commission_rate - cfg.duty_rate) <
                entry.cash_per_lot) continue;
        order.min_price = std::max(order.min_price, impact.front().price);
        best = order;
        worst = existing_net;
        best_preference = preference;
    }
    if (!best) return false;
    best->replacement_id = static_cast<Row>(book.orders().size()) + 1;
    const auto id = matcher.submit(*best);
    pending.push_back({*entry.signal, entry.alpha, entry.gate, id, best->end, best->replacement_id, cross});
    return true;
}

void exits(const DayInput& day, AccountBook& book, Matcher& matcher, Row clock, Text reason,
           std::size_t stock, Text horizon = {}, double limit = nan) {
    if (!eligible(day, stock)) return;
    auto quantity = book.exit_quantity(stock, reason, horizon);
    if (reason == "same_stock_t0") quantity = std::min(quantity, shares_floor(book.todays_strategy_shares(stock)));
    if (!quantity) return;
    const auto quote = decision_quote(day, stock, clock);
    if (!positive(quote.reference)) return;
    auto order = order_intent(day.prices[stock], book.config().execution, stock, -1, clock, quote, reason, horizon, limit);
    order.planned = quantity;
    if (order.arrival < order.end && order.min_price <= order.max_price) matcher.submit(order);
}

void set_expiry(OrderIntent& order, const DayInput& day, Row duration) {
    order.batch_expiry = day.trading_day + duration;
    if (std::cmp_less_equal(order.batch_expiry, day.trading_calendar.size()))
        order.expiry_date = day.trading_calendar[static_cast<std::size_t>(order.batch_expiry - 1)];
}

void advanced_decide(const DayInput& day, std::span<const Signal> signals, AccountBook& book, Matcher& matcher,
                     StrategyState& state, Row clock, std::size_t& round, std::vector<PendingReplacement>& pending) {
    const auto& cfg = book.config();
    const auto& x = cfg.allocation;
    const bool calibrated = x.mode == Allocator::residual_return_parity || cfg.threshold_pool || cfg.weak_to_strong ||
        cfg.exit == ExitMode::cross_stock_replace;
    std::map<std::pair<std::size_t, Text>, double> gates;
    for (const auto& signal : signals) {
        if (signal.role == Role::gate) {
            gates[{signal.stock, signal.horizon}] = std::isfinite(signal.gate_prob) ? signal.gate_prob :
                std::clamp(signal.score, 0., 1.);
        }
        if (calibrated && signal.label && (signal.role == Role::entry || signal.role == Role::calibration))
            state.calibration.try_emplace(signal.horizon, cfg.calibration).first->second
                .update(signal.score, *signal.label, {day.date, clock});
    }
    std::map<std::size_t, Entry> entries;
    for (const auto& signal : signals) {
        if (signal.role == Role::exit) {
            if (cfg.exit == ExitMode::active_reverse_exit && signal.score >= cfg.exit_score_min)
                exits(day, book, matcher, clock, "active_exit", signal.stock, signal.horizon, signal.limit_price);
            else if (cfg.exit == ExitMode::explicit_signal)
                exits(day, book, matcher, clock, "exit", signal.stock, signal.horizon, signal.limit_price);
            continue;
        }
        if (signal.role != Role::entry) continue;
        auto alpha = signal.alpha_bp;
        if (calibrated && !std::isfinite(alpha))
            alpha = state.calibration.try_emplace(signal.horizon, cfg.calibration).first->second
                .alpha_bp(signal.score, {day.date, clock}).value_or(nan);
        if (std::isfinite(alpha)) state.alpha[day.codes[signal.stock]] = alpha;
        const auto gate = gates.find({signal.stock, signal.horizon});
        const double probability = (std::isfinite(signal.gate_prob) ? signal.gate_prob : 1.) *
            (gate == gates.end() ? 1. : gate->second);
        auto entry = prepare_entry(day, cfg, signal, clock, alpha, probability, calibrated);
        if (!entry || (calibrated && (entry->net < x.min_net_bp || entry->net <= 0.))) continue;
        const auto old = entries.find(signal.stock);
        const auto priority = [&](const Entry& e) { return calibrated ? e.net : e.signal->score; };
        if (old == entries.end() || priority(*entry) > priority(old->second))
            entries.insert_or_assign(signal.stock, std::move(*entry));
    }
    if (entries.empty()) return;
    const auto scale = book.regime_scale() * book.drawdown_scale();
    const double sleeve = cfg.capital * (1. - cfg.stock_pct / 100.);
    const auto remaining_deployment = std::max(0., sleeve * scale - gross_strategy(day, book, clock));
    double budget = std::min(book.available(), remaining_deployment);
    if (cfg.cash_pool == CashPool::single_shot && round != 0) return;
    if (cfg.cash_pool == CashPool::round_quota) {
        if (round >= cfg.round_quotas.size()) return;
        budget = std::min(budget, sleeve * scale * cfg.round_quotas[round]);
    }
    ++round;
    if (scale == 0.) return;
    std::vector<std::size_t> buy_stocks;
    buy_stocks.reserve(entries.size());
    for (const auto& item : entries) buy_stocks.push_back(item.first);
    auto risk = risk_envelope(day, book, state, clock, buy_stocks);
    std::vector<Entry> buys;
    std::vector<double> scores;
    for (auto& [stock, entry] : entries) {
        const bool cross = cfg.exit == ExitMode::cross_stock_replace && book.exit_quantity(stock, "same_stock_t0") == 0;
        if (cross || (cfg.weak_to_strong && budget < entry.cash_per_lot)) {
            if (replacement(day, book, state, matcher, risk, entry, cross, clock, pending))
                risk = risk_envelope(day, book, state, clock, buy_stocks);
            continue;
        }
        buys.push_back(std::move(entry));
        scores.push_back(buys.back().signal->score);
    }
    if (buys.empty() || budget == 0.) return;
    const auto weights = score_weights(scores, x);
    Sum normalization;
    for (double weight : weights) normalization.add(weight);
    if (std::any_of(risk.boxes.begin(), risk.boxes.end(), [](auto box) {
        return box.lower > 1e-12 || box.upper < -1e-12 || box.lower > box.upper;
    })) return;
    std::vector<AllocationCandidate> candidates;
    candidates.reserve(buys.size());
    const auto lot = cfg.execution.buy_lot;
    for (std::size_t i = 0; i < buys.size(); ++i) {
        const auto& e = buys[i];
        auto units = risk.units[e.order.stock];
        for (auto& unit : units) unit *= static_cast<double>(lot);
        const auto funding = x.mode == Allocator::residual_return_parity ? budget :
            budget * (weights[i] / normalization.value) * (calibrated ? 1. : e.gate);
        const auto cap = name_cap(day, book, e, funding);
        auto curve = calibrated ? lot_curve(e.impact, lot, cap, e.alpha * e.gate, fees_bp(cfg), x.min_net_bp) :
            cap > 0 ? std::vector<MarginalLots>{{cap, 1.}} : std::vector<MarginalLots>{};
        candidates.push_back({scores[i], e.cash_per_lot, std::move(curve), std::move(units),
            e.order.reference * static_cast<double>(lot)});
    }
    // At admission buys can fill independently. Use one-sided exposures for each
    // end of the box so a later compensating buy is never required for compliance.
    std::vector<ExposureBox> robust;
    for (const auto& box : risk.boxes) {
        robust.push_back({std::min(0., box.lower), 0.});
        robust.push_back({0., std::max(0., box.upper)});
    }
    for (auto& c : candidates) {
        auto units = std::move(c.exposure_per_lot);
        for (auto unit : units) {
            c.exposure_per_lot.push_back(std::min(0., unit));
            c.exposure_per_lot.push_back(std::max(0., unit));
        }
    }
    const auto solution = allocate(candidates, budget, robust, x.search_nodes);
    if (!solution.feasible) return;
    for (std::size_t i = 0; i < buys.size(); ++i) {
        if (!solution.lots[i]) continue;
        auto order = buys[i].order;
        order.planned = solution.lots[i] * lot;
        order.budget = static_cast<double>(solution.lots[i]) * buys[i].cash_per_lot;
        set_expiry(order, day, cfg.exit == ExitMode::same_stock_t0 ||
            cfg.exit == ExitMode::cross_stock_replace ? 1 : cfg.holding_days);
        matcher.submit(order);
    }
}

void complete_replacement(const DayInput& day, AccountBook& book, Matcher& matcher, const StrategyState& state,
                          const PendingReplacement& pair, Row clock) {
    const auto& cfg = book.config();
    const auto& sale = book.order(pair.order_id);
    auto entry = prepare_entry(day, cfg, pair.signal, clock, pair.alpha, pair.gate, true);
    if (!entry || !sale.filled) return;
    const auto buy_stocks = std::array{entry->order.stock};
    const auto risk = risk_envelope(day, book, state, clock, buy_stocks);
    const auto lot = cfg.execution.buy_lot;
    const double cash = std::min(book.available(), sale.amount.value - sale.commission.value - sale.duty.value);
    if (cash < entry->cash_per_lot || !within_risk(risk, entry->order.stock, lot) ||
        name_cap(day, book, *entry, cash) == 0 ||
        lot_curve(entry->impact, lot, 1, pair.alpha * pair.gate, fees_bp(cfg), cfg.allocation.min_net_bp).empty()) return;
    auto& order = entry->order;
    order.reason = pair.cross ? "cross_replace_buy" : "weak_buy";
    order.replacement_id = pair.id;
    order.planned = lot;
    order.budget = entry->cash_per_lot;
    set_expiry(order, day, cfg.holding_days);
    matcher.submit(order);
}

DailyBalance process_day(const DayInput& day, AccountBook& account, StrategyState& state, bool first) {
    account.start(day);
    Matcher matcher(day.market, account);
    const auto& config = account.config();
    const bool legacy = config.exit == ExitMode::explicit_signal && config.cash_pool == CashPool::dynamic_pool &&
        !config.threshold_pool && !config.weak_to_strong && config.allocation.mode == Allocator::equal_weight &&
        config.allocation.max_adv_fraction == 1. && !std::isfinite(config.allocation.max_name_yuan) &&
        !config.risk.industry_deviation && config.risk.barra_deviation.empty() && !config.risk.regime &&
        config.risk.drawdown_tiers.empty();
    const bool index_rebalance = config.index_weight_column == "weight" ? day.rebalance :
        std::any_of(day.prices.begin(), day.prices.end(), [&](const auto& p) {
            return p.index_weights.contains(config.index_weight_column);
        });
    require(!first || config.stock_pct == 0. || index_rebalance || config.base_mode != BaseMode::index,
        "First price day must initialize a nonzero base target");
    const bool reset_weights = config.base_mode == BaseMode::index ? index_rebalance : day.rebalance || first;
    bool base_pending = config.stock_pct > 0. && reset_weights;
    std::vector<double> weights;
    if (reset_weights) {
        weights = base_weights(day, config);
        state.benchmark_weights.clear();
        for (std::size_t i = 0; i < weights.size(); ++i) state.benchmark_weights.emplace(day.codes[i], weights[i]);
    }
    if (!legacy) {
        state.alpha = std::move(state.prior_alpha);
        state.prior_alpha.clear();
    }
    auto run_base = [&] {
        matcher.advance(config.base_decision_ns);
        rebalance(day, account, matcher, weights);
        base_pending = false;
    };
    const std::span<const Signal> signals(day.signals);
    std::vector<PendingReplacement> pending;
    std::size_t offset = 0, round = 0;
    bool exit_pending = config.exit != ExitMode::explicit_signal;
    while (offset < signals.size() || exit_pending || base_pending || !pending.empty()) {
        const auto signal_time = offset < signals.size() ? signals[offset].decision_ns : day_ns;
        const auto replacement_time = std::min_element(pending.begin(), pending.end(),
            [](const auto& a, const auto& b) { return a.when < b.when; });
        const auto clock = std::min({signal_time, base_pending ? config.base_decision_ns : day_ns,
            exit_pending ? config.exit_decision_ns : day_ns,
            replacement_time == pending.end() ? day_ns : replacement_time->when});
        if (base_pending && config.base_decision_ns == clock) run_base();
        matcher.advance(clock);
        if (exit_pending && config.exit_decision_ns == clock) {
            exit_pending = false;
            for (std::size_t stock = 0; stock < day.codes.size(); ++stock) {
                exits(day, account, matcher, clock, "expiry", stock);
                if (config.exit == ExitMode::same_stock_t0 || config.exit == ExitMode::cross_stock_replace)
                    exits(day, account, matcher, clock, "same_stock_t0", stock);
            }
        }
        for (const auto& pair : pending)
            if (pair.when == clock) complete_replacement(day, account, matcher, state, pair, clock);
        std::erase_if(pending, [clock](const auto& pair) { return pair.when == clock; });
        if (signal_time != clock) continue;
        auto end = offset + 1;
        while (end < signals.size() && signals[end].decision_ns == clock) ++end;
        const auto round_signals = signals.subspan(offset, end - offset);
        if (legacy) legacy_decide(day, round_signals, account, matcher);
        else advanced_decide(day, round_signals, account, matcher, state, clock, round, pending);
        offset = end;
    }
    matcher.advance(day_ns);
    if (!legacy) state.prior_alpha = std::move(state.alpha);
    auto result = account.settle(day);
    if (!state.benchmark_weights.empty()) {
        Sum daily_return;
        for (auto& [code, weight] : state.benchmark_weights) {
            if (weight == 0.) continue;
            const auto found = std::lower_bound(day.codes.begin(), day.codes.end(), code);
            require(found != day.codes.end() && *found == code, "Missing price day for benchmark component");
            const auto& p = day.prices[static_cast<std::size_t>(found - day.codes.begin())];
            require(positive(p.prev_close) && std::isfinite(p.close) && p.close >= 0., "Missing benchmark mark");
            const auto growth = (p.close / p.factor) / p.prev_close;
            daily_return.add(weight * (growth - 1.));
            weight *= growth;
        }
        const auto growth = std::max(0., 1. + daily_return.value);
        if (growth > 0.)
            for (auto& component : state.benchmark_weights) component.second /= growth;
        state.benchmark_nav *= growth;
        result.base_benchmark_return = daily_return.value;
        result.base_benchmark_nav = state.benchmark_nav;
    }
    return result;
}
}  // namespace
}  // namespace n04::v2

namespace n04 {
Json simulate(const Json& manifest, const fs::path& source, const Json& config, const fs::path& output) {
    using namespace v2;
    const auto strategy = parse_config(config);
    DayStreamReader reader(parse_manifest(manifest, source));
    std::vector<AccountBook> accounts;
    for (const auto& account : strategy.accounts)
        for (const auto scenario : account.scenarios) accounts.emplace_back(account, scenario, strategy.emit_events);
    std::vector<StrategyState> states(accounts.size());
    v2::Output out(output, strategy.emit_events);
    Row days = 0, ticks = 0, signals = 0;
    while (auto day = reader.next()) {
        const bool first = days++ == 0;
        signals += static_cast<Row>(day->signals.size());
        ticks += day->market.snapshot_count();
        out.record_pit(*day);
        const auto persist = [&](std::size_t i, const DailyBalance& balance) {
            out.append(accounts[i], *day, balance);
            accounts[i].discard_journal();
        };
        for (std::size_t offset = 0; offset < accounts.size();) {
            const auto count = std::min(strategy.workers, accounts.size() - offset);
            if (count == 1) persist(offset, process_day(*day, accounts[offset], states[offset], first));
            else {
                std::vector<std::future<DailyBalance>> results;
                results.reserve(count);
                for (std::size_t i = offset; i < offset + count; ++i)
                    results.push_back(std::async(std::launch::async,
                        [&, i] { return process_day(*day, accounts[i], states[i], first); }));
                for (std::size_t i = 0; i < count; ++i) persist(offset + i, results[i].get());
            }
            offset += count;
        }
    }
    auto receipt = out.close();
    receipt["days"] = days;
    receipt["market_rows"] = ticks;
    receipt["signals"] = signals;
    receipt["account_scenarios"] = accounts.size();
    return receipt;
}
}  // namespace n04
