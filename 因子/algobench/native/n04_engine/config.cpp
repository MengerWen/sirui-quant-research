#include "config.hpp"
#include "market.hpp"

#include <set>

namespace n04::v2 {
namespace {
constexpr std::array scenarios{Scenario::pessimistic_sweep, Scenario::neutral_vwap, Scenario::optimistic_queue};

void fields(const Json& object, std::initializer_list<Text> supported) {
    require(object.is_object(), "Expected JSON object");
    for (const auto& [key, value] : object.items()) {
        (void)value;
        require(std::find(supported.begin(), supported.end(), key) != supported.end(),
                "Unsupported configuration field: " + key);
    }
}

Row integer(const Json& object, const char* key, Row fallback, Row low, Row high) {
    if (!object.contains(key)) return fallback;
    const auto& value = object.at(key);
    require(value.is_number_integer() && (!value.is_number_unsigned() || value.get<std::uint64_t>() <=
                static_cast<std::uint64_t>(high)), "Invalid integer setting: " + std::string(key));
    const auto result = value.get<Row>();
    require(result >= low && result <= high, "Out-of-range setting: " + std::string(key));
    return result;
}

double number(const Json& object, const char* key, double fallback, double low, double high) {
    if (!object.contains(key)) return fallback;
    const auto result = object.value(key, fallback);
    require(std::isfinite(result) && result >= low && result <= high,
            "Out-of-range setting: " + std::string(key));
    return result;
}

double fraction(const Json& object, const char* key) {
    require(object.at(key).is_number(), "Expected numeric setting: " + std::string(key));
    const auto result = number(object, key, 1., 0., 1.);
    require(result > 0., "Out-of-range setting: " + std::string(key));
    return result;
}

std::optional<double> optional_fraction(const Json& object, const char* key) {
    if (!object.contains(key) || object.at(key).is_null()) return std::nullopt;
    return fraction(object, key);
}

template<class E>
E choice(const Json& object, const char* key, E fallback, std::initializer_list<std::pair<Text, E>> options) {
    if (!object.contains(key)) return fallback;
    const auto& value = object.at(key).get_ref<const std::string&>();
    for (const auto& [label, mode] : options) if (value == label) return mode;
    throw std::invalid_argument("Unknown setting: " + std::string(key));
}

void axes(const Json& raw, AccountConfig& a) {
    constexpr double limit = 1e15;
    a.base_mode = choice(raw, "base_mode", a.base_mode, {{"index", BaseMode::index},
        {"index_liquidity", BaseMode::index_liquidity}, {"market_liquidity", BaseMode::market_liquidity}});
    a.index_weight_column = raw.value("index_weight_column", a.index_weight_column);
    require(a.index_weight_column == "weight" || (a.index_weight_column.starts_with("weight_") &&
        a.index_weight_column.size() > 7), "Index weight column must be weight or weight_<id>");
    a.liquidity_fraction = number(raw, "liquidity_fraction", a.liquidity_fraction, 1e-9, 1.);
    const auto alloc = raw.value("allocation", Json::object());
    fields(alloc, {"mode", "weighting", "exponent", "temperature", "max_name_yuan", "max_adv_fraction",
        "min_net_bp", "historical_capacity_fraction", "historical_marginal_bp", "search_nodes",
        "level_depth_fraction", "alpha_limit_fraction"});
    auto& x = a.allocation;
    x.mode = choice(alloc, "mode", x.mode, {{"equal_weight", Allocator::equal_weight},
        {"score_weight", Allocator::score_weight}, {"residual_return_parity", Allocator::residual_return_parity}});
    x.weighting = choice(alloc, "weighting", x.weighting, {{"rank", ScoreWeight::rank},
        {"softmax", ScoreWeight::softmax}, {"power", ScoreWeight::power}});
    x.exponent = number(alloc, "exponent", x.exponent, 1e-9, 100.);
    x.temperature = number(alloc, "temperature", x.temperature, 1e-9, limit);
    x.max_name_yuan = number(alloc, "max_name_yuan", x.max_name_yuan, 0., limit);
    x.max_adv_fraction = number(alloc, "max_adv_fraction", x.max_adv_fraction, 0., 1.);
    x.min_net_bp = number(alloc, "min_net_bp", x.min_net_bp, -limit, limit);
    x.historical_capacity_fraction = number(alloc, "historical_capacity_fraction", x.historical_capacity_fraction, 0., 1.);
    x.historical_marginal_bp = number(alloc, "historical_marginal_bp", x.historical_marginal_bp, 0., limit);
    x.search_nodes = integer(alloc, "search_nodes", x.search_nodes, 1, 100000000);
    x.level_depth_fraction = optional_fraction(alloc, "level_depth_fraction");
    x.alpha_limit_fraction = optional_fraction(alloc, "alpha_limit_fraction");
    const auto cal = raw.value("calibration", Json::object());
    fields(cal, {"buckets", "min_samples", "half_life_days", "isotonic"});
    a.calibration.buckets = static_cast<std::size_t>(integer(cal, "buckets", 10, 1, 1000));
    a.calibration.min_samples = static_cast<std::size_t>(integer(cal, "min_samples", 1, 1, 100000000));
    a.calibration.half_life_days = number(cal, "half_life_days", 0., 0., limit);
    a.calibration.isotonic = cal.value("isotonic", true);
    a.cash_pool = choice(raw, "cash_pool", a.cash_pool, {{"single_shot", CashPool::single_shot},
        {"round_quota", CashPool::round_quota}, {"dynamic_pool", CashPool::dynamic_pool}});
    a.threshold_pool = raw.contains("cash_pool") && a.cash_pool == CashPool::dynamic_pool;
    a.weak_to_strong = raw.value("weak_to_strong", false);
    require(!a.weak_to_strong || a.cash_pool == CashPool::dynamic_pool, "weak_to_strong requires dynamic_pool");
    a.round_quotas = raw.value("round_quotas", std::vector<double>{});
    Sum quota;
    for (double share : a.round_quotas) {
        require(std::isfinite(share) && share >= 0. && share <= 1., "Invalid round quota");
        quota.add(share);
    }
    require(quota.value <= 1. && (a.cash_pool == CashPool::round_quota) == !a.round_quotas.empty(),
            "round_quota requires fractions totaling at most one");
    a.exit = choice(raw, "exit_mode", a.exit, {{"same_stock_t0", ExitMode::same_stock_t0},
        {"cross_stock_replace", ExitMode::cross_stock_replace}, {"natural_multiday", ExitMode::natural_multiday},
        {"active_reverse_exit", ExitMode::active_reverse_exit}});
    a.holding_days = integer(raw, "holding_days", a.holding_days, 1, 10000);
    a.exit_decision_ns = integer(raw, "exit_decision_ns", a.exit_decision_ns, 0, day_ns - 1);
    a.exit_score_min = number(raw, "exit_score_min", a.exit_score_min, -limit, limit);
    const auto futures = raw.value("futures", Json::object());
    fields(futures, {"hedge_ratio", "fee_bp"});
    a.futures = {number(futures, "hedge_ratio", 0., 0., 1.), number(futures, "fee_bp", 0., 0., 10000.)};
    const auto risk = raw.value("risk", Json::object());
    fields(risk, {"industry_deviation", "barra_deviation", "regime", "size_bucket_width", "drawdown_lookback",
                  "drawdown_tiers"});
    if (risk.contains("industry_deviation"))
        a.risk.industry_deviation = number(risk, "industry_deviation", 0., 0., 1.);
    a.risk.barra_deviation = risk.value("barra_deviation", std::vector<double>{});
    for (double cap : a.risk.barra_deviation)
        require(std::isfinite(cap) && cap >= 0., "Invalid Barra exposure limit");
    a.risk.regime = risk.value("regime", false);
    a.risk.size_bucket_width = number(risk, "size_bucket_width", .5, 1e-9, limit);
    a.risk.drawdown_lookback = static_cast<std::size_t>(integer(risk, "drawdown_lookback", 0, 0, 100000));
    for (const auto& tier : risk.value("drawdown_tiers", Json::array())) {
        require(tier.is_array() && tier.size() == 2, "Expected [drawdown, budget_scale]");
        const auto trigger = tier.at(0).get<double>(), scale = tier.at(1).get<double>();
        require(trigger > 0. && trigger <= 1. && scale >= 0. && scale <= 1. &&
            (a.risk.drawdown_tiers.empty() || (trigger > a.risk.drawdown_tiers.back().first &&
             scale <= a.risk.drawdown_tiers.back().second)), "Invalid drawdown tier ordering");
        a.risk.drawdown_tiers.emplace_back(trigger, scale);
    }
    a.commission_rate = number(raw, "commission_bp", buy_fee * 10000., 0., 1000.) / 10000.;
    a.duty_rate = number(raw, "stamp_duty_bp", stamp_duty * 10000., 0., 1000.) / 10000.;
    if (!raw.contains("commission_bp")) a.commission_rate = buy_fee;
    if (!raw.contains("stamp_duty_bp")) a.duty_rate = stamp_duty;
    if (x.mode == Allocator::residual_return_parity)
        require(a.execution.buy_lot == 100, "residual_return_parity requires 100-share buy lots");
}

ExecutionConfig execution(const Json& object, ExecutionConfig result) {
    fields(object, {"latency_ns", "window_ns", "slice_ns", "buy_lot", "queue_level", "participation",
                    "limit_slippage_bp", "level_depth_fraction"});
    result.latency_ns = integer(object, "latency_ns", result.latency_ns, 0, day_ns - 1);
    result.window_ns = integer(object, "window_ns", result.window_ns, 1, day_ns);
    result.slice_ns = integer(object, "slice_ns", result.slice_ns, 1, day_ns);
    result.buy_lot = integer(object, "buy_lot", result.buy_lot, 1, 100000);
    result.queue_level = static_cast<std::size_t>(integer(object, "queue_level",
        static_cast<Row>(result.queue_level), 1, 10));
    result.participation = number(object, "participation", result.participation, 0., 1.);
    if (object.contains("level_depth_fraction"))
        result.level_depth_fraction = fraction(object, "level_depth_fraction");
    require(result.latency_ns < result.window_ns && result.participation > 0., "Invalid execution window or participation");
    if (object.contains("limit_slippage_bp")) {
        result.limit_slippage_bp.reset();
        if (!object.at("limit_slippage_bp").is_null())
            result.limit_slippage_bp = number(object, "limit_slippage_bp", 0., 0., 9999.);
    }
    return result;
}

SignedFile signed_file(const Json& record, const fs::path& root, const std::string& fallback = {}) {
    const auto utf8 = record.value("path", fallback);
    const fs::path relative(std::u8string(utf8.begin(), utf8.end()));
    require(!relative.empty() && !relative.has_root_path() && relative.has_filename(), "Expected relative artifact path");
    for (const auto& component : relative) require(component != "..", "Artifact path escapes manifest directory");
    const auto hash = record.at("sha256").get<std::string>();
    require(hash.size() == 64 && hash.find_first_not_of("0123456789abcdef") == std::string::npos,
            "Invalid artifact SHA-256");
    const auto& bytes = record.at("bytes");
    require(bytes.is_number_unsigned() || (bytes.is_number_integer() && bytes.get<Row>() > 0),
            "Invalid artifact length");
    const auto size = bytes.get<std::uintmax_t>();
    require(size > 0 && size <= static_cast<std::uintmax_t>(std::numeric_limits<Row>::max()), "Invalid artifact length");
    return {root / relative.lexically_normal(), hash, size};
}
}  // namespace

Text name(Scenario scenario) {
    switch (scenario) {
        case Scenario::pessimistic_sweep: return "pessimistic_sweep";
        case Scenario::neutral_vwap: return "neutral_vwap";
        case Scenario::optimistic_queue: return "optimistic_queue";
    }
    throw std::invalid_argument("Unknown matching scenario");
}

StrategyConfig parse_config(const Json& json) {
    fields(json, {"schema", "accounts", "execution", "workers", "emit_events"});
    require(json.value("schema", std::string("n04-six-axis-config-v2")) == "n04-six-axis-config-v2",
            "Unknown strategy configuration schema");
    StrategyConfig result;
    result.workers = static_cast<std::size_t>(integer(json, "workers", 3, 1, 16));
    const auto emit = json.value("emit_events", std::string("full"));
    require(emit == "full" || emit == "summary_only", "Unknown event output mode");
    result.emit_events = emit == "full";
    const auto defaults = execution(json.value("execution", Json::object()), {});
    const auto& accounts = json.at("accounts");
    require(accounts.is_array() && !accounts.empty(), "No account configuration");
    std::set<std::string> ids;
    for (const auto& raw : accounts) {
        fields(raw, {"id", "capital", "stock_pct", "base_decision_ns", "scenarios", "execution",
            "base_mode", "index_weight_column", "liquidity_fraction", "allocation", "calibration", "cash_pool", "weak_to_strong",
            "round_quotas", "exit_mode", "holding_days", "exit_decision_ns", "exit_score_min", "futures",
            "risk", "commission_bp", "stamp_duty_bp"});
        AccountConfig account;
        account.id = raw.at("id").get<std::string>();
        require(!account.id.empty() && ids.insert(account.id).second, "Empty or duplicate account ID");
        account.capital = number(raw, "capital", account.capital, 0., std::numeric_limits<double>::max());
        require(positive(account.capital), "Account capital must be positive");
        account.stock_pct = number(raw, "stock_pct", account.stock_pct, 0., 100.);
        account.base_decision_ns = integer(raw, "base_decision_ns", account.base_decision_ns, 0, day_ns - 1);
        account.execution = execution(raw.value("execution", Json::object()), defaults);
        axes(raw, account);
        if (!raw.contains("scenarios")) account.scenarios.assign(scenarios.begin(), scenarios.end());
        else {
            const auto& list = raw.at("scenarios");
            require(list.is_array() && !list.empty(), "Expected an array of matching scenarios");
            for (const auto& entry : list) {
                const auto it = std::find_if(scenarios.begin(), scenarios.end(), [&](Scenario candidate) {
                    return entry.is_string() && entry.get_ref<const std::string&>() == name(candidate);
                });
                require(it != scenarios.end(), "Unknown matching scenario in account");
                require(std::find(account.scenarios.begin(), account.scenarios.end(), *it) == account.scenarios.end(),
                        "Duplicate matching scenario in account");
                account.scenarios.push_back(*it);
            }
        }
        result.accounts.push_back(std::move(account));
    }
    return result;
}

InputFiles parse_manifest(const Json& json, const fs::path& root) {
    require(json.at("schema") == "n04-six-axis-input-v2", "Unknown six-axis input schema");
    const auto& artifacts = json.at("artifacts");
    InputFiles result{signed_file(artifacts.at("days"), root, "days.parquet"),
                      signed_file(artifacts.at("signals"), root, "signals.parquet"), {}, {}, {}};
    result.trading_calendar = json.value("trading_calendar", std::vector<std::string>{});
    Text previous;
    for (const auto& date : result.trading_calendar) {
        check_date(date);
        require(previous < date, "Trading calendar must be sorted and unique");
        previous = date;
    }
    const auto& shards = json.at("market_shards");
    require(shards.is_array() && !shards.empty(), "No market shards");
    std::set<fs::path> paths{result.days.path, result.signals.path};
    require(paths.size() == 2, "Duplicate input artifact path");
    for (const auto& shard : shards) {
        auto file = signed_file(shard, root);
        require(paths.insert(file.path).second, "Duplicate input artifact path");
        result.market_shards.push_back(std::move(file));
    }
    for (const auto& [key, slot] : {std::pair{"regime", &result.regime}, std::pair{"futures", &result.futures}}) {
        if (!artifacts.contains(key)) continue;
        *slot = signed_file(artifacts.at(key), root, std::string(key) + ".parquet");
        require(paths.insert((*slot)->path).second, "Duplicate input artifact path");
    }
    return result;
}
}  // namespace n04::v2
