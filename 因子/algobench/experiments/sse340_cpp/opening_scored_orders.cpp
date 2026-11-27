#include "opening_scored_orders.hpp"

#include "../../native/opening_cpp/opening_math.hpp"

#include <algorithm>
#include <chrono>
#include <future>
#include <numeric>
#include <optional>
#include <unordered_map>

namespace sse340 {

namespace {

namespace math = opening_cpp::opening_math;
constexpr std::array cancel_ids{"f02_cfrac_c", "f03_curg_hybrid_c", "f04_fastcancel_1s_c",
    "f04_fastcancel_3s_c", "f05_fleet_c", "f06_touchfleet_c", "f07_pfexit_c"};
constexpr std::array aggressive_ids{"f26_aggburst_c", "f27_childseq_c"};
constexpr std::array reactive_ids{"f41_reactive_c"};
constexpr std::array consensus_ids{"f54_algo_union_strength", "f55_algo_family_breadth",
    "f56_algo_second_strongest_family", "f57_algo_third_strongest_family"};
constexpr std::array context_ids{
    "f58_algo_spread_wide", "f59_algo_queue_crowded", "f60_algo_opponent_thin", "f61_algo_book_align",
    "f62_algo_book_oppose", "f63_algo_passive_neartouch", "f64_algo_stale_quote_250ms", "f65_algo_stale_quote_1000ms",
    "f66_algo_ofi8_align", "f67_algo_ofi8_oppose", "f68_algo_ofi32_align", "f69_algo_ofi32_oppose",
    "f70_algo_tradeflow8_align", "f71_algo_tradeflow8_oppose", "f72_algo_aggressive", "f73_algo_depth_consuming",
    "f74_algo_multilevel_sweep", "f75_algo_instant_fill", "f76_algo_trend8_align", "f77_algo_trend8_oppose",
    "f78_algo_trend32_align", "f79_algo_trend32_oppose", "f80_algo_short_volatility", "f81_algo_recent_jump",
    "f82_algo_same_book_frontloaded", "f83_algo_opponent_book_frontloaded", "f84_algo_same_best_thickness",
    "f85_algo_opponent_best_thickness"};
constexpr std::array window_ids{
    "f87_algo_return_excess_kurtosis", "f88_algo_realized_semivariance_balance", "f89_algo_contiguous_path_efficiency",
    "f90_algo_max_drawdown_strength", "f135_algo_max_runup_strength", "f91_algo_trade_price_concentration",
    "f92_algo_trade_direction_price_change_alignment", "f93_algo_spread_normalized_realized_volatility",
    "f94_algo_detected_jump_path_share", "f95_algo_trade_count_impact_illiquidity", "f96_algo_time_weighted_spread_wide"};
constexpr std::array purpose_ids{
    "f98_maker_wide_spread", "f99_maker_refresh", "f100_maker_depletion_refill", "f101_maker_against_book",
    "f103_maker_balanced_sides", "f104_stale_quote_refresh", "f105_queue_competition",
    "f106_taker_aggressive", "f107_taker_depth_consuming", "f108_taker_multilevel_sweep",
    "f109_taker_child_execution", "f110_taker_buy_pressure", "f111_taker_sell_pressure",
    "f112_trend_execution_buy", "f113_trend_execution_sell", "f114_counterflow_buy_liquidity",
    "f115_counterflow_sell_liquidity", "f118_withdraw_spread_widening", "f119_withdraw_volatility_jump",
    "f120_withdraw_imbalance_flip", "f121_cancel_impact_signed_250ms", "f122_cancel_impact_abs_250ms",
    "f123_algo_refill_100ms", "f124_algo_refill_500ms", "f125_algo_refill_1000ms",
    "f126_algo_shock_withdrawal", "f127_algo_herding_follow", "f128_algo_herding_contrarian",
    "f131_maker_minus_taker", "f132_refill_minus_withdrawal", "f133_directional_taker_net"};

template <std::size_t N>
using Directions = std::array<std::array<double, N>, 2>;

constexpr std::size_t base_slot(std::string_view id) {
    const auto position = std::find(opening_base_ids.begin(), opening_base_ids.end(), id);
    if (position == opening_base_ids.end()) throw std::logic_error("scorer does not belong to the frozen base scope");
    return position - opening_base_ids.begin();
}

constexpr auto mechanism_slots = [] {
    std::array<std::size_t, opening_mechanism_members.size()> result{};
    for (std::size_t i = 0; i < result.size(); ++i) result[i] = base_slot(opening_mechanism_members[i]);
    return result;
}();

std::size_t side_slot(Side side) { return side == Side::buy ? 0 : 1; }

struct ScoreBank {
    explicit ScoreBank(const OpeningCandidateStock& stock) {
        const auto count = std::count_if(stock.orders.begin(), stock.orders.end(), [](const auto& order) {
            return order.life->count_eligible;
        });
        rows.reserve(count);
        index.reserve(count);
        for (const auto& order : stock.orders) {
            if (!order.life->count_eligible) continue;
            index.emplace(order.life->order_id, rows.size());
            rows.push_back(OpeningScoredOrder{order.life->order_id, order.side, {}, {}});
        }
    }

    template <std::size_t N>
    OpeningOrderScoreSink sink(const std::array<const char*, N>& ids) {
        std::array<std::size_t, N> slots{};
        for (std::size_t i = 0; i < N; ++i) {
            slots[i] = base_slot(ids[i]);
            if (registered.test(slots[i])) throw std::logic_error("duplicate opening scorer");
            registered.set(slots[i]);
        }
        return [this, slots](Integer id, std::size_t factor, double value, bool observed) {
            auto& row = rows.at(index.at(id));
            const auto slot = slots.at(factor);
            row.observed.set(slot, observed && std::isfinite(value));
            if (row.observed.test(slot)) row.values[slot] = value;
        };
    }

    std::vector<OpeningScoredOrder> rows;
    std::unordered_map<Integer, std::size_t> index;
    std::bitset<opening_base_ids.size()> registered;
};

struct RetreatProfile {
    std::vector<PurposeMarketInput> actions;
    std::vector<double> scores;
};

RetreatProfile retreat_profile(const OpeningCandidateStock& stock, const ScoreBank& bank,
    std::span<const MechanismRow> mechanisms, std::span<const OpeningPairWinner> winners,
    const OpeningResponseOptions& response) {
    RetreatProfile result;
    result.scores.resize(stock.orders.size());
    result.actions.reserve(stock.orders.size());
    for (const auto& row : stock.orders) {
        const auto& life = *row.life;
        result.actions.push_back({life.order_id, life.first_cancel == absent
            ? life.submit_ts : stock.events[life.first_cancel].event.ts});
    }
    std::vector<Integer> best_time(stock.orders.size(), std::numeric_limits<Integer>::max());
    for (const auto& winner : winners) {
        const auto& edge = winner.candidate;
        const auto& cancel = stock.retreats[edge.retreat];
        const auto& next = *stock.orders[edge.replacement].life;
        const auto time = next.submit_seq < cancel.sequence ? next.submit_ts : cancel.timestamp;
        const auto reduction = static_cast<double>(std::max<Integer>(cancel.remaining - next.quantity, 0))
            / static_cast<double>(cancel.remaining);
        const auto value = std::max(1.0 - std::exp(std::min(edge.directed, 0.0) / response.price_scale),
            1.0 - std::exp(-reduction / response.quantity_reduction_scale));
        auto& best = result.scores[cancel.owner];
        auto& prior = best_time[cancel.owner];
        if (value > best || (value == best && time < prior)) {
            best = value;
            prior = time;
        }
    }
    for (std::size_t i = 0; i < result.actions.size(); ++i) {
        const auto row = bank.index.find(result.actions[i].order_id);
        if (row != bank.index.end() && result.scores[i] > mechanisms[row->second].family[0])
            result.actions[i].action_time = best_time[i];
    }
    return result;
}

Directions<purpose_ids.size()> reduce_purposes(const OpeningOrderMarket& market, const ScoreBank& bank,
    std::span<const MechanismRow> mechanisms, std::span<const double> retreat) {
    Directions<purpose_ids.size()> result{};
    std::array<std::array<std::vector<double>, purpose_ids.size()>, 2> columns;
    std::array<std::array<std::vector<double>, 4>, 2> joint;
    std::array<std::vector<double>, 2> pressures;
    std::size_t joint_recovery = 0;
    for (std::size_t i = 0; i < market.contexts.size(); ++i) {
        const auto& context = market.contexts[i];
        const auto found = bank.index.find(context.order_id);
        if (found == bank.index.end()) continue;
        const auto& row = bank.rows[found->second];
        const auto& m = mechanisms[found->second];
        const auto& x = market.purposes[i];
        const auto& k = context.values;
        const auto side = side_slot(row.side);
        const auto sign = static_cast<int>(row.side);
        const auto f = [&](std::string_view id) { return row.values[base_slot(id)]; };
        const auto strength = m.strength();
        const auto cancel = m.family[0], refresh = std::max(f("f13_refresh_c"), f("f40_iceberg_c"));
        const auto passive = k[5], aggressive = k[14];
        const auto child = std::max(f("f27_childseq_c"), f("f36_escalate_c"));
        const auto withdrawal = std::max(cancel, retreat[i]);
        const auto lr = std::max(cancel, m.family[3]) * withdrawal;
        const auto pressure = strength * aggressive * k[8], trend = child * k[20];
        const auto counterflow = strength * passive * k[9], cancel_amount = strength * cancel;
        const std::array<double, purpose_ids.size()> values{
            strength * passive * k[0], refresh * passive, refresh * passive * x.refill,
            strength * passive * std::max(-k[3], 0.0), 0.0,
            std::max({f("f13_refresh_c"), f("f33_bbofollow_c"), f("f42_bq_own_c"), f("f42_bq_opp_c")}) * k[6],
            std::max(f("f16_queueimp_same_c"), f("f34_queueopt_c")) * k[1],
            strength * aggressive, strength * k[15], strength * k[16], child * aggressive,
            side == 0 ? pressure : 0.0, side == 1 ? pressure : 0.0,
            side == 0 ? trend : 0.0, side == 1 ? trend : 0.0,
            side == 0 ? counterflow : 0.0, side == 1 ? counterflow : 0.0,
            lr * x.withdrawal_strength[0], lr * x.withdrawal_strength[1], lr * x.withdrawal_strength[2],
            (cancel_amount * sign) * x.cancel_impact, cancel_amount * std::abs(x.cancel_impact),
            strength * passive * x.submission_liquidity[0], strength * passive * x.submission_liquidity[1],
            strength * passive * x.submission_liquidity[2], strength * withdrawal * x.action_liquidity,
            x.directional_sign == sign ? strength * x.directional_strength : 0.0,
            x.directional_sign == -sign ? strength * x.directional_strength : 0.0, 0.0, 0.0, 0.0};
        for (std::size_t j = 0; j < values.size(); ++j) columns[side][j].push_back(values[j]);
        for (std::size_t j = 0; j < pressures.size(); ++j) pressures[j].push_back(values[11 + j]);
        if (m.observed.any() && context.observed[5] && context.observed[14]) {
            joint[side][0].push_back(strength * passive);
            joint[side][1].push_back(strength * aggressive);
        }
        const bool refresh_known = row.observed[base_slot("f13_refresh_c")] || row.observed[base_slot("f40_iceberg_c")];
        if (x.recovery_observed && refresh_known && context.observed[5] && m.observed.any() && x.shock_feed_known) {
            ++joint_recovery;
            joint[side][2].push_back(values[2]);
            joint[side][3].push_back(values[25]);
        }
    }
    const auto sum = [](std::span<const double> rows) { return 0.0 + math::numpy_pairwise_sum(rows); };
    const auto total = static_cast<double>(bank.rows.size());
    const auto balance = std::min(sum(columns[0][0]), sum(columns[1][0])) / total;
    const std::array pressure{sum(pressures[0]), sum(pressures[1])};
    const auto pressure_sum = pressure[0] + pressure[1];
    const auto contrast = [](double a, double b) { return a + b > 0.0 ? (a - b) / (a + b) : 0.0; };
    for (std::size_t side = 0; side < result.size(); ++side) {
        for (std::size_t j = 0; j < result[side].size(); ++j) result[side][j] = sum(columns[side][j]) / total;
        result[side][4] = balance;
        result[side][28] = contrast(sum(joint[side][0]), sum(joint[side][1]));
        result[side][29] = joint_recovery / total >= 0.8
            ? contrast(sum(joint[side][2]), sum(joint[side][3])) : opening_missing;
        result[side][30] = pressure_sum > 0.0 ? pressure[side] / pressure_sum : 0.0;
    }
    return result;
}

}  // namespace

double MechanismRow::strength() const { return *std::max_element(family.begin(), family.end()); }

std::vector<MechanismRow> opening_mechanisms(std::span<const OpeningScoredOrder> orders) {
    std::vector<MechanismRow> result;
    result.reserve(orders.size());
    for (const auto& order : orders) {
        MechanismRow row;
        std::size_t member = 0;
        for (std::size_t family = 0; family < row.family.size(); ++family) {
            for (; member < opening_mechanism_end[family]; ++member) {
                const auto slot = mechanism_slots[member];
                if (!order.observed[slot]) continue;
                row.observed.set(family);
                row.family[family] = std::max(row.family[family], order.values[slot]);
            }
        }
        result.push_back(row);
    }
    return result;
}

static OpeningScoredStock score_opening_orders(const OpeningReplay& replay, const Window& window,
    const OpeningScoreParameters& p, const OpeningScoreResources& resources, const OpeningGraphAdmission* admission,
    std::uint64_t* matching_overlap_ns = nullptr, OpeningBboDiagnostics* bbo_diagnostics = nullptr,
    bool capture_evidence = true, OpeningMatchingProfile* matching_profile = nullptr) {
    if (matching_profile) *matching_profile = {};
    if (matching_overlap_ns) *matching_overlap_ns = 0;
    OpeningScoredStock result;
    result.values.fill(opening_missing);
    if (replay.excluded || replay.lifecycle.empty()) return result;
    const auto shared = prepare_opening_prestate(replay, window);
    const auto stock = prepare_opening_candidate_stock(replay, window, shared.get());
    ScoreBank bank(stock);
    if (bank.rows.empty()) return result;
    auto& counts = result.matching;
    counts.retreats = stock.retreats.size();
    opening_cancel_lifecycle_factors(replay, window, p.cancellation, bank.sink(cancel_ids), shared.get());
    const auto aggressive = opening_aggressive_factors(replay, window, p.aggressive, bank.sink(aggressive_ids), shared.get());
    counts.aggressive_orders = aggressive.aggressive_orders;
    counts.aggressive_clusters = aggressive.clusters;
    counts.censored_nodes = aggressive.censored_nodes;
    counts.positive_count_numerator = aggressive.positive_count_numerator;
    counts.censored_positive_count_numerator = aggressive.censored_positive_count_numerator;

    // 小股单工位共享一遍候选与时间权重。重股沿用原有分片和工位租约。
    const bool fuse_impacts = !resources.idle_slots && stock.orders.size() < 4096 && !stock.retreats.empty();
    auto prepared = fuse_impacts ? prepare_opening_response_index(replay, window, shared.get()) : nullptr;
    const auto repost_sink = bank.sink(opening_repost_ids);
    const auto impact_sink = bank.sink(opening_impact_response_ids);
    using Clock = std::chrono::steady_clock;
    const auto repost_started = matching_profile ? Clock::now() : Clock::time_point{};
    const auto pair_winners = fuse_impacts
        ? score_opening_reposts_and_impacts(stock, p.repost, *prepared, p.response, repost_sink, impact_sink)
        : score_opening_reposts_and_pairs(stock, p.repost, repost_sink, resources.idle_slots, resources.graph_budget_bytes);
    if (matching_profile) matching_profile->repost_ns =
        std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - repost_started).count();
    const auto& pair = p.repost.pair;
    const auto& winners = pair_winners.chain;
    counts.pair_candidates = pair_winners.counts;
    counts.pair_winners = winners.size();
    {
        const auto responses = prepared ? std::move(prepared) : prepare_opening_response_index(replay, window, shared.get());
        const auto links = complete_opening_chain_links(stock, winners, *responses, p.response);
        const auto chains = opening_chain_factors(stock, links, pair, p.chain, bank.sink(opening_chain_ids), bank.sink(reactive_ids));
        counts.chain_edges = chains.edges;
        counts.chain_components = chains.components;
        counts.chain_paths = chains.valid_paths;
        if (!fuse_impacts) {
            opening_impact_responses(stock, pair, *responses, p.response, impact_sink, {},
                resources.idle_slots, resources.graph_budget_bytes);
        }
    }

    const auto measure = [&](StreamMetric index, const auto& work) {
        if (!resources.timings) return work();
        const auto start = Clock::now();
        auto value = work();
        (*resources.timings)[index] = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start).count();
        return value;
    };
    const auto episodes = measure(f40_episodes_ns, [&] {
        return opening_f40_episodes(stock, p.f40_episode_seconds, p.f40_episode_events, p.f40.public_price);
    });
    const auto moves = measure(f42_moves_ns, [&] { return opening_bbo_moves(replay, window, shared.get()); });
    const auto bbo_sink = bank.sink(opening_bbo_ids);
    F40Matching f40;
    OpeningBboMatches bbo;
    bool f40_done = episodes.empty(), bbo_done = false;
    if (f40_done) {
        validate_opening_f40_candidate_options(p.f40);
        if (resources.timings) (*resources.timings)[f40_workers] = 1;
    }
    const auto maximum = admission ? admission->maximum_bytes : resources.graph_budget_bytes;
    const bool may_overlap = resources.idle_slots && stock.orders.size() >= 4096 && !moves.empty();
    const auto f40_plan = !f40_done && (admission || may_overlap)
        ? opening_f40_graph_plan(stock, episodes, p.f40, maximum) : F40GraphPlan{maximum};
    const auto f40_bytes = f40_done ? 0 : f40_plan.bytes;
    const auto admit = [&](Integer bytes, const OpeningGraphAdmission::Work& work) {
        if (admission) admission->run(bytes, work);
        else work(maximum, [](Integer) { return true; });
    };
    const bool overlap_candidate = may_overlap && f40_bytes >= (96LL << 20);
    const auto bbo_plan = admission || overlap_candidate
        ? opening_bbo_graph_plan(stock, moves, p.bbo, maximum) : OpeningBboGraphPlan{maximum};
    const auto bbo_bytes = bbo_plan.bytes;
    if (matching_profile) {
        matching_profile->f40_initial_bytes = f40_bytes;
        matching_profile->f42_initial_bytes = bbo_bytes;
        matching_profile->f42_plan_source = bbo_plan.source;
    }
    const bool track_overlap = matching_overlap_ns || matching_profile;
    // F40 构图后才交换租约。共享额度紧张时，F42 在同一独立上限内逐路完成。
    if (overlap_candidate) {
        admit(f40_bytes, [&](Integer bytes, const OpeningGraphResize& resize) {
            const auto f40_capacity = admission ? bytes : f40_bytes;
            OpeningGraphBudget f40_budget(f40_capacity), bbo_budget(bbo_bytes);
            std::optional<OpeningBboMemoryGate> bbo_gate;
            Integer handoff_bytes = 0;
            Clock::time_point f40_finished, bbo_started, bbo_finished;
            OpeningWorkerSlots bbo_slots(0);
            int overlap_workers = 0;
            std::future<void> bbo_job;
            auto current_bytes = bytes;
            const OpeningGraphResize resize_f40 = [&](Integer requested) {
                if (requested == current_bytes) return true;
                if (!resize(requested)) return false;
                current_bytes = requested;
                return true;
            };
            const auto trim_f40 = [&](Integer live) {
                if (!bbo_job.valid()) return resize_f40(live);
                return !bbo_gate && resize_f40(live + bbo_bytes);
            };
            const auto launch_bbo = [&](Integer f40_live, bool other_side_finished) {
                if (bbo_job.valid()) return true;
                if (f40_live >= maximum) return false;
                const bool guarded = bbo_bytes > maximum - f40_live;
                if (guarded && !other_side_finished) return false;
                if (!resources.idle_slots->try_acquire()) {
                    resize_f40(f40_live);
                    return false;
                }
                const auto release = [](auto* slots) { slots->release(); };
                std::unique_ptr<OpeningWorkerSlots, decltype(release)> permit(resources.idle_slots, release);
                // 重叠期最多使用六个 F42 工位，F40 完成后再转交工位。
                auto helpers = std::make_unique<OpeningWorkerLease>(resources.idle_slots, 5);
                if (!resize_f40(guarded ? maximum : f40_live + bbo_bytes)) {
                    if (matching_profile) ++matching_profile->f42_resize_denials;
                    resize_f40(f40_live);
                    return false;
                }
                if (guarded) bbo_gate.emplace(maximum, f40_live);
                handoff_bytes = f40_live;
                overlap_workers = helpers->count();
                bbo_slots.release(overlap_workers - 1);
                bbo_job = std::async(std::launch::async, [&, permit = std::move(permit), helpers = std::move(helpers)]() mutable {
                    const auto worker = std::move(permit);
                    const auto borrowed = std::move(helpers);
                    if (track_overlap) bbo_started = Clock::now();
                    bbo = measure(f42_match_ns, [&] {
                        return opening_bbo_matches_shared(stock, moves, p.bbo, bbo_budget,
                            &bbo_slots, bbo_sink, resources.timings, bbo_diagnostics,
                            bbo_gate ? &*bbo_gate : nullptr, bbo_plan.stream_lanes);
                    });
                    if (track_overlap) bbo_finished = Clock::now();
                });
                return true;
            };
            try {
                f40 = measure(f40_match_ns, [&] {
                    // 两图的完整预留可同时兑现时，F42 无须等待大分量交接。
                    if (bbo_bytes >= (64LL << 20) && bbo_bytes <= maximum - f40_capacity)
                        launch_bbo(f40_capacity, false);
                    return match_f40_opening_planned(stock, episodes, p.f40, f40_budget, resources.idle_slots,
                        resources.timings, f40_plan, trim_f40,
                        launch_bbo, resources.reserved_f40_worker, [&](Integer live) { return launch_bbo(live, true); });
                });
            } catch (...) {
                if (bbo_gate) bbo_gate->finish_f40();
                throw;
            }
            f40_done = true;
            if (track_overlap) f40_finished = Clock::now();
            if (bbo_job.valid()) {
                if (bbo_gate) bbo_gate->finish_f40();
                resize_f40(bbo_bytes);
                // F40 等待汇合时，把自己的保留工位和当前可借工位交给 F42。
                const int parked = bbo_job.wait_for(std::chrono::seconds(0)) == std::future_status::ready
                    ? 0 : 1 + resources.reserved_f40_worker;
                OpeningWorkerLease tail_workers(resources.idle_slots, parked ? 16 - overlap_workers - parked : 0);
                if (parked) bbo_slots.release(parked + tail_workers.count() - 1);
                bbo_job.get();
                bbo_done = true;
                if (bbo_diagnostics) bbo_diagnostics->f40_handoff_bytes = handoff_bytes;
            }
            if (track_overlap && bbo_done) {
                const auto ns = [](auto first, auto last) -> std::uint64_t {
                    return first < last ? std::chrono::duration_cast<std::chrono::nanoseconds>(last - first).count() : 0;
                };
                const auto overlap = ns(bbo_started, std::min(f40_finished, bbo_finished));
                if (matching_overlap_ns) *matching_overlap_ns = overlap;
                if (matching_profile) {
                    matching_profile->overlap_ns = overlap;
                    matching_profile->f42_exposed_ns = ns(f40_finished, bbo_finished);
                }
            }
        });
    }
    if (!f40_done) {
        admit(f40_bytes, [&](Integer bytes, const OpeningGraphResize& resize) {
            f40 = measure(f40_match_ns, [&] {
                if (admission) {
                    OpeningGraphBudget budget(bytes);
                    return match_f40_opening_planned(stock, episodes, p.f40, budget, resources.idle_slots,
                        resources.timings, f40_plan, resize, {}, resources.reserved_f40_worker);
                }
                if (resources.reserved_f40_worker) {
                    OpeningGraphBudget budget(bytes);
                    return match_f40_opening_shared(stock, episodes, p.f40, budget, resources.idle_slots,
                        resources.timings, {}, true);
                }
                return match_f40_opening(stock, episodes, p.f40, bytes, resources.idle_slots, false, resources.timings);
            });
        });
    }
    {
        const auto iceberg = measure(f40_reduce_ns, [&] {
            return score_f40_opening(stock, episodes, f40, p.f40_length, p.f40_horizon_ns, bank.sink(opening_f40_ids));
        });
        counts.f40_episodes = episodes.size();
        counts.f40_eligible = f40.scans[0].eligible + f40.scans[1].eligible;
        counts.f40_positive = f40.scans[0].positive + f40.scans[1].positive;
        counts.f40_paths = iceberg.valid_paths;
        counts.f40_matches = f40.selected.size();
        counts.f40_max_component_edges = f40.maximum_component_edges;
        if (capture_evidence) {
            result.f40_edges.reserve(f40.selected.size());
            for (const auto& match : f40.selected) {
                const auto& episode = episodes[match.episode];
                const auto& replacement = *stock.orders[match.replacement].life;
                result.f40_edges.push_back({static_cast<Integer>(match.episode), replacement.order_id, match.weight,
                    episode.end_sequence, replacement.submit_seq, stock.orders[episode.order_slot].life->order_id});
            }
        }
    }
    if (!bbo_done) {
        const auto started = matching_profile ? Clock::now() : Clock::time_point{};
        admit(bbo_bytes, [&](Integer budget, const OpeningGraphResize&) {
            bbo = measure(f42_match_ns, [&] {
                if (bbo_plan.stream_lanes) {
                    OpeningGraphBudget lane_budget(budget);
                    return opening_bbo_matches_shared(stock, moves, p.bbo, lane_budget, resources.idle_slots,
                        bbo_sink, resources.timings, bbo_diagnostics, nullptr, true);
                }
                return opening_bbo_matches(stock, moves, p.bbo, budget, resources.idle_slots, bbo_sink, {},
                    resources.timings, bbo_diagnostics);
            });
        });
        if (matching_profile) matching_profile->f42_exposed_ns =
            std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - started).count();
    }
    if (resources.timings) (*resources.timings)[f42_workers] = bbo.maximum_scan_workers;
    counts.bbo_moves = moves.size();
    for (std::size_t i = 0; i < bbo.selected.size(); ++i) {
        counts.bbo_edges[i] = bbo.retained_edges[i][0] + bbo.retained_edges[i][1];
        counts.bbo_matches[i] = bbo.selected[i].size();
    }
    TemplateEvidenceSink template_evidence;
    if (capture_evidence) template_evidence = [&](Integer id, std::size_t slot, const TemplateEvidence& evidence) {
        result.template_winners.push_back({id, slot, bank.index.at(id), evidence});
    };
    const auto templates = opening_response_templates_from_pairs(replay, stock, pair_winners.templates, p.templates,
        bank.sink(opening_template_ids), template_evidence, shared.get());
    counts.template_assignments = templates.event_assignments;
    counts.template_actions = templates.actions;
    if (!bank.registered.all()) throw std::logic_error("incomplete frozen opening base score inventory");

    result.mechanisms = opening_mechanisms(bank.rows);
    const auto retreat = retreat_profile(stock, bank, result.mechanisms, pair_winners.retreat, p.response);
    const auto market = build_opening_order_market(replay, window, p.context, retreat.actions, p.depletion_scale, shared.get());
    const auto windows = opening_window_states(replay, window, p.context.tick, p.lambda_rv);
    const auto purposes = reduce_purposes(market, bank, result.mechanisms, retreat.scores);
    Directions<opening_base_ids.size()> base{};
    Directions<consensus_ids.size()> consensus{};
    Directions<context_ids.size()> contexts{};
    if (capture_evidence) result.f63_evidence.reserve(bank.rows.size());
    for (std::size_t position = 0; position < market.contexts.size(); ++position) {
        const auto& context = market.contexts[position];
        const auto found = bank.index.find(context.order_id);
        if (found == bank.index.end()) continue;
        const auto i = found->second;
        const auto& row = bank.rows[i];
        const auto& mechanism = result.mechanisms[i];
        const auto side = side_slot(row.side);
        auto ranked = mechanism.family;
        std::sort(ranked.begin(), ranked.end(), std::greater<>{});
        consensus[side][0] += ranked[0];
        consensus[side][1] += math::numpy_pairwise_sum(mechanism.family) / 4.0;
        consensus[side][2] += ranked[1];
        consensus[side][3] += ranked[2];
        for (std::size_t j = 0; j < row.values.size(); ++j) base[side][j] += row.values[j];
        if (mechanism.observed.any())
            for (std::size_t j = 0; j < context.values.size(); ++j)
                if (context.observed[j]) contexts[side][j] += ranked[0] * context.values[j];

        if (!capture_evidence) continue;
        const auto& order = stock.orders[position];
        const auto& book = order.prestate->before.sides;
        const auto own = book[side].levels[0].price, opposite = book[1 - side].levels[0].price;
        const auto price = order.life->price;
        const auto gap = static_cast<int>(row.side) * static_cast<double>(opposite - price);
        const bool near = own > 0 && price > 0 && std::abs(static_cast<double>(price - own)) <= p.context.tick;
        const bool known = opposite > 0 && price > 0;
        const bool covered = !order.order->has_add() || (known && own > 0);
        std::array marketability{-std::max(gap, 0.0) / p.context.tick,
            -std::max(gap, 0.0) / (p.context.tick * p.context.marketability_scale)};
        math::phase_exp(marketability);
        for (auto& value : marketability) value = known
            ? std::max(value, std::numeric_limits<double>::denorm_min()) : opening_missing;
        const bool passive = known && near && order.order->has_add();
        result.f63_evidence.push_back({row.id, row.side,
            passive ? 1.0 - marketability[0] : 0.0, passive ? 1.0 - marketability[1] : 0.0,
            marketability[0], marketability[1], covered, near, opposite > 0 ? gap / p.context.tick : opening_missing});
    }
    const auto denominator = static_cast<double>(bank.rows.size());
    std::unordered_map<std::string_view, std::array<double, 2>> values;
    const auto add = [&](const auto& ids, const auto& source, double scale) {
        for (std::size_t i = 0; i < ids.size(); ++i)
            values.emplace(ids[i], std::array{source[0][i] / scale, source[1][i] / scale});
    };
    add(opening_base_ids, base, denominator);
    add(consensus_ids, consensus, denominator);
    add(context_ids, contexts, denominator);
    add(purpose_ids, purposes, 1.0);
    for (std::size_t i = 0; i < window_ids.size(); ++i) {
        const auto state = windows.observed[i] ? windows.values[i] : opening_missing;
        values.emplace(window_ids[i], std::array{(consensus[0][0] / denominator) * state,
            (consensus[1][0] / denominator) * state});
    }
    for (std::size_t i = 0; i < opening_old_columns.size(); ++i) {
        const auto column = opening_old_columns[i];
        result.values[i] = values.at(column.substr(0, column.find("__")))[column.find("__side_buy") != column.npos ? 0 : 1];
    }
    if (capture_evidence) result.orders = std::move(bank.rows);
    return result;
}

OpeningScoredStock opening_scored_orders(const OpeningReplay& replay, const Window& window,
    const OpeningScoreParameters& p, const OpeningScoreResources& resources) {
    return score_opening_orders(replay, window, p, resources, nullptr);
}

OpeningScoredStock opening_scored_orders_admitted(const OpeningReplay& replay, const Window& window,
    const OpeningScoreParameters& p, const OpeningScoreResources& resources, const OpeningGraphAdmission& admission) {
    return score_opening_orders(replay, window, p, resources, &admission);
}

OpeningScoredStock opening_scored_orders_admitted(const OpeningReplay& replay, const Window& window,
    const OpeningScoreParameters& p, const OpeningScoreResources& resources, const OpeningGraphAdmission& admission,
    std::uint64_t& matching_overlap_ns, OpeningBboDiagnostics* bbo_diagnostics) {
    return score_opening_orders(replay, window, p, resources, &admission, &matching_overlap_ns, bbo_diagnostics);
}

std::array<double, opening_old_columns.size()> opening_factor_values(const OpeningReplay& replay, const Window& window,
    const OpeningScoreParameters& p, const OpeningScoreResources& resources, const OpeningGraphAdmission* admission) {
    return score_opening_orders(replay, window, p, resources, admission, nullptr, nullptr, false).values;
}

std::array<double, opening_old_columns.size()> opening_factor_values(const OpeningReplay& replay, const Window& window,
    const OpeningScoreParameters& p, const OpeningScoreResources& resources, const OpeningGraphAdmission* admission,
    OpeningMatchingProfile* profile) {
    return score_opening_orders(replay, window, p, resources, admission, nullptr,
        profile ? &profile->bbo : nullptr, false, profile).values;
}

}  // namespace sse340
