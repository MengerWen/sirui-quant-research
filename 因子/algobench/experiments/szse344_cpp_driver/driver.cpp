#include "driver.hpp"
#include "contract.hpp"
#include "build_data.hpp"

#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iostream>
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

Json signed_json(const fs::path& root, const Json& binding) {
    const auto path = resolve(root, binding, "path");
    require(fs::is_regular_file(path) && fs::file_size(path) <= 64 * mib, "invalid signed configuration path");
    std::ifstream input(path, std::ios::binary);
    const std::string raw((std::istreambuf_iterator<char>(input)), {});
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
    fs::path directory, input_directory, probe, merger, scratch, artifact_root;
    Json run, input, manifest, option_vectors, reference, expected_inputs, identity;
    ds::Plan plan;
    ds::Options extraction;
    ds::EnvelopeFormat format;
    Columns columns;
    bool live;
    std::int64_t batch_rows;
    unsigned workers, final_workers;
    std::uint64_t compute_bytes, bytes_per_row;
    bool parallel_iceberg;

    explicit Config(const fs::path& path);
};

Config::Config(const fs::path& path) : directory(fs::absolute(path).parent_path()), run(read_json(path)) {
    require(run.at("schema_version") == "szse344-driver-day-v1", "unrecognized day configuration");
    const auto mode = run.at("mode").get<std::string>();
    require(mode == "doris" || mode == "replay", "expected doris or replay inputs");
    live = mode == "doris";
    input_directory = resolve(directory, run.at("input"), "path").parent_path();
    input = signed_json(directory, run.at("input"));
    plan = ds::Plan::from_json(input.at("plan"));
    require(plan.date == run.at("date") && !plan.codes.empty(), "day and input plan differ");
    require(plan.tables.size() == raw_columns.size(), "the opening plan requires exactly three tables");
    for (const auto& table : plan.tables)
        require(raw_columns.at(table.name) == table.columns, "frozen raw column order differs for " + table.name);
    for (const auto& code : plan.codes)
        require(code.size() == 6 && (code.starts_with("0") || code.starts_with("3")), "non-Shenzhen A-share stock");
    expected_inputs = input.at("expected_input_sha256");
    check_code_map(expected_inputs, plan.codes, "input signature");
    for (const auto& code : plan.codes) {
        const auto sha = expected_inputs.at(code).get<std::string>();
        ds::verify_sha256(sha, sha);
    }
    format = ds::EnvelopeFormat::szpages3;
    const auto encoding = input.value("format", std::string("SZPAGES3"));
    if (encoding == "SZPAGES1") format = ds::EnvelopeFormat::szpages1;
    else if (encoding == "SZPAGES2") format = ds::EnvelopeFormat::szpages2;
    else require(encoding == "SZPAGES3", "unsupported Shenzhen stock envelope");
    batch_rows = limit<std::int64_t>(input, "batch_rows", 65536, 1, 65536);
    extraction.query_workers = limit<unsigned>(input, "query_workers", 2, 1, 3);
    extraction.page_bytes = limit<std::uint64_t>(input, "page_bytes", 768 * mib, mib, 4 * gib);
    extraction.pandas_infer_string = input.value("pandas_infer_string", false);
    const auto& resources = run.at("resources");
    const unsigned extraction_threads = extraction.query_workers + unsigned(extraction.query_workers > 1);
    // Reserve one additional thread for packet encoding/decoding and bookkeeping.
    workers = limit<unsigned>(resources, "workers", std::min(12U, 15 - extraction_threads), 1, 15 - extraction_threads);
    final_workers = limit<unsigned>(resources, "final_workers", 16, workers, 16);
    compute_bytes = limit<std::uint64_t>(resources, "compute_bytes", 80 * gib, 16 * mib, 90 * gib);
    bytes_per_row = limit<std::uint64_t>(resources, "bytes_per_input_row", 20000, 1024, 1000000);
    parallel_iceberg = resources.value("parallel_iceberg", false);
    require(compute_bytes + 2 * gib + 2 * extraction.page_bytes +
            extraction.query_workers * (ds::hard_bytes * 3ULL) <= 95 * gib, "combined extraction and probe reservations exceed scope");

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
                unsigned_number(args[26]) > 0 && unsigned_number(args[26]) <= 32 * gib &&
                unsigned_number(args[34]) > 0 && unsigned_number(args[34]) <= 16 * gib,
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
    if (run.contains("reference")) {
        reference = signed_json(directory, run.at("reference"));
        require(reference.at("schema_version") == "szse344-driver-reference-v1" && reference.at("date") == plan.date,
                "scientific reference identity differs");
        check_code_map(reference.at("stock_result_sha256"), plan.codes, "scientific results");
        for (const auto& code : plan.codes) {
            const auto sha = reference.at("stock_result_sha256").at(code).get<std::string>();
            ds::verify_sha256(sha, sha);
        }
    }

    probe = resolve(directory, run.at("probe"), "path");
    const auto probe_sha = run.at("probe").at("sha256").get<std::string>();
    ds::verify_sha256(pub::hash_file(probe).sha256, probe_sha);
    const auto dependencies = run.at("probe").value("dependencies", Json::array());
    require(dependencies.is_array(), "probe dependencies must be an array of signed files");
    for (const auto& dependency : dependencies) {
        const auto path = resolve(directory, dependency, "path");
        ds::verify_sha256(pub::hash_file(path).sha256, dependency.at("sha256").get<std::string>());
    }
    merger = resolve(directory, run, "merger");
    scratch = resolve(directory, run, "scratch_root");
    artifact_root = resolve(directory, run, "artifact_root");
    require(disjoint(scratch, artifact_root), "scratch and durable artifact paths overlap");
    if (live) {
        require(run.at("store").at("backend") == "s3" && input.contains("resource_ledger") &&
                input.contains("prepared_mysql_sha256") && !dependencies.empty() && !reference.is_null() &&
                parameter_binding.at("schema_version") == "frozen-replay-parameter-binding-corrected-344-v1" &&
                parameter_binding.at("runtime_content_sha256") == runtime_content &&
                !plan.l1_trade_counts.empty(),
                "live run requires S3, shared ledger, verified clients, L1 weights, frozen replay parameters and signed outputs");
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
            {"reference_sha256", run.contains("reference") ? run.at("reference").at("sha256") : Json(nullptr)},
            {"arrow_pages", true}, {"compact_stock_pages", format == ds::EnvelopeFormat::szpages3}}},
        {"acceptance_scope", live ? "signed_business_day" : "offline_replay"}};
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
    ds::verify_sha256(stock.at("input_tables_sha256").get<std::string>(),
                      cfg.expected_inputs.at(code).get<std::string>());
    require(ds::identities_sha256(stock.at("input_tables")) == stock.at("input_tables_sha256"),
            "checkpoint input table identity differs for " + code);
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
    ds::Fetch fetch;
    if (cfg.live) {
        const auto client = resolve(cfg.input_directory, input, "prepared_mysql");
        ds::verify_sha256(pub::hash_file(client).sha256, input.at("prepared_mysql_sha256").get<std::string>());
        fetch = ds::doris_source(resolve(cfg.input_directory, input, "trading_calendar"), cfg.extraction.query_workers, client);
    } else {
        std::map<std::string, fs::path> sources;
        for (const auto& [name, columns] : raw_columns) {
            (void)columns;
            sources.emplace(name, resolve(cfg.input_directory, input.at("replay_tables"), name.c_str()));
        }
        fetch = ds::replay_source(sources);
    }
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
    const auto channels = input.value("channel_rows", std::map<std::string, std::vector<ds::ChannelRow>>{});
    std::vector<std::string> args{"opening-stock-stream", std::to_string(cfg.workers),
                                  std::to_string(cfg.compute_bytes), std::to_string(cfg.final_workers)};
    if (cfg.parallel_iceberg) args.emplace_back("parallel-iceberg");
    Probe probe(cfg.probe, args);
    std::mutex jobs_lock;
    std::map<std::uint64_t, Json> jobs;
    std::uint64_t submitted = 0;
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
            const auto identities = ds::input_identities(stock, cfg.extraction.pandas_infer_string);
            const auto observed = ds::identities_sha256(identities);
            try { ds::verify_sha256(observed, cfg.expected_inputs.at(stock.code).get<std::string>()); }
            catch (const std::exception& error) { throw std::runtime_error(day + "/" + stock.code + " " + error.what()); }
            std::uint64_t rows = 0;
            for (const auto& table : identities) rows += table.at("rows").get<std::uint64_t>();
            require(rows <= cfg.compute_bytes / cfg.bytes_per_row, "stock input exceeds probe memory reservation");
            auto estimate = rows * cfg.bytes_per_row;
            auto options = cfg.option_vectors.at(stock.code).get<std::vector<std::string>>();
            const auto response_floor = unsigned_number(options[26]);
            const auto iceberg_floor = unsigned_number(options[34]);
            if (response_floor != 2 * gib || iceberg_floor != gib)
                estimate = std::max(estimate, std::max(response_floor, iceberg_floor) + 2 * gib);
            const auto usable = cfg.live ? (rows * cfg.bytes_per_row) * 3 / 4 : 0;
            const auto response = std::max(response_floor, std::min(usable, 32 * gib));
            const auto iceberg = std::max(iceberg_floor, std::min(usable, 16 * gib));
            options[26] = std::to_string(response);
            options[34] = std::to_string(iceberg);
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
            const auto channel_rows = channels.find(stock.code);
            const std::vector<ds::ChannelRow> empty;
            const auto& channel = channel_rows == channels.end() ? empty : channel_rows->second;
            // The frozen Python packet uses SZPAGES2 only when it has channel evidence.
            const auto format = cfg.format == ds::EnvelopeFormat::szpages2 && channel.empty()
                ? ds::EnvelopeFormat::szpages1 : cfg.format;
            const auto envelope = ds::opening_envelope(stock, format, channel, cfg.batch_rows);
            const auto reserved = std::max({16 * mib, estimate, envelope.size + parameters.size()});
            require(reserved <= cfg.compute_bytes, "stock exceeds probe memory reservation: " + stock.code);
            {
                const std::lock_guard lock(jobs_lock);
                jobs.emplace(submitted, Json{{"date", day}, {"code", stock.code}, {"input_tables", identities},
                    {"input_tables_sha256", observed}, {"raw_rows", rows}, {"payload_bytes", envelope.size},
                    {"response_budget_bytes", response}, {"iceberg_budget_bytes", iceberg}});
            }
            probe.send({submitted++, reserved, parameters.size(), envelope.size}, parameters, envelope);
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

int run(int argc, char** argv) {
    require(argc >= 3, "usage: szse344_driver run|verify|prepare-options|prepare-reference CONFIG.json [--attempt NAME]");
    const std::string command = argv[1];
    if (command == "prepare-options" || command == "prepare-reference") {
        require(argc == 3, "prepare command accepts only a configuration");
        const auto path = utf8_path(argv[2]);
        const auto result = command == "prepare-options" ? prepare_options(path) : prepare_reference(path);
        std::cout << pub::canonical_json(result) << '\n';
        return 0;
    }
    const DayClock clock;
    require(command == "run" || command == "verify", "unknown driver command");
    const Config cfg(utf8_path(argv[2]));
    auto storage = make_store(cfg);
    pub::ReceiptStore store(*storage, cfg.artifact_root, cfg.run.value("key_prefix", std::string{}), cfg.identity, cfg.manifest);
    if (command == "verify") {
        require(argc == 3, "verify accepts only a configuration");
        require(store.read_json("run_identity.json") == cfg.identity, "durable run identity differs");
        const auto receipt = store.load(cfg.plan.date, "model328");
        require(receipt.has_value(), "no fully verified model328 day receipt");
        std::cout << Json{{"complete", true}, {"day_receipt_sha256", receipt->sha256},
                          {"receipt", receipt->document}}.dump() << '\n';
        return 0;
    }
    (void)scope_observation(cfg.live);
    Hooks hooks;
    std::string attempt;
    for (int i = 3; i < argc; ++i) {
        const std::string_view arg = argv[i];
        if (arg == "--stop-after-commit") hooks.stop_commit = true;
        else if (arg == "--attempt" && i + 1 < argc) attempt = argv[++i];
        else if ((arg == "--stop-after-stock" || arg == "--stop-after-source") && i + 1 < argc) {
            const auto count = unsigned_number(argv[++i]);
            require(count > 0 && count <= (arg == "--stop-after-stock" ? cfg.plan.codes.size() : 4),
                    "invalid replay interrupt count");
            if (arg == "--stop-after-stock") hooks.stop_stocks = static_cast<unsigned>(count);
            else hooks.stop_sources = static_cast<unsigned>(count);
        } else throw std::invalid_argument("invalid driver option");
    }
    require(!attempt.empty() && attempt.size() <= 120 &&
            attempt.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789") != 0 &&
            attempt.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-") == attempt.npos,
            "run requires an alphanumeric publication attempt");
    require(!cfg.live || !(hooks.stop_stocks || hooks.stop_sources || hooks.stop_commit),
            "interrupt injection is only enabled for offline replay");
#ifdef __linux__
    std::signal(SIGPIPE, SIG_IGN);
#endif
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
