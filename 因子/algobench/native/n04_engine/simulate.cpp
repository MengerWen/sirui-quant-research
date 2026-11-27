#include "matcher.hpp"
#include "replay.hpp"

#include <future>

namespace n04::v2 {
namespace {
constexpr Text daily_spec = R"(
    s:account s:scenario s:date f:cash f:available f:holding_value f:nav f:old f:locked
    f:commission_to_date f:stamp_duty_to_date i:orders i:fills)";
constexpr Text position_spec = R"(
    s:account s:scenario s:date s:code b:member f:factor f:close f:old f:locked)";
constexpr Text order_spec = R"(
    s:account s:scenario s:date s:code i:order_id s:reason s:horizon_id i:side i:decision_ns i:arrival_ns i:end_ns
    i:snapshot_clock f:reference f:min_price f:max_price f:budget i:planned i:admitted i:filled
    f:amount f:commission f:stamp_duty)";
constexpr Text event_spec = R"(
    s:account s:scenario s:date s:code i:sequence i:clock_ns s:event i:order_id i:shares i:remaining
    f:price f:amount f:commission f:stamp_duty f:factor_ratio
    f:cash_delta f:reserve_delta f:fee_hold_delta f:old_delta f:locked_delta f:sell_hold_delta
    f:cash_after f:reserved_after f:fee_held_after f:available_after f:old_after f:locked_after f:sell_held_after
    i:tape_left_ns i:bucket_volume i:tape_cap i:tape_before i:level i:depth_before i:displayed
    i:queue_ahead i:queue_cleared i:queue_ready_ns i:queue_volume_before i:released)";
constexpr Row write_batch = 8192;

Cell finite_cell(double value) { return std::isfinite(value) ? Cell{value} : Cell{}; }

class Output {
public:
    Output(const fs::path& root, bool full)
        : root_(root), daily_(root / "daily.parquet", daily_spec, write_batch) {
        if (full) {
            events_.emplace(root / "events.parquet", event_spec, write_batch);
            orders_.emplace(root / "orders.parquet", order_spec, write_batch);
            positions_.emplace(root / "positions.parquet", position_spec, write_batch);
        }
    }

    void append(const AccountBook& book, const DayInput& day, const DailyBalance& total) {
        const Text account = book.config().id, scenario = name(book.scenario()), date = day.date;
        daily_.append({account, scenario, date, total.cash, total.available, total.value, total.nav,
                       total.old, total.locked, total.commission, total.duty, total.orders, total.fills});
        ++daily_rows_;
        orders_count_ += total.orders;
        fills_count_ += total.fills;
        if (!events_) return;
        for (const auto& order : book.orders()) {
            const auto& o = order.intent;
            orders_->append({account, scenario, date, Text{day.codes[o.stock]}, order.id, o.reason,
                o.horizon.empty() ? Cell{} : Cell{o.horizon}, o.side, o.decision, o.arrival, o.end,
                o.snapshot_clock ? Cell{*o.snapshot_clock} : Cell{}, o.reference, finite_cell(o.min_price),
                finite_cell(o.max_price), o.budget, o.planned, order.admitted, order.filled,
                order.amount.value, order.commission.value, order.duty.value});
        }
        for (const auto& e : book.events()) {
            const auto evidence = [&e](Row FillEvidence::*field) -> Cell {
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
                evidence(&FillEvidence::released)});
        }
        events_count_ += static_cast<Row>(book.events().size());
        for (std::size_t i = 0; i < day.codes.size(); ++i) {
            const auto& p = book.position(i);
            positions_->append({account, scenario, date, Text{day.codes[i]}, day.prices[i].member, p.factor,
                                finite_cell(day.prices[i].close / p.factor), p.old.value, p.locked.value});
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
    std::optional<TableWriter> events_, orders_, positions_;
    Row daily_rows_ = 0, events_count_ = 0, orders_count_ = 0, positions_count_ = 0, fills_count_ = 0;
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
        positive(price.limit_up) ? price.limit_up : std::numeric_limits<double>::infinity(), reason, horizon, quote.clock};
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

void rebalance(const DayInput& day, AccountBook& account, Matcher& matcher) {
    const auto& config = account.config();
    const auto clock = config.base_decision_ns;
    Sum normalization;
    for (const auto& p : day.prices) if (!p.retired) normalization.add(p.weight);
    require(positive(normalization.value), "Missing positive base weights");
    const auto allocation = config.capital * (config.stock_pct / 100.);
    for (Row side : {-1, 1}) {
        for (std::size_t stock = 0; stock < day.prices.size(); ++stock) {
            const auto& p = day.prices[stock];
            if (!p.executable || p.retired) continue;
            const auto& position = account.position(stock);
            if (p.weight == 0. && position.old.value + position.locked.value == 0.) continue;
            const auto quote = decision_quote(day, stock, clock);
            require(positive(quote.reference), "Missing PIT reference for base rebalance");
            const double gross = allocation * (p.weight / normalization.value);
            const double target = gross / (quote.reference * (1. + buy_fee));
            const double gap = target - position.old.value - position.locked.value;
            if (gap * static_cast<double>(side) < 1.) continue;
            auto order = order_intent(p, config.execution, stock, side, clock, quote, "base");
            order.planned = shares_floor(std::abs(gap));
            if (side == 1) order.budget = gap * (quote.reference * (1. + buy_fee));
            matcher.submit(order);
        }
    }
}

void decide(const DayInput& day, std::span<const Signal> signals, AccountBook& account, Matcher& matcher) {
    const auto eligible = [&day](const Signal& signal) {
        const auto& price = day.prices[signal.stock];
        return price.executable && !price.retired;
    };
    const auto buys = std::count_if(signals.begin(), signals.end(), [&](const Signal& signal) {
        return signal.role == Role::entry && eligible(signal);
    });
    const double budget = buys ? account.available() / static_cast<double>(buys) : 0.;
    for (const auto& signal : signals) {
        if (!eligible(signal) || signal.role == Role::gate) continue;
        const Row side = signal.role == Role::entry ? 1 : -1;
        const auto quote = decision_quote(day, signal.stock, signal.decision_ns);
        auto order = order_intent(day.prices[signal.stock], account.config().execution, signal.stock, side,
                                  signal.decision_ns, quote, side == 1 ? "entry" : "exit", signal.horizon,
                                  signal.limit_price);
        order.budget = side == 1 ? budget : 0.;
        order.planned = side == 1 ? shares_floor(budget / ((1. + buy_fee) * quote.reference) + 1e-9)
                                 : account.sellable(signal.stock);
        matcher.submit(order);
    }
}

DailyBalance process_day(const DayInput& day, AccountBook& account, bool first) {
    account.start(day);
    Matcher matcher(day.market, account);
    const auto& config = account.config();
    require(!first || config.stock_pct == 0. || day.rebalance, "First price day must initialize a nonzero base target");
    bool base_pending = day.rebalance && config.stock_pct > 0.;
    auto run_base = [&] {
        matcher.advance(config.base_decision_ns);
        rebalance(day, account, matcher);
        base_pending = false;
    };
    const std::span<const Signal> signals(day.signals);
    for (std::size_t offset = 0; offset < signals.size();) {
        const auto clock = signals[offset].decision_ns;
        auto end = offset + 1;
        while (end < signals.size() && signals[end].decision_ns == clock) ++end;
        if (base_pending && config.base_decision_ns <= clock) run_base();
        matcher.advance(clock);
        decide(day, signals.subspan(offset, end - offset), account, matcher);
        offset = end;
    }
    if (base_pending) run_base();
    matcher.advance(day_ns);
    return account.settle(day);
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
    v2::Output out(output, strategy.emit_events);
    Row days = 0, ticks = 0, signals = 0;
    while (auto day = reader.next()) {
        const bool first = days++ == 0;
        signals += static_cast<Row>(day->signals.size());
        ticks += day->market.snapshot_count();
        const auto persist = [&](std::size_t i, const DailyBalance& balance) {
            out.append(accounts[i], *day, balance);
            accounts[i].discard_journal();
        };
        for (std::size_t offset = 0; offset < accounts.size();) {
            const auto count = std::min(strategy.workers, accounts.size() - offset);
            if (count == 1) persist(offset, process_day(*day, accounts[offset], first));
            else {
                std::vector<std::future<DailyBalance>> results;
                results.reserve(count);
                for (std::size_t i = offset; i < offset + count; ++i)
                    results.push_back(std::async(std::launch::async, [&, i] { return process_day(*day, accounts[i], first); }));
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
