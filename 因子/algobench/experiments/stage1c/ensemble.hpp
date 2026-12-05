#pragma once

#include "scores.hpp"

namespace stage1c::t2 {

constexpr auto g2_freeze_path =
    "outputs/sirui/wangly-factor-strategy-comparison-20261116-01a1e428/frozen.json";
constexpr auto g2_freeze_sha =
    "04de66d3cbd27d3f008e3ed1b23d8da8dc346922dd62371026e832e6a21dd19b";
constexpr int members_per_ensemble = 25;
constexpr std::array<const char*, 2> fitted_arms{"raw_25ens", "residual_25ens"};

inline std::vector<const Json*> members_for(const Json& freeze, int h) {
    std::vector<const Json*> result;
    std::map<std::string, std::set<int>> seeds;
    std::map<std::string, int> rounds;
    require(freeze.at("status") == "frozen" && freeze.at("days").size() == 425 &&
            freeze.at("days").back() == dev_end && freeze.at("models").size() == 50,
            "Unexpected signed G2 training receipt");
    for (const auto& row : freeze.at("models")) {
        if (row.at("horizon") != horizons[h]) continue;
        const auto id = row.at("tree_id").get<std::string>();
        const auto seed = row.at("seed").get<int>();
        const auto iterations = row.at("iteration").get<int>();
        const auto& p = row.at("effective_parameters");
        require(seeds[id].insert(seed).second && iterations > 48 &&
                row.at("actual_trees") == iterations && p.at("max_bin").get<int>() > 31 &&
                p.at("objective") == "regression" && p.at("categorical_feature") == "" &&
                p.at("num_threads") == 1 && p.at("feature_pre_filter") == 0,
                "Unexpected member parameter identity");
        require(rounds.emplace(id, iterations).first->second == iterations, "Seed changed frozen rounds");
        result.push_back(&row);
    }
    require(result.size() == members_per_ensemble && seeds.size() == 5, "Missing G2 members");
    for (const auto& [id, observed] : seeds)
        require(observed == std::set{20260918, 20260919, 20260920, 20260921, 20260922},
                "Different G2 seeds for " + id);
    return result;
}

inline std::string parameters(const Json& p, bool dataset_only) {
    std::string result;
    const auto append = [&](const char* key) {
        const auto& value = p.at(key);
        result += std::string(key) + "=" + (value.is_string() ? value.get<std::string>()
                                                               : value.dump()) + " ";
    };
    const auto append_bool = [&](const char* key) {
        const auto& value = p.at(key);
        require(value == 0 || value == 1, std::string("Invalid frozen boolean parameter ") + key);
        result += std::string(key) + (value == 1 ? "=true " : "=false ");
    };
    for (const auto* key : {"max_bin", "data_random_seed", "device_type", "num_threads",
                           "bin_construct_sample_cnt", "min_data_in_bin", "verbosity"})
        append(key);
    for (const auto* key : {"feature_pre_filter", "zero_as_missing", "use_missing", "enable_bundle", "is_enable_sparse"})
        append_bool(key);
    if (dataset_only) return result;
    for (const auto* key : {"learning_rate", "num_leaves", "max_depth", "min_data_in_leaf",
                           "feature_fraction", "bagging_fraction", "bagging_freq", "lambda_l1",
                           "lambda_l2", "objective", "seed", "bagging_seed", "feature_fraction_seed", "boosting"})
        append(key);
    for (const auto* key : {"deterministic", "force_col_wise", "force_row_wise",
                           "use_quantized_grad", "boost_from_average"})
        append_bool(key);
    return result + "metric=none";
}

inline void smoke_parameters(const Json& reference, int cols = 344, double maximum_seconds = 2.,
                             const std::string& categories = {}) {
    constexpr int rows = 16;
    std::vector<float> matrix(rows * cols), labels(rows);
    for (int row = 0; row < rows; ++row) {
        labels[row] = row - rows / 2;
        for (int col = 0; col < cols; ++col)
            matrix[row * cols + col] = (row * (col + 3) + col) % 17;
    }
    const auto started = std::chrono::steady_clock::now();
    Json parsed = Json::array();
    for (int h = 0; h < 2; ++h) {
        std::set<std::string> trees;
        for (const auto* member : members_for(reference, h)) {
            const auto& p = member->at("effective_parameters");
            void* dataset_raw = nullptr;
            const auto dataset_options = parameters(p, true) + categories;
            lgb_check(LGBM_DatasetCreateFromMat(matrix.data(), dtype_float32, rows, cols, 1,
                                               dataset_options.c_str(), nullptr, &dataset_raw));
            std::unique_ptr<void, decltype(&LGBM_DatasetFree)> dataset(dataset_raw, &LGBM_DatasetFree);
            lgb_check(LGBM_DatasetSetField(dataset.get(), "label", labels.data(), rows, dtype_float32));
            void* booster_raw = nullptr;
            const auto booster_options = parameters(p, false);
            lgb_check(LGBM_BoosterCreate(dataset.get(), booster_options.c_str(), &booster_raw));
            std::unique_ptr<void, decltype(&LGBM_BoosterFree)> booster(booster_raw, &LGBM_BoosterFree);
            trees.insert(member->at("tree_id").get<std::string>());
        }
        parsed.push_back({{"horizon", horizons[h]}, {"trees", trees}, {"members", members_per_ensemble}});
    }
    const double wall = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    require(wall < maximum_seconds, "Parameter smoke exceeded its time bound");
    std::cout << Json({{"stage", "parameter_smoke_passed"}, {"fixture_rows", rows},
        {"fixture_columns", cols}, {"boosting_updates", 0}, {"parse_wall_s", wall},
        {"parsed", parsed}}).dump() << std::endl;
}

// R1's median/MAD, IQR, then population standard deviation and soft compression.
inline void r1_scale(std::vector<double>& values, bool allow_constant = false) {
    require(!values.empty(), "Empty daily training support");
    const double center = median(values);
    std::vector<double> deviations;
    deviations.reserve(values.size());
    double magnitude = 0.;
    for (auto v : values) {
        magnitude = std::max(magnitude, std::abs(v));
        deviations.push_back(std::abs(v - center));
    }
    const double tolerance = std::max(1e-12, 1e-10 * magnitude);
    double scale = 1.4826 * median(std::move(deviations));
    if (scale <= tolerance) {
        auto sorted = values;
        std::sort(sorted.begin(), sorted.end());
        const auto quantile = [&](double q) {
            const auto spot = q * (sorted.size() - 1);
            return std::lerp(sorted[std::size_t(spot)], sorted[std::size_t(std::ceil(spot))],
                             spot - std::floor(spot));
        };
        scale = (quantile(.75) - quantile(.25)) / 1.349;
        if (scale <= tolerance) scale = sample_sd(values) * std::sqrt(1. - 1. / values.size());
    }
    if (allow_constant && (!std::isfinite(scale) || scale <= tolerance)) {
        std::fill(values.begin(), values.end(), 0.);
        return;
    }
    require(std::isfinite(scale) && scale > tolerance, "Degenerate R1 daily target");
    for (auto& value : values) {
        value = (value - center) / scale;
        if (std::abs(value) > 6.) value = std::copysign(6. + std::log1p(std::abs(value) - 6.), value);
    }
}

struct FoldMatrix {
    std::vector<float> features;
    std::array<std::vector<float>, 2> targets;
};

inline FoldMatrix fit_matrix(const std::vector<Day>& data, int h, std::size_t train_end) {
    require(train_end > 0 && train_end < data.size() && data[train_end - 1].date < dev_end,
            "This fit must use only Development and leave one purged session");
    FoldMatrix matrix;
    const auto capacity = offsets(data, 0, train_end).back();
    matrix.features.reserve(capacity * 344);
    for (auto& target : matrix.targets) target.reserve(capacity);
    for (std::size_t t = 0; t < train_end; ++t) {
        const auto& day = data[t];
        require(day.x.size() == day.stocks.size() * 344 &&
                day.residual[h].size() == day.stocks.size(), "Stage 1C 344-column train mask differs");
        std::array<std::vector<double>, 2> daily;
        for (std::size_t i = 0; i < day.stocks.size(); ++i) {
            const auto& label = day.stocks[i].labels[h];
            const auto residual = day.residual[h][i];
            if (!label.eligible || label.no_long || !std::isfinite(label.raw) || !std::isfinite(residual))
                continue;
            daily[0].push_back(label.raw);
            daily[1].push_back(residual / 10'000.);
            const auto row = day.x.begin() + i * 344;
            matrix.features.insert(matrix.features.end(), row, row + 344);
        }
        for (std::size_t arm = 0; arm < daily.size(); ++arm) {
            if (daily[arm].empty()) continue;
            r1_scale(daily[arm]);
            matrix.targets[arm].insert(matrix.targets[arm].end(), daily[arm].begin(), daily[arm].end());
        }
    }
    require(matrix.targets[0].size() == matrix.targets[1].size() &&
            matrix.targets[0].size() == matrix.features.size() / 344 &&
            !matrix.targets[0].empty(), "Invalid paired fit matrix");
    return matrix;
}

struct PredictionInput {
    std::vector<float> features;
    std::vector<std::size_t> day_offsets{0};
    std::vector<std::size_t> row_positions;
};

inline PredictionInput predict_matrix(const std::vector<Day>& data, int h,
                                      std::size_t first, std::size_t last) {
    PredictionInput input;
    const auto cols = base_features();
    for (std::size_t t = first; t < last; ++t) {
        const auto [matrix, positions] = prediction_matrix(data[t], h, cols);
        input.features.insert(input.features.end(), matrix.begin(), matrix.end());
        input.row_positions.insert(input.row_positions.end(), positions.begin(), positions.end());
        input.day_offsets.push_back(input.row_positions.size());
    }
    return input;
}

inline std::vector<double> score_matrix(void* booster, const PredictionInput& matrix, int iterations) {
    std::vector<double> values(matrix.row_positions.size());
    if (values.empty()) return values;
    std::int64_t written = 0;
    lgb_check(LGBM_BoosterPredictForMat(booster, matrix.features.data(), dtype_float32,
                                     values.size(), 344, 1, normal_prediction, 0, iterations,
                                     "num_threads=1", &written, values.data()));
    require(written == static_cast<std::int64_t>(values.size()), "Ensemble score size differs");
    for (auto& v : values) {
        require(std::isfinite(v), "Missing eligible member score");
        v = static_cast<float>(v);  // Signed benchmark stores member float32 before the float64 mean.
    }
    return values;
}

inline Json file_identity(const fs::path& file) {
    const auto digest = pub::hash_file(file);
    return {{"file", file.filename().string()}, {"sha256", digest.sha256}, {"bytes", digest.bytes}};
}

inline std::vector<double> train_member(void* dataset, const FoldMatrix& matrix,
                                        const PredictionInput& validation, const Json& member,
                                        int arm, const fs::path& final_folder, Json& receipt) {
    const auto& labels = matrix.targets.at(arm);
    const auto p = parameters(member.at("effective_parameters"), false);
    const auto rounds = member.at("iteration").get<int>();
    lgb_check(LGBM_DatasetSetField(dataset, "label", labels.data(), labels.size(), dtype_float32));
    void* raw = nullptr;
    lgb_check(LGBM_BoosterCreate(dataset, p.c_str(), &raw));
    std::unique_ptr<void, decltype(&LGBM_BoosterFree)> booster(raw, &LGBM_BoosterFree);
    const auto began = std::chrono::steady_clock::now();
    int terminal = 0;
    int updates = 0;
    for (; updates < rounds && !terminal; ++updates)
        lgb_check(LGBM_BoosterUpdateOneIter(booster.get(), &terminal));
    receipt = {{"member", member.at("id")}, {"arm", fitted_arms[arm]}, {"rounds", rounds},
               {"updates", updates}, {"terminal", terminal != 0},
               {"train_s", std::chrono::duration<double>(std::chrono::steady_clock::now() - began).count()}};
    if (!final_folder.empty()) {
        const auto name = std::string(fitted_arms[arm]) + "-" + member.at("id").get<std::string>() + ".lgb";
        const auto file = final_folder / name;
        const auto temp = file.string() + ".partial";
        lgb_check(LGBM_BoosterSaveModel(booster.get(), 0, -1, 0, temp.c_str()));
        fs::rename(temp, file);
        receipt["model"] = file_identity(file);
    }
    return score_matrix(booster.get(), validation, rounds);
}

template <class Run>
void parallel_work(std::size_t count, int workers, Run run) {
    std::atomic_size_t next{};
    std::vector<std::future<void>> pool;
    for (int i = 0; i < std::min(static_cast<int>(count), workers); ++i)
        pool.push_back(std::async(std::launch::async, [&] {
            for (auto j = next.fetch_add(1); j < count; j = next.fetch_add(1)) run(j);
        }));
    for (auto& f : pool) f.get();
}

using MemberScores = std::vector<std::array<std::vector<double>, 2>>;

inline ArmScores reduce_members(const MemberScores& members, const std::vector<Day>& data,
                                const PredictionInput& validation, std::size_t begin) {
    require(members.size() == members_per_ensemble, "Unexpected member count in reduction");
    ArmScores result;
    for (std::size_t arm = 0; arm < fitted_arms.size(); ++arm) {
        auto& rows = result[fitted_arms[arm]];
        for (const auto& member : members)
            require(member[arm].size() == validation.row_positions.size(), "Member score key count differs");
        for (std::size_t t = 1; t < validation.day_offsets.size(); ++t) {
            auto& row = rows.emplace_back(data[begin + t - 1].stocks.size(), missing);
            for (std::size_t i = validation.day_offsets[t - 1]; i < validation.day_offsets[t]; ++i) {
                double sum = 0.;
                for (const auto& member : members) sum += member[arm][i];
                row[validation.row_positions[i]] = sum / members.size();
            }
        }
    }
    return result;
}

inline std::pair<ArmScores, Json> fit_ensemble(const std::vector<Day>& data, int h,
    std::size_t begin, std::size_t end, int workers, const std::vector<const Json*>& members,
    const fs::path& final_folder = {}) {
    const auto fit_start = std::chrono::steady_clock::now();
    const auto training = fit_matrix(data, h, begin - 1);
    const auto validation = predict_matrix(data, h, begin, end);
    std::map<std::string, std::vector<std::size_t>> by_binning;
    for (std::size_t i = 0; i < members.size(); ++i)
        by_binning[parameters(members[i]->at("effective_parameters"), true)].push_back(i);
    const std::vector groups(by_binning.begin(), by_binning.end());
    MemberScores scores(members.size());
    std::vector<std::array<Json, 2>> receipts(members.size());
    std::vector<double> binning(groups.size());
    parallel_work(groups.size(), workers, [&](std::size_t j) {
        const auto& [p, jobs] = groups[j];
        const auto started = std::chrono::steady_clock::now();
        void* raw = nullptr;
        lgb_check(LGBM_DatasetCreateFromMat(training.features.data(), dtype_float32,
                                          training.targets[0].size(), 344, 1, p.c_str(), nullptr, &raw));
        std::unique_ptr<void, decltype(&LGBM_DatasetFree)> dataset(raw, &LGBM_DatasetFree);
        binning[j] = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        for (auto i : jobs)
            for (int arm = 0; arm < 2; ++arm)
                scores[i][arm] = train_member(dataset.get(), training, validation, *members[i], arm,
                                              final_folder, receipts[i][arm]);
    });
    auto result = reduce_members(scores, data, validation, begin);
    return {std::move(result), {{"fit_days", begin - 1}, {"last_label", data[begin - 2].date},
        {"purge", data[begin - 1].date}, {"fit_rows_per_arm", training.targets[0].size()},
        {"valid_days", end - begin}, {"valid_rows", validation.row_positions.size()},
        {"binning_task_seconds", binning}, {"models", receipts},
        {"wall_s", std::chrono::duration<double>(std::chrono::steady_clock::now() - fit_start).count()}}};
}

inline ArmScores predict_ensemble(const std::vector<Day>& data, int h, int workers,
                                   const fs::path& directory, const Json& models) {
    const auto matrix = predict_matrix(data, h, 0, data.size());
    MemberScores scores(models.size());
    parallel_work(models.size(), workers, [&](std::size_t i) {
        for (int arm = 0; arm < 2; ++arm) {
            const auto& member = models.at(i).at(arm);
            const auto& id = member.at("model");
            const auto path = directory / id.at("file").get<std::string>();
            require(id == file_identity(path), "Frozen model checksum differs");
            const auto updates = member.at("updates").get<int>();
            const auto fixed = member.at("rounds").get<int>();
            int rounds = 0;
            void* raw = nullptr;
            lgb_check(LGBM_BoosterCreateFromModelfile(path.string().c_str(), &rounds, &raw));
            std::unique_ptr<void, decltype(&LGBM_BoosterFree)> booster(raw, &LGBM_BoosterFree);
            require(rounds == fixed || (member.at("terminal") == true && rounds <= updates),
                    "Frozen member has unexpected tree count");
            scores[i][arm] = score_matrix(booster.get(), matrix, fixed);
        }
    });
    return reduce_members(scores, data, matrix, 0);
}

}  // namespace stage1c::t2
