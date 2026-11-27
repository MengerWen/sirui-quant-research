#include "driver.hpp"
#include "contract.hpp"
#include "build_data.hpp"
#include "input_recovery.hpp"
#include "priority_pool.hpp"

#include <algorithm>
#include <atomic>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <limits>
#include <mutex>
#include <numeric>
#include <set>
#include <sstream>
#ifdef __linux__
#include <csignal>
#endif

namespace b2 {
fs::path resolve(const fs::path& root, const Json& object, const char* key) {
    const auto value = object.at(key).get<std::string>();
    require(!value.empty(), "empty path in driver configuration");
    const auto path = utf8_path(value);
    return fs::weakly_canonical(root / path);
}

std::string digest_of(const Json& value) {
    return pub::hash_bytes(pub::canonical_json(value)).sha256;
}

fs::path signed_file(const fs::path& root, const Json& binding) {
    const auto path = resolve(root, binding, "path");
    require(fs::is_regular_file(path) && fs::file_size(path) <= 64 * mib, "invalid signed file path");
    ds::verify_sha256(pub::hash_file(path).sha256, binding.at("sha256").get<std::string>());
    return path;
}

Json signed_json(const fs::path& root, const Json& binding, std::uint64_t max_bytes) {
    const auto path = resolve(root, binding, "path");
    require(fs::is_regular_file(path), "invalid signed configuration path");
    const auto size = fs::file_size(path);
    require(size <= max_bytes, "signed configuration exceeds its byte limit");
    std::ifstream input(path, std::ios::binary);
    std::string raw(size, '\0');
    require(bool(input.read(raw.data(), raw.size())) && input.peek() == std::char_traits<char>::eof(),
            "signed configuration changed while being read");
    ds::verify_sha256(pub::hash_bytes(raw).sha256, binding.at("sha256").get<std::string>());
    return Json::parse(raw);
}

namespace {
const Columns raw_columns{
    {"order", {"seq", "channel_no", "code", "qty", "price", "data_time", "side", "order_id", "ord_type"}},
    {"trade", {"seq", "channel_no", "code", "qty", "price", "data_time", "side", "bid_id", "ask_id"}},
    {"cancel", {"seq", "channel_no", "code", "qty", "data_time", "side", "order_id"}}
};
const std::array<std::size_t, 4> widths{272, 24, 24, 24};
constexpr std::uint64_t scope_limit = 100 * gib;
constexpr std::uint64_t fast_memory_limit = 85 * gib;
constexpr std::uint64_t fast_default_memory = 75 * gib;
constexpr std::uint64_t heavy_stock_bytes = 8 * gib;
// The ordered reread retains one bounded A1 page and native wire/recovery buffers.
constexpr std::uint64_t ordered_reread_bytes = ds::hard_bytes * 3ULL + 64 * mib;
enum class ScoreMode { audit, fast };

ScoreMode score_mode(std::string_view value) {
    require(value == "audit" || value == "production-fast", "expected audit or production-fast");
    return value == "audit" ? ScoreMode::audit : ScoreMode::fast;
}

std::string environment(const char* name) {
    const auto value = std::getenv(name);
    return value ? value : "";
}

std::uint64_t unsigned_number(std::string_view value) {
    std::uint64_t result{};
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), result);
    require(parsed.ec == std::errc{} && parsed.ptr == value.data() + value.size(), "invalid nonnegative integer");
    return result;
}

template<class T>
T limit(const Json& obj, const std::string& name, T fallback, T minimum, T maximum) {
    if (!obj.contains(name)) return fallback;
    const auto& value = obj.at(name);
    require(value.is_number_integer() && value >= minimum && value <= maximum, "invalid " + name);
    return value.get<T>();
}

bool disjoint(const fs::path& a, const fs::path& b) {
    const auto mismatch = std::mismatch(a.begin(), a.end(), b.begin(), b.end());
    return mismatch.first != a.end() && mismatch.second != b.end();
}

void check_code_map(const Json& mapping, const ds::Codes& codes, const char* label) {
    require(mapping.is_object() && mapping.size() == codes.size(), std::string(label) + " coverage differs");
    for (const auto& code : codes) require(mapping.contains(code), std::string(label) + " missing " + code);
}

struct Config {
    fs::path directory, input_directory, probe, page_core, merger, scratch, artifact_root;
    std::string page_core_sha;
    Json run, input, manifest, option_vectors, reference, identity;
    InputRecovery input_recovery;
    Json resolved_dependencies = Json::array();
    ds::Plan plan;
    ds::Options extraction;
    ds::EnvelopeFormat format;
    Columns columns;
    bool live, fast, unreferenced;
    std::int64_t batch_rows;
    unsigned workers, final_workers;
    std::uint64_t compute_bytes, bytes_per_row;
    bool parallel_iceberg;

    explicit Config(const fs::path& path, std::optional<ScoreMode> requested = {});
    std::uint64_t extraction_bytes() const { return 2 * extraction.page_bytes + extraction.inflight_bytes; }
};

Config::Config(const fs::path& path, std::optional<ScoreMode> requested)
    : directory(fs::absolute(path).parent_path()), run(read_json(path)),
      fast(requested.value_or(score_mode(run.value("driver_mode", std::string("audit")))) == ScoreMode::fast),
      unreferenced(fast && run.contains("reference") && run.at("reference").is_null()) {
    require(run.at("schema_version") == "szse344-driver-day-v1", "unrecognized day configuration");
    const auto mode = run.at("mode").get<std::string>();
    require(mode == "doris" || mode == "replay", "expected doris or replay inputs");
    live = mode == "doris";
    input_directory = resolve(directory, run.at("input"), "path").parent_path();
    input = signed_json(directory, run.at("input"));
    plan = ds::Plan::from_json(input.at("plan"));
    require(plan.date == run.at("date").get<std::string>() && !plan.codes.empty(), "day and input plan differ");
    require(plan.tables.size() == raw_columns.size(), "the opening plan requires exactly three tables");
    for (const auto& table : plan.tables)
        require(raw_columns.at(table.name) == table.columns, "frozen raw column order differs for " + table.name);
    for (const auto& code : plan.codes)
        require(code.size() == 6 && (code.starts_with("0") || code.starts_with("3")), "non-Shenzhen A-share stock");
    format = ds::EnvelopeFormat::szpages3;
    const auto encoding = input.value("format", std::string("SZPAGES3"));
    if (encoding == "SZPAGES1") format = ds::EnvelopeFormat::szpages1;
    else if (encoding == "SZPAGES2") format = ds::EnvelopeFormat::szpages2;
    else require(encoding == "SZPAGES3", "unsupported Shenzhen stock envelope");
    batch_rows = limit<std::int64_t>(input, "batch_rows", 65536, 1, 65536);
    extraction.query_workers = limit<unsigned>(input, "query_workers", extraction.query_workers, 1, ds::max_query_workers);
    extraction.page_bytes = limit<std::uint64_t>(input, "page_bytes", 768 * mib, mib, 4 * gib);
    extraction.pandas_infer_string = input.value("pandas_infer_string", false);
    const auto& resources = run.at("resources");
    const auto extraction_ceiling = std::min(extraction.query_workers, 13U);
    const auto default_workers = fast ? 12U :
        std::min(12U, 15 - extraction_ceiling - unsigned(extraction_ceiling > 1));
    workers = limit<unsigned>(resources, "workers", default_workers, 1, fast ? 16U : 14U);
    // 审计模式的外部计算进程不参与工位借还，按其固定工位缩减取数并发。
    if (!fast) extraction.query_workers = std::min(extraction.query_workers, std::max(1U, 14 - workers));
    extraction.inflight_bytes = 3ULL * extraction.query_workers * extraction.max_bytes;
    final_workers = limit<unsigned>(resources, "final_workers", 16, workers, 16);
    compute_bytes = limit<std::uint64_t>(resources, "compute_bytes", 80 * gib, 16 * mib,
                                        fast ? fast_memory_limit : 90 * gib);
    bytes_per_row = limit<std::uint64_t>(resources, "bytes_per_input_row", default_stock_bytes_per_row, 1024, 1000000);
    parallel_iceberg = resources.value("parallel_iceberg", fast);
    require(compute_bytes + 2 * gib + extraction_bytes() <= 95 * gib,
            "combined extraction and probe reservations exceed scope");

    const auto option_document = signed_json(directory, run.at("stock_options"));
    require(option_document.at("schema_version") == "szse344-probe-options-v1" &&
            option_document.at("date") == plan.date, "stock options date or schema differs");
    const auto runtime_sha = option_document.at("runtime_sha256").get<std::string>();
    ds::verify_sha256(runtime_sha, runtime_sha);
    const auto runtime_content = option_document.value("runtime_content_sha256", runtime_sha);
    ds::verify_sha256(runtime_content, runtime_content);
    const auto parameter_binding = option_document.value("replay_parameter_binding",
        Json{{"schema_version", "szse344-offline-replay-v1"}});
    option_vectors = option_document.at("stocks");
    check_code_map(option_vectors, plan.codes, "stock options");
    for (const auto& code : plan.codes) {
        const auto args = option_vectors.at(code).get<std::vector<std::string>>();
        require(args.size() == 47, "expected 47 frozen opening arguments for " + code);
        std::size_t bytes = 0;
        for (const auto& arg : args) {
            bytes += arg.size() + 1;
            require(!arg.empty() && arg.find_first_not_of("0123456789abcdef+-.") == arg.npos,
                    "invalid frozen opening argument for " + code);
        }
        require(bytes + 24 <= 16384 &&
                unsigned_number(args[26]) > 0 && unsigned_number(args[26]) <= response_graph_limit &&
                unsigned_number(args[34]) > 0 && unsigned_number(args[34]) <= f40_graph_limit,
                "invalid probe argument size or workspace for " + code);
    }

    manifest = signed_json(directory, run.at("feature_manifest"));
    require(run.at("feature_manifest").at("sha256") == B2_FEATURE_SCOPE_SHA &&
            manifest.at("schema_version") == "open5m-corrected-344-scope-v3", "expected the registered corrected344 v3 scope");
    std::vector<std::string> model;
    for (const auto& feature : manifest.at("features")) {
        require(feature.at("index") == model.size(), "feature manifest index differs");
        model.push_back(feature.at("model_column").get<std::string>());
        columns[feature.at("source").get<std::string>()].push_back(feature.at("original_column").get<std::string>());
    }
    require(columns.size() == 4 && model.size() == 344, "expected four sources and 344 model columns");
    for (std::size_t i = 0; i < widths.size(); ++i)
        require(columns.at(std::string(pub::four_sources[i])).size() == widths[i], "source width differs from 344 scope");
    if (run.contains("reference") && !unreferenced) {
        reference = signed_json(directory, run.at("reference"));
        require(reference.at("schema_version") == "szse344-driver-reference-v1" && reference.at("date") == plan.date,
                "scientific reference identity differs");
        check_code_map(reference.at("stock_result_sha256"), plan.codes, "scientific results");
        for (const auto& code : plan.codes) {
            const auto sha = reference.at("stock_result_sha256").at(code).get<std::string>();
            ds::verify_sha256(sha, sha);
        }
        if (fast && reference.contains("fast_panel_row_sha256")) {
            const auto& hashes = reference.at("fast_panel_row_sha256");
            check_code_map(hashes, plan.codes, "fast reference rows");
            for (const auto& code : plan.codes) {
                const auto sha = hashes.at(code).get<std::string>();
                ds::verify_sha256(sha, sha);
            }
        }
    }

    auto expected = input.value("expected_input_sha256", Json::object());
    if (expected.is_null() || expected == "") expected = Json::object();
    auto table_identities = input.value("expected_input_tables", Json::object());
    require(table_identities.is_object(), "expected_input_tables must be a stock-keyed object");
    if (!expected.empty() && !reference.is_null() && reference.contains("input_tables")) {
        for (const auto& [code, tables] : reference.at("input_tables").items()) {
            require(!table_identities.contains(code) || table_identities.at(code) == tables,
                    "input and reference table identities differ for " + code);
            table_identities[code] = tables;
        }
    }
    input_recovery.bind(plan, expected, table_identities);
    if (input.contains("order_certificates")) {
        const auto& certificates = input.at("order_certificates");
        require(certificates.is_array() && certificates.size() <= 3 * plan.codes.size(),
                "order_certificates must be a bounded array of signed file references");
        if (!certificates.empty()) require(!reference.is_null(), "signed permutations require a frozen comparison reference");
        for (const auto& binding : certificates) {
            const auto reference_sha = reference.value("accepted_comparison_sha256",
                run.at("reference").at("sha256").get<std::string>());
            ds::verify_sha256(reference_sha, reference_sha);
            input_recovery.add_certificate(signed_json(input_directory, binding, certificate_limit), reference_sha);
        }
    }

    const auto probe_config = run.value("probe", Json::object());
    const auto transport = fast ? run.value("fast_transport", std::string("auto")) : "subprocess";
    require(transport == "auto" || transport == "subprocess", "invalid fast transport");
    if (fast && transport == "auto" && run.contains("page_core")) {
        page_core = resolve(directory, run.at("page_core"), "path");
        page_core_sha = run.at("page_core").at("sha256").get<std::string>();
        ds::verify_sha256(page_core_sha, page_core_sha);
    }
    const auto& kernel_binding = page_core.empty() ? probe_config : run.at("page_core");
    const auto probe_sha = kernel_binding.at("sha256").get<std::string>();
    if (page_core.empty()) {
        probe = resolve(directory, probe_config, "path");
        if (fast) ds::verify_sha256(probe_sha, probe_sha);
        else ds::verify_sha256(pub::hash_file(probe).sha256, probe_sha);
    }
    const auto dependencies = kernel_binding.value("dependencies", Json::array());
    require(dependencies.is_array(), "probe dependencies must be an array of signed files");
    for (const auto& dependency : dependencies) {
        const auto path = resolve(directory, dependency, "path");
        const auto expected = dependency.at("sha256").get<std::string>();
        if (fast) {
            ds::verify_sha256(expected, expected);
            resolved_dependencies.push_back({{"path", path_text(path)}, {"sha256", expected}});
        } else ds::verify_sha256(pub::hash_file(path).sha256, expected);
    }
    if (!fast) merger = resolve(directory, run, "merger");
    scratch = resolve(directory, run, "scratch_root");
    artifact_root = resolve(directory, run, "artifact_root");
    require(disjoint(scratch, artifact_root), "scratch and durable artifact paths overlap");
    if (live) {
        require(!reference.is_null() || unreferenced, "live run requires a signed output reference");
        require(run.at("store").at("backend") == "s3" && input.contains("resource_ledger") &&
                input.contains("prepared_mysql_sha256") && !dependencies.empty() &&
                parameter_binding.at("schema_version") == "frozen-replay-parameter-binding-corrected-344-v1" &&
                parameter_binding.at("runtime_content_sha256") == runtime_content &&
                !plan.l1_trade_counts.empty(),
                "live run requires S3, shared ledger, verified clients, L1 weights and frozen replay parameters");
        require(!fast || unreferenced || reference.contains("fast_panel_row_sha256"),
                "live production-fast requires signed binary64 factor rows");
        require(input.at("plan").at("codes") == Json(plan.codes) &&
                plan.l1_trade_counts.size() == plan.codes.size(), "live plan must contain the complete signed pool and L1 coverage");
        const auto cutoff = plan.date + " 09:35:00";
        require(!plan.upper_bound || *plan.upper_bound <= cutoff, "live SQL upper bound exceeds the opening window");
        for (const auto& table : plan.tables) {
            require(!table.intervals.empty() || plan.upper_bound.has_value(),
                    "live SQL requires an explicit time boundary");
            for (const auto& interval : table.intervals)
                require(interval.at("end_exclusive").get<std::string>() <= cutoff,
                        "live SQL interval exceeds the opening window");
        }
    }
    identity = {{"schema_version", "szse344-native-experiment-panel-run-v1"},
        {"canonical_dates", Json::array({plan.date})},
        {"priority_dates", run.value("priority_date", false) ? Json::array({plan.date}) : Json::array()},
        {"model_columns", model}, {"stock_keys_sha256", {{plan.date, digest_of(plan.codes)}}},
        {"scientific_identity", {{"runtime_content_sha256", runtime_content},
            {"feature_manifest_sha256", manifest.at("content_sha256")}, {"replay_parameter_binding", parameter_binding}}},
        {"execution", {{"driver", "native-stream"}, {"market", "XSHE"}, {"mode", mode},
            {"revision", guard_revision}, {"executable_sha256", probe_sha},
            {"probe_dependencies", dependencies}, {"resources", resources},
            {"runtime_file_sha256", runtime_sha}, {"input_plan_sha256", run.at("input").at("sha256")},
            {"stock_options_sha256", run.at("stock_options").at("sha256")},
            {"reference_sha256", reference.is_null() ? Json(nullptr) : run.at("reference").at("sha256")},
            {"arrow_pages", true}, {"compact_stock_pages", format == ds::EnvelopeFormat::szpages3}}},
        {"acceptance_scope", unreferenced ? "unreferenced_fast_day" : live ? "signed_business_day" : "offline_replay"}};
    if (fast) {
        identity["execution"]["score_mode"] = "production-fast";
        identity["execution"]["transport"] = page_core.empty() ? "stock-stream" : "in-process";
    }
}

std::unique_ptr<pub::ObjectStore> make_store(const Config& cfg) {
    const auto& store = cfg.run.at("store");
    if (store.at("backend") == "file") {
        const auto root = resolve(cfg.directory, store, "root");
        require(disjoint(root, cfg.scratch), "physical object root and scratch overlap");
        return pub::file_store(root);
    }
    require(store.at("backend") == "s3", "unknown object backend");
    pub::S3Options options;
    options.endpoint = store.at("endpoint").get<std::string>();
    options.bucket = store.at("bucket").get<std::string>();
    options.region = store.value("region", options.region);
    options.access_key = environment("AWS_ACCESS_KEY_ID");
    options.secret_key = environment("AWS_SECRET_ACCESS_KEY");
    options.session_token = environment("AWS_SESSION_TOKEN");
    if (store.contains("ca_bundle")) options.ca_bundle = resolve(cfg.directory, store, "ca_bundle");
    return pub::s3_store(std::move(options));
}

Json scope_observation(bool live) {
    if (!live) return {{"status", "offline"}, {"cpu_cores", nullptr}, {"memory_max_bytes", nullptr},
                       {"memory_swap_max_bytes", nullptr}};
#ifdef __linux__
    std::ifstream groups("/proc/self/cgroup");
    std::string entry;
    while (std::getline(groups, entry) && !entry.starts_with("0::")) {}
    require(entry.starts_with("0::/") && !environment("SIRUI_TRADING_EVENT_LOGS").empty(),
            "live driver requires the shared Linux sirui_guard scope");
    const auto scope = fs::path("/sys/fs/cgroup") / utf8_path(entry.substr(4));
    require(scope.filename().string().starts_with("guard-") && scope.extension() == ".scope",
            "live driver must run inside the sirui_guard systemd scope");
    const auto read_limit = [&](const char* name) {
        std::ifstream in(scope / name);
        std::string value;
        in >> value;
        return unsigned_number(value);
    };
    const auto memory = read_limit("memory.max");
    const auto swap = read_limit("memory.swap.max");
    std::uint64_t quota = 0, period = 0;
    std::ifstream(scope / "cpu.max") >> quota >> period;
    require(period > 0 && quota % period == 0 && quota / period == 16 &&
            memory == scope_limit && swap == 0, "guard must provide 16 cores, 100 GiB and zero swap");
    return {{"scope", path_text(scope)}, {"cpu_cores", 16}, {"memory_max_bytes", memory},
            {"memory_swap_max_bytes", swap}, {"memory_peak_bytes", read_limit("memory.peak")}};
#else
    throw std::runtime_error("live Doris requires Linux");
#endif
}

ds::Fetch fetch_for(const Config& cfg, unsigned query_workers) {
    const auto& input = cfg.input;
    if (cfg.live) {
        const auto client = resolve(cfg.input_directory, input, "prepared_mysql");
        ds::verify_sha256(pub::hash_file(client).sha256, input.at("prepared_mysql_sha256").get<std::string>());
        return ds::doris_source(resolve(cfg.input_directory, input, "trading_calendar"), query_workers, client);
    }
    std::map<std::string, fs::path> sources;
    for (const auto& [name, columns] : raw_columns) {
        (void)columns;
        sources.emplace(name, resolve(cfg.input_directory, input.at("replay_tables"), name.c_str()));
    }
    return ds::replay_source(sources);
}

ds::Stock reread_stock(const Config& cfg, const PrioritySlotPool& pool, const ds::Fetch& fetch,
        const std::string& code, ds::Metrics& metrics) {
    auto plan = cfg.plan;
    plan.codes = {code};
    plan.priority.clear();
    plan.width = 1;
    plan.adaptive = false;
    auto options = cfg.extraction;
    options.query_workers = 1;
    options.retries = 0;
    options.page_bytes = std::min(options.page_bytes, 32 * mib);
    std::optional<ds::Stock> stock;
    metrics = pool.stream(plan, fetch, [&](ds::Stock value) { stock = std::move(value); }, options);
    require(stock.has_value(), "ordered reread did not return its stock");
    return std::move(*stock);
}

using Channels = std::map<std::string, std::vector<ds::ChannelRow>>;

ds::Envelope stock_envelope(const Config& cfg, const ds::Stock& stock, const Channels& channels) {
    const auto found = channels.find(stock.code);
    const std::vector<ds::ChannelRow> empty;
    const auto& channel = found == channels.end() ? empty : found->second;
    // The frozen Python packet uses SZPAGES2 only when it has channel evidence.
    const auto format = cfg.format == ds::EnvelopeFormat::szpages2 && channel.empty()
        ? ds::EnvelopeFormat::szpages1 : cfg.format;
    return ds::opening_envelope(stock, format, channel, cfg.batch_rows);
}

struct StockWork {
    std::vector<std::string> options;
    std::uint64_t estimate, response, iceberg;
};

StockWork stock_work(const Config& cfg, const std::string& code, std::uint64_t rows) {
    require(rows <= cfg.compute_bytes / cfg.bytes_per_row, "stock input exceeds probe memory reservation");
    auto estimate = rows * cfg.bytes_per_row;
    auto options = cfg.option_vectors.at(code).get<std::vector<std::string>>();
    const auto response_floor = unsigned_number(options[26]);
    const auto iceberg_floor = unsigned_number(options[34]);
    if (response_floor != 2 * gib || iceberg_floor != gib)
        estimate = std::max(estimate, std::max(response_floor, iceberg_floor) + 2 * gib);
    const auto usable = cfg.live ? (rows * cfg.bytes_per_row) * 3 / 4 : 0;
    const auto response = std::max(response_floor, std::min(usable, response_graph_limit));
    const auto iceberg = std::max(iceberg_floor, std::min(usable, f40_graph_limit));
    options[26] = std::to_string(response);
    options[34] = std::to_string(iceberg);
    return {std::move(options), estimate, response, iceberg};
}

struct DayClock {
    const std::vector<fs::path> journals = guard::inherited_journals();
    const double start = now();
    double now() const { return guard::active_clock(journals); }
    double elapsed() const { return std::max(1e-9, now() - start); }
};

struct Hooks {
    unsigned stop_stocks = 0, stop_sources = 0;
    bool stop_commit = false;
};

class Interrupted : public std::runtime_error {
    using std::runtime_error::runtime_error;
};

class Day {
public:
    Day(const Config& cfg, pub::ReceiptStore& store, const DayClock& clock, Hooks hooks, std::string attempt)
        : cfg(cfg), store(store), clock(clock), hooks(hooks), attempt(std::move(attempt)),
          stage(cfg.scratch / store.identity_sha256() / cfg.plan.date), day(cfg.plan.date) {}

    Json run();

private:
    void compare(const std::string& code, const Json& result) const;
    void load_checkpoints();
    Json score();
    void publish(const std::string& source, const Json& telemetry, const Json& production);
    Json result(const pub::AcceptedReceipt& receipt, bool resumed) const;
    Json diagnostics(Json& acceptance);

    const Config& cfg;
    pub::ReceiptStore& store;
    const DayClock& clock;
    const Hooks hooks;
    const std::string attempt;
    const fs::path stage;
    const std::string day;
    std::map<std::string, Json> stocks;
    std::size_t reused = 0;
};

void Day::compare(const std::string& code, const Json& stock) const {
    require(ds::identities_sha256(stock.at("input_tables")) == stock.at("input_tables_sha256").get<std::string>(),
            "checkpoint input table identity differs for " + code);
    cfg.input_recovery.check(code, stock.at("input_tables"));
    if (!cfg.reference.is_null())
        ds::verify_sha256(digest_of(comparable_stock(stock)), cfg.reference.at("stock_result_sha256").at(code).get<std::string>());
}

void Day::load_checkpoints() {
    for (const auto& code : cfg.plan.codes) {
        const auto path = stage / "stocks" / (code + ".json");
        if (!fs::exists(path)) continue;
        const auto checkpoint = read_json(path, max_reply);
        const auto& stock = checkpoint.at("stock");
        require(checkpoint.at("run_identity_sha256") == store.identity_sha256() &&
                checkpoint.at("stock_sha256") == digest_of(stock) &&
                stock.at("date") == day && stock.at("code") == code, "stock checkpoint identity differs for " + code);
        compare(code, stock);
        stocks.emplace(code, stock);
    }
    reused = stocks.size();
}

Json Day::score() {
    const auto& input = cfg.input;
    const auto fetch = fetch_for(cfg, cfg.extraction.query_workers);
    std::optional<ds::ResourceLedger> ledger;
    std::optional<ds::ResourceLedger::Lease> running_lease, final_lease;
    const unsigned first_slots = cfg.workers + 1;
    if (input.contains("resource_ledger")) {
        const auto& config = input.at("resource_ledger");
        ledger.emplace(resolve(cfg.input_directory, config, "path"), config.at("workers").get<unsigned>(),
                       config.at("memory_bytes").get<std::uint64_t>());
        running_lease = ledger->try_acquire(first_slots, cfg.compute_bytes + 2 * gib, "szse344-probe");
        require(running_lease.has_value(), "shared ledger did not admit Shenzhen probe");
    }
    const auto channels = input.value("channel_rows", Channels{});
    std::vector<std::string> args{"opening-stock-stream", std::to_string(cfg.workers),
                                  std::to_string(cfg.compute_bytes), std::to_string(cfg.final_workers)};
    if (cfg.parallel_iceberg) args.emplace_back("parallel-iceberg");
    Probe probe(cfg.probe, args);
    std::mutex jobs_lock;
    std::map<std::uint64_t, Json> jobs;
    std::uint64_t submitted = 0;
    std::uint64_t request_pipe_bytes = 0, response_pipe_bytes = 0;
    unsigned completed = 0;
    const std::set<std::string> cached = [&] {
        std::set<std::string> keys;
        for (const auto& [code, row] : stocks) {
            (void)row;
            keys.insert(code);
        }
        return keys;
    }();
    std::exception_ptr receive_error;
    std::thread reader([&] {
        try {
            Header header;
            std::string reply;
            while (probe.receive(header, reply)) {
                response_pipe_bytes += sizeof(header) + reply.size();
                if (header[1]) throw std::runtime_error("probe rejected ordinal " + std::to_string(header[0]) + ": " + reply);
                Json stock;
                {
                    const std::lock_guard lock(jobs_lock);
                    const auto job = jobs.extract(header[0]);
                    require(!job.empty(), "unknown or duplicate probe response ordinal");
                    stock = std::move(job.mapped());
                }
                const auto code = stock.at("code").get<std::string>();
                stock["result"] = decode_stock(reply, day, code, cfg.columns, cfg.extraction.pandas_infer_string);
                stock["native_nanoseconds"] = header[3];
                stock["factor_packet_received_seconds"] = clock.elapsed();
                try { compare(code, stock); }
                catch (const std::exception& error) {
                    throw std::runtime_error(day + "/" + code + " " + error.what());
                }
                const Json checkpoint{{"run_identity_sha256", store.identity_sha256()},
                    {"stock_sha256", digest_of(stock)}, {"stock", stock}};
                pub::durable_bytes(stage / "stocks" / (code + ".json"), checkpoint.dump() + "\n");
                require(stocks.emplace(code, std::move(stock)).second, "duplicate stock checkpoint");
                if (++completed == hooks.stop_stocks) throw Interrupted("stopped after durable stock checkpoints");
            }
        } catch (...) {
            receive_error = std::current_exception();
            probe.stop();
        }
    });
    ds::Metrics metrics;
    std::exception_ptr extraction_error;
    try {
        metrics = ds::stream(cfg.plan, fetch, [&](ds::Stock stock) {
            if (cached.contains(stock.code)) return;
            Json identities;
            try { identities = cfg.input_recovery.verify(stock, cfg.extraction.pandas_infer_string); }
            catch (const std::exception& error) { throw std::runtime_error(day + "/" + stock.code + " " + error.what()); }
            const auto observed = ds::identities_sha256(identities);
            std::uint64_t rows = 0;
            for (const auto& table : identities) rows += table.at("rows").get<std::uint64_t>();
            auto [options, estimate, response, iceberg] = stock_work(cfg, stock.code, rows);
            std::string parameters;
            for (const auto& option : options) parameters += option + '\0';
            if (cfg.parallel_iceberg && estimate >= 8 * gib) {
                const auto overlap = std::max({estimate, iceberg + response + 4 * gib,
                    response + rows * cfg.bytes_per_row + 4 * gib});
                const auto limited = std::max({estimate, iceberg + response / 2 + 4 * gib,
                    response + rows * cfg.bytes_per_row + 4 * gib});
                if (overlap <= cfg.compute_bytes) {
                    parameters += std::string("allow-early-bbo") + '\0';
                    estimate = overlap;
                } else if (limited <= cfg.compute_bytes) {
                    parameters += std::string("allow-heavy-overlap") + '\0';
                    estimate = limited;
                }
            }
            const auto envelope = stock_envelope(cfg, stock, channels);
            const auto reserved = std::max({16 * mib, estimate, envelope.size + parameters.size()});
            require(reserved <= cfg.compute_bytes, "stock exceeds probe memory reservation: " + stock.code);
            {
                const std::lock_guard lock(jobs_lock);
                jobs.emplace(submitted, Json{{"date", day}, {"code", stock.code}, {"input_tables", identities},
                    {"input_tables_sha256", observed}, {"raw_rows", rows}, {"payload_bytes", envelope.size},
                    {"response_budget_bytes", response}, {"iceberg_budget_bytes", iceberg}});
            }
            probe.send({submitted++, reserved, parameters.size(), envelope.size}, parameters, envelope);
            request_pipe_bytes += sizeof(Header) + parameters.size() + envelope.size;
        }, cfg.extraction, ledger ? &*ledger : nullptr);
        if (ledger && cfg.final_workers > first_slots) {
            final_lease = ledger->try_acquire(cfg.final_workers - first_slots, 0, "szse344-probe-drain");
            require(final_lease.has_value(), "shared ledger did not admit final probe workers");
        }
    } catch (...) {
        extraction_error = std::current_exception();
        probe.stop();
    }
    probe.close_input();
    reader.join();
    const int status = probe.wait();
    if (receive_error) std::rethrow_exception(receive_error);
    if (extraction_error) std::rethrow_exception(extraction_error);
    require(status == 0 && jobs.empty() && stocks.size() == cfg.plan.codes.size() &&
            metrics.stocks == cfg.plan.codes.size(), "probe or gateway did not deliver the complete ordered pool");
    if (!environment("SIRUI_SZSE344_PIPE_METRICS").empty())
        std::clog << "audit_pipe_bytes=" << request_pipe_bytes + response_pipe_bytes << '\n';
    return metrics.json();
}

Json Day::diagnostics(Json& acceptance) {
    std::vector<Json> maxima;
    Json f40 = Json::object();
    for (const auto& code : cfg.plan.codes) {
        const auto& audit = stocks.at(code).at("result");
        for (const auto& row : audit.at("order_maxima")) maxima.push_back(row);
        f40[code] = audit.at("f40_matching_audit");
    }
    const auto maxima_file = stage / "old-order-maxima.parquet";
    write_parquet(maxima_file, {"date", "code", "mechanism_group", "side", "order_count", "observable_count",
                  "positive_count", "order_winner_sha256"}, maxima);
    const auto digests_file = stage / "old-f40-matching-digests.json";
    pub::durable_bytes(digests_file, pub::canonical_json(f40) + "\n");
    Json artifacts = Json::array();
    for (const auto& [role, file] : {std::pair{"order_maxima", maxima_file}, std::pair{"f40_matching_digests", digests_file}}) {
        const auto relative = "native_diagnostics/" + day + "/" + path_text(file.filename());
        const auto digest = store.publish_artifact(relative, file);
        Json ref{{"path", path_text(store.artifact_path(relative).make_preferred())}, {"sha256", digest.sha256}};
        acceptance[role] = ref;
        ref["role"] = role;
        ref["bytes"] = digest.bytes;
        artifacts.push_back(std::move(ref));
    }
    return artifacts;
}

void Day::publish(const std::string& source, const Json& telemetry, const Json& production) {
    std::vector<Json> panels, audits;
    const auto& first = stocks.begin()->second.at("result");
    const auto names = first.at("audit_columns").at(source).get<std::vector<std::string>>();
    for (const auto& code : cfg.plan.codes) {
        const auto& stock = stocks.at(code).at("result");
        require(stock.at("audit_columns").at(source) == Json(names), "stock audits have different column orders");
        panels.push_back(stock.at("panels").at(source));
        audits.push_back(stock.at("audits").at(source));
    }
    std::vector<std::string> panel_names{"date", "code"};
    const auto& factors = store.columns(source);
    panel_names.insert(panel_names.end(), factors.begin(), factors.end());
    const auto panel = stage / (source + ".parquet");
    const auto audit = stage / (source + "-audit.parquet");
    write_parquet(panel, panel_names, panels, true);
    write_parquet(audit, names, audits);
    Json acceptance{{"scope", cfg.identity.at("acceptance_scope")}, {"panels_exact", !cfg.reference.is_null()},
        {"comparison", {{"rows", panels.size()}, {"columns", factors.size()},
            {"difference", cfg.reference.is_null() ? Json(nullptr) : Json::object()}}}};
    Json extra = Json::array();
    if (source == "old") {
        const auto relative = "native_diagnostics/" + day + "/production-audit.json";
        const auto digest = store.write_json(relative, production);
        acceptance["production_audits"] = Json::array({production});
        extra = diagnostics(acceptance);
        extra.push_back({{"role", "evidence"}, {"path", path_text(store.artifact_path(relative).make_preferred())},
                         {"sha256", digest.sha256}, {"bytes", digest.bytes}});
    }
    store.state(day, source, "running", attempt);
    store.state(day, source, "computed", attempt);
    auto receipt = pub::publish_source(store, {day, source, attempt, panel, audit, panels.size(),
        acceptance, telemetry, scope_observation(cfg.live)});
    for (const auto& item : extra) receipt["artifacts"].push_back(item);
    store.accept(receipt);
}

Json Day::result(const pub::AcceptedReceipt& receipt, bool resumed) const {
    return {{"complete", true}, {"date", day}, {"rows", cfg.plan.codes.size()}, {"factor_columns", 344},
        {"run_identity_sha256", store.identity_sha256()}, {"day_receipt_sha256", receipt.sha256},
        {"source_receipts", receipt.document.at("source_receipts")}, {"resumed", resumed},
        {"reused_stock_checkpoints", reused}, {"scored_stocks", stocks.size() - reused},
        {"signed_stock_result_comparison", !cfg.reference.is_null()},
        {"complete_business_timing", receipt.document.at("complete_business_timing")},
        {"business_wall_seconds", receipt.document.at("business_wall_seconds")}};
}

Json Day::run() {
    fs::create_directories(stage / "stocks");
    store.write_json("run_identity.json", cfg.identity);
    const auto model = store.recover(day, "model328");
    if (model.state == pub::RecoveryState::accepted) return result(*model.receipt, true);
    if (model.state == pub::RecoveryState::timing_pending) {
        store.finish_day(day, 0.0, clock.elapsed(), false);
        return result(store.load(day, "model328").value(), true);
    }
    std::vector<std::string> missing;
    bool resumed = model.state == pub::RecoveryState::in_progress;
    const auto check_attempt = [&](const pub::Recovery& recovery) {
        if (recovery.state == pub::RecoveryState::in_progress) {
            resumed = true;
            // A new attempt keeps immutable artifacts from an interrupted attempt disjoint.
            require(recovery.last_state->at("attempt") != attempt, "resume with a new publication attempt name");
        }
    };
    check_attempt(model);
    for (const auto name : pub::four_sources) {
        const auto source = store.recover(day, name);
        if (source.state == pub::RecoveryState::accepted) resumed = true;
        else {
            check_attempt(source);
            missing.emplace_back(name);
        }
    }
    if (!missing.empty()) {
        load_checkpoints();
        resumed = resumed || reused != 0;
        const auto queries = stocks.size() == cfg.plan.codes.size() ? Json(nullptr) : score();
        const auto production = production_audit(day, cfg.plan.codes, stocks);
        if (!cfg.reference.is_null())
            ds::verify_sha256(production.at("content_sha256").get<std::string>(),
                              cfg.reference.at("production_audit_sha256").get<std::string>());
        require(!cfg.live || production.at("censoring").at("passed") == true, "production locality gate failed");
        Json stock_evidence = Json::object();
        for (const auto& [code, stock] : stocks) {
            auto evidence = stock;
            evidence.erase("result");
            evidence["matching"] = stock.at("result").at("matching");
            evidence["stock_result_sha256"] = digest_of(comparable_stock(stock));
            stock_evidence[code] = std::move(evidence);
        }
        const auto telemetry = Json{{"date", day}, {"queries", queries}, {"stock_metrics", std::move(stock_evidence)},
            {"stock_checkpoints", {{"reused", reused}, {"newly_scored", stocks.size() - reused}}},
            {"raw_tables_persisted", false}};
        unsigned published = 0;
        for (const auto& name : missing) {
            publish(name, telemetry, production);
            if (++published == hooks.stop_sources) throw Interrupted("stopped after durable source COMMIT");
        }
    }
    store.state(day, "model328", "running", attempt);
    auto scope = scope_observation(cfg.live);
    auto receipt = pub::merge_factor_sources(store, {day, attempt, cfg.plan.codes, cfg.scratch, cfg.merger,
                                                     clock.elapsed(), scope, std::nullopt, true});
    receipt["timing_scope"] = "first date source work through complete 344-column durable artifacts; process benchmark separately binds startup and final exit";
    store.accept(receipt);
    if (hooks.stop_commit) throw Interrupted("stopped after durable day COMMIT before final timing");
    store.finish_day(day, clock.start, clock.start + clock.elapsed(), !resumed);
    return result(store.load(day, "model328").value(), resumed);
}

std::string fast_key(const Config& cfg, std::string relative) {
    const auto prefix = cfg.run.value("key_prefix", std::string{});
    return prefix.empty() ? relative : prefix + "/" + relative;
}

std::string fast_panel_key(const Config& cfg) {
    return fast_key(cfg, "model328/shards/date=" + cfg.plan.date + ".parquet");
}

std::string fast_commit_key(const Config& cfg) {
    return fast_key(cfg, "day_receipts/" + cfg.plan.date + "/model328/COMMIT.json");
}

std::optional<Json> load_fast_commit(const Config& cfg, pub::ObjectStore& store) {
    const auto stored = pub::read_object(store, fast_commit_key(cfg), 4 * mib);
    if (!stored) return std::nullopt;
    auto commit = Json::parse(stored->bytes);
    const auto content = commit.at("content_sha256").get<std::string>();
    commit.erase("content_sha256");
    ds::verify_sha256(digest_of(commit), content);
    require(commit.at("schema_version") == "szse344-production-fast-commit-v1" &&
        commit.at("date").get<std::string>() == cfg.plan.date &&
        commit.at("run_identity_sha256").get<std::string>() == digest_of(cfg.identity) &&
        commit.at("rows") == cfg.plan.codes.size() && commit.at("factor_columns") == FactorRow{}.size(),
        "fast day COMMIT identity differs");
    const auto& panel = commit.at("panel");
    const auto key = fast_panel_key(cfg);
    require(panel.at("key").get<std::string>() == key, "fast COMMIT points to a foreign panel");
    pub::verify(store, key, panel.at("sha256").get<std::string>(), panel.at("bytes").get<std::uint64_t>());
    commit["content_sha256"] = content;
    auto result = Json{{"complete", true}, {"date", cfg.plan.date}, {"rows", cfg.plan.codes.size()},
        {"factor_columns", FactorRow{}.size()}, {"day_receipt_sha256", stored->digest.sha256},
        {"receipt", std::move(commit)}, {"resumed", true}, {"scored_stocks", 0}};
    if (cfg.unreferenced) result["acceptance_scope"] = cfg.identity.at("acceptance_scope");
    return result;
}

class FastDay {
    using Pool = PrioritySlotPool;
    using Steady = std::chrono::steady_clock;

public:
    FastDay(Config cfg, const DayClock& clock)
        : cfg(std::move(cfg)), store(make_store(this->cfg)), clock(clock), start(clock.now()),
          lock(this->cfg.scratch / (".szse344-fast-" + this->cfg.plan.date + ".lock")),
          decoder(this->cfg.manifest), channels(this->cfg.input.value("channel_rows", Channels{})) {}

    const Config cfg;
    std::unique_ptr<pub::ObjectStore> store;
    const DayClock& clock;
    const double start;

    std::uint64_t reservation() const {
        // Result rows, Arrow builders, Parquet encoding, and two full object payloads.
        return 64 * mib + 12 * sizeof(FactorRow) * cfg.plan.codes.size();
    }

    void extract(std::size_t index, Pool& pool, FastProbe& probe, std::mutex& ordered_reread_slot, std::uint64_t cap,
            unsigned stop_stocks, unsigned light_rows, unsigned total_slots,
            const std::function<void(const std::string&)>& fatal_stock) {
        values.resize(cfg.plan.codes.size());
        input_hashes.resize(cfg.plan.codes.size());
        recovery_outcomes.resize(cfg.plan.codes.size());
        const auto& keys = cfg.plan.codes;
        std::vector<bool> delivered(keys.size());
        const std::set<std::string> priority(cfg.plan.priority.begin(), cfg.plan.priority.end());
        auto options = cfg.extraction;
        // 给协调、编解码和至少一个逐股计算各留一个工位。
        options.query_workers = std::min(options.query_workers, total_slots - 3);
        options.inflight_bytes = 3ULL * options.query_workers * options.max_bytes;
        admitted_query_workers = options.query_workers;
        const auto fetch_slots = options.query_workers + unsigned(options.query_workers > 1) + 1;
        const auto fetch_bytes = 2 * options.page_bytes + options.inflight_bytes;
        require(reservation() + fetch_bytes + 16 * mib <= cap, "day setup exceeds shared memory budget");
        pool.acquire_extraction(fetch_slots, fetch_bytes, index);
        try {
            const auto fetch = fetch_for(cfg, options.query_workers);
            queries = pool.stream(cfg.plan, fetch, [&](ds::Stock stock) {
                const auto position = std::lower_bound(keys.begin(), keys.end(), stock.code);
                require(position != keys.end() && *position == stock.code && stock.date == cfg.plan.date,
                        "unexpected stock-day from A1");
                const auto ordinal = static_cast<std::size_t>(position - keys.begin());
                require(!delivered[ordinal], "duplicate stock-day from A1");
                delivered[ordinal] = true;
                std::uint64_t rows = 0;
                std::map<const arrow::Buffer*, std::shared_ptr<arrow::Buffer>> owned;
                for (const auto& [name, source] : stock.tables) {
                    (void)name;
                    rows += source.table->num_rows();
                    // A1 stock slices may retain the entire page's backing arrays.
                    for (const auto& column : source.table->columns())
                        for (const auto& chunk : column->chunks())
                            for (auto buffer : chunk->data()->buffers) {
                                if (!buffer) continue;
                                while (auto parent = buffer->parent()) buffer = std::move(parent);
                                owned.try_emplace(buffer.get(), buffer);
                            }
                }
                auto work = stock_work(cfg, stock.code, rows);
                const auto channel = channels.find(stock.code);
                const auto evidence_bytes = channel == channels.end() ? 0 : channel->second.size() * 128;
                auto bytes = std::max(16 * mib, work.estimate + evidence_bytes);
                std::uint64_t backing_bytes = 0;
                Pool::Buffers buffers;
                for (auto& [buffer, handle] : owned) {
                    backing_bytes += buffer->capacity();
                    buffers.push_back(std::move(handle));
                }
                const auto available = cap - reservation() - fetch_bytes;
                require(bytes <= cfg.compute_bytes && bytes + backing_bytes <= available,
                        "stock and retained Arrow page exceed shared memory budget: " + stock.code);
                const bool can_reread = cfg.live && cfg.input_recovery.signed_input() && rows <= recovery_rows;
                const bool large = bytes >= heavy_stock_bytes;
                const auto kind = priority.contains(stock.code) || large ? Pool::StockClass::heavy :
                    rows <= light_rows && evidence_bytes == 0 ? Pool::StockClass::light : Pool::StockClass::normal;
                const bool shared = kind == Pool::StockClass::heavy && !cfg.page_core.empty();
                // 取数优先级也用于普通日。达到大股预算时才保护原生借核。
                const bool protect_borrowing = shared && large;
                const auto fit = std::min(cfg.compute_bytes, available - backing_bytes);
                const bool default_native_budget = cfg.live && !cfg.page_core.empty()
                    && cfg.bytes_per_row == default_stock_bytes_per_row;
                const auto parallel_bytes = fused_stock_overlap_bytes(bytes, rows * cfg.bytes_per_row,
                    work.response, work.iceberg, default_native_budget);
                const bool can_overlap = cfg.parallel_iceberg && fetch_slots + 2 <= total_slots && large;
                const bool bounded_overlap = can_overlap && default_native_budget && work.response > 4 * gib;
                const auto workspace = bounded_overlap
                    ? stock_overlap_workspace(rows * cfg.bytes_per_row, evidence_bytes, work.response) : 0;
                const auto f40_bytes = work.iceberg + workspace;
                const auto serial_bytes = std::max(bytes, work.response + workspace);
                const auto minimum_overlap = std::max(serial_bytes, f40_bytes + work.response / 2);
                const auto desired_overlap = std::min(fit, std::max(serial_bytes, f40_bytes + work.response));
                const bool try_bounded_overlap = bounded_overlap && minimum_overlap <= desired_overlap;
                const bool overlap = can_overlap && !bounded_overlap && parallel_bytes <= fit;
                if (overlap) bytes = parallel_bytes;
                pool.submit(index, kind, bytes, std::move(buffers), [&, stock = std::move(stock), ordinal, bytes,
                        work = std::move(work), kind, stop_stocks, overlap, try_bounded_overlap,
                        minimum_overlap, desired_overlap, f40_bytes, fatal_stock,
                        reread_fetch = can_reread ? fetch : ds::Fetch{}, shared]
                        (const Pool::Work& input_ready) mutable {
                    const auto started = Steady::now();
                    try {
                        // Only a stock that actually rereads uses the shared workspace.
                        // Keep it until the replacement Arrow arrays have been released.
                        std::unique_lock retry_slot(ordered_reread_slot, std::defer_lock);
                        std::function<ds::Stock()> reread;
                        if (reread_fetch) reread = [&] {
                            retry_slot.lock();
                            pool.check();
                            ds::Metrics one;
                            auto second = reread_stock(cfg, pool, reread_fetch, stock.code, one);
                            const std::lock_guard lock(reread_lock);
                            reread_queries.add(one);
                            return second;
                        };
                        const auto tables = cfg.input_recovery.verify(stock, cfg.extraction.pandas_infer_string,
                            reread, &recovery_outcomes[ordinal]);
                        input_hashes[ordinal] = ds::identities_sha256(tables);
                        const auto envelope = stock_envelope(cfg, stock, channels);
                        stock.tables.clear();
                        input_ready();
                        if (retry_slot.owns_lock()) retry_slot.unlock();
                        const auto bounded = try_bounded_overlap ?
                            pool.try_stock_overlap(index, minimum_overlap - bytes, desired_overlap - bytes) : Pool::StockOverlap{};
                        const auto reserved = bytes + bounded.extra_bytes();
                        if (bounded) work.options.push_back(std::to_string(std::min(work.response, reserved - f40_bytes)));
                        const auto result = probe.score(envelope, work.options, reserved, decoder,
                            overlap || static_cast<bool>(bounded), shared ? &pool.idle_slots() : nullptr,
                            static_cast<bool>(bounded));
                        if (cfg.reference.contains("fast_panel_row_sha256"))
                            ds::verify_sha256(factor_row_sha256(result),
                                cfg.reference.at("fast_panel_row_sha256").at(stock.code).get<std::string>());
                        values[ordinal] = result;
                    } catch (const std::exception& error) {
                        fatal_stock(cfg.plan.date + "/" + stock.code + " " + error.what());
                        return;
                    }
                    const auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(Steady::now() - started).count();
                    score_ns += ns;
                    if (kind == Pool::StockClass::light && ns >= 50'000'000) ++light_overruns;
                    if (++scored == stop_stocks) throw Interrupted("stopped during an uncommitted fast day");
                }, overlap ? 2 : 1, 0, protect_borrowing);
            }, options);
        } catch (...) {
            pool.release_extraction(fetch_slots, fetch_bytes);
            throw;
        }
        pool.release_extraction(fetch_slots, fetch_bytes);
        pool.seal(index);
    }

    Json publish(const std::string& attempt, Pool& pool) {
        pool.check();
        require(queries.stocks == values.size() && scored == values.size(), "incomplete fast stock-day");
        const auto before_publish = clock.now();
        const auto panel = encode_panel(cfg.plan.date, cfg.plan.codes,
            cfg.identity.at("model_columns").get<std::vector<std::string>>(), values);
        const auto key = fast_panel_key(cfg);
        const auto observed = pub::publish_bytes(*store, key,
            {reinterpret_cast<const char*>(panel->data()), static_cast<std::size_t>(panel->size())});
        Json observed_inputs = Json::object();
        Json recovered_inputs = Json::object();
        std::size_t certificate_recovered = 0, canonical_reorder_recovered = 0, ordered_reread_recovered = 0;
        for (std::size_t i = 0; i < input_hashes.size(); ++i) {
            const auto& code = cfg.plan.codes[i];
            observed_inputs[code] = input_hashes[i];
            const auto& outcome = recovery_outcomes[i];
            if (!outcome.certificate && !outcome.canonical_reorder && !outcome.ordered_reread) continue;
            auto methods = Json::array();
            if (outcome.certificate) {
                ++certificate_recovered;
                methods.push_back("certificate");
            }
            if (outcome.canonical_reorder) {
                ++canonical_reorder_recovered;
                methods.push_back("canonical_reorder");
            }
            if (outcome.ordered_reread) {
                ++ordered_reread_recovered;
                methods.push_back("ordered_reread");
            }
            recovered_inputs[code] = std::move(methods);
        }
        Json commit{{"schema_version", "szse344-production-fast-commit-v1"}, {"date", cfg.plan.date},
            {"attempt", attempt}, {"run_identity_sha256", digest_of(cfg.identity)}, {"rows", values.size()},
            {"factor_columns", FactorRow{}.size()}, {"panel", {{"key", key}, {"sha256", observed.sha256}, {"bytes", observed.bytes}}},
            {"signed_stock_result_comparison", cfg.reference.contains("fast_panel_row_sha256")},
            {"input_tables_sha256", std::move(observed_inputs)},
            {"initial_mismatch_stocks", recovered_inputs.size()},
            {"certificate_recovered_stocks", certificate_recovered},
            {"canonical_reorder_recovered_stocks", canonical_reorder_recovered},
            {"ordered_reread_recovered_stocks", ordered_reread_recovered},
            {"input_recovery_by_stock", std::move(recovered_inputs)},
            {"queries", queries.json()}, {"ordered_reread_queries", reread_queries.json()},
            {"scope_resources", scope_observation(cfg.live)},
            {"stock_scoring_seconds_sum", score_ns.load() / 1e9}, {"light_stock_overruns_50ms", light_overruns.load()}};
        if (cfg.unreferenced) {
            commit["acceptance_scope"] = cfg.identity.at("acceptance_scope");
            commit["signed_input_comparison"] = cfg.input_recovery.signed_input();
        }
        commit["content_sha256"] = digest_of(commit);
        pool.check();
        const auto signed_commit = pub::publish_bytes(*store, fast_commit_key(cfg), pub::canonical_json(commit) + "\n");
        const auto end = clock.now();
        auto result = Json{{"complete", true}, {"date", cfg.plan.date}, {"rows", values.size()},
            {"factor_columns", FactorRow{}.size()}, {"day_receipt_sha256", signed_commit.sha256},
            {"run_identity_sha256", commit.at("run_identity_sha256")}, {"resumed", false}, {"scored_stocks", scored.load()},
            {"stock_checkpoint_files", 0}, {"published_objects", 2}, {"panel_bytes", observed.bytes},
            {"query_worker_limit", cfg.extraction.query_workers}, {"admitted_query_workers", admitted_query_workers},
            {"signed_stock_result_comparison", commit.at("signed_stock_result_comparison")},
            {"prepublication_wall_seconds", std::max(1e-9, before_publish - start)},
            {"publication_seconds", std::max(1e-9, end - before_publish)},
            {"light_stock_overruns_50ms", light_overruns.load()},
            {"business_wall_seconds", std::max(1e-9, end - start)}};
        if (cfg.unreferenced) result["acceptance_scope"] = cfg.identity.at("acceptance_scope");
        std::clog << "production-fast " << cfg.plan.date << " committed " << observed.sha256 << '\n';
        return result;
    }

private:
    guard::Lock lock;
    FastDecoder decoder;
    Channels channels;
    std::vector<FactorRow> values;
    std::vector<std::string> input_hashes;
    std::vector<InputRecoveryOutcome> recovery_outcomes;
    std::mutex reread_lock;
    ds::Metrics queries, reread_queries;
    unsigned admitted_query_workers = 0;
    std::atomic_size_t scored{}, light_overruns{};
    std::atomic_uint64_t score_ns{};
};

struct Campaign {
    std::vector<fs::path> days;
    std::string attempt;
    unsigned slots = 16, prefetch = 2, light_rows = 256, stop_days = 0, stop_stocks = 0;
    std::uint64_t memory = fast_default_memory;
};

void check_attempt(std::string_view attempt) {
    require(!attempt.empty() && attempt.size() <= 120 &&
            attempt.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789") != 0 &&
            attempt.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-") == attempt.npos,
            "run requires an alphanumeric publication attempt");
}

Json run_fast(const DayClock& clock, Campaign plan, Config first) {
    check_attempt(plan.attempt);
    const bool live = first.live;
    (void)scope_observation(live);
    require(!live || (plan.slots == 16 && !plan.stop_days && !plan.stop_stocks),
            "live production-fast requires 16 slots and disables replay interruptions");
    const auto ledger_config = [&](const Config& cfg) -> Json {
        if (!cfg.input.contains("resource_ledger")) return nullptr;
        auto binding = cfg.input.at("resource_ledger");
        binding["path"] = path_text(resolve(cfg.input_directory, binding, "path"));
        return binding;
    };
    const auto binding = ledger_config(first);
    std::optional<ds::ResourceLedger::Lease> lease;
    if (!binding.is_null()) {
        const auto bytes = binding.at("memory_bytes").get<std::uint64_t>();
        plan.memory = std::min(plan.memory, bytes);
        // One reservation covers the pool, A1 and publication. A1's ResearchGateway
        // continues to acquire the independent shared account SQL locks.
        const ds::ResourceLedger ledger(utf8_path(binding.at("path").get<std::string>()),
            binding.at("workers").get<unsigned>(), bytes);
        lease = ledger.try_acquire(plan.slots, plan.memory, "szse344-production-fast");
        require(lease.has_value(), "shared ledger did not admit production-fast");
    }
#ifdef _WIN32
    _putenv_s("OPENBLAS_NUM_THREADS", "1");
#else
    if (setenv("OPENBLAS_NUM_THREADS", "1", 1)) throw std::runtime_error("cannot limit OpenBLAS threads");
#endif
    const auto kernel = [](const Config& cfg) {
        return Json{{"path", path_text(cfg.page_core.empty() ? cfg.probe : cfg.page_core)},
            {"transport", cfg.identity.at("execution").at("transport")},
            {"sha256", cfg.identity.at("execution").at("executable_sha256")},
            {"dependencies", cfg.resolved_dependencies}};
    };
    const auto execution = kernel(first);
    std::unique_ptr<FastProbe> probe;
    // The replay hook must leave exactly the first N new dates committed.
    const unsigned publication_workers = plan.stop_days ? 1 : 2;
    std::mutex ordered_reread_slot;
    const auto retry_reserve = live ? ordered_reread_bytes : 0;
    require(plan.memory > retry_reserve, "campaign cannot reserve ordered input rereads");
    const auto pool_memory = plan.memory - retry_reserve;
    PrioritySlotPool pool(plan.slots, pool_memory, plan.prefetch, publication_workers, plan.stop_days != 0);
    std::vector<Json> results(plan.days.size());
    const auto abort = [&](std::exception_ptr failure, const char* message) {
        if (!pool.fail(failure)) return;
        // The core and an in-flight object upload have no interrupt API.
        // Keep already committed dates and let the OS close outstanding I/O.
        std::fprintf(stderr, "%s\n", message);
        probe->stop();
        lease.reset();
        std::_Exit(EXIT_FAILURE);
    };
    const auto publish = [&] {
        try {
            unsigned committed = 0;
            while (auto publication = pool.next_publication()) {
                try {
                    publication->work();
                } catch (const std::exception& error) {
                    if (live) abort(std::current_exception(), error.what());
                    throw;
                }
                publication->work = {};
                pool.published(publication->reservation);
                if (++committed == plan.stop_days) throw Interrupted("stopped after a durable fast day COMMIT");
            }
        } catch (...) {
            pool.fail(std::current_exception());
        }
    };
    std::vector<std::jthread> publishers;
    publishers.reserve(publication_workers);
    std::string previous;
    try {
        for (unsigned i = 0; i < publication_workers; ++i) publishers.emplace_back(publish);
        for (std::size_t i = 0; i < plan.days.size(); ++i) {
            pool.check();
            auto cfg = i == 0 ? std::move(first) : Config(plan.days[i], ScoreMode::fast);
            require(cfg.plan.date > previous && cfg.live == live && ledger_config(cfg) == binding &&
                kernel(cfg) == execution, "campaign days must be chronological and share mode, ledger and kernel");
            previous = cfg.plan.date;
            auto day = std::make_shared<FastDay>(std::move(cfg), clock);
            if (auto existing = load_fast_commit(day->cfg, *day->store)) {
                existing->erase("receipt");
                (*existing)["verification_wall_seconds"] = std::max(1e-9, clock.now() - day->start);
                results[i] = std::move(*existing);
                continue;
            }
            if (!probe) {
                const auto& config = day->cfg;
                for (const auto& asset : config.resolved_dependencies)
                    ds::verify_sha256(pub::hash_file(utf8_path(asset.at("path").get<std::string>())).sha256,
                        asset.at("sha256").get<std::string>());
                if (config.page_core.empty())
                    ds::verify_sha256(pub::hash_file(config.probe).sha256, execution.at("sha256").get<std::string>());
                probe = std::make_unique<FastProbe>(config.page_core, config.page_core_sha, config.probe,
                    plan.slots, plan.memory);
            }
            pool.begin(i, day->reservation(), day->cfg.compute_bytes,
                [&, i, day] { results[i] = day->publish(plan.attempt, pool); });
            day->extract(i, pool, *probe, ordered_reread_slot, pool_memory, plan.stop_stocks, plan.light_rows, plan.slots,
                [&](const std::string& message) {
                    abort(std::make_exception_ptr(std::runtime_error(message)), message.c_str());
                });
        }
    } catch (...) {
        pool.fail(std::current_exception());
    }
    pool.close();
    for (auto& publisher : publishers) publisher.join();
    pool.check();
    if (probe) probe->finish();
    auto metrics = pool.metrics();
    metrics["peak_reserved_bytes"] = metrics.at("peak_reserved_bytes").get<std::uint64_t>() + retry_reserve;
    if (live) metrics["ordered_reread_reserved_bytes"] = retry_reserve;
    metrics["pipe_bytes"] = probe ? probe->pipe_bytes() : 0;
    metrics["memory_limit_bytes"] = plan.memory;
    metrics["slots"] = plan.slots;
    metrics["prefetch_days"] = plan.prefetch;
    metrics["wall_seconds"] = clock.elapsed();
    return {{"complete", true}, {"days", std::move(results)}, {"metrics", std::move(metrics)}};
}

int run(int argc, char** argv) {
    require(argc >= 3, "usage: szse344_driver run|verify|campaign|prepare-options|prepare-reference CONFIG.json [--mode MODE]");
    const std::string command = argv[1];
    if (command == "prepare-options" || command == "prepare-reference") {
        require(argc == 3, "prepare command accepts only a configuration");
        const auto path = utf8_path(argv[2]);
        const auto result = command == "prepare-options" ? prepare_options(path) : prepare_reference(path);
        std::cout << pub::canonical_json(result) << '\n';
        return 0;
    }
    const DayClock clock;
#ifdef __linux__
    std::signal(SIGPIPE, SIG_IGN);
#endif
    if (command == "campaign") {
        const auto path = utf8_path(argv[2]);
        const auto document = read_json(path);
        require(document.at("schema_version") == "szse344-driver-campaign-v1", "unknown campaign configuration");
        Campaign plan;
        plan.attempt = document.at("attempt").get<std::string>();
        plan.slots = limit<unsigned>(document, "slots", 16, 5, 16);
        plan.prefetch = limit<unsigned>(document, "prefetch_days", 2, 1, 2);
        plan.light_rows = limit<unsigned>(document, "light_stock_max_rows", 256, 0, 256);
        plan.memory = limit<std::uint64_t>(document, "memory_bytes", fast_default_memory, 256 * mib, fast_memory_limit);
        const auto& days = document.at("days");
        require(days.is_array() && !days.empty() && days.size() <= 683, "campaign requires 1–683 day configurations");
        for (const auto& day : days)
            plan.days.push_back(resolve(fs::absolute(path).parent_path(), Json{{"path", day}}, "path"));
        if (argc == 5 && std::string_view(argv[3]) == "--stop-after-days") {
            const auto count = unsigned_number(argv[4]);
            require(count > 0 && count <= days.size(), "invalid replay interrupt day count");
            plan.stop_days = static_cast<unsigned>(count);
        } else require(argc == 3, "invalid campaign option");
        Config first(plan.days.front(), ScoreMode::fast);
        auto result = run_fast(clock, std::move(plan), std::move(first));
        result["schema_version"] = "szse344-driver-campaign-result-v1";
        std::cout << result.dump() << '\n';
        return 0;
    }
    require(command == "run" || command == "verify", "unknown driver command");
    std::optional<ScoreMode> mode;
    Hooks hooks;
    std::string attempt;
    for (int i = 3; i < argc; ++i) {
        const std::string_view arg = argv[i];
        if (arg == "--mode" && i + 1 < argc && !mode) mode = score_mode(argv[++i]);
        else if (command == "verify") throw std::invalid_argument("verify accepts only a configuration and mode");
        else if (arg == "--stop-after-commit") hooks.stop_commit = true;
        else if (arg == "--attempt" && i + 1 < argc) attempt = argv[++i];
        else if ((arg == "--stop-after-stock" || arg == "--stop-after-source") && i + 1 < argc) {
            const auto count = unsigned_number(argv[++i]);
            require(count > 0 && count <= std::numeric_limits<unsigned>::max(), "invalid replay interrupt count");
            if (arg == "--stop-after-stock") hooks.stop_stocks = static_cast<unsigned>(count);
            else hooks.stop_sources = static_cast<unsigned>(count);
        } else throw std::invalid_argument("invalid driver option");
    }
    const auto path = utf8_path(argv[2]);
    Config cfg(path, mode);
    if (cfg.fast) {
        if (command == "verify") {
            auto storage = make_store(cfg);
            const auto receipt = load_fast_commit(cfg, *storage);
            require(receipt.has_value(), "no verified production-fast day COMMIT");
            std::cout << receipt->dump() << '\n';
            return 0;
        }
        require(!cfg.live || !cfg.unreferenced, "live unreferenced days require campaign");
        require(!hooks.stop_sources && hooks.stop_stocks <= cfg.plan.codes.size(), "invalid fast replay interrupt");
        Campaign plan;
        plan.days = {path};
        plan.attempt = std::move(attempt);
        plan.stop_days = hooks.stop_commit;
        plan.stop_stocks = hooks.stop_stocks;
        const auto result = run_fast(clock, std::move(plan), std::move(cfg));
        auto day = result.at("days").at(0);
        day["metrics"] = result.at("metrics");
        std::cout << day.dump() << '\n';
        return 0;
    }
    auto storage = make_store(cfg);
    pub::ReceiptStore store(*storage, cfg.artifact_root, cfg.run.value("key_prefix", std::string{}), cfg.identity, cfg.manifest);
    if (command == "verify") {
        require(store.read_json("run_identity.json") == cfg.identity, "durable run identity differs");
        const auto receipt = store.load(cfg.plan.date, "model328");
        require(receipt.has_value(), "no fully verified model328 day receipt");
        std::cout << Json{{"complete", true}, {"day_receipt_sha256", receipt->sha256},
                          {"receipt", receipt->document}}.dump() << '\n';
        return 0;
    }
    (void)scope_observation(cfg.live);
    check_attempt(attempt);
    require(hooks.stop_stocks <= cfg.plan.codes.size() && hooks.stop_sources <= 4, "invalid replay interrupt count");
    require(!cfg.live || !(hooks.stop_stocks || hooks.stop_sources || hooks.stop_commit),
            "interrupt injection is only enabled for offline replay");
    // Share the A3 advisory lock implementation. It also serializes the
    // offline entry point and two commands using the same hot run directory.
    const auto lock = guard::Lock(cfg.scratch / ".szse344-driver.lock");
    const auto result = Day(cfg, store, clock, hooks, std::move(attempt)).run();
    std::cout << result.dump() << '\n';
    return 0;
}
}  // namespace
}  // namespace b2

int driver_main(int argc, char** argv) {
    try { return b2::run(argc, argv); }
    catch (const b2::Interrupted& error) {
        std::cerr << error.what() << '\n';
        return 75;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
    std::vector<std::string> args;
    for (int i = 0; i < argc; ++i) args.push_back(b2::path_text(b2::fs::path(argv[i])));
    std::vector<char*> pointers;
    for (auto& arg : args) pointers.push_back(arg.data());
    return driver_main(argc, pointers.data());
}
#else
int main(int argc, char** argv) { return driver_main(argc, argv); }
#endif
