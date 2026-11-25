#include "calibration.hpp"
#include "receipt_store.hpp"
#include "stock_pipeline.hpp"
#include "stream_reductions.hpp"
#include "../object_publication/internal.hpp"

#include <arrow/util/byte_size.h>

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
#include <numeric>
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
    std::vector<std::size_t> order(stocks.size());
    std::iota(order.begin(), order.end(), 0);
    const auto cost = [&](auto index) {
        const auto& stock = stocks[index];
        return stock.events.size() * (stock.replay.orders.size() + 1);
    };
    std::stable_sort(order.begin(), order.end(), [&](auto a, auto b) { return cost(a) > cost(b); });
    WorkerSlots slots(workers);
    std::atomic<std::size_t> next{0};
    std::atomic<bool> failed{false};
    std::mutex error_lock;
    std::exception_ptr error;
    {
        std::vector<std::jthread> threads;
        for (std::size_t i = 0; i < std::min<std::size_t>(workers, stocks.size()); ++i) {
            threads.emplace_back([&] {
                while (!failed.load(std::memory_order_relaxed)) {
                    slots.acquire();
                    const auto rank = next.fetch_add(1, std::memory_order_relaxed);
                    if (rank >= stocks.size()) {
                        slots.release();
                        break;
                    }
                    const auto index = order[rank];
                    try {
                        work(index, stocks[index], &slots);
                    } catch (const std::exception& ex) {
                        const std::scoped_lock lock(error_lock);
                        failed.store(true, std::memory_order_relaxed);
                        if (!error) error = std::make_exception_ptr(std::runtime_error(
                            stocks[index].date + "/" + stocks[index].code + ": " + ex.what()));
                    }
                    slots.release();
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
    std::vector<std::string> dates;
    Json metrics = Json::object(), receipts = Json::object();
    source::Fetch live;
    std::map<std::string, std::vector<StockDay>> cache;
    std::atomic<std::uint64_t> retained{0};
    std::uint64_t peak_admitted = 0, stock_days = 0;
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

template<class Start, class Process, class Finish>
void stream_days(Cohort& cohort, const Json& manifest, const fs::path& root, const Json& contract,
                 const Json& science, std::uint64_t input_budget, unsigned workers, unsigned query_workers,
                 bool retain, const Start& start, const Process& process, const Finish& finish) {
    for (const auto& day : manifest.at("days")) {
        auto plan_document = day.at("plan");
        const auto date = plan_document.at("date").get<std::string>();
        if (const auto cached = cohort.cache.find(date); cached != cohort.cache.end()) {
            const auto& stocks = cached->second;
            start(date, stocks.size());
            parallel_stocks(stocks, workers, process);
            finish(date);
            continue;
        }
        const auto end = date + " 09:35:00";
        if (plan_document.contains("data_time_upper_bound")
                && plan_document.at("data_time_upper_bound").get<std::string>() != end)
            throw std::invalid_argument("calibration uses the open-five-minute source cutoff");
        plan_document["data_time_upper_bound"] = end;
        const auto plan = source::Plan::from_json(plan_document);
        if (plan.tables.size() != 3 || plan.codes.empty())
            throw std::invalid_argument("calibration requires exactly three source tables and a stock pool");
        for (const auto& table : plan.tables)
            if (!table.intervals.empty()) throw std::invalid_argument("calibration requires pre-open context");
        source::Options options;
        options.query_workers = query_workers;
        const auto fetch = [&]() -> source::Fetch {
            if (day.contains("replay_tables")) {
                std::map<std::string, fs::path> paths;
                for (const std::string name : {"order", "trade", "cancel"})
                    paths.emplace(name, relative_to(root, day.at("replay_tables").at(name)));
                return source::replay_source(paths);
            }
            const auto& live = manifest.at("doris");
            if (!cohort.live)
                cohort.live = source::doris_source(relative_to(root, live.at("calendar")), query_workers,
                                                   relative_to(root, live.at("prepared_client")));
            return cohort.live;
        }();
        auto codes = plan.codes;
        std::sort(codes.begin(), codes.end());
        start(date, codes.size());
        std::vector<StockDay> cached(retain ? codes.size() : 0);
        std::vector<std::string> digests(codes.size());
        std::vector<std::uint8_t> has_events(codes.size());
        const auto first_pass = !cohort.receipts.contains(date);
        const auto input_reserve = input_budget - cohort.retained.load();
        StockPipeline pipeline(workers, query_workers + 1, retain ? input_reserve / 2 : input_reserve,
            [&](source::Stock input, WorkerSlots* slots) {
                const auto index = static_cast<std::size_t>(std::lower_bound(codes.begin(), codes.end(), input.code)
                                                           - codes.begin());
                if (index == codes.size() || codes[index] != input.code)
                    throw std::runtime_error("unexpected calibration stock: " + input.code);
                const auto& stock = day.at("stocks").at(input.code);
                auto normalized = normalize(input, stock.at("metadata"), stock.at("raw_units_per_tick").get<std::int64_t>(),
                                            channel_rows(day, input.code));
                digests[index] = source::identities_sha256(normalized.input);
                if (day.contains("expected_input_sha256"))
                    source::verify_sha256(digests[index], day.at("expected_input_sha256").at(input.code).get<std::string>());
                if (!first_pass)
                    source::verify_sha256(digests[index],
                        cohort.receipts.at(date).at("input_sha256_by_stock").at(input.code).get<std::string>());
                has_events[index] = !normalized.events.empty();
                input.tables.clear();
                process(index, normalized, slots);
                if (retain) {
                    const auto bytes = normalized.events.capacity() * sizeof(szse344::Event)
                        + normalized.replay.orders.capacity() * (sizeof(szse344::Order) + 4 * sizeof(szse344::EventSlots))
                        + normalized.replay.slots.capacity() * sizeof(szse344::EventSlots);
                    const auto previous = cohort.retained.fetch_add(bytes, std::memory_order_relaxed);
                    if (previous + bytes > input_budget - input_reserve / 2)
                        throw std::length_error("bounded replay cache exceeds input budget");
                    cached[index] = std::move(normalized);
                }
            });
        const auto telemetry = source::stream(plan, fetch, [&](source::Stock input) {
            std::uint64_t bytes = 0, rows = 0;
            for (const auto& [name, table] : input.tables) {
                rows += table.table->num_rows();
                bytes += arrow::util::TotalBufferSize(*table.table);
            }
            bytes += rows * (3 * sizeof(szse344::Event) + sizeof(szse344::Order) + 5 * sizeof(szse344::EventSlots));
            const auto proxy = plan.workload.find(input.code);
            const auto priority = proxy == plan.workload.end() ? static_cast<double>(rows) : proxy->second;
            pipeline.submit(std::move(input), bytes, priority);
        }, options);
        cohort.peak_admitted = std::max(cohort.peak_admitted, pipeline.finish() + cohort.retained.load());
        Json identities = Json::object(), no_evidence = Json::array();
        std::size_t evidence = 0;
        for (std::size_t i = 0; i < codes.size(); ++i) {
            if (digests[i].empty()) throw std::runtime_error("missing calibration stock: " + codes[i]);
            identities[codes[i]] = std::move(digests[i]);
            if (!has_events[i]) no_evidence.push_back(codes[i]);
            else ++evidence;
        }
        if (!evidence || identities.size() != plan.codes.size())
            throw std::runtime_error("day stock coverage differs: " + date);
        if (first_pass) {
            cohort.stock_days += codes.size();
            cohort.metrics[date] = telemetry.json();
            cohort.receipts[date] = {{"scientific_code_sha256", science.at("content_sha256")},
                {"replay_options", contract.at("replay_options")}, {"resolved_replay_options", contract.at("resolved_replay_options")},
                {"worker_lineage_sha256", hash(identities)}, {"expected_stock_days", plan.codes.size()},
                {"evidence_stock_days", evidence}, {"no_evidence_codes", no_evidence}, {"rejected_stock_days", 0},
                {"input_sha256_by_stock", identities}};
        }
        if (retain) cohort.cache.emplace(date, std::move(cached));
        finish(date);
        progress(manifest, root, {{"phase", "source_day"}, {"date", date}, {"stocks", identities.size()}});
    }
}

struct StageResult {
    StageParameters parameters;
    Json document;
};

struct StageRun {
    StageParameters input;
    std::string_view name;
    DailySupportRuns runs;
    std::set<std::string> support_ids;
    Json receipts = Json::object(), daily_audit = Json::object();
    std::vector<Supports> stocks;
    std::vector<Json> audit;

    StageRun(StageParameters parameters, std::string_view stage, std::uint64_t memory, std::uint64_t disk)
        : input(parameters), name(stage), runs(memory, disk) {}

    void start(std::size_t count) {
        stocks.resize(count);
        audit.resize(count);
    }

    void score(std::size_t index, const StockDay& stock, const Scales& scales, std::int64_t workspace,
               WorkerSlots* slots) {
        stocks[index] = reduce_observations(f40_observations(stock, scales, input, name, workspace, audit[index], slots));
        for (const auto& [id, run] : stocks[index]) audit[index]["supports"][id] = quality(run);
    }

    void finish_day(const std::string& date) {
        auto merged = merge_stock_runs(stocks);
        stocks.clear();
        for (auto& [id, support] : merged) {
            support_ids.insert(id);
            runs.append(id, std::move(support));
        }
        Json counts = Json::object(), eligible = Json::object(), matching = Json::object();
        for (const auto& row : audit) {
            for (const auto key : {"episodes", "candidates", "retained_candidates", "matches",
                                   "path_count", "single_edge_paths"}) {
                if (row.contains(key))
                    counts[key] = counts.value(key, std::uint64_t{0}) + row.at(key).get<std::uint64_t>();
            }
            for (const auto& [id, support] : row.at("supports").items())
                eligible[id] = eligible.value(id, std::uint64_t{0}) + support.at("eligible_observations").get<std::uint64_t>();
            if (row.contains("matching_sha256")) matching[row.at("code").get<std::string>()] = row.at("matching_sha256");
        }
        auto& daily = daily_audit[date];
        daily = {{"stock_days", audit.size()}, {"counts", counts}, {"eligible_observations", eligible},
                 {"stock_results_sha256", hash(Json(audit))}};
        if (!matching.empty()) daily["matching_sha256"] = hash(matching);
        receipts[date] = hash(daily);
        audit.clear();
    }
};

template<class Scan>
StageResult calibrate_f40(const Cohort& cohort, const Scales& scales,
                          const Json& job, const fs::path& root, const Json& fixed, Json& timing,
                          std::array<std::unique_ptr<StageRun>, 4>& precomputed, const Scan& scan,
                          std::uint64_t memory, std::uint64_t disk, Json& resources) {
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
            if (stage.at("stage").get<std::string>() != name) throw std::invalid_argument("frozen F40 stage order differs");
            input = StageParameters::from_json(stage.at("input_parameters"));
            theta = stage.at("theta40_L_input").get<double>();
        }
        auto stage = std::move(precomputed[i]);
        if (!stage) {
            stage = std::make_unique<StageRun>(input, name, memory, disk);
            scan(*stage);
        }
        Json output;
        for (const auto& id : stage->support_ids)
            output[id] = stage->runs.finish(id, std::array{probabilities[i]}).values[0];
        const auto& receipts = stage->receipts;
        daily_audit[name] = std::move(stage->daily_audit);
        resources[name] = stage->runs.metrics();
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
    if (job.at("schema_version").get<std::string>() != "szse-open5m-calibration-job-v1"
        || !std::regex_match(job.at("revision").get<std::string>(), std::regex("[a-f0-9]{40}")))
        throw std::invalid_argument("unknown calibration job schema");
    const auto root = manifest.parent_path();
    const auto contract = read_verified(job.at("contract"));
    const auto science = setup_science(job, root);
    const auto workers = job.value("workers", 12U);
    const auto query_workers = job.value("query_workers", 2U);
    const auto graph_bytes = job.value("graph_bytes_per_worker", 1LL << 30);
    const auto input_bytes = job.value("retained_input_bytes", 48ULL << 30);
    const auto support_bytes = job.value("support_memory_bytes", 4ULL << 30);
    const auto spill_bytes = job.value("support_spill_bytes", 32ULL << 30);
    constexpr auto source_memory = 2ULL * (768ULL << 20) + 2ULL * 3 * source::hard_bytes;
    if (!workers || workers > 16 || !query_workers || query_workers > 2 || graph_bytes < 64LL << 20
        || graph_bytes > 16LL << 30 || input_bytes < 1 * (1ULL << 20) || input_bytes > 80ULL << 30
        || support_bytes > 16ULL << 30 || spill_bytes > 128ULL << 30
        || static_cast<std::uint64_t>(graph_bytes) * workers + input_bytes + support_bytes + source_memory > 88ULL << 30)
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
    Json wall, reduction_resources;
    Cohort cohort;
    cohort.dates = requested_dates;
    const auto scan = [&](bool retain, const auto& start, const auto& score, const auto& finish) {
        stream_days(cohort, job, root, contract, science, input_bytes, workers, query_workers,
                    retain, start, score, finish);
    };
    Scales scales{};
    Json frozen_stages;
    if (!fixed.is_null()) {
        if (fixed.at("kernel").at("sha256").get<std::string>() != fixed_kernel_sha
            || fixed.at("stages").at("sha256").get<std::string>() != fixed_stages_sha)
            throw std::invalid_argument("fixed inputs differ from signed v7 objects");
        const auto upstream = read_verified(fixed.at("kernel"));
        frozen_stages = read_verified(fixed.at("stages"));
        if (upstream.at("dates") != Json(calendar) || frozen_stages.at("dates") != Json(calendar)
            || frozen_stages.at("content_sha256").get<std::string>() != fixed_content_sha)
            throw std::invalid_argument("fixed v7 upstream contract differs");
        scales = Scales::from_json(frozen_parameter_values(upstream));
    }
    constexpr auto stage_count = stage_names.size();
    std::array<std::unique_ptr<StageRun>, stage_count> stages;
    const auto fused = !fixed.is_null();
    const auto resident = support_bytes / (fused ? stage_count + 2 : 2);
    const auto disk = spill_bytes / (fused ? stage_count + 2 : 2);
    for (std::size_t i = 0; fused && i < stages.size(); ++i) {
        const auto& stage = frozen_stages.at("stages").at(i);
        if (stage.at("stage").get<std::string>() != stage_names[i])
            throw std::invalid_argument("frozen F40 stage order differs");
        stages[i] = std::make_unique<StageRun>(StageParameters::from_json(stage.at("input_parameters")),
                                               stage_names[i], resident, disk);
    }
    StructuralReduction structural_reduction(resident, disk);
    std::vector<Supports> structural_rows;
    std::vector<Json> metadata;
    std::atomic<std::uint64_t> day_support_bytes{0};
    const auto account = [&](const Supports& supports) {
        std::uint64_t bytes = 0;
        for (const auto& [id, support] : supports)
            bytes += (support.values.capacity() + support.weights.capacity()) * sizeof(double);
        if (day_support_bytes.fetch_add(bytes, std::memory_order_relaxed) + bytes > support_bytes / 4)
            throw std::length_error("single-day calibration support exceeds memory reservation");
    };
    const auto structural_start = [&](std::size_t count) {
        structural_rows.resize(count);
        metadata.resize(count);
        day_support_bytes = 0;
    };
    const auto structural_score = [&](std::size_t i, const StockDay& stock, WorkerSlots* slots) {
        structural_rows[i] = reduce_observations(structural_observations(stock, scales, graph_bytes, slots));
        account(structural_rows[i]);
        metadata[i] = stock.metadata;
        metadata[i]["code"] = stock.code;
    };
    const auto structural_day = [&](const std::string& date) {
        structural_reduction.append(date, structural_rows, metadata);
        structural_rows.clear();
        metadata.clear();
    };
    std::vector<Json> kernel_rows, kernel_day;
    std::unique_ptr<publication::detail::Scratch> summary_store;
    std::ofstream summary_output;
    publication::detail::StreamHash summary_digest;
    if (!bounded) {
        summary_store = std::make_unique<publication::detail::Scratch>(fs::temp_directory_path());
        summary_output.open(summary_store->path() / "stock-kernel.jsonl", std::ios::binary);
        summary_output.exceptions(std::ios::badbit | std::ios::failbit);
        summary_digest.add("[");
    }
    bool first_summary = true;
    std::uint64_t summary_bytes = 0;
    scan(bounded && !fused, [&](const auto&, std::size_t count) {
        kernel_day.resize(count);
        if (!fused) return;
        structural_start(count);
        for (const auto& stage : stages) stage->start(count);
    }, [&](std::size_t i, const StockDay& stock, WorkerSlots* slots) {
        kernel_day[i] = kernel_observations(stock);
        if (!fused) return;
        structural_score(i, stock, slots);
        for (const auto& stage : stages) {
            stage->score(i, stock, scales, graph_bytes, slots);
            account(stage->stocks[i]);
        }
    }, [&](const auto& date) {
        for (auto& row : kernel_day) {
            if (bounded) {
                kernel_rows.push_back(std::move(row));
                continue;
            }
            const auto bytes = publication::canonical_json(row);
            summary_bytes += bytes.size() + 1;
            if (summary_bytes > spill_bytes / 2) throw std::length_error("kernel summary exceeds temporary storage budget");
            summary_output << bytes << '\n';
            if (!first_summary) summary_digest.add(",");
            summary_digest.add(bytes);
            first_summary = false;
        }
        kernel_day.clear();
        if (!fused) return;
        structural_day(date);
        for (const auto& stage : stages) stage->finish_day(date);
    });
    wall[fused ? "source_and_fused_stock_compute" : "source_and_kernel_observations"]
        = std::chrono::duration<double>(Clock::now() - started).count();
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
        Json fit;
        if (bounded) {
            fit = fit_scales(cohort.dates, kernel_rows);
            kernel["stock_summary_sha256"] = hash(Json(std::move(kernel_rows)));
        } else {
            summary_output.close();
            std::ifstream rows(summary_store->path() / "stock-kernel.jsonl", std::ios::binary);
            fit = fit_scales_file(cohort.dates, rows);
            summary_digest.add("]");
            kernel["stock_summary_sha256"] = summary_digest.finish().sha256;
            rows.close();
            summary_store.reset();
        }
        kernel["scales"] = fit.at("scales");
        kernel["date_medians"] = fit.at("date_medians");
        kernel["stock_day_count"] = fit.at("stock_day_count");
    }
    if (!fused) scales = Scales::from_json(frozen_parameter_values(kernel));
    if (bounded) {
        kernel["timing_only"] = true;
        kernel["full_calendar"] = calendar;
    }
    kernel["bundle_sha256"] = hash(kernel);
    wall["kernel_fit"] = std::chrono::duration<double>(Clock::now() - stage_started).count();
    progress(job, root, {{"phase", "kernel_fit"}, {"stocks", cohort.stock_days}});

    stage_started = Clock::now();
    if (!fused)
        scan(false, [&](const auto&, auto count) { structural_start(count); }, structural_score, structural_day);
    auto groups = structural_reduction.finish();
    reduction_resources["structural"] = structural_reduction.metrics();
    wall["structural"] = std::chrono::duration<double>(Clock::now() - stage_started).count();
    progress(job, root, {{"phase", "structural"}, {"stocks", cohort.stock_days}});
    const auto f40 = calibrate_f40(cohort, scales, job, root, frozen_stages, wall, stages,
        [&](StageRun& stage) {
            scan(false, [&](const auto&, auto count) { stage.start(count); day_support_bytes = 0; },
                [&](std::size_t i, const StockDay& stock, WorkerSlots* slots) {
                    stage.score(i, stock, scales, graph_bytes, slots);
                    account(stage.stocks[i]);
                }, [&](const auto& date) { stage.finish_day(date); });
        }, resident, disk, reduction_resources);
    cohort.cache.clear();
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
        {"retained_event_and_replay_bytes", cohort.retained.load()}, {"phase_wall_seconds", wall},
        {"peak_admitted_input_and_replay_bytes", cohort.peak_admitted}, {"reduction_resources", reduction_resources},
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
