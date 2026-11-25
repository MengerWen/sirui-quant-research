#include "stream_reductions.hpp"

#define main szse_kernel_fit_legacy_cli
#include "../fit_open5m_kernel_scales.cpp"
#undef main

#include <algorithm>
#include <bit>
#include <string_view>

extern "C" std::int64_t calibration_stock_support_v1(const double*, std::int64_t,
    double*, double*, std::int64_t*) noexcept;
extern "C" std::int64_t calibration_merge_support_v1(std::int64_t, const std::int64_t*,
    const double* const*, const double* const*, double*, double*, std::int64_t) noexcept;
extern "C" int calibration_support_quantiles_v1(std::int64_t, const double*, std::int64_t,
    const double*, std::int64_t*, int) noexcept;

namespace szse_calibration {

Json scale_contract() {
    return {{"theta_wall_seconds", {"abs_delta_t_seconds", "all_accepted"}},
            {"theta_events", {"abs_delta_event_count", "all_accepted"}},
            {"theta_qty", {"log1p(quantity_distance_fraction)", "all_accepted"}},
            {"theta_price_ticks", {"ordinary_price_distance_ticks", "ordinary_limit_only"}},
            {"theta_bbo_ticks", {"bbo_distance_ticks", "ordinary_limit_only"}},
            {"theta_marketability_ticks", {"special_marketability_tick_gap", "special_or_marketable_only"}}};
}

Json fit_scales(const Json& dates, std::span<const Json> rows) {
    return fit({{"dates", dates}, {"scale_contract", scale_contract()}},
        [&](const auto&, const auto& accept) { for (const auto& row : rows) accept(row); });
}

Json fit_scales_file(const Json& dates, std::istream& rows) {
    return fit({{"dates", dates}, {"scale_contract", scale_contract()}}, [&](const auto&, const auto& accept) {
        std::string row;
        while (std::getline(rows, row)) accept(Json::parse(row));
        if (!rows.eof()) throw std::runtime_error("cannot read stock summaries");
    });
}

Support stock_support(Values values) {
    std::erase_if(values, [](double value) { return !std::isfinite(value) || value <= 0; });
    Support result{std::move(values), {}};
    result.weights.resize(result.values.size());
    const auto used = calibration_stock_support_v1(result.values.data(), result.values.size(), result.values.data(),
        result.weights.data(), &result.eligible);
    if (used < 0) throw std::runtime_error("cannot compact stock observations");
    result.values.resize(used);
    result.weights.resize(used);
    return result;
}

Support merge_support(std::span<const Support* const> runs) {
    std::vector<std::int64_t> lengths;
    std::vector<const double*> values, weights;
    std::int64_t capacity = 0;
    Support result;
    for (const auto* run : runs) {
        if (run->values.empty()) continue;
        if (run->values.size() != run->weights.size() || run->values.size() > static_cast<std::uint64_t>(INT64_MAX - capacity)
            || run->eligible > INT64_MAX - result.eligible)
            throw std::length_error("invalid calibration support capacity");
        lengths.push_back(run->values.size());
        values.push_back(run->values.data());
        weights.push_back(run->weights.data());
        capacity += lengths.back();
        result.eligible += run->eligible;
    }
    if (!capacity) return result;
    result.values.resize(capacity);
    result.weights.resize(capacity);
    const auto used = calibration_merge_support_v1(lengths.size(), lengths.data(), values.data(), weights.data(),
        result.values.data(), result.weights.data(), capacity);
    if (used < 0) throw std::runtime_error("cannot merge weighted calibration supports");
    result.values.resize(used);
    result.weights.resize(used);
    return result;
}

Supports reduce_observations(Observations observations) {
    Supports result;
    for (auto& [name, values] : observations) result.emplace(name, stock_support(std::move(values)));
    return result;
}

Support reduce_days(const Days& days, const std::string& support_id) {
    std::vector<Support> day_runs;
    for (const auto& [date, stocks] : days) {
        std::vector<const Support*> runs;
        for (const auto& stock : stocks) {
            if (const auto found = stock.find(support_id); found != stock.end()) runs.push_back(&found->second);
        }
        day_runs.push_back(merge_support(runs));
    }
    std::vector<const Support*> runs;
    for (const auto& day : day_runs) runs.push_back(&day);
    return merge_support(runs);
}

Values quantiles(const Support& support, std::span<const double> probabilities) {
    if (support.values.empty()) throw std::invalid_argument("required calibration support is empty");
    std::vector<std::int64_t> positions(probabilities.size());
    if (calibration_support_quantiles_v1(support.values.size(), support.weights.data(), probabilities.size(),
            probabilities.data(), positions.data(), 1))
        throw std::runtime_error("cannot reduce weighted calibration quantiles");
    Values result;
    for (const auto i : positions) result.push_back(support.values.at(i));
    return result;
}

Json quality(const Support& support) {
    static_assert(std::endian::native == std::endian::little);
    const auto bytes = [](const Values& values) {
        return std::string_view(reinterpret_cast<const char*>(values.data()), values.size() * sizeof(double));
    };
    const auto size = static_cast<std::uint64_t>(support.values.size());
    std::string payload(reinterpret_cast<const char*>(&size), sizeof(size));
    if (!support.values.empty()) {
        payload.append(bytes(support.values));
        payload.append(bytes(support.weights));
    }
    return {{"eligible_observations", support.eligible}, {"support_count", support.values.size()},
            {"merged_support_sha256", publication::hash_bytes(payload).sha256}};
}

namespace {
Json group(std::string_view id, std::string_view method, Json values, Json sample_quality,
           Json fallbacks = Json::object()) {
    return {{"group_id", id}, {"method_id", method}, {"values", std::move(values)},
            {"sample_quality", std::move(sample_quality)}, {"fallback_counts", std::move(fallbacks)}};
}

constexpr std::array levels{"exchange_board_liquidity", "exchange_board", "exchange", "global"};
std::array<std::string, 4> depth_keys(const Json& metadata) {
    const auto exchange = metadata.at("exchange").get<std::string>();
    const auto board = exchange + "|" + metadata.at("board").get<std::string>();
    return {board + "|" + metadata.at("liquidity").get<std::string>(), board, exchange, "global"};
}

std::string depth_run_id(std::size_t level, const std::string& key) {
    return std::string(levels[level]) + "/" + key;
}
}  // namespace

void DepthReduction::append(const std::string& date, const std::vector<Supports>& stocks,
                            const std::vector<Json>& metadata,
                            const std::function<void(const std::string&, Support)>& save) {
    std::map<Key, std::vector<const Support*>> groups;
    for (std::size_t i = 0; i < stocks.size(); ++i) {
        auto info = metadata.at(i);
        const auto code = info.at("code").get<std::string>();
        info.erase("code");
        const auto keys = depth_keys(info);
        representative_[keys.front()] = info;
        if (!current_.contains(code) || current_.at(code) != info) {
            current_[code] = info;
            info["date"] = date;
            history_[code].push_back(info);
        }
        const auto& run = stocks[i].at("f85.two_sided_best_depth");
        if (run.values.empty()) continue;
        for (std::size_t level = 0; level < keys.size(); ++level) {
            const Key key{level, keys[level]};
            groups[key].push_back(&run);
            ++stock_days_[key];
        }
    }
    for (const auto& [key, runs] : groups) save(depth_run_id(key.first, key.second), merge_support(runs));
}

Json DepthReduction::finish(Json global_quality, const SupportEstimator& estimate,
                            const std::function<std::size_t(const std::string&)>& eligible_dates) {
    Json scales, qualities, assignments = Json::object(), fallbacks = Json::object();
    for (const auto level : levels) {
        scales[level] = Json::object();
        qualities[level] = Json::object();
    }
    for (const auto& [key, count] : stock_days_) {
        const auto& [level, name] = key;
        const auto id = depth_run_id(level, name);
        auto [values, info] = estimate(id, std::array{.5});
        scales[levels[level]][name] = values[0];
        info["eligible_dates"] = eligible_dates(id);
        info["eligible_stock_days"] = count;
        qualities[levels[level]][name] = std::move(info);
    }
    for (const auto& [key, info] : representative_) {
        const auto keys = depth_keys(info);
        const auto liquidity = info.at("liquidity").get<std::string>();
        for (std::size_t level = 0; level < levels.size(); ++level) {
            if (level == 0 && (liquidity.empty() || liquidity == "unknown" || liquidity == "global")) continue;
            const auto count = stock_days_.find({level, keys[level]});
            if (count == stock_days_.end() || count->second < (level + 1 == levels.size() ? 1 : 50)) continue;
            assignments[key] = {{"theta_D_f85", scales.at(levels[level]).at(keys[level])},
                                {"source_level", levels[level]}, {"source_key", keys[level]}};
            fallbacks[levels[level]] = fallbacks.value(levels[level], 0) + 1;
            break;
        }
        if (!assignments.contains(key)) throw std::logic_error("missing global depth fallback");
    }
    Json values{{"theta_D_f85_by_exchange_board_liquidity", assignments}, {"group_depth_scales", scales},
                {"stock_metadata", current_}, {"minimum_group_stock_days", 50}};
    for (const auto& [code, entries] : history_.items())
        if (entries.size() > 1) values["stock_metadata_history"][code] = entries;
    return group("f85_depth_scale", "positive_weighted_median_preregistered_fallback_v1",
                 values, {{"global", global_quality}, {"groups", qualities}}, fallbacks);
}

Json structural_groups_from(const SupportEstimator& estimate, const std::function<Json(Json)>& depth) {
    Json result;
    const auto [queue, queue_stats] = estimate("f16.queue_improvement_ratio", std::array{.5});
    const auto [price, price_stats] = estimate("f16.price_priority_ticks", std::array{.5});
    result["f16_priority_scales"] = group("f16_priority_scales", "positive_weighted_median_div_ln2_v1",
        {{"q0", 0.0}, {"c_queue", queue[0] / ln2}, {"c_priceprio", price[0] / ln2}},
        {{"f16.queue_improvement_ratio", queue_stats}, {"f16.price_priority_ticks", price_stats}});
    const auto [path, path_stats] = estimate("f31.bottleneck_quality", std::array{.5, .75, .9});
    result["f31_bottleneck_threshold"] = group("f31_bottleneck_threshold", "positive_weighted_quantile_p75_v1",
        {{"tau_hc", path[1]}, {"telemetry_quantiles", {{"p50", path[0]}, {"p90", path[2]}}}},
        {{"f31.bottleneck_quality", path_stats}});
    const auto [bbo, bbo_stats] = estimate("lambda42.best_R", std::array{.01, .05, .1});
    result["lambda42"] = group("lambda42", "combined_own_opp_positive_weighted_p05_v1",
        {{"lambda42", bbo[1]}, {"telemetry_quantiles", {{"p01", bbo[0]}, {"p10", bbo[2]}}}},
        {{"lambda42.best_R", bbo_stats}});
    result["f85_depth_scale"] = depth(estimate("f85.two_sided_best_depth", std::array{.5}).quality);
    const auto [rv, rv_stats] = estimate("lambda_RV.v32", std::array{.1});
    result["lambda_RV"] = group("lambda_RV", "spread_normalized_contiguous_32s_positive_weighted_p10_v1",
        {{"lambda_RV", rv[0]}}, {{"lambda_RV.v32", rv_stats}});
    const auto [depletion, depletion_stats] = estimate("p03.depletion", std::array{.5});
    result["p03_depletion_scale"] = group("p03_depletion_scale", "positive_real_depletion_weighted_median_v1",
        {{"theta_D_p03", depletion[0]}}, {{"p03.depletion", depletion_stats}});
    return result;
}

Json structural_groups(const Days& days, const std::map<std::string, std::vector<Json>>& metadata) {
    return structural_groups_from([&](const std::string& name, std::span<const double> probabilities) {
        const auto merged = reduce_days(days, name);
        if (merged.values.empty()) throw std::invalid_argument("required structural support is empty: " + name);
        return SupportEstimate{quantiles(merged, probabilities), quality(merged)};
    }, [&](Json global_quality) {
        DepthReduction depth;
        std::map<std::string, std::vector<Support>> by_group;
        for (const auto& [date, stocks] : days)
            depth.append(date, stocks, metadata.at(date), [&](const auto& key, Support run) {
                by_group[key].push_back(std::move(run));
            });
        return depth.finish(std::move(global_quality), [&](const auto& key, auto probabilities) {
            std::vector<const Support*> runs;
            for (const auto& run : by_group.at(key)) runs.push_back(&run);
            const auto merged = merge_support(runs);
            return SupportEstimate{quantiles(merged, probabilities), quality(merged)};
        }, [&](const auto& key) { return by_group.at(key).size(); });
    });
}
}  // namespace szse_calibration
