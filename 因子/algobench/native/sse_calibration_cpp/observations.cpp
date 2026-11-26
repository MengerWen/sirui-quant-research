#include "calibration.hpp"

#include <memory_resource>

// The support collector uses the existing BBO window and score without constructing an assignment.
#include "../../experiments/sse340_cpp/opening_candidates.cpp"
#include "../opening_cpp/opening_f40_scan.hpp"

namespace sse340 {
namespace {

std::array<std::array<std::vector<double>, 2>, 2> bbo_support(const OpeningCandidateStock& stock,
        std::span<const OpeningBboMove> moves, const OpeningBboOptions& options,
        const OpeningScoreResources& resources) {
    std::array<BboQuoteAxis, 2> axes;
    for (std::size_t i = 0; i < moves.size(); ++i) {
        const auto& move = moves[i];
        auto& axis = axes[move.bid_changed ? 0 : 1];
        axis.moves.push_back(i);
        axis.times.push_back(move.timestamp);
        axis.sequences.push_back(move.sequence);
        axis.strengths.push_back(-std::abs(static_cast<double>(move.delta)) / (move.ask - move.bid));
    }
    std::vector<Integer> cancelled, submitted;
    for (const auto& order : stock.orders) submitted.push_back(order.life->submit_ts);
    for (const auto& retreat : stock.retreats) cancelled.push_back(retreat.timestamp);
    std::array<std::vector<sweep::QuoteWindow>, 2> cancels, submits;
    for (std::size_t side = 0; side < axes.size(); ++side) {
        auto& axis = axes[side];
        axis.ordered_sequence = std::is_sorted(axis.sequences.begin(), axis.sequences.end());
        opening_cpp::opening_math::numpy_expm1(axis.strengths);
        for (auto& x : axis.strengths) x = -x;
        cancels[side].resize(cancelled.size());
        submits[side].resize(submitted.size());
        sweep::linear_windows_v1(axis.times, cancelled, opening_pair_window_ns,
            [&](auto i, auto range) { cancels[side][i] = range; });
        sweep::linear_windows_v1(axis.times, submitted, opening_pair_window_ns,
            [&](auto i, auto range) { submits[side][i] = range; });
    }
    using Winners = std::array<std::array<std::vector<double>, 2>, 2>;
    struct Lane {
        OpeningBboWindow window;
        Winners winners;
        std::array<std::vector<sweep::IncumbentTile>, 2> incumbents;

        Lane(const BboQuoteAxis& axis, std::span<const OpeningBboMove> moves, const OpeningPairOptions& pair)
            : window(axis, moves, pair, 1) {
            for (auto& variant : winners)
                for (auto& values : variant) values.resize(axis.moves.size());
            for (auto& tiles : incumbents) tiles.resize((axis.moves.size() + sweep::tile_width - 1) / sweep::tile_width);
        }
    };
    struct Local {
        std::array<Lane, 2> lanes;
        BboAmplitudeCache amplitudes;

        Local(const std::array<BboQuoteAxis, 2>& axes, std::span<const OpeningBboMove> moves,
              const OpeningPairOptions& pair) : lanes{Lane(axes[0], moves, pair), Lane(axes[1], moves, pair)} {}
    };
    validate(options.pair);
    const auto retreat_count = stock.retreats.size();
    constexpr std::size_t grain = 32;
    const auto bytes_per_worker = 96 * moves.size() + (1ULL << 20);
    const auto limit = resources.idle_slots && retreat_count >= 4 * grain
        ? std::clamp<std::uint64_t>(resources.graph_budget_bytes / bytes_per_worker, 1, 16) : 1;
    const auto block_size = limit == 1 ? std::max<std::size_t>(1, retreat_count) : grain;
    const auto count = (retreat_count + block_size - 1) / block_size;
    const auto dispatch = opening_cpp::largest_blocks_first(count, [&](std::size_t block) {
        std::size_t work = 0;
        const auto end = std::min(retreat_count, (block + 1) * block_size);
        for (auto i = block * block_size; i < end; ++i) work += candidate_range(stock, options.pair, i).size();
        return work;
    });
    std::vector<std::optional<Local>> locals(limit);
    const auto workers = std::max<std::size_t>(1, std::min(count, limit));
    auto active_options = options;
    active_options.active_pure = true;
    const auto score = [&](int worker, std::size_t job) {
        auto& local = locals[worker];
        if (!local) local.emplace(axes, moves, options.pair);
        const auto consume = [&](const BboOldOrder& old, const BboAction& action,
                const std::array<sweep::QuoteWindow, 2>& ranges,
                const std::array<double, 2>& passive, const std::array<double, 2>& active) {
            const std::array upper{std::max(passive[0], active[0]), passive[1]};
            for (std::size_t side = 0; side < axes.size(); ++side) {
                const auto range = ranges[side];
                if (range.first == range.last) continue;
                auto& lane = local->lanes[side];
                const auto viewpoint = side ^ side_index(old.buy ? Side::buy : Side::sell);
                auto& normal = lane.winners[0][viewpoint];
                auto& priority = lane.winners[1][viewpoint];
                auto& tiles = lane.incumbents[viewpoint];
                // 用两种口径中较小的逐报价赢家剪枝，保留任一口径仍可能改善的报价。
                lane.window.consume_weighted(range, old, action, upper, 0.0,
                    [&](auto tile) -> const sweep::IncumbentTile* { return &tiles[tile]; },
                    [&](auto quote, auto kind, double weight, double score) {
                        const auto previous = std::min(normal[quote], priority[quote]);
                        const auto score_for = [&](const auto& amplitude) {
                            return amplitude[kind] == upper[kind] ? score : weight * amplitude[kind];
                        };
                        normal[quote] = std::max(normal[quote], score_for(passive));
                        priority[quote] = std::max(priority[quote], score_for(active));
                        const auto lower = std::min(normal[quote], priority[quote]);
                        if (lower > previous)
                            tiles[quote / sweep::tile_width].insert(quote % sweep::tile_width, lower);
                    }, nullptr);
            }
        };
        const auto block = dispatch[job];
        const auto end = std::min(retreat_count, (block + 1) * block_size);
        OpeningCandidateCounts counts;
        for (auto i = block * block_size; i < end; ++i) {
            const auto& retreat = stock.retreats[i];
            if (!stock.orders[retreat.owner].order->has_add()) continue;
            const auto old = bbo_old_order(stock, i);
            const BboAction cancel_action{retreat.timestamp, retreat.sequence, stock.orders[retreat.owner].life->order_id};
            const std::array cancel_ranges{cancels[0][i], cancels[1][i]};
            std::array<double, 2> passive_max{}, active_max{};
            const auto visit = [&](const OpeningCandidate& edge) {
                const auto action = bbo_action(stock, i, edge.replacement);
                const auto ranges = action.time == cancel_action.time ? cancel_ranges
                    : std::array{submits[0][edge.replacement], submits[1][edge.replacement]};
                if (ranges[0].first == ranges[0].last && ranges[1].first == ranges[1].last) return;
                const auto passive = bbo_amplitudes(stock, edge, options, local->amplitudes);
                const auto active = stock.orders[edge.replacement].order->has_add() ? passive
                    : bbo_amplitudes(stock, edge, active_options, local->amplitudes);
                if (action.time != cancel_action.time || action.sequence != cancel_action.sequence) {
                    consume(old, action, ranges, passive, active);
                    return;
                }
                // 同一撤单、同一时钟的报价权重非负。分别保留两种口径的最大振幅，
                // 每个报价做一次原乘法，即可得到与逐候选打分相同的二进制结果。
                for (std::size_t kind = 0; kind < 2; ++kind) {
                    passive_max[kind] = std::max(passive_max[kind], passive[kind]);
                    active_max[kind] = std::max(active_max[kind], active[kind]);
                }
            };
            visit_candidate_window(stock, options.pair, i, candidate_range(stock, options.pair, i), counts, visit);
            consume(old, cancel_action, cancel_ranges, passive_max, active_max);
        }
    };
    {
        OpeningWorkerLease slots(resources.idle_slots, workers - 1);
        opening_cpp::score_opening_blocks(count, slots, workers, score);
    }
    Winners result;
    for (auto& variant : result)
        for (auto& values : variant) values.resize(moves.size());
    for (auto& local : locals) {
        if (!local) continue;
        std::size_t offset = 0;
        for (const auto& lane : local->lanes) {
            for (std::size_t variant = 0; variant < result.size(); ++variant)
                for (std::size_t view = 0; view < result[variant].size(); ++view)
                    for (std::size_t rank = 0; rank < lane.winners[variant][view].size(); ++rank) {
                        auto& target = result[variant][view][offset + rank];
                        target = std::max(target, lane.winners[variant][view][rank]);
                    }
            offset += lane.winners[0][0].size();
        }
        local.reset();
    }
    return result;
}

}  // namespace
}  // namespace sse340

namespace sse_calibration {
namespace {

class DistanceMemory final : public std::pmr::memory_resource {
public:
    explicit DistanceMemory(std::uint64_t limit) : limit_(limit) {}

private:
    void* do_allocate(std::size_t bytes, std::size_t align) override {
        auto used = used_.load(std::memory_order_relaxed);
        do {
            if (bytes > limit_ - used)
                throw std::length_error("SSE kernel distances exceed stock workspace");
        } while (!used_.compare_exchange_weak(used, used + bytes, std::memory_order_relaxed));
        try {
            return std::pmr::new_delete_resource()->allocate(bytes, align);
        } catch (...) {
            used_.fetch_sub(bytes, std::memory_order_relaxed);
            throw;
        }
    }

    void do_deallocate(void* p, std::size_t bytes, std::size_t align) override {
        std::pmr::new_delete_resource()->deallocate(p, bytes, align);
        used_.fetch_sub(bytes, std::memory_order_relaxed);
    }

    bool do_is_equal(const std::pmr::memory_resource& other) const noexcept override { return this == &other; }

    const std::uint64_t limit_;
    std::atomic<std::uint64_t> used_{0};
};

class Distance {
    using Bin = std::pair<double, std::int64_t>;
    using Run = std::pmr::vector<Bin>;
    static constexpr std::size_t batch = 8192;

public:
    explicit Distance(std::pmr::memory_resource* memory) : memory_(memory), pending_(memory) {}

    void add(double value, std::int64_t count = 1) {
        if (!std::isfinite(value)) missing_ += count;
        else if (value == 0) zero_ += count;
        else if (value > 0) {
            positive_ += count;
            if (!pending_.empty() && value == pending_.back().first) pending_.back().second += count;
            else pending_.emplace_back(value, count);
            if (pending_.size() == batch) flush();
        } else throw std::logic_error("negative calibration distance");
    }

    void absorb(Distance& other) {
        positive_ += other.positive_;
        zero_ += other.zero_;
        missing_ += other.missing_;
        other.flush();
        for (auto& run : other.runs_)
            if (!run.empty()) insert(std::move(run));
    }

    Json summary() {
        Json median = nullptr;
        if (positive_ > 0) {
            double left = 0;
            std::int64_t count = 0;
            flush();
            Run ordered(memory_);
            for (auto& run : runs_)
                if (!run.empty()) ordered = combine(std::move(ordered), std::move(run));
            for (const auto& [value, frequency] : ordered) {
                count += frequency;
                if (count > (positive_ - 1) / 2 && left == 0) left = value;
                if (count > positive_ / 2) {
                    median = positive_ % 2 ? value : (left + value) / 2;
                    break;
                }
            }
        }
        return Json::array({median, positive_, zero_, missing_});
    }

private:
    Run combine(Run first, Run second) {
        if (first.empty()) return second;
        if (second.empty()) return first;
        Run merged(memory_);
        merged.reserve(std::max(first.size(), second.size()));
        auto a = first.begin(), b = second.begin();
        while (a != first.end() && b != second.end()) {
            if (a->first < b->first) merged.push_back(*a++);
            else if (b->first < a->first) merged.push_back(*b++);
            else {
                merged.emplace_back(a->first, a->second + b->second);
                ++a;
                ++b;
            }
        }
        merged.insert(merged.end(), a, first.end());
        merged.insert(merged.end(), b, second.end());
        return merged;
    }

    void insert(Run run) {
        // 优先合并大小接近的有序段，频次使用整数相加。
        auto level = std::bit_width(run.size()) - 1;
        while (level < runs_.size() && !runs_[level].empty()) {
            run = combine(std::move(runs_[level]), std::move(run));
            level = std::max(level + 1, std::bit_width(run.size()) - 1);
        }
        while (runs_.size() <= level) runs_.emplace_back(memory_);
        runs_[level] = std::move(run);
    }

    void flush() {
        if (pending_.empty()) return;
        std::sort(pending_.begin(), pending_.end());
        Run run(memory_);
        for (const auto& bin : pending_) {
            if (run.empty() || run.back().first != bin.first) run.push_back(bin);
            else run.back().second += bin.second;
        }
        pending_.clear();
        insert(std::move(run));
    }

    std::pmr::memory_resource* memory_;
    Run pending_;
    std::vector<Run> runs_;
    std::int64_t positive_ = 0, zero_ = 0, missing_ = 0;
};
sse340::OpeningPairOptions pair_options(const Scales& scale) {
    return {scale.wall, scale.events, scale.quantity, scale.price, scale.marketability};
}

auto structural_pair_winners(const sse340::OpeningCandidateStock& stock,
        const sse340::OpeningPairOptions& pair, const sse340::OpeningScoreResources& resources) {
    using namespace sse340;
    validate(pair);
    // F16 and F31 use unit exponents and the same two decay terms.
    // Keep each original exp, multiplication and square root, including underflow.
    auto priority = std::vector<OpeningPairWinner>(stock.retreats.size());
    auto chain = std::vector<OpeningPairWinner>(stock.retreats.size());
    for (auto* winners : {&priority, &chain})
        for (auto& winner : *winners) winner.score = -1.0;
    const auto count = stock.retreats.size();
    const auto grain = resources.idle_slots && count >= 128 ? 16 : std::max<std::size_t>(count, 1);
    const auto blocks = (count + grain - 1) / grain;
    const auto dispatch = opening_cpp::largest_blocks_first(blocks, [&](std::size_t block) {
        std::size_t work = 0;
        for (auto i = block * grain; i < std::min(count, (block + 1) * grain); ++i)
            work += candidate_range(stock, pair, i).size();
        return work;
    });
    const auto limit = static_cast<int>(std::clamp<std::size_t>(blocks, 1, 16));
    OpeningWorkerLease slots(resources.idle_slots, limit - 1);
    const auto quantity_gate = std::log1p(pair.quantity_gate);
    opening_cpp::score_opening_blocks(blocks, slots, limit, [&](int, std::size_t job) {
        constexpr std::size_t batch = 32;
        std::array<OpeningCandidate, batch> candidates;
        std::array<double, 5 * batch> terms;
        std::size_t size = 0;
        const auto flush = [&] {
            phase_exp(std::span(terms).first(5 * size));
            for (std::size_t i = 0; i < size; ++i) {
                const auto& edge = candidates[i];
                const auto* term = terms.data() + 5 * i;
                const auto time = std::sqrt(term[0] * term[1]);
                const OpeningPairWinner next{edge, (time * term[2]) * term[3], time, term[2], term[3]};
                if (std::isfinite(next.score) && better(stock, next, chain[edge.retreat]))
                    chain[edge.retreat] = next;
                const OpeningPairWinner residual{edge, time * term[4], time, term[4], opening_missing};
                if (!(edge.residual_distance > quantity_gate) && std::isfinite(residual.score)
                        && better(stock, residual, priority[edge.retreat]))
                    priority[edge.retreat] = residual;
            }
            size = 0;
        };
        const auto visit = [&](const OpeningCandidate& edge) {
            candidates[size] = edge;
            auto* term = terms.data() + 5 * size;
            term[0] = -(edge.seconds / pair.wall_scale);
            term[1] = -(edge.events / pair.event_scale);
            term[2] = -edge.best_distance / pair.quantity_scale;
            term[3] = std::isfinite(edge.adverse_gap) ? -edge.adverse_gap / pair.marketability_scale
                                                     : -edge.price_distance / pair.price_scale;
            term[4] = -edge.residual_distance / pair.quantity_scale;
            if (++size == batch) flush();
        };
        const auto block = dispatch[job];
        OpeningCandidateCounts counts;
        for (auto i = block * grain; i < std::min(count, (block + 1) * grain); ++i)
            visit_candidate_window(stock, pair, i, candidate_range(stock, pair, i), counts, visit);
        flush();
    });
    order_pair_winners(stock, priority);
    order_pair_winners(stock, chain);
    return std::pair{std::move(priority), std::move(chain)};
}

}  // namespace

Json kernel_observations(const StockDay& day, const Evaluation& eval,
                         const sse340::OpeningScoreResources& resources) {
    using namespace sse340;
    enum Axis { bbo, events, marketability, price, quantity, wall, axis_count };
    DistanceMemory memory(resources.graph_budget_bytes);
    const auto make_distances = [&] {
        return std::array{Distance(&memory), Distance(&memory), Distance(&memory),
            Distance(&memory), Distance(&memory), Distance(&memory)};
    };
    auto distances = make_distances();
    const auto& stock = eval.candidates;
    const OpeningPairOptions pair{1, 1, 1, 1, 1};
    const auto count = stock.retreats.size();
    const auto grain = resources.idle_slots && count >= 256 ? std::size_t{32} : std::max(count, std::size_t{1});
    const auto blocks = (count + grain - 1) / grain;
    const auto limit = std::clamp<Integer>(resources.graph_budget_bytes / (8LL << 20), 1, 16);
    const auto workers = std::clamp<Integer>(blocks, 1, limit);
    const auto dispatch = opening_cpp::largest_blocks_first(blocks, [&](std::size_t block) {
        std::size_t work = 0;
        for (auto i = block * grain; i < std::min(count, (block + 1) * grain); ++i)
            work += candidate_range(stock, pair, i).size();
        return work;
    });
    using Distances = decltype(distances);
    std::vector<std::optional<Distances>> parts(workers);
    {
        OpeningWorkerLease lease(resources.idle_slots, workers - 1);
        score_opening_blocks(blocks, lease, workers, [&](int worker, std::size_t job) {
            if (!parts[worker]) parts[worker].emplace(make_distances());
            auto& local = *parts[worker];
            const auto block = dispatch[job];
            for (auto i = block * grain; i < std::min(count, (block + 1) * grain); ++i) {
                const auto& retreat = stock.retreats[i];
                double last_ratio = -1, last_log = 0;
                OpeningCandidateCounts ignored;
                visit_candidate_window(stock, pair, i, candidate_range(stock, pair, i), ignored, [&](const OpeningCandidate& edge) {
                    const auto& order = stock.orders[edge.replacement];
                    local[events].add(edge.events);
                    local[wall].add(edge.seconds);
                    const auto q = static_cast<double>(order.life->quantity);
                    const auto ratio = std::min(ratio_distance(q, static_cast<double>(retreat.quantity)),
                        ratio_distance(q, static_cast<double>(retreat.remaining)));
                    if (ratio != last_ratio) {
                        last_ratio = ratio;
                        last_log = std::log1p(ratio);
                    }
                    local[quantity].add(last_log);
                    if (std::isfinite(edge.price_distance)) {
                        const auto opponent = order.prestate->before.sides[order.side == Side::buy ? 1 : 0].levels[0].price;
                        local[price].add(edge.price_distance);
                        local[bbo].add(static_cast<double>(std::abs(opponent - order.life->price)) / day.tick);
                    }
                });
            }
        });
    }
    for (auto& part : parts) {
        if (part) {
            for (std::size_t i = 0; i < distances.size(); ++i) distances[i].absorb((*part)[i]);
            part.reset();
        }
    }
    for (const auto& order : stock.orders) {
        const auto& life = *order.life;
        if (!day.window.evidence(life.submit_ts)) continue;
        if (!order.prestate->reference_complete || life.quantity <= 0 || life.price <= 0
                || life.visible_initial_quantity < 0 || life.visible_initial_quantity > life.quantity
                || (!life.visible_has_add && life.visible_initial_quantity == 0))
            throw std::invalid_argument("invalid public marketability facts or references");
        if (!life.visible_has_add || life.visible_initial_quantity != 0) continue;
        const auto opponent = order.prestate->before.sides[order.side == Side::buy ? 1 : 0].levels[0].price;
        distances[marketability].add(opponent > 0 ? std::max(0.0, static_cast<int>(order.side)
            * static_cast<double>(opponent - life.price) / day.tick) : opening_missing);
    }
    Json result = Json::array({day.date, day.code});
    for (auto& distance : distances) result.push_back(distance.summary());
    return result;
}

Values path_support(std::span<const PathEdge> edges, bool bottleneck) {
    struct Node {
        std::size_t next{}, edge{}, incoming{}, outgoing{};
    };
    struct Endpoint { Integer id; std::size_t position; };
    std::vector<Endpoint> endpoints;
    endpoints.reserve(2 * edges.size());
    for (std::size_t i = 0; i < edges.size(); ++i) {
        endpoints.push_back({edges[i].source, 2 * i});
        endpoints.push_back({edges[i].target, 2 * i + 1});
    }
    std::ranges::sort(endpoints, {}, &Endpoint::id);
    std::vector<std::size_t> ranks(endpoints.size());
    std::vector<Node> graph;
    for (std::size_t i = 0; i < endpoints.size(); ++i) {
        if (!i || endpoints[i - 1].id != endpoints[i].id) graph.emplace_back();
        ranks[endpoints[i].position] = graph.size() - 1;
    }
    for (std::size_t i = 0; i < edges.size(); ++i) {
        auto& source = graph[ranks[2 * i]];
        source.edge = i;
        source.next = ranks[2 * i + 1];
        ++source.outgoing;
        ++graph[source.next].incoming;
    }
    Values result;
    for (const auto& first : graph) {
        if (first.incoming != 0) continue;
        const Node* node = &first;
        std::size_t length = 0;
        double minimum = 1.0;
        bool valid = true;
        while (node->outgoing == 1) {
            const auto& edge = edges[node->edge];
            node = &graph[node->next];
            if (node->incoming != 1 || (bottleneck && (!edge.causal || !(edge.quality > 0.0 && edge.quality <= 1.0)))) {
                valid = false;
                break;
            }
            minimum = std::min(minimum, edge.quality);
            ++length;
        }
        if (valid && node->outgoing == 0 && node->incoming == 1 && length >= (bottleneck ? 2u : 1u))
            result.push_back(bottleneck ? minimum : static_cast<double>(length));
    }
    return result;
}

Observations structural_observations(const StockDay& day, const Evaluation& eval, const Scales& scales,
                                     const sse340::OpeningScoreResources& resources) {
    using namespace sse340;
    Observations out{{"f16.queue_improvement_ratio", {}}, {"f16.price_priority_ticks", {}},
        {"f31.bottleneck_quality", {}}, {"lambda42.best_R", {}}, {"lambda42_act", {}},
        {"f85.two_sided_best_depth", {}}, {"lambda_RV.v32", {}}, {"p03.depletion", {}}};
    const auto& stock = eval.candidates;
    const auto pair = pair_options(scales);
    const auto [priority, chains] = structural_pair_winners(stock, pair, resources);
    for (const auto& row : priority) {
        const auto& retreat = stock.retreats[row.candidate.retreat];
        const auto& replacement = stock.orders[row.candidate.replacement];
        const auto ahead = retreat.prestate->qty_ahead;
        const auto next = replacement.prestate->qty_ahead;
        if (ahead >= 0 && next >= 0) {
            if (row.candidate.directed == 0 && ahead > next)
                out.at("f16.queue_improvement_ratio").push_back(static_cast<double>(ahead - next) / ahead);
            out.at("f16.price_priority_ticks").push_back(row.candidate.directed);
        }
    }
    std::vector<PathEdge> paths;
    for (const auto& row : chains) {
        const auto& retreat = stock.retreats[row.candidate.retreat];
        const auto& replacement = *stock.orders[row.candidate.replacement].life;
        paths.push_back({stock.orders[retreat.owner].life->order_id, replacement.order_id,
            row.score, retreat.sequence < replacement.submit_seq && retreat.timestamp <= replacement.submit_ts});
    }
    out["f31.bottleneck_quality"] = path_support(paths, true);
    const auto moves = opening_bbo_moves(day.replay, day.window, eval.prestate.get());
    auto bbo = sse340::bbo_support(stock, moves, {pair, scales.price, 1.0, 0.0}, resources);
    for (std::size_t active = 0; active < bbo.size(); ++active) {
        auto& lanes = bbo[active];
        lanes[0].insert(lanes[0].end(), lanes[1].begin(), lanes[1].end());
        out[active ? "lambda42_act" : "lambda42.best_R"] = std::move(lanes[0]);
    }
    collect_book_support(out, day, eval, scales, resources.idle_slots);
    return out;
}

}  // namespace sse_calibration
