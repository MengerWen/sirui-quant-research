#pragma once

#include "execution.hpp"

#include <optional>

namespace n04::v2 {
enum class Scenario { pessimistic_sweep, neutral_vwap, optimistic_queue };
Text name(Scenario scenario);

enum class Allocator { equal_weight, score_weight, residual_return_parity };
enum class ScoreWeight { rank, softmax, power };
enum class CashPool { single_shot, round_quota, dynamic_pool };
enum class ExitMode { explicit_signal, same_stock_t0, cross_stock_replace, natural_multiday, active_reverse_exit };
enum class BaseMode { index, index_liquidity, market_liquidity };

struct CalibrationConfig {
    std::size_t buckets = 10;
    std::size_t min_samples = 1;
    double half_life_days = 0.;
    bool isotonic = true;
};

struct AllocationConfig {
    Allocator mode = Allocator::equal_weight;
    ScoreWeight weighting = ScoreWeight::rank;
    double exponent = 1., temperature = 1.;
    double max_name_yuan = std::numeric_limits<double>::infinity(), max_adv_fraction = 1.;
    double min_net_bp = 0.;
    double historical_capacity_fraction = 1., historical_marginal_bp = 10.;
    Row search_nodes = 200000;
    std::optional<double> level_depth_fraction, alpha_limit_fraction;
};

struct FuturesConfig {
    double ratio = 0., fee_bp = 0.;
};

struct RiskConfig {
    std::optional<double> industry_deviation;
    std::vector<double> barra_deviation;
    bool regime = false;
    double size_bucket_width = .5;
    std::size_t drawdown_lookback = 0;
    std::vector<std::pair<double, double>> drawdown_tiers;
};

struct ExecutionConfig {
    Row latency_ns = second;
    Row window_ns = 60 * second;
    Row slice_ns = 3 * second;
    Row buy_lot = 100;
    std::size_t queue_level = 1;
    double participation = .10;
    std::optional<double> limit_slippage_bp;
    double level_depth_fraction = 1.0;
};

struct AccountConfig {
    std::string id;
    double capital = 100'000'000.;
    double stock_pct = 0.;
    Row base_decision_ns = (9 * 60 + 30) * 60 * second;
    ExecutionConfig execution;
    std::vector<Scenario> scenarios;
    BaseMode base_mode = BaseMode::index;
    std::string index_weight_column = "weight";
    double liquidity_fraction = .2;
    AllocationConfig allocation;
    CalibrationConfig calibration;
    CashPool cash_pool = CashPool::dynamic_pool;
    bool threshold_pool = false, weak_to_strong = false;
    std::vector<double> round_quotas;
    ExitMode exit = ExitMode::explicit_signal;
    Row holding_days = 1, exit_decision_ns = (11 * 60) * 60 * second;
    double exit_score_min = 0.;
    FuturesConfig futures;
    RiskConfig risk;
    double commission_rate = buy_fee, duty_rate = stamp_duty;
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
    std::vector<std::string> trading_calendar{};
};

StrategyConfig parse_config(const Json& json);
InputFiles parse_manifest(const Json& json, const fs::path& root);
}  // namespace n04::v2
