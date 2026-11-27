#include "opening_scored_orders.hpp"
#include "opening_math.hpp"
#include "opening_prestate.hpp"
#include "opening_window_states.hpp"
#include "score_probe.hpp"
#include "../../native/opening_cpp/opening_matching_resources.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <future>
#include <iostream>
#include <limits>
#include <optional>
#include <stdexcept>
#include <string_view>
#include <syncstream>

namespace szse344 {
namespace {
constexpr std::size_t cancel_begin = 0, repost_begin = 7, aggressive_begin = 20, chain_begin = 22,
    iceberg_begin = 35, response_begin = 36, bbo_begin = 42, templates_begin = opening_base_order_columns.size();
constexpr std::int64_t open = (9 * 3600 + 30 * 60) * 1000000000LL;
}  // namespace

std::vector<OpeningScoredOrder> opening_scored_orders(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, const OpeningScoredOrderOptions& options, std::vector<OpeningRetreat>* retreat,
    OpeningStockMatchingEvidence* evidence, const OpeningPrestate* tape) {
    using Clock = std::chrono::steady_clock;
    const bool trace = std::getenv("SIRUI_SZSE344_TRACE_STAGES") != nullptr;
    auto started = Clock::now();
    const auto complete_stage = [&](const char* name) {
        const auto now = Clock::now();
        const auto duration = std::chrono::duration_cast<std::chrono::nanoseconds>(now - started).count();
        started = now;
        if (trace) std::osyncstream(std::clog) << "SZSE344_STAGE " << name << " " << duration << std::endl;
        return duration;
    };
    std::vector<OpeningScoredOrder> rows;
    rows.reserve(plan.orders.size());
    std::vector<std::size_t> row_by_slot(plan.orders.size(), OrderSlotIndex::missing);
    for (std::size_t slot = 0; slot < plan.orders.size(); ++slot) {
        const auto& order = plan.orders[slot];
        const auto& event = events[order.event];
        if (event.timestamp >= day + open && is_observable_opening_event(event, order)) {
            row_by_slot[slot] = rows.size();
            rows.push_back({event.id, order.side, 0, {}});
        }
    }
    const auto row_for = [&](std::int64_t id) {
        const auto slot = plan.find_order(events, id);
        if (slot == OrderSlotIndex::missing || row_by_slot[slot] == OrderSlotIndex::missing) {
            throw std::out_of_range("unknown scored opening order");
        }
        return row_by_slot[slot];
    };
    std::vector<decltype(OpeningScoredOrder::observed)> received(rows.size());
    const auto sink = [&](std::size_t offset, std::size_t count) -> OpeningOrderScoreSink {
        if (offset + count > opening_scored_order_columns.size()) {
            throw std::logic_error("order scorer column range exceeds the frozen inventory");
        }
        return [&, offset, count, previous = std::int64_t{}, position = rows.size()](
                std::int64_t order, std::size_t factor, double value, bool observed) mutable {
            if (factor >= count || !std::isfinite(value) || value < 0.0 || value > 1.0 || (!observed && value != 0.0)) {
                throw std::logic_error("invalid order scorer contribution");
            }
            // Mechanism workers combine their results before emitting each order's contributions.
            if (position == rows.size() || previous != order) {
                const auto next = position == rows.size() ? 0 : position + 1;
                position = next < rows.size() && rows[next].id == order ? next : row_for(order);
                previous = order;
            }
            const auto column = offset + factor;
            if (received[position][column]) throw std::logic_error("duplicate order scorer contribution");
            received[position][column] = true;
            rows[position].contributions[column] = value;
            if (observed) rows[position].observed[column] = true;
        };
    };
    const auto score_iceberg = [&](const OpeningOrderScoreSink& output, std::span<const std::uint8_t> marketable) {
        const auto began = Clock::now();
        const auto episodes = opening_f40_episodes(events, plan, day, options.episode_wall, options.episode_event_gate,
            marketable);
        const auto matching = match_f40_opening(events, plan, day, episodes, options.iceberg,
            options.iceberg_graph_budget, options.idle_slots);
        const auto f40 = score_f40_opening(events, plan, day, episodes, matching, options.iceberg_length,
            options.chain.horizon_ns, output);
        if (evidence) {
            evidence->f40_episodes = static_cast<std::int64_t>(episodes.size());
            evidence->f40_candidates = matching.scans[0].eligible + matching.scans[1].eligible;
            evidence->f40_positive_edges = matching.scans[0].positive + matching.scans[1].positive;
            evidence->f40_matches = static_cast<std::int64_t>(matching.selected.size());
            evidence->f40_valid_paths = f40.valid_paths;
            evidence->f40_max_component_edges = matching.maximum_component_edges;
            evidence->f40_candidate_nanoseconds = matching.candidate_nanoseconds;
            evidence->f40_graph_nanoseconds = matching.graph_nanoseconds;
            evidence->f40_assignment_nanoseconds = matching.assignment_nanoseconds;
            evidence->f40_edges.reserve(matching.selected.size());
            for (const auto& edge : matching.selected) {
                evidence->f40_edges.push_back({edge, episodes[edge.episode_id].order_id});
            }
        }
        if (trace && options.parallel_iceberg) {
            const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - began).count();
            std::osyncstream(std::clog) << "SZSE344_STAGE f40_parallel " << elapsed << std::endl;
            std::osyncstream(std::clog) << "SZSE344_F40_WORK " << matching.candidate_nanoseconds << " "
                << matching.graph_nanoseconds << " " << matching.assignment_nanoseconds << " "
                << matching.scans[0].positive + matching.scans[1].positive << " "
                << matching.maximum_component_edges << std::endl;
        }
    };
    const auto owned_tape = tape && tape->has_fifo ? nullptr : prepare_opening_prestate(events, plan, day, true);
    if (owned_tape) tape = owned_tape.get();
    const auto prestate_nanoseconds = complete_stage("prestate");
    struct ScoredContribution { double value = 0.0; bool observed = false, received = false; };
    std::vector<ScoredContribution> iceberg_contributions;
    Clock::time_point iceberg_finished;
    std::future<void> iceberg_job;
    const auto release_slot = [](opening_cpp::OpeningWorkerSlots* slots) { slots->release(); };
    using IcebergPermit = std::unique_ptr<opening_cpp::OpeningWorkerSlots, decltype(release_slot)>;
    const auto start_iceberg = [&](IcebergPermit borrowed = {}) {
        iceberg_contributions.resize(rows.size());
        iceberg_job = std::async(std::launch::async, [&, borrowed = std::move(borrowed)]() mutable {
            const auto worker_slot = std::move(borrowed);
            score_iceberg([&](std::int64_t id, std::size_t factor, double value, bool observed) {
                auto& row = iceberg_contributions[row_for(id)];
                if (factor != 0 || row.received) throw std::logic_error("invalid parallel F40 contribution");
                row = {value, observed, true};
            }, opening_marketable_orders(*tape));
            if (trace) iceberg_finished = Clock::now();
        });
    };
    if (options.parallel_iceberg && !options.bounded_bbo_limit) start_iceberg();

    opening_cancel_lifecycle_factors(events, plan, day, options.cancellation,
        sink(cancel_begin, repost_begin - cancel_begin), tape);
    complete_stage("cancel_lifecycle");
    const auto residual = options.repost.last(signature_bytes);
    auto candidate_stock = prepare_opening_candidate_stock(events, plan, day, options.candidate, residual, tape);
    const auto candidate_prepare_nanoseconds = complete_stage("candidate_prepare");
    auto response_index = prepare_opening_response_index(events, plan, day, options.impact_scoring,
        options.impact_response, tape, options.idle_slots);
    const auto response_index_nanoseconds = complete_stage("response_index");
    std::optional<OpeningImpactLinkScan> linked_impact(std::in_place, options.impact_scoring,
        options.impact_response, *response_index, sink(response_begin, impact_response_factors));
    OpeningPairWinners winners{};
    OpeningChainLinkScan chain_links{options.scoring, winners};
    OpeningTemplateActionSeed template_seed{options.templates.memory_limit};
    std::int64_t repost_elapsed = 0;
    bool repost_finished = false;
    const auto score_repost = [&](OpeningBboLinkScan* links) {
        const auto began = Clock::now();
        opening_repost_factors(events, plan, day, options.candidate, options.repost, options.refresh_ticks,
            options.repost_price_ticks, options.priority_price_ticks, options.priority_queue,
            sink(repost_begin, aggressive_begin - repost_begin), retreat, options.impact_response.quantity_reduction,
            candidate_stock.get(), &chain_links, options.idle_slots, &*linked_impact, links, &template_seed);
        repost_elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - began).count();
        repost_finished = true;
    };
    const auto score_bbo = [&](const OpeningOrderScoreSink& output, const OpeningBboLinkSource& links = {},
            const ImpactResponseOptions* bounded = nullptr) {
        const auto began = Clock::now();
        const auto bbo = opening_bbo_matches(events, plan, day, options.candidate, residual,
            bounded ? *bounded : options.impact_response, options.bbo_penalty, options.chain.horizon_ns, output, candidate_stock.get(), options.idle_slots, tape, links);
        const auto duration = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - began).count()
            - (links ? repost_elapsed : 0);
        if (evidence) {
            evidence->bbo_transitions = bbo.transitions;
            evidence->bbo_edges = bbo.retained_edges[0] + bbo.retained_edges[1];
            evidence->bbo_matches = static_cast<std::int64_t>(bbo.rows.size());
            evidence->bbo_ordering_nanoseconds = bbo.ordering_nanoseconds;
            evidence->bbo_assignment_nanoseconds = bbo.assignment_nanoseconds;
            evidence->bbo_enumerated_candidates = bbo.enumerated_candidates;
            evidence->bbo_scored_candidates = bbo.scored_candidates;
            evidence->bbo_nanoseconds = duration;
        }
        if (trace && options.parallel_iceberg) std::osyncstream(std::clog) << "SZSE344_STAGE bbo_parallel " << duration << std::endl;
    };
    constexpr auto bbo_count = templates_begin - bbo_begin;
    const auto bbo_sink = sink(bbo_begin, bbo_count);
    const bool shared_bbo = !options.parallel_iceberg && options.impact_response.production_math
        && options.impact_response.memory_limit <= 2LL * 1024 * 1024 * 1024
        && shares_opening_bbo_scan(*candidate_stock);
    if (shared_bbo) score_bbo(bbo_sink, [&](OpeningBboLinkScan& links) { score_repost(&links); });
    if (!repost_finished) score_repost(nullptr);
    complete_stage(shared_bbo ? "repost_bbo" : "repost");
    const auto repost_nanoseconds = candidate_prepare_nanoseconds + repost_elapsed;
    std::vector<std::array<ScoredContribution, bbo_count>> bbo_contributions;
    std::future<void> bbo_job;
    const auto start_bbo = [&](std::counting_semaphore<16>* borrowed) {
        const auto release = [](auto* slots) { slots->release(); };
        std::unique_ptr<std::counting_semaphore<16>, decltype(release)> slot(borrowed, release);
        bbo_contributions.resize(rows.size());
        bbo_job = std::async(std::launch::async, [&, slot = std::move(slot)]() mutable {
            const auto worker_slot = std::move(slot);
            score_bbo([&](std::int64_t id, std::size_t factor, double value, bool observed) {
                auto& fields = bbo_contributions[row_for(id)];
                if (factor >= fields.size() || fields[factor].received) throw std::logic_error("invalid parallel BBO contribution");
                fields[factor] = {value, observed, true};
            });
        });
    };
    const bool impact_fused = linked_impact->consumed;
    linked_impact.reset();
    const auto aggressive = opening_aggressive_factors(events, plan, day, options.aggressive,
        sink(aggressive_begin, chain_begin - aggressive_begin), tape);
    complete_stage("aggressive");
    if (evidence) {
        evidence->aggressive_nodes = aggressive.aggressive_orders;
        evidence->censored_nodes = aggressive.censored_nodes;
        evidence->positive_count_numerator = aggressive.positive_count_numerator;
        evidence->censored_positive_count_numerator = aggressive.censored_positive_count_numerator;
    }
    {
        complete_opening_chain_links(chain_links, *candidate_stock, events, plan, day, options.candidate,
            options.impact_response, tape, response_index.get());
        opening_chain_factors(events, plan, day, winners, options.chain, sink(chain_begin, iceberg_begin - chain_begin));
        if (evidence) {
            evidence->chain_candidates_examined = winners.counts[14];
            evidence->chain_candidates_retained = winners.counts[13];
            evidence->chain_matches = static_cast<std::int64_t>(winners.rows.size());
            evidence->special_positive_gap_edges = winners.special_positive_gap_edges;
        }
    }
    winners = {};
    const auto chain_nanoseconds = prestate_nanoseconds + response_index_nanoseconds + complete_stage("chain");
    const auto iceberg_sink = sink(iceberg_begin, response_begin - iceberg_begin);
    IcebergPermit overlap_worker;
    if (options.parallel_iceberg && options.bounded_bbo_limit && impact_fused) {
        // Keep the mixed pool on its normal path while regular scorers still need
        // the shared workers. The heavy tail can overlap both graph stages.
        constexpr int idle_headroom = 13;
        opening_cpp::OpeningWorkerLease available(options.idle_slots, idle_headroom);
        if (available.count() == idle_headroom + 1) {
            available.release();
            if (options.idle_slots->try_acquire()) overlap_worker.reset(options.idle_slots);
        }
    }
    const bool bounded_bbo = static_cast<bool>(overlap_worker);
    if (bounded_bbo) {
        // Both graphs start after the response index and repost scratch are released.
        response_index.reset();
        start_iceberg(std::move(overlap_worker));
    }
    bool bbo_scored = shared_bbo;
    if (iceberg_job.valid()) {
        if (bounded_bbo && iceberg_job.wait_for(std::chrono::seconds(0)) != std::future_status::ready) {
            auto bounded = options.impact_response;
            bounded.memory_limit = options.bounded_bbo_limit;
            const auto bbo_started = trace ? Clock::now() : Clock::time_point{};
            try {
                score_bbo(bbo_sink, {}, &bounded);
                bbo_scored = true;
            } catch (const opening_cpp::OpeningBboGraphBudget&) {
                if (trace) std::osyncstream(std::clog) << "SZSE344_BBO_OVERLAP_BUDGET_FALLBACK\n";
            } catch (const std::length_error& error) {
                // The original BBO scorer reports an oversized action window as a length error.
                if (std::string_view(error.what()) != "opening BBO action window exceeds the recorded byte budget") throw;
                if (trace) std::osyncstream(std::clog) << "SZSE344_BBO_OVERLAP_BUDGET_FALLBACK\n";
            }
            const auto bbo_finished = trace ? Clock::now() : Clock::time_point{};
            iceberg_job.get();
            if (trace && bbo_scored) {
                const auto overlap = std::max(Clock::duration::zero(),
                    std::min(iceberg_finished, bbo_finished) - bbo_started);
                std::osyncstream(std::clog) << "SZSE344_F40_BBO_OVERLAP "
                    << std::chrono::duration_cast<std::chrono::nanoseconds>(overlap).count() << '\n';
            }
        } else {
            if (!impact_fused && options.early_bbo && options.idle_slots
                    && iceberg_job.wait_for(std::chrono::seconds(0)) != std::future_status::ready
                    && options.idle_slots->try_acquire()) {
                start_bbo(options.idle_slots);
                if (trace) std::osyncstream(std::clog) << "SZSE344_STAGE bbo_before_f40 1" << std::endl;
            }
            iceberg_job.get();
        }
        for (std::size_t i = 0; i < rows.size(); ++i) {
            const auto& contribution = iceberg_contributions[i];
            if (!contribution.received) throw std::logic_error("parallel F40 contribution is missing");
            iceberg_sink(rows[i].id, 0, contribution.value, contribution.observed);
        }
        std::vector<ScoredContribution>().swap(iceberg_contributions);
        complete_stage("f40_join");
        if (!impact_fused && !bbo_job.valid()) start_bbo(nullptr);
    } else {
        score_iceberg(iceberg_sink, opening_marketable_orders(*tape));
        complete_stage("f40");
    }
    std::int64_t impact_response_nanoseconds = 0;
    if (!impact_fused) {
        opening_impact_responses(events, plan, day, options.candidate, options.impact_scoring, options.impact_response,
            {}, sink(response_begin, impact_response_factors), options.idle_slots, candidate_stock.get(), tape,
            response_index.get());
        impact_response_nanoseconds = complete_stage("impact_response");
    }
    response_index.reset();
    if (bbo_job.valid()) {
        bbo_job.get();
        for (std::size_t i = 0; i < rows.size(); ++i) {
            for (std::size_t factor = 0; factor < bbo_count; ++factor) {
                const auto& contribution = bbo_contributions[i][factor];
                if (!contribution.received) throw std::logic_error("parallel BBO contribution is missing");
                bbo_sink(rows[i].id, factor, contribution.value, contribution.observed);
            }
        }
        std::vector<std::array<ScoredContribution, bbo_count>>().swap(bbo_contributions);
        complete_stage("bbo_join");
    } else if (!bbo_scored) {
        score_bbo(bbo_sink);
        complete_stage("bbo");
    }
    const auto template_started = Clock::now();
    const auto templates = opening_response_templates(events, plan, day, options.candidate, residual, options.templates,
        sink(templates_begin, opening_template_columns.size()), {}, candidate_stock.get(), tape, options.idle_slots,
        &template_seed);
    if (evidence) {
        evidence->repost_nanoseconds = repost_nanoseconds;
        evidence->chain_nanoseconds = chain_nanoseconds;
        evidence->impact_response_nanoseconds = impact_response_nanoseconds;
        evidence->response_template_assignments = templates.event_assignments;
        evidence->response_template_nanoseconds = std::chrono::duration_cast<std::chrono::nanoseconds>(
            Clock::now() - template_started).count();
    }
    complete_stage("response_templates");
    for (const auto& mask : received) {
        if (!mask.all()) throw std::logic_error("incomplete order scorer contribution");
    }
    return rows;
}

std::vector<MechanismRow> opening_mechanisms(std::span<const OpeningScoredOrder> orders) {
    // F02 and the 3-second F04 are published base columns outside the 63-member union.
    constexpr int pick_family[] = {-1, 0, 0, -1, 0, 0, 0};
    std::vector<MechanismRow> output;
    output.reserve(orders.size());
    for (const auto& order : orders) {
        MechanismRow row{};
        for (std::size_t i = 0; i < order.contributions.size(); ++i) {
            const int family = i < repost_begin ? pick_family[i] : (i < aggressive_begin || i == 34) ? 1
                : i < response_begin ? 2 : 3;
            if (family < 0 || !order.observed.test(i)) continue;
            row.family[family] = std::max(row.family[family], order.contributions[i]);
            row.observed.set(family);
        }
        output.push_back(row);
    }
    return output;
}

#ifdef SZSE344_OPENING_PHASE
namespace {
using PurposeColumns = decltype(ProxyColumns::purposes);
constexpr auto purpose_count = opening_purpose_columns.size();
constexpr auto nan = std::numeric_limits<double>::quiet_NaN();

struct PurposeRequests {
    std::vector<PurposeMarketInput> requests;
    std::vector<double> retreat_scores;
};

PurposeRequests prepare_purpose_requests(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const OpeningScoredOrder> orders, std::span<const MechanismRow> mechanisms,
    std::span<const OpeningRetreat> retreat) {
    const auto start = day + open;
    std::vector<std::size_t> row_by_slot(plan.orders.size(), OrderSlotIndex::missing);
    PurposeRequests output{std::vector<PurposeMarketInput>(orders.size()), std::vector<double>(orders.size())};
    auto& [requests, retreat_scores] = output;
    std::vector<bool> cancelled(orders.size());
    std::vector<std::int64_t> retreat_time(orders.size(), std::numeric_limits<std::int64_t>::max());
    std::size_t next = 0;
    for (std::size_t slot = 0; slot < plan.orders.size() && next < orders.size(); ++slot) {
        if (events[plan.orders[slot].event].id == orders[next].id) row_by_slot[slot] = next++;
    }
    if (next != orders.size()) {
        std::fill(row_by_slot.begin(), row_by_slot.end(), OrderSlotIndex::missing);
        for (std::size_t i = 0; i < orders.size(); ++i) {
            const auto slot = plan.find_order(events, orders[i].id);
            if (slot != OrderSlotIndex::missing && row_by_slot[slot] == OrderSlotIndex::missing) row_by_slot[slot] = i;
        }
    }
    for (std::size_t i = 0; i < events.size(); ++i) {
        const auto& event = events[i];
        if ((event.kind != Kind::order && event.kind != Kind::cancel) || event.timestamp < start
                || !is_observable_opening_event(event, plan.orders[plan.slots[i].first])) continue;
        const auto index = row_by_slot[plan.slots[i].first];
        if (index == OrderSlotIndex::missing) continue;
        if (event.kind == Kind::order || !cancelled[index]) requests[index] = {event.id, event.timestamp};
        if (event.kind == Kind::cancel) cancelled[index] = true;
    }
    for (const auto& candidate : retreat) {
        const auto slot = plan.find_order(events, candidate.order_id);
        if (slot == OrderSlotIndex::missing || row_by_slot[slot] == OrderSlotIndex::missing) {
            throw std::out_of_range("unknown opening retreat order");
        }
        const auto i = row_by_slot[slot];
        if (candidate.score > retreat_scores[i]
                || (candidate.score == retreat_scores[i] && candidate.action_time < retreat_time[i])) {
            retreat_scores[i] = candidate.score;
            retreat_time[i] = candidate.action_time;
        }
    }
    for (std::size_t i = 0; i < orders.size(); ++i) {
        if (retreat_scores[i] > mechanisms[i].family[0]) requests[i].action_time = retreat_time[i];
    }
    return output;
}

PurposeColumns reduce_purposes(std::span<const OpeningScoredOrder> orders, std::span<const OpeningOrderContext> contexts,
    std::span<const MechanismRow> mechanisms, std::span<const PurposeMarketEvidence> market,
    std::span<const double> retreat_scores) {
    PurposeColumns result{};
    if (orders.empty()) {
        for (auto& side : result) side.fill(nan);
        return result;
    }
    if (market.size() != orders.size() || retreat_scores.size() != orders.size()) {
        throw std::logic_error("opening purpose market evidence differs from scored orders");
    }
    std::array<std::array<std::vector<double>, purpose_count>, 2> columns;
    std::array<std::array<std::vector<double>, 4>, 2> joint;
    std::array<std::vector<double>, 2> all_pressures;
    const auto buy_orders = static_cast<std::size_t>(std::ranges::count(orders, Side::buy, &OpeningScoredOrder::side));
    for (std::size_t j = 0; j < purpose_count; ++j) {
        columns[0][j].reserve(buy_orders);
        columns[1][j].reserve(orders.size() - buy_orders);
    }
    for (auto& pressure : all_pressures) pressure.reserve(orders.size());
    std::size_t joint_recovery = 0;
    for (std::size_t i = 0; i < orders.size(); ++i) {
        const auto& row = orders[i];
        const auto& context = contexts[i];
        const auto& m = mechanisms[i];
        const auto& x = market[i];
        const auto& k = context.values;
        const auto& f = row.contributions;
        const auto side = row.side == Side::buy ? 0 : 1;
        const auto sign = static_cast<int>(row.side);
        const auto strength = *std::max_element(m.family.begin(), m.family.end());
        const auto cancel = m.family[0], refresh = std::max(f[12], f[35]), passive = k[5], aggressive = k[14];
        const auto child = std::max({f[21], f[25], f[31]});
        const auto retreat_score = std::max(cancel, retreat_scores[i]);
        const auto lr = std::max(cancel, m.family[3]) * retreat_score;
        const double aligned_pressure = strength * aggressive * k[8], trend = child * k[20];
        const double counterflow = strength * passive * k[9], cancel_amount = strength * cancel;
        const std::array<double, purpose_count> values{
            strength * passive * k[0], refresh * passive, refresh * passive * x.refill,
            strength * passive * std::max(-k[3], 0.0), 0.0,
            std::max({f[12], f[30], f[42], f[43]}) * k[6], std::max(f[15], f[26]) * k[1],
            strength * aggressive, strength * k[15], strength * k[16], child * aggressive,
            side == 0 ? aligned_pressure : 0.0, side == 1 ? aligned_pressure : 0.0,
            side == 0 ? trend : 0.0, side == 1 ? trend : 0.0,
            side == 0 ? counterflow : 0.0, side == 1 ? counterflow : 0.0,
            lr * x.withdrawal_strength[0], lr * x.withdrawal_strength[1], lr * x.withdrawal_strength[2],
            (cancel_amount * sign) * x.cancel_impact, cancel_amount * std::abs(x.cancel_impact),
            strength * passive * x.submission_liquidity[0], strength * passive * x.submission_liquidity[1],
            strength * passive * x.submission_liquidity[2], strength * retreat_score * x.action_liquidity,
            x.directional_sign == sign ? strength * x.directional_strength : 0.0,
            x.directional_sign == -sign ? strength * x.directional_strength : 0.0, 0.0, 0.0, 0.0};
        for (std::size_t j = 0; j < values.size(); ++j) columns[side][j].push_back(values[j]);
        for (std::size_t j = 0; j < all_pressures.size(); ++j) all_pressures[j].push_back(values[11 + j]);
        if (m.observed.any() && context.observed[5] && context.observed[14]) {
            joint[side][0].push_back(strength * passive);
            joint[side][1].push_back(strength * aggressive);
        }
        const bool refill_valid = x.recovery_observed && (row.observed[12] || row.observed[35]) && context.observed[5];
        const bool withdrawal_valid = m.observed.any() && x.shock_feed_known;
        if (refill_valid && withdrawal_valid) {
            ++joint_recovery;
            joint[side][2].push_back(values[2]);
            joint[side][3].push_back(values[25]);
        }
    }
    const auto sum = [](std::span<const double> rows) {
        const auto value = opening_math::numpy_pairwise_sum(rows);
        return value == 0.0 ? 0.0 : value;
    };
    const auto total = static_cast<double>(orders.size());
    const auto balance = std::min(sum(columns[0][0]), sum(columns[1][0])) / total;
    const std::array pressures{sum(all_pressures[0]), sum(all_pressures[1])};
    const auto pressure_sum = pressures[0] + pressures[1];
    const auto contrast = [](double left, double right) { return left + right > 0.0 ? (left - right) / (left + right) : 0.0; };
    for (std::size_t side = 0; side < result.size(); ++side) {
        for (std::size_t j = 0; j < result[side].size(); ++j) result[side][j] = sum(columns[side][j]) / total;
        result[side][4] = balance;
        result[side][28] = contrast(sum(joint[side][0]), sum(joint[side][1]));
        result[side][29] = joint_recovery / total >= .8 ? contrast(sum(joint[side][2]), sum(joint[side][3])) : nan;
        result[side][30] = pressure_sum > 0.0 ? pressures[side] / pressure_sum : 0.0;
    }
    return result;
}
}  // namespace

ProxyColumns reduce_opening_proxies(std::span<const Event> events, const ReplayPlan& plan, std::int64_t day,
    std::span<const OpeningScoredOrder> orders, const OpeningContextOptions& context_options, double lambda_rv,
    std::span<const OpeningRetreat> retreat, double depletion_scale, const OpeningPrestate* tape) {
    const auto mechanisms = opening_mechanisms(orders);
    const auto purpose = depletion_scale > 0.0 && !orders.empty()
        ? prepare_purpose_requests(events, plan, day, orders, mechanisms, retreat) : PurposeRequests{};
    const auto owned_tape = tape && tape->has_context_levels ? nullptr
        : prepare_opening_prestate(events, plan, day, true, true);
    if (owned_tape) tape = owned_tape.get();
    const auto [contexts, market_purposes] = build_opening_order_market(events, plan, day, context_options,
        purpose.requests, depletion_scale, tape);
    const auto windows = opening_window_states(events, plan, day, context_options.tick, lambda_rv, tape);
    if (orders.size() != contexts.size()) throw std::logic_error("opening context axis size differs from scored orders");
    ProxyColumns result{};
    for (std::size_t i = 0; i < orders.size(); ++i) {
        if (orders[i].id != contexts[i].order_id) throw std::logic_error("opening context identity differs from scored order");
        const auto side = orders[i].side == Side::buy ? 0 : 1;
        const auto& mechanism = mechanisms[i];
        auto ranked = mechanism.family;
        std::sort(ranked.begin(), ranked.end(), std::greater<>());
        const auto strength = ranked[0];
        double breadth = 0.0;
        for (auto value : mechanism.family) breadth += value;
        result.consensus[side][0] += strength;
        result.consensus[side][1] += breadth / 4.0;
        result.consensus[side][2] += ranked[1];
        result.consensus[side][3] += ranked[2];
        if (mechanism.observed.none()) continue;
        for (std::size_t j = 0; j < contexts[i].values.size(); ++j) {
            if (contexts[i].observed[j]) result.contexts[side][j] += strength * contexts[i].values[j];
        }
    }
    constexpr auto missing = std::numeric_limits<double>::quiet_NaN();
    const auto count = static_cast<double>(orders.size());
    for (std::size_t side = 0; side < result.consensus.size(); ++side) {
        for (auto& value : result.consensus[side]) value = count ? value / count : missing;
        for (auto& value : result.contexts[side]) value = count ? value / count : missing;
        for (std::size_t i = 0; i < result.windows[side].size(); ++i) {
            result.windows[side][i] = windows.observed[i] ? result.consensus[side][0] * windows.values[i] : missing;
        }
    }
    if (depletion_scale > 0.0) {
        result.purposes = reduce_purposes(orders, contexts, mechanisms, market_purposes, purpose.retreat_scores);
    }
    return result;
}
#endif

}  // namespace szse344
