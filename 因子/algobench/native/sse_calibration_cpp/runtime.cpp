#include "calibration.hpp"
#include "frozen_contract.hpp"
#include "receipt_store.hpp"

#define main sse_stock_scale_legacy_cli
#define wmain sse_stock_scale_legacy_wcli
#include "../stock_structural_scales.cpp"
#undef wmain
#undef main

#include <fstream>

namespace sse_calibration {
namespace {
constexpr std::uint64_t object_limit = 256ULL << 20;
}

Json read_json(const fs::path& path) {
    if (fs::file_size(path) > object_limit) throw std::length_error("calibration JSON exceeds read budget");
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot read " + path.string());
    return Json::parse(input);
}

Json read_verified(const Json& reference, const fs::path& root) {
    const auto path = root / fs::u8path(reference.at("path").get<std::string>());
    if (fs::file_size(path) > object_limit) throw std::length_error("frozen source exceeds read budget");
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot read frozen source " + path.string());
    const std::string bytes((std::istreambuf_iterator<char>(input)), {});
    if (input.bad() || objects::hash_bytes(bytes).sha256 != reference.at("sha256").get<std::string>())
        throw std::runtime_error("source SHA-256 differs: " + path.string());
    return Json::parse(bytes);
}

std::string hash(const Json& value) {
    return objects::hash_bytes(objects::canonical_json(value)).sha256;
}

std::string hash_dates(std::span<const std::string> dates) {
    std::string lines;
    for (const auto& date : dates) lines += date + '\n';
    return objects::hash_bytes(lines).sha256;
}

void verify_hash(const Json& value, const char* field) {
    const auto& expected = value.at(field);
    auto body = value;
    body.erase(field);
    if (hash(body) != expected.get<std::string>())
        throw std::runtime_error(std::string("content SHA-256 differs: ") + field);
}

Scales Scales::from_json(const Json& values) {
    if (!values.is_object() || values.size() != 6) throw std::invalid_argument("SSE requires six observed scales");
    const auto read = [&](const char* key) { return positive(values.at(key), key); };
    return {read("theta_wall_seconds"), read("theta_events"), read("theta_qty"), read("theta_price_ticks"),
            read("theta_bbo_ticks"), read("theta_marketability_ticks")};
}

Json kernel_values(const Json& kernel) {
    const auto& scales = kernel.at("scales");
    Json values;
    if (scales.size() != 6) throw std::invalid_argument("SSE requires six observed scales");
    for (const auto& [name, row] : scales.items()) values[name] = row.at("theta");
    Scales::from_json(values);
    return values;
}

Json verify_runtime(const Json& runtime) {
    verify_hash(runtime, "content_sha256");
    const auto& kernel = runtime.at("kernel_calibration");
    const auto& structural = runtime.at("structural_calibration");
    const auto dates = structural.at("dates").get<std::vector<std::string>>();
    const bool timing = runtime.at("timing_only").get<bool>();
    const auto contract = Json::parse(frozen_contract);
    if (runtime.at("schema_version") != "sse-public340-runtime-v1"
            || runtime.at("scope_sha256").get<std::string>() != scope_sha
            || runtime.at("execution_policy") != "score_only_frozen_parameters_no_calibration"
            || kernel.at("schema_version") != "formal_kernel_scales_open5m_2024_2026q2_v1"
            || structural.at("schema_version") != "sse-public340-structural-bundle-v1"
            || structural.at("scope_sha256").get<std::string>() != scope_sha || structural.at("dates") != kernel.at("dates")
            || structural.at("parameter_contracts") != contract.at("parameter_contracts")
            || structural.at("execution_contract") != contract.at("execution_contract")
            || kernel.at("candidate_policy") != contract.at("candidate_policy") || kernel.at("estimator") != contract.at("estimator")
            || structural.at("labels_or_returns_read") != false || structural.at("calibration_status") != "complete"
            || structural.at("kernel_source") != runtime.at("source_files").at("kernel")
            || dates.empty() || !std::ranges::is_sorted(dates) || std::ranges::adjacent_find(dates) != dates.end()
            || structural.at("selected_dates_sha256").get<std::string>() != hash_dates(dates)
            || (!timing && (dates.size() != 601 || hash_dates(dates) != full_dates_sha))
            || (timing && structural.value("kernel_estimation_scope", "") == "selected_dates" && dates.size() > 5))
        throw std::invalid_argument("SSE runtime schema, coverage or purpose differs");
    verify_hash(kernel, "bundle_sha256");
    const auto parameters = timing ? structural.at("kernel_values_used") : kernel_values(kernel);
    Scales::from_json(parameters);
    if (runtime.at("parameters") != parameters || (timing && kernel.at("timing_only") != true)
            || (structural.value("kernel_estimation_scope", "") == "selected_dates" && parameters != kernel_values(kernel))
            || (timing && structural.value("kernel_estimation_scope", "") != "selected_dates"
                && !structural.at("engineering_kernel_source_sha256").is_string()))
        throw std::invalid_argument("runtime parameters differ from their frozen inputs");
    const auto& groups = structural.at("parameter_groups");
    const std::map<std::string, std::vector<std::string>> required{
        {"f16_priority_scales", {"c_queue", "c_priceprio"}}, {"f31_bottleneck_threshold", {"tau_hc"}},
        {"f40_matching_gates", {"episode_wall_seconds", "episode_event_gate", "search_wall_seconds",
            "search_event_gate", "price_upper_ticks", "theta40_L"}},
        {"lambda40", {"lambda40"}}, {"lambda42", {"lambda42"}}, {"f85_depth_scale", {}},
        {"lambda_RV", {"lambda_RV"}}, {"p03_depletion_scale", {"theta_D_p03"}}};
    if (groups.size() != required.size()) throw std::invalid_argument("structural group inventory differs");
    for (const auto& [key, fields] : required) {
        const auto& row = groups.at(key);
        if (row.at("calibrated_exchanges") != Json::array({"XSHG"}) || row.at("sample_quality").empty())
            throw std::invalid_argument("missing XSHG sample quality: " + key);
        for (const auto& field : fields) positive(row.at("values").at(field), field);
    }
    if (groups.at("f31_bottleneck_threshold").at("values").at("tau_hc").get<double>() >= 1
            || groups.at("f40_matching_gates").at("values").at("merge_rounds") != 1)
        throw std::invalid_argument("F31 or F40 runtime boundary differs");
    const auto& stocks = groups.at("f85_depth_scale").at("values").at("stock_metadata_history");
    if (stocks.empty()) throw std::invalid_argument("missing XSHG depth history");
    const auto empty = Json::object();
    for (const auto& [code, history] : stocks.items()) {
        for (const auto& entry : history) resolve(groups, empty, Json::array({code, entry.at("date")}));
    }
    return {{"known_stock_count", stocks.size()}, {"date_count", dates.size()},
            {"runtime_content_sha256", runtime.at("content_sha256")}};
}

Json verify_output(objects::ObjectStore& store) {
    const auto read = [&](std::string_view key) {
        auto item = objects::read_object(store, key, object_limit);
        if (!item) throw std::runtime_error("missing calibration object: " + std::string(key));
        return std::move(*item);
    };
    const auto receipt = Json::parse(read("receipt.json").bytes);
    verify_hash(receipt, "content_sha256");
    if (receipt.at("schema_version") != "sse-open5m-calibration-receipt-v1")
        throw std::invalid_argument("SSE publication receipt schema differs");
    const auto artifact = [&](const std::string& name) {
        const auto item = read(name);
        const auto& digest = receipt.at("artifacts").at(name);
        if (digest.at("sha256").get<std::string>() != item.digest.sha256 || digest.at("bytes") != item.digest.bytes)
            throw std::runtime_error("published bytes differ: " + name);
        return Json::parse(item.bytes);
    };
    const auto runtime = artifact("runtime.json");
    const auto kernel = artifact("kernel.json");
    const auto structural = artifact("structural.json");
    const auto stages = artifact("f40_stages.json");
    verify_hash(stages, "content_sha256");
    if (runtime.at("kernel_calibration") != kernel || runtime.at("structural_calibration") != structural
            || structural.at("f40_stages") != stages || stages.at("dates") != kernel.at("dates")
            || stages.at("stages").size() != stage_names.size())
        throw std::invalid_argument("runtime and published sources differ");
    for (const std::string id : {"kernel", "structural"}) {
        if (runtime.at("source_files").at(id).at("sha256") != receipt.at("artifacts").at(id + ".json").at("sha256"))
            throw std::runtime_error("source SHA-256 differs from publication receipt: " + id);
    }
    for (std::size_t i = 0; i < stage_names.size(); ++i) {
        const auto key = stage_names[i];
        const auto& stage = stages.at("stages").at(i);
        const auto& audits = stages.at("daily_audit").at(key);
        const auto& hashes = stage.at("daily_receipt_hashes");
        if (stage.at("stage").get<std::string>() != key || audits.size() != kernel.at("dates").size()
                || hashes.size() != audits.size())
            throw std::invalid_argument("F40 stage coverage differs");
        for (const auto& date : kernel.at("dates")) {
            const auto day = date.get<std::string>();
            if (hash(audits.at(day)) != hashes.at(day).get<std::string>())
                throw std::runtime_error("F40 day digest differs: " + day);
        }
    }
    auto result = verify_runtime(runtime);
    result["runtime_sha256"] = receipt.at("artifacts").at("runtime.json").at("sha256");
    return result;
}

}  // namespace sse_calibration
