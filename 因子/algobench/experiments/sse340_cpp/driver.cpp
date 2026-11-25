#include "driver.hpp"
#include "build_data.hpp"
#include "contract.hpp"
#include "opening_cancel_phase.hpp"
#include "opening_scope.hpp"
#include "sse_opening_depth.hpp"
#include "sse_page_envelope.hpp"

#include <algorithm>
#include <charconv>
#include <csignal>
#include <cstdlib>
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <mutex>
#include <regex>
#include <sys/file.h>
#include <sys/resource.h>
#include <thread>
#include <unistd.h>

namespace sse340::driver {
namespace {

constexpr std::string_view scope_sha = "4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666";
constexpr std::uint64_t scope_memory = 100 * gib;

std::string environment(const char* name) {
    const char* value = std::getenv(name);
    return value ? value : "";
}

std::uint64_t number(std::string_view text) {
    std::uint64_t value = 0;
    const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), value);
    require(error == std::errc{} && end == text.data() + text.size(), "invalid unsigned resource value");
    return value;
}

std::uint64_t limit(const Json& object, const char* key, std::uint64_t fallback,
    std::uint64_t minimum, std::uint64_t maximum) {
    const auto value = object.value(key, fallback);
    require(value >= minimum && value <= maximum, std::string("resource bound differs: ") + key);
    return value;
}

double process_cpu_seconds() {
    const auto read = [](int who) {
        rusage usage{};
        if (getrusage(who, &usage)) throw std::system_error(errno, std::generic_category(), "read CPU work");
        return usage.ru_utime.tv_sec + usage.ru_stime.tv_sec +
            1e-6 * (usage.ru_utime.tv_usec + usage.ru_stime.tv_usec);
    };
    return read(RUSAGE_SELF) + read(RUSAGE_CHILDREN);
}

Json manifest(const Json& scope, Columns& columns) {
    require(scope.at("content_sha256") == scope_sha && scope.at("exchange") == "XSHG", "unexpected SSE v3 feature scope");
    auto& order = columns["factors"];
    columns["old"].assign(opening_old_columns.begin(), opening_old_columns.end());
    for (const auto side : {"buy", "sell"}) {
        const auto names = cancel_phase_columns(side);
        columns["cancel_" + std::string(side)].assign(names.begin(), names.end());
    }
    for (const auto name : depth_columns)
        for (const auto side : {"_buy", "_sell"})
            columns["depth"].push_back(std::string(name) + side);
    Json features = Json::array();
    const auto add = [&](const std::string& source, auto first, auto last) {
        for (; first != last; ++first) {
            features.push_back({{"source", source}, {"original_column", *first}, {"model_column", *first}});
            order.push_back(*first);
        }
    };
    const auto& old = columns.at("old");
    add("old", old.begin(), old.begin() + old_before_auxiliary);
    for (const auto source : {"cancel_buy", "cancel_sell", "depth"}) {
        const auto& names = columns.at(source);
        add(source, names.begin(), names.end());
    }
    add("old", old.begin() + old_before_auxiliary, old.end());
    require(order.size() == 340 && scope.at("columns") == order, "compiled factor names differ from the frozen v3 scope");
    return {{"schema_version", "sse340-four-source-v1"}, {"content_sha256", scope_sha}, {"features", features}};
}

bool disjoint(const fs::path& left, const fs::path& right) {
    auto [a, b] = std::mismatch(left.begin(), left.end(), right.begin(), right.end());
    return a != left.end() && b != right.end();
}

void check_plan(const ds::Plan& plan) {
    const std::set<std::string> common{"seq", "channel_no", "code", "qty", "data_time", "side"};
    const std::map<std::string, std::set<std::string>, std::less<>> extra{
        {"order", {"order_id", "ord_type", "price"}}, {"trade", {"bid_id", "ask_id", "price"}}, {"cancel", {"order_id"}}
    };
    require(plan.tables.size() == extra.size(), "SSE opening requires exactly three A1 tables");
    const auto cutoff = plan.date + " 09:35:00";
    require(!plan.upper_bound || *plan.upper_bound == cutoff, "A1 upper bound must equal the opening cutoff");
    std::set<std::string> tables;
    for (const auto& table : plan.tables) {
        auto columns = common;
        const auto& fields = extra.at(table.name);
        columns.insert(fields.begin(), fields.end());
        auto actual = std::set<std::string>(table.columns.begin(), table.columns.end());
        require(actual.size() == table.columns.size() && tables.insert(table.name).second,
            "duplicate A1 table or column");
        actual.erase("received_time");
        require(columns == actual, "A1 projection differs for " + table.name);
        require(plan.upper_bound || !table.intervals.empty(), "opening A1 query requires a cutoff");
        for (const auto& interval : table.intervals)
            require(interval.at("end_exclusive").get<std::string>() <= cutoff, "A1 interval exceeds the opening cutoff");
    }
}

struct Config {
    explicit Config(const fs::path& path);
    fs::path directory, input_directory, scratch, artifacts, probe, runtime, merger;
    Json input, store_config, identity, feature_manifest, reference = nullptr;
    ds::Plan plan;
    ds::Options extraction;
    Columns columns;
    bool live;
    unsigned initial, final;
    std::uint64_t compute_bytes, bytes_per_row, heavy_rows, batch_rows;
    std::string prefix;
};

Config::Config(const fs::path& path) : directory(fs::absolute(path).parent_path()) {
    const auto run = Json::parse(read_bytes(path, 8 * mib));
    require(run.at("schema_version") == "sse340-driver-day-v1", "unknown Shanghai day schema");
    const auto mode = run.at("mode").get<std::string>();
    require(mode == "replay" || mode == "doris", "expected replay or doris mode");
    live = mode == "doris";
    input_directory = resolve(directory, run.at("input"), "path").parent_path();
    input = signed_json(directory, run.at("input"));
    plan = ds::Plan::from_json(input.at("plan"));
    require(run.at("date") == plan.date && !plan.codes.empty(), "run date or pool differs from the A1 plan");
    check_plan(plan);
    const auto& stock_config = input.at("stocks");
    require(stock_config.is_object() && stock_config.size() == plan.codes.size(), "signed phase/channel pool differs");
    for (const auto& code : plan.codes) {
        const auto& stock = stock_config.at(code);
        const auto phase = stock.at("phase");
        require(equity_code(code) && stock.at("channel").is_number_integer() && stock.at("channel") >= 1 &&
            stock.at("channel") <= 6 && (phase == "continuous" || phase == "excluded" || phase == "missing"),
            "invalid signed SSE stock configuration: " + code);
        require(!stock.contains("graph_budget_bytes"), "configure graph budgets under run.resources.graph_overrides");
        if (stock.contains("input_sha256")) {
            const auto sha = stock.at("input_sha256").get<std::string>();
            ds::verify_sha256(sha, sha);
        }
    }
    const auto& options = run.value("resources", Json::object());
    extraction.query_workers = limit(options, "query_workers", 2, 1, 2);
    extraction.page_bytes = limit(options, "page_bytes", 768 * mib, 8 * mib, 4 * gib);
    extraction.pandas_infer_string = input.value("pandas_infer_string", false);
    initial = limit(options, "initial_workers", 12, 1, 15 - extraction.query_workers - (extraction.query_workers > 1));
    final = limit(options, "final_workers", 16, initial, 16);
    compute_bytes = limit(options, "compute_bytes", 80 * gib, stream_fixed_bytes, 90 * gib);
    bytes_per_row = limit(options, "bytes_per_input_row", 8192, 4096, 1'000'000);
    heavy_rows = limit(options, "heavy_rows", 80'000, 0, max_stock_rows);
    batch_rows = limit(options, "batch_rows", 65'536, 1, 65'536);
    const auto extract_bound = 2 * extraction.page_bytes + extraction.query_workers * (ds::hard_bytes * 3ULL);
    require(compute_bytes + extract_bound + 6 * gib <= scope_memory, "combined stock, clock and A1 reservations exceed 100 GiB");
    const auto overrides = options.value("graph_overrides", Json::object());
    require(overrides.is_object(), "graph_overrides must be a code-to-bytes object");
    for (const auto& [code, graph] : overrides.items()) {
        require(stock_config.contains(code) && graph.is_number_unsigned() && graph <= max_graph_bytes,
            "invalid per-stock graph budget: " + code);
        input["stocks"][code]["graph_budget_bytes"] = graph;
    }
    require(run.at("scope").at("sha256") == SSE340_SCOPE_BYTES_SHA, "unexpected v3 scope byte signature");
    feature_manifest = manifest(signed_json(directory, run.at("scope")), columns);
    probe = signed_path(directory, run.at("probe"));
    merger = signed_path(directory, run.at("merger"));
    const auto& dependencies = run.at("probe").at("dependencies");
    require(dependencies.is_array() && !dependencies.empty(), "bind the probe's dependent scorer bytes");
    for (const auto& entry : dependencies) (void)signed_path(directory, entry);
    require(run.at("runtime").at("sha256") == frozen_runtime_sha256, "day driver requires the frozen 601-day runtime");
    runtime = signed_path(directory, run.at("runtime"));
    scratch = resolve(directory, run, "scratch_root");
    artifacts = resolve(directory, run, "artifact_root");
    require(disjoint(scratch, artifacts), "scratch and durable artifacts overlap");
    store_config = run.at("store");
    prefix = store_config.value("prefix", plan.date);
    require(!prefix.empty(), "empty publication prefix");
    if (live) {
        require(store_config.at("backend") == "s3" && input.contains("resource_ledger") && input.at("clocks").size() == 6 &&
            !plan.l1_trade_counts.empty() && plan.l1_trade_counts.size() == plan.codes.size(),
            "live run requires S3, account resource ledger, six signed clocks and full L1 workload coverage");
    }
    if (run.contains("reference")) {
        reference = signed_json(directory, run.at("reference"));
        for (const auto& code : plan.codes) (void)reference.at(code).at("factors");
    }
    identity = {{"schema_version", "sse340-native-day-v1"}, {"canonical_dates", Json::array({plan.date})},
        {"priority_dates", run.value("priority_date", false) ? Json::array({plan.date}) : Json::array()},
        {"stock_keys_sha256", {{plan.date, digest(plan.codes)}}}, {"model_columns", columns.at("factors")},
        {"acceptance_scope", reference.is_null() ? (live ? "native_day" : "offline_replay") : "signed_reference"},
        {"scientific_identity", {{"scope_sha256", scope_sha}, {"runtime_sha256", frozen_runtime_sha256}}},
        {"execution", {{"revision", guard_revision}, {"mode", mode}, {"resources", options},
            {"driver_sha256", pub::hash_file("/proc/self/exe").sha256},
            {"probe_sha256", run.at("probe").at("sha256")}, {"probe_dependencies", dependencies},
            {"merger_sha256", run.at("merger").at("sha256")}, {"input_sha256", run.at("input").at("sha256")},
            {"reference_sha256", run.contains("reference") ? run.at("reference").at("sha256") : Json(nullptr)}}}};
}

std::unique_ptr<pub::ObjectStore> storage(const Config& cfg) {
    const auto& store = cfg.store_config;
    if (store.at("backend") == "file") {
        const auto root = resolve(cfg.directory, store, "root");
        require(disjoint(root, cfg.scratch), "object store overlaps scratch");
        return pub::file_store(root);
    }
    require(store.at("backend") == "s3", "unknown object store backend");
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
    if (!live) return {{"status", "offline"}};
    std::ifstream groups("/proc/self/cgroup");
    std::string entry;
    while (std::getline(groups, entry) && !entry.starts_with("0::")) {}
    require(entry.starts_with("0::/") && !environment("SIRUI_TRADING_EVENT_LOGS").empty(),
        "live run requires the A3 guard scope");
    const auto scope = fs::path("/sys/fs/cgroup") / entry.substr(4);
    require(scope.filename().string().starts_with("guard-") && scope.extension() == ".scope", "A3 scope naming differs");
    const auto read = [&](const char* name) {
        std::string value;
        std::ifstream(scope / name) >> value;
        return number(value);
    };
    const auto memory = read("memory.max"), swap = read("memory.swap.max");
    std::uint64_t quota = 0, period = 0;
    std::ifstream(scope / "cpu.max") >> quota >> period;
    require(period && quota / period == 16 && quota % period == 0 && memory == scope_memory && !swap,
        "A3 must provide 16 cores, 100 GiB and zero swap");
    return {{"status", "guarded"}, {"cpu_cores", 16}, {"memory_max_bytes", memory},
        {"memory_swap_max_bytes", swap}, {"memory_peak_bytes", read("memory.peak")}};
}

struct DayClock {
    const std::vector<fs::path> journals = guard::inherited_journals();
    const double cpu_start = process_cpu_seconds();
    const double start = guard::active_clock(journals);
    double elapsed() const { return std::max(1e-9, guard::active_clock(journals) - start); }
    double cpu() const { return process_cpu_seconds() - cpu_start; }
};

struct Hooks {
    unsigned stock = 0, source = 0;
    bool commit = false;
};

class Interrupted : public std::runtime_error {
    using std::runtime_error::runtime_error;
};

class DayLock {
public:
    explicit DayLock(const fs::path& path) : fd_(open(path.c_str(), O_CREAT | O_CLOEXEC | O_RDWR, 0600)) {
        if (fd_ < 0) throw std::system_error(errno, std::generic_category(), "open SSE day lock");
        if (flock(fd_, LOCK_EX | LOCK_NB)) {
            const auto error = errno;
            close(fd_);
            throw std::system_error(error, std::generic_category(), "acquire SSE day lock");
        }
    }
    ~DayLock() { close(fd_); }
    DayLock(const DayLock&) = delete;
    DayLock& operator=(const DayLock&) = delete;
private:
    int fd_;
};

class Day {
public:
    Day(const Config& config, pub::ReceiptStore& receipts, const DayClock& timer, Hooks interrupts, std::string label)
        : cfg(config), store(receipts), clock(timer), hooks(interrupts), attempt(std::move(label)), date(cfg.plan.date),
          window(midnight(date)), stage(cfg.scratch / store.identity_sha256() / date) {}
    Json run();
    Json verify();

private:
    const Json& binding(const std::string& code) const { return cfg.input.at("stocks").at(code); }
    fs::path checkpoint(const std::string& code) const { return stage / "stocks" / (code + ".json"); }
    void compare(const std::string& code, const Json& stock) const;
    void load_checkpoints();
    Json score();
    void publish(const std::string& source, const Json& telemetry);
    Json result(const pub::AcceptedReceipt& accepted, bool resumed) const;

    const Config& cfg;
    pub::ReceiptStore& store;
    const DayClock& clock;
    const Hooks hooks;
    const std::string attempt, date;
    const Window window;
    const fs::path stage;
    std::map<std::string, Json> stocks;
    std::size_t reused = 0;
};

void Day::compare(const std::string& code, const Json& stock) const {
    if (binding(code).contains("input_sha256"))
        ds::verify_sha256(stock.at("input_sha256").get<std::string>(), binding(code).at("input_sha256").get<std::string>());
    const auto& result = stock.at("result");
    if (!cfg.reference.is_null()) {
        const auto& expected = cfg.reference.at(code);
        require(result.at("factors") == expected.at("factors"), date + "/" + code + " factor SHA-256 differs");
        const auto& audit = result.at("verification");
        const auto expected_content = expected.value("content_sha256", Json(nullptr));
        require((audit.is_null() ? Json(nullptr) : audit.at("content_sha256")) == expected_content,
            date + "/" + code + " order audit SHA-256 differs");
    }
}

void Day::load_checkpoints() {
    for (const auto& code : cfg.plan.codes) {
        const auto path = checkpoint(code);
        if (!fs::exists(path)) continue;
        const auto saved = Json::parse(read_bytes(path, 2 * mib));
        const auto& stock = saved.at("stock");
        require(saved.at("run_identity_sha256") == store.identity_sha256() && saved.at("sha256") == digest(stock) &&
            stock.at("code") == code && stock.at("date") == date, "stock checkpoint identity differs: " + code);
        compare(code, stock);
        stocks.emplace(code, stock);
    }
    reused = stocks.size();
}

Json Day::score() {
    if (stocks.size() == cfg.plan.codes.size()) return {{"newly_scored", 0}, {"reused", reused}};
    ds::Fetch fetch;
    if (cfg.live) {
        const auto client = signed_path(cfg.input_directory, cfg.input.at("prepared_mysql"));
        const auto calendar = signed_path(cfg.input_directory, cfg.input.at("trading_calendar"));
        fetch = ds::doris_source(calendar, cfg.extraction.query_workers, client);
    } else {
        std::map<std::string, fs::path> sources;
        for (const auto& table : cfg.plan.tables)
            sources.emplace(table.name, signed_path(cfg.input_directory, cfg.input.at("replay_tables").at(table.name)));
        fetch = ds::replay_source(sources);
    }
    std::optional<ds::ResourceLedger> ledger;
    std::optional<ds::ResourceLedger::Lease> initial_lease, final_lease;
    if (cfg.input.contains("resource_ledger")) {
        const auto& config = cfg.input.at("resource_ledger");
        ledger.emplace(resolve(cfg.input_directory, config, "path"), config.at("workers").get<unsigned>(),
            config.at("memory_bytes").get<std::uint64_t>());
        initial_lease = ledger->try_acquire(cfg.initial + 1, cfg.compute_bytes + 6 * gib, "sse340-probe");
        require(initial_lease.has_value(), "account ledger rejected the opening scorer");
    }
    const auto clock_started = clock.elapsed();
    const auto cpu_started = clock.cpu();
    const auto channels = read_clocks(cfg.input_directory, cfg.input.at("clocks"), date);
    const auto clock_load_seconds = clock.elapsed() - clock_started;
    ds::Plan remaining = cfg.plan;
    std::erase_if(remaining.codes, [&](const auto& code) { return stocks.contains(code); });
    std::erase_if(remaining.priority, [&](const auto& code) { return stocks.contains(code); });
    Probe probe(cfg.probe, {"opening-stock-stream", cfg.runtime.string(), std::to_string(cfg.initial),
        std::to_string(cfg.final), std::to_string(cfg.compute_bytes), std::to_string(cfg.bytes_per_row),
        std::to_string(cfg.heavy_rows)});
    std::mutex lock;
    std::map<std::uint64_t, Json> pending;
    std::uint64_t submitted = 0, complete = 0;
    std::exception_ptr receiver_error, extraction_error;
    std::jthread receiver([&] {
        try {
            StreamHeader reply;
            StreamTimings timings;
            std::string payload;
            while (probe.receive(reply, timings, payload)) {
                if (reply[1] == 2) throw std::runtime_error("probe rejected framing: " + payload);
                Json stock;
                {
                    const std::lock_guard guard(lock);
                    auto job = pending.extract(reply[0]);
                    require(!job.empty(), "unknown or duplicate native response ordinal");
                    stock = std::move(job.mapped());
                }
                const auto code = stock.at("code").get<std::string>();
                if (reply[1]) throw std::runtime_error(date + "/" + code + " native scorer: " + payload);
                stock["result"] = decode_stock(payload, cfg.columns, code, window, stock.at("channel"),
                    stock.at("clock_source_sha256"));
                for (std::size_t i = 0; i < timings.size(); ++i) stock["timing"][stream_metrics[i]] = timings[i];
                stock["timing"]["native_ns"] = reply[3];
                stock["timing"]["response_seconds"] = clock.elapsed();
                compare(code, stock);
                const Json saved{{"run_identity_sha256", store.identity_sha256()}, {"sha256", digest(stock)}, {"stock", stock}};
                pub::durable_bytes(checkpoint(code), saved.dump() + "\n");
                require(stocks.emplace(code, std::move(stock)).second, "duplicate native stock outcome");
                if (++complete == hooks.stock) throw Interrupted("stopped after durable stock checkpoint");
            }
        } catch (...) {
            receiver_error = std::current_exception();
            probe.stop();
        }
    });
    ds::Metrics extraction;
    double drained_at = 0.0;
    try {
        extraction = ds::stream(remaining, fetch, [&](ds::Stock stock) {
            const auto& item = binding(stock.code);
            const auto channel = item.at("channel").get<Integer>();
            const auto phase = item.at("phase").get<std::string>();
            const auto& axis = channels.at(channel);
            const auto graph = item.value("graph_budget_bytes", std::uint64_t{});
            const auto started = std::chrono::steady_clock::now();
            std::uint64_t rows = 0;
            for (const auto& [name, table] : stock.tables) {
                (void)name;
                rows += table.table->num_rows();
            }
            require(rows <= max_stock_rows && stream_fixed_bytes + (graph ? graph : default_graph_bytes) +
                rows * cfg.bytes_per_row <= cfg.compute_bytes, "raw stock exceeds memory admission: " + stock.code);
            const auto raw_sha = ds::identities_sha256(ds::input_identities(stock, cfg.extraction.pandas_infer_string));
            if (item.contains("input_sha256")) ds::verify_sha256(raw_sha, item.at("input_sha256").get<std::string>());
            const auto pages = encode_stock(stock, window, axis, phase, cfg.batch_rows);
            const auto encode = std::chrono::duration_cast<std::chrono::nanoseconds>(
                std::chrono::steady_clock::now() - started).count();
            Json job{{"date", date}, {"code", stock.code}, {"channel", channel}, {"phase", phase},
                {"clock_source_sha256", axis.source_sha}, {"input_sha256", raw_sha},
                {"raw_rows", rows}, {"graph_budget_bytes", graph ? graph : default_graph_bytes},
                {"payload_bytes", pages.size}, {"timing", {{"input_identity_and_packet_ns", encode}}}};
            {
                const std::lock_guard guard(lock);
                pending.emplace(submitted, std::move(job));
            }
            probe.send({submitted++, rows, graph, pages.size}, pages);
        }, cfg.extraction, ledger ? &*ledger : nullptr);
        if (ledger && cfg.final > cfg.initial + 1) {
            final_lease = ledger->try_acquire(cfg.final - cfg.initial - 1, 0, "sse340-probe-drain");
            require(final_lease.has_value(), "account ledger rejected final scorer workers");
        }
        drained_at = clock.elapsed();
    } catch (...) {
        extraction_error = std::current_exception();
        probe.stop();
    }
    probe.close_input();
    receiver.join();
    const auto status = probe.wait();
    if (receiver_error) std::rethrow_exception(receiver_error);
    if (extraction_error) std::rethrow_exception(extraction_error);
    require(status == 0 && pending.empty() && stocks.size() == cfg.plan.codes.size() && extraction.stocks == submitted,
        "native scorer or A1 returned an incomplete pool");
    const auto seconds = clock.elapsed() - clock_started;
    const auto cpu = clock.cpu() - cpu_started;
    return {{"queries", extraction.json()}, {"clock_load_seconds", clock_load_seconds},
        {"extract_finished_seconds", drained_at}, {"scoring_interval_seconds", seconds}, {"newly_scored", complete},
        {"reused", reused}, {"initial_workers", cfg.initial}, {"final_workers", cfg.final},
        {"extraction_and_scoring_cpu_seconds", cpu}, {"extraction_and_scoring_effective_cores", cpu / seconds}};
}

void Day::publish(const std::string& source, const Json& telemetry) {
    const auto panel = stage / (source + ".parquet");
    const auto audit = stage / (source + "-audit.parquet");
    const auto& factors = store.columns(source);
    write_parquet(panel, date, cfg.plan.codes, stocks, source, factors, false);
    write_parquet(audit, date, cfg.plan.codes, stocks, source, factors, true);
    Json acceptance{{"scope", cfg.identity.at("acceptance_scope")}, {"panels_exact", !cfg.reference.is_null()},
        {"comparison", {{"rows", stocks.size()}, {"columns", factors.size()},
            {"difference", cfg.reference.is_null() ? Json(nullptr) : Json::object()}}}};
    store.state(date, source, "running", attempt);
    store.state(date, source, "computed", attempt);
    auto receipt = pub::publish_source(store, {date, source, attempt, panel, audit, stocks.size(),
        acceptance, telemetry, scope_observation(cfg.live)});
    store.accept(receipt);
}

Json Day::result(const pub::AcceptedReceipt& accepted, bool resumed) const {
    return {{"complete", true}, {"date", date}, {"rows", cfg.plan.codes.size()}, {"factor_columns", 340},
        {"run_identity_sha256", store.identity_sha256()}, {"day_receipt_sha256", accepted.sha256},
        {"source_receipts", accepted.document.at("source_receipts")}, {"verified_artifacts", accepted.document.at("artifacts")},
        {"reused_stock_checkpoints", reused}, {"scored_stocks", stocks.size() - reused}, {"resumed", resumed},
        {"signed_reference_comparison", !cfg.reference.is_null()},
        {"complete_business_timing", accepted.document.at("complete_business_timing")},
        {"run_profile", accepted.document.at("run_profile")},
        {"business_wall_seconds", accepted.document.at("business_wall_seconds")}};
}

Json Day::verify() {
    const auto receipt = store.load(date, "model328");
    require(receipt.has_value(), "there is no accepted day with durable completion timing");
    return result(*receipt, true);
}

Json Day::run() {
    (void)scope_observation(cfg.live);
    fs::create_directories(stage / "stocks");
    const DayLock run_lock(stage / "day.lock");
    store.write_json("run_identity.json", cfg.identity);
    const auto merged = store.recover(date, "model328");
    if (merged.state == pub::RecoveryState::accepted) return result(*merged.receipt, true);
    if (merged.state == pub::RecoveryState::timing_pending) {
        store.finish_day(date, 0.0, clock.elapsed(), false);
        return verify();
    }
    bool resumed = merged.state == pub::RecoveryState::in_progress;
    Json publishing = Json::object();
    const auto check_attempt = [&](const pub::Recovery& recovery) {
        if (recovery.state == pub::RecoveryState::in_progress) {
            resumed = true;
            require(recovery.last_state && recovery.last_state->at("attempt") != attempt,
                "resume an interrupted publication with a new --attempt");
        }
    };
    check_attempt(merged);
    std::vector<std::string> missing;
    for (const auto source : pub::four_sources) {
        const auto recovery = store.recover(date, source);
        check_attempt(recovery);
        if (recovery.state == pub::RecoveryState::accepted) resumed = true;
        else missing.emplace_back(source);
    }
    if (!missing.empty()) {
        load_checkpoints();
        resumed |= reused != 0;
        auto telemetry = score();
        telemetry["date"] = date;
        telemetry["stocks"] = Json::object();
        for (const auto& [code, stock] : stocks) {
            auto copy = stock;
            copy.erase("result");
            copy["matching"] = stock.at("result").at("matching");
            copy["input_audit"] = stock.at("result").at("audit");
            telemetry["stocks"][code] = std::move(copy);
        }
        for (std::size_t i = 0; i < missing.size(); ++i) {
            const auto started = clock.elapsed();
            publish(missing[i], missing[i] == "old" ? telemetry : Json{{"date", date}, {"telemetry_source", "old"}});
            publishing[missing[i]] = clock.elapsed() - started;
            if (i + 1 == hooks.source) throw Interrupted("stopped after durable source COMMIT");
        }
    }
    const auto merge_started = clock.elapsed();
    store.state(date, "model328", "running", attempt);
    auto receipt = pub::merge_factor_sources(store, {date, attempt, cfg.plan.codes, cfg.scratch,
        cfg.merger, clock.elapsed(), scope_observation(cfg.live), std::nullopt, true});
    receipt["timing_scope"] = "first source work through independently verified 340-column durable day COMMIT";
    receipt["run_profile"] = {{"source_publish_seconds", publishing}, {"merge_publish_seconds", clock.elapsed() - merge_started},
        {"cpu_seconds_before_day_commit", clock.cpu()}, {"resumed_attempt", resumed}};
    store.accept(receipt);
    if (hooks.commit) throw Interrupted("stopped after durable day COMMIT before timing");
    store.finish_day(date, clock.start, clock.start + clock.elapsed(), !resumed);
    return result(store.load(date, "model328").value(), resumed);
}

int run(int argc, char** argv) {
    require(argc >= 3, "usage: sse340_driver run|verify CONFIG [--attempt NAME] [--stop-after-stock N|--stop-after-source N|--stop-before-timing]");
    const std::string_view command(argv[1]);
    require(command == "run" || command == "verify", "unknown SSE driver command");
    const DayClock clock;
    const Config cfg(argv[2]);
    Hooks hooks;
    std::string attempt;
    for (int i = 3; i < argc; ++i) {
        const std::string_view arg(argv[i]);
        if (arg == "--stop-before-timing") hooks.commit = true;
        else {
            require(i + 1 < argc, "missing SSE driver option argument");
            const std::string_view value(argv[++i]);
            if (arg == "--attempt") attempt = value;
            else if (arg == "--stop-after-stock") {
                const auto count = number(value);
                require(count >= 1 && count <= cfg.plan.codes.size(), "invalid test stock interruption count");
                hooks.stock = count;
            } else if (arg == "--stop-after-source") {
                const auto count = number(value);
                require(count >= 1 && count <= 4, "invalid test source interruption count");
                hooks.source = count;
            } else throw std::invalid_argument("unknown SSE driver option");
        }
    }
    if (command == "run") {
        require(std::regex_match(attempt, std::regex("[A-Za-z0-9][A-Za-z0-9._-]{0,119}")), "invalid publication attempt");
        require(!cfg.live || (!hooks.stock && !hooks.source && !hooks.commit), "interruption hooks are offline-only");
    } else require(argc == 3, "verify consumes only the day configuration");
    auto objects = storage(cfg);
    pub::ReceiptStore store(*objects, cfg.artifacts, cfg.prefix, cfg.identity, cfg.feature_manifest);
    Day day(cfg, store, clock, hooks, attempt);
    std::cout << (command == "verify" ? day.verify() : day.run()).dump() << '\n';
    return 0;
}

}  // namespace
}  // namespace sse340::driver

int main(int argc, char** argv) {
    // An early native probe exit becomes an EPIPE on the feeder, which then
    // joins the reader and reports the original score or protocol rejection.
    std::signal(SIGPIPE, SIG_IGN);
    try {
        return sse340::driver::run(argc, argv);
    } catch (const sse340::driver::Interrupted& error) {
        std::cerr << "sse340_driver: " << error.what() << '\n';
        return 75;
    } catch (const std::exception& error) {
        std::cerr << "sse340_driver: " << error.what() << '\n';
        return 1;
    }
}
