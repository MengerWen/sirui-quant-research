#pragma once

#include "n2_features.hpp"
#include "forecast.hpp"
#include <functional>
#include "../intraday_ml/fold_group_scheduler.hpp"

namespace stage1c::n2 {

constexpr int dtype_float64 = 1;

struct ModelMatrix {
    std::vector<double> features;
    std::vector<float> labels;
    std::vector<std::size_t> offsets{0};
    std::vector<std::size_t> positions;
};

// A caller may supply a causal, fold-specific target without changing the
// existing signed R1 paths. NaN means that the row has no usable target.
using TargetOverride = std::function<double(std::size_t, std::size_t)>;
using PredictionPool = std::function<bool(std::size_t, std::size_t)>;

inline ModelMatrix rows_for(const std::vector<MatrixDay>& data, int h, std::size_t first,
                            std::size_t last, const std::vector<std::size_t>& columns, bool fit,
                            const Scores* frozen_baseline = nullptr,
                            const std::set<std::string>* excluded_training_days = nullptr, bool reverse_label = false,
                            const TargetOverride& target_override = {}, const PredictionPool& prediction_pool = {}) {
    ModelMatrix result;
    std::size_t upper = 0;
    for (std::size_t t = first; t < last; ++t) upper += data[t].day.stocks.size();
    result.features.reserve(upper * columns.size());
    if (fit) result.labels.reserve(upper);
    else result.positions.reserve(upper);
    for (std::size_t t = first; t < last; ++t) {
        const auto& [day, matrix] = data[t];
        if (fit && excluded_training_days && excluded_training_days->contains(day.date)) {
            result.offsets.push_back(result.labels.size());
            continue;
        }
        const auto n = day.stocks.size();
        require(n != 0 && matrix.size() % n == 0 && (!fit || day.date <= dev_end), "Invalid model matrix");
        const auto source_width = matrix.size() / n;
        require(columns.back() < source_width, "Arm feature is outside the aligned matrix");
        std::vector<double> targets, baseline;
        for (std::size_t row = 0; row < n; ++row) {
            const auto& label = reverse_label ? day.stocks[row].reverse_labels[h] : day.stocks[row].labels[h];
            const double target = fit && target_override ? target_override(t, row) : label.raw;
            const bool eligible = fit && target_override ? std::isfinite(target) :
                !fit && prediction_pool ? prediction_pool(t, row) : label.eligible;
            if (!eligible || (fit && !std::isfinite(target))) continue;
            if (fit && frozen_baseline) {
                const auto value = frozen_baseline->at(t).at(row);
                require(std::isfinite(value), "Missing frozen baseline for a fitted row");
                baseline.push_back(value);
            }
            for (const auto c : columns) result.features.push_back(matrix[row * source_width + c]);
            if (fit) targets.push_back(target);
            else result.positions.push_back(row);
        }
        if (fit && !targets.empty()) {
            t2::r1_scale(targets, true);
            for (std::size_t i = 0; i < baseline.size(); ++i) targets[i] -= baseline[i];
            result.labels.insert(result.labels.end(), targets.begin(), targets.end());
        }
        result.offsets.push_back(fit ? result.labels.size() : result.positions.size());
    }
    return result;
}

inline std::vector<double> predict_member(void* booster, const ModelMatrix& matrix, int cols, int rounds, std::vector<double>* raw_scores=nullptr) {
    std::vector<double> values(matrix.positions.size());
    if (values.empty()) return values;
    std::int64_t written = 0;
    lgb_check(LGBM_BoosterPredictForMat(booster, matrix.features.data(), dtype_float64,
        static_cast<int>(values.size()), cols, 1, normal_prediction, 0, rounds, "num_threads=1",
        &written, values.data()));
    require(written == static_cast<std::int64_t>(values.size()), "Member prediction shape differs");
    if(raw_scores)*raw_scores=values;
    for (double& v : values) {
        require(std::isfinite(v), "Non-finite LightGBM score");
        v = static_cast<float>(v);
    }
    return values;
}

inline Scores reduce_scores(const std::vector<std::vector<double>>& members, const ModelMatrix& test,
                            const std::vector<MatrixDay>& data, std::size_t first) {
    require(members.size() == 1 || members.size() == 2 || members.size() == t2::members_per_ensemble, "Invalid ensemble capacity");
    for (const auto& member : members) require(member.size() == test.positions.size(), "Member score shape differs");
    Scores result;
    for (std::size_t t = 1; t < test.offsets.size(); ++t) {
        auto& day = result.emplace_back(data[first + t - 1].day.stocks.size(), missing);
        for (std::size_t row = test.offsets[t - 1]; row < test.offsets[t]; ++row) {
            double sum = 0;
            for (const auto& m : members) sum += m[row];
            day[test.positions[row]] = sum / members.size();
        }
    }
    return result;
}

inline std::string categories_for(const std::vector<std::size_t>& chosen, const std::vector<FeatureSpec>& added) {
    std::string indices;
    for (std::size_t i = 0; i < chosen.size(); ++i) {
        if (chosen[i] < 344 || added.at(chosen[i] - 344).registry.at("type") != "categorical") continue;
        if (!indices.empty()) indices += ',';
        indices += std::to_string(i);
    }
    return indices.empty() ? "" : "categorical_feature=" + indices + " ";
}

inline std::vector<const Json*> selected_members(const std::vector<const Json*>& frozen,std::size_t count) {
    require(frozen.size()==25&&(count==1||count==2||count==25),"Invalid frozen/screen member count");
    if(count==25)return frozen;
    std::vector<const Json*> pool;
    for(const auto* member:frozen)if(member->at("seed")==20260918)pool.push_back(member);
    require(pool.size()==5,"Missing registered common screen seed");
    std::sort(pool.begin(),pool.end(),[](auto a,auto b){return a->at("tree_id")<b->at("tree_id");});
    pool.resize(count);
    return pool;
}

inline std::pair<Scores, Json> fit_arm(const std::vector<MatrixDay>& data, int h, std::size_t first,
    std::size_t last, const std::vector<std::size_t>& chosen, const std::vector<FeatureSpec>& added,
    const std::vector<const Json*>& members, int workers, const fs::path& models = {},
    const Scores* frozen_baseline = nullptr, const std::set<std::string>* excluded_training_days = nullptr, bool reverse_label = false,
    const TargetOverride& target_override = {}, const PredictionPool& prediction_pool = {},
    c1::FoldGroupScheduler* scheduler = nullptr, std::vector<std::vector<double>>* raw_scores=nullptr) {
    require(first > 0 && first <= last && last <= data.size() && data[first-1].day.date <= dev_end,
            "Fit is outside Development");
    for(const auto* member:members){
        const auto& p=member->at("effective_parameters");
        require(p.at("device_type")=="cpu"&&p.at("num_threads")==1&&p.at("deterministic")==1&&
            p.at("force_col_wise")==1&&p.at("use_quantized_grad")==0,"U1 CPU deterministic parameter contract differs");
    }
    const auto started = std::chrono::steady_clock::now();
    auto prepare = [&]{
        return std::pair{
            rows_for(data, h, 0, first, chosen, true, frozen_baseline, excluded_training_days, reverse_label, target_override),
            rows_for(data, h, first, last, chosen, false, nullptr, nullptr, false, {}, prediction_pool)};
    };
    const auto [train,test] = scheduler ? scheduler->submit(prepare).get() : prepare();
    require(!train.labels.empty(), "No signed R1 training samples");
    const auto nrow = static_cast<int>(train.labels.size());
    const auto ncol = static_cast<int>(chosen.size());
    const std::vector<float> weights(nrow, 1.F);
    const auto categories = categories_for(chosen, added);
    std::map<std::string, std::vector<std::size_t>> grouped;
    for (std::size_t i = 0; i < members.size(); ++i)
        grouped[t2::parameters(members[i]->at("effective_parameters"), true) + categories].push_back(i);
    const std::vector groups(grouped.begin(), grouped.end());
    std::vector<std::vector<double>> scores(members.size());
    std::vector<Json> receipts(members.size());
    if(raw_scores)raw_scores->resize(members.size());
    auto run_group = [&](std::size_t j) {
        const auto& [params, indices] = groups[j];
        void* raw = nullptr;
        lgb_check(LGBM_DatasetCreateFromMat(train.features.data(), dtype_float64, nrow, ncol, 1,
                                           params.c_str(), nullptr, &raw));
        std::unique_ptr<void, decltype(&LGBM_DatasetFree)> dataset(raw, &LGBM_DatasetFree);
        lgb_check(LGBM_DatasetSetField(dataset.get(), "label", train.labels.data(), nrow, dtype_float32));
        lgb_check(LGBM_DatasetSetField(dataset.get(), "weight", weights.data(), nrow, dtype_float32));
        for (const auto i : indices) {
            const auto& member = *members[i];
            const auto params = t2::parameters(member.at("effective_parameters"), false);
            lgb_check(LGBM_BoosterCreate(dataset.get(), params.c_str(), &raw));
            std::unique_ptr<void, decltype(&LGBM_BoosterFree)> booster(raw, &LGBM_BoosterFree);
            const auto rounds = member.at("iteration").get<int>();
            int terminal = 0;
            int updates = 0;
            for (; updates < rounds && !terminal; ++updates)
                lgb_check(LGBM_BoosterUpdateOneIter(booster.get(), &terminal));
            require(updates == rounds && !terminal, "N2 model stopped before the signed capacity");
            const std::string id = member.at("id");
            auto& receipt = receipts[i];
            receipt = {{"id", id}, {"iterations", rounds}, {"tree", member.at("tree_id")},
                       {"seed", member.at("seed")}, {"updates", updates}, {"effective_parameters",member.at("effective_parameters")}};
            if (!models.empty()) {
                const auto file = models / (id + ".lgb");
                const auto temporary = file.string() + ".partial";
                lgb_check(LGBM_BoosterSaveModel(booster.get(), 0, -1, 0, temporary.c_str()));
                fs::rename(temporary, file);
                receipt["model"] = t2::file_identity(file);
            }
            scores[i] = predict_member(booster.get(), test, ncol, rounds,raw_scores?&raw_scores->at(i):nullptr);
        }
    };
    if(scheduler){
        std::vector<std::size_t> order(groups.size());
        std::iota(order.begin(),order.end(),0);
        auto cost=[&](std::size_t j){
            int work=0;for(auto i:groups[j].second)work+=members[i]->at("iteration").get<int>();
            return work;
        };
        std::stable_sort(order.begin(),order.end(),[&](auto a,auto b){return cost(a)>cost(b);});
        scheduler->run(order,run_group);
    }else t2::parallel_work(groups.size(), workers,run_group);
    const auto trained_days = std::inner_product(train.offsets.begin() + 1, train.offsets.end(),
        train.offsets.begin(), std::size_t{0}, std::plus<>(), std::not_equal_to<>());
    return {reduce_scores(scores, test, data, first), {{"fit_days", first}, {"trained_days", trained_days}, {"features", ncol},
        {"fit_rows", nrow}, {"last_training_day", data[first-1].day.date},
        {"scored_rows", test.positions.size()}, {"bin_groups", groups.size()}, {"members", receipts},
        {"wall_s", std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count()}}};
}

inline Scores predict_arm(const std::vector<MatrixDay>& data, int h, const std::vector<std::size_t>& chosen,
                          const fs::path& root, const Json& receipts, int workers) {
    const auto test = rows_for(data, h, 0, data.size(), chosen, false);
    std::vector<std::vector<double>> scores(receipts.size());
    t2::parallel_work(receipts.size(), workers, [&](std::size_t i) {
        const auto& receipt = receipts.at(i);
        const auto& rec = receipt.at("model");
        const auto file = root / rec.at("file").get<std::string>();
        require(rec == t2::file_identity(file), "Frozen member checksum differs");
        void* raw = nullptr;
        int iterations = 0;
        lgb_check(LGBM_BoosterCreateFromModelfile(file.c_str(), &iterations, &raw));
        std::unique_ptr<void, decltype(&LGBM_BoosterFree)> booster(raw, &LGBM_BoosterFree);
        require(iterations == receipt.at("iterations"), "Frozen member rounds differ");
        scores[i] = predict_member(booster.get(), test, static_cast<int>(chosen.size()), iterations);
    });
    return reduce_scores(scores, test, data, 0);
}

}  // namespace stage1c::n2
