#pragma once

#include "execution.hpp"

#include <optional>

namespace n04::v2 {
enum class Scenario { pessimistic_sweep, neutral_vwap, optimistic_queue };
Text name(Scenario scenario);

struct ExecutionConfig {
    Row latency_ns = second;
    Row window_ns = 60 * second;
    Row slice_ns = 3 * second;
    Row buy_lot = 100;
    std::size_t queue_level = 1;
    double participation = .10;
    std::optional<double> limit_slippage_bp;
};

struct AccountConfig {
    std::string id;
    double capital = 100'000'000.;
    double stock_pct = 0.;
    Row base_decision_ns = (9 * 60 + 30) * 60 * second;
    ExecutionConfig execution;
    std::vector<Scenario> scenarios;
};

struct StrategyConfig {
    std::size_t workers = 3;
    bool emit_events = true;
    std::vector<AccountConfig> accounts;
};

struct InputFiles {
    SignedFile days, signals;
    std::vector<SignedFile> market_shards;
    std::optional<SignedFile> regime, futures;
};

StrategyConfig parse_config(const Json& json);
InputFiles parse_manifest(const Json& json, const fs::path& root);
}  // namespace n04::v2
