#include "calibration.hpp"

#include <cmath>
#include <iostream>
#include <limits>

namespace {
using szse_calibration::Json;
using szse_calibration::fs::path;
using szse_calibration::read_json;

void require_equal(const Json& observed, const Json& expected, const std::string& field) {
    if (observed != expected)
        throw std::runtime_error(field + " differs: " + observed.dump() + " versus " + expected.dump());
}

void check(const Json& oracle, const path& output) {
    const auto runtime = read_json(output / "runtime.json");
    const auto& kernel = runtime.at("kernel_calibration");
    require_equal(runtime.at("parameters"), oracle.at("theta"), "six runtime scales");
    require_equal(kernel.at("date_medians"), oracle.at("date_medians"), "daily kernel medians and support");
    for (const auto& [name, scale] : kernel.at("scales").items()) {
        auto row = scale;
        row["full_period_median"] = row.at("m");
        row.erase("m");
        require_equal(row, oracle.at("fit").at(name), "kernel " + name);
    }
    const auto& groups = runtime.at("structural_calibration").at("parameter_groups");
    const auto& support = oracle.at("structure");
    const auto observed = [&](std::string_view group, std::string_view value) -> const Json& {
        return groups.at(group).at("values").at(value);
    };
    const auto q = [&](std::string_view name, std::string_view probability) -> const Json& {
        return support.at(name).at("quantiles").at(probability);
    };
    const auto quality = [&](std::string_view group, std::string_view slot, std::string_view support_id) {
        const auto& actual = groups.at(group).at("sample_quality").at(slot);
        const auto& expected = support.at(support_id);
        require_equal(actual.at("eligible_observations"), expected.at("eligible"), std::string(support_id) + " count");
        require_equal(actual.at("support_count"), expected.at("support_count"), std::string(support_id) + " distinct count");
    };
    quality("f16_priority_scales", "f16.queue_improvement_ratio", "f16.queue_improvement_ratio");
    quality("f16_priority_scales", "f16.price_priority_ticks", "f16.price_priority_ticks");
    quality("f31_bottleneck_threshold", "f31.bottleneck_quality", "f31.bottleneck_quality");
    quality("lambda42", "lambda42.best_R", "lambda42.best_R");
    quality("f85_depth_scale", "global", "f85.two_sided_best_depth");
    quality("lambda_RV", "lambda_RV.v32", "lambda_RV.v32");
    quality("p03_depletion_scale", "p03.depletion", "p03.depletion");
    require_equal(observed("f16_priority_scales", "c_queue"),
        q("f16.queue_improvement_ratio", "0.5").get<double>() / szse_calibration::ln2, "F16 queue");
    require_equal(observed("f16_priority_scales", "c_priceprio"),
        q("f16.price_priority_ticks", "0.5").get<double>() / szse_calibration::ln2, "F16 price");
    require_equal(observed("f31_bottleneck_threshold", "tau_hc"), q("f31.bottleneck_quality", "0.75"), "F31");
    require_equal(observed("f31_bottleneck_threshold", "telemetry_quantiles"),
        {{"p50", q("f31.bottleneck_quality", "0.5")}, {"p90", q("f31.bottleneck_quality", "0.9")}}, "F31 telemetry");
    require_equal(observed("lambda42", "lambda42"), q("lambda42.best_R", "0.05"), "F42");
    require_equal(observed("lambda42", "telemetry_quantiles"),
        {{"p01", q("lambda42.best_R", "0.01")}, {"p10", q("lambda42.best_R", "0.1")}}, "F42 telemetry");
    require_equal(observed("f85_depth_scale", "group_depth_scales").at("global").at("global"),
        q("f85.two_sided_best_depth", "0.5"), "F85");
    require_equal(observed("lambda_RV", "lambda_RV"), q("lambda_RV.v32", "0.1"), "RV");
    require_equal(observed("p03_depletion_scale", "theta_D_p03"), q("p03.depletion", "0.5"), "P03");

    const auto stages = read_json(output / "f40_stages.json");
    require_equal(stages.at("parameters"), oracle.at("parameters"), "final F40 inputs");
    require_equal(stages.at("theta40_L"), oracle.at("theta40_L"), "final F40 length");
    require_equal(stages.at("stages").size(), oracle.at("stages").size(), "F40 stage count");
    for (std::size_t i = 0; i < stages.at("stages").size(); ++i) {
        const auto& stage = stages.at("stages").at(i);
        const auto& expected = oracle.at("stages").at(i);
        const auto name = stage.at("stage").get<std::string>();
        require_equal(name, expected.at("stage"), "F40 stage order");
        const auto& daily = stages.at("daily_audit").at(name);
        for (const auto& [id, info] : expected.at("observations").items()) {
            require_equal(stage.at("quantiles").at(id), info.at("quantiles").begin().value(), "F40 " + id);
            std::int64_t count = 0;
            for (const auto& [day, row] : daily.items())
                count += row.at("eligible_observations").at(id).get<std::int64_t>();
            require_equal(count, info.at("eligible"), "F40 " + id + " observations");
        }
        for (const auto& [date, counts] : expected.at("day_counts").items())
            for (const auto& [key, count] : counts.items())
                require_equal(daily.at(date).at("counts").at(key), count, "F40 " + name + " " + date + " " + key);
        if (expected.contains("matching_sha256")) {
            for (const auto& [date, digest] : expected.at("matching_sha256").items())
                require_equal(daily.at(date).at("matching_sha256"), digest, "F40 matched edge identities and weights " + date);
        }
    }
}

void check_large_graph_configuration(const path& output) {
    constexpr auto gib = 1ULL << 30;
    const auto root = output.parent_path();
    auto job = read_json(root / "job.json");
    job["workers"] = 4;
    job["graph_bytes_per_worker"] = 17 * gib;
    job["graph_pool_bytes"] = 32 * gib;
    job["max_stock_graph_bytes"] = 24 * gib;
    const auto target = root / "large-graph-configuration";
    job["output"]["root"] = "large-graph-configuration";
    const auto manifest = root / "large-graph-job.json";
    szse_calibration::publication::durable_bytes(manifest, job.dump());
    szse_calibration::calibrate(job, manifest);
    const auto receipt = read_json(target / "receipt.json");
    const auto& graph = receipt.at("graph_resources");
    require_equal(graph.at("pool_bytes"), 32 * gib, "shared graph pool");
    require_equal(graph.at("max_stock_bytes"), 24 * gib, "large per-stock graph limit");
    if (graph.at("peak_admitted_bytes").get<std::uint64_t>() > gib)
        throw std::runtime_error("small stocks used disproportionate graph reservations");
    const auto& memory = receipt.at("memory_admission");
    std::uint64_t reserved = 0;
    for (const auto part : {"graph_pool_bytes", "input_budget_bytes", "support_budget_bytes",
                            "source_reserved_bytes", "tile_reserved_bytes"})
        reserved += memory.at(part).get<std::uint64_t>();
    if (reserved > 88 * gib || reserved > memory.at("limit_bytes").get<std::uint64_t>())
        throw std::runtime_error("combined memory reservations exceed the 88 GiB limit");
    for (const auto artifact : {"kernel.json", "f40_stages.json"})
        require_equal(read_json(target / artifact), read_json(output / artifact), artifact);
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 3) throw std::invalid_argument("expected oracle file and output directory");
        check(read_json(argv[1]), argv[2]);
        check_large_graph_configuration(argv[2]);
        std::cout << "Frozen kernel, structure and F40 reference passed\n";
        return 0;
    } catch (const std::exception& failure) {
        std::cerr << failure.what() << '\n';
        return 1;
    }
}
