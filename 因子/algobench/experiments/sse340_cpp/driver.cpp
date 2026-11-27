#include "stage4a_pipeline.hpp"
#include "build_data.hpp"
#include "contract.hpp"
#include "opening_cancel_phase.hpp"
#include "opening_scope.hpp"
#include "opening_scored_orders.hpp"
#include "sse_priority_pool.hpp"
#include "opening_source_priority.hpp"
#include "sse_opening_depth.hpp"
#include "sse_page_envelope.hpp"

#include <algorithm>
#include <atomic>
#include <charconv>
#include <csignal>
#include <cstdlib>
#include <dlfcn.h>
#include <fcntl.h>
#include <fstream>
#include <future>
#include <iostream>
#include <mutex>
#include <numeric>
#include <regex>
#include <sys/file.h>
#include <sys/resource.h>
#include <thread>
#include <unistd.h>

extern "C" void scipy_openblas_set_num_threads64_(int);

namespace sse340::driver {
namespace {

constexpr std::string_view scope_sha = "4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666";
constexpr std::uint64_t scope_memory = 100 * gib;
constexpr std::uint64_t fast_memory_limit = 94 * gib;
// 频道发布共享作用域余量。每工位的峰值由 256 MiB NPZ、两份解码数组
// （每轴最多 1600 万个 int64）和编解码临时区限定。
constexpr unsigned clock_publication_workers = 3;
constexpr std::uint64_t async_clock_scratch_bound = clock_publication_workers * 1280 * mib + 128 * mib;
static_assert(fast_memory_limit + async_clock_scratch_bound <= scope_memory);

std::uint64_t fast_scoring_workspace(std::uint64_t graph_limit, std::uint64_t raw_rows) {
    // 覆盖每工位的响应缓存，以及随委托和撤单数线性增长的重报工作区。
    return std::min(graph_limit, 8 * mib + 2048 * raw_rows);
}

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

std::uint64_t process_peak_rss_bytes() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage)) throw std::system_error(errno, std::generic_category(), "read peak process RSS");
    return static_cast<std::uint64_t>(usage.ru_maxrss) * 1024;
}

Json manifest(const Json& scope, Columns& columns) {
    require(scope.at("content_sha256").get<std::string>() == scope_sha && scope.at("exchange").get<std::string>() == "XSHG", "unexpected SSE v3 feature scope");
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
    require(order.size() == 340 && scope.at("columns").get<std::vector<std::string>>() == order, "compiled factor names differ from the frozen v3 scope");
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
    explicit Config(const fs::path& path, std::optional<std::string_view> driver_mode = {}, bool campaign = false);
    fs::path directory, input_directory, scratch, artifacts, probe, runtime, merger;
    Json input, store_config, identity, feature_manifest, reference = nullptr;
    ds::Plan plan;
    ds::Codes score_codes;
    std::array<std::size_t, 7> channel_stocks{};
    std::map<std::string, Integer> clock_channels;
    ds::Options extraction;
    Columns columns;
    bool live, online, fast, subprocess, public_qv;
    std::string input_sha;
    std::uint64_t clock_memory, packet_memory = 0;
    unsigned initial, final;
    std::uint64_t compute_bytes, bytes_per_row, heavy_rows, batch_rows;
    std::string prefix;
};

Config::Config(const fs::path& path, std::optional<std::string_view> driver_mode, bool campaign)
    : directory(fs::absolute(path).parent_path()) {
    const auto run = Json::parse(read_bytes(path, 8 * mib));
    require(run.at("schema_version").get<std::string>() == "sse340-driver-day-v1", "unknown Shanghai day schema");
    const auto mode = run.at("mode").get<std::string>();
    require(mode == "replay" || mode == "doris", "expected replay or doris mode");
    live = mode == "doris";
    const auto selected = driver_mode ? std::string(*driver_mode) : run.value("driver_mode", std::string("audit"));
    require(selected == "audit" || selected == "production-fast", "unknown SSE driver mode");
    fast = selected == "production-fast";
    const auto transport = run.value("fast_transport", std::string("in-process"));
    require(!fast || transport == "in-process" || transport == "subprocess", "unknown SSE fast transport");
    subprocess = transport == "subprocess";
    const auto depth_mode = run.value("depth_mode", std::string("strict"));
    require(depth_mode == "strict" || depth_mode == "public_qv", "unknown SSE depth mode");
    public_qv = depth_mode == "public_qv";
    require(!public_qv || (fast && !subprocess), "public_qv requires the in-process production-fast scorer");
    input_directory = resolve(directory, run.at("input"), "path").parent_path();
    input = signed_json(directory, run.at("input"));
    input_sha = run.at("input").at("sha256").get<std::string>();
    online = input.contains("online_clock");
    require(online != input.contains("clocks"), "provide exactly one signed clock input mode");
    plan = ds::Plan::from_json(input.at("plan"));
    require(run.at("date").get<std::string>() == plan.date && !plan.codes.empty(), "run date or pool differs from the A1 plan");
    check_plan(plan);
    const auto& stock_config = input.at("stocks");
    require(stock_config.is_object() && !stock_config.empty() && stock_config.size() <= plan.codes.size(),
        "signed phase/channel pool differs");
    if (!online) require(stock_config.size() == plan.codes.size(), "presigned mode requires full scoring coverage");
    for (const auto& [code, stock] : stock_config.items()) {
        require(std::ranges::binary_search(plan.codes, code), "scoring stock lies outside signed A1 plan: " + code);
        score_codes.push_back(code);
        const auto phase = stock.at("phase").get<std::string>();
        require(equity_code(code) && stock.at("channel").is_number_integer() && stock.at("channel") >= 1 &&
            stock.at("channel") <= 6 && (phase == "continuous" || phase == "excluded" || phase == "missing"),
            "invalid signed SSE stock configuration: " + code);
        require(!stock.contains("graph_budget_bytes"), "configure graph budgets under run.resources.graph_overrides");
        if (stock.contains("input_sha256")) {
            const auto sha = stock.at("input_sha256").get<std::string>();
            ds::verify_sha256(sha, sha);
        }
    }
    if (online) {
        const auto& coverage = input.at("online_clock");
        require(coverage.at("securities_basis").get<std::string>() == "all observed equity prefixes", "online clock requires full equity coverage");
        const auto& securities = coverage.at("securities");
        require(securities.is_object() && securities.size() == plan.codes.size(), "online equity universe differs from A1 codes");
        const auto cutoff = plan.date + " 09:35:00";
        if (!plan.upper_bound) {
            for (const auto& table : plan.tables) {
                Json start = nullptr;
                for (const auto& interval : table.intervals) {
                    require(interval.at("start_inclusive") == start, "online clock intervals must have no gaps or overlaps");
                    start = interval.at("end_exclusive");
                }
                require(start.is_string() && start.get<std::string>() == cutoff, "online clock intervals must reach 09:35:00");
            }
        }
        for (const auto& code : plan.codes) {
            const auto& channel = securities.at(code);
            require(equity_code(code) && channel.is_number_integer() && channel >= 1 && channel <= 6,
                "invalid online equity channel: " + code);
            if (stock_config.contains(code)) require(stock_config.at(code).at("channel") == channel,
                "online and scoring channels differ: " + code);
            clock_channels.emplace(code, channel.get<Integer>());
            ++channel_stocks[channel.get<unsigned>()];
        }
        require(std::all_of(channel_stocks.begin() + 1, channel_stocks.end(), [](auto size) { return size > 0; }),
            "online equity universe must cover six channels");
    }
    const auto& options = run.value("resources", Json::object());
    extraction.query_workers = limit(options, "query_workers", 2, 1, ds::max_query_workers);
    if (!fast) extraction.query_workers = std::min(extraction.query_workers, online ? 10U : 13U);
    extraction.inflight_bytes = 3ULL * extraction.query_workers * ds::hard_bytes;
    extraction.page_bytes = limit(options, "page_bytes", 768 * mib, 8 * mib, 4 * gib);
    extraction.pandas_infer_string = input.value("pandas_infer_string", false);
    const auto legacy_initial_limit = 15 - std::min(extraction.query_workers, online ? 10U : 13U)
        - (extraction.query_workers > 1);
    // Online extraction counts the feeder, probe input pump, receiver and background clock publisher.
    const auto initial_limit = legacy_initial_limit - (online ? 3 : 0);
    initial = std::min<unsigned>(limit(options, "initial_workers", std::min(12U, initial_limit), 1, 16), initial_limit);
    final = std::min<unsigned>(limit(options, "final_workers", 16, initial, 16), online ? 14 : 16);
    clock_memory = (online ? 9 : 6) * gib;
    if (online) packet_memory = limit(options, "pending_packet_bytes", 4 * gib, mib, 4 * gib);
    compute_bytes = limit(options, "compute_bytes", 80 * gib, stream_fixed_bytes, 90 * gib);
    bytes_per_row = limit(options, "bytes_per_input_row", 8192, 4096, 1'000'000);
    heavy_rows = limit(options, "heavy_rows", 80'000, 0, max_stock_rows);
    batch_rows = limit(options, "batch_rows", 65'536, 1, 65'536);
    const auto extract_bound = 2 * extraction.page_bytes + extraction.query_workers * (ds::hard_bytes * 3ULL);
    require(compute_bytes + extract_bound + clock_memory <= scope_memory, "combined stock, clock and A1 reservations exceed 100 GiB");
    const auto overrides = options.value("graph_overrides", Json::object());
    require(overrides.is_object(), "graph_overrides must be a code-to-bytes object");
    for (const auto& [code, graph] : overrides.items()) {
        require(stock_config.contains(code) && graph.is_number_unsigned() && graph <= max_graph_bytes,
            "invalid per-stock graph budget: " + code);
        input["stocks"][code]["graph_budget_bytes"] = graph;
    }
    require(run.at("scope").at("sha256").get<std::string>() == SSE340_SCOPE_BYTES_SHA, "unexpected v3 scope byte signature");
    feature_manifest = manifest(signed_json(directory, run.at("scope")), columns);
    const auto probe_binding = run.value("probe", Json::object());
    const auto merger_binding = run.value("merger", Json::object());
    if (!fast || subprocess || !probe_binding.empty()) probe = signed_path(directory, probe_binding);
    if (!fast || !merger_binding.empty()) merger = signed_path(directory, merger_binding);
    const auto dependencies = probe_binding.value("dependencies", Json::array());
    require(dependencies.is_array() && (!dependencies.empty() || (fast && !subprocess && run.contains("page_core"))),
        "bind the probe or in-process scorer bytes");
    for (const auto& entry : dependencies) (void)signed_path(directory, entry);
    require(run.at("runtime").at("sha256").get<std::string>() == frozen_runtime_sha256, "day driver requires the frozen 601-day runtime");
    runtime = signed_path(directory, run.at("runtime"));
    scratch = resolve(directory, run, "scratch_root");
    artifacts = resolve(directory, run, "artifact_root");
    require(disjoint(scratch, artifacts), "scratch and durable artifacts overlap");
    store_config = run.at("store");
    prefix = store_config.value("prefix", plan.date);
    require(!prefix.empty(), "empty publication prefix");
    if (public_qv && live) {
        static constexpr std::array<std::string_view, 5> dates{
            "2024-10-25", "2024-10-28", "2024-10-29", "2024-10-30", "2024-10-31"};
        const std::string_view root = "scratch/sirui/ephemeral/sse-public-qv-";
        const auto end = prefix.find('/', root.size());
        require(std::ranges::find(dates, plan.date) != dates.end() && prefix.starts_with(root) &&
            end != std::string::npos && end > root.size() && prefix.substr(end) == "/public_qv" &&
            store_config.at("bucket") == "wenjie",
            "live public_qv is limited to the Wave 14 five dates and its dedicated Wenjie ephemeral prefix");
    }
    if (live) {
        require(store_config.at("backend").get<std::string>() == "s3" && input.contains("resource_ledger") && (online || input.at("clocks").size() == 6) &&
            !plan.l1_trade_counts.empty() && plan.l1_trade_counts.size() == plan.codes.size(),
            "live run requires S3, account resource ledger, full clock coverage and full L1 workload coverage");
    }
    require(!campaign || run.contains("reference"), "campaign day requires an explicit reference");
    if (run.contains("reference") && run.at("reference").is_null())
        require(campaign && fast, "an explicit null reference requires a production-fast campaign");
    if (run.contains("reference") && !run.at("reference").is_null()) {
        require(!public_qv, "strict references cannot be used to sign public_qv factor values");
        reference = signed_json(directory, run.at("reference"));
        for (const auto& code : score_codes) (void)reference.at(code).at("factors");
    }
    identity = {{"schema_version", "sse340-native-day-v1"}, {"canonical_dates", Json::array({plan.date})},
        {"priority_dates", run.value("priority_date", false) ? Json::array({plan.date}) : Json::array()},
        {"stock_keys_sha256", {{plan.date, digest(score_codes)}}}, {"model_columns", columns.at("factors")},
        {"acceptance_scope", reference.is_null() ? (live ? "native_day" : "offline_replay") : "signed_reference"},
        {"scientific_identity", {{"scope_sha256", scope_sha}, {"runtime_sha256", frozen_runtime_sha256}}},
        {"execution", {{"revision", guard_revision}, {"mode", mode}, {"resources", options},
            {"driver_sha256", pub::hash_file("/proc/self/exe").sha256},
            {"probe_sha256", probe_binding.value("sha256", Json(nullptr))}, {"probe_dependencies", dependencies},
            {"merger_sha256", merger_binding.value("sha256", Json(nullptr))}, {"input_sha256", run.at("input").at("sha256")},
            {"reference_sha256", reference.is_null() ? Json(nullptr) : run.at("reference").at("sha256")}}}};
    if (online) identity["scientific_identity"]["clock"] = equity_clock;
    if (public_qv) identity["scientific_identity"]["depth_mode"] = depth_mode;
    if (fast) {
        auto& execution = identity.at("execution");
        execution["driver_mode"] = selected;
        execution["transport"] = transport;
        if (!subprocess) {
            Dl_info linked{};
            require(dladdr(reinterpret_cast<const void*>(&opening_factor_row), &linked) && linked.dli_fname,
                "cannot locate the linked SSE page scorer");
            const auto library = fs::canonical(linked.dli_fname);
            if (run.contains("page_core")) {
                const auto& binding = run.at("page_core");
                require(signed_path(directory, binding) == library, "signed SSE scorer differs from the linked library");
                const auto assets = binding.value("dependencies", Json::array());
                require(assets.is_array(), "invalid SSE page core dependencies");
                for (const auto& asset : assets) (void)signed_path(directory, asset);
                execution["linked_core_sha256"] = binding.at("sha256");
                execution["linked_core_dependencies"] = assets;
            } else {
                const auto entry = std::ranges::find_if(dependencies, [&](const auto& binding) {
                    return resolve(directory, binding, "path") == library;
                });
                require(entry != dependencies.end(), "linked SSE page scorer is missing from probe dependency signatures");
                execution["linked_core_sha256"] = entry->at("sha256");
            }
        }
    }
}

std::unique_ptr<pub::ObjectStore> storage(const Config& cfg) {
    const auto& store = cfg.store_config;
    if (store.at("backend").get<std::string>() == "file") {
        const auto root = resolve(cfg.directory, store, "root");
        require(disjoint(root, cfg.scratch), "object store overlaps scratch");
        return pub::file_store(root);
    }
    require(store.at("backend").get<std::string>() == "s3", "unknown object store backend");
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

ds::Fetch fetch_for(const Config& cfg, unsigned workers = 0) {
    if (cfg.live) {
        const auto client = signed_path(cfg.input_directory, cfg.input.at("prepared_mysql"));
        const auto calendar = signed_path(cfg.input_directory, cfg.input.at("trading_calendar"));
        return ds::doris_source(calendar, workers ? workers : cfg.extraction.query_workers, client);
    }
    std::map<std::string, fs::path> sources;
    for (const auto& table : cfg.plan.tables)
        sources.emplace(table.name, signed_path(cfg.input_directory, cfg.input.at("replay_tables").at(table.name)));
    return ds::replay_source(sources);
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
    unsigned stock = 0, source = 0, io_delay = 0;
    Integer corrupt_clock = 0;
    bool commit = false, serial = false;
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
    Day(const Config& config, pub::ReceiptStore& receipts, const DayClock& timer, PhaseTrace& stages,
        Hooks interrupts, std::string label)
        : cfg(config), store(receipts), clock(timer), trace(stages), hooks(interrupts), attempt(std::move(label)),
          date(cfg.plan.date), window(midnight(date)), stage(cfg.scratch / store.identity_sha256() / date) {}
    Json run();
    Json verify();

private:
    const Json& binding(const std::string& code) const { return cfg.input.at("stocks").at(code); }
    fs::path checkpoint(const std::string& code) const { return stage / "stocks" / (code + ".json"); }
    void compare(const std::string& code, const Json& stock) const;
    void load_checkpoints();
    Json score(ClockPublication* clocks, const ds::ResourceLedger* ledger);
    void finish_profile(const pub::AcceptedReceipt& accepted, const Json& telemetry);
    Json load_profile(const pub::AcceptedReceipt& accepted) const;
    std::string day_receipt_path() const { return "day_receipts/" + date + "/model328/"; }
    fs::path profile_path(const std::string& label) const { return stage / ("profile-" + label + ".json"); }
    Json signed_resources() const;
    void publish(const std::string& source, const Json& telemetry, const Json& clock_bindings, const Json& stock_inputs);
    Json result(const pub::AcceptedReceipt& accepted, bool resumed) const;

    const Config& cfg;
    pub::ReceiptStore& store;
    const DayClock& clock;
    PhaseTrace& trace;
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
    for (const auto& code : cfg.score_codes) {
        const auto path = checkpoint(code);
        if (!fs::exists(path)) continue;
        const auto saved = Json::parse(read_bytes(path, 2 * mib));
        const auto& stock = saved.at("stock");
        require(saved.at("run_identity_sha256").get<std::string>() == store.identity_sha256() && saved.at("sha256").get<std::string>() == digest(stock) &&
            stock.at("code").get<std::string>() == code && stock.at("date").get<std::string>() == date, "stock checkpoint identity differs: " + code);
        compare(code, stock);
        stocks.emplace(code, stock);
    }
    reused = stocks.size();
}

Json Day::score(ClockPublication* clocks, const ds::ResourceLedger* ledger) {
    const bool build_clocks = clocks && (!clocks->ready() || stocks.size() != cfg.score_codes.size());
    if (stocks.size() == cfg.score_codes.size() && !build_clocks) return {{"newly_scored", 0}, {"reused", reused}};
    const auto fetch = fetch_for(cfg);
    std::optional<ds::ResourceLedger::Lease> initial_lease, final_lease;
    if (ledger) {
        initial_lease = ledger->try_acquire(cfg.initial + (cfg.online ? 3 : 1), cfg.compute_bytes + (cfg.online ? 0 : cfg.clock_memory), "sse340-probe");
        require(initial_lease.has_value(), "account ledger rejected the opening scorer");
    }
    const auto clock_started = clock.elapsed();
    const auto cpu_started = clock.cpu();
    const auto channels = cfg.online ? ChannelClocks{} : read_clocks(cfg.input_directory, cfg.input.at("clocks"), date);
    const auto clock_load_seconds = clock.elapsed() - clock_started;
    ds::Plan remaining = cfg.plan;
    std::map<std::string, std::pair<std::string, std::string>> reused_bindings;
    for (const auto& [code, stock] : stocks)
        reused_bindings.emplace(code, std::pair{stock.at("input_sha256").get<std::string>(),
            stock.at("clock_source_sha256").get<std::string>()});
    if (!build_clocks) {
        std::erase_if(remaining.codes, [&](const auto& code) { return reused_bindings.contains(code); });
        std::erase_if(remaining.priority, [&](const auto& code) { return reused_bindings.contains(code); });
    }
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
                const auto response = PhaseTrace::now();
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
                if (cfg.online) trace.record(Phase::score, response - std::chrono::nanoseconds(reply[3]), response);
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
    std::uint64_t peak_pending_bytes = 0;
    try {
        struct Packet {
            std::string code, phase, raw_sha;
            std::uint64_t rows, graph, elapsed_ns;
            ds::Envelope pages;
            std::vector<Integer> sequences;
            std::uint64_t reserved = 0;
        };
        std::array<std::vector<Packet>, 7> pending_packets;
        std::array<ClockRows, 7> clock_rows;
        std::array<std::shared_ptr<const BuiltClock>, 7> axes;
        auto outstanding = cfg.channel_stocks;
        std::array<std::vector<std::string>, 7> reused_by_channel;
        std::uint64_t pending_bytes = 0;
        const auto send = [&](Packet packet, const ChannelClock& axis) {
            Json job{{"date", date}, {"code", packet.code}, {"channel", axis.number}, {"phase", packet.phase},
                {"clock_source_sha256", axis.source_sha}, {"input_sha256", packet.raw_sha},
                {"raw_rows", packet.rows}, {"graph_budget_bytes", packet.graph ? packet.graph : default_graph_bytes},
                {"payload_bytes", packet.pages.size}, {"timing", {{"input_identity_and_packet_ns", packet.elapsed_ns}}}};
            {
                const std::lock_guard guard(lock);
                pending.emplace(submitted, std::move(job));
            }
            probe.send({submitted++, packet.rows, packet.graph, packet.pages.size}, packet.pages);
        };
        const auto feed_channel = [&](Integer number) {
            const auto& axis = axes.at(number)->axis;
            for (auto& packet : pending_packets.at(number)) {
                pending_bytes -= packet.reserved;
                append_clock_slice(packet.pages, packet.code, window, axis, packet.phase, cfg.batch_rows, packet.sequences);
                send(std::move(packet), axis);
            }
            pending_packets.at(number).clear();
            axes.at(number).reset();
        };
        const auto extraction_started = PhaseTrace::now();
        extraction = ds::stream(remaining, fetch, [&](ds::Stock stock) {
            const bool need_score = cfg.input.at("stocks").contains(stock.code) && !reused_bindings.contains(stock.code);
            const auto channel = cfg.online ? cfg.clock_channels.at(stock.code) : binding(stock.code).at("channel").get<Integer>();
            ClockRows rows;
            if (build_clocks) {
                const auto started = PhaseTrace::now();
                if (const auto prior = reused_bindings.find(stock.code); prior != reused_bindings.end()) {
                    ds::verify_sha256(ds::identities_sha256(ds::input_identities(stock, cfg.extraction.pandas_infer_string)),
                        prior->second.first);
                    reused_by_channel.at(channel).push_back(stock.code);
                }
                rows = collect_clock_rows(stock, window, channel);
                append_clock_rows(clock_rows.at(channel), rows);
                trace.record(Phase::clock_build, started);
            }
            if (need_score) {
                const auto& item = binding(stock.code);
                const auto phase = item.at("phase").get<std::string>();
                const auto graph = item.value("graph_budget_bytes", std::uint64_t{});
                const auto started = PhaseTrace::now();
                std::uint64_t count = 0;
                for (const auto& [name, table] : stock.tables) {
                    (void)name;
                    count += table.table->num_rows();
                }
                require(count <= max_stock_rows && stream_fixed_bytes + (graph ? graph : default_graph_bytes) +
                    count * cfg.bytes_per_row <= cfg.compute_bytes, "raw stock exceeds memory admission: " + stock.code);
                const auto raw_sha = ds::identities_sha256(ds::input_identities(stock, cfg.extraction.pandas_infer_string));
                if (item.contains("input_sha256")) ds::verify_sha256(raw_sha, item.at("input_sha256").get<std::string>());
                auto pages = cfg.online ? encode_stock_tables(stock, cfg.batch_rows) :
                    encode_stock(stock, window, channels.at(channel), phase, cfg.batch_rows);
                const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(PhaseTrace::now() - started);
                Packet packet{stock.code, phase, raw_sha, count, graph, static_cast<std::uint64_t>(elapsed.count()),
                    std::move(pages), std::move(rows.observed)};
                if (cfg.online) {
                    packet.reserved = packet.sequences.capacity() * sizeof(Integer);
                    for (const auto& segment : packet.pages.segments) packet.reserved += segment->capacity();
                    require(packet.reserved <= cfg.packet_memory - pending_bytes,
                        "online SHPAGES1 channel wait exceeds pending_packet_bytes: " + stock.code);
                    pending_bytes += packet.reserved;
                    peak_pending_bytes = std::max(peak_pending_bytes, pending_bytes);
                    pending_packets.at(channel).push_back(std::move(packet));
                } else send(std::move(packet), channels.at(channel));
            }
            if (build_clocks && !--outstanding.at(channel)) {
                const auto started = PhaseTrace::now();
                axes.at(channel) = std::make_shared<const BuiltClock>(
                    finish_clock(std::move(clock_rows.at(channel)), channel, date, cfg.input_sha));
                for (const auto& code : reused_by_channel.at(channel))
                    require(reused_bindings.at(code).second == axes.at(channel)->axis.source_sha,
                        "reconstructed channel differs from stock checkpoint: " + code);
                trace.record(Phase::clock_build, started);
                if (!hooks.serial) {
                    clocks->submit(axes.at(channel));
                    feed_channel(channel);
                }
            }
        }, cfg.extraction, ledger);
        const auto extraction_done = PhaseTrace::now();
        trace.record(Phase::extract, extraction_started, extraction_done);
        if (cfg.online && extraction.drain_seconds > 0.0) {
            const auto drain = std::chrono::duration_cast<Tick::duration>(
                std::chrono::duration<double>(extraction.drain_seconds));
            trace.record(Phase::io, std::max(extraction_started, extraction_done - drain), extraction_done);
        }
        if (build_clocks) {
            require(std::all_of(outstanding.begin(), outstanding.end(), [](auto count) { return count == 0; }),
                "A1 did not return all signed online clock security groups");
            if (hooks.serial) {
                for (Integer channel = 1; channel <= 6; ++channel) clocks->submit(axes.at(channel));
                for (Integer channel = 1; channel <= 6; ++channel) feed_channel(channel);
            }
            require(pending_bytes == 0, "online stock packet queue did not drain");
        }
        const unsigned initial_slots = cfg.initial + (cfg.online ? 3 : 1);
        const unsigned final_slots = cfg.final + (cfg.online ? 1 : 0);
        if (ledger && final_slots > initial_slots) {
            final_lease = ledger->try_acquire(final_slots - initial_slots, 0, "sse340-probe-drain");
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
    require(status == 0 && pending.empty() && stocks.size() == cfg.score_codes.size() &&
        extraction.stocks == remaining.codes.size() && submitted + reused == cfg.score_codes.size(),
        "native scorer or A1 returned an incomplete pool");
    const auto seconds = clock.elapsed() - clock_started;
    const auto cpu = clock.cpu() - cpu_started;
    return {{"queries", extraction.json()}, {"clock_load_seconds", clock_load_seconds},
        {"extract_finished_seconds", drained_at}, {"scoring_interval_seconds", seconds}, {"newly_scored", complete},
        {"reused", reused}, {"initial_workers", cfg.initial}, {"final_workers", cfg.final},
        {"pending_packet_peak_bytes", peak_pending_bytes}, {"pipe_bytes", probe.pipe_bytes()},
        {"extraction_and_scoring_cpu_seconds", cpu}, {"extraction_and_scoring_effective_cores", cpu / seconds}};
}

void Day::publish(const std::string& source, const Json& telemetry, const Json& clock_bindings, const Json& stock_inputs) {
    const auto panel = stage / (source + ".parquet");
    const auto audit = stage / (source + "-audit.parquet");
    const auto& factors = store.columns(source);
    write_parquet(panel, date, cfg.score_codes, stocks, source, factors, false);
    write_parquet(audit, date, cfg.score_codes, stocks, source, factors, true);
    Json acceptance{{"scope", cfg.identity.at("acceptance_scope")}, {"panels_exact", !cfg.reference.is_null()},
        {"comparison", {{"rows", stocks.size()}, {"columns", factors.size()},
            {"difference", cfg.reference.is_null() ? Json(nullptr) : Json::object()}}}};
    store.state(date, source, "running", attempt);
    store.state(date, source, "computed", attempt);
    auto receipt = pub::publish_source(store, {date, source, attempt, panel, audit, stocks.size(),
        acceptance, telemetry, signed_resources()});
    if (cfg.online) {
        receipt["clock_source_sha256_by_channel"] = clock_bindings;
        receipt["scored_input_sha256"] = stock_inputs;
    }
    store.accept(receipt);
}

Json Day::result(const pub::AcceptedReceipt& accepted, bool resumed) const {
    Json result{{"complete", true}, {"date", date}, {"rows", cfg.score_codes.size()}, {"factor_columns", 340},
        {"run_identity_sha256", store.identity_sha256()}, {"day_receipt_sha256", accepted.sha256},
        {"source_receipts", accepted.document.at("source_receipts")}, {"verified_artifacts", accepted.document.at("artifacts")},
        {"reused_stock_checkpoints", reused}, {"scored_stocks", stocks.size() - reused}, {"resumed", resumed},
        {"signed_reference_comparison", !cfg.reference.is_null()},
        {"complete_business_timing", accepted.document.at("complete_business_timing")},
        {"run_profile", cfg.online ? load_profile(accepted) : accepted.document.at("run_profile")},
        {"business_wall_seconds", accepted.document.at("business_wall_seconds")}};
    if (cfg.online) {
        const auto& clocks = accepted.document.at("clock_receipts");
        require(clocks.size() == 6, "online day is missing verified channel receipts");
        result["clock_receipts"] = clocks;
    }
    return result;
}

Json Day::signed_resources() const {
    auto resources = scope_observation(cfg.live);
    if (cfg.online) resources.erase("memory_peak_bytes"); // Volatile observations are in attempt telemetry.
    return resources;
}

Json Day::load_profile(const pub::AcceptedReceipt& accepted) const {
    const auto timing = store.read_json(day_receipt_path() + "completion-timing.json");
    require(timing && timing->at("receipt_sha256").get<std::string>() == accepted.sha256, "missing or mismatched Stage 4A completion timing");
    const auto telemetry = store.read_json(day_receipt_path() + "telemetry.json");
    require(telemetry && telemetry->at("receipt_sha256").get<std::string>() == accepted.sha256 &&
        timing->at("telemetry_sha256").get<std::string>() == digest(*telemetry) &&
        timing->at("stages") == telemetry->at("stages") &&
        timing->at("business_wall_seconds") == accepted.document.at("business_wall_seconds"),
        "Stage 4A telemetry or timing identity differs");
    return timing->at("stages");
}

void Day::finish_profile(const pub::AcceptedReceipt& accepted, const Json& telemetry) {
    if (!cfg.online) return;
    const auto root = day_receipt_path();
    if (store.read_json(root + "completion-timing.json")) return;
    auto report = store.read_json(root + "telemetry.json");
    if (!report) {
        report = telemetry;
        (*report)["receipt_sha256"] = accepted.sha256;
        store.write_json(root + "telemetry.json", *report);
    }
    require(report->at("receipt_sha256").get<std::string>() == accepted.sha256, "staged timing binds another day receipt");
    auto timing = accepted.document.at("completion_timing");
    timing["telemetry_sha256"] = digest(*report);
    timing["stages"] = report->at("stages");
    store.write_json(root + "completion-timing.json", timing);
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
    if (merged.state == pub::RecoveryState::accepted || merged.state == pub::RecoveryState::timing_pending) {
        const bool timing_pending = merged.state == pub::RecoveryState::timing_pending;
        if (timing_pending) store.finish_day(date, 0.0, clock.elapsed(), false);
        auto accepted = timing_pending ? store.load(date, "model328").value() : *merged.receipt;
        if (cfg.online && !store.read_json(day_receipt_path() + "completion-timing.json")) {
            const auto label = accepted.document.at("attempt").get<std::string>();
            const auto path = profile_path(label);
            auto telemetry = fs::exists(path) ? Json::parse(read_bytes(path, 64 * mib)) :
                Json{{"date", date}, {"attempt", label}, {"stages", trace.profile(cfg.live, !hooks.serial)}};
            if (timing_pending) telemetry["resumed_timing"] = true;
            finish_profile(accepted, telemetry);
        }
        return result(accepted, true);
    }
    bool resumed = merged.state == pub::RecoveryState::in_progress;
    Json publishing = Json::object();
    const auto check_attempt = [&](const pub::Recovery& recovery) {
        if (recovery.state == pub::RecoveryState::in_progress) {
            resumed = true;
            require(recovery.last_state && recovery.last_state->at("attempt").get<std::string>() != attempt,
                "resume an interrupted publication with a new --attempt");
        }
    };
    check_attempt(merged);
    std::vector<std::string> missing;
    Json clock_bindings = Json::object(), stock_inputs;
    const auto bind_inputs = [&](const Json& sha) {
        require(stock_inputs.is_null() || stock_inputs == sha, "scored inputs differ from an accepted source");
        stock_inputs = sha;
    };
    const auto bind_clocks = [&](const Json& bindings) {
        for (const auto& [channel, sha] : bindings.items()) {
            const auto [current, added] = clock_bindings.emplace(channel, sha);
            require(added || *current == sha, "source clock binding differs for channel " + channel);
        }
    };
    for (const auto source : pub::four_sources) {
        const auto recovery = store.recover(date, source);
        check_attempt(recovery);
        if (recovery.state == pub::RecoveryState::accepted) {
            resumed = true;
            if (cfg.online) {
                bind_clocks(recovery.receipt->document.at("clock_source_sha256_by_channel"));
                bind_inputs(recovery.receipt->document.at("scored_input_sha256"));
            }
        } else missing.emplace_back(source);
    }
    std::optional<ds::ResourceLedger> ledger;
    std::optional<ds::ResourceLedger::Lease> clock_lease;
    if (cfg.input.contains("resource_ledger")) {
        const auto& config = cfg.input.at("resource_ledger");
        ledger.emplace(resolve(cfg.input_directory, config, "path"), config.at("workers").get<unsigned>(),
            config.at("memory_bytes").get<std::uint64_t>());
        if (cfg.online) {
            clock_lease = ledger->try_acquire(1, cfg.clock_memory, "sse340-online-clock");
            require(clock_lease.has_value(), "account ledger rejected the online clocks and pending packets");
        }
    }
    std::optional<ClockPublication> clocks;
    if (cfg.online) clocks.emplace(store, trace, date, stage / "verified-clocks.json", !hooks.serial);
    Json telemetry = {{"date", date}, {"attempt", attempt}};
    if (!missing.empty() || (clocks && !clocks->ready())) {
        load_checkpoints();
        resumed |= reused != 0;
        telemetry.update(score(clocks ? &*clocks : nullptr, ledger ? &*ledger : nullptr));
        telemetry["stocks"] = Json::object();
        Json inputs = Json::object();
        for (const auto& [code, stock] : stocks) {
            auto copy = stock;
            copy.erase("result");
            copy["matching"] = stock.at("result").at("matching");
            copy["input_audit"] = stock.at("result").at("audit");
            telemetry["stocks"][code] = std::move(copy);
            if (cfg.online) {
                bind_clocks({{std::to_string(stock.at("channel").get<Integer>()), stock.at("clock_source_sha256")}});
                inputs[code] = stock.at("input_sha256");
            }
        }
        if (cfg.online) bind_inputs(digest(inputs));
    }
    const auto publish_one = [&](const std::string& source) {
        const auto start = PhaseTrace::now();
        if (source != "old") publish(source, {{"date", date}, {"telemetry_source", "old"}}, clock_bindings, stock_inputs);
        else if (cfg.online) publish(source, {{"date", date}, {"telemetry_source", day_receipt_path() + "telemetry.json"}}, clock_bindings, stock_inputs);
        else publish(source, telemetry, clock_bindings, stock_inputs);
        trace.record(Phase::source_publish, start);
        return std::chrono::duration<double>(PhaseTrace::now() - start).count();
    };
    const auto count = hooks.source ? std::min<std::size_t>(hooks.source, missing.size()) : missing.size();
    if (cfg.online && !hooks.serial && count) {
        std::optional<ds::ResourceLedger::Lease> source_lease;
        if (ledger) {
            source_lease = ledger->try_acquire(count, 0, "sse340-source-publication");
            require(source_lease.has_value(), "account ledger rejected parallel source publication");
        }
        std::vector<std::future<double>> sources;
        for (std::size_t i = 0; i < count; ++i)
            sources.push_back(std::async(std::launch::async, publish_one, missing[i]));
        for (std::size_t i = 0; i < count; ++i) publishing[missing[i]] = sources[i].get();
    } else {
        for (std::size_t i = 0; i < count; ++i) publishing[missing[i]] = publish_one(missing[i]);
    }
    if (hooks.source && count == hooks.source) {
        if (clocks) (void)clocks->finish();
        throw Interrupted("stopped after durable source COMMIT");
    }
    const auto merge_started = PhaseTrace::now();
    const auto merge_active = clock.elapsed();
    store.state(date, "model328", "running", attempt);
    // Online wall time lives in A2 completion timing and the independent stage
    // report. The A2 pending receipt requires a positive placeholder prior to COMMIT.
    auto receipt = pub::merge_factor_sources(store, {date, attempt, cfg.score_codes, cfg.scratch,
        cfg.merger, cfg.online ? 1e-9 : clock.elapsed(), signed_resources(), std::nullopt, true});
    trace.record(Phase::merge, merge_started);
    receipt["timing_scope"] = "first source work through independently verified 340-column durable day COMMIT";
    if (clocks) {
        receipt["clock_receipts"] = clocks->finish();
        for (const auto& [channel, sha] : clock_bindings.items())
            require(receipt.at("clock_receipts").at(channel).at("clock_source_sha256") == sha,
                "verified clock differs from scored source for channel " + channel);
        for (const auto& channel : receipt.at("clock_receipts")) {
            receipt["artifacts"].push_back(channel.at("payload"));
            receipt["artifacts"].push_back(channel.at("manifest"));
        }
        receipt["timing_scope"] = "deferred to completion timing after verified clock and panel COMMIT";
        receipt["run_profile"] = {{"path", day_receipt_path() + "completion-timing.json"}};
        telemetry["scope_resources"] = scope_observation(cfg.live);
        if (ledger) telemetry["resource_ledger"] = ledger->snapshot();
        telemetry["clock_memory_budget_bytes"] = cfg.clock_memory;
        telemetry["source_publish_seconds"] = publishing;
        telemetry["resumed_attempt"] = resumed;
        telemetry["stages"] = trace.profile(cfg.live, !hooks.serial);
        pub::durable_bytes(profile_path(attempt), telemetry.dump() + "\n");
    } else {
        receipt["run_profile"] = {{"source_publish_seconds", publishing}, {"merge_publish_seconds", clock.elapsed() - merge_active},
            {"cpu_seconds_before_day_commit", clock.cpu()}, {"resumed_attempt", resumed}};
    }
    const auto verify_started = PhaseTrace::now();
    const auto receipt_sha = store.accept(receipt);
    trace.record(Phase::final_verify, verify_started);
    if (cfg.online) {
        telemetry["stages"] = trace.profile(cfg.live, !hooks.serial);
        telemetry["cpu_seconds_through_day_commit"] = clock.cpu();
        pub::durable_bytes(profile_path(attempt), telemetry.dump() + "\n");
    }
    if (hooks.commit) throw Interrupted("stopped after durable day COMMIT before timing");
    store.finish_day(date, clock.start, clock.start + clock.elapsed(), !resumed);
    if (!cfg.online) return result(store.load(date, "model328").value(), resumed);
    // finish_day has verified all signed artifacts again. Read its durable timing
    // record without downloading those same objects a third time in the run path.
    const auto timing = store.read_json(day_receipt_path() + "completion_timing.json");
    require(timing && timing->at("receipt_sha256").get<std::string>() == receipt_sha, "A2 completion timing differs from day COMMIT");
    receipt["business_wall_seconds"] = timing->at("business_wall_seconds");
    receipt["complete_business_timing"] = timing->at("complete_business_timing");
    receipt["completion_timing"] = *timing;
    const pub::AcceptedReceipt accepted{std::move(receipt), receipt_sha};
    finish_profile(accepted, telemetry);
    return result(accepted, resumed);
}

std::string fast_panel_path(const std::string& date) {
    return "model328/shards/date=" + date + ".parquet";
}

std::string fast_commit_path(const std::string& date) {
    return "day_receipts/" + date + "/model328/COMMIT.json";
}

Json ledger_binding(const Config& cfg) {
    if (!cfg.input.contains("resource_ledger")) return nullptr;
    auto binding = cfg.input.at("resource_ledger");
    binding["path"] = resolve(cfg.input_directory, binding, "path").string();
    return binding;
}

struct Campaign {
    std::vector<fs::path> days;
    std::string attempt;
    unsigned slots = 16, prefetch = 2, light_rows = 256, heavy_workers = 0;
    unsigned stop_days = 0, stop_stocks = 0, test_heavy_delay = 0, test_io_delay = 0;
    std::uint64_t memory = fast_memory_limit;
};

class FastDay {
public:
    FastDay(Config config, const DayClock& timer, unsigned io_delay = 0,
        std::shared_ptr<pub::ObjectStore> backend = {})
        : cfg(std::move(config)), clock(timer), start(clock.elapsed()),
          date(cfg.plan.date), window(midnight(date)),
          objects(instrument_store(backend ? std::move(backend) : storage(cfg), trace, 0, io_delay)),
          store(*objects, cfg.artifacts, cfg.prefix, cfg.identity, cfg.feature_manifest) {}

    const Config cfg;
    std::uint64_t reservation() const;
    std::uint64_t clock_reservation() const;
    std::optional<Json> verify();
    void extract(std::size_t index, PriorityPool& pool, const Campaign& campaign,
        const OpeningRuntime* runtime, ClockPublicationWorkers& clock_workers, std::stop_source& stop);
    Json publish(const std::string& attempt, PriorityPool& pool, const std::shared_future<void>& previous_commit,
        PhaseTrace& campaign_trace);

private:
    struct Input {
        ds::Stock stock;
        PriorityPool::Buffers buffers;
        std::vector<Integer> sequences;
        std::uint64_t rows;
        std::size_t index;
    };
    void score(Input input, const ChannelClock& axis, const OpeningRuntime* runtime,
        unsigned slots, bool heavy, const Campaign& campaign, OpeningWorkerSlots* shared_slots, PriorityPool& pool,
        const std::shared_ptr<const BuiltClock>& clock_to_publish);

    const DayClock& clock;
    const double start;
    const std::string date;
    const Window window;
    PhaseTrace trace;
    std::unique_ptr<pub::ObjectStore> objects;
    pub::ReceiptStore store;
    std::unique_ptr<DayLock> lock;
    std::optional<ClockPublication> clock_publication;
    std::array<std::once_flag, 7> clock_submitted;
    std::vector<OpeningFactorRow> values;
    std::vector<PublicQvAudit> public_audits;
    std::vector<std::string> input_hashes;
    struct MatchingTrace {
        StreamTimings timings{};
        OpeningMatchingProfile profile;
    };
    std::vector<std::optional<MatchingTrace>> matching_traces;
    ds::Metrics queries;
    std::atomic_uint64_t pipe_bytes{}, score_ns{};
    std::atomic_size_t scored{}, light_overruns{};
    std::uint64_t staged_peak = 0, retained_clock_bytes = 0;
    unsigned clock_projection_workers = 0;
};

std::uint64_t FastDay::clock_reservation() const {
    const auto fallback = cfg.clock_memory - cfg.packet_memory;
    return limit(cfg.identity.at("execution").at("resources"), "fast_clock_bytes", fallback,
        cfg.live ? fallback : 16 * mib, 9 * gib);
}

std::uint64_t FastDay::reservation() const {
    return clock_reservation() + 16 * mib + cfg.score_codes.size() * (3 * sizeof(OpeningFactorRow) + 128);
}

std::optional<Json> FastDay::verify() try {
    const auto marker = pub::read_object(*objects, store.object_key(fast_commit_path(date)), 4 * mib);
    if (!marker) return std::nullopt;
    auto document = Json::parse(marker->bytes);
    require(marker->bytes == pub::canonical_json(document) + "\n", "invalid canonical fast COMMIT bytes");
    auto content = document;
    content.erase("content_sha256");
    ds::verify_sha256(digest(content), document.at("content_sha256").get<std::string>());
    require(document.at("schema_version").get<std::string>() == "sse340-production-fast-commit-v1" &&
        document.at("date").get<std::string>() == date &&
        document.at("run_identity_sha256").get<std::string>() == store.identity_sha256() &&
        document.at("rows") == cfg.score_codes.size() && document.at("factor_columns") == OpeningFactorRow{}.size(),
        date + " fast COMMIT identity differs");
    const auto& panel = document.at("panel");
    const auto verify_artifact = [&](const std::string& relative, const Json& artifact) {
        require(artifact.at("path").get<std::string>() == store.artifact_path(relative).string(),
            date + " fast artifact path differs: " + relative);
        pub::verify(*objects, store.object_key(relative), artifact.at("sha256").get<std::string>(),
            artifact.at("bytes").get<std::uint64_t>());
    };
    verify_artifact(fast_panel_path(date), panel);
    const auto& clocks_bound = document.at("clock_receipts");
    require(clocks_bound.is_object() && clocks_bound.size() == (cfg.online ? 6U : 0U),
        date + " fast clock coverage differs");
    for (const auto& [channel, binding] : clocks_bound.items()) {
        const auto number = std::stoll(channel);
        require(number >= 1 && number <= 6 && std::to_string(number) == channel, "invalid fast receipt channel");
        const auto base = "clocks/" + date + "/" + store.identity_sha256() + "/" + clock_filename(date, number);
        verify_artifact(base, binding.at("payload"));
        verify_artifact(base + ".json", binding.at("manifest"));
    }
    return Json{{"complete", true}, {"date", date}, {"factor_columns", OpeningFactorRow{}.size()},
        {"rows", cfg.score_codes.size()}, {"day_receipt_sha256", marker->digest.sha256},
        {"run_identity_sha256", store.identity_sha256()}, {"panel_sha256", panel.at("sha256")},
        {"panel_bytes", panel.at("bytes")}, {"clock_receipts", clocks_bound}, {"resumed", true},
        {"scored_stocks", 0}, {"stock_checkpoint_files", 0}, {"published_objects", 0},
        {"input_identities_sha256", document.at("input_identities_sha256")},
        {"verification_wall_seconds", clock.elapsed() - start}};
} catch (const std::exception& error) {
    throw std::runtime_error(date + " fast COMMIT verification: " + error.what());
}

void FastDay::score(Input input, const ChannelClock& axis, const OpeningRuntime* runtime,
    unsigned slots, bool heavy, const Campaign& campaign, OpeningWorkerSlots* shared_slots, PriorityPool& pool,
    const std::shared_ptr<const BuiltClock>& clock_to_publish) {
    const auto begin = PhaseTrace::now();
    if (clock_to_publish) {
        std::call_once(clock_submitted.at(axis.number), [&] { clock_publication->submit(clock_to_publish); });
    }
    const auto& stock = input.stock;
    const auto& item = cfg.input.at("stocks").at(stock.code);
    const auto phase = item.at("phase").get<std::string>();
    const auto graph = item.value("graph_budget_bytes", std::uint64_t{});
    auto sha = ds::identities_sha256(ds::input_identities(stock, cfg.extraction.pandas_infer_string));
    if (item.contains("input_sha256")) ds::verify_sha256(sha, item.at("input_sha256").get<std::string>());
    auto envelope = cfg.online ? encode_stock_tables(stock, cfg.batch_rows) :
        encode_stock(stock, window, axis, phase, cfg.batch_rows);
    if (cfg.online) append_clock_slice(envelope, stock.code, window, axis, phase, cfg.batch_rows, input.sequences);
    OpeningFactorRow row;
    if (runtime) {
        OpeningWorkerSlots idle(slots - 1);
        const auto cap = static_cast<Integer>(pool.matching_capacity());
        const OpeningGraphAdmission admission{cap, [&](Integer bytes, const auto& match) {
            try {
                pool.match_graph(bytes, match);
            } catch (const OpeningBudgetExceeded&) {
                if (bytes == cap) throw;
                pool.match_graph(cap, match);
            }
        }};
        const auto workspace = graph ? graph : default_graph_bytes;
        const auto scoring_workspace = cap ? fast_scoring_workspace(workspace, input.rows) : workspace;
        auto* matching = cap && heavy && !matching_traces.empty() ? &matching_traces[input.index].emplace() : nullptr;
        const OpeningScoreResources resources{static_cast<Integer>(scoring_workspace),
            shared_slots ? shared_slots : heavy && slots > 1 ? &idle : nullptr,
            matching ? &matching->timings : nullptr, static_cast<Integer>(input.rows),
            cap && shared_slots && slots > 1};
        auto page = contiguous_stock(envelope);
        if (cfg.public_qv)
            row = opening_factor_row_public_qv(std::move(page), *runtime, resources, cap ? &admission : nullptr,
                matching ? &matching->profile : nullptr, public_audits[input.index]);
        else if (matching) row = opening_factor_row_admitted(std::move(page), *runtime, resources, admission, matching->profile);
        else if (cap) row = opening_factor_row_admitted(std::move(page), *runtime, resources, admission);
        else row = opening_factor_row(std::move(page), *runtime, resources);
    } else {
        Probe probe(cfg.probe, {"opening-stock-stream", cfg.runtime.string(), "1", "1",
            std::to_string(cfg.compute_bytes), std::to_string(cfg.bytes_per_row), std::to_string(cfg.heavy_rows)});
        probe.send({0, input.rows, graph, envelope.size}, envelope);
        probe.close_input();
        StreamHeader reply;
        StreamTimings timings;
        std::string payload;
        require(probe.receive(reply, timings, payload), "missing fast subprocess stock response");
        require(reply[0] == 0 && reply[1] == 0, "fast subprocess rejected stock: " + payload);
        row = decode_factor_row(payload, cfg.columns, stock.code, window, axis.number, axis.source_sha);
        require(!probe.receive(reply, timings, payload) && probe.wait() == 0, "incomplete fast subprocess exit");
        pipe_bytes += probe.pipe_bytes();
    }
    if (!cfg.reference.is_null()) {
        const auto& expected = cfg.reference.at(stock.code).at("factors");
        ds::verify_sha256(factor_row_sha(row, cfg.columns.at("factors")), expected.at("factors").get<std::string>());
    }
    if (heavy && campaign.test_heavy_delay)
        std::this_thread::sleep_for(std::chrono::milliseconds(campaign.test_heavy_delay));
    values[input.index] = row;
    input_hashes[input.index] = std::move(sha);
    const auto end = PhaseTrace::now();
    trace.record(Phase::score, begin, end);
    const auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(end - begin).count();
    score_ns += ns;
    if (!heavy && input.rows <= campaign.light_rows && ns >= 50'000'000) ++light_overruns;
    if (++scored == campaign.stop_stocks) throw Interrupted("stopped during an unsigned fast day");
}

void FastDay::extract(std::size_t index, PriorityPool& pool, const Campaign& campaign,
    const OpeningRuntime* runtime, ClockPublicationWorkers& clock_workers, std::stop_source& stop) {
    const auto lock_root = cfg.scratch / store.identity_sha256() / date;
    fs::create_directories(lock_root);
    lock = std::make_unique<DayLock>(lock_root / "day.lock");
    require(!objects->head(store.object_key(fast_commit_path(date))), date + " day COMMIT changed during campaign preflight");
    values.resize(cfg.score_codes.size());
    if (cfg.public_qv) public_audits.resize(values.size());
    input_hashes.resize(values.size());
    if (runtime && environment("SIRUI_FAST_MATCHING_DIAGNOSTICS") == "1") matching_traces.resize(values.size());
    auto extraction = cfg.extraction;
    extraction.stop = stop.get_token();
    extraction.query_workers = std::min(extraction.query_workers, campaign.slots - 4);
    extraction.inflight_bytes = 3ULL * extraction.query_workers * ds::hard_bytes;
    const auto slots = 2 + extraction.query_workers + (extraction.query_workers > 1);
    const auto extraction_bytes = 2 * cfg.extraction.page_bytes +
        extraction.inflight_bytes + cfg.packet_memory;
    require(slots < campaign.slots && reservation() + extraction_bytes < pool.stock_capacity(),
        date + " fast extraction reservation exceeds shared resources");
    const auto max_stock_bytes = pool.stock_capacity() - reservation() - extraction_bytes;
    const auto clock_budget = clock_reservation();
    const auto abort = [&pool, &stop](std::exception_ptr error) {
        pool.fail(error);
        stop.request_stop();
    };
    if (cfg.online) clock_publication.emplace(store, trace, date, fs::path{}, true, &clock_workers,
        &pool, [&pool] { pool.check(); }, abort);
    pool.acquire_service(slots, extraction_bytes, index);
    try {
        const auto begin = PhaseTrace::now();
        const auto fetch = fetch_for(cfg, extraction.query_workers);
        auto remaining = cfg.channel_stocks;
        std::array<ClockRows, 7> clock_rows;
        std::array<std::vector<Input>, 7> waiting;
        std::mutex staged_mutex;
        std::map<const arrow::Buffer*, unsigned> staged;
        std::uint64_t staged_bytes = 0, finalized_clock_bytes = 0;
        const auto clock_bytes = [](const auto&... arrays) {
            return (arrays.capacity() + ...) * sizeof(Integer);
        };
        const auto row_bytes = [&](const ClockRows& rows) {
            return clock_bytes(rows.observed, rows.births, rows.residuals, rows.coincident_births, rows.coincident_residuals);
        };
        const auto check_clock_budget = [&] {
            auto resident = finalized_clock_bytes;
            for (const auto& rows : clock_rows)
                resident += row_bytes(rows);
            require(resident <= clock_budget, date + " retained channel clocks exceed fast_clock_bytes");
        };
        const auto try_stage = [&](const PriorityPool::Buffers& buffers, std::uint64_t sequences = 0) {
            const std::lock_guard lock(staged_mutex);
            auto added = sequences;
            for (const auto& buffer : buffers)
                if (!staged.contains(buffer.get())) added += buffer->capacity();
            if (added > cfg.packet_memory - staged_bytes) return false;
            for (const auto& buffer : buffers) ++staged[buffer.get()];
            staged_bytes += added;
            staged_peak = std::max(staged_peak, staged_bytes);
            return true;
        };
        const auto unstage = [&](const PriorityPool::Buffers& buffers, std::uint64_t sequences = 0) {
            const std::lock_guard lock(staged_mutex);
            for (const auto& buffer : buffers) {
                const auto occupied = staged.find(buffer.get());
                if (!--occupied->second) {
                    staged_bytes -= buffer->capacity();
                    staged.erase(occupied);
                }
            }
            staged_bytes -= sequences;
        };
        std::vector<bool> delivered(values.size());
        auto plan = cfg.plan;
        prioritize_opening_workload(plan, extraction.query_workers);
        const std::set<std::string> priority(plan.priority.begin(), plan.priority.end());
        std::shared_ptr<const ChannelClocks> signed_clocks;
        if (!cfg.online) {
            signed_clocks = std::make_shared<const ChannelClocks>(read_clocks(cfg.input_directory, cfg.input.at("clocks"), date));
            std::uint64_t resident = 0;
            for (const auto& [channel, axis] : *signed_clocks) {
                (void)channel;
                resident += clock_bytes(axis.observed, axis.births, axis.residuals);
            }
            require(resident <= clock_budget, date + " presigned channel clocks exceed fast_clock_bytes");
            retained_clock_bytes = resident;
        }
        const auto enqueue = [&](Input input, std::shared_ptr<const ChannelClock> axis,
            std::shared_ptr<const BuiltClock> clock_to_publish = {}) {
            using Kind = PriorityPool::StockClass;
            const auto& code = input.stock.code;
            const auto graph = cfg.input.at("stocks").at(code).value("graph_budget_bytes", default_graph_bytes);
            const bool heavy = priority.contains(code) || input.rows >= cfg.heavy_rows || graph > default_graph_bytes;
            // 动态 F40/F42 单独申请图空间。重股这里只预留重报和响应并行工作区。
            const auto graph_limit = graph ? graph : default_graph_bytes;
            const auto stock_workspace = pool.matching_capacity()
                ? (heavy ? fast_scoring_workspace(graph_limit, input.rows) : 0) : graph_limit;
            const auto graph_bytes = stream_fixed_bytes + stock_workspace + input.rows * cfg.bytes_per_row;
            const auto sequence_bytes = input.sequences.capacity() * sizeof(Integer);
            auto buffers = std::move(input.buffers);
            const auto backing = std::accumulate(buffers.begin(), buffers.end(), std::uint64_t{},
                [](std::uint64_t bytes, const auto& buffer) { return bytes + buffer->capacity(); });
            require(input.rows <= max_stock_rows && graph_bytes <= cfg.compute_bytes &&
                graph_bytes + backing + sequence_bytes <= max_stock_bytes,
                date + "/" + code + " exceeds the fast graph and input memory budget");
            const auto kind = heavy ? Kind::heavy : input.rows <= campaign.light_rows ? Kind::light : Kind::normal;
            const bool dynamic = heavy && runtime && !campaign.heavy_workers;
            // 轻量输入不独占第二个工位，让频道发布与一股一工位并行。
            const bool reserve_f40 = dynamic && input.rows >= 4096 && pool.matching_capacity() &&
                campaign.slots - slots >= 2;
            const auto workers = heavy && runtime && campaign.heavy_workers
                ? std::min(campaign.heavy_workers, campaign.slots - slots) : reserve_f40 ? 2U : 1U;
            auto* shared = dynamic ? &pool.idle_slots() : nullptr;
            const auto rows = input.rows;
            pool.submit(index, kind, graph_bytes, std::move(buffers),
                [this, input = std::move(input), axis = std::move(axis), clock_to_publish = std::move(clock_to_publish),
                    runtime, workers, heavy, shared, &campaign, &pool]() mutable {
                    const auto code = input.stock.code;
                    try {
                        score(std::move(input), *axis, runtime, workers, heavy, campaign, shared, pool, clock_to_publish);
                    } catch (const Interrupted&) {
                        throw;
                    } catch (const std::exception& error) {
                        throw std::runtime_error(date + "/" + code + " " + error.what());
                    }
                }, workers, sequence_bytes, dynamic, rows);
        };
        // 频道各自封口，结果先交给评分与发布，归并仍由有序收据完成。
        // 借来的计算许可只覆盖建钟，队列背压时归还给股票评分。
        std::array<std::uint64_t, 7> retained_axis_bytes{};
        std::array<std::future<void>, 7> finalizers;
        const auto finalize = [&](Integer channel) {
            finalized_clock_bytes += row_bytes(clock_rows.at(channel));
            auto permit = std::make_unique<OpeningWorkerLease>(&pool.idle_slots(), 1);
            const bool parallel = permit->count() > 1;
            auto finish = [&, channel, rows = std::exchange(clock_rows.at(channel), {}),
                ready = std::move(waiting.at(channel)), permit = std::move(permit)]() mutable {
                try {
                    pool.check();
                    const auto started = PhaseTrace::now();
                    const auto clock_axis = std::make_shared<const BuiltClock>(
                        finish_clock(std::move(rows), channel, date, cfg.input_sha));
                    const auto& axis = clock_axis->axis;
                    retained_axis_bytes.at(channel) = clock_bytes(axis.observed, axis.births, axis.residuals);
                    trace.record(Phase::clock_build, started);
                    permit->release();
                    // 有评分的频道由首个实际启动的股票提交，避免预取日独占前一日的发布工位。
                    if (ready.empty()) clock_publication->submit(clock_axis);
                    std::stable_sort(ready.begin(), ready.end(), [](const Input& a, const Input& b) {
                        return a.rows > b.rows;
                    });
                    for (auto& job : ready) {
                        const auto buffers = job.buffers;
                        const auto sequence_bytes = job.sequences.capacity() * sizeof(Integer);
                        enqueue(std::move(job), {clock_axis, &clock_axis->axis}, clock_axis);
                        unstage(buffers, sequence_bytes);
                    }
                } catch (...) {
                    permit->release();
                    abort(std::current_exception());
                    throw;
                }
            };
            if (parallel) finalizers.at(channel) = std::async(std::launch::async, std::move(finish));
            else finish();
        };
        const auto join_finalizers = [&] {
            for (auto& finished : finalizers)
                if (finished.valid()) finished.get();
        };
        const auto accept_clock_rows = [&](Input job, Integer channel, ClockRows rows, bool is_staged) {
            const auto started = PhaseTrace::now();
            append_clock_rows(clock_rows.at(channel), rows);
            check_clock_budget();
            trace.record(Phase::clock_build, started);
            if (job.index != values.size()) {
                job.sequences = std::move(rows.observed);
                const auto bytes = job.sequences.capacity() * sizeof(Integer);
                if (!try_stage({}, bytes)) {
                    join_finalizers();
                    require(try_stage({}, bytes), date + " A1 inputs waiting for clocks exceed pending_packet_bytes");
                }
                waiting.at(channel).push_back(std::move(job));
            } else if (is_staged) unstage(job.buffers);
            if (!--remaining.at(channel)) finalize(channel);
        };
        struct ClockInput {
            Input job;
            Integer channel;
        };
        // 24 股或 25.6 万行一批。大股单独处理，页缓冲按物理 backing 去重计量。
        constexpr std::size_t projection_batch_stocks = 24;
        constexpr std::uint64_t projection_batch_rows = 256'000;
        std::vector<ClockInput> clock_inputs;
        clock_inputs.reserve(projection_batch_stocks);
        std::array<unsigned, 7> queued_channels{};
        std::uint64_t queued_rows = 0;
        const auto flush_clocks = [&] {
            if (clock_inputs.empty()) return;
            pool.check();
            std::vector<ClockRows> projected(clock_inputs.size());
            {
                const auto started = PhaseTrace::now();
                OpeningWorkerLease cpu(&pool.idle_slots(),
                    queued_rows >= 16'384 ? std::min(5, static_cast<int>(clock_inputs.size()) - 1) : 0);
                const auto workers = score_opening_blocks(clock_inputs.size(), cpu, 1, [&](int, std::size_t i) {
                    const auto& item = clock_inputs[i];
                    projected[i] = collect_clock_rows(item.job.stock, window, item.channel);
                });
                clock_projection_workers = std::max(clock_projection_workers, static_cast<unsigned>(workers));
                trace.record(Phase::clock_build, started);
            }
            for (std::size_t i = 0; i < clock_inputs.size(); ++i) {
                auto& item = clock_inputs[i];
                accept_clock_rows(std::move(item.job), item.channel, std::move(projected[i]), true);
            }
            clock_inputs.clear();
            queued_channels.fill(0);
            queued_rows = 0;
        };
        const auto consume = [&](ds::Stock stock) {
            pool.check();
            const auto position = std::ranges::lower_bound(cfg.score_codes, stock.code);
            const bool need_score = position != cfg.score_codes.end() && *position == stock.code;
            const auto& stocks = cfg.input.at("stocks");
            const auto channel = cfg.online ? cfg.clock_channels.at(stock.code) : stocks.at(stock.code).at("channel").get<Integer>();
            auto ordinal = values.size();
            if (need_score) {
                ordinal = static_cast<std::size_t>(position - cfg.score_codes.begin());
                require(stock.date == date && !delivered[ordinal], "duplicate or invalid A1 stock-day in fast scorer");
                delivered[ordinal] = true;
            }
            std::uint64_t count = 0;
            for (const auto& [table, input] : stock.tables) {
                (void)table;
                count += input.table->num_rows();
            }
            auto buffers = stock_buffers(stock);
            Input job{std::move(stock), std::move(buffers), {}, count, ordinal};
            if (!cfg.online) {
                if (need_score) enqueue(std::move(job), {signed_clocks, &signed_clocks->at(channel)});
                return;
            }
            if (queued_rows + count > projection_batch_rows) flush_clocks();
            if (!try_stage(job.buffers)) {
                flush_clocks();
                join_finalizers();
                if (!try_stage(job.buffers)) {
                    require(!need_score, date + " A1 inputs waiting for clocks exceed pending_packet_bytes");
                    const auto started = PhaseTrace::now();
                    auto rows = collect_clock_rows(job.stock, window, channel);
                    trace.record(Phase::clock_build, started);
                    accept_clock_rows(std::move(job), channel, std::move(rows), false);
                    return;
                }
            }
            clock_inputs.push_back({std::move(job), channel});
            queued_rows += count;
            if (++queued_channels.at(channel) == remaining.at(channel) ||
                clock_inputs.size() == projection_batch_stocks || queued_rows >= projection_batch_rows) flush_clocks();
        };
        try {
            queries = ds::stream(plan, fetch, consume, extraction);
            flush_clocks();
            const auto extract_done = PhaseTrace::now();
            trace.record(Phase::extract, begin, extract_done);
            if (queries.drain_seconds > 0.0) {
                const auto drain = std::chrono::duration_cast<Tick::duration>(
                    std::chrono::duration<double>(queries.drain_seconds));
                trace.record(Phase::io, std::max(begin, extract_done - drain), extract_done);
            }
            join_finalizers();
            if (cfg.online) retained_clock_bytes = std::accumulate(retained_axis_bytes.begin(), retained_axis_bytes.end(), std::uint64_t{});
        } catch (...) {
            abort(std::current_exception());
            throw;
        }
        require(queries.stocks == cfg.plan.codes.size() && std::ranges::all_of(delivered, [](bool value) { return value; }) &&
            staged_bytes == 0 && std::ranges::all_of(remaining, [](auto count) { return count == 0; }),
            date + " incomplete fast A1 extraction or clock coverage");
    } catch (...) {
        pool.release_service(slots, extraction_bytes, false);
        throw;
    }
    pool.release_service(slots, extraction_bytes, false);
    pool.seal(index, retained_clock_bytes);
}

Json FastDay::publish(const std::string& attempt, PriorityPool& pool,
    const std::shared_future<void>& previous_commit, PhaseTrace& campaign_trace) {
    require(scored == values.size(), date + " incomplete fast stock pool");
    const auto publishing = PhaseTrace::now();
    const auto publish_started = clock.elapsed();
    const auto relative = fast_panel_path(date);
    auto panel_started = publishing;
    const auto panel = [&] {
        const PublicationCpuLease cpu(&pool);
        panel_started = PhaseTrace::now();
        trace.record(Phase::panel_slot_wait, publishing, panel_started);
        pool.check();
        return fast_parquet(date, cfg.score_codes, cfg.columns.at("factors"), values, public_audits);
    }();
    // A2's publish_bytes finishes with an independent HEAD and full SHA-256 GET.
    const std::string_view panel_bytes(reinterpret_cast<const char*>(panel->data()), panel->size());
    const auto panel_sha = pub::publish_bytes(*objects, store.object_key(relative), panel_bytes);
    const auto before_clock_join = PhaseTrace::now();
    trace.record(Phase::source_publish, panel_started, before_clock_join);
    auto clock_receipts = cfg.online ? clock_publication->finish() : Json::object();
    if (cfg.online) trace.record(Phase::clock_publish_wait, before_clock_join);
    clock_publication.reset();
    pool.release_publication_memory(retained_clock_bytes);
    if (previous_commit.valid()) {
        const auto waiting = PhaseTrace::now();
        previous_commit.get();
        trace.record(Phase::commit_order_wait, waiting);
    }
    const auto commit_started = PhaseTrace::now();
    Json identities = Json::object();
    for (std::size_t i = 0; i < input_hashes.size(); ++i) identities[cfg.score_codes[i]] = input_hashes[i];
    Json commit{{"schema_version", "sse340-production-fast-commit-v1"}, {"date", date}, {"attempt", attempt},
        {"run_identity_sha256", store.identity_sha256()}, {"rows", values.size()}, {"factor_columns", OpeningFactorRow{}.size()},
        {"input_identities_sha256", digest(identities)}, {"clock_receipts", clock_receipts},
        {"signed_factor_comparison", !cfg.reference.is_null()},
        {"panel", {{"path", store.artifact_path(relative).string()}, {"sha256", panel_sha.sha256}, {"bytes", panel_sha.bytes}}}};
    commit["content_sha256"] = digest(commit);
    pool.check();
    const auto marker = store.write_json(fast_commit_path(date), commit);
    const auto independent = pub::read_object(*objects, store.object_key(fast_commit_path(date)), 4 * mib);
    require(independent && independent->digest == marker && Json::parse(independent->bytes) == commit,
        date + " independent fast COMMIT readback differs");
    trace.record(Phase::source_publish, commit_started);
    const auto finish = clock.elapsed();
    campaign_trace.append_date(trace);
    std::clog << "production-fast " << date << " committed " << panel_sha.sha256 << '\n';
    auto profile = trace.profile(cfg.live, true);
    if (!matching_traces.empty()) {
        auto& stocks = profile["heavy_matching"];
        stocks = Json::object();
        using BboPlanSource = OpeningBboGraphPlan::Source;
        const auto plan_source = [](BboPlanSource source) {
            switch (source) {
                case BboPlanSource::full_limit: return "full_limit";
                case BboPlanSource::time: return "time";
                case BboPlanSource::fixed_limit: return "fixed_limit";
                case BboPlanSource::unsupported_window: return "unsupported_window";
                case BboPlanSource::lane_fixed_limit: return "lane_fixed_limit";
                case BboPlanSource::lane_edge_limit: return "lane_edge_limit";
                case BboPlanSource::time_cheaper: return "time_cheaper";
                case BboPlanSource::streamed: return "streamed";
            }
            return "unknown";
        };
        for (std::size_t i = 0; i < matching_traces.size(); ++i) {
            if (!matching_traces[i]) continue;
            const auto& [timings, match] = *matching_traces[i];
            const auto& bbo = match.bbo;
            Json detail{{"f40_initial_bytes", match.f40_initial_bytes}, {"f42_initial_bytes", match.f42_initial_bytes},
                {"f42_plan_source", plan_source(match.f42_plan_source)},
                {"f42_resize_denials", match.f42_resize_denials},
                {"f40_handoff_bytes", bbo.f40_handoff_bytes}, {"matching_overlap_ns", match.overlap_ns},
                {"f42_exposed_ns", match.f42_exposed_ns}, {"repost_ns", match.repost_ns},
                {"f42_shared_budget_waits", bbo.shared_budget_waits}, {"f42_budget_retries", bbo.budget_retries},
                {"f42_assignment_workers", bbo.assignment_workers}};
            for (std::size_t metric = f40_episodes_ns; metric < timings.size(); ++metric) {
                const std::string_view name = stream_metrics[metric];
                if (name.starts_with("f40_") || name.starts_with("f42_")) detail[std::string(name)] = timings[metric];
            }
            stocks[cfg.score_codes[i]] = std::move(detail);
        }
    }
    return {{"complete", true}, {"date", date}, {"rows", values.size()}, {"factor_columns", OpeningFactorRow{}.size()},
        {"run_identity_sha256", store.identity_sha256()}, {"day_receipt_sha256", marker.sha256},
        {"resumed", false}, {"scored_stocks", scored.load()}, {"stock_checkpoint_files", 0},
        {"panel_sha256", panel_sha.sha256}, {"panel_bytes", panel_sha.bytes}, {"clock_receipts", clock_receipts},
        {"published_objects", 2 + 2 * clock_receipts.size()}, {"input_identities_sha256", commit.at("input_identities_sha256")},
        {"signed_factor_comparison", !cfg.reference.is_null()}, {"stock_worker_wall_seconds", score_ns.load() * 1e-9},
        {"publication_seconds", finish - publish_started}, {"business_wall_seconds", finish - start},
        {"pending_input_peak_bytes", staged_peak}, {"pipe_bytes", pipe_bytes.load()},
        {"clock_projection_peak_workers", clock_projection_workers},
        {"light_stock_overruns_50ms", light_overruns.load()}, {"queries", queries.json()},
        {"run_profile", std::move(profile)}};
}

void check_attempt(const std::string& attempt) {
    require(std::regex_match(attempt, std::regex("[A-Za-z0-9][A-Za-z0-9._-]{0,119}")), "invalid publication attempt");
}

Json run_fast(const DayClock& clock, const Campaign& campaign, Config first) {
    check_attempt(campaign.attempt);
    const auto live = first.live;
    const auto guarded = live || !environment("SIRUI_TRADING_EVENT_LOGS").empty();
    const auto scope = scope_observation(guarded);
    require(!live || (campaign.slots == 16 && !campaign.stop_days && !campaign.stop_stocks &&
        !campaign.test_heavy_delay && !campaign.test_io_delay), "live fast campaign requires 16 slots and no replay hooks");
    const auto ledger = ledger_binding(first);
    std::optional<ds::ResourceLedger::Lease> lease;
    if (!ledger.is_null()) {
        const ds::ResourceLedger resources(ledger.at("path").get<std::string>(),
            ledger.at("workers").get<unsigned>(), ledger.at("memory_bytes").get<std::uint64_t>());
        lease = resources.try_acquire(campaign.slots, campaign.memory, "sse340-production-fast");
        require(lease.has_value(), "account ledger rejected the shared SSE campaign budget");
    }
    const auto kernel_binding = [](const Config& cfg) {
        const auto& execution = cfg.identity.at("execution");
        if (cfg.subprocess)
            return Json::array({execution.at("probe_sha256"), execution.at("probe_dependencies")});
        return Json::array({execution.at("linked_core_sha256"), execution.value("linked_core_dependencies", Json::array())});
    };
    const auto kernel = kernel_binding(first);
    const auto same_execution = [&](const Config& cfg) {
        return cfg.live == live && cfg.subprocess == first.subprocess && ledger_binding(cfg) == ledger &&
            kernel_binding(cfg) == kernel;
    };
    const auto config_identity = [](const Config& cfg) {
        return digest(Json::array({cfg.identity, cfg.store_config, cfg.artifacts.string(), cfg.scratch.string()}));
    };
    std::vector<Json> results(campaign.days.size());
    std::vector<std::string> identities(results.size());
    // 同一端点的日期共用 A2 的连接缓存。不同 CA 或端点仍使用独立会话。
    Json s3_config;
    std::shared_ptr<pub::ObjectStore> s3_backend;
    const auto backend_for = [&](const Config& cfg) -> std::shared_ptr<pub::ObjectStore> {
        if (cfg.store_config.at("backend") != "s3") return storage(cfg);
        auto binding = cfg.store_config;
        binding.erase("prefix");
        if (binding.contains("ca_bundle")) binding["ca_bundle"] = resolve(cfg.directory, binding, "ca_bundle").string();
        if (s3_config != binding) {
            s3_backend = storage(cfg);
            s3_config = std::move(binding);
        }
        return s3_backend;
    };
    std::optional<OpeningRuntime> runtime;
    const auto startup = clock.elapsed();
    std::string previous;
    bool dynamic_graphs = !first.subprocess && !campaign.heavy_workers && campaign.memory >= 75 * gib;
    // Inspect all committed days before feeding any unaccepted date. A damaged
    // middle date must stop recovery before new market work begins.
    for (std::size_t i = 0; i < results.size(); ++i) {
        auto cfg = i == 0 ? first : Config(campaign.days[i], "production-fast", true);
        require(cfg.plan.date > previous && same_execution(cfg),
            "campaign requires chronological dates with the same input mode, transport and ledger");
        previous = cfg.plan.date;
        const auto& resources = cfg.identity.at("execution").at("resources");
        if (resources.contains("graph_overrides") && !resources.at("graph_overrides").empty())
            dynamic_graphs = false;
        identities[i] = config_identity(cfg);
        auto backend = backend_for(cfg);
        FastDay day(std::move(cfg), clock, 0, std::move(backend));
        if (auto restored = day.verify()) results[i] = std::move(*restored);
    }
    const auto preflight_seconds = clock.elapsed() - startup;
    if (!first.subprocess && std::ranges::any_of(results, [](const Json& result) { return result.is_null(); })) {
        scipy_openblas_set_num_threads64_(1);
        runtime.emplace(first.runtime.c_str(), frozen_runtime_sha256);
    }
    if (first.subprocess && setenv("OPENBLAS_NUM_THREADS", "1", 1))
        throw std::system_error(errno, std::generic_category(), "limit fallback OpenBLAS threads");
    // Keep the two day clocks, source buffers and base stock workspaces in a
    // bounded partition. Only the matching stages borrow the other partition.
    const auto matching_bytes = dynamic_graphs ? std::min(60 * gib, campaign.memory - 32 * gib) : 0;
    PhaseTrace campaign_trace;
    std::stop_source stop;
    PriorityPool pool(campaign.slots, campaign.memory, campaign.prefetch, matching_bytes);
    ClockPublicationWorkers clock_workers(clock_publication_workers);
    std::jthread publisher([&] {
        std::deque<std::future<void>> in_flight;
        const auto fail = [&](std::exception_ptr error) {
            pool.fail(error);
            stop.request_stop();
        };
        try {
            unsigned committed = 0;
            while (auto publication = pool.next_publication()) {
                if (campaign.stop_days) {
                    publication->work();
                    publication->work = {};
                    if (++committed == campaign.stop_days) throw Interrupted("stopped after a verified fast day COMMIT");
                    pool.published(publication->reservation);
                    continue;
                }
                while (!in_flight.empty() && in_flight.front().wait_for(std::chrono::seconds(0)) == std::future_status::ready) {
                    in_flight.front().get();
                    in_flight.pop_front();
                }
                in_flight.push_back(std::async(std::launch::async, [&, publication = std::move(*publication)]() mutable {
                    try {
                        publication.work();
                        publication.work = {};
                        pool.published(publication.reservation);
                    } catch (...) {
                        fail(std::current_exception());
                    }
                }));
            }
        } catch (...) {
            fail(std::current_exception());
        }
        for (auto& job : in_flight) job.wait();
    });
    // Each unaccepted entry is inspected before handing that entry to the publisher.
    try {
        std::shared_future<void> previous_commit;
        for (std::size_t i = 0; i < results.size(); ++i) {
            pool.check();
            if (!results[i].is_null()) continue;
            auto cfg = i == 0 ? first : Config(campaign.days[i], "production-fast", true);
            require(config_identity(cfg) == identities[i], "day configuration changed after campaign preflight");
            auto backend = backend_for(cfg);
            auto day = std::make_shared<FastDay>(std::move(cfg), clock, campaign.test_io_delay, std::move(backend));
            auto committed = std::make_shared<std::promise<void>>();
            pool.begin(i, day->reservation(), day->cfg.compute_bytes,
                [&, i, day, previous_commit, committed] {
                    try {
                        results[i] = day->publish(campaign.attempt, pool, previous_commit, campaign_trace);
                        committed->set_value();
                    } catch (...) {
                        committed->set_exception(std::current_exception());
                        throw;
                    }
                }, day->clock_reservation());
            previous_commit = committed->get_future().share();
            day->extract(i, pool, campaign, runtime ? &*runtime : nullptr, clock_workers, stop);
        }
    } catch (...) {
        pool.fail(std::current_exception());
        stop.request_stop();
    }
    pool.close();
    publisher.join();
    pool.check();
    auto metrics = pool.metrics();
    const auto publication_profile = campaign_trace.profile(live, true);
    metrics["compute_publish_overlap_seconds"] = publication_profile.at("source_score_overlap_ms").get<double>() / 1000;
    metrics["cross_day_overlap_seconds"] = publication_profile.at("cross_day_overlap_ms").get<double>() / 1000;
    for (const auto* field : {"source_score_overlap_ms", "source_extract_overlap_ms", "publication_exposed_ms",
            "clock_publish_wait_ms", "panel_slot_wait_ms", "clock_queue_wait_ms", "clock_cpu_slot_wait_ms", "clock_object_io_ms",
            "commit_order_wait_ms"})
        metrics[field] = publication_profile.at(field);
    metrics["clock_publication_workers"] = clock_publication_workers;
    metrics["async_clock_scratch_bound_bytes"] = async_clock_scratch_bound;
    std::uint64_t pipes = 0, stocks = 0;
    for (const auto& day : results) {
        pipes += day.value("pipe_bytes", std::uint64_t{});
        stocks += day.at("scored_stocks").get<std::uint64_t>();
    }
    const auto elapsed = clock.elapsed();
    const auto cpu = clock.cpu();
    metrics.update(Json{{"memory_limit_bytes", campaign.memory}, {"slots", campaign.slots},
        {"prefetch_days", campaign.prefetch}, {"wall_seconds", elapsed}, {"cpu_seconds", cpu},
        {"effective_cores", cpu / elapsed}, {"preflight_seconds", preflight_seconds},
        {"process_peak_rss_bytes", process_peak_rss_bytes()},
        {"pipe_bytes", pipes}, {"scored_stocks", stocks}, {"scope_resources", guarded ? scope_observation(true) : scope}});
    return {{"schema_version", "sse340-driver-campaign-result-v1"}, {"complete", true},
        {"days", std::move(results)}, {"metrics", std::move(metrics)}};
}

Campaign campaign_config(const fs::path& path, int argc, char** argv) {
    const auto document = Json::parse(read_bytes(path, mib));
    require(document.at("schema_version").get<std::string>() == "sse340-driver-campaign-v1", "unknown SSE campaign schema");
    Campaign plan;
    plan.attempt = document.at("attempt").get<std::string>();
    plan.slots = limit(document, "slots", 16, 6, 16);
    plan.prefetch = limit(document, "prefetch_days", 2, 1, 2);
    plan.memory = limit(document, "memory_bytes", fast_memory_limit, 256 * mib, fast_memory_limit);
    plan.light_rows = limit(document, "light_stock_max_rows", 256, 0, 10'000);
    if (document.contains("heavy_workers"))
        plan.heavy_workers = limit(document, "heavy_workers", 4, 1, plan.slots - 1);
    const auto& days = document.at("days");
    require(days.is_array() && !days.empty() && days.size() <= 601, "campaign requires 1–601 day configurations");
    for (const auto& day : days) plan.days.push_back(resolve(fs::absolute(path).parent_path(), {{"path", day}}, "path"));
    for (int i = 3; i < argc; ++i) {
        const std::string_view arg(argv[i]);
        require(i + 1 < argc, "missing campaign option argument");
        const std::string_view value(argv[++i]);
        if (arg == "--attempt") plan.attempt = value;
        else if (arg == "--stop-after-days") {
            const auto count = number(value);
            require(count && count <= days.size(), "invalid replay interruption day count");
            plan.stop_days = count;
        } else if (arg == "--test-heavy-delay-ms" || arg == "--test-io-delay-ms") {
            const auto delay = number(value);
            require(delay > 0 && delay <= 3000, "invalid campaign test delay");
            (arg == "--test-heavy-delay-ms" ? plan.test_heavy_delay : plan.test_io_delay) = delay;
        } else throw std::invalid_argument("unknown SSE campaign option");
    }
    return plan;
}

int run(int argc, char** argv) {
    require(argc >= 3, "usage: sse340_driver run|verify|campaign CONFIG [--mode audit|production-fast] [--attempt NAME]");
    const std::string_view command(argv[1]);
    const DayClock clock;
    if (command == "campaign") {
        const auto plan = campaign_config(argv[2], argc, argv);
        std::cout << run_fast(clock, plan, Config(plan.days.front(), "production-fast", true)).dump() << '\n';
        return 0;
    }
    require(command == "run" || command == "verify", "unknown SSE driver command");
    std::optional<std::string_view> mode;
    Hooks hooks;
    std::string attempt;
    for (int i = 3; i < argc; ++i) {
        const std::string_view arg(argv[i]);
        if (arg == "--stop-before-timing" || arg == "--stop-after-commit") hooks.commit = true;
        else if (arg == "--serial-pipeline") hooks.serial = true;
        else {
            require(i + 1 < argc, "missing SSE driver option argument");
            const std::string_view value(argv[++i]);
            if (arg == "--mode" && !mode) mode = value;
            else if (arg == "--attempt") attempt = value;
            else if (arg == "--stop-after-stock") {
                const auto count = number(value);
                require(count >= 1 && count <= std::numeric_limits<unsigned>::max(), "invalid test stock interruption count");
                hooks.stock = count;
            } else if (arg == "--stop-after-source") {
                const auto count = number(value);
                require(count >= 1 && count <= 4, "invalid test source interruption count");
                hooks.source = count;
            } else if (arg == "--corrupt-clock-readback") {
                const auto channel = number(value);
                require(channel >= 1 && channel <= 6, "invalid test clock channel");
                hooks.corrupt_clock = channel;
            } else if (arg == "--test-io-delay-ms") {
                const auto delay = number(value);
                require(delay <= 1000, "invalid test I/O delay");
                hooks.io_delay = delay;
            } else throw std::invalid_argument("unknown SSE driver option");
        }
    }
    const Config cfg(argv[2], mode);
    require(hooks.stock <= cfg.score_codes.size(), "invalid test stock interruption count");
    if (command == "run") {
        check_attempt(attempt);
        require(!cfg.live || (!hooks.stock && !hooks.source && !hooks.commit && !hooks.corrupt_clock && !hooks.io_delay),
            "interruption hooks are offline-only");
        require(cfg.online || (!hooks.serial && !hooks.corrupt_clock && !hooks.io_delay), "online clock options require the online mode");
    } else require(argc == (mode ? 5 : 3), "verify consumes only the day configuration and mode");
    if (cfg.fast) {
        require(!hooks.source && !hooks.serial && !hooks.corrupt_clock, "audit interruption options are unavailable in fast mode");
        if (command == "verify") {
            FastDay day(cfg, clock);
            const auto result = day.verify();
            require(result.has_value(), "there is no independently verified production-fast day COMMIT");
            std::cout << result->dump() << '\n';
        } else {
            Campaign plan;
            plan.days.emplace_back(argv[2]);
            plan.attempt = attempt;
            plan.stop_days = hooks.commit;
            plan.stop_stocks = hooks.stock;
            plan.test_io_delay = hooks.io_delay;
            const auto result = run_fast(clock, plan, cfg);
            auto day = result.at("days").at(0);
            day["metrics"] = result.at("metrics");
            if (!day.at("resumed").get<bool>()) {
                day["day_processing_wall_seconds"] = day.at("business_wall_seconds");
                day["business_wall_seconds"] = result.at("metrics").at("wall_seconds");
            }
            std::cout << day.dump() << '\n';
        }
        return 0;
    }
    PhaseTrace trace;
    auto objects = storage(cfg);
    if (cfg.online) objects = instrument_store(std::move(objects), trace, hooks.corrupt_clock, hooks.io_delay);
    pub::ReceiptStore store(*objects, cfg.artifacts, cfg.prefix, cfg.identity, cfg.feature_manifest);
    Day day(cfg, store, clock, trace, hooks, attempt);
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
