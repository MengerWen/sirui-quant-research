#include "calibration.hpp"
#include "frozen_contract.hpp"
#include "receipt_store.hpp"

#include <atomic>
#include <chrono>
#include <ctime>
#include <iostream>
#include <mutex>
#include <regex>
#include <set>
#include <thread>

extern "C" int calibration_assignment_abi() noexcept;

namespace sse_calibration {
namespace {

using Clock = std::chrono::steady_clock;
using szse_calibration::quality;
using szse_calibration::quantiles;
using szse_calibration::reduce_days;
using szse_calibration::reduce_observations;
constexpr double default_length = 1.0 / 0x1.62e42fefa39efp-1;
const Json contract = Json::parse(frozen_contract);

fs::path relative_to(const fs::path& root, const Json& path) {
    return fs::absolute(root / fs::u8path(path.get<std::string>())).lexically_normal();
}

template<class Work>
void parallel(std::size_t count, unsigned workers, const Work& work) {
    if (workers == 1 || count == 1) {
        for (std::size_t i = 0; i < count; ++i) work(i);
        return;
    }
    std::atomic<std::size_t> next{0};
    std::atomic<bool> failed{false};
    std::exception_ptr error;
    std::mutex errors;
    {
        std::vector<std::jthread> threads;
        for (std::size_t worker = 0; worker < std::min<std::size_t>(count, workers); ++worker) {
            threads.emplace_back([&] {
                while (!failed.load(std::memory_order_relaxed)) {
                    const auto i = next.fetch_add(1, std::memory_order_relaxed);
                    if (i >= count) return;
                    try {
                        work(i);
                    } catch (...) {
                        std::scoped_lock lock(errors);
                        if (!error) error = std::current_exception();
                        failed.store(true, std::memory_order_relaxed);
                    }
                }
            });
        }
    }
    if (error) std::rethrow_exception(error);
}

struct StockResult {
    Json kernel;
    Supports structural;
    std::array<Supports, 4> stages;
    std::array<Json, 4> audit;
};

struct Day {
    std::string date;
    std::vector<StockDay> stocks;
    std::vector<StockResult> results;
    Json source, metadata = Json::array(), universe = Json::array();
};

struct Fixed {
    Json kernel, stages;
    std::string kernel_sha;
    std::array<StageParameters, 4> inputs;
    std::array<double, 4> lengths;
};

std::optional<Fixed> fixed_inputs(const Json& job, const fs::path& root) {
    if (!job.contains("fixed_upstream")) return {};
    const auto& upstream = job.at("fixed_upstream");
    Fixed fixed;
    fixed.kernel = read_verified(upstream.at("kernel"), root);
    fixed.stages = read_verified(upstream.at("stages"), root);
    fixed.kernel_sha = upstream.at("kernel").at("sha256").get<std::string>();
    verify_hash(fixed.kernel, "bundle_sha256");
    verify_hash(fixed.stages, "content_sha256");
    if (fixed.kernel.at("scope_sha256") != scope_sha || fixed.kernel.at("dates") != fixed.stages.at("dates")
            || fixed.stages.at("schema_version") != "open5m-f40-staged-single-match-v2"
            || fixed.stages.at("stages").size() != stage_names.size())
        throw std::invalid_argument("fixed upstream scope, dates or stage schema differs");
    const auto scales = Scales::from_json(kernel_values(fixed.kernel));
    for (std::size_t i = 0; i < stage_names.size(); ++i) {
        const auto& row = fixed.stages.at("stages").at(i);
        if (row.at("stage") != stage_names[i]) throw std::invalid_argument("fixed F40 stage order differs");
        auto params = StageParameters::from_json(row.at("input_parameters"));
        params.scales = scales;
        fixed.inputs[i] = params;
        fixed.lengths[i] = row.at("theta40_L_input").get<double>();
        if (!(fixed.lengths[i] > 0) || !std::isfinite(fixed.lengths[i]))
            throw std::invalid_argument("fixed F40 path scale is invalid");
    }
    return fixed;
}

Day collect_day(const Json& input, const Json& job, const fs::path& root, unsigned query_workers,
        std::uint64_t budget, std::uint64_t& retained) {
    auto plan_document = input.at("plan");
    const auto date = plan_document.at("date").get<std::string>();
    const auto cutoff = date + " 09:35:00";
    if (plan_document.value("data_time_upper_bound", cutoff) != cutoff)
        throw std::invalid_argument("SSE calibration uses the opening cutoff");
    plan_document["data_time_upper_bound"] = cutoff;
    const auto plan = feed::Plan::from_json(plan_document);
    if (plan.tables.size() != 3 || plan.codes.empty()
            || std::ranges::any_of(plan.tables, [](const auto& table) { return !table.intervals.empty(); }))
        throw std::invalid_argument("SSE calibration requires the three context tables and exact stock inventory");
    const auto clocks = read_clocks(read_verified(input.at("clock"), root), date);
    const auto& phase = input.at("phase");
    const auto transport = [&]() {
        if (input.contains("replay_tables")) {
            std::map<std::string, fs::path> tables;
            for (const std::string name : {"order", "trade", "cancel"})
                tables.emplace(name, relative_to(root, input.at("replay_tables").at(name)));
            return feed::replay_source(tables);
        }
        const auto& doris = job.at("doris");
        return feed::doris_source(relative_to(root, doris.at("calendar")), query_workers,
            relative_to(root, doris.at("prepared_client")));
    }();
    Day day;
    day.date = date;
    feed::Options options;
    options.query_workers = query_workers;
    const auto metrics = feed::stream(plan, transport, [&](feed::Stock input_stock) {
        auto stock = [&] {
            const auto& status = input.contains("phase_by_stock") ? input.at("phase_by_stock").at(input_stock.code) : phase;
            try {
                return normalize(input_stock, status, clocks, 100);
            } catch (const std::exception& error) {
                throw std::runtime_error(date + "/" + input_stock.code + ": " + error.what());
            }
        }();
        if (input.contains("expected_input_sha256"))
            feed::verify_sha256(stock.input_sha, input.at("expected_input_sha256").at(stock.code).get<std::string>());
        const auto size = stock.retained_bytes();
        if (size > budget - retained) throw std::length_error("retained SSE opening replay budget exceeded");
        retained += size;
        day.stocks.push_back(std::move(stock));
    }, options);
    std::ranges::sort(day.stocks, {}, &StockDay::code);
    Json identities = Json::object(), no_evidence = Json::array(), excluded = Json::array();
    for (const auto& stock : day.stocks) {
        identities[stock.code] = stock.input_sha;
        Json metadata{{"code", stock.code}, {"exchange", "XSHG"},
            {"board", stock.code.starts_with("688") ? "STAR" : "Main"}, {"liquidity", "global"}};
        day.universe.push_back(metadata);
        if (stock.replay.excluded) excluded.push_back(stock.code);
        else if (stock.replay.events.empty()) no_evidence.push_back(stock.code);
        else day.metadata.push_back(std::move(metadata));
    }
    if (identities.size() != plan.codes.size() || day.metadata.empty())
        throw std::runtime_error("SSE input coverage differs: " + date);
    std::erase_if(day.stocks, [&](const auto& stock) {
        if (!stock.replay.excluded && !stock.replay.events.empty()) return false;
        retained -= stock.retained_bytes();
        return true;
    });
    day.source = {{"input_sha256_by_stock", identities}, {"no_evidence_codes", no_evidence}, {"excluded_codes", excluded},
        {"clock_sha256", input.at("clock").at("sha256")}, {"metrics", metrics.json()}};
    day.results.resize(day.stocks.size());
    return day;
}

void collect_stage(StockResult& result, const StockDay& stock, const Evaluation& eval,
        const StageParameters& input, std::size_t stage, Integer workspace, bool selected) {
    auto& audit = result.audit[stage];
    result.stages[stage] = reduce_observations(f40_observations(stock, eval, input, stage, workspace, audit));
    if (!selected) audit.erase("selected");
    for (const auto& [name, run] : result.stages[stage]) audit["supports"][name] = quality(run);
}

Json reduce_stage(std::vector<Day>& days, std::size_t stage, const StageParameters& params,
        double length, Json& audit, bool details) {
    Days by_date;
    Json hashes = Json::object();
    std::set<std::string> support_ids;
    for (auto& day : days) {
        auto& runs = by_date[day.date];
        Json counts = Json::object(), eligible = Json::object(), stock_audits = Json::array();
        for (auto& stock : day.results) {
            for (const auto& [name, run] : stock.stages[stage]) {
                support_ids.insert(name);
                eligible[name] = eligible.value(name, Integer{0}) + run.eligible;
            }
            for (const auto key : {"episodes", "candidates", "retained_candidates", "matches",
                    "path_count", "single_edge_paths", "simple_path_edges", "nonzero_orders"}) {
                if (stock.audit[stage].contains(key))
                    counts[key] = counts.value(key, Integer{0}) + stock.audit[stage].at(key).get<Integer>();
            }
            runs.push_back(std::move(stock.stages[stage]));
            stock_audits.push_back(std::move(stock.audit[stage]));
        }
        auto& row = audit[stage_names[stage]][day.date];
        row = {{"stock_days", runs.size()}, {"counts", counts}, {"eligible_observations", eligible},
               {"stock_results_sha256", hash(stock_audits)}};
        if (details) row["stocks"] = std::move(stock_audits);
        hashes[day.date] = hash(row);
    }
    Json values = Json::object();
    for (const auto& name : support_ids) {
        const auto support = reduce_days(by_date, name);
        if (!support.eligible) throw std::invalid_argument(std::string("F40 ") + stage_names[stage] + " support empty: " + name);
        values[name] = quantiles(support, std::array{stage_quantiles[stage]})[0];
    }
    return {{"stage", stage_names[stage]}, {"input_parameters", params.json()}, {"theta40_L_input", length},
        {"quantiles", values}, {"daily_receipt_hashes", hashes}};
}

Json group(const char* id, const char* method, Json values, Json sample) {
    return {{"group_id", id}, {"method_id", method}, {"values", std::move(values)},
            {"sample_quality", std::move(sample)}, {"fallback_counts", Json::object()}};
}

Json make_structural_groups(std::vector<Day>& days, const Json& stages) {
    Days by_date;
    std::map<std::string, std::vector<Json>> metadata;
    Json history = Json::object(), variants = Json::object();
    for (auto& day : days) {
        for (auto& stock : day.results) by_date[day.date].push_back(std::move(stock.structural));
        metadata[day.date] = day.metadata.get<std::vector<Json>>();
        for (auto info : day.universe) {
            const auto code = info.at("code").get<std::string>();
            if (history.contains(code)) continue;
            info.erase("code");
            info["date"] = day.date;
            history[code] = Json::array({std::move(info)});
        }
    }
    for (const std::string variant : {"px", "act"}) {
        const auto support = reduce_days(by_date, "lambda42_" + variant);
        const auto q = quantiles(support, std::array{.01, .05, .1});
        variants[variant] = {{"0.01", q[0]}, {"0.05", q[1]}, {"0.1", q[2]}};
    }
    auto groups = szse_calibration::structural_groups(by_date, metadata);
    groups["f85_depth_scale"]["values"]["stock_metadata_history"] = std::move(history);
    const auto& p = stages.at("parameters");
    groups["f40_matching_gates"] = group("f40_matching_gates", "positive_weighted_p99_p999_single_match_path_v2",
        {{"episode_wall_seconds", p.at("f40_episode_wall_seconds")}, {"episode_event_gate", p.at("f40_episode_event_gap")},
            {"search_wall_seconds", p.at("f40_search_wall_seconds")}, {"search_event_gate", p.at("f40_search_event_gap")},
            {"price_upper_ticks", p.at("f40_price_upper_ticks")}, {"theta40_L", stages.at("theta40_L")}, {"merge_rounds", 1}},
        {{"stages", stages.at("stages")}});
    groups["lambda40"] = group("lambda40", "candidate_episode_positive_weighted_p05_v1",
        {{"lambda40", p.at("lambda40")}}, {{"stages", Json::array({stages.at("stages").at(2)})}});
    for (auto& item : groups) item["calibrated_exchanges"] = Json::array({"XSHG"});
    return {{"groups", groups}, {"variants", variants}};
}

}  // namespace

Json fit_kernel(std::span<const std::string> dates, std::span<const Json> rows, const std::string& revision,
        bool timing, const Json& identities) {
    auto estimate = szse_calibration::fit_scales(dates, rows);
    auto& marketability = estimate["scales"]["theta_marketability_ticks"];
    marketability["source_column"] = "public_entry_gap_ticks";
    marketability["lane"] = "public_soft_entry_once";
    Json distance_counts = Json::object();
    for (const auto& row : rows) {
        auto& counts = distance_counts[row.at(0).get<std::string>()];
        std::size_t column = 2;
        for (const auto& scale : estimate.at("scales").items()) {
            const auto& summary = row.at(column++);
            auto& totals = counts[scale.key()];
            if (totals.is_null()) totals = {{"positive", 0}, {"zero", 0}, {"missing", 0}};
            totals["positive"] = totals.at("positive").get<Integer>() + summary.at(1).get<Integer>();
            totals["zero"] = totals.at("zero").get<Integer>() + summary.at(2).get<Integer>();
            totals["missing"] = totals.at("missing").get<Integer>() + summary.at(3).get<Integer>();
        }
    }
    Json result{{"schema_version", "formal_kernel_scales_open5m_2024_2026q2_v1"}, {"scope_sha256", scope_sha},
        {"period", contract.at("period")}, {"config_hash", contract.at("config_hash")},
        {"candidate_policy", contract.at("candidate_policy")}, {"estimator", contract.at("estimator")},
        {"scales", estimate.at("scales")}, {"dates", dates}, {"date_medians", estimate.at("date_medians")},
        {"daily_distance_counts", distance_counts},
        {"stock_day_count", estimate.at("stock_day_count")}, {"input_manifest_hash", hash(identities)},
        {"run_revision", revision}, {"timing_only", timing}, {"marketability_binding",
            {{"version", "sse-public-entry-marketability-v1"}, {"independently_estimated", true},
                {"source_kind", "public_order"}, {"source_column", "public_entry_gap_ticks"},
                {"lane", "public_soft_entry_once"}, {"units", "quote_tick"},
                {"scope_sha256", scope_sha}, {"source_sha256", hash(Json(rows))}}}};
    result["bundle_sha256"] = hash(result);
    return result;
}

Json calibrate(const Json& job, const fs::path& manifest) {
    const auto root = manifest.parent_path();
    const auto revision = job.at("revision").get<std::string>();
    if (job.at("schema_version") != "sse-open5m-calibration-job-v1" || calibration_assignment_abi() != 1
            || !std::regex_match(revision, std::regex("[a-f0-9]{40}")))
        throw std::invalid_argument("unknown calibration job schema, assignment ABI or revision");
    const bool timing = job.value("timing_only", false);
    const bool details = job.value("audit_selected", false);
    const auto workers = job.value("workers", 12U);
    const auto query_workers = job.value("query_workers", 2U);
    const auto workspace = job.value("graph_bytes_per_worker", Integer{512} << 20);
    const auto budget = job.value("retained_input_bytes", std::uint64_t{48} << 30);
    if (!workers || workers > 16 || !query_workers || query_workers > 2
            || workspace < 1LL << 20 || workspace > 16LL << 30 || !budget
            || budget > 80ULL << 30 || budget + workers * static_cast<std::uint64_t>(workspace) > 88ULL << 30)
        throw std::invalid_argument("worker or memory budgets exceed SSE calibration limits");
    const auto fixed = fixed_inputs(job, root);
    std::vector<std::string> dates;
    for (const auto& day : job.at("days")) dates.push_back(day.at("plan").at("date").get<std::string>());
    if (dates.empty() || !std::ranges::is_sorted(dates) || std::ranges::adjacent_find(dates) != dates.end()
            || (!timing && (fixed || dates.size() != 601 || hash_dates(dates) != full_dates_sha))
            || (timing && !fixed && dates.size() > 5) || (details && dates.size() > 5))
        throw std::invalid_argument("calibration dates, purpose or detailed audit budget differs");
    if (fixed) {
        const auto upstream_dates = fixed->stages.at("dates").get<std::vector<std::string>>();
        const auto interval = std::ranges::search(upstream_dates, dates);
        if (dates.size() > 5 || interval.empty())
            throw std::invalid_argument("fixed calibration requires up to five consecutive upstream dates");
        for (const auto& stage : fixed->stages.at("stages"))
            for (const auto& date : dates) stage.at("daily_receipt_hashes").at(date);
    }
    const auto started = Clock::now();
    const auto cpu = std::clock();
    std::uint64_t retained = 0, retained_peak = 0;
    std::vector<Day> days;
    std::vector<Json> rows;
    Json sources = Json::object(), identities = Json::object();
    for (const auto& entry : job.at("days")) {
        auto day = collect_day(entry, job, root, query_workers, budget, retained);
        retained_peak = std::max(retained_peak, retained);
        parallel(day.stocks.size(), workers, [&](std::size_t i) {
            const auto& stock = day.stocks[i];
            auto& result = day.results[i];
            const Evaluation eval(stock);
            result.kernel = kernel_observations(stock, eval);
            if (!fixed) return;
            result.structural = reduce_observations(structural_observations(stock, eval, fixed->inputs[0].scales));
            for (std::size_t stage = 0; stage < stage_names.size(); ++stage)
                collect_stage(result, stock, eval, fixed->inputs[stage], stage, workspace, details);
        });
        for (auto& result : day.results) rows.push_back(std::move(result.kernel));
        identities[day.date] = {{"stock_inputs", day.source.at("input_sha256_by_stock")},
            {"clock_sha256", day.source.at("clock_sha256")}};
        sources[day.date] = std::move(day.source);
        std::clog << "source_day " << day.date << ' ' << day.stocks.size() << " stocks\n";
        if (fixed) {
            day.stocks.clear();
            retained = 0;
        }
        days.push_back(std::move(day));
    }
    const auto kernel = fit_kernel(dates, rows, revision, timing, identities);
    const auto values = kernel_values(fixed ? fixed->kernel : kernel);
    const auto scales = Scales::from_json(values);
    if (!fixed) for (auto& day : days) {
        parallel(day.stocks.size(), workers, [&](std::size_t i) {
            const Evaluation eval(day.stocks[i]);
            day.results[i].structural = reduce_observations(structural_observations(day.stocks[i], eval, scales));
        });
    }
    StageParameters updated{scales};
    double length = default_length;
    Json stages = Json::array(), audit = Json::object(), rounds = Json::array();
    for (std::size_t stage = 0; stage < stage_names.size(); ++stage) {
        const auto parameters = fixed ? fixed->inputs[stage] : updated;
        const auto input_length = fixed ? fixed->lengths[stage] : length;
        if (!fixed) for (auto& day : days) {
            parallel(day.stocks.size(), workers, [&](std::size_t i) {
                const Evaluation eval(day.stocks[i]);
                collect_stage(day.results[i], day.stocks[i], eval, parameters, stage, workspace, details);
            });
        }
        auto row = reduce_stage(days, stage, parameters, input_length, audit, details);
        updated.accept(stage, row.at("quantiles"));
        if (stage == 3) {
            length = row.at("quantiles").at("theta40_L").get<double>();
            rounds.push_back({{"round", 1}, {"theta40_L_input", input_length}, {"theta40_L_output", length},
                {"parameters", parameters.json()}, {"daily_receipt_hashes", row.at("daily_receipt_hashes")}});
        }
        stages.push_back(std::move(row));
    }
    const auto dates_sha = hash_dates(dates);
    Json f40{{"schema_version", "open5m-f40-staged-single-match-v2"}, {"business_revision", revision},
        {"dates", dates}, {"selected_dates_sha256", dates_sha}, {"source_identity_by_date", identities},
        {"parameters", updated.json()}, {"theta40_L", length}, {"stages", stages}, {"daily_audit", audit}, {"rounds", rounds}};
    if (fixed) f40["fixed_stage_inputs_sha256"] = fixed->stages.at("content_sha256");
    f40["content_sha256"] = hash(f40);
    const auto groups = make_structural_groups(days, f40);

    const auto destination = relative_to(root, job.at("output_root"));
    auto store = objects::file_store(destination);
    Json artifacts = Json::object(), references = Json::object(), daily = Json::object();
    const auto publish = [&](const std::string& name, const Json& data) {
        const auto digest = objects::publish_bytes(*store, name + ".json", objects::canonical_json(data) + '\n');
        artifacts[name + ".json"] = {{"sha256", digest.sha256}, {"bytes", digest.bytes}};
        return Json{{"path", (destination / (name + ".json")).generic_string()}, {"sha256", digest.sha256}};
    };
    references["kernel"] = publish("kernel", kernel);
    for (const auto& [date, identity] : identities.items()) daily[date] = hash(identity);
    Json structural{{"schema_version", "sse-public340-structural-bundle-v1"}, {"dates", dates},
        {"selected_dates_sha256", dates_sha}, {"scope_sha256", scope_sha}, {"calibration_status", "complete"},
        {"labels_or_returns_read", false}, {"kernel_source", references.at("kernel")},
        {"parameter_groups", groups.at("groups")}, {"parameter_contracts", contract.at("parameter_contracts")},
        {"execution_contract", contract.at("execution_contract")}, {"f40_stages", f40},
        {"kernel_values_used", values}, {"engineering_kernel_source_sha256", fixed ? Json(fixed->kernel_sha) : Json(nullptr)},
        {"response_variant_quantiles", groups.at("variants")}, {"daily_receipts", daily}};
    if (timing && !fixed) structural["kernel_estimation_scope"] = "selected_dates";
    references["structural"] = publish("structural", structural);
    publish("f40_stages", f40);
    Json runtime{{"schema_version", "sse-public340-runtime-v1"}, {"scope_sha256", scope_sha},
        {"timing_only", timing}, {"execution_policy", "score_only_frozen_parameters_no_calibration"},
        {"parameters", values}, {"kernel_calibration", kernel}, {"structural_calibration", structural},
        {"source_files", references}};
    runtime["content_sha256"] = hash(runtime);
    verify_runtime(runtime);
    publish("runtime", runtime);
    Json receipt{{"schema_version", "sse-open5m-calibration-receipt-v1"}, {"revision", revision},
        {"job_sha256", hash(job)}, {"artifacts", artifacts}, {"source_days", sources},
        {"retained_replay_peak_bytes", retained_peak}, {"cpu_seconds_before_receipt", static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC},
        {"wall_seconds_before_receipt", std::chrono::duration<double>(Clock::now() - started).count()}};
    receipt["content_sha256"] = hash(receipt);
    publish("receipt", receipt);
    return verify_output(*store);
}

}  // namespace sse_calibration
