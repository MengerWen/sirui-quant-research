#include "calibration.hpp"
#include "frozen_contract.hpp"
#include "receipt_store.hpp"
#include "daily_support.hpp"
#include "fetch_policy.hpp"
#include "opening_f40.hpp"
#include "stock_schedule.hpp"
#include "../szse_calibration_cpp/graph_pool.hpp"
#include "../object_publication/internal.hpp"

#define main sse_kernel_fit_legacy_cli
#include "../fit_open5m_kernel_scales.cpp"
#undef main

#include <arrow/table.h>
#include <arrow/util/byte_size.h>

#include <atomic>
#include <chrono>
#include <ctime>
#include <iostream>
#include <mutex>
#include <regex>
#include <set>

extern "C" int calibration_assignment_abi() noexcept;

namespace sse_calibration {
namespace {

using Clock = std::chrono::steady_clock;
using szse_calibration::quality;
using szse_calibration::merge_support;
using szse_calibration::reduce_observations;
constexpr double default_length = 1.0 / 0x1.62e42fefa39efp-1;
const Json contract = Json::parse(frozen_contract);

template<class Work>
void reduce_parallel(std::size_t blocks, sse340::OpeningWorkerSlots* slots, const Work& work) {
    if (!blocks) return;
    const auto limit = static_cast<int>(std::min<std::size_t>(blocks, 16)) - 1;
    opening_cpp::OpeningWorkerLease lease(slots, limit);
    opening_cpp::score_opening_blocks(blocks, lease, 1, [&](int, std::size_t block) { work(block); });
}

fs::path relative_to(const fs::path& root, const Json& path) {
    return fs::absolute(root / fs::u8path(path.get<std::string>())).lexically_normal();
}

struct StockResult {
    std::string code, input_sha;
    bool excluded = false, has_evidence = false;
    Json kernel;
    Supports structural;
    std::array<Supports, 4> stages;
    std::array<Json, 4> audit;
    F40GraphStages graph;
};

struct Day {
    std::string date;
    std::vector<StockResult> results;
    Json source, identity;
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
    if (fixed.kernel.at("scope_sha256").get<std::string>() != scope_sha || fixed.kernel.at("dates") != fixed.stages.at("dates")
            || fixed.stages.at("schema_version") != "open5m-f40-staged-single-match-v2"
            || fixed.stages.at("stages").size() != stage_names.size())
        throw std::invalid_argument("fixed upstream scope, dates or stage schema differs");
    const auto scales = Scales::from_json(kernel_values(fixed.kernel));
    for (std::size_t i = 0; i < stage_names.size(); ++i) {
        const auto& row = fixed.stages.at("stages").at(i);
        if (row.at("stage").get<std::string>() != stage_names[i]) throw std::invalid_argument("fixed F40 stage order differs");
        auto params = StageParameters::from_json(row.at("input_parameters"));
        params.scales = scales;
        fixed.inputs[i] = params;
        fixed.lengths[i] = row.at("theta40_L_input").get<double>();
        if (!(fixed.lengths[i] > 0) || !std::isfinite(fixed.lengths[i]))
            throw std::invalid_argument("fixed F40 path scale is invalid");
    }
    return fixed;
}

struct DaySource {
    feed::Plan plan;
    ChannelClocks clocks;
    feed::Fetch transport;
    Day day;
    std::atomic_uint64_t support_bytes{0};
    feed::Metrics metrics;
    feed::Codes priorities;
    std::size_t opening_workload_coverage = 0;
    double input_wait_seconds = 0;

    DaySource(const Json& input, const feed::Fetch& live, const fs::path& root) {
        auto plan_document = input.at("plan");
        day.date = plan_document.at("date").get<std::string>();
        const auto cutoff = day.date + " 09:35:00";
        if (plan_document.value("data_time_upper_bound", cutoff) != cutoff)
            throw std::invalid_argument("SSE calibration uses the opening cutoff");
        plan_document["data_time_upper_bound"] = cutoff;
        const auto clock = read_verified(input.at("clock"), root);
        if (!plan_document.contains("l1_trade_counts") && !plan_document.contains("workload_by_code")
                && plan_document.value("adaptive_page_size", true)) {
            if (input.contains("opening_workload"))
                opening_workload_coverage = opening_workload(plan_document, read_verified(input.at("opening_workload"), root));
            else if (clock.contains("stock_rows")) opening_workload_coverage = opening_workload(plan_document, clock);
        }
        plan = feed::Plan::from_json(plan_document);
        if (plan.tables.size() != 3 || plan.codes.empty()
                || std::ranges::any_of(plan.tables, [](const auto& table) { return !table.intervals.empty(); }))
            throw std::invalid_argument("SSE calibration requires the three context tables and exact stock inventory");
        clocks = read_clocks(clock, day.date);
        if (input.contains("replay_tables")) {
            std::map<std::string, fs::path> tables;
            for (const std::string name : {"order", "trade", "cancel"})
                tables.emplace(name, relative_to(root, input.at("replay_tables").at(name)));
            transport = feed::replay_source(tables);
        } else transport = live;
        day.results.resize(plan.codes.size());
    }

    void finish(const Json& input, const Json* expected) {
        Json identities = Json::object(), no_evidence = Json::array(), excluded = Json::array();
        for (const auto& stock : day.results) {
            if (stock.code.empty()) throw std::runtime_error("missing SSE input stock: " + day.date);
            identities[stock.code] = stock.input_sha;
            if (stock.excluded) excluded.push_back(stock.code);
            else if (!stock.has_evidence) no_evidence.push_back(stock.code);
        }
        std::erase_if(day.results, [](const auto& stock) { return stock.excluded || !stock.has_evidence; });
        if (identities.size() != plan.codes.size() || day.results.empty())
            throw std::runtime_error("SSE input coverage differs: " + day.date);
        day.identity = {{"stock_inputs", identities}, {"clock_sha256", input.at("clock").at("sha256")}};
        if (expected && day.identity != *expected)
            throw std::runtime_error("SSE replay inputs changed between calibration rounds: " + day.date);
        auto source_metrics = metrics.json();
        source_metrics["input_budget_wait_seconds"] = input_wait_seconds;
        source_metrics["paging"] = {{"initial_code_range_page_size", plan.width}, {"adaptive", plan.adaptive},
            {"l1_trade_count_coverage", plan.l1_trade_counts.size()}, {"opening_workload_coverage", opening_workload_coverage},
            {"paging_workload_weights", plan.workload.size()},
            {"sql_priority_codes", plan.priority}, {"dispatch_priority_codes", priorities}};
        day.source = {{"input_sha256_by_stock", std::move(identities)}, {"no_evidence_codes", no_evidence},
            {"excluded_codes", excluded}, {"clock_sha256", input.at("clock").at("sha256")},
            {"metrics", std::move(source_metrics)}};
    }
};

template<class Expected, class Evaluate, class Consume>
std::uint64_t collect_days(const Json& inputs, const feed::Fetch& live, const fs::path& root, unsigned workers,
        feed::Options options, std::uint64_t budget, std::uint64_t daily_support_budget,
        const Expected& expected, const Evaluate& evaluate, const Consume& consume,
        std::uint64_t& replay_peak, double& cross_day_overlap) {
    std::vector<std::optional<DaySource>> sources(inputs.size());
    std::atomic_uint64_t active_replay{0}, peak{0};
    const auto work = [&](std::size_t i, feed::Stock raw, StockWorkerSlots* slots) {
        auto& source = *sources[i];
        const auto& input = inputs[i];
        const auto& code = raw.code;
        try {
            const auto& status = input.contains("phase_by_stock") ? input.at("phase_by_stock").at(code) : input.at("phase");
            const auto stock = normalize(raw, status, source.clocks, 100, slots);
            if (input.contains("expected_input_sha256"))
                feed::verify_sha256(stock.input_sha, input.at("expected_input_sha256").at(code).get<std::string>());
            if (const Json* identity = expected(i))
                feed::verify_sha256(stock.input_sha, identity->at("stock_inputs").at(code).get<std::string>());
            const auto position = std::ranges::lower_bound(source.plan.codes, code);
            if (position == source.plan.codes.end() || *position != code)
                throw std::runtime_error("unexpected SSE source stock");
            auto& result = source.day.results[position - source.plan.codes.begin()];
            result.code = code;
            result.input_sha = stock.input_sha;
            result.excluded = stock.replay.excluded;
            result.has_evidence = !stock.replay.events.empty();
            raw.tables.clear();
            if (!result.excluded && result.has_evidence) {
                const auto bytes = stock.retained_bytes();
                const auto active = active_replay.fetch_add(bytes, std::memory_order_relaxed) + bytes;
                auto observed = peak.load(std::memory_order_relaxed);
                while (active > observed && !peak.compare_exchange_weak(observed, active, std::memory_order_relaxed)) {}
                if (active > budget) throw std::length_error("active SSE replay exceeds the memory budget");
                evaluate(result, stock, slots);
                active_replay.fetch_sub(bytes, std::memory_order_relaxed);
                const auto size = [](const Supports& supports) {
                    std::uint64_t bytes = 0;
                    for (const auto& [id, run] : supports)
                        bytes += (run.values.capacity() + run.weights.capacity()) * sizeof(double);
                    return bytes;
                };
                auto retained = size(result.structural);
                for (const auto& stage : result.stages) retained += size(stage);
                if (source.support_bytes.fetch_add(retained, std::memory_order_relaxed) + retained > daily_support_budget)
                    throw std::length_error("daily SSE support exceeds the memory budget");
            }
        } catch (const std::exception& error) {
            throw std::runtime_error(source.day.date + "/" + code + ": " + error.what());
        }
    };
    const auto source_slots = std::min(workers - 1, options.query_workers + 1U);
    CalibrationSchedule<feed::Stock, decltype(work)> pipeline(workers, source_slots, budget, inputs.size(), work);
    std::jthread producer([&] {
        try {
            for (std::size_t i = 0; i < inputs.size(); ++i) {
                pipeline.read_day(i, [&](auto stop) {
                    auto& source = sources[i].emplace(inputs[i], live, root);
                    auto per_day = options;
                    per_day.stop = stop;
                    source.priorities = calibration_priorities(source.plan, options.query_workers,
                        !inputs[i].contains("replay_tables"));
                    source.metrics = feed::stream(source.plan, source.transport, [&](feed::Stock stock) {
                        std::uint64_t rows = 0, activity = 0, arrow_bytes = 0;
                        for (const auto& [name, table] : stock.tables) {
                            const auto count = static_cast<std::uint64_t>(table.table->num_rows());
                            rows += count;
                            arrow_bytes += arrow::util::TotalBufferSize(*table.table);
                            if (name != "order") activity += count;
                        }
                        const bool priority = std::ranges::find(source.priorities, stock.code) != source.priorities.end();
                        const auto bytes = stock_input_bytes(rows, arrow_bytes);
                        source.input_wait_seconds += pipeline.submit(i, std::move(stock), bytes.arrow,
                            stock_work(rows, activity), priority, bytes.workspace);
                    }, per_day);
                });
            }
        } catch (...) {
            pipeline.fail(std::current_exception());
        }
    });
    try {
        for (std::size_t i = 0; i < inputs.size(); ++i) {
            pipeline.reduce_day(i, [&](auto& slots) {
                auto& source = *sources[i];
                source.finish(inputs[i], expected(i));
                consume(source.day, &slots);
                sources[i].reset();
            });
        }
    } catch (...) {
        pipeline.fail(std::current_exception());
        throw;
    }
    producer.join();
    const auto input_peak = pipeline.finish();
    cross_day_overlap += pipeline.overlap_seconds();
    replay_peak = std::max(replay_peak, peak.load(std::memory_order_relaxed));
    return input_peak;
}
void collect_stage(StockResult& result, const StockDay& stock, const Evaluation& eval,
        const StageParameters& input, std::size_t stage, const sse340::OpeningScoreResources& resources,
        bool selected, F40Legs legs = {}) {
    auto& audit = result.audit[stage];
    result.stages[stage] = reduce_observations(f40_observations(stock, eval, input, stage, resources, audit, selected, legs));
    for (const auto& [name, run] : result.stages[stage]) audit["supports"][name] = quality(run);
}

using StageIds = std::array<std::set<std::string>, 4>;
using SupportRuns = std::map<std::string, std::vector<const szse_calibration::Support*>>;

void add_day_runs(const SupportRuns& runs, DailySupports& supports, sse340::OpeningWorkerSlots* slots,
        const std::string& prefix = {}) {
    std::uint64_t bytes = 0;
    for (const auto& [name, daily] : runs)
        for (const auto* run : daily) bytes += 2 * sizeof(double) * run->values.size();
    if (runs.size() < 2 || bytes < (256ULL << 10) || bytes > supports.merge_workspace_limit()) {
        for (const auto& [name, daily] : runs) supports.add(prefix + name, merge_support(daily));
        return;
    }
    std::vector<SupportRuns::const_iterator> ordered;
    for (auto it = runs.begin(); it != runs.end(); ++it) ordered.push_back(it);
    std::vector<szse_calibration::Support> merged(ordered.size());
    reduce_parallel(ordered.size(), slots, [&](auto i) { merged[i] = merge_support(ordered[i]->second); });
    // Commit in the original order so the resident/spill boundary is stable.
    for (std::size_t i = 0; i < ordered.size(); ++i)
        supports.add(prefix + ordered[i]->first, std::move(merged[i]));
}

std::string stage_key(std::size_t stage, const std::string& name) {
    return std::string(stage_names[stage]) + "/" + name;
}

struct StageDay {
    SupportRuns runs;
    Json audit;
};

StageDay prepare_stage_day(Day& day, std::size_t stage, bool details) {
    StageDay result;
    std::map<std::string_view, Integer> count_totals, eligible_totals;
    Json stock_audits = Json::array();
    stock_audits.get_ref<Json::array_t&>().reserve(day.results.size());
    for (auto& stock : day.results) {
        for (const auto& [name, run] : stock.stages[stage]) {
            eligible_totals[name] += run.eligible;
            result.runs[name].push_back(&run);
        }
        for (const auto key : {"episodes", "candidates", "retained_candidates", "matches",
                "path_count", "single_edge_paths", "simple_path_edges", "nonzero_orders"}) {
            const auto found = stock.audit[stage].find(key);
            if (found != stock.audit[stage].end()) count_totals[key] += found->get<Integer>();
        }
        stock_audits.push_back(std::move(stock.audit[stage]));
    }
    Json counts = Json::object(), eligible = Json::object();
    for (const auto& [key, total] : count_totals) counts[std::string(key)] = total;
    for (const auto& [key, total] : eligible_totals) eligible[std::string(key)] = total;
    auto& row = result.audit;
    row = {{"stock_days", day.results.size()}, {"counts", counts}, {"eligible_observations", eligible},
           {"stock_results_sha256", hash(stock_audits)}};
    if (details) row["stocks"] = std::move(stock_audits);
    return result;
}

void reduce_stage_day(Day& day, std::size_t first, std::size_t stop, DailySupports& supports,
        StageIds& ids, Json& audit, bool details, sse340::OpeningWorkerSlots* slots) {
    std::array<StageDay, stage_names.size()> prepared;
    reduce_parallel(stop - first, day.results.size() >= 128 ? slots : nullptr, [&](auto index) {
        const auto stage = first + index;
        prepared[stage] = prepare_stage_day(day, stage, details);
    });
    for (auto stage = first; stage < stop; ++stage) {
        auto& result = prepared[stage];
        for (const auto& [name, _] : result.runs) ids[stage].insert(name);
        add_day_runs(result.runs, supports, slots, stage_key(stage, ""));
        audit[stage_names[stage]][day.date] = std::move(result.audit);
        for (auto& stock : day.results) stock.stages[stage].clear();
    }
}

Json reduce_stage(std::size_t stage, const StageParameters& params, double length,
        DailySupports& supports, const StageIds& ids, const Json& audit) {
    Json hashes = Json::object(), values = Json::object();
    for (const auto& [date, row] : audit.at(stage_names[stage]).items()) hashes[date] = hash(row);
    for (const auto& name : ids[stage])
        values[name] = supports.estimate(stage_key(stage, name), std::array{stage_quantiles[stage]}, false).quantiles[0];
    return {{"stage", stage_names[stage]}, {"input_parameters", params.json()}, {"theta40_L_input", length},
        {"quantiles", values}, {"daily_receipt_hashes", hashes}};
}

Json group(const char* id, const char* method, Json values, Json sample) {
    return {{"group_id", id}, {"method_id", method}, {"values", std::move(values)},
            {"sample_quality", std::move(sample)}, {"fallback_counts", Json::object()}};
}

constexpr std::string_view depth_id = "f85.two_sided_best_depth";
constexpr std::array depth_levels{"exchange_board_liquidity", "exchange_board", "exchange", "global"};

std::array<std::string, 4> depth_keys(std::string_view board) {
    const auto key = "XSHG|" + std::string(board);
    return {key + "|global", key, "XSHG", "global"};
}

struct StructuralDays {
    Json history = Json::object(), stocks = Json::object();
    std::set<std::string> boards;
    std::map<std::string, std::size_t> depth_stock_days;

    void add(Day& day, DailySupports& supports, sse340::OpeningWorkerSlots* slots) {
        for (const auto& [code, identity] : day.identity.at("stock_inputs").items()) {
            const char* board = code.starts_with("688") ? "STAR" : "Main";
            if (!history.contains(code)) history[code] = Json::array({
                {{"date", day.date}, {"exchange", "XSHG"}, {"board", board}, {"liquidity", "global"}}});
        }
        const auto main_keys = depth_keys("Main");
        const auto star_keys = depth_keys("STAR");
        SupportRuns runs;
        for (const auto& stock : day.results) {
            const bool star = stock.code.starts_with("688");
            const char* board = star ? "STAR" : "Main";
            if (!stocks.contains(stock.code)) {
                boards.insert(board);
                stocks[stock.code] = {{"exchange", "XSHG"}, {"board", board}, {"liquidity", "global"}};
            }
            for (const auto& [name, support] : stock.structural) {
                runs[name].push_back(&support);
                if (name == depth_id && !support.values.empty()) {
                    const auto& keys = star ? star_keys : main_keys;
                    for (const auto& key : keys) ++depth_stock_days[key];
                    runs[keys[1]].push_back(&support);
                }
            }
        }
        add_day_runs(runs, supports, slots);
        for (auto& stock : day.results) stock.structural.clear();
    }

    Json depth(DailySupports& supports) const {
        const auto dates = supports.dates(std::string(depth_id));
        const auto all = supports.estimate(std::string(depth_id), std::array{.5}, true);
        Json scales, qualities, assignments = Json::object(), fallbacks = Json::object();
        for (const auto level : depth_levels) {
            scales[level] = Json::object();
            qualities[level] = Json::object();
        }
        const auto add = [&](std::size_t level, const std::string& key, const SupportEstimate& values, std::size_t days) {
            scales[depth_levels[level]][key] = values.quantiles[0];
            auto info = values.quality;
            info["eligible_dates"] = days;
            info["eligible_stock_days"] = depth_stock_days.at(key);
            qualities[depth_levels[level]][key] = std::move(info);
        };
        add(2, "XSHG", all, dates);
        add(3, "global", all, dates);
        for (const auto& board : boards) {
            const auto keys = depth_keys(board);
            const auto board_dates = supports.dates(keys[1]);
            if (board_dates) {
                const auto estimate = supports.estimate(keys[1], std::array{.5}, true);
                add(0, keys[0], estimate, board_dates);
                add(1, keys[1], estimate, board_dates);
            }
            for (std::size_t level = 1; level < keys.size(); ++level) {
                const auto count = depth_stock_days.contains(keys[level]) ? depth_stock_days.at(keys[level]) : 0;
                if (count < (level == 3 ? 1 : 50)) continue;
                assignments[keys[0]] = {{"theta_D_f85", scales.at(depth_levels[level]).at(keys[level])},
                    {"source_level", depth_levels[level]}, {"source_key", keys[level]}};
                fallbacks[depth_levels[level]] = fallbacks.value(depth_levels[level], 0) + 1;
                break;
            }
        }
        return {{"group_id", "f85_depth_scale"}, {"method_id", "positive_weighted_median_preregistered_fallback_v1"},
            {"values", {{"theta_D_f85_by_exchange_board_liquidity", assignments}, {"group_depth_scales", scales},
                {"stock_metadata", stocks}, {"stock_metadata_history", history}, {"minimum_group_stock_days", 50}}},
            {"sample_quality", {{"global", all.quality}, {"groups", qualities}}}, {"fallback_counts", fallbacks}};
    }
};

Json make_structural_groups(DailySupports& supports, const StructuralDays& days, const Json& stages,
        sse340::OpeningWorkerSlots* slots) {
    const std::array median{.5}, p10{.1};
    const std::array path_probabilities{.5, .75, .9}, bbo_probabilities{.01, .05, .1};
    struct Metric {
        const char* key;
        std::span<const double> probabilities;
        bool quality = true;
    };
    const std::array requests{
        Metric{"f16.queue_improvement_ratio", median}, Metric{"f16.price_priority_ticks", median},
        Metric{"f31.bottleneck_quality", path_probabilities}, Metric{"lambda42.best_R", bbo_probabilities},
        Metric{"lambda42_act", bbo_probabilities, false}, Metric{"lambda_RV.v32", p10},
        Metric{"p03.depletion", median}};
    std::array<SupportEstimate, requests.size()> estimates;
    Json depth;
    reduce_parallel(requests.size() + 1, supports.has_parallel_estimate_work() ? slots : nullptr, [&](auto i) {
        if (i == requests.size()) depth = days.depth(supports);
        else {
            const auto& request = requests[i];
            estimates[i] = supports.estimate(request.key, request.probabilities, request.quality);
        }
    });
    const auto& [queue, price, path, px, act, rv, depletion] = estimates;
    Json groups, variants;
    groups["f16_priority_scales"] = group("f16_priority_scales", "positive_weighted_median_div_ln2_v1",
        {{"q0", 0.0}, {"c_queue", queue.quantiles[0] / szse_calibration::ln2},
            {"c_priceprio", price.quantiles[0] / szse_calibration::ln2}},
        {{"f16.queue_improvement_ratio", queue.quality}, {"f16.price_priority_ticks", price.quality}});
    groups["f31_bottleneck_threshold"] = group("f31_bottleneck_threshold", "positive_weighted_quantile_p75_v1",
        {{"tau_hc", path.quantiles[1]}, {"telemetry_quantiles", {{"p50", path.quantiles[0]}, {"p90", path.quantiles[2]}}}},
        {{"f31.bottleneck_quality", path.quality}});
    variants["px"] = {{"0.01", px.quantiles[0]}, {"0.05", px.quantiles[1]}, {"0.1", px.quantiles[2]}};
    variants["act"] = {{"0.01", act.quantiles[0]}, {"0.05", act.quantiles[1]}, {"0.1", act.quantiles[2]}};
    groups["lambda42"] = group("lambda42", "combined_own_opp_positive_weighted_p05_v1",
        {{"lambda42", px.quantiles[1]}, {"telemetry_quantiles", {{"p01", px.quantiles[0]}, {"p10", px.quantiles[2]}}}},
        {{"lambda42.best_R", px.quality}});
    groups["f85_depth_scale"] = std::move(depth);
    groups["lambda_RV"] = group("lambda_RV", "spread_normalized_contiguous_32s_positive_weighted_p10_v1",
        {{"lambda_RV", rv.quantiles[0]}}, {{"lambda_RV.v32", rv.quality}});
    groups["p03_depletion_scale"] = group("p03_depletion_scale", "positive_real_depletion_weighted_median_v1",
        {{"theta_D_p03", depletion.quantiles[0]}}, {{"p03.depletion", depletion.quality}});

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

template<class Collect>
Json fit_kernel(std::span<const std::string> dates, const std::string& revision,
        bool timing, const Json& identities, const Collect& collect) {
    Json distance_counts = Json::object();
    objects::detail::StreamHash row_hash;
    row_hash.add("[");
    auto estimate = fit({{"dates", dates}, {"scale_contract", szse_calibration::scale_contract()}},
        [&](const std::vector<std::string>& names, const auto& accept) {
            bool first = true;
            collect([&](const Day& day, sse340::OpeningWorkerSlots* slots) {
                constexpr std::size_t grain = 128;
                std::vector<std::string> encoded((day.results.size() + grain - 1) / grain);
                reduce_parallel(encoded.size(), slots, [&](std::size_t block) {
                    auto& bytes = encoded[block];
                    const auto start = block * grain;
                    const auto stop = std::min(start + grain, day.results.size());
                    for (auto i = start; i < stop; ++i) {
                        if (i != start) bytes += ',';
                        bytes += objects::canonical_json(day.results[i].kernel);
                    }
                });
                for (const auto& bytes : encoded) {
                    if (!first) row_hash.add(",");
                    first = false;
                    row_hash.add(bytes);
                }
                std::vector<std::array<Integer, 3>> totals(names.size());
                for (const auto& stock : day.results) {
                    const auto& row = stock.kernel;
                    accept(row);
                    for (std::size_t i = 0; i < names.size(); ++i) {
                        const auto& summary = row.at(i + 2);
                        for (std::size_t k = 0; k < 3; ++k) totals[i][k] += summary.at(k + 1).get<Integer>();
                    }
                }
                auto& counts = distance_counts[day.date];
                for (std::size_t i = 0; i < names.size(); ++i) {
                    const auto& [positive, zero, missing] = totals[i];
                    counts[names[i]] = {{"positive", positive}, {"zero", zero}, {"missing", missing}};
                }
            });
        });
    row_hash.add("]");
    auto& marketability = estimate["scales"]["theta_marketability_ticks"];
    marketability["source_column"] = "public_entry_gap_ticks";
    marketability["lane"] = "public_soft_entry_once";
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
                {"scope_sha256", scope_sha}, {"source_sha256", row_hash.finish().sha256}}}};
    result["bundle_sha256"] = hash(result);
    return result;
}

}  // namespace

Json calibrate(const Json& job, const fs::path& manifest) {
    const auto root = manifest.parent_path();
    const auto revision = job.at("revision").get<std::string>();
    if (job.at("schema_version") != "sse-open5m-calibration-job-v1" || calibration_assignment_abi() != 1
            || !std::regex_match(revision, std::regex("[a-f0-9]{40}")))
        throw std::invalid_argument("unknown calibration job schema, assignment ABI or revision");
    const bool timing = job.value("timing_only", false);
    const bool details = job.value("audit_selected", false);
    const auto workers = job.value("workers", 16U);
    const auto query_workers = job.value("query_workers", 2U);
    const auto workspace = job.value("graph_bytes_per_worker", Integer{512} << 20);
    const auto budget = job.value("retained_input_bytes", std::uint64_t{12} << 30);
    const auto support_memory = job.value("support_memory_bytes", std::uint64_t{4} << 30);
    const auto daily_support_budget = job.value("daily_support_bytes", support_memory / 2);
    if (!workers || workers > 16 || !query_workers || query_workers > feed::max_query_workers
            || workspace < 1LL << 20 || workspace > 16LL << 30 || !budget || budget > 80ULL << 30
            || !daily_support_budget || daily_support_budget > 8ULL << 30
            || !support_memory || support_memory > 16ULL << 30)
        throw std::invalid_argument("worker or memory budgets exceed SSE calibration limits");
    feed::Options source_options;
    source_options.query_workers = std::min(query_workers, workers > 3 ? workers - 3 : 1U);
    source_options.inflight_bytes = 3ULL * source_options.query_workers * feed::hard_bytes;
    const auto source_bytes = 2 * (source_options.page_bytes + source_options.inflight_bytes);
    constexpr std::uint64_t admission_limit = 94ULL << 30;
    const auto support_cache = support_memory / 4;
    // 取数窗口包含正在归约的日期。最多保留三份原始日支持，
    // 归约暂存的并行合并结果计入现有支持工作区。
    const auto reserved = budget + workers * static_cast<std::uint64_t>(workspace)
        + std::max<std::uint64_t>(support_memory, 2 * daily_support_budget) + daily_support_budget
        + 2 * support_cache + source_bytes;
    if (reserved >= admission_limit) throw std::invalid_argument("SSE fixed reservations exceed memory admission");
    const auto graph_headroom = admission_limit - reserved;
    const auto pool_bytes = job.value("graph_pool_bytes", graph_headroom);
    if (pool_bytes > graph_headroom) throw std::invalid_argument("SSE graph pool exceeds memory admission");
    auto maximum_graph = job.value("max_stock_graph_bytes", pool_bytes);
    if (job.contains("heavy_graph_extra_bytes") && !job.contains("max_stock_graph_bytes")) {
        const auto extra = job.at("heavy_graph_extra_bytes").get<std::uint64_t>();
        if (extra > graph_headroom) throw std::invalid_argument("heavy SSE graph exceeds memory admission");
        maximum_graph = std::min<std::uint64_t>(pool_bytes, workspace + extra);
    }
    szse_calibration::GraphPool graph_pool(pool_bytes, maximum_graph);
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
        if (interval.empty())
            throw std::invalid_argument("fixed calibration requires consecutive upstream dates");
        for (const auto& stage : fixed->stages.at("stages"))
            for (const auto& date : dates) stage.at("daily_receipt_hashes").at(date);
    }
    const auto started = Clock::now();
    const auto cpu = std::clock();
    const auto live = [&]() -> feed::Fetch {
        if (std::ranges::all_of(job.at("days"), [](const auto& day) { return day.contains("replay_tables"); }))
            return {};
        const auto& doris = job.at("doris");
        return feed::doris_source(relative_to(root, doris.at("calendar")), source_options.query_workers,
            relative_to(root, doris.at("prepared_client")));
    }();
    const auto support_budget = job.value("temporary_support_bytes", std::uint64_t{8} << 30);
    if (!support_budget) throw std::invalid_argument("temporary support budget must be positive");
    DailySupports supports(support_budget, support_cache, support_cache);
    StructuralDays structural_days;
    StageIds ids;
    F40GraphStages graph_stages;
    std::uint64_t retained_peak = 0, reserved_peak = 0;
    double cross_day_overlap = 0;
    Json sources = Json::object(), identities = Json::object(), audit = Json::object();
    const auto run_days = [&](const auto& expected, const auto& evaluate, const auto& consume) {
        const auto peak = collect_days(job.at("days"), live, root, workers, source_options, budget,
            daily_support_budget, expected, [&](auto& result, const auto& stock, auto* slots) {
                const Evaluation eval(stock);
                evaluate(result, stock, eval, sse340::OpeningScoreResources{workspace, slots}, slots);
            }, [&](auto& day, auto* slots) {
                for (const auto& stock : day.results) {
                    graph_stages.scan_peak = std::max(graph_stages.scan_peak, stock.graph.scan_peak);
                    graph_stages.fill_peak = std::max(graph_stages.fill_peak, stock.graph.fill_peak);
                    graph_stages.solve_peak = std::max(graph_stages.solve_peak, stock.graph.solve_peak);
                    graph_stages.returned_at_csr += stock.graph.returned_at_csr;
                    graph_stages.returned_at_solve += stock.graph.returned_at_solve;
                }
                consume(day, slots);
            }, retained_peak, cross_day_overlap);
        reserved_peak = std::max(reserved_peak, peak);
    };
    const auto save_stage = [&](StockResult& result, std::size_t stage, Observations observations) {
        result.stages[stage] = reduce_observations(std::move(observations));
        for (const auto& [name, run] : result.stages[stage]) result.audit[stage]["supports"][name] = quality(run);
    };
    const bool fused_cost_match = fixed && same_f40_gates(fixed->inputs[2], fixed->inputs[3]);
    const auto evaluate_first_pass = [&](auto& result, const auto& stock, const auto& eval,
            const auto& resources, auto* slots) {
        if (fixed) {
            // Each certified public trade contains at most one leg per order.
            // Zero gates retain the legs in the exact order used by every stage.
            const auto legs = sse340::opening_f40_episodes(eval.candidates, 0, 0, true);
            const auto support = [&] {
                const auto kernel = [&] { result.kernel = kernel_observations(stock, eval, resources); };
                const auto structure = [&] {
                    result.structural = reduce_observations(
                        structural_observations(stock, eval, fixed->inputs[0].scales, resources));
                };
                const auto stage = [&](std::size_t i) {
                    collect_stage(result, stock, eval, fixed->inputs[i], i, resources, details, std::span(legs));
                };
                const auto stage_count = fused_cost_match ? 2U : 3U;
                if (stock.replay.events.size() < 100'000) {
                    kernel();
                    structure();
                    for (std::size_t i = 0; i < stage_count; ++i) stage(i);
                    return;
                }
                reduce_parallel(stage_count + 2, resources.idle_slots, [&](std::size_t i) {
                    if (i == 0) kernel();
                    else if (i == 1) structure();
                    else stage(i - 2);
                });
            };
            const auto match = [&](const std::function<void()>& before_long_assignment) {
                Observations cost;
                save_stage(result, 3, admitted_f40_observations(stock, eval, fixed->inputs[3], graph_pool,
                    resources.idle_slots, result.audit[3], details, fused_cost_match ? &cost : nullptr,
                    fused_cost_match ? &result.audit[2] : nullptr, &result.graph, slots, std::span(legs),
                    before_long_assignment));
                if (fused_cost_match) save_stage(result, 2, std::move(cost));
            };
            const auto events = stock.replay.events.size();
            const auto mode = events >= 100'000 && workers > 1 ? StockTaskMode::deferred
                : events >= 20'000 ? StockTaskMode::opportunistic : StockTaskMode::serial;
            run_stock_tasks(resources.idle_slots, mode, support, match);
        } else {
            // Episode supports only depend on the opening replay and the
            // default episode gates, so they can share the kernel pass.
            result.kernel = kernel_observations(stock, eval, resources);
            collect_stage(result, stock, eval, StageParameters{}, 0, resources, details);
        }
    };
    const auto kernel = fit_kernel(dates, revision, timing, identities, [&](const auto& consume_rows) {
        run_days([](auto) -> const Json* { return nullptr; }, evaluate_first_pass, [&](Day& day, auto* slots) {
            consume_rows(day, slots);
            if (fixed) structural_days.add(day, supports, slots);
            reduce_stage_day(day, 0, fixed ? stage_names.size() : 1, supports, ids, audit, details, slots);
            identities[day.date] = std::move(day.identity);
            sources[day.date] = std::move(day.source);
            std::clog << "source_day " << day.date << ' ' << day.results.size() << " stocks\n";
        });
    });
    const auto values = kernel_values(fixed ? fixed->kernel : kernel);
    const auto scales = Scales::from_json(values);
    StageParameters updated{scales};
    double length = default_length;
    Json stages = Json::array(), rounds = Json::array();
    for (std::size_t stage = 0; stage < stage_names.size(); ++stage) {
        const auto parameters = fixed ? fixed->inputs[stage] : updated;
        const auto input_length = fixed ? fixed->lengths[stage] : length;
        if (!fixed && stage != 0) {
            run_days([&](auto i) { return &std::as_const(identities).at(dates[i]); },
                [&](auto& result, const auto& stock, const auto& eval, const auto& resources, auto* slots) {
                    if (stage == 1)
                        result.structural = reduce_observations(structural_observations(stock, eval, scales, resources));
                    if (stage == 3)
                        save_stage(result, stage, admitted_f40_observations(stock, eval, parameters, graph_pool,
                            resources.idle_slots, result.audit[stage], details, nullptr, nullptr, &result.graph, slots));
                    else collect_stage(result, stock, eval, parameters, stage, resources, details);
                }, [&](Day& day, auto* slots) {
                    if (stage == 1) structural_days.add(day, supports, slots);
                    reduce_stage_day(day, stage, stage + 1, supports, ids, audit, details, slots);
                });
        }
        auto row = reduce_stage(stage, parameters, input_length, supports, ids, audit);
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
    sse340::OpeningWorkerSlots tail_slots(workers - 1);
    const auto groups = make_structural_groups(supports, structural_days, f40, &tail_slots);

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
    auto graph_resources = graph_pool.metrics();
    graph_resources["staged_f40"] = {{"scan_peak_stock_bytes", graph_stages.scan_peak},
        {"fill_peak_stock_bytes", graph_stages.fill_peak}, {"solve_peak_stock_bytes", graph_stages.solve_peak},
        {"bytes_returned_after_csr", graph_stages.returned_at_csr},
        {"bytes_returned_after_solve", graph_stages.returned_at_solve}};
    Json receipt{{"schema_version", "sse-open5m-calibration-receipt-v1"}, {"revision", revision},
        {"job_sha256", hash(job)}, {"artifacts", artifacts}, {"source_days", sources},
        {"retained_replay_peak_bytes", retained_peak}, {"inflight_replay_reserved_peak_bytes", reserved_peak},
        {"cross_day_stock_overlap_seconds", cross_day_overlap}, {"graph_resources", std::move(graph_resources)},
        {"source_query_workers", source_options.query_workers}, {"admitted_memory_limit_bytes", admission_limit},
        {"fused_cost_match", fused_cost_match},
        {"temporary_support_peak_bytes", supports.peak_bytes()},
        {"resident_support_peak_bytes", supports.resident_peak_bytes()},
        {"cpu_seconds_before_receipt", static_cast<double>(std::clock() - cpu) / CLOCKS_PER_SEC},
        {"wall_seconds_before_receipt", std::chrono::duration<double>(Clock::now() - started).count()}};
    receipt["content_sha256"] = hash(receipt);
    publish("receipt", receipt);
    return verify_output(*store);
}

}  // namespace sse_calibration
