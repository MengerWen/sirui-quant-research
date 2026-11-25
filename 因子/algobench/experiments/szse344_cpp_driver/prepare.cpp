#include "driver.hpp"
#include "../../native/object_publication/internal.hpp"

#include <arrow/io/api.h>
#include <parquet/arrow/reader.h>

#include <bit>
#include <cmath>
#include <limits>

namespace b2 {
namespace {
double positive(const Json& value) {
    const auto answer = value.get<double>();
    require(std::isfinite(answer) && answer > 0, "frozen parameter must be finite and positive");
    return answer;
}

std::string signature(const Json& scales, std::uint64_t quantity, bool price, double gate) {
    std::string hex;
    hex.reserve(208);
    const auto push = [&](std::uint64_t word) {
        for (int i = 0; i < 8; ++i) {
            const auto byte = (word >> (i * 8)) & 255;
            hex += "0123456789abcdef"[byte >> 4];
            hex += "0123456789abcdef"[byte & 15];
        }
    };
    for (const auto* name : {"theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks", "p"})
        push(std::bit_cast<std::uint64_t>(positive(scales.at(name))));
    for (const auto* name : {"w_t", "w_q", "w_p"}) {
        const double weight = scales.value(name, 1.0);
        require(std::isfinite(weight) && weight >= 0, "frozen score weights must be finite and nonnegative");
        push(std::bit_cast<std::uint64_t>(weight));
    }
    push(std::bit_cast<std::uint64_t>(gate));
    push(std::bit_cast<std::uint64_t>(positive(scales.at("theta_marketability_ticks"))));
    push(0);  // seq_both
    push(quantity);
    push(price);
    return hex;
}

Json stock_options(const Json& runtime, const Json& p, const Json& structural_scales, std::uint64_t gate_ns,
                   std::uint64_t response_bytes, std::uint64_t iceberg_bytes) {
    const auto& groups = runtime.at("structural_calibration").at("parameter_groups");
    const auto& prior = groups.at("f16_priority_scales").at("values");
    const auto& f40 = groups.at("f40_matching_gates").at("values");
    const auto& tau = groups.at("f31_bottleneck_threshold").at("values").at("tau_hc");
    const auto power = positive(p.at("p"));
    const auto theta = positive(p.at("theta_wall_seconds"));
    const auto horizon_ns = static_cast<std::int64_t>(
        std::min(300000000001.0, theta * std::pow(-std::log(0.01), 1.0 / power) * 1e9));
    const auto price = p.value("c_price", positive(p.at("theta_price_ticks")));
    const auto search_ns = positive(f40.at("search_wall_seconds")) * 1e9;
    require(search_ns <= 86400000000000.0, "F40 search window exceeds one day");
    // Fixed XSHE A-share quote rule: 0.01 yuan × 10,000 native price units.
    std::vector<std::string> args{std::to_string(gate_ns), "-1", "100", "0.1", "-1",
        signature(p, 2, true, -1), signature(p, 0, true, .1), signature(p, 1, true, .1),
        signature(p, 1, false, .1), signature(p, 2, false, -1)};
    const auto append = [&](const Json& value) { args.push_back(pub::canonical_json(value)); };
    for (const auto* name : {"theta_wall_seconds", "theta_events", "theta_bbo_ticks", "theta_marketability_ticks",
                             "theta_qty"})
        append(positive(p.at(name)));
    for (const auto* name : {"c_depth_consumption", "c_state_response_ratio", "theta_chain_length",
                             "theta_incident_strength"})
        append(positive(p.value(name, Json(1.0))));
    append(positive(tau));
    append(horizon_ns);
    append(price);
    append(positive(p.value("c_queue_improvement", Json(1.0))));
    append(positive(p.value("c_marketability_gain", Json(1.0))));
    append(positive(p.value("c_quantity_reduction", Json(1.0))));
    append(gate_ns);
    append(response_bytes);
    append(f40.at("episode_wall_seconds"));
    append(f40.at("episode_event_gate"));
    append(static_cast<std::int64_t>(search_ns));
    append(f40.at("search_event_gate"));
    append(f40.at("price_upper_ticks"));
    append(f40.at("theta40_L"));
    append(groups.at("lambda40").at("values").at("lambda40"));
    append(iceberg_bytes);
    append(p.value("same_level_theta_ticks", 1.0));
    append(price);
    append(prior.at("c_priceprio"));
    append(prior.at("c_queue"));
    append(groups.at("lambda42").at("values").at("lambda42"));
    // Formal response-template theta constants in raw quote ticks.
    append(5.7707801635558535);
    append(2.8853900817779268);
    append(structural_scales.at("depth_scale"));
    append(positive(p.value("c_level_span", Json(1.0))));
    append(structural_scales.at("lambda_rv"));
    append(power);
    append(structural_scales.at("theta_p03"));
    return args;
}

using ReferenceRows = std::map<std::string, std::vector<Json>>;

Json primitive(const std::shared_ptr<arrow::Scalar>& value) {
    if (!value->is_valid) return nullptr;
    switch (value->type->id()) {
        case arrow::Type::INT64: return static_cast<arrow::Int64Scalar&>(*value).value;
        case arrow::Type::DOUBLE: {
            const auto number = static_cast<arrow::DoubleScalar&>(*value).value;
            require(!std::isinf(number), "frozen reference includes infinity");
            return std::isnan(number) ? Json(nullptr) : Json(number);
        }
        case arrow::Type::STRING:
        case arrow::Type::LARGE_STRING:
            return value->ToString();
        default: throw std::invalid_argument("frozen reference contains an unexpected Parquet type");
    }
}

std::pair<std::vector<std::string>, ReferenceRows> reference_rows(const fs::path& root, const Json& asset,
        const std::string& day) {
    const auto path = resolve(root, asset, "path");
    require(fs::is_regular_file(path) && fs::file_size(path) <= 64 * mib, "invalid signed Parquet input");
    auto file = checked(arrow::io::ReadableFile::Open(path_text(path)));
    auto bytes = checked(file->ReadAt(0, checked(file->GetSize())));
    ds::verify_sha256(pub::hash_bytes({reinterpret_cast<const char*>(bytes->data()), static_cast<std::size_t>(bytes->size())}).sha256,
                      asset.at("sha256").get<std::string>());
    auto reader = checked(parquet::arrow::OpenFile(std::make_shared<arrow::io::BufferReader>(bytes),
                                                    arrow::default_memory_pool()));
    const auto table = checked(reader->ReadTable());
    const auto names = table->ColumnNames();
    require(names.size() >= 2 && names[0] == "date" && names[1] == "code", "reference must begin with date and code");
    ReferenceRows rows;
    for (std::int64_t i = 0; i < table->num_rows(); ++i) {
        Json row = Json::object();
        for (int j = 0; j < table->num_columns(); ++j) row[names[j]] = primitive(checked(table->column(j)->GetScalar(i)));
        require(row.at("date") == day, "frozen reference has a foreign date");
        const auto code = row.at("code").get<std::string>();
        rows[code].push_back(std::move(row));
    }
    return {names, rows};
}
}  // namespace

Json prepare_options(const fs::path& config) {
    const auto directory = fs::absolute(config).parent_path();
    const auto input = read_json(config);
    require(input.at("schema_version") == "szse344-prepare-options-v1", "invalid option preparation schema");
    const auto plan = ds::Plan::from_json(signed_json(directory, input.at("input")).at("plan"));
    const auto runtime = signed_json(directory, input.at("runtime"));
    auto parameters = runtime.at("parameters");
    constexpr std::uint64_t gate = 3110000000ULL;
    const bool fixture = input.value("fixture", false);
    if (!fixture) {
        const auto& schema = runtime.at("schema_version");
        require((schema == "formal_open5m_runtime_parameters_corrected_344_v1" ||
                 schema == "formal_open5m_runtime_parameters_corrected_344_v2") &&
                runtime.at("execution_policy") == "score_only_frozen_parameters_no_calibration",
                "expected an accepted corrected344 runtime");
        auto payload = runtime;
        payload.erase("bundle_content_sha256");
        ds::verify_sha256(digest_of(payload), runtime.at("bundle_content_sha256").get<std::string>());
        ds::verify_sha256(digest_of(runtime.at("structural_calibration")),
                          runtime.at("structural_calibration_content_sha256").get<std::string>());
        // Corrected344 stores just the global scales in parameters. The signed
        // estimator defines the exponent used by the scorer and its horizon.
        const auto& estimator = runtime.at("kernel_calibration").at("estimator");
        require(estimator.at("p") == 1 && (!parameters.contains("p") || parameters.at("p") == 1),
                "corrected344 requires the frozen kernel exponent p=1");
        parameters["p"] = estimator.at("p");
    }
    require(plan.date >= "2023-04-10", "day precedes the frozen XSHE quote rule");
    const auto binary = signed_file(directory, input.at("scales_binary"));
    pub::detail::Scratch scratch(resolve(directory, input, "scratch_root"));
    const auto plan_input = scratch.path() / "stock-requests.jsonl";
    const auto bundle = scratch.path() / "binding.json";
    const auto scales_path = scratch.path() / "stock-scales.json";
    Json requests = Json::array();
    for (const auto& code : plan.codes) {
        require(code.size() == 6 && (code.starts_with("0") || code.starts_with("3")), "non-Shenzhen A-share stock");
        requests.push_back({code, plan.date});
    }
    pub::durable_bytes(plan_input, pub::canonical_json(requests) + "\n");
    pub::durable_bytes(bundle, pub::canonical_json({{"bundle", runtime.at("structural_calibration")}}) + "\n");
    require(pub::detail::run_program(binary, plan_input, scales_path, {"--binding", path_text(bundle)}) == 0,
            "original stock_structural_scales rejected the frozen bundle");
    const auto scales = read_json(scales_path);
    require(scales.is_array() && scales.size() == plan.codes.size(), "structural scales omit stocks");
    const auto workspaces = input.value("stock_workspace_bytes", Json::object());
    for (auto it = workspaces.begin(); it != workspaces.end(); ++it)
        require(std::binary_search(plan.codes.begin(), plan.codes.end(), it.key()), "workspace code lies outside pool");
    Json stock = Json::object();
    for (std::size_t i = 0; i < plan.codes.size(); ++i) {
        const auto workspace = workspaces.value(plan.codes[i], std::array{2 * gib, gib});
        require(workspace[0] > 0 && workspace[0] <= response_graph_limit && workspace[1] > 0 && workspace[1] <= f40_graph_limit,
                "stock workspace exceeds admitted bounds");
        stock[plan.codes[i]] = stock_options(runtime, parameters, scales.at(i), gate, workspace[0], workspace[1]);
    }
    Json output{{"schema_version", "szse344-probe-options-v1"}, {"date", plan.date},
        {"runtime_sha256", input.at("runtime").at("sha256")}, {"stocks", stock}};
    if (!fixture) {
        Json groups = Json::object();
        for (const auto* name : {"f16_priority_scales", "f31_bottleneck_threshold", "f40_matching_gates",
                                "lambda40", "lambda42", "f85_depth_scale", "lambda_RV", "p03_depletion_scale"})
            groups[name] = 601;
        output["runtime_content_sha256"] = runtime.at("bundle_content_sha256");
        output["replay_parameter_binding"] = {
            {"schema_version", "frozen-replay-parameter-binding-corrected-344-v1"},
            {"replay_options", runtime.at("structural_calibration").at("replay_options")},
            {"runtime_content_sha256", runtime.at("bundle_content_sha256")},
            {"structural_content_sha256", runtime.at("structural_calibration_content_sha256")},
            {"feature_scope_identity", runtime.at("feature_scope_identity")},
            {"global_kernel_parameters", runtime.at("parameters")},
            {"structural_group_date_counts", groups}};
    }
    return output;
}

Json prepare_reference(const fs::path& config) {
    const auto directory = fs::absolute(config).parent_path();
    const auto input = read_json(config);
    require(input.at("schema_version") == "szse344-prepare-reference-v1", "invalid reference preparation schema");
    const auto summary = signed_json(directory, input.at("comparison"));
    const std::string day = summary.at("date");
    require(summary.at("schema_version") == "szse344-native-four-source-panel-probe-v1" &&
            summary.at("accepted") == true && summary.at("scientific_audits_checked") == true &&
            summary.at("coverage") == "full_pool", "expected a frozen, accepted full-pool comparison");
    const auto f40 = signed_json(directory, input.at("f40_matching_digests"));
    const auto audit = signed_json(directory, input.at("production_audit"));
    require(audit.at("market") == "XSHE" && audit.at("date") == day &&
            audit.at("content_sha256") == summary.at("production_method_comparison").at("native_sha256"),
            "legacy production audit does not match its accepted summary");
    auto [maxima_schema, maxima] = reference_rows(directory, input.at("order_maxima"), day);
    require(summary.at("order_maxima_comparison").at("artifact_sha256") == input.at("order_maxima").at("sha256") &&
            summary.at("f40_edge_comparison").at("artifact_sha256") == input.at("f40_matching_digests").at("sha256"),
            "legacy maxima or F40 artifact differs from its accepted summary");
    const auto& metrics = summary.at("stock_metrics");
    require(metrics.is_object() && !metrics.empty() && metrics.size() == maxima.size() && f40.size() == maxima.size(),
            "legacy audit coverage differs");
    std::map<std::string, Json> results;
    for (auto it = metrics.begin(); it != metrics.end(); ++it) {
        const auto& code = it.key();
        require(maxima.at(code).size() == 15, "legacy maxima coverage differs for " + code);
        results.emplace(code, Json{{"input_tables_sha256", ds::identities_sha256(it->at("input_tables"))},
            {"result", {{"matching", it->at("matching")}, {"f40_matching_audit", f40.at(code)},
                        {"order_maxima", std::move(maxima.at(code))}}}});
    }
    for (const auto name : pub::four_sources) {
        const std::string source(name);
        const auto& files = input.at("sources").at(source);
        const auto& accepted = summary.at("sources").at(source);
        require(files.at("panel").at("sha256") == accepted.at("panel_sha256") &&
                files.at("audit").at("sha256") == accepted.at("audit_sha256"),
                "legacy source differs from accepted comparison: " + source);
        auto [panel_columns, panels] = reference_rows(directory, files.at("panel"), day);
        auto [audit_columns, audits] = reference_rows(directory, files.at("audit"), day);
        require(panels.size() == results.size() && audits.size() == results.size() &&
                panel_columns.size() == 2 + accepted.at("columns").get<std::size_t>(), "legacy source coverage differs");
        for (auto& [code, record] : results) {
            require(panels.at(code).size() == 1 && audits.at(code).size() == 1, "legacy source repeats a stock");
            auto& result = record["result"];
            result["panels"][source] = std::move(panels.at(code).front());
            result["audits"][source] = std::move(audits.at(code).front());
            result["audit_columns"][source] = audit_columns;
        }
    }
    Json digests = Json::object(), expected_tables = Json::object();
    for (const auto& [code, data] : results) {
        digests[code] = digest_of(comparable_stock(data));
        expected_tables[code] = metrics.at(code).at("input_tables");
    }
    Json reference{{"schema_version", "szse344-driver-reference-v1"}, {"date", day},
            {"stock_result_sha256", digests}, {"production_audit_sha256", audit.at("content_sha256")},
            {"accepted_comparison_sha256", input.at("comparison").at("sha256")}, {"input_tables", expected_tables}};
    if (input.contains("feature_manifest")) {
        const auto& binding = input.at("feature_manifest");
        require(binding.at("sha256").get<std::string>() == B2_FEATURE_SCOPE_SHA,
                "fast reference needs the registered corrected344 scope");
        const auto manifest = signed_json(directory, binding);
        const auto& features = manifest.at("features");
        require(features.size() == FactorRow{}.size(), "fast reference factor count differs");
        Json rows = Json::object();
        for (const auto& [code, data] : results) {
            FactorRow values;
            for (std::size_t i = 0; i < values.size(); ++i) {
                const auto& feature = features.at(i);
                require(feature.at("index") == i, "fast reference factor order differs");
                const auto& raw = data.at("result").at("panels")
                    .at(feature.at("source").get<std::string>()).at(feature.at("original_column").get<std::string>());
                values[i] = raw.is_null() ? missing_factor() : raw.get<double>();
            }
            rows[code] = factor_row_sha256(values);
        }
        reference["fast_panel_row_sha256"] = std::move(rows);
    }
    return reference;
}
}  // namespace b2
