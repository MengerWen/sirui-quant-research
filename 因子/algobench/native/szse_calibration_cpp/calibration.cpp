#include "calibration.hpp"
#include "receipt_store.hpp"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <ctime>
#include <exception>
#include <fstream>
#include <iostream>
#include <mutex>
#include <regex>
#include <set>
#include <thread>

extern "C" int calibration_assignment_abi() noexcept;

namespace szse_calibration {
namespace {
using Clock = std::chrono::steady_clock;
constexpr std::string_view full_dates_sha = "1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1";
constexpr std::string_view fixed_kernel_sha = "3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac";
constexpr std::string_view fixed_stages_sha = "554196d6adb0ca63ea75ec69aaa73d391ae2a71cb8c77b24d692200985b6c26f";
constexpr std::string_view fixed_content_sha = "69c8d4fb76e8e45f1a82adb697f933a40346366a7a6ab87713b7067eb1193e98";
constexpr std::array stage_names{"episode", "anchor", "cost", "match_1"};
constexpr std::array group_names{"f16_priority_scales", "f31_bottleneck_threshold", "f40_matching_gates",
    "lambda40", "lambda42", "f85_depth_scale", "lambda_RV", "p03_depletion_scale"};

std::string sha_dates(std::span<const std::string> dates) {
    std::string lines;
    for (const auto& date : dates) lines += date + '\n';
    return publication::hash_bytes(lines).sha256;
}

fs::path relative_to(const fs::path& root, const Json& value) {
    return fs::absolute(root / fs::u8path(value.get<std::string>())).lexically_normal();
}

std::string utf8_path(const fs::path& path) {
    const auto text = path.generic_u8string();
    return {reinterpret_cast<const char*>(text.data()), text.size()};
}

std::string env(const char* name) {
    const auto* value = std::getenv(name);
    return value ? value : "";
}

template<class Work>
void parallel_stocks(const std::vector<StockDay>& stocks, unsigned workers, const Work& work) {
    std::atomic<std::size_t> next{0};
    std::atomic<bool> failed{false};
    std::mutex error_lock;
    std::exception_ptr error;
    {
        std::vector<std::jthread> threads;
        for (std::size_t i = 0; i < std::min<std::size_t>(workers, stocks.size()); ++i) {
            threads.emplace_back([&] {
                while (!failed.load(std::memory_order_relaxed)) {
                    const auto index = next.fetch_add(1, std::memory_order_relaxed);
                    if (index >= stocks.size()) break;
                    try {
                        work(index, stocks[index]);
                    } catch (const std::exception& ex) {
                        const std::scoped_lock lock(error_lock);
                        failed.store(true, std::memory_order_relaxed);
                        if (!error) error = std::make_exception_ptr(std::runtime_error(
                            stocks[index].date + "/" + stocks[index].code + ": " + ex.what()));
                    }
                }
            });
        }
    }
    if (error) std::rethrow_exception(error);
}

Json frozen_parameter_values(const Json& kernel) {
    Json values;
    const auto contract = scale_contract();
    for (const auto& [name, spec] : contract.items()) values[name] = kernel.at("scales").at(name).at("theta");
    return values;
}

struct Cohort {
    std::vector<StockDay> stocks;
    std::vector<std::string> dates;
    Json metrics = Json::object(), receipts = Json::object();
    std::uint64_t retained = 0;
};

void progress(const Json& manifest, const fs::path& root, Json fields) {
    if (manifest.contains("progress")) {
        const auto path = relative_to(root, manifest.at("progress"));
        publication::durable_bytes(path, publication::canonical_json(fields) + '\n');
    }
    std::clog << fields.dump() << '\n';
}

std::vector<szse344::ChannelMessage> channel_rows(const Json& day, const std::string& code) {
    const auto evidence = day.find("channel_evidence");
    if (evidence == day.end() || !evidence->contains(code)) return {};
    std::vector<szse344::ChannelMessage> result;
    for (const auto& row : evidence->at(code)) {
        if (!row.is_array() || row.size() != 3)
            throw std::invalid_argument("channel evidence requires [sequence,bid,ask]");
        const auto sequence = row.at(0).get<std::int64_t>();
        const auto bid = row.at(1).get<std::int64_t>(), ask = row.at(2).get<std::int64_t>();
        if ((!result.empty() && sequence <= result.back().sequence) || sequence <= 0
            || bid < 0 || ask < 0 || (bid == 0) != (ask == 0))
            throw std::invalid_argument("invalid stock channel evidence");
        result.push_back({sequence, bid, ask});
    }
    return result;
}

Cohort collect(const Json& manifest, const fs::path& root, const Json& contract, const Json& science,
               std::uint64_t input_budget, unsigned query_workers) {
    Cohort result;
    for (const auto& day : manifest.at("days")) {
        auto plan_document = day.at("plan");
        const auto date = plan_document.at("date").get<std::string>();
        if (!result.dates.empty() && date <= result.dates.back())
            throw std::invalid_argument("calibration dates must be strictly increasing");
        result.dates.push_back(date);
        const auto end = date + " 09:35:00";
        if (plan_document.contains("data_time_upper_bound") && plan_document.at("data_time_upper_bound") != end)
            throw std::invalid_argument("calibration uses the open-five-minute source cutoff");
        plan_document["data_time_upper_bound"] = end;
        const auto plan = source::Plan::from_json(plan_document);
        if (plan.tables.size() != 3 || plan.codes.empty())
            throw std::invalid_argument("calibration requires exactly three source tables and a stock pool");
        for (const auto& table : plan.tables)
            if (!table.intervals.empty()) throw std::invalid_argument("calibration requires pre-open context");
        source::Options options;
        options.query_workers = query_workers;
        const auto fetch = [&]() {
            if (day.contains("replay_tables")) {
                std::map<std::string, fs::path> paths;
                for (const std::string name : {"order", "trade", "cancel"})
                    paths.emplace(name, relative_to(root, day.at("replay_tables").at(name)));
                return source::replay_source(paths);
            }
            const auto& live = manifest.at("doris");
            return source::doris_source(relative_to(root, live.at("calendar")), query_workers,
                                        relative_to(root, live.at("prepared_client")));
        }();
        Json identities = Json::object(), no_evidence = Json::array();
        std::size_t evidence = 0;
        const auto telemetry = source::stream(plan, fetch, [&](source::Stock input) {
            const auto& stock = day.at("stocks").at(input.code);
            auto normalized = normalize(input, stock.at("metadata"), stock.at("raw_units_per_tick").get<std::int64_t>(),
                                        channel_rows(day, input.code));
            const auto retained = normalized.events.capacity() * sizeof(szse344::Event)
                + normalized.replay.orders.capacity() * sizeof(szse344::Order)
                + normalized.replay.slots.capacity() * sizeof(szse344::EventSlots);
            if (retained > input_budget - result.retained)
                throw std::length_error("normalized event and replay budget exceeded");
            result.retained += retained;
            const auto identity = source::identities_sha256(normalized.input);
            if (day.contains("expected_input_sha256"))
                source::verify_sha256(identity, day.at("expected_input_sha256").at(input.code).get<std::string>());
            identities[input.code] = identity;
            if (normalized.events.empty()) no_evidence.push_back(input.code);
            else ++evidence;
            result.stocks.push_back(std::move(normalized));
        }, options);
        if (!evidence || identities.size() != plan.codes.size())
            throw std::runtime_error("day stock coverage differs: " + date);
        std::sort(no_evidence.begin(), no_evidence.end());
        result.metrics[date] = telemetry.json();
        result.receipts[date] = {{"scientific_code_sha256", science.at("content_sha256")},
            {"replay_options", contract.at("replay_options")}, {"resolved_replay_options", contract.at("resolved_replay_options")},
            {"worker_lineage_sha256", hash(identities)}, {"expected_stock_days", plan.codes.size()},
            {"evidence_stock_days", evidence}, {"no_evidence_codes", no_evidence}, {"rejected_stock_days", 0},
            {"input_sha256_by_stock", identities}};
        progress(manifest, root, {{"phase", "source_day"}, {"date", date}, {"stocks", identities.size()}});
    }
    if (result.dates.empty()) throw std::invalid_argument("calibration date inventory is empty");
    std::sort(result.stocks.begin(), result.stocks.end(), [](const StockDay& a, const StockDay& b) {
        return std::tie(a.date, a.code) < std::tie(b.date, b.code);
    });
    return result;
}

struct StageResult {
    StageParameters parameters;
    Json document;
};

StageResult calibrate_f40(const Cohort& cohort, const Scales& scales, std::int64_t workspace, unsigned workers,
                          const Json& job, const fs::path& root, const Json& fixed, Json& timing) {
    StageParameters parameters;
    double theta_length = 1.0 / ln2;
    Json stages = Json::array(), rounds = Json::array(), daily_audit = Json::object();
    const std::array probabilities{.99, .999, .05, .5};
    for (std::size_t i = 0; i < stage_names.size(); ++i) {
        const auto name = stage_names[i];
        const auto started = Clock::now();
        auto input = parameters;
        auto theta = theta_length;
        if (!fixed.is_null()) {
            const auto& stage = fixed.at("stages").at(i);
            if (stage.at("stage") != name) throw std::invalid_argument("frozen F40 stage order differs");
            input = StageParameters::from_json(stage.at("input_parameters"));
            theta = stage.at("theta40_L_input").get<double>();
        }
        std::vector<Supports> per_stock(cohort.stocks.size());
        std::vector<Json> audit(cohort.stocks.size());
        parallel_stocks(cohort.stocks, workers, [&](std::size_t index, const StockDay& stock) {
            per_stock[index] = reduce_observations(f40_observations(stock, scales, input, name, workspace, audit[index]));
        });
        Days days;
        std::map<std::string, Json> per_day;
        std::set<std::string> support_ids;
        for (std::size_t index = 0; index < per_stock.size(); ++index) {
            auto& stocks = per_stock[index];
            for (const auto& [id, run] : stocks) {
                support_ids.insert(id);
                audit[index]["supports"][id] = quality(run);
            }
            const auto& date = cohort.stocks[index].date;
            days[date].push_back(std::move(stocks));
            per_day[date].push_back(std::move(audit[index]));
        }
        Json output, receipts;
        for (const auto& [date, rows] : per_day) {
            Json counts = Json::object();
            Json eligible = Json::object();
            Json matching = Json::object();
            for (const auto& row : rows) {
                for (const auto key : {"episodes", "candidates", "retained_candidates", "matches",
                                       "path_count", "single_edge_paths"}) {
                    if (row.contains(key))
                        counts[key] = counts.value(key, std::uint64_t{0}) + row.at(key).get<std::uint64_t>();
                }
                for (const auto& [id, support] : row.at("supports").items())
                    eligible[id] = eligible.value(id, std::uint64_t{0}) + support.at("eligible_observations").get<std::uint64_t>();
                if (row.contains("matching_sha256")) matching[row.at("code").get<std::string>()] = row.at("matching_sha256");
            }
            auto& daily = daily_audit[name][date];
            daily = {{"stock_days", rows.size()}, {"counts", counts}, {"eligible_observations", eligible},
                     {"stock_results_sha256", hash(rows)}};
            if (!matching.empty()) daily["matching_sha256"] = hash(matching);
            receipts[date] = hash(daily);
        }
        for (const auto& id : support_ids) {
            auto support = reduce_days(days, id);
            if (support.values.empty()) throw std::runtime_error(std::string("F40 ") + name + " has empty support: " + id);
            output[id] = quantiles(support, std::array{probabilities[i]})[0];
        }
        stages.push_back({{"stage", name}, {"input_parameters", input.json(scales)}, {"theta40_L_input", theta},
                          {"quantiles", output}, {"daily_receipt_hashes", receipts}});
        if (i == 0) {
            parameters.episode_wall = std::ceil(output.at("episode_wall_seconds").get<double>() * 1e9) / 1e9;
            parameters.episode_gap = static_cast<std::int64_t>(std::ceil(output.at("episode_event_gate").get<double>()));
        } else if (i == 1) {
            parameters.search_wall = std::ceil(output.at("search_wall_seconds").get<double>() * 1e9) / 1e9;
            parameters.search_gap = static_cast<std::int64_t>(std::ceil(output.at("search_event_gate").get<double>()));
            parameters.maximum_price = std::ceil(output.at("price_upper_ticks").get<double>());
        } else if (i == 2) {
            parameters.penalty = output.at("lambda40").get<double>();
        } else {
            theta_length = output.at("theta40_L").get<double>();
            rounds.push_back({{"round", 1}, {"theta40_L_input", theta}, {"theta40_L_output", theta_length},
                              {"parameters", input.json(scales)}, {"daily_receipt_hashes", receipts}});
        }
        timing[name] = std::chrono::duration<double>(Clock::now() - started).count();
        progress(job, root, {{"phase", "f40"}, {"stage", name}, {"days", cohort.dates.size()}});
    }
    Json result{{"schema_version", "open5m-f40-staged-single-match-v2"}, {"business_revision", job.at("revision")},
        {"dates", cohort.dates}, {"selected_dates_sha256", sha_dates(cohort.dates)}, {"stages", stages},
        {"parameters", parameters.json(scales)}, {"rounds", rounds}, {"theta40_L", theta_length},
        {"daily_audit", daily_audit}};
    if (!fixed.is_null()) result["fixed_stage_inputs_sha256"] = fixed.at("content_sha256");
    result["content_sha256"] = hash(result);
    return {parameters, result};
}

Json setup_science(const Json& job, const fs::path& root) {
    Json files = Json::object();
    for (const auto& [name, path] : job.at("scientific_files").items())
        files[name] = publication::hash_file(relative_to(root, path)).sha256;
    if (files.empty()) throw std::invalid_argument("science source inventory is empty");
    Json science{{"schema_version", "open5m-calibration-scientific-code-v1"}, {"files", files}};
    science["content_sha256"] = hash(science);
    return science;
}

Json reference_for(const Json& store_root, std::string_view name, const publication::Digest& digest,
                   bool timing_only) {
    Json result{{"path", utf8_path(fs::u8path(store_root.get<std::string>()) / fs::u8path(name))},
                {"sha256", digest.sha256}};
    if (timing_only) result["timing_only"] = true;
    return result;
}
}  // namespace

Json calibrate(const Json& job, const fs::path& manifest) {
    if (job.at("schema_version") != "szse-open5m-calibration-job-v1"
        || !std::regex_match(job.at("revision").get<std::string>(), std::regex("[a-f0-9]{40}")))
        throw std::invalid_argument("unknown calibration job schema");
    const auto root = manifest.parent_path();
    const auto contract = read_verified(job.at("contract"));
    const auto science = setup_science(job, root);
    const auto workers = job.value("workers", 12U);
    const auto query_workers = job.value("query_workers", 2U);
    const auto graph_bytes = job.value("graph_bytes_per_worker", 1LL << 30);
    const auto input_bytes = job.value("retained_input_bytes", 48ULL << 30);
    if (!workers || workers > 16 || !query_workers || query_workers > 2 || graph_bytes < 64LL << 20
        || graph_bytes > 16LL << 30 || input_bytes < 1 * (1ULL << 20) || input_bytes > 80ULL << 30
        || static_cast<std::uint64_t>(graph_bytes) * workers + input_bytes > 88ULL << 30)
        throw std::invalid_argument("worker, retained input, or workspace budget differs");
    const auto calendar = contract.at("full_calendar").get<std::vector<std::string>>();
    if (calendar.size() != 601 || sha_dates(calendar) != full_dates_sha)
        throw std::invalid_argument("frozen 601-day calendar differs");
    std::vector<std::string> requested_dates;
    for (const auto& day : job.at("days")) requested_dates.push_back(day.at("plan").at("date").get<std::string>());
    const auto fixed = job.value("fixed_upstream", Json(nullptr));
    const auto date_start = std::search(calendar.begin(), calendar.end(), requested_dates.begin(), requested_dates.end());
    const bool bounded = requested_dates.size() != calendar.size();
    if (requested_dates.empty() || date_start == calendar.end()
        || (bounded && requested_dates.size() > 5) || (!bounded && !fixed.is_null()))
        throw std::invalid_argument("expected the full calendar or one to five consecutive formal dates");
    const auto started = Clock::now();
    const auto cpu_started = std::clock();
    Json wall;
    auto cohort = collect(job, root, contract, science, input_bytes, query_workers);
    wall["source_and_normalization"] = std::chrono::duration<double>(Clock::now() - started).count();
    const std::string evaluation = bounded ? "bounded_interval_observational" : "full_period_observational";
    const auto dates_sha = sha_dates(cohort.dates);
    Json kernel{{"schema_version", bounded ? "open5m-xshe-bounded-kernel-v1" : "formal_kernel_scales_open5m_2024_2026q2_v1"},
        {"dates", cohort.dates}, {"selected_dates_sha256", dates_sha}, {"business_revision", job.at("revision")},
        {"evaluation_kind", evaluation}, {"feature_scope_identity", contract.at("feature_scope_identity")},
        {"replay_options", contract.at("replay_options")}, {"scientific_code", science},
        {"input_policy", {{"labels_or_returns_read", false}}}, {"daily_replay_receipts", cohort.receipts},
        {"candidate_policy", {{"sequence", "seq_both"}, {"sequence_pooling", "shared"},
            {"pair_candidate_window_nanoseconds", horizon}, {"pair_candidate_window_events", nullptr},
            {"wall_boundary", "inclusive"}, {"quantity_gate_fraction", 0.1}, {"ordinary_price_hard_gate", false}}},
        {"estimator", {{"levels", {"stock_day", "date", "full_period"}}, {"positive_distance_only", true},
            {"kernel", "exp(-d/theta)"}, {"p", 1}, {"anchor_weight", 0.5}}}};
    auto stage_started = Clock::now();
    {
        std::vector<Json> stocks(cohort.stocks.size());
        parallel_stocks(cohort.stocks, workers, [&](std::size_t index, const StockDay& stock) {
            stocks[index] = kernel_observations(stock);
        });
        const auto fit = fit_scales(cohort.dates, stocks);
        kernel["scales"] = fit.at("scales");
        kernel["date_medians"] = fit.at("date_medians");
        kernel["stock_day_count"] = fit.at("stock_day_count");
        kernel["stock_summary_sha256"] = hash(Json(stocks));
    }
    auto scales = Scales::from_json(frozen_parameter_values(kernel));
    Json frozen_stages;
    if (!fixed.is_null()) {
        if (fixed.at("kernel").at("sha256") != fixed_kernel_sha || fixed.at("stages").at("sha256") != fixed_stages_sha)
            throw std::invalid_argument("fixed inputs differ from signed v7 objects");
        const auto upstream = read_verified(fixed.at("kernel"));
        frozen_stages = read_verified(fixed.at("stages"));
        if (upstream.at("dates") != calendar || frozen_stages.at("dates") != calendar
            || frozen_stages.at("content_sha256") != fixed_content_sha)
            throw std::invalid_argument("fixed v7 upstream contract differs");
        scales = Scales::from_json(frozen_parameter_values(upstream));
    }
    if (bounded) {
        kernel["timing_only"] = true;
        kernel["full_calendar"] = calendar;
    }
    kernel["bundle_sha256"] = hash(kernel);
    wall["kernel_fit"] = std::chrono::duration<double>(Clock::now() - stage_started).count();
    progress(job, root, {{"phase", "kernel_fit"}, {"stocks", cohort.stocks.size()}});

    stage_started = Clock::now();
    std::vector<Supports> per_stock(cohort.stocks.size());
    parallel_stocks(cohort.stocks, workers, [&](std::size_t index, const StockDay& stock) {
        per_stock[index] = reduce_observations(structural_observations(stock, scales, graph_bytes));
    });
    Days days;
    std::map<std::string, std::vector<Json>> metadata;
    for (std::size_t i = 0; i < per_stock.size(); ++i) {
        const auto& stock = cohort.stocks[i];
        days[stock.date].push_back(std::move(per_stock[i]));
        auto info = stock.metadata;
        info["code"] = stock.code;
        metadata[stock.date].push_back(std::move(info));
    }
    auto groups = structural_groups(days, metadata);
    days.clear();
    wall["structural"] = std::chrono::duration<double>(Clock::now() - stage_started).count();
    progress(job, root, {{"phase", "structural"}, {"stocks", cohort.stocks.size()}});
    const auto f40 = calibrate_f40(cohort, scales, graph_bytes, workers, job, root, frozen_stages, wall);
    const auto& p = f40.parameters;
    groups["f40_matching_gates"] = {{"group_id", "f40_matching_gates"},
        {"method_id", "positive_weighted_p99_p999_single_match_path_v2"}, {"fallback_counts", Json::object()},
        {"values", {{"episode_wall_seconds", p.episode_wall}, {"episode_event_gate", p.episode_gap},
            {"search_wall_seconds", p.search_wall}, {"search_event_gate", p.search_gap},
            {"price_upper_ticks", static_cast<std::int64_t>(p.maximum_price)}, {"theta40_L", f40.document.at("theta40_L")},
            {"merge_rounds", 1}}},
        {"sample_quality", {{"stages", f40.document.at("stages")}, {"rounds", f40.document.at("rounds")}}}};
    groups["lambda40"] = {{"group_id", "lambda40"}, {"method_id", "candidate_episode_positive_weighted_p05_v1"},
        {"fallback_counts", Json::object()}, {"values", {{"lambda40", p.penalty}}},
        {"sample_quality", {{"stages", Json::array({f40.document.at("stages").at(2)})}}}};

    stage_started = Clock::now();
    const auto& options = job.at("output");
    const auto backend = options.value("backend", std::string("file"));
    if (backend != "file" && backend != "s3") throw std::invalid_argument("invalid publication backend");
    const auto destination = relative_to(root, options.at("root"));
    const auto prefix = options.contains("key_prefix") ? options.at("key_prefix").get<std::string>() + "/" : "";
    const auto store = backend == "s3"
        ? publication::s3_store({options.at("endpoint").get<std::string>(), options.at("bucket").get<std::string>(),
            options.value("region", std::string("us-east-1")), env("AWS_ACCESS_KEY_ID"),
            env("AWS_SECRET_ACCESS_KEY"), env("AWS_SESSION_TOKEN"), {}})
        : publication::file_store(destination);
    if (store->head(prefix + "receipt.json"))
        throw std::invalid_argument("output already signed; use verify or choose a fresh run key");
    const auto logical_root = Json(utf8_path(destination / fs::u8path(prefix)));
    Json artifacts;
    const auto publish = [&](std::string_view name, const Json& document) {
        const auto bytes = publication::canonical_json(document) + '\n';
        const auto digest = publication::publish_bytes(*store, prefix + std::string(name), bytes);
        artifacts[name] = {{"sha256", digest.sha256}, {"bytes", digest.bytes}};
        return digest;
    };
    const auto kernel_source = reference_for(logical_root, "kernel.json", publish("kernel.json", kernel), bounded);
    Json group_sources;
    for (const auto name : group_names) {
        group_sources[name] = {{"source", bounded ? "corrected_replay_interval_estimate" : "corrected_replay_full_period_estimate"},
            {"dates", cohort.dates}, {"dates_sha256", dates_sha}};
    }
    Json structural{{"schema_version", bounded ? "open5m-xshe-bounded-structural-v1"
        : "open5m-structural-calibration-corrected-344-bundle-v1"},
        {"calibration_status", "complete"}, {"business_revision", job.at("revision")},
        {"dates", cohort.dates}, {"selected_date_count", cohort.dates.size()}, {"selected_dates_sha256", dates_sha},
        {"evaluation_kind", evaluation}, {"feature_scope_identity", contract.at("feature_scope_identity")},
        {"replay_options", contract.at("replay_options")}, {"scientific_code", science},
        {"input_policy", {{"labels_or_returns_read", false}}}, {"daily_replay_receipts", cohort.receipts},
        {"parameter_groups", groups}, {"active_parameter_groups", group_names},
        {"parameter_contracts", contract.at("parameter_contracts")}, {"execution_contract", contract.at("execution_contract")},
        {"kernel_source", fixed.is_null() ? kernel_source : fixed.at("kernel")},
        {"factor_bank_parameter_conformance", true},
        {"parameter_validation_scope", "structural_support_and_stage_contracts"},
        {"group_sources", group_sources}, {"f40_staged_content_sha256", f40.document.at("content_sha256")}};
    if (bounded) structural["timing_only"] = true;
    if (!fixed.is_null()) {
        structural["fixed_stage_sources"] = fixed;
        structural["fixed_stage_inputs_sha256"] = fixed_content_sha;
    }
    const auto structural_source = reference_for(logical_root, "structural.json", publish("structural.json", structural), bounded);
    const auto runtime = build_runtime(contract, kernel, structural,
        {{"kernel", kernel_source}, {"structural", structural_source}});
    const auto consumer = verify_runtime(runtime, kernel, structural);
    publish("f40_stages.json", f40.document);
    publish("runtime.json", runtime);
    wall["publication"] = std::chrono::duration<double>(Clock::now() - stage_started).count();
    Json receipt{{"schema_version", "szse-open5m-calibration-receipt-v1"}, {"revision", job.at("revision")},
        {"dates", cohort.dates}, {"manifest_sha256", publication::hash_file(manifest).sha256},
        {"artifacts", artifacts}, {"source_metrics", cohort.metrics}, {"worker_count", workers},
        {"legacy_calibration_assignment_abi", calibration_assignment_abi()},
        {"retained_event_and_replay_bytes", cohort.retained}, {"phase_wall_seconds", wall},
        {"process_cpu_seconds", static_cast<double>(std::clock() - cpu_started) / CLOCKS_PER_SEC},
        {"factor_scale_readback", consumer}};
    receipt["content_sha256"] = hash(receipt);
    publication::publish_bytes(*store, prefix + "receipt.json", publication::canonical_json(receipt) + '\n');
    const auto verified = verify_output(*store, prefix);
    auto result = verified;
    result["business_wall_seconds"] = std::chrono::duration<double>(Clock::now() - started).count();
    result["date_count"] = cohort.dates.size();
    result["runtime_path"] = utf8_path(destination / fs::u8path(prefix) / "runtime.json");
    progress(job, root, {{"phase", "complete"}, {"days", cohort.dates.size()}});
    return result;
}
}  // namespace szse_calibration
