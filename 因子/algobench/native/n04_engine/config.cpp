#include "config.hpp"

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
    const auto result = object.value(key, fallback);
    require(std::isfinite(result) && result >= low && result <= high,
            "Out-of-range setting: " + std::string(key));
    return result;
}

ExecutionConfig execution(const Json& object, ExecutionConfig result) {
    fields(object, {"latency_ns", "window_ns", "slice_ns", "buy_lot", "queue_level", "participation",
                    "limit_slippage_bp"});
    result.latency_ns = integer(object, "latency_ns", result.latency_ns, 0, day_ns - 1);
    result.window_ns = integer(object, "window_ns", result.window_ns, 1, day_ns);
    result.slice_ns = integer(object, "slice_ns", result.slice_ns, 1, day_ns);
    result.buy_lot = integer(object, "buy_lot", result.buy_lot, 1, 100000);
    result.queue_level = static_cast<std::size_t>(integer(object, "queue_level",
        static_cast<Row>(result.queue_level), 1, 10));
    result.participation = number(object, "participation", result.participation, 0., 1.);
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
        fields(raw, {"id", "capital", "stock_pct", "base_decision_ns", "scenarios", "execution"});
        AccountConfig account;
        account.id = raw.at("id").get<std::string>();
        require(!account.id.empty() && ids.insert(account.id).second, "Empty or duplicate account ID");
        account.capital = number(raw, "capital", account.capital, 0., std::numeric_limits<double>::max());
        require(positive(account.capital), "Account capital must be positive");
        account.stock_pct = number(raw, "stock_pct", account.stock_pct, 0., 100.);
        account.base_decision_ns = integer(raw, "base_decision_ns", account.base_decision_ns, 0, day_ns - 1);
        account.execution = execution(raw.value("execution", Json::object()), defaults);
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
