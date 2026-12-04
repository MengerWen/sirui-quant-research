#include "../stage1c/n2_selection.hpp"
#include "projection.hpp"

#include <arrow/util/thread_pool.h>

namespace {
using namespace stage1c;
using namespace stage1c::n2;
constexpr std::size_t base_width = 378;
constexpr std::size_t dev_days = 30;
constexpr std::size_t warmup = 6;
constexpr std::size_t added_width = stage2b::projections.size() * 2;
constexpr int horizon = 0;

std::vector<std::string> names() {
    const std::array bindings{"all", "ten_ticks", "proportion"};
    std::vector<std::string> result;
    for (const std::string_view side : {"buy", "sell"}) {
        for (const auto& p : stage2b::projections) {
            result.push_back(std::string(side) + "_" + bindings.at(p.binding) + "_" + p.field
                + (p.denominator ? "_ratio" : ""));
        }
    }
    return result;
}

void append_stage2b(MatrixDay& item, const fs::path& path) {
    std::ifstream stream(path, std::ios::binary);
    require(stream.good(), "missing daily Stage 2B feature receipt");
    using Features = std::array<double, added_width>;
    std::map<int, Features> stock;
    std::string line;
    while (std::getline(stream, line)) {
        const auto tab = line.find('\t');
        require(tab == 6, "invalid Stage 2B stock key");
        auto [it, inserted] = stock.try_emplace(stock_code(line.substr(0, tab)));
        require(inserted, "duplicate Stage 2B feature key");
        auto start = tab + 1;
        for (auto& value : it->second) {
            const auto finish = line.find('\t', start);
            const auto field = line.substr(start, finish == line.npos ? finish : finish - start);
            std::size_t used = 0;
            value = std::stod(field, &used);
            require(used == field.size() && !std::isinf(value), "invalid Stage 2B numeric value");
            start = finish == line.npos ? finish : finish + 1;
        }
        require(start == line.npos, "Stage 2B field count differs");
    }

    const auto rows = item.day.stocks.size();
    constexpr auto width = base_width + added_width;
    require(item.values.size() == rows * base_width, "original G2 matrix width differs");
    std::vector<double> values(rows * width, missing);
    for (std::size_t i = 0; i < rows; ++i) {
        std::copy_n(item.values.data() + i * base_width, base_width, values.data() + i * width);
        const auto found = stock.find(item.day.stocks[i].code);
        if (found != stock.end())
            std::copy(found->second.begin(), found->second.end(), values.data() + i * width + base_width);
    }
    for (std::size_t c = base_width; c < width; ++c) {
        std::vector<std::size_t> positions;
        std::vector<double> observed;
        for (std::size_t i = 0; i < rows; ++i) {
            const auto v = values[i * width + c];
            if (!std::isfinite(v)) continue;
            observed.push_back(v);
            positions.push_back(i);
        }
        if (observed.size() > 1) t2::r1_scale(observed, true);
        for (std::size_t i = 0; i < observed.size(); ++i) values[positions[i] * width + c] = observed[i];
    }
    item.values = std::move(values);
}

std::vector<bool> feature_support(const MatrixDay& item) {
    constexpr auto width = base_width + added_width;
    std::vector<bool> available;
    for (std::size_t i = 0; i < item.day.stocks.size(); ++i) {
        const auto* last = item.values.data() + (i+1) * width;
        available.push_back(std::any_of(last - added_width, last, [](double v) { return std::isfinite(v); }));
    }
    return available;
}

Scores signed_g2(const InputData& input, const std::vector<Day>& days) {
    const auto& record = input.spec.at("g2_references").at("morning");
    auto file = Reader::parquet(input.work_ / "in" / record.at("path").get<std::string>(), record);
    auto data = project(*file, {"date", "code", "score"});
    require(data->num_rows() == 1'620'080, "signed G2 population differs");
    ScoreLookup keys(days, 0, days.size(), true);
    keys.add(*data, "g2", "score");
    auto scores = keys.scores("g2");
    for (std::size_t t = 0; t < days.size(); ++t)
        for (std::size_t i = 0; i < days[t].stocks.size(); ++i)
            require(std::isfinite(scores[t][i]) == days[t].stocks[i].labels[horizon].eligible,
                "signed G2 forecast support differs");
    return scores;
}

double rank_pic(const Day& day, const std::vector<double>& x, const std::vector<double>& y,
                const std::vector<double>& g2, const std::vector<std::size_t>& rows) {
    if (rows.size() < 100) return missing;
    std::array<std::vector<double>, 3> data{ranks(x), ranks(y), ranks(g2)};
    for (auto& v : data) {
        std::vector<double> aligned(day.stocks.size(), missing);
        for (std::size_t i = 0; i < rows.size(); ++i) aligned[rows[i]] = v[i];
        const auto controls = orthogonalize(day, aligned, 1);
        v.clear();
        for (const auto i : rows) v.push_back(controls[i]);
    }
    const auto xy = pearson(data[0], data[1]);
    const auto xg = pearson(data[0], data[2]);
    const auto yg = pearson(data[1], data[2]);
    const auto variance = (1. - xg*xg) * (1. - yg*yg);
    return variance > 1e-12 ? (xy - xg*yg) / std::sqrt(variance) : missing;
}

Json diagnostics(const std::vector<MatrixDay>& matrix, const Scores& g2,
                 const std::vector<std::string>& baseline_names, int workers) {
    const auto feature_names = names();
    std::vector<Json> all(added_width);
    t2::parallel_work(added_width, workers, [&](std::size_t feature) {
        std::array<Moments, base_width + 1> pairs{};
        std::vector<double> pic;
        std::size_t eligible = 0, available = 0, varying = 0;
        for (std::size_t t = 0; t < dev_days; ++t) {
            const auto& [day, values] = matrix[t];
            std::vector<double> x, y, g;
            std::vector<std::size_t> rows;
            double lo = std::numeric_limits<double>::infinity(), hi = -lo;
            for (std::size_t i = 0; i < day.stocks.size(); ++i) {
                const auto& labels = day.stocks[i].labels[horizon];
                if (!labels.eligible) continue;
                ++eligible;
                const auto* row = values.data() + i * (base_width + added_width);
                const auto v = row[base_width + feature];
                if (!std::isfinite(v)) continue;
                ++available;
                lo = std::min(lo, v);
                hi = std::max(hi, v);
                for (std::size_t c = 0; c < base_width; ++c)
                    if (std::isfinite(row[c])) pairs[c].add(v, row[c]);
                const auto old = g2[t][i];
                pairs.back().add(v, old);
                if (!std::isfinite(labels.raw) || labels.no_long || day.stocks[i].style.industry < 0 ||
                    !std::isfinite(day.stocks[i].style.x[0])) continue;
                rows.push_back(i);
                x.push_back(v);
                y.push_back(labels.raw);
                g.push_back(old);
            }
            varying += hi > lo;
            pic.push_back(rank_pic(day, x, y, g, rows));
        }
        double maximum = -1;
        std::size_t strongest = 0, compared = 0;
        for (std::size_t i = 0; i < pairs.size(); ++i) {
            if (pairs[i].n < 1000) continue;
            const auto value = std::abs(pairs[i].correlation());
            if (!std::isfinite(value)) continue;
            ++compared;
            if (value > maximum) {
                strongest = i;
                maximum = value;
            }
        }
        all[feature] = {{"id", feature_names[feature]}, {"eligible", eligible}, {"available", available},
            {"coverage", double(available)/eligible}, {"varying_days", varying}, {"comparison_count", compared},
            {"max_abs_pearson", compared ? Json(maximum) : Json(nullptr)},
            {"max_pair_count", compared ? Json(pairs[strongest].n) : Json(nullptr)},
            {"strongest_baseline_column", compared ? Json(baseline_names[strongest]) : Json(nullptr)},
            {"signed_g2_score_pearson", pairs.back().correlation()},
            {"partial_rank_ic", estimate(hac(pic))}};
    });
    return all;
}

PortfolioDays evaluate_scores(const std::vector<Day>& days, const Scores& scores, bool neutral,
                              std::size_t skip_initial) {
    PortfolioDays result(days.size());
    for (std::size_t t = skip_initial; t < days.size(); ++t)
        result[t] = portfolios(days[t], horizon, neutral ? orthogonalize(days[t], scores[t], 1) : scores[t], 0);
    return result;
}

Json portfolio_data(const PortfolioDays& values, const std::vector<Day>& days) {
    Json result = Json::array();
    for (std::size_t t = 0; t < days.size(); ++t) {
        Json buckets;
        for (int k = 0; k < 2; ++k) {
            const auto& p = values[t][k];
            buckets[std::to_string(widths[k])] = {{"net_bp", p.net}, {"pool", p.pool_n}, {"ranked", p.ranked},
                {"selected", p.selected}, {"admitted", p.admitted}, {"valued", p.valued},
                {"missing_exit", p.missing_exit}, {"excess_bp", p.net - p.benchmark}};
        }
        result.push_back({{"date", days[t].date}, {"buckets_permille", buckets}});
    }
    return result;
}

Json compare(const PortfolioDays& arm, const PortfolioDays& baseline, const Window& window, int k,
             const std::set<std::string>& excluded, const std::vector<Day>& days, bool supported_only) {
    std::vector<double> a, b, deltas;
    for (std::size_t t = window.first; t < window.last; ++t) {
        if (!std::isfinite(arm[t][k].net) || !std::isfinite(baseline[t][k].net) ||
            (supported_only && excluded.contains(days[t].date))) {
            deltas.push_back(missing);
            continue;
        }
        a.push_back(arm[t][k].net);
        b.push_back(baseline[t][k].net);
        deltas.push_back(a.back() - b.back());
    }
    const auto stat = hac(deltas);
    auto stats = estimate(stat);
    stats["p_two_sided"] = std::isfinite(stat.t) ? std::erfc(std::abs(stat.t) / std::sqrt(2.)) : missing;
    return {{"paired", stats}, {"arm_net_mean_bp", mean(a)}, {"baseline_net_mean_bp", mean(b)},
            {"planned_dates", window.last - window.first}};
}
}  // namespace

int main(int argc, char** argv) try {
    require(argc == 3, "usage: stage2b_model smoke|run WORK");
    const std::string mode = argv[1];
    const fs::path work = argv[2];
    const InputData read_only_input(work, false, "in/matrix-contract.json");
    const auto frozen = read_only_input.source.control(t2::g2_freeze_path, t2::g2_freeze_sha);
    const auto g2ids = read_only_input.spec.at("n2").at("groups").at("G2").get<std::vector<std::string>>();
    const auto old_columns = signed_columns(read_only_input, g2ids);
    auto columns = old_columns;
    for (const auto& name : names()) columns.push_back({name, "Stage 2B", {{"scope", "stock"}, {"type", "continuous"}}, "", {}});
    std::vector<std::size_t> base(base_width), joint(base_width + added_width);
    std::iota(base.begin(), base.end(), 0);
    std::iota(joint.begin(), joint.end(), 0);
    check(arrow::SetCpuThreadPoolCapacity(1));
    lgb_check(LGBM_SetMaxThreads(1));
    if (mode == "smoke") {
        t2::smoke_parameters(frozen, joint.size(), 1., categories_for(joint, columns));
        return 0;
    }
    require(mode == "run", "unknown Stage 2B model mode");
    std::ifstream cgroup("/proc/self/cgroup");
    std::string scope;
    std::getline(cgroup, scope);
    require(scope.find("/guard-n5-stage2b-model-") != scope.npos && scope.ends_with(".scope"),
            "model fitting requires the shared project guard");
    constexpr int workers = 16;
    const auto selection = local_json(work / "selection.json");
    std::vector<std::string> dates;
    for (const auto& row : selection.at("dates")) dates.push_back(row.at("date").get<std::string>());
    require(dates.size() == 60 && dates.at(29) <= dev_end && dates.at(30) >= seen_start &&
            dates.at(47) < stress_start && dates.at(48) >= stress_start && dates.back() <= cutoff, "invalid study split");
    InputData input(work, false, "in/matrix-contract.json");
    const std::vector<std::string> development(dates.begin(), dates.begin()+dev_days);
    auto matrix = load_matrix_days(input, old_columns,
        input.load_selected(development, {}, false, workers, false, IndustryCutoff::PreviousSession), workers);
    auto snapshots = input.industry_dates;
    std::vector<Day> days;
    std::vector<std::vector<bool>> availability;
    std::set<std::string> unsupported_days;
    const auto load_features = [&](MatrixDay& day) {
        append_stage2b(day, work / "features" / (day.day.date + ".tsv"));
        availability.push_back(feature_support(day));
        if (std::none_of(availability.back().begin(), availability.back().end(), [](bool x) { return x; }))
            unsupported_days.insert(day.day.date);
        days.push_back(day.day);
    };
    for (auto& day : matrix) {
        load_features(day);
    }
    auto g2 = signed_g2(input, days);
    auto baseline_names = input.base_cols;
    baseline_names.insert(baseline_names.end(), g2ids.begin(), g2ids.end());
    baseline_names.push_back("signed_g2_score");
    auto diagnostic = diagnostics(matrix, g2, baseline_names, workers);
    write_json(work / "dev-diagnostics.json", diagnostic);
    auto members = t2::members_for(frozen, horizon);
    const auto root = work / "n5-models";
    fs::create_directories(root);
    const std::array<std::string, 3> arm_names{"equal_capacity_378", "joint_408", "signed_g2_residual_408"};
    ArmScores fitted;
    Json receipt;
    for (const auto& arm : arm_names) {
        const auto& columns_used = arm == arm_names[0] ? base : joint;
        const auto* residual = arm == arm_names[2] ? &g2 : nullptr;
        auto& output = fitted[arm];
        output.resize(warmup);
        for (std::size_t start = warmup; start < dev_days; start += warmup) {
            const auto prev = std::lower_bound(input.calendar.begin(), input.calendar.end(), dates[start-1]);
            const auto next = std::lower_bound(input.calendar.begin(), input.calendar.end(), dates[start]);
            require(next - prev > 1, "development fold must reserve one trading session");
            auto [predictions, details] = fit_arm(matrix, horizon, start, start+warmup, columns_used,
                                                 columns, members, workers, {}, residual, &unsupported_days);
            receipt[arm]["oof"].push_back(details);
            output.insert(output.end(), std::make_move_iterator(predictions.begin()),
                          std::make_move_iterator(predictions.end()));
            std::cout << arm << " OOF split " << start << " done\n" << std::flush;
        }
        const auto models = root / arm;
        fs::create_directories(models);
        auto [_, refit] = fit_arm(matrix, horizon, dev_days, dev_days, columns_used, columns, members,
                                  workers, models, residual, &unsupported_days);
        receipt[arm]["frozen"] = std::move(refit);
        std::cout << arm << " freeze done\n" << std::flush;
    }
    write_json(root / "freeze.json", receipt);
    matrix.clear();

    const std::vector<std::string> held_out(dates.begin()+dev_days, dates.end());
    auto evaluation = load_matrix_days(input, old_columns, input.load_selected(held_out, {}, false, workers,
        false, IndustryCutoff::PreviousSession), workers);
    snapshots.insert(input.industry_dates.begin(), input.industry_dates.end());
    for (auto& day : evaluation) {
        load_features(day);
    }
    g2 = signed_g2(input, days);
    for (const auto& arm : arm_names) {
        const auto& columns_used = arm == arm_names[0] ? base : joint;
        auto predictions = predict_arm(evaluation, horizon, columns_used, root / arm,
            receipt.at(arm).at("frozen").at("members"), workers);
        auto& output = fitted[arm];
        output.insert(output.end(), std::make_move_iterator(predictions.begin()),
                      std::make_move_iterator(predictions.end()));
        if (arm != arm_names[0]) {
            for (std::size_t t = warmup; t < days.size(); ++t) {
                for (std::size_t i = 0; i < output[t].size(); ++i) {
                    if (arm == arm_names[2]) output[t][i] = availability[t][i]
                        ? output[t][i] + g2[t][i] : g2[t][i];
                    else if (!availability[t][i]) output[t][i] = fitted.at(arm_names[0])[t][i];
                }
            }
        }
    }
    const auto signed_neutral = evaluate_scores(days, g2, true, 0);
    const auto signed_raw = evaluate_scores(days, g2, false, 0);
    const auto base_results = evaluate_scores(days, fitted.at(arm_names[0]), true, warmup);
    auto july = months(days, 48, days.size()).front();
    require(july.name == "2026-07", "July pressure dates missing");
    const std::vector<Window> windows{{"dev_oof", warmup, dev_days}, {"seen", dev_days, 48},
        {"normal_paired", warmup, 48}, {"pressure", 48, 60}, {"july", july.first, july.last}};
    Json result{{"signed_g2_raw", portfolio_data(signed_raw, days)},
        {"signed_g2_neutral", portfolio_data(signed_neutral, days)}, {"industry_snapshots", snapshots},
        {"fit_receipts", receipt}, {"dev_diagnostics", diagnostic}, {"trial_count", 2},
        {"unsupported_stage2b_days", unsupported_days}};
    for (const auto& arm : arm_names) {
        const auto values = evaluate_scores(days, fitted.at(arm), true, warmup);
        result["daily"][arm] = portfolio_data(values, days);
        for (const auto& window : windows) {
            for (int k = 0; k < 2; ++k) {
                const auto compare_to = [&](const auto& baseline, bool supported_only) {
                    return compare(values, baseline, window, k, unsupported_days, days, supported_only);
                };
                auto item = Json{{"top_permille", widths[k]},
                    {"vs_same_capacity_base", compare_to(base_results, false)},
                    {"vs_signed_g2_neutral", compare_to(signed_neutral, false)},
                    {"vs_same_capacity_base_supported_days", compare_to(base_results, true)},
                    {"vs_signed_g2_neutral_supported_days", compare_to(signed_neutral, true)}};
                result["comparisons"][arm][window.name].push_back(std::move(item));
            }
        }
    }
    write_json(work / "model-results.json", result);
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
