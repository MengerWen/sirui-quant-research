#include "matcher.hpp"

#include <fstream>
#include <iostream>
#include <set>

namespace {
using namespace n04;
using namespace n04::v2;
constexpr Row cutoff = 100 * second;
constexpr Text first = "2026-10-26", second_day = "2026-10-27", third = "2026-10-28";

void near(double actual, double expected, Text message) {
    require(std::isfinite(actual) && std::abs(actual - expected) <= 2e-6, message);
}

template<class Callable>
void reject(Text message, Callable call) {
    try {
        call();
    } catch (const std::invalid_argument& error) {
        require(Text{error.what()}.find(message) != Text::npos, error.what());
        return;
    }
    throw std::runtime_error("Expected rejection: " + std::string(message));
}

MarketTick tick(Row offset, Row left, Row volume, double vwap, std::size_t levels = 5, Row displayed = 20) {
    MarketTick result{{cutoff + offset * second, 10., {}}, {cutoff + left * second, volume, vwap}};
    result.quote.book.levels = levels;
    for (std::size_t i = 0; i < levels; ++i) {
        const auto gap = static_cast<double>(i + 1) * .01;
        result.quote.book.bids[i] = {10. - gap, displayed};
        result.quote.book.asks[i] = {10. + gap, displayed};
    }
    return result;
}

DayInput one_stock() {
    return {std::string(first), {"A"}, {{1., 10., 10., 10., n04::nan, n04::nan, n04::nan, n04::nan,
            true, true, false}}, {}, {}, false};
}

OrderIntent intent(Row time = cutoff, Row end = cutoff + 8 * second, double max_price = 11.) {
    return {0, 1, time, time + second, end, 100, 10., 1100., 0., max_price, "entry", "a", {}};
}

void compare_execution_prices() {
    auto day = one_stock();
    day.market = MarketDay({{tick(-1, -1, 0, n04::nan), tick(0, -1, 5000, 10.), tick(1, 0, 5000, 10.),
        tick(2, 1, 1500, 10.), tick(3, 2, 10, 9.99), tick(4, 3, 1500, 9.99)}});
    require(day.market.before(0, cutoff)->clock == cutoff - second, "Decision observed same-time market quote");
    require(day.market.before(0, cutoff - second) == nullptr, "Decision invented prior quote");
    for (const Row time : {cutoff, cutoff + 1}) {
        reject("PIT violation", [&] { checked_prior(Snapshot{time, 10., {}}, cutoff); });
        reject("PIT violation", [&] { SettledLabel{.01, time}.before(cutoff); });
    }
    near(SettledLabel{.01, cutoff - 1}.before(cutoff), .01, "Prior label accepted");
    require(tape_bucket(0, 9 * second, 10., 10., 10., 100.).volume == 10 &&
            tape_bucket(0, 9 * second + 1, 10., 10., 10., 100.).volume == 0 &&
            tape_bucket(0, second, 10., 10., 10., 121.).volume == 0 &&
            tape_bucket(0, second, 10., 10., 10., 79.).volume == 0, "Tape discontinuity or anomaly filter");

    AccountConfig config;
    config.capital = 1100.;
    config.execution.slice_ns = 8 * second;
    std::vector<double> prices;
    for (const auto scenario : {Scenario::pessimistic_sweep, Scenario::neutral_vwap, Scenario::optimistic_queue}) {
        AccountBook account(config, scenario, true);
        account.start(day);
        Matcher matcher(day.market, account);
        matcher.advance(cutoff);
        matcher.submit(intent());
        matcher.advance(cutoff + 2 * second);
        require(account.order(0).filled == 0, "Used same-time fill or pre-arrival tape");
        matcher.advance(day_ns);
        require(account.order(0).filled == 100, "Common-volume price comparison requires full fills");
        const auto& order = account.order(0);
        prices.push_back(order.amount.value / 100.);
        const auto daily = account.settle(day);
        near(daily.cash + order.amount.value + order.commission.value, config.capital, "Buy cash conservation");
        near(daily.locked, 100., "Bought shares must be locked");
        near(daily.old, 0., "Bought shares cannot be sold the same day");
        near(daily.duty, 0., "Buy charged stamp duty");
        if (scenario == Scenario::optimistic_queue) {
            const auto& fill = account.events().at(1);
            require(fill.clock == cutoff + 4 * second && fill.evidence && fill.evidence->queue_ahead == 10 &&
                    fill.evidence->queue_cleared == 10 && fill.evidence->queue_ready_ns == cutoff + second &&
                    fill.evidence->queue_volume_before == 1490, "Queue filled before displayed head cleared");
        }
    }
    near(prices[0], 10.03, "Five-level sweep uses prices of levels consumed");
    near(prices[1], 10., "Neutral uses bucket VWAP");
    near(prices[2], 9.99, "Optimistic fills at own resting quote");
    require(prices[0] > prices[1] && prices[1] > prices[2], "Common-volume price monotonicity");
}

void shared_depth_and_limits() {
    auto day = one_stock();
    day.market = MarketDay({{tick(1, 1, 0, n04::nan, 10), tick(2, 1, 600, 10., 10), tick(3, 2, 3000, 10., 10),
        tick(4, 3, 3000, 10., 10), tick(13, 4, 3000, 10., 10)}});
    AccountConfig config;
    config.capital = 2200.;
    config.execution.slice_ns = 20 * second;
    AccountBook account(config, Scenario::pessimistic_sweep, true);
    account.start(day);
    Matcher matcher(day.market, account);
    matcher.advance(cutoff);
    matcher.submit(intent(cutoff, cutoff + 15 * second));
    matcher.submit(intent(cutoff, cutoff + 15 * second, 10.07));
    matcher.advance(cutoff + 3 * second);
    require(account.order(0).filled == 60 && account.order(1).filled == 0, "Orders did not share per-bucket tape");
    matcher.advance(cutoff + 5 * second);
    require(account.order(0).filled == 100 && account.order(1).filled == 40, "Sweep reused depleted levels or exceeded limit");
    matcher.advance(day_ns);
    require(account.order(1).filled == 40, "Unchanged depth reappeared after a nine-second interval");
    for (const auto& e : account.events())
        if (e.kind == "fill" && e.order_id == 2) require(e.price <= 10.07, "Sweep exceeded order limit");
    account.settle(day);

    day.market = MarketDay({{tick(1, 1, 0, n04::nan, 1), tick(2, 1, 2500, 10., 1), tick(3, 2, 2500, 10., 1, 25),
                             tick(13, 13, 0, n04::nan, 1, 25), tick(14, 13, 2500, 10., 1, 25)}});
    AccountBook refreshes(config, Scenario::pessimistic_sweep, true);
    refreshes.start(day);
    Matcher refresh_matcher(day.market, refreshes);
    refresh_matcher.advance(cutoff);
    refresh_matcher.submit(intent(cutoff, cutoff + 16 * second));
    refresh_matcher.advance(day_ns);
    require(refreshes.order(0).filled == 50, "Depth should increase by marginal size and reset after a >9s gap");

    day.market = MarketDay({{tick(1, 1, 0, n04::nan), tick(2, 1, 2500, 10.), tick(3, 2, 2500, 9.99)}});
    for (const auto scenario : {Scenario::neutral_vwap, Scenario::optimistic_queue}) {
        AccountBook bounded(config, scenario, true);
        bounded.start(day);
        Matcher limit_matcher(day.market, bounded);
        limit_matcher.advance(cutoff);
        limit_matcher.submit(intent(cutoff, cutoff + 8 * second, 9.98));
        limit_matcher.advance(day_ns);
        require(bounded.order(0).filled == 0, "VWAP or passive trade breached limit");
        bounded.settle(day);
    }
}

void discounted_sweep_depth() {
    auto first_book = tick(1, 1, 0, n04::nan, 2, 41);
    first_book.quote.book.asks[1].displayed = 101;
    auto initial_fill = first_book;
    initial_fill.quote.clock = cutoff + 2 * second;
    initial_fill.tape = {cutoff + second, 300, 10.};
    auto shrink = tick(3, 2, 0, n04::nan, 2, 31);
    shrink.quote.book.asks[1].displayed = 61;
    auto grow = tick(4, 3, 70, 10., 2, 45);
    grow.quote.book.asks[1].displayed = 61;
    auto migrate = tick(5, 4, 2000, 10., 3);
    migrate.quote.book.asks[0] = {10.005, 1};
    migrate.quote.book.asks[1] = grow.quote.book.asks[0];
    migrate.quote.book.asks[2] = grow.quote.book.asks[1];
    auto grow_migrated = migrate;
    grow_migrated.quote.clock = cutoff + 6 * second;
    grow_migrated.quote.book.asks[1].displayed = 57;
    grow_migrated.tape.left = cutoff + 5 * second;
    auto gap = grow_migrated;
    gap.quote.clock = cutoff + 17 * second;
    gap.tape = {gap.quote.clock, 0, n04::nan};
    auto after_gap = gap;
    after_gap.quote.clock = cutoff + 18 * second;
    after_gap.tape = {gap.quote.clock, 2000, 10.};
    auto day = one_stock();
    day.market = MarketDay({{first_book, initial_fill, shrink, grow, migrate, grow_migrated, gap, after_gap}});

    struct Fill { Row offset, level, shares, depth, displayed; };
    for (const double fraction : {.5, .3}) {
        AccountConfig config;
        config.capital = 2500.;
        config.execution.slice_ns = 30 * second;
        config.execution.level_depth_fraction = fraction;
        AccountBook account(config, Scenario::pessimistic_sweep, true);
        account.start(day);
        Matcher matcher(day.market, account);
        matcher.advance(cutoff);
        auto order = intent(cutoff, cutoff + 20 * second);
        order.planned = 200;
        order.budget = 2300.;
        matcher.submit(order);
        matcher.advance(day_ns);
        const auto expected = fraction == .5 ?
            std::vector<Fill>{{2, 1, 20, 20, 41}, {2, 2, 10, 50, 101}, {4, 1, 7, 7, 45},
                {5, 3, 30, 30, 61}, {6, 2, 6, 6, 57}, {18, 2, 28, 28, 57}, {18, 3, 30, 30, 61}} :
            std::vector<Fill>{{2, 1, 12, 12, 41}, {2, 2, 18, 30, 101}, {4, 1, 4, 4, 45},
                {4, 2, 3, 12, 61}, {5, 3, 9, 9, 61}, {6, 2, 4, 4, 57},
                {18, 2, 17, 17, 57}, {18, 3, 18, 18, 61}};
        std::size_t i = 0;
        for (const auto& event : account.events()) {
            if (event.kind != "fill") continue;
            const auto& fill = expected.at(i++);
            const auto& evidence = event.evidence.value();
            require(event.clock == cutoff + fill.offset * second && event.shares == fill.shares &&
                evidence.level == fill.level && evidence.depth_before == fill.depth && evidence.displayed == fill.displayed,
                "Incorrect discounted sweep, same-price refresh, rank migration or gap reset");
        }
        require(i == expected.size(), "Missing discounted sweep fills");
        account.settle(day);
    }
}

void shared_passive_level() {
    auto day = one_stock();
    day.market = MarketDay({{tick(1, 1, 0, n04::nan, 5, 25), tick(2, 1, 65, 9.94, 5, 25),
                             tick(3, 2, 200, 9.94, 5, 25)}});
    AccountConfig config;
    config.capital = 2200.;
    config.execution.participation = 1.;
    config.execution.slice_ns = 8 * second;
    config.execution.queue_level = 5;
    AccountBook account(config, Scenario::optimistic_queue, true);
    account.start(day);
    Matcher matcher(day.market, account);
    matcher.advance(cutoff);
    matcher.submit(intent());
    matcher.submit(intent());
    matcher.advance(cutoff + 3 * second);
    require(account.order(0).filled == 40 && account.order(1).filled == 0, "Compatible volume or queue priority reused");
    matcher.advance(day_ns);
    require(account.order(0).filled == 100 && account.order(1).filled == 100, "Shared passive queue did not finish");
    for (const auto& event : account.events()) {
        if (!event.evidence) continue;
        require(event.evidence->level == 5, "Did not post at the configured level");
        near(event.price, 9.95, "Did not match at the fifth resting quote");
    }
    account.settle(day);
}

void recycle_partial_sale() {
    auto day = one_stock();
    day.codes.emplace_back("B");
    day.prices.push_back(day.prices.front());
    day.market = MarketDay({{tick(1, 1, 0, n04::nan), tick(2, 1, 1500, 10.)}, {}});
    AccountConfig config;
    config.capital = 1055.;
    AccountBook account(config, Scenario::neutral_vwap, true);
    account.start(day);
    {
        Matcher matcher(day.market, account);
        matcher.advance(cutoff);
        matcher.submit(intent());
        matcher.advance(day_ns);
        const auto balance = account.settle(day);
        near(balance.locked, 100., "Entry failed before partial-sale test");
        near(balance.cash, 54.91, "First day's cash was not preserved");
    }

    day.date = second_day;
    day.prices[0].factor = 2.;
    day.market = MarketDay({{tick(1, 1, 0, n04::nan), tick(2, 1, 1000, 10.)},
                            {tick(4, 4, 0, n04::nan), tick(5, 4, 1500, 10.)}});
    account.start(day);
    near(account.available(), 54.91, "Cross-day cash changed during stock unlock");
    Matcher matcher(day.market, account);
    matcher.advance(cutoff);
    auto sell = intent();
    sell.side = -1;
    sell.planned = 200;
    sell.reason = "exit";
    matcher.submit(sell);
    matcher.advance(cutoff + 2 * second);
    near(account.available(), 54.91, "Sell fill at decision time was visible too early");
    matcher.advance(cutoff + 2 * second + 1);
    const auto& open_sale = account.order(0);
    require(open_sale.filled == 100 && open_sale.remaining == 100 && !open_sale.closed && account.position(0).held == 100,
            "Expected partial sell with 100 old shares still reserved");
    near(account.available(), 1054.32, "Partial sale proceeds were not credited immediately");
    auto buy = intent(cutoff + 2 * second + 1);
    buy.stock = 1;
    buy.budget = account.available();
    matcher.submit(buy);
    matcher.advance(day_ns);
    require(account.order(1).filled == 100 && account.sellable(0) == 100 && account.sellable(1) == 0,
            "Partial-sale proceeds or share releases do not reconcile");
    const auto balance = account.settle(day);
    near(balance.cash, 54.23, "Net amount after both legs");
    near(balance.commission, .27, "Cumulative commission");
    near(balance.duty, .5, "Cumulative stamp duty");
}

Json record(const fs::path& path) {
    return {{"path", path_text(path.filename())}, {"bytes", fs::file_size(path)}, {"sha256", sha256(path)}};
}

void json_to(const fs::path& path, const Json& doc) {
    std::ofstream file(path, std::ios::binary);
    file << doc.dump() << '\n';
    file.close();
    require(file.good(), "Cannot write test JSON");
}

void grow_shard(const fs::path& path) {
    // Move a valid footer past the v1 envelope, keeping all column-chunk offsets intact.
    std::fstream file(path, std::ios::binary | std::ios::in | std::ios::out);
    std::array<unsigned char, 8> ending{};
    file.seekg(-8, std::ios::end);
    file.read(reinterpret_cast<char*>(ending.data()), 8);
    const auto bytes = static_cast<std::streamoff>(ending[0]) + (static_cast<std::streamoff>(ending[1]) << 8) +
        (static_cast<std::streamoff>(ending[2]) << 16) + (static_cast<std::streamoff>(ending[3]) << 24) + 8;
    std::vector<char> footer(static_cast<std::size_t>(bytes));
    file.seekg(-bytes, std::ios::end);
    file.read(footer.data(), bytes);
    file.seekp((256LL << 20) + 1);
    file.write(footer.data(), bytes);
    file.close();
    require(file.good(), "Cannot extend Parquet fixture");
}

void write_market_day(TableWriter& market, Text date, std::size_t levels, bool adjusted, bool trade, Text only = {}) {
    for (const Text code : {"A", "B"}) {
        if (!only.empty() && code != only) continue;
        const bool sell = code == "A" && adjusted;
        const double mid = sell ? 6.67 : 10.;
        double turnover = 0.;
        Row volume = 0;
        for (Row offset = -1; offset <= 11; ++offset) {
            double vwap = mid;
            if (offset == 3) vwap = sell ? mid + .012 : mid - .012;
            if (offset >= 6 && code == "B") vwap = mid - .012;
            if (trade) {
                volume += 1500;
                turnover += 1500. * vwap;
            }
            // The B quote at the second decision may trade later but cannot price the decision.
            const auto last = code == "B" && adjusted && offset == 4 ? 20. : mid;
            std::vector<Cell> fields{date, code, cutoff + offset * second, last, volume, turnover};
            for (std::size_t i = 1; i <= levels; ++i) {
                const auto gap = static_cast<double>(i) * .01;
                fields.insert(fields.end(), {mid - gap, Row{30}, mid + gap, Row{30}});
            }
            market.append(fields);
        }
    }
}

std::string market_schema(std::size_t levels) {
    std::string columns = "s:date s:code i:clock f:last_price i:total_volume f:total_turnover";
    for (std::size_t i = 1; i <= levels; ++i) {
        const auto level = std::to_string(i);
        columns += " f:bid_price_" + level + " i:bid_qty_" + level + " f:ask_price_" + level + " i:ask_qty_" + level;
    }
    return columns;
}

void shard(const fs::path& path, Text date, std::size_t levels, bool adjusted, bool trade, Text only = {}) {
    TableWriter market(path, market_schema(levels), 5);
    write_market_day(market, date, levels, adjusted, trade, only);
    market.close();
}

void fixture(const fs::path& root, Text mode) {
    fs::create_directories(root);
    TableWriter prices(root / "days.parquet", "s:date s:code f:factor f:open f:close f:prev_close f:weight f:reference"
        " b:executable b:member b:retired f:limit_up f:limit_down", 3);
    for (Text day : {first, second_day, third}) {
        for (Text code : {"A", "B"}) {
            const bool retired = day == third && code == "B";
            const double factor = code == "A" && day != first ? 1.5 : retired ? 2. : 1.;
            const Cell weight = mode == "base" && day == first ? Cell{code == "A" ? 1. : 0.} : Cell{};
            prices.append({day, code, factor, 10., 10., code == "A" && day != first ? 6.67 : 10.,
                           weight, 10., !retired, !retired, retired, 25., 4.});
        }
    }
    prices.close();
    TableWriter signals(root / "signals.parquet", "s:date i:decision_ns s:code s:horizon_id s:role f:score f:alpha_bp"
        " f:gate_prob f:settled_return i:label_available_at_ns i:snapshot_clock f:limit_price", 2);
    const Row label = mode == "label-equal" ? cutoff : mode == "label-future" ? cutoff + 1 : cutoff - 1;
    const Row snapshot = mode == "clock-equal" ? cutoff : mode == "clock-future" ? cutoff + 1 : cutoff - second;
    signals.append({first, cutoff, Text{"A"}, Text{"m1"}, Text{"entry"}, 1., 20., Cell{}, .001, label, snapshot, Cell{}});
    signals.append({first, cutoff, Text{"A"}, Text{"m1"}, Text{"gate"}, .8, Cell{}, .8, Cell{}, Cell{}, Cell{}, Cell{}});
    signals.append({first, cutoff + 4 * second, Text{"A"}, Text{"m1"}, Text{"exit"}, 2., Cell{}, Cell{}, Cell{}, Cell{}, Cell{}, Cell{}});
    signals.append({second_day, cutoff, Text{"A"}, Text{"m1"}, Text{"exit"}, 2., Cell{}, Cell{}, Cell{}, Cell{}, Cell{}, Cell{}});
    signals.append({second_day, cutoff + 4 * second, Text{"B"}, Text{"m2"}, Text{"entry"}, 3., Cell{}, Cell{},
                    Cell{}, Cell{}, cutoff + 3 * second, Cell{}});
    signals.close();

    Json shards = Json::array();
    if (mode == "single") {
        const auto path = root / "single.parquet";
        TableWriter market(path, market_schema(10), 5);
        write_market_day(market, first, 10, false, true);
        write_market_day(market, second_day, 10, true, true);
        write_market_day(market, third, 10, true, false);
        market.close();
        shards.push_back(record(path));
    } else {
        shard(root / "day-a.parquet", first, 5, false, true);
        TableWriter month(root / "month-b.parquet", market_schema(10), 5);
        write_market_day(month, second_day, 10, true, true);
        write_market_day(month, third, 10, true, false, "A");
        month.close();
        shard(root / "day-c.parquet", third, 1, true, false, "B");
        if (mode == "large") grow_shard(root / "day-c.parquet");
        for (const auto* file : {"day-a.parquet", "month-b.parquet", "day-c.parquet"}) shards.push_back(record(root / file));
    }
    for (const Text extra : {"regime", "futures"}) {
        TableWriter file(root / (std::string(extra) + ".parquet"), "s:date");
        file.close();
    }

    json_to(root / "manifest.json", {{"schema", "n04-six-axis-input-v2"}, {"artifacts", {
        {"days", record(root / "days.parquet")}, {"signals", record(root / "signals.parquet")},
        {"regime", record(root / "regime.parquet")}, {"futures", record(root / "futures.parquet")}}},
        {"market_shards", std::move(shards)}});
    Json settings{{"accounts", Json::array({Json{{"id", "cash"}, {"capital", 1055.}}})},
        {"execution", {{"participation", .50}, {"window_ns", 6 * second}, {"slice_ns", 6 * second}}}};
    if (mode == "base") {
        settings["accounts"][0]["stock_pct"] = 100.;
        settings["accounts"][0]["base_decision_ns"] = cutoff;
    }
    json_to(root / "config.json", settings);
    auto serial = settings;
    serial["workers"] = 1;
    json_to(root / "serial.json", serial);
    serial["emit_events"] = "summary_only";
    json_to(root / "summary.json", serial);
}

Rows rows(const fs::path& path) { return Rows(checked(checked(open_table(path)->ReadTable())->CombineChunks())); }

struct JournalCheck {
    Sum cash{1055.}, reserve, fee, commission, duty;
    std::map<Text, std::array<Sum, 3>> positions;
    Row sequence = 0, clock = 0;
    Text date;
};

void check_outputs(const fs::path& output, bool with_base) {
    std::ifstream receipt_file(output / "receipt.json", std::ios::binary);
    const auto receipt = Json::parse(receipt_file);
    require(receipt.at("schema") == "n04-six-axis-receipt-v2" && receipt.at("days") == 3 &&
            receipt.at("market_rows") == 78 && receipt.at("signals") == 5 && receipt.at("account_days") == 9,
            "Incorrect v2 receipt counts");
    for (const auto& [key, entry] : receipt.at("artifacts").items()) {
        const auto path = output / (key + ".parquet");
        require(entry.at("sha256") == sha256(path) && entry.at("bytes") == fs::file_size(path), "Artifact identity mismatch");
    }
    const auto orders = rows(output / "orders.parquet"), events = rows(output / "events.parquet"),
        daily = rows(output / "daily.parquet"), positions = rows(output / "positions.parquet");
    require(orders.size == (with_base ? 15 : 12) && daily.size == 9 && positions.size == 18, "Unexpected v2 output row counts");
    using Key = std::pair<Text, Row>;
    std::map<Key, Row> parents;
    std::map<Key, Row> totals;
    for (Row row = 0; row < orders.size; ++row) {
        const auto scenario = orders.text("scenario", row);
        const auto code = orders.text("code", row);
        const auto date = orders.text("date", row);
        require(parents.emplace(Key{scenario, orders.integer("order_id", row)}, row).second, "Duplicate v2 order");
        if (date == first) {
            const auto reason = orders.text("reason", row);
            const bool fills = reason == (with_base ? "base" : "entry");
            require(orders.integer("filled", row) == (fills ? 100 : 0), "First-day T+1 or base priority outcome wrong");
        } else if (code == "A") {
            require(orders.integer("admitted", row) == 150 && orders.integer("filled", row) == 150,
                    "Adjusted odd-lot position did not unlock and sell");
        } else {
            require(orders.integer("admitted", row) == 100 && orders.integer("filled", row) == 100 &&
                    orders.integer("snapshot_clock", row) == cutoff + 3 * second,
                    "Sell proceeds not available at the later cutoff or same-time quote leaked");
            near(orders.number("reference", row), 10., "Later decision used a future quote");
        }
    }
    std::map<Text, JournalCheck> journals;
    std::map<std::tuple<Text, Text, Text, Row>, Row> tape;
    std::set<std::pair<Text, Text>> lifecycle;
    for (Row row = 0; row < events.size; ++row) {
        const auto scenario = events.text("scenario", row), date = events.text("date", row),
            code = events.text("code", row), kind = events.text("event", row);
        const auto clock = events.integer("clock_ns", row);
        auto& j = journals[scenario];
        require(events.integer("sequence", row) == ++j.sequence &&
                (j.date < date || (j.date == date && j.clock <= clock)), "Event clock or sequence out of order");
        j.date = date;
        j.clock = clock;
        j.cash.add(events.number("cash_delta", row));
        j.reserve.add(events.number("reserve_delta", row));
        j.fee.add(events.number("fee_hold_delta", row));
        near(j.cash.value, events.number("cash_after", row), "Cash journal failed");
        near(j.reserve.value, events.number("reserved_after", row), "Principal reservation failed");
        near(j.fee.value, events.number("fee_held_after", row), "Fee reservation failed");
        near(std::max(0., j.cash.value - j.reserve.value - j.fee.value), events.number("available_after", row),
            "Available cash does not reconcile");
        auto& state = j.positions[code];
        constexpr std::array delta{"old_delta", "locked_delta", "sell_hold_delta"};
        constexpr std::array balance{"old_after", "locked_after", "sell_held_after"};
        for (std::size_t i = 0; i < state.size(); ++i) {
            state[i].add(events.number(delta[i], row));
            near(state[i].value, events.number(balance[i], row), "Stock journal failed");
        }
        if (kind == "corporate_action" || kind == "unlock" || kind == "retire") lifecycle.emplace(scenario, kind);
        if (kind != "fill") continue;
        const Key key{scenario, events.integer("order_id", row)};
        const auto parent = parents.at(key);
        const auto shares = events.integer("shares", row);
        const auto price = events.number("price", row);
        const auto side = orders.integer("side", parent);
        const auto amount = static_cast<double>(shares) * price;
        near(amount, events.number("amount", row), "Price/quantity not conserved");
        near(amount * buy_fee, events.number("commission", row), "Commission rate mismatch");
        near(side > 0 ? 0. : amount * stamp_duty, events.number("stamp_duty", row), "Stamp duty rate mismatch");
        near(-static_cast<double>(side) * amount - events.number("commission", row) - events.number("stamp_duty", row),
             events.number("cash_delta", row), "Fill cash conservation");
        j.commission.add(events.number("commission", row));
        j.duty.add(events.number("stamp_duty", row));
        totals[key] += shares;
        auto& used = tape[{scenario, date, code, clock}];
        const auto tape_cap = events.integer("tape_cap", row);
        require(tape_cap - used == events.integer("tape_before", row), "Tape reused within a scenario");
        used += shares;
        require(used <= tape_cap && events.integer("tape_left_ns", row) >= orders.integer("arrival_ns", parent) &&
                clock < orders.integer("end_ns", parent), "Shared tape or execution window exceeded");
    }
    require(lifecycle.size() == 9, "Corporate actions, T+1 unlock or retirement missing");
    for (const auto& [key, parent] : parents) require(totals[key] == orders.integer("filled", parent), "Order fills do not reconcile");
    for (Row row = 0; row < daily.size; ++row) {
        if (daily.text("date", row) != third) continue;
        const auto& j = journals.at(daily.text("scenario", row));
        near(daily.number("cash", row), j.cash.value, "Final cash differs from fills");
        near(daily.number("commission_to_date", row), j.commission.value, "Final commission differs from fills");
        near(daily.number("stamp_duty_to_date", row), j.duty.value, "Final duty differs from fills");
        near(daily.number("holding_value", row), 0., "Retired or sold position remains");
    }
}

void check_stream(const fs::path& root) {
    std::ifstream manifest(root / "manifest.json", std::ios::binary);
    const auto files = parse_manifest(Json::parse(manifest), root);
    DayStreamReader reader(files);
    const auto a = reader.next();
    const auto* five = a ? a->market.before(0, day_ns - 1) : nullptr;
    require(five && a->date == first && five->book.levels == 5 && a->market.snapshot_count() == 26 &&
            a->signals.size() == 3, "Five-level shard failed across multiple row groups");
    const auto b = reader.next();
    const auto* ten = b ? b->market.before(0, day_ns - 1) : nullptr;
    require(ten && b->date == second_day && ten->book.levels == 10 && ten->book.asks[9].displayed == 30,
            "Ten-level shard failed");
    const auto c = reader.next();
    const auto* month_end = c ? c->market.before(0, day_ns - 1) : nullptr;
    const auto* one = c ? c->market.before(1, day_ns - 1) : nullptr;
    require(month_end && one && c->date == third && month_end->book.levels == 10 && one->book.levels == 1 &&
            !reader.next(), "Trading day did not span shards or EOF failed");
}
}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv)
#else
int main(int argc, char** argv)
#endif
{
    try {
        const auto action = argc > 1 ? path_text(argv[1]) : "";
        if (action == "matcher" && argc == 2) {
            compare_execution_prices();
            shared_depth_and_limits();
            shared_passive_level();
            recycle_partial_sale();
        } else if (action == "sweep-depth" && argc == 2) discounted_sweep_depth();
        else if (action == "make" && argc == 4) fixture(argv[2], path_text(argv[3]));
        else if ((action == "check" || action == "check-base") && argc == 3) check_outputs(argv[2], action == "check-base");
        else if (action == "stream" && argc == 3) check_stream(argv[2]);
        else throw std::invalid_argument("Unknown test action");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
