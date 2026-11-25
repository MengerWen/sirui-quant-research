#include "opening_scored_orders.hpp"
#include "sse_page_envelope.hpp"

#include <json.hpp>

#include <chrono>
#include <cmath>
#include <cstdio>

namespace sse340 {
namespace {

using Json = nlohmann::json;

// Unestimated coefficients are the contract-v2 ScoreParameters defaults
// in the signed preregistration. Calibrated coefficients come from the runtime.
constexpr double unit_coefficient = 1.0;
constexpr Integer raw_units_per_tick = 100;

double positive(const Json& values, const char* key) {
    const auto& value = values.at(key);
    if (!value.is_number()) throw std::invalid_argument(std::string("non-numeric frozen coefficient: ") + key);
    const auto number = value.get<double>();
    if (!std::isfinite(number) || number <= 0)
        throw std::invalid_argument(std::string("invalid frozen coefficient: ") + key);
    return number;
}

double depth_scale(const Json& group, std::string_view code, std::string_view date) {
    const auto& values = group.at("values");
    const Json* metadata = nullptr;
    const auto& history = values.at("stock_metadata_history");
    if (const auto records = history.find(code); records != history.end()) {
        for (const auto& entry : *records) {
            if (entry.at("date").get<std::string_view>() > date) break;
            metadata = &entry;
        }
    } else {
        const auto& lookup = values.at("stock_metadata");
        if (const auto record = lookup.find(code); record != lookup.end()) metadata = &*record;
    }
    if (!metadata || metadata->at("exchange") != "XSHG")
        throw std::invalid_argument("frozen XSHG structural metadata missing for " + std::string(code)
            + " on " + std::string(date));
    const auto market = metadata->at("exchange").get<std::string>();
    const auto board = market + "|" + metadata->at("board").get<std::string>();
    const auto liquidity = metadata->at("liquidity").get<std::string>();
    const auto full = board + "|" + liquidity;
    const auto& direct = values.at("theta_D_f85_by_exchange_board_liquidity");
    if (const auto match = direct.find(full); match != direct.end()) return positive(*match, "theta_D_f85");

    const auto& quality = group.at("sample_quality").at("groups");
    const auto& scales = values.at("group_depth_scales");
    const auto minimum = values.at("minimum_group_stock_days").get<Integer>();
    const std::array levels{std::pair{"exchange_board_liquidity", full}, std::pair{"exchange_board", board},
        std::pair{"exchange", market}, std::pair{"global", std::string("global")}};
    for (const auto& [level, key] : levels) {
        if (key == full && (liquidity.empty() || liquidity == "global" || liquidity == "unknown")) continue;
        const auto& counts = quality.at(level);
        const auto found = counts.find(key);
        if (found != counts.end() && found->at("eligible_stock_days").get<Integer>() >= (key == "global" ? 1 : minimum))
            return positive(scales.at(level), key.c_str());
    }
    throw std::invalid_argument("no frozen depth fallback for " + std::string(code));
}

OpeningScoreParameters common_parameters(const Json& runtime) {
    const auto& scales = runtime.at("parameters");
    const auto& kernel = runtime.at("kernel_calibration");
    const auto& policy = kernel.at("candidate_policy");
    const auto& structural = runtime.at("structural_calibration");
    const auto& groups = structural.at("parameter_groups");
    for (const auto& group : groups)
        if (group.at("calibrated_exchanges") != Json::array({"XSHG"}))
            throw std::invalid_argument("frozen structural group lacks XSHG coverage");
    const auto values = [&](const char* name) -> const Json& { return groups.at(name).at("values"); };
    const auto& execution = structural.at("execution_contract");
    const double wall = positive(scales, "theta_wall_seconds"), events = positive(scales, "theta_events");
    const double quantity = positive(scales, "theta_qty"), price = positive(scales, "theta_price_ticks");
    const double marketability = positive(scales, "theta_marketability_ticks"), bbo = positive(scales, "theta_bbo_ticks");
    const double exponent = positive(kernel.at("estimator"), "p");
    const auto horizon = policy.at("pair_candidate_window_nanoseconds").get<Integer>();
    if (policy.at("sequence") != "seq_both" || !policy.at("pair_candidate_window_events").is_null()
        || exponent != execution.at("kernel_exponent").get<double>() || horizon != opening_pair_window_ns)
        throw std::invalid_argument("frozen opening pair policy differs");

    OpeningPairOptions pair{wall, events, quantity, price, marketability};
    pair.power = exponent;
    pair.quantity_gate = positive(execution, "candidate_quantity_fraction");
    pair.candidate_window_ns = horizon;
    // The 3.11 s candidate gate is independent of right-censoring for the
    // registered scale_mid scorers. Aggressive clusters have their own gate.
    constexpr double kernel_floor = 0.01;
    const auto observation = static_cast<Integer>(wall * std::pow(-std::log(kernel_floor), 1.0 / exponent) * second);
    pair.horizon_ns = observation;
    const auto& gates = values("f40_matching_gates");
    const auto& priority = values("f16_priority_scales");
    if (priority.at("q0") != 0.0)
        throw std::invalid_argument("frozen priority coefficients differ from shared repost contract");
    const auto quote_penalty = positive(values("lambda42"), "lambda42");
    if (runtime.at("structural_calibration").at("response_variant_quantiles").at("px").at("0.05") != quote_penalty)
        throw std::invalid_argument("frozen public price response penalty differs");
    const OpeningBboOptions quote{pair, price, unit_coefficient, quote_penalty};

    OpeningScoreParameters out{};
    const auto price_priority = priority.contains("c_priceprio") ? positive(priority, "c_priceprio") : price;
    out.repost = {pair, unit_coefficient, price_priority, positive(priority, "c_queue")};
    out.response = {wall, events, marketability, price, unit_coefficient, unit_coefficient, exponent, 0.0, observation, horizon};
    out.chain = {unit_coefficient, unit_coefficient, positive(values("f31_bottleneck_threshold"), "tau_hc"),
        price, unit_coefficient, bbo, unit_coefficient, observation};
    out.cancellation = {wall, events, bbo, marketability, raw_units_per_tick};
    out.aggressive = {wall, events, quantity, unit_coefficient, unit_coefficient, unit_coefficient};
    out.f40 = {static_cast<Integer>(std::llround(positive(gates, "search_wall_seconds") * second)),
        gates.at("search_event_gate").get<Integer>(), positive(gates, "price_upper_ticks"),
        wall, events, price, quantity, positive(values("lambda40"), "lambda40"), raw_units_per_tick, true};
    out.f40_episode_seconds = positive(gates, "episode_wall_seconds");
    out.f40_episode_events = gates.at("episode_event_gate").get<Integer>();
    out.f40_length = positive(gates, "theta40_L");
    out.f40_horizon_ns = observation;
    out.bbo = {quote, quote};
    out.templates = {wall, events, quantity, price, marketability, observation};
    const auto global_depth = positive(values("f85_depth_scale").at("group_depth_scales").at("global"), "global");
    out.context = {raw_units_per_tick, global_depth, marketability, bbo, wall, events, exponent,
        unit_coefficient, unit_coefficient};
    out.lambda_rv = positive(values("lambda_RV"), "lambda_RV");
    out.depletion_scale = positive(values("p03_depletion_scale"), "theta_D_p03");
    return out;
}

}  // namespace

struct OpeningRuntime::Data {
    std::string digest;
    OpeningScoreParameters parameters;
    Json depth_group;
};

OpeningRuntime::OpeningRuntime(const char* path, std::string_view authorized_sha256) {
    std::string bytes;
    auto digest = read_frozen_runtime(path, &bytes, authorized_sha256);
    const auto runtime = Json::parse(bytes);
    auto parameters = common_parameters(runtime);
    data_ = std::make_shared<Data>(Data{std::move(digest), std::move(parameters),
        runtime.at("structural_calibration").at("parameter_groups").at("f85_depth_scale")});
}

std::string_view OpeningRuntime::sha256() const { return data_->digest; }

OpeningScoreParameters OpeningRuntime::resolve(std::string_view code, std::string_view date) const {
    auto parameters = data_->parameters;
    parameters.context.best_depth_scale = depth_scale(data_->depth_group, code, date);
    return parameters;
}

std::string opening_date(Integer midnight) {
    using namespace std::chrono;
    const year_month_day date{sys_days{days{midnight / day_ns}}};
    if (midnight % day_ns || !date.ok() || int(date.year()) < 1 || int(date.year()) > 9999)
        throw std::invalid_argument("invalid opening exchange date");
    std::array<char, 11> buffer{};
    std::snprintf(buffer.data(), buffer.size(), "%04d-%02u-%02u", int(date.year()),
        unsigned(date.month()), unsigned(date.day()));
    return buffer.data();
}

}  // namespace sse340
