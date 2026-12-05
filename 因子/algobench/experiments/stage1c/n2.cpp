#include "n2_selection.hpp"
#include "n2_retention.hpp"
#include <arrow/util/thread_pool.h>

namespace stage1c::n2 {

inline std::vector<Window> evaluation_windows(const std::vector<Day>& days) {
    require(days.size() == 566 && days.front().date == oof_start && days[307].date == dev_end &&
            days[308].date == seen_start && days[483].date == "2026-06-30" &&
            days[484].date == stress_start && days.back().date == cutoff, "Evaluation calendar differs");
    std::vector<Window> result{{"dev_oof_308", 0, 308}, {"seen_176", 308, 484},
                               {"normal_484", 0, 484}, {"stress_82", 484, 566}};
    for (const auto& month : months(days, 308, days.size()))
        if (month.name.starts_with("2026-")) result.push_back(month);
    require(result.size() == 14, "Expected January to October 2026");
    return result;
}

inline Json downside(const std::vector<const Portfolio*>& observed) {
    double pnl = 0., drawdown = 0., peak = 0.;
    std::vector<double> daily;
    for (const auto* p : observed) {
        if (!std::isfinite(p->net)) continue;
        daily.push_back(p->net);
        pnl += p->net;
        peak = std::max(peak, pnl);
        drawdown = std::max(drawdown, peak-pnl);
    }
    std::sort(daily.begin(), daily.end());
    const auto tail = (daily.size() + 19) / 20;
    const auto tail_mean = tail ? std::accumulate(daily.begin(), daily.begin()+tail, 0.) / tail : missing;
    return {{"valued_calendar_days", daily.size()}, {"daily_unit_funding_drawdown_bp", drawdown},
            {"worst_5pct_daily_net_mean_bp", tail_mean}};
}

inline void add_arm(Json& output, const std::vector<Day>& days, const ArmScores& scores,
                    int h, const std::map<int,std::string>& industries) {
    const auto windows = evaluation_windows(days);
    std::map<std::string, PortfolioDays> daily;
    for (const auto& [name, values] : scores) {
        require(values.size() == days.size(), "Prediction day count differs");
        for (std::size_t t = 0; t < days.size(); ++t)
            daily[name].push_back(portfolios(days[t], h, values[t], 0));
    }
    for (const auto& [name, values] : daily) {
        for (int width = 0; width < static_cast<int>(widths.size()); ++width) {
            for (const auto& window : windows) {
                std::vector<const Portfolio*> observed, raw, neutral;
                for (auto t = window.first; t < window.last; ++t) {
                    observed.push_back(&values[t][width]);
                    raw.push_back(&daily.at("arm0_raw")[t][width]);
                    neutral.push_back(&daily.at("arm0_neutral")[t][width]);
                }
                auto row = summarize(observed, neutral, raw, industries);
                row.erase("paired_net_vs_retrained_raw_bp");
                row.erase("paired_net_vs_frozen_g2_bp");
                row["arm"] = name;
                row["segment"] = window.name;
                row["top_permille"] = widths[width];
                row["downside"] = downside(observed);
                for (const auto* base : {"arm0_raw", "arm0_neutral"})
                    row["paired"][base] = paired(values, daily.at(base), window, width);
                output["rows"].push_back(std::move(row));
            }
            for (std::size_t t = 0; t < days.size(); ++t) {
                const auto& p = values[t][width];
                output["daily"].push_back(Json::array({days[t].date, name, widths[width], p.pool_n,
                    p.ranked, p.selected, p.admitted, p.valued, p.missing_exit, p.net, p.benchmark,
                    p.net - p.benchmark}));
            }
        }
    }
}

inline Scores neutralize(const std::vector<Day>& days, const Scores& raw) {
    Scores result;
    for (std::size_t t = 0; t < days.size(); ++t)
        result.push_back(orthogonalize(days[t], raw[t], 1));
    return result;
}

inline ArmScores baseline_scores(const InputData& input, const std::vector<Day>& days, int h) {
    ScoreLookup lookup(days, 0, days.size());
    const auto& record = input.spec.at("g2_references").at(horizons[h]);
    require(record.at("dates") == 566 && record.at("rows") == 1'620'080, "Missing signed G2 coverage");
    auto file = Reader::parquet(input.work_ / "in" / record.at("path").get<std::string>(), record);
    auto projected = project(*file, {"date", "code", "score"});
    require(projected->num_rows() == record.at("rows"), "Signed G2 row count differs");
    lookup.add(*projected, "arm0_raw", "score");
    auto raw = lookup.scores("arm0_raw");
    auto neutral = neutralize(days, raw);
    std::size_t count = 0;
    for (std::size_t t = 0; t < days.size(); ++t) {
        for (std::size_t i = 0; i < days[t].stocks.size(); ++i) {
            const auto& s = days[t].stocks[i];
            const bool eligible = s.labels[h].eligible;
            require(std::isfinite(raw[t][i]) == eligible && std::isfinite(neutral[t][i]) ==
                    (eligible && s.style.industry >= 0 && std::isfinite(s.style.x[0])),
                    "G2 score support differs on " + days[t].date);
            count += eligible;
        }
    }
    require(count == 1'620'080, "G2 eligible quote support differs");
    return {{"arm0_raw", std::move(raw)}, {"arm0_neutral", std::move(neutral)}};
}

inline Json initial_metrics(int h, const std::string& identity) {
    return {{"schema", "n2-g2-evaluation-v1"}, {"horizon", horizons[h]}, {"identity", identity},
        {"old_g2_feature_count", 378}, {"old_g2_members", 25}, {"fees_bp", fee_bp}, {"hac_lag", 5},
        {"rows", Json::array()}, {"daily", Json::array()},
        {"daily_columns", {"date", "arm", "top_permille", "pool", "ranked", "selected", "admitted",
                          "priced", "missing_exit", "net_opposite_bp", "pool_mid_bp", "net_excess_bp"}}};
}

void run_baseline(InputData& input, int h, int workers, const std::string& identity) {
    auto days = input.load(oof_start, cutoff, {}, false, workers, false, IndustryCutoff::PreviousSession);
    evaluation_windows(days);
    const auto scores = baseline_scores(input, days, h);
    auto result = initial_metrics(h, identity);
    result["industry_cutoff"] = "snapshot_date <= previous_signed_trading_session";
    result["industry_snapshot_dates"] = input.industry_dates;
    add_arm(result, days, scores, h, input.industry_names);
    const auto lane = input.work_ / "out" / horizons[h];
    fs::create_directories(lane);
    for (const auto& [name, values] : scores) {
        const auto path = lane / (name + ".parquet");
        write_forecast(path, days, values, h);
        auto id = t2::file_identity(path);
        auto file = Reader::parquet(path, id);
        require(file->parquet_reader()->metadata()->num_rows() == 1'620'080, "Forecast readback differs");
        result["predictions"][name] = std::move(id);
    }
    write_json(lane / "baseline.json", result);
}

inline std::vector<Day> keys_and_labels(const std::vector<MatrixDay>& data) {
    std::vector<Day> days;
    days.reserve(data.size());
    for (const auto& row : data) days.push_back(row.day);
    return days;
}

inline std::vector<std::string> column_ids(const InputData& input, bool include_arm2) {
    const auto& groups = input.spec.at("n2").at("groups");
    auto result = groups.at("G2").get<std::vector<std::string>>();
    const auto& g1 = groups.at("G1");
    for (const auto& v : g1) result.push_back(v);
    if (include_arm2) for (const auto& v : groups.at("eligible_arm2")) result.push_back(v);
    if (include_arm2 && groups.contains("xday")) for (const auto& v : groups.at("xday")) result.push_back(v);
    return result;
}

Scores historical_subset(const InputData& input, const std::vector<Day>& days, std::size_t first,
                         std::size_t last, int h) {
    const auto& g2 = input.spec.at("g2_references").at(horizons[h]);
    auto file = Reader::parquet(input.work_ / "in" / g2.at("path").get<std::string>(), g2);
    ScoreLookup lookup(days, first, last, true);
    lookup.add(*project(*file, {"date", "code", "score"}), "g2", "score");
    return lookup.scores("g2");
}

void verify_fitted_coverage(const std::vector<Day>& days, const Scores& scores, std::size_t first, int h) {
    for (std::size_t j = 0; j < scores.size(); ++j) {
        const auto& day = days.at(j + first);
        require(scores[j].size() == day.stocks.size(), "Prediction row count differs on " + day.date);
        for (std::size_t i = 0; i < day.stocks.size(); ++i)
            require(std::isfinite(scores[j][i]) == day.stocks[i].labels[h].eligible,
                    "Unexpected score support on " + day.date);
    }
}

Json compare_probe(const Scores& fitted, const Scores& historical) {
    Moments moments;
    double mae = 0., max_delta = 0.;
    std::size_t identical = 0;
    for (std::size_t t = 0; t < fitted.size(); ++t) {
        for (std::size_t i = 0; i < fitted[t].size(); ++i) {
            const double a = fitted[t][i], b = historical.at(t).at(i);
            require(std::isfinite(a) == std::isfinite(b), "Arm 0 reproduction reference rows differ");
            if (!std::isfinite(a)) continue;
            const auto delta = std::abs(a - b);
            moments.add(a, b);
            mae += delta;
            max_delta = std::max(max_delta, delta);
            identical += a == b;
        }
    }
    require(moments.n > 0, "No common scores for the control parity check");
    return {{"rows", moments.n}, {"equal", identical}, {"mae", mae / moments.n},
            {"maximum_abs_delta", max_delta}, {"pearson", moments.correlation()}};
}

void run_probe(InputData& input, int h, int workers, const std::string& identity) {
    const auto columns = signed_columns(input, column_ids(input, false));
    auto data = load_matrix(input, columns, start, "2024-07-31", workers);
    auto days = keys_and_labels(data);
    require(days.size() == 140 && days[117].date == oof_start, "Representative fold calendar differs");
    const auto signed_g2 = input.source.control(t2::g2_freeze_path, t2::g2_freeze_sha);
    const auto members = t2::members_for(signed_g2, h);
    const auto original = historical_subset(input, days, 117, days.size(), h);
    auto [arm0, receipt0] = fit_arm(data, h, 117, data.size(), arm_columns(columns, {}), columns, members, workers);
    const auto g1 = input.spec.at("n2").at("groups").at("G1").get<std::vector<std::string>>();
    auto [arm1, receipt1] = fit_arm(data, h, 117, data.size(), arm_columns(columns, g1), columns, members, workers);
    verify_fitted_coverage(days, arm0, 117, h);
    verify_fitted_coverage(days, arm1, 117, h);
    const auto path = input.work_ / "out" / horizons[h] / "probe";
    fs::create_directories(path);
    const ArmScores controls{{"arm0_reproduced", arm0}, {"arm1", arm1}};
    const auto file = path / "2024-07.parquet";
    write_scores(file, days, 117, days.size(), controls);
    Json result{{"identity", identity}, {"arm0", receipt0}, {"arm1", receipt1},
                {"arm0_signed_parity", compare_probe(arm0, original)}, {"checkpoint", t2::file_identity(file)}};
    write_json(path / "2024-07.json", result);
    std::cout << Json({{"stage", "representative_fold_completed"}, {"arm0_signed_parity", result.at("arm0_signed_parity")},
        {"arm0_fit_s", receipt0.at("wall_s")}, {"arm1_fit_s", receipt1.at("wall_s")}}).dump() << std::endl;
}

Json build_folds(const fs::path& lane, const std::vector<MatrixDay>& matrix, const std::vector<Day>& days,
                 const std::string& name, const std::vector<std::string>& added,
                 const std::vector<FeatureSpec>& columns, const std::string& identity,
                 const std::vector<const Json*>& members, int h, int workers) {
    const auto selected = arm_columns(columns, added);
    const auto folds = months(days, 117, days.size());
    const auto root = lane / name;
    fs::create_directories(root);
    Json receipts = Json::array();
    Scores oof;
    const auto fit_checkpoint = [&](const Window& fold, int slots) {
        const auto file = root / (fold.name + ".parquet");
        const auto detail = root / (fold.name + ".json");
        if (!fs::exists(detail)) {
            auto [scores, training] = fit_arm(matrix, h, fold.first, fold.last, selected, columns, members, slots);
            verify_fitted_coverage(days, scores, fold.first, h);
            write_scores(file, days, fold.first, fold.last, {{name, std::move(scores)}});
            const auto checkpoint = t2::file_identity(file);
            training["checkpoint"] = checkpoint;
            training["checkpoint"].update({{"identity", identity}, {"additions", added}, {"arms", {name}},
                {"first", days[fold.first].date}, {"last", days[fold.last-1].date}});
            write_json(detail, training);
        }
    };
    // Two expanding folds keep otherwise idle binning slots occupied. The
    // narrow input matrices are shared read-only and neither fit uses the
    // other's labels or LightGBM handles.
    for (std::size_t first = 0; first < folds.size();) {
        const auto paired_work = std::min<std::size_t>(workers >= 16 ? 2 : 1, folds.size() - first);
        t2::parallel_work(paired_work, static_cast<int>(paired_work), [&](std::size_t i) {
            fit_checkpoint(folds[first + i], workers / static_cast<int>(paired_work));
        });
        for (std::size_t i = first; i < first + paired_work; ++i) {
            const auto& fold = folds[i];
            const auto file = root / (fold.name + ".parquet");
            const auto detail = root / (fold.name + ".json");
            const auto result = local_json(detail);
            const auto& rec = result.at("checkpoint");
            require(rec.at("identity") == identity && rec.at("additions") == added &&
                    rec.at("first") == days[fold.first].date && rec.at("last") == days[fold.last-1].date,
                    "Fold checkpoint identity differs");
            auto chunk = checkpoint(file, rec, days, fold.first, fold.last).at(name);
            verify_fitted_coverage(days, chunk, fold.first, h);
            oof.insert(oof.end(), std::make_move_iterator(chunk.begin()), std::make_move_iterator(chunk.end()));
            receipts.push_back(result);
            std::cout << Json({{"stage", "dev_fold_done"}, {"arm", name}, {"month", fold.name},
                               {"fit_s", result.at("wall_s")}, {"fit_rows", result.at("fit_rows")}}).dump() << std::endl;
        }
        first += paired_work;
    }
    const auto freeze = root / "freeze.json";
    if (!fs::exists(freeze)) {
        const auto model_root = root / "models";
        fs::create_directories(model_root);
        auto [unused, refit] = fit_arm(matrix, h, days.size(), days.size(), selected, columns, members, workers, model_root);
        write_json(freeze, {{"identity", identity}, {"arm", name}, {"features", selected.size()},
            {"additions", added}, {"train_sessions", days.size()}, {"oof_sessions", oof.size()},
            {"fit_last", days.back().date}, {"folds", receipts}, {"refit", refit}});
    }
    return local_json(freeze);
}

Scores load_oof(const fs::path& lane, const std::string& arm, const std::vector<Day>& dates,
                std::size_t offset, const Json& freeze, int h) {
    const auto windows = months(dates, offset, offset + 308);
    require(freeze.at("fit_last") == dev_end && freeze.at("oof_sessions") == 308 &&
            freeze.at("folds").size() == windows.size() && freeze.at("arm") == arm,
            "Model freeze does not bind all Development sessions");
    Scores result;
    for (std::size_t i = 0; i < windows.size(); ++i) {
        const auto& f = windows[i];
        const auto& rec = freeze.at("folds").at(i).at("checkpoint");
        require(rec.at("identity") == freeze.at("identity") && rec.at("first") == dates[f.first].date &&
                rec.at("last") == dates[f.last-1].date, "Signed OOF date order differs");
        auto values = checkpoint(lane / arm / (f.name + ".parquet"), rec, dates, f.first, f.last).at(arm);
        verify_fitted_coverage(dates, values, f.first, h);
        result.insert(result.end(), std::make_move_iterator(values.begin()), std::make_move_iterator(values.end()));
    }
    return result;
}

void run_development(InputData& input, int h, int workers, const std::string& identity) {
    const auto columns = signed_columns(input, column_ids(input, true));
    auto matrix = load_matrix(input, columns, start, dev_end, workers);
    const auto days = keys_and_labels(matrix);
    require(days.size() == 425 && days[117].date == oof_start, "Unexpected Development calibration calendar");
    const auto signed_g2 = input.source.control(t2::g2_freeze_path, t2::g2_freeze_sha);
    const auto members = t2::members_for(signed_g2, h);
    const auto lane = input.work_ / "out" / horizons[h];
    const auto& g1 = input.spec.at("n2").at("groups").at("G1");
    const auto [arm2, selection] = choose_arm2(input, matrix, columns, h, workers);
    write_json(lane / "arm2-selection.json", selection);
    const bool xday = input.spec.at("n2").at("groups").contains("xday");
    if (xday) {
        const auto [unused, diagnostics] = choose_arm2(input, matrix, columns, h, workers, "xday");
        write_json(lane / "xday-dev-diagnostics.json", diagnostics);
    }
    Json arms = Json::object();
    if (xday) {
        const auto& additions = input.spec.at("n2").at("groups").at("xday");
        arms["arm3_xday_only"] = build_folds(lane, matrix, days, "arm3_xday_only", additions, columns, identity, members, h, workers);
    }
    arms["arm1"] = build_folds(lane, matrix, days, "arm1", g1, columns, identity, members, h, workers);
    if (!arm2.empty()) arms["arm2"] = build_folds(lane, matrix, days, "arm2", arm2, columns, identity, members, h, workers);
    const auto old = historical_subset(input, days, 117, days.size(), h);
    Json dev_judgment = Json::object();
    std::vector<std::pair<double, std::string>> order;
    for (const auto& [arm, freeze] : arms.items()) {
        const auto oof = load_oof(lane, arm, days, 117, freeze, h);
        std::array<std::vector<double>,2> delta;
        for (std::size_t i = 0; i < oof.size(); ++i) {
            const auto& day = days[i+117];
            const auto improved = portfolios(day, h, orthogonalize(day, oof[i], 1), 0);
            const auto old_g2 = portfolios(day, h, orthogonalize(day, old[i], 1), 0);
            for (std::size_t c = 0; c < delta.size(); ++c) delta[c].push_back(improved[c].net - old_g2[c].net);
        }
        const auto top1 = hac(delta[0]), top25 = hac(delta[1]);
        require(top1.n == 308 && top25.n == 308, "Arm comparison is missing a Dev score day");
        order.emplace_back((top1.m + top25.m) / 2, arm);
        dev_judgment[arm] = {{"top_1pct", estimate(top1)}, {"top_2p5pct", estimate(top25)},
                             {"selection_mean_bp", order.back().first}};
    }
    std::sort(order.begin(), order.end(), std::greater<>());
    std::vector<std::string> parents, union_columns;
    if (order.size() >= 2) {
        for (std::size_t i = 0; i < 2; ++i) {
            parents.push_back(order[i].second);
            for (const auto& feature : arms.at(parents.back()).at("additions").get<std::vector<std::string>>())
                if (std::find(union_columns.begin(), union_columns.end(), feature) == union_columns.end())
                    union_columns.push_back(feature);
        }
        write_json(lane / "arm4-selection.json", {{"parents", parents}, {"additions", union_columns},
            {"only_used_through", dev_end}, {"individual_dev_only_judgments", dev_judgment}});
        arms["arm4"] = build_folds(lane, matrix, days, "arm4", union_columns, columns, identity, members, h, workers);
    }
    Json index = Json::object();
    for (const auto& [name, freeze] : arms.items()) index[name] = t2::file_identity(lane / name / "freeze.json");
    write_json(lane / "experiment-freeze.json", {{"identity", identity}, {"arms", index},
        {"trained_through", dev_end}, {"trial_count_excluding_reference_refit", index.size()},
        {"dev_portfolio_judgment", dev_judgment}});
}

inline bool lower_above(const Json& statistic, int days, double threshold, bool inclusive = false) {
    const auto& lower = statistic.at("ci95").at(0);
    return statistic.at("n") == days && lower.is_number() &&
        (inclusive ? lower.get<double>() >= threshold : lower.get<double>() > threshold);
}

Json gate(const Json& output, const Json& arms) {
    Json checks = Json::object();
    std::vector<std::pair<double, std::string>> successes;
    for (const auto& [name, _] : arms.items()) {
        for (const int width : {10,25}) {
            const auto get = [&](const std::string& arm, const char* window) -> const Json& {
                for (const auto& row : output.at("rows"))
                    if (row.at("arm") == arm && row.at("segment") == window && row.at("top_permille") == width)
                        return row;
                throw std::runtime_error("Missing required gate row");
            };
            const auto treatment = name + "_neutral";
            const auto paired_net = [&](const char* window) -> const Json& {
                return get(treatment, window).at("paired").at("arm0_neutral").at("net_opposite_bp");
            };
            const auto improve = [&](const char* window, int days) {
                const auto& x = paired_net(window);
                return lower_above(x, days, 0.) && x.at("mean").get<double>() >= 2.;
            };
            const auto& july_base = get("arm0_neutral", "2026-07");
            const bool normal = lower_above(paired_net("normal_484"), 484, -2., true);
            const bool seen = improve("seen_176", 176), stress = improve("stress_82", 82);
            const bool july = july_base.at("net_opposite_bp").at("mean").get<double>() < 0. &&
                lower_above(paired_net("2026-07"), july_base.at("calendar_days").get<int>(), 0.);
            checks[name].push_back({{"top_permille", width}, {"normal_noninferior", normal},
                {"seen_improved", seen}, {"stress_improved", stress}, {"july_loss_reduced", july},
                {"passed", normal && (seen || stress || july)}});
            if (normal && (seen || stress || july))
                successes.emplace_back(paired_net("normal_484").at("mean").get<double>(), name);
        }
    }
    std::sort(successes.begin(), successes.end(), std::greater<>());
    return {{"decision", successes.empty() ? "NO_GO" : "GO"}, {"checks", checks},
            {"winner", successes.empty() ? Json(nullptr) : Json(successes.front().second)}};
}

void evaluate_frozen(InputData& input, int h, int workers, const std::string& identity) {
    const auto lane = input.work_ / "out" / horizons[h];
    const auto& index = local_json(lane / "experiment-freeze.json");
    require(index.at("identity") == identity && index.at("trained_through") == dev_end,
            "Frozen evaluation requires the same matrix contract and native executable");
    auto ids = input.spec.at("n2").at("groups").at("G2").get<std::vector<std::string>>();
    std::map<std::string, Json> freezes;
    std::set<std::string> chosen;
    for (const auto& [arm, receipt] : index.at("arms").items()) {
        const auto path = lane / arm / "freeze.json";
        require(receipt == t2::file_identity(path), "Frozen arm digest differs");
        const auto freeze = local_json(path);
        require(freeze.at("identity") == identity && freeze.at("fit_last") == dev_end,
                "Cannot open held-out data without a Development-only model freeze");
        for (const auto& col : freeze.at("additions")) chosen.insert(col);
        freezes.emplace(arm, freeze);
    }
    for (const auto& col : column_ids(input, true)) if (chosen.erase(col)) ids.push_back(col);
    require(chosen.empty(), "Frozen arm contains unknown model columns");
    const auto columns = signed_columns(input, ids);
    auto days = input.load(oof_start, dev_end, {}, false, workers, false, IndustryCutoff::PreviousSession);
    auto industries = input.industry_names;
    auto test = load_matrix(input, columns, seen_start, cutoff, workers);
    require(days.size() == 308 && test.size() == 258, "Frozen held-out calendar differs");
    for (const auto& m : test) days.push_back(m.day);
    industries.insert(input.industry_names.begin(), input.industry_names.end());
    auto predictions = baseline_scores(input, days, h);
    for (const auto& [arm, freeze] : freezes) {
        auto oof = load_oof(lane, arm, days, 0, freeze, h);
        const auto selected = arm_columns(columns, freeze.at("additions"));
        require(selected.size() == freeze.at("features"), "Frozen model matrix width differs");
        auto hold = predict_arm(test, h, selected, lane / arm / "models", freeze.at("refit").at("members"), workers);
        verify_fitted_coverage(days, hold, 308, h);
        oof.insert(oof.end(), std::make_move_iterator(hold.begin()), std::make_move_iterator(hold.end()));
        predictions[arm + "_neutral"] = neutralize(days, oof);
        predictions[arm + "_raw"] = std::move(oof);
    }
    auto result = initial_metrics(h, identity);
    result["freeze_identity"] = t2::file_identity(lane / "experiment-freeze.json");
    result["fits"] = index.at("arms");
    add_arm(result, days, predictions, h, industries);
    result["gate"] = gate(result, index.at("arms"));
    if (const auto& winner = result.at("gate").at("winner"); winner.is_string()) {
        for (const auto* mode : {"_raw", "_neutral"}) {
            const auto name = winner.get<std::string>() + mode;
            const auto path = lane / (name + ".parquet");
            write_forecast(path, days, predictions.at(name), h);
            const auto rec = t2::file_identity(path);
            auto readback = Reader::parquet(path, rec);
            require(readback->parquet_reader()->metadata()->num_rows() == 1'620'080, "Winner key count differs");
            result["predictions"][name] = rec;
        }
    }
    write_json(lane / "comparison.json", result);
}

void bind_retention(const fs::path& work) {
    const auto path = work / "retention/retention-receipt.json";
    const auto receipt = local_json(path);
    require(receipt.at("last") == cutoff && receipt.at("scope") == "stock" &&
            receipt.at("family") == "FAM-XDAY-RETENTION-002", "Incomplete new-family receipt");
    auto contract = local_json(work / "in/matrix-contract.json");
    auto& n2 = contract.at("n2");
    n2["groups"]["xday"] = receipt.at("features");
    n2["retention_receipt"] = t2::file_identity(path);
    for (const auto* id : retention_columns)
        n2["columns"][id] = {{"variant_id", id}, {"family_id", "FAM-XDAY-RETENTION-002"},
            {"scope", "stock"}, {"type", "continuous"}, {"column", id},
            {"source", {{"owner", "task"}, {"objects", receipt.at("objects")}}}};
    write_json(work / "in/matrix-contract-xday.json", contract);
}

}  // namespace stage1c::n2

#include "w2.hpp"

int main(int argc, char** argv) try {
    using namespace stage1c;
    using namespace stage1c::n2;
    require(argc == 6, "Usage: n2 MODE WORK HORIZON WORKERS IDENTITY");
    const std::string mode = argv[1], horizon = argv[3], identity = argv[5];
    const fs::path work = argv[2];
    const int workers = std::stoi(argv[4]);
    require((horizon == "morning" || horizon == "close") && workers >= 1 && workers <= 16 &&
            identity.size() == 64, "Unexpected channel, worker count or identity");
    check(arrow::SetCpuThreadPoolCapacity(1));
    lgb_check(LGBM_SetMaxThreads(1));
    if (mode == "smoke" || mode == "smoke-aug") {
        const Reader source;
        const auto frozen = source.control(t2::g2_freeze_path, t2::g2_freeze_sha);
        if (mode == "smoke") t2::smoke_parameters(frozen, 378, 1.);
        else {
            InputData input(work, false, "in/matrix-contract.json");
            const auto columns = signed_columns(input, column_ids(input, false));
            const auto& g1 = input.spec.at("n2").at("groups").at("G1");
            const auto chosen = arm_columns(columns, g1);
            t2::smoke_parameters(frozen, static_cast<int>(chosen.size()), 1., categories_for(chosen, columns));
        }
    } else if (mode == "baseline") {
        InputData input(work, false);
        run_baseline(input, horizon == "morning" ? 0 : 1, workers, identity);
    } else if (mode == "retention-probe" || mode == "retention") {
        InputData input(work, false);
        const bool sample = mode == "retention-probe";
        produce_retention(input, work / (sample ? "retention-probe" : "retention"),
                          sample ? "2024-07-31" : cutoff, workers);
        if (!sample) bind_retention(work);
    } else if (mode == "w2-probe" || mode == "w2-dev" || mode == "w2-eval") {
        InputData input(work,false,"in/w2-matrix-contract.json");
        const int h=horizon=="morning"?0:1;
        if (mode=="w2-probe") w2_probe(input,h,workers,identity);
        else if (mode=="w2-dev") w2_dev(input,h,workers,identity);
        else w2_eval(input,h,workers,identity);
    } else if (mode == "probe" || mode == "dev" || mode == "eval") {
        const auto matrix = work / "in/matrix-contract-xday.json";
        InputData input(work, false, mode != "probe" && fs::is_regular_file(matrix) ? matrix : "in/matrix-contract.json");
        const int h = horizon == "morning" ? 0 : 1;
        if (mode == "probe") run_probe(input, h, workers, identity);
        else if (mode == "dev") run_development(input, h, workers, identity);
        else evaluate_frozen(input, h, workers, identity);
    } else {
        throw std::runtime_error("Unknown N2 run mode");
    }
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 2;
}
