#include "calibration.hpp"

#include <bit>
#include <iostream>

namespace {
using sse_calibration::Json;
using sse_calibration::read_json;

void check_equal(const Json& observed, const Json& expected, const std::string& label) {
    if (observed != expected) throw std::runtime_error(label + " differs");
}

void compare_structure(const Json& structural, const Json& expected) {
    const auto& groups = structural.at("parameter_groups");
    const auto values = [&](const char* group) -> const Json& { return groups.at(group).at("values"); };
    const auto q = [&](const char* id, const char* probability) {
        return expected.at(id).at("quantiles").at(probability).get<double>();
    };
    const std::map<std::string, std::string> supports{
        {"f16.queue_improvement_ratio", "f16_priority_scales"}, {"f16.price_priority_ticks", "f16_priority_scales"},
        {"f31.bottleneck_quality", "f31_bottleneck_threshold"}, {"lambda42.best_R", "lambda42"},
        {"f85.two_sided_best_depth", "f85_depth_scale"}, {"lambda_RV.v32", "lambda_RV"},
        {"p03.depletion", "p03_depletion_scale"}};
    for (const auto& [support, group] : supports) {
        const auto& quality = groups.at(group).at("sample_quality");
        check_equal(quality.at(group == "f85_depth_scale" ? "global" : support).at("eligible_observations"),
            expected.at(support).at("eligible_observations"), support + " eligible population");
    }
    constexpr double ln2 = 0x1.62e42fefa39efp-1;
    check_equal(values("f16_priority_scales"), {{"c_queue", q("f16.queue_improvement_ratio", "0.5") / ln2},
        {"c_priceprio", q("f16.price_priority_ticks", "0.5") / ln2}, {"q0", 0.0}}, "F16 scales");
    check_equal(values("f31_bottleneck_threshold"), {{"tau_hc", q("f31.bottleneck_quality", "0.75")},
        {"telemetry_quantiles", {{"p50", q("f31.bottleneck_quality", "0.5")},
            {"p90", q("f31.bottleneck_quality", "0.9")}}}}, "F31 threshold");
    check_equal(values("lambda42"), {{"lambda42", q("lambda42.best_R", "0.05")},
        {"telemetry_quantiles", {{"p01", q("lambda42.best_R", "0.01")}, {"p10", q("lambda42.best_R", "0.1")}}}},
        "F42 penalty");
    check_equal(values("f85_depth_scale").at("group_depth_scales").at("global").at("global"),
        q("f85.two_sided_best_depth", "0.5"), "F85 depth");
    check_equal(values("lambda_RV").at("lambda_RV"), q("lambda_RV.v32", "0.1"), "RV P10");
    check_equal(values("p03_depletion_scale").at("theta_D_p03"), q("p03.depletion", "0.5"), "P03 median");
    for (const std::string lane : {"px", "act"})
        check_equal(structural.at("response_variant_quantiles").at(lane),
            expected.at("lambda42_" + lane).at("quantiles"), "F42 " + lane);
}

void compare_stages(const Json& document, const Json& expected) {
    std::size_t edges = 0;
    for (std::size_t i = 0; i < expected.size(); ++i) {
        const auto& reference = expected.at(i);
        const auto name = reference.at("stage").get<std::string>();
        const auto& stage = document.at("stages").at(i);
        check_equal(stage.at("stage"), name, "F40 stage identity");
        check_equal(stage.at("quantiles"), reference.at("quantiles"), "F40 " + name + " quantiles");
        for (const auto& [date, stocks] : reference.at("stocks").items()) {
            const auto& daily = document.at("daily_audit").at(name).at(date);
            check_equal(daily.at("stock_days"), stocks.size(), date + " " + name + " stock days");
            Json totals = Json::object();
            for (const auto& actual : daily.at("stocks")) {
                const auto code = actual.at("code").get<std::string>();
                for (const auto& [key, count] : stocks.at(code).items()) {
                    check_equal(actual.at(key), count, date + "/" + code + " " + name + " " + key);
                    totals[key] = totals.value(key, std::int64_t{0}) + count.get<std::int64_t>();
                }
                if (name != "match_1") continue;
                const auto& left = actual.at("selected");
                const auto& right = reference.at("selected").at(date).at(code);
                check_equal(left.size(), right.size(), date + "/" + code + " F40 selected count");
                for (std::size_t row = 0; row < left.size(); ++row) {
                    for (std::size_t field = 0; field < 4; ++field)
                        check_equal(left.at(row).at(field), right.at(row).at(field),
                            date + "/" + code + " F40 selected identity at row " + std::to_string(row));
                    const auto w = left.at(row).at(4).get<double>(), expected_w = right.at(row).at(4).get<double>();
                    if (std::bit_cast<std::uint64_t>(w) != std::bit_cast<std::uint64_t>(expected_w))
                        throw std::runtime_error(date + "/" + code + " F40 selected weight at row " + std::to_string(row));
                    ++edges;
                }
            }
            check_equal(daily.at("counts"), totals, date + " " + name + " daily counts");
        }
    }
    if (edges == 0) throw std::runtime_error("oracle does not exercise F40 assignment");
    std::cout << edges << " selected identities and binary64 weights match\n";
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 3) throw std::invalid_argument("reference test expects oracle JSON and output directory");
        const auto expected = read_json(argv[1]);
        const std::filesystem::path root(argv[2]);
        for (const auto& [name, digest] : expected.at("fixture_sha256").items())
            check_equal(sirui::publication::hash_file(root.parent_path() / name).sha256, digest, name + " fixture SHA-256");
        auto store = sirui::publication::file_store(root);
        const auto receipt = sse_calibration::verify_output(*store);
        if (receipt.at("known_stock_count") != 3 || receipt.at("date_count") != 2)
            throw std::runtime_error("offline stock or date inventory differs");
        const auto kernel = read_json(root / "kernel.json");
        for (const auto key : {"scales", "date_medians", "daily_distance_counts"})
            check_equal(kernel.at(key), expected.at(key), std::string("six-kernel ") + key);
        compare_structure(read_json(root / "structural.json"), expected.at("structural_supports"));
        compare_stages(read_json(root / "f40_stages.json"), expected.at("stages"));
        std::cout << receipt.dump() << '\n';
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
