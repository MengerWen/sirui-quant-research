#include "replay.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <iterator>
#include <set>
#include <tuple>

namespace n04 {
namespace {
constexpr double tolerance = 2e-6;
using AccountDay = std::pair<Text, Text>;
using OrderKey = std::pair<Text, Row>;

void near(double actual, double expected, const char* message) {
    require(std::isfinite(actual) && std::isfinite(expected) && std::abs(actual - expected) <= tolerance, message);
}

Rows read_rows(const fs::path& path) {
    return Rows(checked(checked(open_table(path)->ReadTable())->CombineChunks()));
}

constexpr std::array position_columns = {"held_value", "old", "locked", "active_carry", "passive_carry",
    "round_trip_shares", "round_trip_yuan"};
constexpr std::array daily_columns = {"holding_value", "sellable_shares", "locked_shares", "active_carry_shares",
    "passive_carry_shares", "round_trip_shares", "round_trip_yuan"};

using PositionTotals = std::array<Sum, position_columns.size()>;

struct StockJournal {
    std::array<Sum, 3> quantities;
    std::map<Text, std::array<double, 2>> closing;
};
using InventoryJournal = std::map<std::pair<Text, Text>, StockJournal>;

auto verify_positions(const fs::path& path, const InventoryJournal& inventory, Json& audit) {
    auto reader = open_table(path);
    std::map<std::pair<std::string, std::string>, PositionTotals> totals;
    Row stock_days = 0, held_without_score = 0, held_outside_pool = 0;
    for (int group = 0; group < reader->num_row_groups(); ++group) {
        Rows positions(checked(checked(reader->ReadRowGroup(group))->CombineChunks()));
        std::set<std::tuple<Text, Text, Text>> seen;
        std::map<AccountDay, PositionTotals> group_totals;
        for (Row row = 0; row < positions.size; ++row) {
            const auto day = positions.day(row);
            const auto code = positions.text("code", row);
            require(seen.emplace(day.first, day.second, code).second, "Duplicate stock-day");
            const double old = positions.number("old", row), locked = positions.number("locked", row);
            std::array<double, 2> expected{};
            if (const auto stock = inventory.find({day.first, code}); stock != inventory.end()) {
                const auto& close = stock->second.closing;
                const auto after = close.upper_bound(day.second);
                if (after != close.begin()) expected = std::prev(after)->second;
            }
            near(old, expected[0], "Daily old position differs from journal");
            near(locked, expected[1], "Daily locked position differs from journal");
            const double holding = old + locked;
            const double value = holding == 0 ? 0 : holding * positions.number("close", row);
            require(std::isfinite(value), "Missing close mark on held stock");
            require(positions.number("active_carry", row) + positions.number("passive_carry", row) <= holding + tolerance,
                "Carry quantity");
            near(positions.number("buy_plan_gap_yuan", row), positions.number("plan_buy_yuan", row)
                - positions.number("round_trip_yuan", row), "Buy plan gap");
            held_without_score += holding > 0 && positions.number("plan_buy_shares", row) == 0;
            held_outside_pool += holding > 0 && !positions.flag("member", row);
            auto& rollup = group_totals[day];
            rollup[0].add(value);
            for (std::size_t i = 1; i < rollup.size(); ++i)
                rollup[i].add(positions.number(position_columns[i], row, 0));
        }
        stock_days += positions.size;
        for (const auto& [day, rollup] : group_totals) {
            auto& overall = totals[{std::string(day.first), std::string(day.second)}];
            for (std::size_t i = 0; i < rollup.size(); ++i) overall[i].add(rollup[i].value);
        }
    }
    audit["stock_days"] = stock_days;
    audit["held_without_score_rows"] = held_without_score;
    audit["held_outside_pool_rows"] = held_outside_pool;
    return totals;
}

struct Order {
    Row row;
    Sum shares, amount, fee;
    Row remaining = 0;
    double funds = 0., fee_hold = 0.;
    bool submitted = false;
    bool released = false;
};

struct Journal {
    Row sequence = 0;
    std::pair<Text, std::int64_t> time;
    Sum cash, reserve, fee_hold;
};

Json reconcile(const Rows& events, const Rows& orders, const Rows& daily, const Rows& costs, const fs::path& positions_path) {
    Json audit = {{"events", events.size}, {"orders", orders.size}, {"account_days", daily.size}};
    std::map<OrderKey, Order> order_index;
    Row cash_bound = 0, old_bound = 0, market_residual = 0, no_counterparty = 0;
    for (Row row = 0; row < orders.size; ++row) {
        require(order_index.try_emplace(orders.order(row), Order{row, {}, {}, {}}).second, "Duplicate order IDs");
        const auto planned = orders.integer("planned", row), admitted = orders.integer("admitted", row);
        const auto shares = orders.integer("shares", row), cash = orders.integer("cash_shortfall", row);
        const auto old = orders.integer("old_shortfall", row);
        const auto side = orders.integer("side", row);
        require(side == -1 || side == 1, "Invalid order side");
        require(orders.number("reference", row) > 0., "Invalid order reference");
        require(planned >= admitted && admitted >= shares && shares >= 0, "Order sizing or overfill");
        require(orders.integer("unfilled", row) == planned - shares && cash >= 0 && old >= 0
            && planned - admitted - cash == old,
            "Order share shortfall");
        cash_bound += cash > 0 || orders.number("cash_clip_max", row) > 0;
        old_bound += old > 0;
        market_residual += orders.number("admitted_unfilled", row, 0) > 0;
        no_counterparty += orders.text("reason", row) != "base" && orders.number("counterparty", row) == 0;
    }

    struct EventIndex { Text account; Row sequence; Row row; };
    std::vector<EventIndex> sorted;
    sorted.reserve(events.size);
    for (Row row = 0; row < events.size; ++row)
        sorted.push_back({events.text("account", row), events.integer("sequence", row), row});
    std::sort(sorted.begin(), sorted.end(), [](const auto& a, const auto& b) {
        return std::tie(a.account, a.sequence) < std::tie(b.account, b.sequence);
    });

    std::map<Text, Journal> journals;
    std::map<AccountDay, Row> final_event;
    std::map<AccountDay, Sum> daily_fees;
    InventoryJournal inventory;
    std::map<AccountDay, std::array<Sum, 2>> inventory_changes;
    struct Tape {
        double shares = 0, limit = std::numeric_limits<double>::infinity();
        bool has_limit = false;
    };
    std::map<std::tuple<Text, Text, Text, std::int64_t>, Tape> tape;
    std::map<std::pair<Text, Row>, Row> cost_index;
    for (Row row = 0; row < costs.size; ++row)
        require(cost_index.try_emplace(std::pair{costs.text("account", row), costs.integer("sequence", row)}, row).second,
                "Duplicate fill cost evidence");
    std::map<AccountDay, std::array<Row, 2>> strategies;
    for (const auto& [key, order] : order_index) {
        if (orders.text("reason", order.row) == "base") continue;
        auto& totals = strategies[orders.day(order.row)];
        ++totals[0];
        totals[1] += orders.integer("shares", order.row) > 0;
    }
    Row fills = 0, market_fills = 0, unlocks = 0, corporate_actions = 0;
    for (const auto& indexed : sorted) {
        const auto row = indexed.row;
        const auto day = events.day(row);
        const auto clock = events.integer("clock_ns", row);
        const auto kind = events.text("event", row);
        auto& journal = journals[day.first];
        require(indexed.sequence == ++journal.sequence, "Broken journal sequence");
        const auto observed = std::pair{day.second, clock};
        require(clock >= 0 && clock < 86'400'000'000'000 && observed >= journal.time, "Journal time went backwards");
        journal.time = observed;
        journal.cash.add(events.number("cash_delta", row, 0));
        journal.reserve.add(events.number("reserve_delta", row, 0));
        journal.fee_hold.add(events.number("fee_hold_delta", row, 0));
        const double cash = events.number("cash_after", row), reserve = events.number("reserved_after", row);
        const double hold = events.number("fee_held_after", row);
        near(cash, capital + journal.cash.value, "Journal cash mismatch");
        near(reserve, journal.reserve.value, "Journal reserve mismatch");
        near(hold, journal.fee_hold.value, "Journal fee hold mismatch");
        near(events.number("available_after", row), cash - reserve - hold, "Available cash mismatch");
        require(std::min({cash, reserve, hold}) >= -tolerance, "Cash or cash hold went negative");
        if (kind == "decision") near(events.number("round_budget", row), events.number("available_after", row), "Decision budget");
        final_event[day] = row;

        if (events.present("code", row)) {
            auto& stock = inventory[{day.first, events.text("code", row)}];
            constexpr std::array changes = {"delta_old", "delta_locked", "sell_hold_delta"};
            constexpr std::array after = {"old_after", "locked_after", "sell_held_after"};
            for (std::size_t j = 0; j < stock.quantities.size(); ++j) {
                const auto delta = events.number(changes[j], row, 0);
                stock.quantities[j].add(delta);
                const auto amount = events.number(after[j], row);
                near(amount, stock.quantities[j].value, "Journal inventory mismatch");
                require(amount >= -tolerance, "Negative inventory or sell reservation");
                if (j < 2 && delta != 0.) {
                    inventory_changes[day][j].add(delta);
                    stock.closing[day.second] = {stock.quantities[0].value, stock.quantities[1].value};
                }
            }
            require(events.number("old_after", row) + tolerance >= events.number("sell_held_after", row),
                "Sell reservation exceeds old shares");
            if (kind == "unlock") {
                near(events.number("delta_locked", row), -events.number("delta_old", row), "Unlock share transfer");
                near(events.number("locked_after", row), 0, "Locked shares after unlock");
                ++unlocks;
            }
        }
        corporate_actions += kind == "corporate_action";
        if (kind != "submit" && kind != "release" && kind != "fill") continue;
        const auto key = events.order(row);
        const auto found = order_index.find(key);
        require(found != order_index.end(), "Event without matching order");
        auto& order = found->second;
        require(orders.day(order.row) == day && orders.text("code", order.row) == events.text("code", row),
                "Event and order identity differ");
        const auto side = orders.integer("side", order.row);
        if (kind != "fill") {
            if (kind == "submit") {
                require(!order.submitted && clock == orders.integer("start_ns", order.row), "Invalid order submit");
                near(events.number("planned_shares", row), orders.number("planned", order.row), "Submitted quantity");
                near(events.number("admitted_shares", row), orders.number("admitted", order.row), "Admitted quantity");
                near(events.number("planned_budget", row), orders.number("budget", order.row), "Submitted budget");
                order.remaining = orders.integer("admitted", order.row);
                order.funds = events.number("reserve_delta", row);
                order.fee_hold = events.number("fee_hold_delta", row);
                near(events.number("sell_hold_delta", row), side == -1 ? static_cast<double>(order.remaining) : 0.,
                     "Sell reservation at submit");
                near(events.number("order_cash_after", row), order.funds, "Order cash at submit");
                near(events.number("order_fee_hold_after", row), order.fee_hold, "Order fee at submit");
                require(events.integer("order_remaining_after", row) == order.remaining, "Remaining at submit");
                order.submitted = true;
            } else {
                require(order.submitted && !order.released && clock == orders.integer("end_ns", order.row),
                        "Invalid order release");
                require(events.integer("cancelled_shares", row) == order.remaining &&
                        events.integer("order_remaining_after", row) == 0, "Released quantity");
                near(events.number("reserve_delta", row), -order.funds, "Released cash");
                near(events.number("fee_hold_delta", row), -order.fee_hold, "Released fees");
                near(events.number("sell_hold_delta", row), side == -1 ? -static_cast<double>(order.remaining) : 0.,
                     "Released old inventory");
                near(events.number("order_cash_after", row), 0, "Cash after release");
                near(events.number("order_fee_hold_after", row), 0, "Fee hold after release");
                order.released = true;
            }
            continue;
        }

        ++fills;
        const auto quantity = events.integer("shares", row);
        const double price = events.number("price", row);
        require(order.submitted && !order.released && quantity > 0 && quantity <= order.remaining && price > 0.,
                "Fill outside admitted order");
        const auto shares = static_cast<double>(quantity);
        const double amount = events.number("amount", row), fee = events.number("fee", row);
        near(amount, shares * price, "Fill notional mismatch");
        near(fee, amount * (side == 1 ? buy_fee : sell_fee), "Fill fee mismatch");
        near(events.number("cash_delta", row), -static_cast<double>(side) * amount - fee, "Fill cash delta");
        near(events.number("delta_locked", row), side == 1 ? shares : 0, "Fill locked share delta");
        near(events.number("delta_old", row), side == -1 ? -shares : 0, "Fill old share delta");
        near(events.number("sell_hold_delta", row), side == -1 ? -shares : 0, "Fill sell reservation delta");
        near(events.number("reserve_delta", row), side == 1 ? -amount : 0, "Fill reserve delta");
        near(events.number("fee_hold_delta", row), side == 1 ? -fee : 0, "Fill fee reservation delta");
        order.remaining -= quantity;
        if (side == 1) {
            order.funds -= amount;
            order.fee_hold -= fee;
        }
        require(events.integer("order_remaining_after", row) == order.remaining &&
                order.funds >= -tolerance && order.fee_hold >= -tolerance, "Fill exceeds order reservation");
        near(events.number("order_cash_after", row), order.funds, "Cash remaining on order");
        near(events.number("order_fee_hold_after", row), order.fee_hold, "Fees remaining on order");
        const auto cost = cost_index.find({day.first, indexed.sequence});
        require(cost != cost_index.end() && costs.day(cost->second) == day &&
                costs.text("code", cost->second) == events.text("code", row) &&
                costs.integer("order_id", cost->second) == key.second, "Fill cost evidence missing or mismatched");
        const double duty = side < 0 ? amount * stamp_duty : 0.;
        near(costs.number("stamp_duty", cost->second), duty, "Stamp duty mismatch");
        near(costs.number("execution_fee", cost->second), fee - duty, "Execution fee mismatch");
        near(costs.number("slippage", cost->second),
             static_cast<double>(side) * shares * (price - orders.number("reference", order.row)), "Slippage mismatch");
        order.shares.add(shares);
        order.amount.add(amount);
        order.fee.add(fee);
        daily_fees[day].add(fee);
        if (orders.text("reason", order.row) == "base") {
            require(events.text("price_evidence", row) == "l1_open_proxy", "Base fill evidence mismatch");
            near(price, orders.number("reference", order.row), "Base opening price mismatch");
            continue;
        }
        ++market_fills;
        require(clock - 1'000'000'000 >= orders.integer("start_ns", order.row)
            && clock < orders.integer("end_ns", order.row), "L2 fill outside order window");
        require(shares <= events.number("volume_left_before", row)
            && shares <= events.number("released_available", row), "Per-print capacity exceeded");
        const auto evidence = events.text("price_evidence", row);
        require(evidence == "opposite_twap" || evidence == "interval_vwap", "Unknown price evidence");
        if (evidence == "opposite_twap")
            require(shares <= events.number("depth_left_before", row), "Visible depth exceeded");
        if (side == 1) require(shares <= events.number("cash_shares_before", row), "Fill exceeds available cash");
        if (side == -1) require(shares <= events.number("old_reserved_before", row), "Fill exceeds available old shares");
        if (events.present("code", row)) {
            auto& print = tape[{day.first, day.second, events.text("code", row), clock}];
            print.shares += shares;
            const auto limit = events.number("tape_limit", row);
            if (!std::isnan(limit)) {
                print.limit = std::min(print.limit, limit);
                print.has_limit = true;
            }
        }
    }
    require(fills == costs.size, "Orphan fill cost evidence");
    for (const auto& [key, print] : tape) require(print.has_limit && print.shares <= print.limit, "Participation spent twice");
    for (const auto& [key, order] : order_index) {
        require(order.submitted && order.released, "Missing order submit or release");
        near(orders.number("shares", order.row), order.shares.value, "Order fill shares mismatch");
        near(orders.number("amount", order.row), order.amount.value, "Order fill notional mismatch");
        near(orders.number("fee", order.row), order.fee.value, "Order fill fee mismatch");
    }
    for (const auto& [day, row] : final_event) {
        near(events.number("reserved_after", row), 0, "Day-close cash reservation");
        near(events.number("fee_held_after", row), 0, "Day-close fee hold");
    }

    const auto positions = verify_positions(positions_path, inventory, audit);
    std::map<AccountDay, Row> account_days;
    for (Row row = 0; row < daily.size; ++row)
        require(account_days.emplace(daily.day(row), row).second, "Duplicate account dates");
    require(!account_days.empty(), "No account dates");
    for (const auto& [day, row] : final_event) require(account_days.contains(day), "Event without daily summary");
    std::map<Text, std::vector<Text>> calendars;
    std::map<Text, double> carried_cash;
    std::map<Text, Sum> carried_fees;
    std::map<Text, std::array<Sum, 2>> carried_inventory;
    Row days_without_fill = 0;
    for (const auto& [day, row] : account_days) {
        calendars[day.first].push_back(day.second);
        auto& cash = carried_cash.try_emplace(day.first, capital).first->second;
        if (const auto final = final_event.find(day); final != final_event.end()) cash = events.number("cash_after", final->second);
        near(daily.number("cash", row), cash, "Daily cash mismatch");
        near(daily.number("nav", row), daily.number("cash", row) + daily.number("holding_value", row), "Daily NAV mismatch");
        auto& fees = carried_fees[day.first];
        fees.add(daily_fees[day].value);
        near(daily.number("fee_to_date", row), fees.value, "Cumulative daily fee mismatch");
        const auto stocks = positions.find({std::string(day.first), std::string(day.second)});
        for (std::size_t i = 0; i < daily_columns.size(); ++i)
            near(daily.number(daily_columns[i], row), stocks == positions.end() ? 0. : stocks->second[i].value,
                 "Daily position rollup mismatch");
        auto& balances = carried_inventory[day.first];
        for (std::size_t i = 0; i < balances.size(); ++i) {
            balances[i].add(inventory_changes[day][i].value);
            near(daily.number(daily_columns[i + 1], row), balances[i].value, "Daily inventory differs from journal");
        }
        const auto counts = strategies[day];
        require(daily.integer("strategy_orders", row) == counts[0] && daily.integer("strategy_fills", row) == counts[1],
                "Invalid daily strategy counts");
        days_without_fill += counts[1] == 0;
    }
    require(!calendars.empty() && std::all_of(calendars.begin(), calendars.end(), [&](const auto& calendar) {
        return calendar.second == calendars.begin()->second;
    }), "Account date gap");
    audit.update({{"fills", fills}, {"market_fills", market_fills}, {"no_strategy_fill_days", days_without_fill},
        {"cash_bound_orders", cash_bound}, {"old_stock_bound_orders", old_bound}, {"market_residual_orders", market_residual},
        {"orders_without_counterparty", no_counterparty}, {"unlock_events", unlocks}, {"corporate_action_events", corporate_actions}});
    return audit;
}
}  // namespace


Json verify(const fs::path& directory) {
    return reconcile(read_rows(directory / "events.parquet"), read_rows(directory / "orders.parquet"),
                     read_rows(directory / "daily.parquet"), read_rows(directory / "costs.parquet"),
                     directory / "positions.parquet");
}

Json verify_v2(const fs::path& directory, const Json& receipt) {
    require(receipt.at("schema") == "n04-six-axis-receipt-v2", "Unknown six-axis receipt schema");
    for (auto key : {"input_sha256", "config_sha256"}) {
        const auto& sha = receipt.at(key).get_ref<const std::string&>();
        require(sha.size() == 64 && sha.find_first_not_of("0123456789abcdef") == std::string::npos,
            "Invalid v2 receipt digest");
    }
    return v2::audit_output(directory, receipt);
}
}  // namespace n04
