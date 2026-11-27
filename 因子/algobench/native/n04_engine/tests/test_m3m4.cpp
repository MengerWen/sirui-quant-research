#include "optimizer.hpp"
#include "portfolio.hpp"

#include <fstream>
#include <iostream>
#include <random>

using namespace n04;
using namespace n04::v2;

namespace {
constexpr Row cutoff = (9 * 60 + 35) * 60 * second;
constexpr std::array<Text, 5> dates{"2026-06-30", "2026-07-01", "2026-07-02", "2026-07-03", "2026-07-06"};

void near(double actual, double expected, Text error) {
    require(std::abs(actual - expected) <= 2e-6, error);
}

template<class F>
void rejects(F call, Text expected) {
    try { call(); }
    catch (const std::invalid_argument& error) {
        require(Text{error.what()}.find(expected) != Text::npos, error.what());
        return;
    }
    throw std::invalid_argument("Expected rejection: " + std::string(expected));
}

void calibration() {
    const DecisionTime first{dates[1], cutoff}, next{dates[2], cutoff};
    Calibrator cal({4, 2, 0., true});
    require(!cal.alpha_bp(10., first), "Warmup unexpectedly forecast");
    cal.update(0., {.004, day_ns - 1, std::string(dates[0])}, first);
    cal.update(1., {.002, cutoff - 1, std::string(dates[1])}, first);
    near(cal.alpha_bp(0., first).value(), 30., "PAVA did not pool decreasing estimates");
    near(cal.alpha_bp(1., first).value(), 30., "PAVA not monotone");
    cal.update(2., {.006, 1, std::string(dates[2])}, next);
    near(cal.alpha_bp(2., next).value(), 60., "Prior online observation was not added");
    rejects([&] { cal.update(2., {.01, cutoff, std::string(dates[2])}, next); }, "PIT violation");
    rejects([&] { cal.update(2., {.01, 0, std::string(dates[3])}, next); }, "PIT violation");
    rejects([&] { cal.alpha_bp(2., first); }, "PIT violation");
    Calibrator ewma({1, 1, 1., true});
    ewma.update(1., {.01, 0, std::string(dates[0])}, first);
    ewma.update(1., {.04, 0, std::string(dates[2])}, next);
    near(ewma.alpha_bp(1., next).value(), 340., "EWMA half-life result incorrect");

    Snapshot view{cutoff - 1, 10., {}};
    view.book.levels = 2;
    view.book.asks[0] = {10.01, 70}; view.book.bids[0] = {9.99, 80};
    view.book.asks[1] = {10.02, 150}; view.book.bids[1] = {9.98, 140};
    DayPrice history{};
    history.risk_date = dates[0]; history.adv = 20000.; history.historical_depth = 200.;
    history.historical_participation = .05;
    const auto curve = impact_curve(view, first, history, 1, {}, 0., 11.);
    require(curve.size() == 3 && curve.back().shares == 100, "Missing bounded historical replenishment");
    near(curve[0].marginal_bp, 10., "Touch impact");
    near(curve[1].marginal_bp, 20., "Second level impact");
    near(curve[2].marginal_bp, 30., "Historical marginal impact");
    const auto lots = lot_curve(curve, 100, 100, 60., 6.8, 30.);
    require(lots.size() == 2 && lots[0].lots == 1 && lots[1].lots == 1, "Marginal thresholds or lot integration");
    near(lots[0].net_bp, 40.2, "Mixed-depth lot impact");
    near(lots[1].net_bp, 33.2, "Whole-depth lot impact");
    view.clock = cutoff;
    rejects([&] { impact_curve(view, first, history, 1, {}, 0., 11.); }, "PIT violation");
    view.clock = cutoff - 1;
    history.risk_date = dates[1];
    rejects([&] { impact_curve(view, first, history, 1, {}, 0., 11.); }, "PIT violation");
}

void optimizer() {
    const std::vector<AllocationCandidate> kkt{{0., 100., {{2, 50.}, {2, 25.}}, {}},
        {0., 100., {{2, 40.}, {1, 20.}}, {}}};
    const auto equal = allocate(kkt, 500., {}, 2000);
    require(equal.feasible && equal.lots == std::vector<Row>{3, 2}, "Water-fill allocation");
    near(equal.cash, 500., "Cash upper bound");
    const double lambda = 25.;
    require(kkt[0].curve[1].net_bp == lambda && kkt[1].curve[0].net_bp >= lambda &&
        kkt[1].curve[1].net_bp <= lambda, "KKT marginal/complementarity certificate");
    const std::vector<AllocationCandidate> knapsack{{0., 600., {{1, 10.}}, {}},
        {0., 500., {{2, 9.}}, {}}};
    require(allocate(knapsack, 1000., {}, 100).lots == std::vector<Row>{0, 2},
        "Heterogeneous-lot counterexample requires exact search");
    const std::vector<AllocationCandidate> industry{{0., 100., {{4, 60.}}, {.1, -.1}},
        {0., 100., {{4, 40.}}, {.0, .1}}};
    const std::array boxes{ExposureBox{0., .2}, ExposureBox{-.1, 0.}};
    auto limited = allocate(industry, 350., boxes, 1000);
    require(limited.feasible && limited.lots == std::vector<Row>{2, 1}, "Industry and Barra box optimum");
    near(limited.cash, 300., "Hard cash box");
    std::mt19937 random(237);
    for (int trial = 0; trial < 120; ++trial) {
        std::vector<AllocationCandidate> candidates;
        for (std::size_t i = 0; i < 4; ++i) {
            const auto first = static_cast<double>(random() % 20 + 2);
            candidates.push_back({0., static_cast<double>(random() % 10 + 1), {{1, first}, {2, first - 1.}},
                {static_cast<double>(static_cast<int>(random() % 7) - 3)}});
        }
        const auto cash = static_cast<double>(random() % 40);
        const std::array risk{ExposureBox{-2., 4.}};
        double best = 0.;
        for (Row a = 0; a < 4; ++a) for (Row b = 0; b < 4; ++b)
            for (Row c = 0; c < 4; ++c) for (Row d = 0; d < 4; ++d) {
                double cost = 0., net = 0., exposure = 0.;
                const std::array quantity{a, b, c, d};
                for (std::size_t i = 0; i < quantity.size(); ++i) {
                    const auto qty = static_cast<double>(quantity[i]);
                    cost += qty * candidates[i].lot_cash;
                    exposure += qty * candidates[i].exposure_per_lot[0];
                    net += (qty * candidates[i].curve.front().net_bp - std::max(0., qty - 1.)) *
                        candidates[i].lot_cash / 10000.;
                }
                if (cost <= cash && exposure >= risk[0].lower && exposure <= risk[0].upper) best = std::max(best, net);
            }
        near(allocate(candidates, cash, risk, 40000).net_yuan, best, "Exact integer search disagrees with enumeration");
    }
    AllocationConfig score;
    score.mode = Allocator::score_weight;
    const std::array scores{2., 1., 2., 5.};
    require(score_weights(scores, score) == std::vector<double>{2.5, 1., 2.5, 4.}, "Rank weights");
    score.weighting = ScoreWeight::softmax;
    near(score_weights(scores, score)[0], std::exp(-3.), "Softmax weights");
    score.weighting = ScoreWeight::power;
    score.exponent = 2.;
    near(score_weights(scores, score)[0], .0625, "Power weights");
}

void write_json(const fs::path& path, const Json& value) {
    std::ofstream file(path, std::ios::binary);
    file << value.dump() << '\n';
    file.close();
    require(file.good(), "Fixture JSON write failed");
}

Json identity(const fs::path& path) {
    return {{"path", path_text(path.filename())}, {"sha256", sha256(path)}, {"bytes", fs::file_size(path)}};
}

void make(const fs::path& root, Text mode) {
    fs::create_directories(root);
    TableWriter prices(root / "days.parquet", "s:date s:code f:factor f:open f:close f:prev_close f:weight f:reference"
        " b:executable b:member b:retired s:risk_date i:industry_id f:log_mcap f:adv_20d_yuan"
        " f:historical_depth_shares f:historical_participation f:barra_0 f:beta"
        " f:index_liquidity_weight f:market_liquidity_weight", 3);
    TableWriter futures(root / "futures.parquet", "s:date s:contract f:close f:settle f:multiplier f:margin_rate"
        " f:roll_cost_bp f:old_settle b:is_roll_day", 2);
    TableWriter regime(root / "regime.parquet", "s:date s:prior_date f:activity f:volatility f:crowding f:benchmark_close", 2);
    TableWriter market(root / "market.parquet", "s:date s:code i:clock f:last_price i:total_volume f:total_turnover"
        " f:bid_price_1 i:bid_qty_1 f:ask_price_1 i:ask_qty_1", 17);
    for (std::size_t i = 1; i < dates.size(); ++i) {
        const auto day = dates[i];
        for (const Text code : {"A", "B", "C"}) {
            const double mid = code == "A" ? 12. : 10.;
            const double close = code == "A" && i == 1 ? 7. : mid;
            const Cell weight = i == 1 ? Cell{code == "A" ? 1. : 0.} : Cell{};
            prices.append({day, code, 1., mid, close, mid, weight, mid, true, code != "C", false,
                dates[i - 1], Row{code == "C" ? 2 : 1}, code == "C" ? 11. : 13., 1000000., 1000., .05,
                code == "C" ? -.5 : .5, 1., code == "B" ? 1. : 0., code == "C" ? 1. : 0.});
            double turnover = 0.;
            Row volume = 0;
            for (Row tick = -26; tick <= 55; ++tick) {
                if (mode != "no-execution-volume" || i != 1 || code != "A" || tick < 0) {
                    volume += 10000;
                    turnover += 10000. * mid;
                }
                market.append({day, code, cutoff + tick * second, mid, volume, turnover,
                    mid - .01, Row{10000}, mid + .01, Row{10000}});
            }
        }
        const bool roll = i == 3;
        const double mark = i == 1 ? 100. : i == 2 ? 105. : i == 3 ? 102. : 100.;
        futures.append({day, i < 3 ? Text{"IM1"} : Text{"IM2"}, mark, mark, 100., .10,
            roll ? 2. : 0., roll ? Cell{106.} : Cell{}, roll});
        regime.append({day, dates[i - 1], .5, .2, .5, 1000. + static_cast<double>(i)});
    }
    prices.close(); futures.close(); regime.close(); market.close();

    TableWriter signals(root / "signals.parquet", "s:date i:decision_ns s:code s:horizon_id s:role f:score f:alpha_bp"
        " f:settled_return s:label_available_date i:label_available_at_ns", 2);
    const auto available = mode == "future-date" ? dates[2] : mode == "same-ts" ? dates[1] : dates[0];
    signals.append({dates[1], cutoff, Text{"A"}, Text{"T1"}, Text{"entry"}, 1., 38., .004, available,
        mode == "same-ts" ? cutoff : cutoff + 50 * second});
    signals.append({dates[1], cutoff + 12 * second, Text{"B"}, Text{"T1"}, Text{"entry"}, 2., 35., Cell{}, Cell{}, Cell{}});
    signals.append({dates[2], cutoff, Text{"A"}, Text{"T1"}, Text{"exit"}, 2., Cell{}, Cell{}, Cell{}, Cell{}});
    signals.append({dates[2], cutoff, Text{"B"}, Text{"T1"}, Text{"entry"}, 3., 140., Cell{}, Cell{}, Cell{}});
    signals.append({dates[2], cutoff + 16 * second, Text{"A"}, Text{"T1"}, Text{"entry"}, 4., 60., Cell{}, Cell{}, Cell{}});
    signals.append({dates[3], cutoff, Text{"C"}, Text{"T1"}, Text{"calibration"}, 5., Cell{}, .015, dates[2], cutoff + 50 * second});
    signals.append({dates[3], cutoff, Text{"C"}, Text{"T1"}, Text{"entry"}, 5., Cell{}, Cell{}, Cell{}, Cell{}});
    signals.close();
    write_json(root / "manifest.json", {{"schema", "n04-six-axis-input-v2"}, {"trading_calendar", dates},
        {"artifacts", {{"days", identity(root / "days.parquet")}, {"signals", identity(root / "signals.parquet")},
         {"regime", identity(root / "regime.parquet")}, {"futures", identity(root / "futures.parquet")}}},
        {"market_shards", {identity(root / "market.parquet")}}});
    const auto neutral = Json::array({"neutral_vwap"});
    const Json common = {{"capital", 10000.}, {"scenarios", neutral}};
    const auto account = [&](Text id, const Json& extra) {
        auto result = common;
        result["id"] = id;
        result.update(extra);
        return result;
    };
    const Json residual{{"mode", "residual_return_parity"}, {"max_name_yuan", 100000.}, {"max_adv_fraction", .5}};
    const Json config{{"workers", 3}, {"execution", {{"latency_ns", second}, {"window_ns", 6 * second},
        {"participation", .5}}}, {"accounts", {
        account("natural", {{"exit_mode", "natural_multiday"}, {"holding_days", 2}, {"exit_decision_ns", cutoff + 34 * second}}),
        account("active", {{"exit_mode", "active_reverse_exit"}, {"holding_days", 2}, {"exit_decision_ns", cutoff + 34 * second}}),
        account("t0", {{"stock_pct", 50.}, {"base_decision_ns", cutoff - 20 * second},
            {"exit_mode", "same_stock_t0"}, {"exit_decision_ns", cutoff + 34 * second},
            {"cash_pool", "round_quota"}, {"round_quotas", {.25, .25}}}),
        account("cross", {{"stock_pct", 60.}, {"base_decision_ns", cutoff - 20 * second}, {"allocation", residual},
            {"exit_mode", "cross_stock_replace"}, {"exit_decision_ns", cutoff + 34 * second},
            {"risk", {{"industry_deviation", .65}, {"barra_deviation", {.4}}}}}),
        account("weak", {{"allocation", residual}, {"cash_pool", "dynamic_pool"}, {"weak_to_strong", true},
            {"exit_mode", "natural_multiday"}, {"holding_days", 3}, {"exit_decision_ns", cutoff + 34 * second}}),
        account("calibrated", {{"allocation", {{"mode", "residual_return_parity"}, {"max_name_yuan", 3000.}}}}),
        account("quota", {{"cash_pool", "round_quota"}, {"round_quotas", {.25, .25}},
            {"allocation", {{"mode", "score_weight"}, {"weighting", "power"}}}}),
        account("single", {{"cash_pool", "single_shot"}}),
        account("hedge", {{"capital", 100000.}, {"stock_pct", 80.}, {"base_decision_ns", cutoff - 20 * second},
            {"exit_mode", "natural_multiday"}, {"holding_days", 3},
            {"futures", {{"hedge_ratio", 1.}, {"fee_bp", 1.}}}, {"risk", {{"regime", true},
             {"drawdown_lookback", 3}, {"drawdown_tiers", {{.1, .0}}}}}}),
        account("tilt", {{"stock_pct", 60.}, {"base_decision_ns", cutoff - 20 * second}, {"base_mode", "index_liquidity"}}),
        account("air", {{"stock_pct", 60.}, {"base_decision_ns", cutoff - 20 * second}, {"base_mode", "market_liquidity"}})
    }}};
    write_json(root / "config.json", config);
}

Rows read(const fs::path& path) {
    const auto file = open_table(path);
    return Rows(checked(checked(file->ReadTable())->CombineChunks()));
}

void inspect(const fs::path& output) {
    const auto orders = read(output / "orders.parquet");
    const auto daily = read(output / "daily.parquet");
    const auto lots = read(output / "lots.parquet");
    const auto find = [&](Text account, Text reason, Text date, Text code = {}) {
        for (Row i = 0; i < orders.size; ++i) {
            if (orders.text("account", i) == account && orders.text("reason", i) == reason &&
                orders.text("date", i) == date && (code.empty() || orders.text("code", i) == code) &&
                orders.integer("filled", i) > 0) return i;
        }
        throw std::invalid_argument("Expected filled order: " + std::string(account) + "/" + std::string(reason) +
            "/" + std::string(date) + "/" + std::string(code));
    };
    find("natural", "expiry", dates[3], "A");
    find("active", "active_exit", dates[2], "A");
    find("t0", "same_stock_t0", dates[2], "A");
    const auto cross_sale = find("cross", "cross_replace_sell", dates[2], "A");
    const auto cross_buy = find("cross", "cross_replace_buy", dates[2], "B");
    const auto weak_sale = find("weak", "weak_sell", dates[2], "A");
    const auto weak_buy = find("weak", "weak_buy", dates[2], "B");
    for (const auto& [sale, buy] : {std::pair{cross_sale, cross_buy}, {weak_sale, weak_buy}}) {
        require(orders.integer("replacement_id", sale) == orders.integer("replacement_id", buy) &&
            orders.integer("decision_ns", buy) >= orders.integer("end_ns", sale), "Replacement cash PIT");
        require(orders.number("budget", buy) <= orders.number("amount", sale) - orders.number("commission", sale) -
            orders.number("stamp_duty", sale), "Replacement spent more than net sale");
    }
    find("quota", "entry", dates[1], "B");
    find("tilt", "base", dates[1], "B");
    find("air", "base", dates[1], "C");
    find("calibrated", "entry", dates[3], "C");
    for (Row i = 0; i < orders.size; ++i)
        require(!(orders.text("account", i) == "single" && orders.text("date", i) == dates[1] &&
            orders.text("code", i) == "B"), "Single-shot submitted a later entry");
    bool batch = false;
    for (Row i = 0; i < lots.size; ++i) {
        if (lots.text("account", i) == "natural" && lots.text("code", i) == "A" && lots.text("date", i) == dates[1]) {
            require(lots.text("entry_date", i) == dates[1] && lots.text("expiry_date", i) == dates[3] &&
                lots.text("strategy_id", i) == "T1", "Holding lot dates and strategy");
            batch = true;
        }
    }
    require(batch, "Missing durable holding lot");
    bool mtm = false, roll = false;
    for (Row i = 0; i < daily.size; ++i) {
        if (daily.text("account", i) != "hedge") continue;
        near(daily.number("regime_scale", i), .2, "Prior regime scaling");
        if (daily.text("date", i) == dates[2]) {
            near(daily.number("drawdown_scale", i), 0., "Prior drawdown stop");
            near(daily.number("mtm", i), -2000., "Exact futures MTM");
            require(daily.number("margin", i) > 0., "Missing futures margin");
            mtm = true;
        }
        if (daily.text("date", i) == dates[3]) {
            require(daily.text("prior_contract", i) == "IM1" && daily.text("contract", i) == "IM2" &&
                daily.number("roll_cost", i) > 0. && daily.number("futures_fee", i) > 0., "Missing futures roll or transaction fee");
            roll = true;
        }
    }
    require(mtm && roll, "Hedge dates missing");
}

void verify_pretrade_size(const fs::path& charged, const fs::path& empty) {
    const auto find = [](const fs::path& directory) {
        const auto orders = read(directory / "orders.parquet");
        for (Row i = 0; i < orders.size; ++i) {
            if (orders.text("account", i) == "calibrated" && orders.text("date", i) == dates[1] &&
                orders.text("code", i) == "A" && orders.integer("decision_ns", i) == cutoff)
                return std::pair{orders.integer("admitted", i), orders.integer("filled", i)};
        }
        throw std::invalid_argument("Missing first calibrated entry");
    };
    const auto [admitted, filled] = find(charged);
    const auto [admitted_empty, filled_empty] = find(empty);
    require(admitted == admitted_empty && admitted > 0 && filled > 0 && filled_empty == 0,
        "Future execution volume affected admission or did not affect matching");
}

void tamper(const fs::path& root, Text file_key, Text changed) {
    const auto path = root / (std::string(file_key) + ".parquet");
    const auto tmp = root / "altered.parquet";
    const auto table = checked(checked(open_table(path)->ReadTable())->CombineChunks());
    const Rows rows(table);
    std::string spec;
    const auto token = [](arrow::Type::type type) {
        switch (type) {
            case arrow::Type::STRING: return 's';
            case arrow::Type::DOUBLE: return 'f';
            case arrow::Type::INT64: return 'i';
            case arrow::Type::BOOL: return 'b';
            default: throw std::invalid_argument("Unexpected fixture column");
        }
    };
    for (const auto& f : table->schema()->fields()) spec += std::string{token(f->type()->id())} + ":" + f->name() + " ";
    TableWriter writer(tmp, spec, 5);
    bool edited = false;
    for (Row row = 0; row < rows.size; ++row) {
        std::vector<Cell> cells;
        for (const auto& f : table->schema()->fields()) {
            const auto& name = f->name();
            if (!rows.present(name, row)) { cells.emplace_back(); continue; }
            switch (token(f->type()->id())) {
                case 's':
                    if (!edited && name == changed) { cells.emplace_back(rows.text("date", row)); edited = true; }
                    else cells.emplace_back(rows.text(name, row));
                    break;
                case 'f':
                    if (!edited && name == changed && (changed != "mtm" || rows.text("account", row) == "hedge")) {
                        cells.emplace_back(rows.number(name, row) + 123.);
                        edited = true;
                    } else cells.emplace_back(rows.number(name, row));
                    break;
                case 'i':
                    if (!edited && name == changed && (changed != "queue_ready_ns" ||
                        rows.text("scenario", row) == "optimistic_queue") && (changed != "depth_before" ||
                        rows.text("scenario", row) == "pessimistic_sweep")) {
                        cells.emplace_back(changed == "queue_ready_ns" ? rows.integer("clock_ns", row) :
                            rows.integer(name, row) + Row{987654});
                        edited = true;
                    } else cells.emplace_back(rows.integer(name, row));
                    break;
                default: cells.emplace_back(rows.flag(name, row)); break;
            }
        }
        writer.append(cells);
    }
    writer.close();
    require(edited && fs::remove(path), "Failed to mutate fixture");
    fs::rename(tmp, path);
    std::ifstream source(root / "receipt.json", std::ios::binary);
    auto receipt = Json::parse(source);
    source.close();
    auto entry = identity(path);
    entry.erase("path");
    entry["rows"] = rows.size;
    receipt["artifacts"][file_key] = entry;
    write_json(root / "receipt.json", receipt);
}
}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv)
#else
int main(int argc, char** argv)
#endif
{
    try {
        require(argc >= 2, "Expected test name");
        const auto action = path_text(argv[1]);
        if (action == "calibration") calibration();
        else if (action == "optimizer") optimizer();
        else if (action == "make" && argc == 4) make(fs::path(argv[2]), path_text(argv[3]));
        else if (action == "inspect" && argc == 3) inspect(fs::path(argv[2]));
        else if (action == "pretrade" && argc == 4) verify_pretrade_size(fs::path(argv[2]), fs::path(argv[3]));
        else if (action == "tamper" && argc == 5) tamper(fs::path(argv[2]), path_text(argv[3]), path_text(argv[4]));
        else throw std::invalid_argument("Unknown test action");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
