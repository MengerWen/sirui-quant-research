#include "ensemble.hpp"
#include "forecast.hpp"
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

}  // namespace stage1c::n2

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
    if (mode == "smoke") {
        const Reader source;
        t2::smoke_parameters(source.control(t2::g2_freeze_path, t2::g2_freeze_sha), 378, 1.);
    } else if (mode == "baseline") {
        InputData input(work, false);
        run_baseline(input, horizon == "morning" ? 0 : 1, workers, identity);
    } else {
        throw std::runtime_error("Unknown N2 run mode");
    }
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 2;
}
