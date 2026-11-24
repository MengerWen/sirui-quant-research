#include "replay.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <fstream>
#include <iostream>

namespace {
using namespace n04;
constexpr std::array<Text, 8> dates{"2024-07-01", "2024-07-02", "2024-07-03", "2025-02-10",
                                    "2025-02-11", "2025-09-29", "2025-09-30", "2025-10-09"};
constexpr std::array<Text, 4> codes{"000001", "000002", "600255", "600999"};
constexpr std::array<std::size_t, 3> signal_days{0, 3, 6};
constexpr std::array<double, 4> marks{20., 12., 10., 5.};
constexpr std::array<double, 4> closes{20.05, 12., 10.02, 5.};
constexpr std::array<Text, 3> scenarios{"opposite_twap", "interval_vwap", "own_queue_twap"};
constexpr Row minute = 60 * second;
constexpr std::array<Row, 3> starts{(9 * 60 + 35) * minute, 11 * 60 * minute, (14 * 60 + 27) * minute};
constexpr std::array<Row, 3> lengths{60, 30 * 60, 30 * 60};

void day_grid(const fs::path& path) {
    TableWriter out(path, "s:date s:code f:factor f:open f:close f:weight f:reference f:prev_close"
                          " b:executable b:member b:retired f:morning_score f:close_score");
    for (std::size_t day = 0; day < dates.size(); ++day) {
        const bool signal = std::find(signal_days.begin(), signal_days.end(), day) != signal_days.end();
        const std::array<double, 4> weights = day == 6 ? std::array{.8, .2, 0., 0.} : std::array{.79, 0., .01, .2};
        constexpr std::array<Cell, 4> scores_am{.92, .9, .8, Cell{}};
        constexpr std::array<Cell, 4> scores_pm{Cell{}, .7, .93, Cell{}};
        for (std::size_t i = 0; i < codes.size(); ++i) {
            const auto factor = i == 2 && day >= 1 ? 1.5 : 1.;
            const bool retired = i == 3 && day >= 6;
            const bool missing_mark = day == 2 && i == 1;
            const bool executable = !missing_mark && (i != 3 || (day > 0 && day < 6));
            const bool member = i < 2 || (i == 2 && day < 4) || (i == 3 && day < 6);
            out.append({dates[day], codes[i], factor, retired ? 0. : missing_mark ? n04::nan : marks[i] * factor,
                        retired ? 0. : missing_mark ? n04::nan : closes[i] * factor, signal ? Cell{weights[i]} : Cell{},
                        marks[i], signal && i == 2 ? Cell{} : Cell{marks[i]}, executable, member, retired,
                        signal ? scores_am[i] : Cell{}, signal ? scores_pm[i] : Cell{}});
        }
    }
    out.close();
}

void market(const fs::path& path) {
    TableWriter out(path, "s:date s:code i:clock f:bid_price_1 i:bid_qty_1 f:ask_price_1 i:ask_qty_1"
                          " f:last_price i:total_volume f:total_turnover");
    for (const auto first : signal_days) {
        for (std::size_t day = first; day <= first + 1; ++day) {
            for (std::size_t i : {1, 2}) {
                Row volume = 0;
                double turnover = 0.;
                for (std::size_t window = 0; window < (day == first ? 3U : 1U); ++window) {
                    Row index = 0;
                    for (Row t = -1; t < lengths[window]; t += window == 0 ? 3 : 6, ++index) {
                        if (index >= 4 && index <= 6) continue;
                        const Row change = index == 8 ? -210'000 : 210'000;
                        volume += change;
                        turnover += static_cast<double>(change) * marks[i];
                        const double ask = i == 1 ? 0. : marks[i] + .03 * static_cast<double>(1 + index % 2);
                        const double bid = i == 1 ? 0. : marks[i] - .02 * static_cast<double>(1 + index % 3);
                        out.append({dates[day], codes[i], starts[window] + t * second, bid, 20'000 + index % 11,
                                    ask, 25'000 + index % 7, marks[i], volume, turnover});
                    }
                }
            }
        }
    }
    out.close();
}

void r02(const fs::path& path) {
    TableWriter out(path, "s:date s:code s:order_id s:scenario i:side i:start_ns i:end_ns"
                          " i:target_shares f:sizing_price i:filled_shares f:fill_amount");
    constexpr std::array<std::array<double, 2>, 3> amounts{{{61'307.02, 44'845.92}, {61'000., 45'000.}, {0., 0.}}};
    for (const auto day : signal_days) {
        for (std::size_t scenario = 0; scenario < scenarios.size(); ++scenario) {
            for (std::size_t i : {0, 1}) {
                const Row target = i == 0 ? 6'100 : 4'500;
                out.append({dates[day], codes[2], i == 0 ? Text{"R02-buy"} : Text{"R02-sell"}, scenarios[scenario],
                            i == 0 ? Row{1} : Row{-1}, starts[0], starts[0] + minute, target, 10.,
                            scenario == 2 ? Row{0} : target, amounts[scenario][i]});
            }
        }
    }
    out.close();
}

void make(const fs::path& root) {
    require(fs::create_directory(root), "Fixture directory must be new");
    day_grid(root / "days.parquet");
    market(root / "market.parquet");
    r02(root / "r02.parquet");
    Json manifest{{"schema", "n04-offline-input-v1"}, {"stock_pct", {50., 95.}}};
    for (const auto date : signal_days) manifest["exit_days"][dates[date]] = dates[date + 1];
    for (const std::string name : {"days", "market", "r02"}) {
        const auto path = root / (name + ".parquet");
        manifest["artifacts"][name] = {{"bytes", fs::file_size(path)}, {"sha256", sha256(path)}};
    }
    std::ofstream file(root / "manifest.json", std::ios::binary);
    file << manifest.dump() << '\n';
    file.close();
    require(file.good(), "Cannot persist fixture manifest");
}

std::string fingerprint(const fs::path& source, const fs::path& text, Row count) {
    const auto table = checked(checked(open_table(source)->ReadTable())->CombineChunks());
    const Rows rows(table);
    require(rows.size == count, "Fixture row count mismatch");
    std::ofstream out(text, std::ios::binary);
    for (const auto& field : table->schema()->fields()) {
        const auto& name = field->name();
        out << name << '\n';
        for (Row row = 0; row < rows.size; ++row) {
            if (!rows.present(name, row)) out << "null";
            else {
                switch (field->type()->id()) {
                    case arrow::Type::STRING: out << rows.text(name, row); break;
                    case arrow::Type::INT64: out << rows.integer(name, row); break;
                    case arrow::Type::BOOL: out << rows.flag(name, row); break;
                    case arrow::Type::DOUBLE: {
                        const auto value = rows.number(name, row);
                        if (std::isnan(value)) out << "NaN";
                        else out << static_cast<Row>(std::nearbyint(value * 100'000.));
                        break;
                    }
                    default: throw std::invalid_argument("Unexpected fixture column type");
                }
            }
            out << '\n';
        }
    }
    out.close();
    require(out.good(), "Cannot persist fixture fingerprint");
    return sha256(text);
}

void check(const fs::path& root, const fs::path& temp) {
    struct Golden { std::string name; Row rows; Text hash; };
    const std::array expected{
        Golden{"events", 2710, "cf13ec4a3d15331bcec9a9b88ee52f33e211b9cff338c3e4e60b770bb6e5dcb1"},
        Golden{"orders", 154, "aea211b97aeca5e3faf566a42c992a44044286e1970c5bf8b6eaa5c8605e1863"},
        Golden{"positions", 176, "fe51902b1a6656b17f04b58d61628c016e7c0db74e767c3a135431dc4e0bc003"},
        Golden{"daily", 48, "93a6d9ba5bab4f16dcf4fc86e8eee9179b51afdd0211d82ace5e53f60d22e105"},
        Golden{"market", 3792, "132653c3571b300fa94485c950bfd1133afea13a55ba8efda979f41ce5c1b170"}};
    for (const auto& table : expected) {
        const auto digest = fingerprint(root / (table.name + ".parquet"), temp / (table.name + ".txt"), table.rows);
        require(digest == table.hash, "Frozen Python fingerprint differs: " + table.name + " " + digest);
        std::cout << table.name << " " << table.rows << " rows match frozen reference\n";
    }
    std::ifstream file(root / "receipt.json", std::ios::binary);
    const auto receipt = Json::parse(file);
    const Json expected_audit = Json::parse(R"({
        "account_days":48,"cash_bound_orders":18,"corporate_action_events":6,"events":2710,
        "fills":2336,"held_outside_pool_rows":20,"held_without_score_rows":116,"market_fills":2298,
        "market_residual_orders":48,"no_strategy_fill_days":32,"old_stock_bound_orders":4,
        "orders":154,"orders_without_counterparty":60,"stock_days":176,"unlock_events":30
    })");
    require(receipt.at("audit") == expected_audit, "Frozen Python audit counters differ");
    const auto& fixed = receipt.at("reference_audit");
    require(fixed.size() == signal_days.size(), "Frozen Python R02 dates differ");
    for (std::size_t i = 0; i < signal_days.size(); ++i) {
        const auto& item = fixed.at(i);
        require(item.at("day").get_ref<const std::string&>() == dates[signal_days[i]] &&
                item.at("orders").get<Row>() == 6 && item.at("exact").get<Row>() == 6 &&
                item.at("max_abs_share_gap").get<Row>() == 0 && item.at("max_abs_amount_gap").get<double>() < 1e-9,
                "Frozen Python R02 order audit differs");
    }
    std::cout << "15 audit counters and 18 R02 order scenarios match frozen reference\n";
}

void omit_cost_evidence(const fs::path& root) {
    const auto receipt_path = root / "receipt.json";
    std::ifstream in(receipt_path, std::ios::binary);
    auto receipt = Json::parse(in);
    in.close();

    const auto costs_path = root / "costs.parquet";
    TableWriter costs(costs_path, "s:account s:date s:code i:sequence i:order_id f:execution_fee f:stamp_duty f:slippage");
    costs.close();
    receipt["artifacts"]["costs"] = {{"bytes", fs::file_size(costs_path)}, {"sha256", sha256(costs_path)}};
    std::ofstream out(receipt_path, std::ios::binary);
    out << receipt.dump() << '\n';
    out.close();
    require(out.good(), "Cannot persist test receipt");
}
}  // namespace

#ifdef _WIN32
int wmain(int argc, wchar_t** argv)
#else
int main(int argc, char** argv)
#endif
{
    try {
        if (argc == 3 && path_text(argv[1]) == "make") make(argv[2]);
        else if (argc == 4 && path_text(argv[1]) == "check") check(argv[2], argv[3]);
        else if (argc == 3 && path_text(argv[1]) == "omit-cost-evidence") omit_cost_evidence(argv[2]);
        else throw std::invalid_argument("usage: n04_fixture make NEW_SOURCE | check LEDGER SCRATCH | omit-cost-evidence LEDGER");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
