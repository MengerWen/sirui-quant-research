#include "ensemble.hpp"
#include <arrow/util/thread_pool.h>

namespace stage1c::t2 {

constexpr auto neutral_arm = "residual_neutral_25ens";
constexpr std::array<const char*, 3> forecasts{fitted_arms[0], fitted_arms[1], neutral_arm};

struct Window {
    std::string name;
    std::size_t first;
    std::size_t last;
};

std::vector<Window> months(const std::vector<Day>& data, std::size_t first, std::size_t last) {
    std::vector<Window> result;
    for (auto t = first; t < last;) {
        const auto month = data[t].date.substr(0, 7);
        auto end = t + 1;
        while (end < last && data[end].date.starts_with(month)) ++end;
        result.push_back({month, t, end});
        t = end;
    }
    return result;
}

void run_development(InputData& input, const fs::path& lane, int h, int workers,
                     const std::string& identity, const Json& reference, const std::string& mode) {
    const auto data = input.load(start, mode == "probe" ? "2024-07-31" : dev_end, {}, true, workers);
    const auto rolling = months(data, 117, data.size());
    require(data.size() == (mode == "probe" ? 140 : 425) && data[117].date == oof_start &&
            rolling.size() == (mode == "probe" ? 1 : 15), "Unexpected Development calendar");
    const auto members = members_for(reference, h);
    Json folds = Json::array();
    for (const auto& fold : rolling) {
        const auto name = fold.name;
        const auto file = lane / (name + ".parquet");
        const auto receipt_path = lane / (name + ".json");
        if (!fs::exists(receipt_path)) {
            auto [scores, timing] = fit_ensemble(data, h, fold.first, fold.last, workers, members);
            write_scores(file, data, fold.first, fold.last, scores);
            timing["checkpoint"] = file_identity(file);
            timing["checkpoint"].update({{"identity", identity}, {"first", data[fold.first].date},
                {"last", data[fold.last - 1].date}, {"arms", fitted_arms}});
            write_json(receipt_path, timing);
        }
        const auto result = local_json(receipt_path);
        const auto& checkpoint_receipt = result.at("checkpoint");
        require(checkpoint_receipt.at("identity") == identity &&
                checkpoint_receipt.at("first") == data[fold.first].date &&
                checkpoint_receipt.at("last") == data[fold.last - 1].date,
                "Fold checkpoint identity differs");
        checkpoint(file, checkpoint_receipt, data, fold.first, fold.last);
        folds.push_back(result);
        std::cout << Json({{"stage", "fold_done"}, {"month", name}, {"horizon", horizons[h]},
                          {"wall_s", result.at("wall_s")}, {"fit_rows", result.at("fit_rows_per_arm")},
                          {"oof_days", fold.last - 117}}).dump() << std::endl;
    }
    if (mode == "probe") return;
    auto [unused, refit] = fit_ensemble(data, h, data.size(), data.size(), workers, members, lane);
    write_json(lane / "freeze.json", {{"identity", identity}, {"g2_parameter_freeze_sha256", g2_freeze_sha},
        {"g2_native_library_sha256", reference.at("library_sha256")}, {"horizon", horizons[h]},
        {"feature_columns", input.base_cols}, {"oof_days", 308}, {"development_days", 425},
        {"max_training_date", refit.at("last_label")}, {"folds", folds}, {"refit", refit},
        {"trial_count", 3}, {"distinct_model_fits", 800}, {"data_blind_months_opened", 0}});
    std::cout << Json({{"stage", "freeze_done"}, {"horizon", horizons[h]},
                      {"sha256", pub::hash_file(lane / "freeze.json").sha256}}).dump() << std::endl;
}

using PortfolioDays = std::vector<std::array<Portfolio, 3>>;

Json paired(const PortfolioDays& arm, const PortfolioDays& reference, const Window& window, int width) {
    std::vector<double> net, excess;
    for (auto t = window.first; t < window.last; ++t) {
        const auto& p = arm[t][width];
        const auto& b = reference[t][width];
        net.push_back(p.net - b.net);
        excess.push_back((p.net - p.benchmark) - (b.net - b.benchmark));
    }
    return {{"net_opposite_bp", estimate(hac(net))}, {"net_excess_vs_pool_mid_bp", estimate(hac(excess))}};
}

bool lower_pass(const Json& row, const char* field, double boundary, bool inclusive=false) {
    const auto& interval = row.at(field).at("ci95");
    if (row.at(field).at("n") != row.at("calendar_days") || !interval.at(0).is_number()) return false;
    const auto lower = interval.at(0).get<double>();
    return inclusive ? lower >= boundary : lower > boundary;
}

Json apply_gate(const Json& rows) {
    Json output = Json::object();
    bool go = false;
    for (const auto* arm : forecasts) {
        bool normal = true;
        Json by_width = Json::array();
        for (const int width : widths) {
            const auto find = [&](const char* segment) -> const Json& {
                for (const auto& row : rows)
                    if (row.at("arm") == arm && row.at("top_permille") == width &&
                        row.at("segment") == segment) return row;
                throw std::runtime_error("Missing gate comparison row");
            };
            const auto& usual = find("normal_484");
            normal &= lower_pass(usual, "paired_net_vs_frozen_g2_bp", -2., true);
            if (width == 50) continue;
            const auto& stress = find("stress_82");
            const auto& july = find("2026-07");
            const auto better = [&](const Json& row) {
                return lower_pass(row, "paired_net_vs_frozen_g2_bp", 0.) &&
                       lower_pass(row, "paired_excess_vs_frozen_g2_bp", 0.);
            };
            const auto positive = [&](const Json& row) {
                return lower_pass(row, "net_opposite_bp", 0.) && lower_pass(row, "net_excess_vs_pool_mid_bp", 0.);
            };
            by_width.push_back({{"top_permille", width}, {"paired_better_in_stress_and_july", better(stress) && better(july)},
                {"positive_in_stress_and_july_and_normal_mean_nondeclining", positive(stress) && positive(july) &&
                    usual.at("paired_net_vs_frozen_g2_bp").at("mean").is_number() &&
                    usual.at("paired_net_vs_frozen_g2_bp").at("mean").get<double>() >= 0.}});
        }
        const bool stress = std::any_of(by_width.begin(), by_width.end(), [](const Json& row) {
            return row.at("paired_better_in_stress_and_july") == true ||
                   row.at("positive_in_stress_and_july_and_normal_mean_nondeclining") == true;
        });
        output[arm] = {{"normal_all_three_widths_noninferior", normal}, {"stress", by_width},
                       {"passed", normal && stress}};
        go |= arm != fitted_arms[0] && normal && stress;
    }
    return {{"decision", go ? "GO" : "NO_GO"}, {"arms", output}};
}

void verify_coverage(const std::vector<Day>& days, const ArmScores& scores, int h) {
    require(days.size() == 566 && days.front().date == oof_start && days[307].date == dev_end &&
            days[308].date == seen_start && days[483].date == "2026-06-30" &&
            days[484].date == stress_start && days.back().date == cutoff, "Unexpected score calendar identity");
    std::size_t total = 0;
    for (std::size_t t = 0; t < days.size(); ++t) {
        for (std::size_t i = 0; i < days[t].stocks.size(); ++i) {
            const auto& stock = days[t].stocks[i];
            const auto eligible = stock.labels[h].eligible;
            total += eligible;
            for (const auto* name : {fitted_arms[0], fitted_arms[1], "frozen_b0", "frozen_g2"})
                require(std::isfinite(scores.at(name)[t][i]) == eligible, std::string(name) +
                        " does not match the eligible population on " + days[t].date);
            for (const auto* name : {neutral_arm, "frozen_g2_neutral"}) {
                const bool included = eligible && stock.style.industry >= 0 && std::isfinite(stock.style.x[0]);
                require(std::isfinite(scores.at(name)[t][i]) == included,
                        "Neutral score coverage differs on " + days[t].date);
            }
        }
    }
    // The original N04 panel and 1A contract sign this eligible stock-day count.
    require(total == 1'620'080, "Unexpected 1A key count");
}

void write_forecast(const fs::path& path, const std::vector<Day>& days, const Scores& scores, int h) {
    arrow::StringBuilder dates, codes;
    arrow::DoubleBuilder values;
    for (std::size_t t = 0; t < days.size(); ++t) {
        std::vector<std::size_t> order;
        for (std::size_t i = 0; i < days[t].stocks.size(); ++i)
            if (days[t].stocks[i].labels[h].eligible) order.push_back(i);
        std::sort(order.begin(), order.end(), [&](auto a, auto b) {
            return days[t].stocks[a].code < days[t].stocks[b].code;
        });
        for (const auto i : order) {
            check(dates.Append(days[t].date));
            check(codes.Append(stock_name(days[t].stocks[i].code)));
            if (std::isfinite(scores[t][i])) check(values.Append(scores[t][i]));
            else check(values.AppendNull());
        }
    }
    publish_table(path, *arrow::Table::Make(arrow::schema({arrow::field("date", arrow::utf8()),
        arrow::field("code", arrow::utf8()), arrow::field("score", arrow::float64())}),
        {finish(dates), finish(codes), finish(values)}));
}

void run_evaluation(InputData& input, const fs::path& lane, int h, int workers, const std::string& identity) {
    const auto freeze_path = lane / "freeze.json";
    const auto freeze = local_json(freeze_path);
    require(freeze.at("identity") == identity && freeze.at("oof_days") == 308 &&
            freeze.at("feature_columns") == input.base_cols && freeze.at("data_blind_months_opened") == 0 &&
            freeze.at("max_training_date") < dev_end && freeze.at("refit").at("purge") == dev_end,
            "Evaluation requires the signed Development-only freeze");
    auto all = input.load(oof_start, dev_end, {}, false, workers, false);
    require(all.size() == 308, "OOF validation dates differ");
    ArmScores predictions;
    const auto fold_windows = months(all, 0, all.size());
    require(fold_windows.size() == 15 && freeze.at("folds").size() == 15, "OOF fold count differs");
    for (std::size_t i = 0; i < fold_windows.size(); ++i) {
        const auto& f = fold_windows[i];
        const auto& rec = freeze.at("folds").at(i).at("checkpoint");
        require(rec.at("identity") == identity && rec.at("first") == all[f.first].date &&
                rec.at("last") == all[f.last - 1].date, "Frozen OOF checkpoint coverage differs");
        auto oof = checkpoint(lane / (f.name + ".parquet"), rec, all, f.first, f.last);
        for (auto& [arm, scores] : oof)
            predictions[arm].insert(predictions[arm].end(),
                                     std::make_move_iterator(scores.begin()), std::make_move_iterator(scores.end()));
    }
    const auto dev_names = input.industry_names;
    auto test = input.load(seen_start, cutoff, {}, false, workers);
    auto heldout = predict_ensemble(test, h, workers, lane, freeze.at("refit").at("models"));
    for (auto& [arm, scores] : heldout)
        predictions[arm].insert(predictions[arm].end(),
                                 std::make_move_iterator(scores.begin()), std::make_move_iterator(scores.end()));
    for (auto& day : test) std::vector<float>().swap(day.x);
    all.insert(all.end(), std::make_move_iterator(test.begin()), std::make_move_iterator(test.end()));
    auto industries = input.industry_names;
    industries.insert(dev_names.begin(), dev_names.end());

    predictions["frozen_b0"] = historical_b0(input.source, all, h);
    ScoreLookup g2(all, 0, all.size());
    const auto& g2_record = input.spec.at("g2_references").at(horizons[h]);
    auto file = Reader::parquet(input.work_ / "in" / g2_record.at("path").get<std::string>(), g2_record);
    g2.add(*project(*file, {"date", "code", "score"}), "g2", "score");
    predictions["frozen_g2"] = g2.scores("g2");
    for (std::size_t t = 0; t < all.size(); ++t) {
        predictions[neutral_arm].push_back(orthogonalize(all[t], predictions.at(fitted_arms[1])[t], 1));
        predictions["frozen_g2_neutral"].push_back(orthogonalize(all[t], predictions.at("frozen_g2")[t], 1));
    }
    verify_coverage(all, predictions, h);

    std::map<std::string, PortfolioDays> daily;
    for (const auto& [arm, scores] : predictions)
        for (std::size_t t = 0; t < all.size(); ++t)
            daily[arm].push_back(portfolios(all[t], h, scores[t], 0));
    std::vector<Window> windows{{"dev_oof_308", 0, 308}, {"seen_176", 308, 484},
                                {"normal_484", 0, 484}, {"stress_82", 484, 566}};
    for (const auto& month : months(all, 308, all.size()))
        if (month.name.starts_with("2026-")) windows.push_back(month);
    require(windows.size() == 14, "Required January to October 2026 monthly table missing");
    Json output{{"schema", "stage1c-t2-metrics-v1"}, {"horizon", horizons[h]},
        {"freeze_sha256", pub::hash_file(freeze_path).sha256}, {"trial_count", 3},
        {"distinct_model_fits", 800}, {"data_blind_months_opened", 0}, {"fee_bp", fee_bp},
        {"benchmark", "Full SZSE eligible equal-weight midpoint return on the same date"},
        {"hac_lags", 5}, {"rows", Json::array()}, {"daily", Json::array()}};
    for (const auto& [arm, scores] : daily) {
        for (int w = 0; w < static_cast<int>(widths.size()); ++w) {
            for (const auto& window : windows) {
                std::vector<const Portfolio*> value, raw, g2_rows;
                for (auto t = window.first; t < window.last; ++t) {
                    value.push_back(&scores[t][w]);
                    raw.push_back(&daily.at(fitted_arms[0])[t][w]);
                    g2_rows.push_back(&daily.at("frozen_g2")[t][w]);
                }
                auto row = summarize(value, raw, g2_rows, industries);
                row["arm"] = arm;
                row["top_permille"] = widths[w];
                row["segment"] = window.name;
                for (const auto* ref : {fitted_arms[0], fitted_arms[1], "frozen_b0", "frozen_g2", "frozen_g2_neutral"})
                    if (arm != ref) row["paired"][ref] = paired(scores, daily.at(ref), window, w);
                if (arm != "frozen_g2")
                    row["paired_excess_vs_frozen_g2_bp"] = row.at("paired").at("frozen_g2").at("net_excess_vs_pool_mid_bp");
                output["rows"].push_back(std::move(row));
            }
            for (std::size_t t = 0; t < all.size(); ++t) {
                const auto& p = scores[t][w];
                output["daily"].push_back(Json::array({all[t].date, arm, widths[w], p.pool_n, p.ranked,
                    p.selected, p.admitted, p.valued, p.missing_exit, p.net, p.benchmark, p.net - p.benchmark}));
            }
        }
    }
    output["daily_columns"] = {"date", "arm", "top_permille", "pool", "ranked", "selected", "admitted",
                               "priced", "missing_exit", "net_opposite_bp", "pool_mid_bp", "net_excess_bp"};
    output["gate"] = apply_gate(output.at("rows"));
    const auto directory = lane / "predictions";
    fs::create_directories(directory);
    for (const auto* arm : forecasts) {
        const auto dest = directory / (std::string(arm) + ".parquet");
        write_forecast(dest, all, predictions.at(arm), h);
        const auto id = file_identity(dest);
        auto readback = Reader::parquet(dest, id);
        require(readback->parquet_reader()->metadata()->num_rows() == 1'620'080, "Published row count differs");
        output["predictions"][arm] = id;
    }
    write_json(lane / "metrics.json", output);
    std::cout << Json({{"stage", "evaluation_done"}, {"horizon", horizons[h]},
                       {"decision", output.at("gate").at("decision")}}).dump() << std::endl;
}

}  // namespace stage1c::t2

int main(int argc, char** argv) try {
    using namespace stage1c;
    using namespace stage1c::t2;
    require(argc == 6, "Usage: t2 MODE WORK HORIZON WORKERS IDENTITY");
    const std::string mode = argv[1], horizon = argv[3];
    const fs::path root = argv[2];
    const auto workers = std::stoi(argv[4]);
    const std::string identity = argv[5];
    require((horizon == "morning" || horizon == "close") && workers > 0 && workers <= 16 &&
            identity.size() == 64, "Unexpected channel, workers or input fingerprint");
    const int h = horizon == "morning" ? 0 : 1;
    check(arrow::SetCpuThreadPoolCapacity(1));
    lgb_check(LGBM_SetMaxThreads(1));
    if (mode == "smoke") {
        const Reader source;
        smoke_parameters(source.control(g2_freeze_path, g2_freeze_sha));
        return 0;
    }
    InputData input(root, false);
    const auto lane = root / horizon;
    fs::create_directories(lane);
    if (mode == "eval") run_evaluation(input, lane, h, workers, identity);
    else {
        require(mode == "probe" || mode == "dev", "Unknown run mode");
        const auto reference = input.source.control(g2_freeze_path, g2_freeze_sha);
        run_development(input, lane, h, workers, identity, reference, mode);
    }
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 2;
}
