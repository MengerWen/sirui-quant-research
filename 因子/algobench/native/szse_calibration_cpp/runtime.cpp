#include "calibration.hpp"

#define main szse_stock_scale_legacy_cli
#define wmain szse_stock_scale_legacy_wcli
#include "../stock_structural_scales.cpp"
#undef wmain
#undef main

#include "receipt_store.hpp"
#include <fstream>

namespace szse_calibration {
namespace {
constexpr std::uint64_t object_limit = 256ULL << 20;

Json parameters_from(const Json& kernel) {
    const auto& values = kernel.at("scales");
    const auto names = scale_contract();
    if (!values.is_object() || values.size() != names.size())
        throw std::invalid_argument("kernel scale set differs");
    Json result;
    for (const auto& [name, source] : names.items()) result[name] = values.at(name).at("theta");
    Scales::from_json(result);
    return result;
}

void verify_hash(Json value, const char* field) {
    const auto expected = value.at(field).get<std::string>();
    value.erase(field);
    if (hash(value) != expected) throw std::runtime_error(std::string("content SHA-256 differs: ") + field);
}
}  // namespace

Json read_json(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("cannot read " + path.string());
    return Json::parse(in);
}

std::string hash(const Json& value) {
    return publication::hash_bytes(publication::canonical_json(value)).sha256;
}

Json read_verified(const Json& reference) {
    const auto path = fs::u8path(reference.at("path").get<std::string>());
    if (fs::file_size(path) > object_limit) throw std::length_error("frozen source exceeds read budget");
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("cannot read frozen source " + path.string());
    const std::string bytes((std::istreambuf_iterator<char>(in)), {});
    if (in.bad() || publication::hash_bytes(bytes).sha256 != reference.at("sha256").get<std::string>())
        throw std::runtime_error("frozen source SHA-256 differs");
    return Json::parse(bytes);
}

Json build_runtime(const Json& contract, Json kernel, Json structural, const Json& sources) {
    const auto bounded = kernel.value("timing_only", false);
    Json result{
        {"schema_version", bounded ? "open5m-xshe-bounded-runtime-v1" : "formal_open5m_runtime_parameters_corrected_344_v1"},
        {"parameters", parameters_from(kernel)},
        {"structural_calibration_content_sha256", hash(structural)},
        {"feature_scope_identity", contract.at("feature_scope_identity")},
        {"source_files", sources},
        {"candidate_gate_config_hash", contract.at("candidate_gate_config_hash")},
        {"execution_policy", "score_only_frozen_parameters_no_calibration"},
        {"calibration", {{"factor_window_id", "open5m_v1"},
            {"factor_window_token", contract.at("factor_window_token")},
            {"factor_window_spec_hash", contract.at("factor_window_spec_hash")},
            {"return_labels_read", false}, {"kernel_date_count", kernel.at("dates").size()},
            {"structural_date_count", structural.at("dates").size()},
            {"evaluation_kind", kernel.at("evaluation_kind")}}},
        {"kernel_calibration", std::move(kernel)}, {"structural_calibration", std::move(structural)}};
    if (bounded) result["timing_only"] = true;
    result["bundle_content_sha256"] = hash(result);
    return result;
}

Json verify_runtime(const Json& document, const Json& kernel, const Json& structural) {
    const auto bounded = document.value("timing_only", false);
    const auto runtime_schema = bounded ? "open5m-xshe-bounded-runtime-v1" : "formal_open5m_runtime_parameters_corrected_344_v1";
    const auto kernel_schema = bounded ? "open5m-xshe-bounded-kernel-v1" : "formal_kernel_scales_open5m_2024_2026q2_v1";
    const auto structural_schema = bounded ? "open5m-xshe-bounded-structural-v1" : "open5m-structural-calibration-corrected-344-bundle-v1";
    if (document.at("schema_version").get<std::string>() != runtime_schema
        || kernel.at("schema_version").get<std::string>() != kernel_schema
        || structural.at("schema_version").get<std::string>() != structural_schema
        || document.at("kernel_calibration") != kernel || document.at("structural_calibration") != structural
        || document.at("parameters") != parameters_from(kernel)
        || kernel.at("dates") != structural.at("dates")
        || document.at("execution_policy").get<std::string>() != "score_only_frozen_parameters_no_calibration"
        || document.at("structural_calibration_content_sha256").get<std::string>() != hash(structural)
        || structural.at("calibration_status").get<std::string>() != "complete"
        || document.at("calibration").at("return_labels_read") != false
        || structural.at("factor_bank_parameter_conformance") != true)
        throw std::invalid_argument("runtime parameter contract differs");
    verify_hash(document, "bundle_content_sha256");
    verify_hash(kernel, "bundle_sha256");
    const auto& groups = structural.at("parameter_groups");
    const std::map<std::string, std::vector<std::string>> required{
        {"f16_priority_scales", {"c_queue", "c_priceprio"}}, {"f31_bottleneck_threshold", {"tau_hc"}},
        {"f40_matching_gates", {"episode_wall_seconds", "episode_event_gate", "search_wall_seconds",
            "search_event_gate", "price_upper_ticks", "theta40_L"}},
        {"lambda40", {"lambda40"}}, {"lambda42", {"lambda42"}}, {"f85_depth_scale", {}},
        {"lambda_RV", {"lambda_RV"}}, {"p03_depletion_scale", {"theta_D_p03"}}};
    if (groups.size() != required.size()) throw std::invalid_argument("runtime structural group set differs");
    for (const auto& [group, fields] : required) {
        const auto& row = groups.at(group);
        if (row.at("sample_quality").empty()) throw std::invalid_argument("runtime support receipt is empty: " + group);
        for (const auto& field : fields) positive(row.at("values").at(field), group + "." + field);
    }
    if (groups.at("f40_matching_gates").at("values").at("merge_rounds") != 1
        || groups.at("f31_bottleneck_threshold").at("values").at("tau_hc").get<double>() >= 1.0)
        throw std::invalid_argument("runtime F40 or F31 boundary differs");
    const auto& date = kernel.at("dates").back();
    const auto& stocks = groups.at("f85_depth_scale").at("values").at("stock_metadata");
    for (const auto& [code, metadata] : stocks.items()) resolve(groups, empty, Json::array({code, date}));
    std::string unseen;
    for (unsigned code = 1; code < 100000; ++code) {
        const auto suffix = std::to_string(code);
        unseen = std::string(6 - suffix.size(), '0') + suffix;
        if (!stocks.contains(unseen)) break;
    }
    const auto fallback = resolve(groups, empty, Json::array({unseen, date}));
    return {{"known_stock_count", stocks.size()}, {"fallback", fallback},
            {"runtime_content_sha256", document.at("bundle_content_sha256")}};
}

Json verify_output(publication::ObjectStore& store, const std::string& prefix) {
    const auto get = [&](std::string_view name) {
        auto found = publication::read_object(store, prefix + std::string(name), object_limit);
        if (!found) throw std::runtime_error("missing calibration output " + std::string(name));
        return *std::move(found);
    };
    const auto receipt = Json::parse(get("receipt.json").bytes);
    if (receipt.at("schema_version").get<std::string>() != "szse-open5m-calibration-receipt-v1")
        throw std::invalid_argument("invalid calibration receipt schema");
    verify_hash(receipt, "content_sha256");
    const auto artifact = [&](std::string_view name) {
        auto object = get(name);
        const auto& expected = receipt.at("artifacts").at(name);
        if (object.digest.sha256 != expected.at("sha256").get<std::string>() || object.digest.bytes != expected.at("bytes"))
            throw std::runtime_error("readback identity differs: " + std::string(name));
        return Json::parse(object.bytes);
    };
    const auto runtime = artifact("runtime.json");
    const auto kernel = artifact("kernel.json");
    const auto structural = artifact("structural.json");
    const auto stages = artifact("f40_stages.json");
    verify_hash(stages, "content_sha256");
    for (const auto& stage : stages.at("stages")) {
        const auto& days = stages.at("daily_audit").at(stage.at("stage").get<std::string>());
        const auto& hashes = stage.at("daily_receipt_hashes");
        if (days.size() != hashes.size() || days.size() != kernel.at("dates").size())
            throw std::invalid_argument("F40 daily coverage differs");
        for (const auto& date : kernel.at("dates"))
            if (hash(days.at(date.get<std::string>())) != hashes.at(date.get<std::string>()).get<std::string>())
                throw std::runtime_error("F40 daily receipt SHA-256 differs");
    }
    if (structural.at("f40_staged_content_sha256") != stages.at("content_sha256")
        || runtime.at("source_files").at("kernel").at("sha256") != receipt.at("artifacts").at("kernel.json").at("sha256")
        || runtime.at("source_files").at("structural").at("sha256") != receipt.at("artifacts").at("structural.json").at("sha256"))
        throw std::runtime_error("runtime binding and publication receipt differ");
    return verify_runtime(runtime, kernel, structural);
}
}  // namespace szse_calibration
