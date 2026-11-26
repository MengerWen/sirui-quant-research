#include "calibration.hpp"

#include <bit>
#include <memory_resource>
#include <numeric>

// The support collector uses the existing BBO window and score without constructing an assignment.
#include "../../experiments/sse340_cpp/opening_candidates.cpp"
#include "../opening_cpp/opening_f40_scan.hpp"

namespace sse340 {
namespace {

using BboAmplitudes = std::array<std::array<double, 2>, 2>;
using BboWinners = std::array<std::array<std::vector<double>, 2>, 2>;

auto pair_block_order(const OpeningCandidateStock& stock, const OpeningPairOptions& pair,
        std::size_t blocks, std::size_t grain) {
    std::vector<std::size_t> weights(blocks);
    if (blocks > 1)
        for (std::size_t i = 0; i < stock.retreats.size(); ++i)
            weights[i / grain] += candidate_range(stock, pair, i).size();
    return opening_cpp::largest_blocks_first(blocks, [&](auto block) { return weights[block]; });
}

std::array<double, 2> bbo_upper(const BboAmplitudes& amplitude) {
    return {std::max(amplitude[0][0], amplitude[1][0]), std::max(amplitude[0][1], amplitude[1][1])};
}

BboAmplitudes calibration_bbo_amplitudes(const OpeningCandidateStock& stock, const OpeningCandidate& row,
        const OpeningBboOptions& options, BboAmplitudeCache& cache, SaturationCache<64>& active_cache) {
    const auto& next = stock.orders[row.replacement];
    if (next.order->has_add()) {
        const auto amplitude = bbo_amplitudes(stock, row, options, cache);
        return {amplitude, amplitude};
    }
    const auto& cancel = stock.retreats[row.retreat];
    const auto& old = stock.orders[cancel.owner];
    const auto chase = cache.chase.get(std::max(row.directed, 0.0), [&](double distance) {
        auto exponent = -distance / options.chase_price_scale;
        opening_cpp::opening_math::numpy_expm1({&exponent, 1});
        return -exponent;
    });
    const auto reduction = static_cast<double>(std::max<Integer>(cancel.remaining - next.life->quantity, 0))
        / static_cast<double>(cancel.remaining);
    const auto retreat = cache.quantity.get(reduction,
        [&](double distance) { return saturation(distance, options.retreat_quantity_scale); });
    const auto opponent = next.prestate->before.sides[1 - side_index(old.side)].levels[0].price;
    const auto active = opponent > 0 ? active_cache.get(static_cast<int>(old.side)
            * static_cast<double>(opponent - old.life->price),
        [&](double distance) { return numpy_saturation(distance, tick * options.pair.marketability_scale); }) : 0.0;
    if (!(chase > 0.0 || retreat > 0.0 || active > 0.0)) return {};
    // 隐含重报的两种口径只替换追价振幅，配对分与退让振幅相同。
    const auto score = score_pair(stock, row, options.pair, bbo_pair).score;
    const auto amplitude = [&](double directed) -> std::array<double, 2> {
        if (!(directed > 0.0 || retreat > 0.0)) return {};
        return {std::clamp(score * directed, 0.0, 1.0), std::clamp(score * retreat, 0.0, 1.0)};
    };
    return {amplitude(chase), amplitude(active)};
}

struct CalibrationBboTile {
    sweep::IncumbentTile incumbent;
    bool dirty = false;

    const sweep::IncumbentTile* bound(const double* normal, const double* priority) {
        if (dirty) {
            incumbent.lower = std::numeric_limits<double>::infinity();
            for (auto mask = incumbent.occupied; mask; mask &= mask - 1) {
                const auto lane = std::countr_zero(mask);
                incumbent.lower = std::min(incumbent.lower, std::min(normal[lane], priority[lane]));
            }
            dirty = false;
        }
        return &incumbent;
    }

    void raise(std::size_t lane, double previous, double next) {
        if (!(next > previous)) return;
        if (previous == 0.0) incumbent.insert(lane, next);
        else if (previous == incumbent.lower) dirty = true;
    }
};

#if defined(__x86_64__) && defined(__GNUC__)
[[gnu::target("avx512f")]]
std::uint32_t improving_bbo_quotes(std::uint32_t positions, std::uint32_t retreat,
        const double* weights, const double* normal, const double* priority, const BboAmplitudes& amplitude) {
    const auto normal_chase = _mm512_set1_pd(amplitude[0][0]);
    const auto normal_retreat = _mm512_set1_pd(amplitude[0][1]);
    const auto priority_chase = _mm512_set1_pd(amplitude[1][0]);
    const auto priority_retreat = _mm512_set1_pd(amplitude[1][1]);
    std::uint32_t improved = 0;
    for (unsigned i = 0; i < sweep::tile_width; i += 8) {
        const auto mask = static_cast<__mmask8>(positions >> i);
        if (!mask) continue;
        const auto kind = static_cast<__mmask8>(retreat >> i);
        const auto weight = _mm512_maskz_loadu_pd(mask, weights + i);
        const auto a = _mm512_mul_pd(weight, _mm512_mask_blend_pd(kind, normal_chase, normal_retreat));
        const auto b = _mm512_mul_pd(weight, _mm512_mask_blend_pd(kind, priority_chase, priority_retreat));
        const auto better_normal = _mm512_mask_cmp_pd_mask(mask, a, _mm512_maskz_loadu_pd(mask, normal + i), _CMP_GT_OQ);
        const auto better_priority = _mm512_mask_cmp_pd_mask(mask, b, _mm512_maskz_loadu_pd(mask, priority + i), _CMP_GT_OQ);
        improved |= static_cast<std::uint32_t>(better_normal | better_priority) << i;
    }
    return improved;
}
#endif

class CalibrationBboLane {
public:
    CalibrationBboLane(const BboQuoteAxis& axis, std::span<const OpeningBboMove> moves,
            const OpeningPairOptions& pair, std::size_t side)
        : axis_(axis), moves_(moves), pair_(pair), side_(side), window_(axis, moves, pair, 1) {
        const auto size = axis.moves.size();
        for (auto& variant : winners)
            for (auto& values : variant) values.resize(size);
        for (auto& tiles : incumbents_) tiles.resize((size + sweep::tile_width - 1) / sweep::tile_width);
    }

    void consume(sweep::QuoteWindow range, const BboOldOrder& old, const BboAction& action,
            const BboAmplitudes& amplitude) {
        if (range.first == range.last) return;
        const auto view = viewpoint(old.buy);
        const auto upper = bbo_upper(amplitude);
        window_.consume_weighted(range, old, action, upper, 0.0,
            [&](auto tile) { return bound(view, tile); },
            [&](auto quote, auto kind, double weight, double score) {
                const auto normal = amplitude[0][kind] == upper[kind] ? score : weight * amplitude[0][kind];
                const auto priority = amplitude[1][kind] == upper[kind] ? score : weight * amplitude[1][kind];
                consider(view, quote, normal, priority);
            }, nullptr);
    }

    void consume_replacement(sweep::QuoteWindow raw, const BboOldOrder& old, const BboAction& action,
            const BboAmplitudes& amplitude, bool& prepared) {
        if (!axis_.ordered_sequence) {
            consume(raw, old, action, amplitude);
            return;
        }
        auto [first, last] = clip_bbo_window(axis_, raw, old, action.sequence);
        if (first == last) return;
        const bool first_for_action = !prepared;
        // Earlier candidates for this replacement used the same quote
        // weights. A containing lifetime, looser price filter and larger
        // amplitudes cover every score of the new candidate.
        if (!first_for_action && witness_.range.first <= first && last <= witness_.range.last
                && witness_.buy == old.buy
                && (old.buy ? witness_.price <= old.price : witness_.price >= old.price)
                && witness_.amplitude[0][0] >= amplitude[0][0] && witness_.amplitude[0][1] >= amplitude[0][1]
                && witness_.amplitude[1][0] >= amplitude[1][0] && witness_.amplitude[1][1] >= amplitude[1][1])
            return;
        const auto view = viewpoint(old.buy);
        const auto upper = bbo_upper(amplitude);
        if (opening_cpp::OpeningBboWindow::covered({first, last}, upper,
                [&](auto tile) { return bound(view, tile); })) return;
        if (!prepared) {
            if (weights_.values.capacity() == 0) {
                const auto size = axis_.moves.size();
                const auto tiles = (size + sweep::tile_width - 1) / sweep::tile_width;
                weights_.values.reserve(size);
                weights_.retreat.reserve(tiles);
                weights_.maximum.reserve(tiles);
                weights_.prices.reserve(tiles);
            }
            // Align shared weights to the same tiles as the two incumbents.
            const auto end = std::lower_bound(axis_.sequences.begin() + raw.first,
                axis_.sequences.begin() + raw.last, action.sequence) - axis_.sequences.begin();
            weights_.prepare(axis_, pair_, {raw.first / sweep::tile_width * sweep::tile_width,
                static_cast<std::size_t>(end)}, action, old.buy, nullptr);
            prepared = true;
        }
        const auto weight_start = weights_.first / sweep::tile_width;
        for (auto rank = first; rank < last;) {
            const auto tile = rank / sweep::tile_width;
            const auto origin = tile * sweep::tile_width;
            const auto offset = tile - weight_start;
            const auto end = std::min(last, origin + sweep::tile_width);
            const auto retreat = weights_.retreat[offset];
            const auto* weight = weights_.values.data() + offset * sweep::tile_width;
            const auto position_mask = [](std::size_t left, std::size_t right) {
                return static_cast<std::uint32_t>((std::uint64_t{1} << right) - (std::uint64_t{1} << left));
            };
            const auto positions = position_mask(rank - origin, end - origin);
            const auto* incumbent = bound(view, tile);
            const auto viable = [&](std::uint32_t mask, std::size_t kind) -> std::uint32_t {
                const auto top = weights_.maximum[offset][kind] * upper[kind];
                return top > 0 && !incumbent->defeats(mask, top) ? mask : 0;
            };
            auto improving = viable(positions & ~retreat, 0) | viable(positions & retreat, 1);
#if defined(__x86_64__) && defined(__GNUC__)
            if (avx512_ && improving)
                improving = improving_bbo_quotes(improving, retreat, weight,
                    winners[0][view].data() + origin, winners[1][view].data() + origin, amplitude);
#endif
            const bool price_covered = old.buy ? old.price < weights_.prices[offset] : old.price > weights_.prices[offset];
            for (; improving; improving &= improving - 1) {
                const auto lane = std::countr_zero(improving);
                const auto quote = origin + lane;
                const auto& move = moves_[axis_.moves[quote]];
                if (!price_covered && (old.buy ? old.price >= move.ask : old.price <= move.bid)) continue;
                const auto kind = (retreat >> lane) & 1U;
                consider(view, quote, weight[lane] * amplitude[0][kind], weight[lane] * amplitude[1][kind]);
            }
            rank = end;
        }
        if (first_for_action) witness_ = {{first, last}, old.price, amplitude, old.buy};
    }

    BboWinners winners;

private:
    std::size_t viewpoint(bool buy) const { return side_ ^ side_index(buy ? Side::buy : Side::sell); }

    const sweep::IncumbentTile* bound(std::size_t view, std::size_t tile) {
        const auto offset = tile * sweep::tile_width;
        return incumbents_[view][tile].bound(winners[0][view].data() + offset, winners[1][view].data() + offset);
    }

    void consider(std::size_t view, std::size_t quote, double normal, double priority) {
        auto& best_normal = winners[0][view][quote];
        auto& best_priority = winners[1][view][quote];
        const auto previous = std::min(best_normal, best_priority);
        best_normal = std::max(best_normal, normal);
        best_priority = std::max(best_priority, priority);
        incumbents_[view][quote / sweep::tile_width].raise(quote % sweep::tile_width,
            previous, std::min(best_normal, best_priority));
    }

    const BboQuoteAxis& axis_;
    std::span<const OpeningBboMove> moves_;
    const OpeningPairOptions& pair_;
    std::size_t side_;
    OpeningBboWindow window_;
    BboReplacementWeights weights_;
    struct ReplacementWitness {
        sweep::QuoteWindow range;
        Integer price;
        BboAmplitudes amplitude;
        bool buy;
    } witness_{};
    std::array<std::vector<CalibrationBboTile>, 2> incumbents_;
#if defined(__x86_64__) && defined(__GNUC__)
    bool avx512_ = __builtin_cpu_supports("avx512f");
#endif
};

class CalibrationBboBatch {
    struct Candidate {
        BboAmplitudes amplitude;
        std::size_t retreat;
        std::int32_t next;
    };
    struct Bucket { std::int32_t first = -1, strongest = -1; };

public:
    static std::size_t capacity(std::size_t orders, std::size_t quotes, std::uint64_t budget) {
        const auto index = orders * (sizeof(Bucket) + sizeof(std::int32_t));
        // A double per quote and shared block maxima, prices and kind masks.
        const auto weights = 16 * quotes + 256;
        if (orders > INT32_MAX || budget <= index + weights) return 0;
        return std::min<std::uint64_t>(131'072, (budget - index - weights) / sizeof(Candidate));
    }

    CalibrationBboBatch(std::size_t orders, std::size_t capacity) : buckets_(orders), capacity_(capacity) {
        touched_.reserve(std::min(orders, capacity_));
        candidates_.reserve(capacity_);
    }

    void collect(std::int32_t replacement, std::size_t retreat, const BboAmplitudes& amplitude) {
        auto& bucket = buckets_[replacement];
        const auto index = static_cast<std::int32_t>(candidates_.size());
        if (bucket.first < 0) {
            touched_.push_back(replacement);
            bucket.strongest = index;
        } else if (peak(amplitude) > peak(candidates_[bucket.strongest].amplitude)) {
            bucket.strongest = index;
        }
        candidates_.push_back({amplitude, retreat, std::exchange(bucket.first, index)});
    }

    bool full() const { return candidates_.size() == capacity_; }

    void drain(const OpeningCandidateStock& stock, const std::array<std::vector<sweep::QuoteWindow>, 2>& submits,
            std::array<CalibrationBboLane, 2>& lanes) {
        for (const auto replacement : touched_) {
            auto& bucket = buckets_[replacement];
            const auto& life = *stock.orders[replacement].life;
            const BboAction action{life.submit_ts, life.submit_seq, 0};
            std::array<bool, 2> prepared{};
            const auto consume = [&](const Candidate& candidate) {
                const auto old = bbo_old_order(stock, candidate.retreat);
                auto keyed = action;
                keyed.old_id = stock.orders[stock.retreats[candidate.retreat].owner].life->order_id;
                for (std::size_t side = 0; side < lanes.size(); ++side)
                    if (const auto range = submits[side][replacement]; range.first != range.last)
                        lanes[side].consume_replacement(range, old, keyed, candidate.amplitude, prepared[side]);
            };
            consume(candidates_[bucket.strongest]);
            for (auto index = bucket.first; index >= 0; index = candidates_[index].next)
                if (index != bucket.strongest) consume(candidates_[index]);
            bucket = {};
        }
        candidates_.clear();
        touched_.clear();
    }

private:
    static double peak(const BboAmplitudes& amplitude) {
        const auto upper = bbo_upper(amplitude);
        return std::max(upper[0], upper[1]);
    }

    std::vector<Bucket> buckets_;
    std::vector<std::int32_t> touched_;
    std::vector<Candidate> candidates_;
    std::size_t capacity_;
};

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
    struct Local {
        std::array<CalibrationBboLane, 2> lanes;
        BboAmplitudeCache amplitudes;
        SaturationCache<64> active;
        std::optional<CalibrationBboBatch> batch;

        Local(const std::array<BboQuoteAxis, 2>& axes, std::span<const OpeningBboMove> moves,
              const OpeningPairOptions& pair) : lanes{CalibrationBboLane(axes[0], moves, pair, 0),
                                                      CalibrationBboLane(axes[1], moves, pair, 1)} {}
    };
    validate(options.pair);
    const auto retreat_count = stock.retreats.size();
    constexpr std::size_t grain = 32;
    const auto max_quotes = std::max(axes[0].moves.size(), axes[1].moves.size());
    const auto workspace = static_cast<std::uint64_t>(std::max<Integer>(0, resources.graph_budget_bytes));
    const auto batch_bytes = std::min<std::uint64_t>(8ULL << 20, workspace / 32);
    const auto capacity = max_quotes >= 8 && retreat_count >= 32
        ? CalibrationBboBatch::capacity(stock.orders.size(), moves.size(), batch_bytes) : 0;
    const bool batch = capacity >= 1024;
    if (batch) {
        for (auto& axis : axes) {
            if (!axis.ordered_sequence) continue;
            const auto size = axis.moves.size();
            axis.bids.reserve(size);
            axis.asks.reserve(size);
            axis.retreat_mask.reserve(size);
            for (const auto index : axis.moves) {
                const auto& move = moves[index];
                axis.bids.push_back(move.bid);
                axis.asks.push_back(move.ask);
                axis.retreat_mask.push_back((move.delta <= 0 ? 1U : 0U) | (move.delta >= 0 ? 2U : 0U));
            }
        }
    }
    const auto bytes_per_worker = 96 * moves.size() + (1ULL << 20) + (batch ? batch_bytes : 0);
    const auto limit = resources.idle_slots && retreat_count >= 4 * grain
        ? std::clamp<std::uint64_t>(resources.graph_budget_bytes / bytes_per_worker, 1, 16) : 1;
    const auto block_size = limit == 1 ? std::max<std::size_t>(1, retreat_count) : grain;
    const auto count = (retreat_count + block_size - 1) / block_size;
    const auto dispatch = pair_block_order(stock, options.pair, count, block_size);
    std::vector<std::optional<Local>> locals(limit);
    const auto workers = std::max<std::size_t>(1, std::min(count, limit));
    const auto score = [&](int worker, std::size_t job) {
        auto& local = locals[worker];
        if (!local) local.emplace(axes, moves, options.pair);
        const auto consume = [&](const BboOldOrder& old, const BboAction& action,
                const std::array<sweep::QuoteWindow, 2>& ranges, const BboAmplitudes& amplitude) {
            for (std::size_t side = 0; side < axes.size(); ++side)
                local->lanes[side].consume(ranges[side], old, action, amplitude);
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
            BboAmplitudes best{};
            const auto visit = [&](const OpeningCandidate& edge) {
                const auto action = bbo_action(stock, i, edge.replacement);
                const auto ranges = action.time == cancel_action.time ? cancel_ranges
                    : std::array{submits[0][edge.replacement], submits[1][edge.replacement]};
                if (ranges[0].first == ranges[0].last && ranges[1].first == ranges[1].last) return;
                const auto amplitude = calibration_bbo_amplitudes(stock, edge, options, local->amplitudes, local->active);
                if (action.time != cancel_action.time || action.sequence != cancel_action.sequence) {
                    const auto& replacement = stock.orders[edge.replacement];
                    // 时间戳与序号分别取较早值。只有两者都来自重报时才能按重报订单复用权重。
                    const auto upper = bbo_upper(amplitude);
                    if (batch && action.time == replacement.life->submit_ts
                            && action.sequence == replacement.life->submit_seq
                            && std::max(ranges[0].last - ranges[0].first, ranges[1].last - ranges[1].first) >= 8
                            && std::max(upper[0], upper[1]) > 0) {
                        if (!local->batch) local->batch.emplace(stock.orders.size(), capacity);
                        local->batch->collect(static_cast<std::int32_t>(edge.replacement), i, amplitude);
                        if (local->batch->full()) local->batch->drain(stock, submits, local->lanes);
                    } else consume(old, action, ranges, amplitude);
                    return;
                }
                // 同一撤单、同一时钟的报价权重非负。分别保留两种口径的最大振幅，
                // 每个报价做一次原乘法，即可得到与逐候选打分相同的二进制结果。
                for (std::size_t variant = 0; variant < best.size(); ++variant)
                    for (std::size_t kind = 0; kind < best[variant].size(); ++kind)
                        best[variant][kind] = std::max(best[variant][kind], amplitude[variant][kind]);
            };
            const auto candidates = candidate_range(stock, options.pair, i);
            if (candidates.size() >= 8) visit_candidate_window<false, true>(stock, options.pair, i, candidates, counts, visit);
            else visit_candidate_window<false>(stock, options.pair, i, candidates, counts, visit);
            consume(old, cancel_action, cancel_ranges, best);
        }
    };
    {
        OpeningWorkerLease slots(resources.idle_slots, workers - 1);
        opening_cpp::score_opening_blocks(count, slots, workers, score);
        if (batch) {
            std::array<Local*, 16> pending{};
            std::size_t count = 0;
            for (auto& local : locals)
                if (local && local->batch) pending[count++] = &*local;
            const auto drain = [&](int, std::size_t index) {
                auto& local = *pending[index];
                local.batch->drain(stock, submits, local.lanes);
            };
            if (count == 1) drain(0, 0);
            else if (count > 1) opening_cpp::score_opening_blocks(count, slots, slots.count(), drain);
        }
    }
    BboWinners result;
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
    explicit Distance(std::pmr::memory_resource* memory) : memory_(memory), pending_(memory), repeated_(memory) {}

    void cache_repeated_values() { repeated_.resize(1024); }

    void add(double value, std::int64_t count = 1) {
        if (!std::isfinite(value)) missing_ += count;
        else if (value == 0) zero_ += count;
        else if (value > 0) {
            positive_ += count;
            if (repeated_.empty()) {
                queue(value, count);
            } else {
                auto bits = std::bit_cast<std::uint64_t>(value);
                bits ^= bits >> 32;
                bits ^= bits >> 16;
                bits ^= bits >> 8;
                auto& bin = repeated_[bits % repeated_.size()];
                if (value == bin.first) bin.second += count;
                else {
                    if (bin.second) queue(bin.first, bin.second);
                    bin = {value, count};
                }
            }
        } else throw std::logic_error("negative calibration distance");
    }

    void absorb(Distance& other) {
        positive_ += other.positive_;
        zero_ += other.zero_;
        missing_ += other.missing_;
        other.drain();
        for (auto& run : other.runs_)
            if (!run.empty()) insert(std::move(run));
    }

    Json summary() {
        Json median = nullptr;
        if (positive_ > 0) {
            double left = 0;
            std::int64_t count = 0;
            drain();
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
    void queue(double value, std::int64_t count) {
        if (!pending_.empty() && value == pending_.back().first) pending_.back().second += count;
        else pending_.emplace_back(value, count);
        if (pending_.size() == batch) flush();
    }

    void drain() {
        for (const auto& [value, count] : repeated_)
            if (count) queue(value, count);
        Run(memory_).swap(repeated_);
        flush();
    }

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
    Run pending_, repeated_;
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
    const auto dispatch = pair_block_order(stock, pair, blocks, grain);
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
        for (auto i = block * grain; i < std::min(count, (block + 1) * grain); ++i) {
            const auto candidates = candidate_range(stock, pair, i);
            if (candidates.size() >= 8) visit_candidate_window<false, true>(stock, pair, i, candidates, counts, visit);
            else visit_candidate_window<false>(stock, pair, i, candidates, counts, visit);
        }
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
    const bool wide = [&] {
        if (count < 128 || stock.orders.size() < 256 || resources.graph_budget_bytes < (8LL << 20)) return false;
        std::size_t pairs = 0;
        for (std::size_t i = 0; i < count; ++i) {
            pairs += candidate_range(stock, pair, i).size();
            if (pairs >= 250'000) return true;
        }
        return false;
    }();
    const auto event_bins = wide ? std::min<std::size_t>(65'536, 4 * stock.orders.size()) : 0;
    const auto origin = count ? stock.retreats.front().timestamp : 0;
    Integer clock_step = 0;
    constexpr auto clock_grid_share = 16 * sizeof(Integer);
    const auto clock_grid_limit = static_cast<std::uint64_t>(std::max<Integer>(0, resources.graph_budget_bytes)) / clock_grid_share;
    if (wide && stock.orders.size() + count <= clock_grid_limit) {
        for (const auto& axis : stock.replacement_axes) {
            if (clock_step == 1) break;
            for (const auto index : axis) {
                clock_step = std::gcd(clock_step, stock.orders[index].life->submit_ts - origin);
                if (clock_step == 1) break;
            }
        }
        if (clock_step > 1)
            for (const auto& retreat : stock.retreats) {
                clock_step = std::gcd(clock_step, retreat.timestamp - origin);
                if (clock_step == 1) break;
            }
    }
    using Counters = std::pmr::vector<Integer>;
    Counters order_ticks(&memory), retreat_ticks(&memory);
    // Keep signed bins. pair_seconds rounds a negative Timedelta differently.
    const auto radius = clock_step > 1 ? std::min<Integer>(32'768, pair.candidate_window_ns / clock_step) : 0;
    if (radius) {
        order_ticks.resize(stock.orders.size());
        for (const auto& axis : stock.replacement_axes)
            for (const auto index : axis)
                order_ticks[index] = (stock.orders[index].life->submit_ts - origin) / clock_step;
        retreat_ticks.reserve(count);
        for (const auto& retreat : stock.retreats) retreat_ticks.push_back((retreat.timestamp - origin) / clock_step);
    }
    const auto dispatch = pair_block_order(stock, pair, blocks, grain);
    using Distances = decltype(distances);
    struct Part {
        Distances distances;
        Counters event_counts, wall_counts;
    };
    std::vector<std::optional<Part>> parts(workers);
    {
        OpeningWorkerLease lease(resources.idle_slots, workers - 1);
        score_opening_blocks(blocks, lease, workers, [&](int worker, std::size_t job) {
            auto& part = parts[worker];
            if (!part) {
                part.emplace(Part{make_distances(), Counters(event_bins, &memory),
                    Counters(radius ? 2 * radius + 1 : 0, &memory)});
                if (wide)
                    for (const auto axis : {bbo, events, price, quantity, wall})
                        part->distances[axis].cache_repeated_values();
            }
            auto& local = part->distances;
            const auto block = dispatch[job];
            for (auto i = block * grain; i < std::min(count, (block + 1) * grain); ++i) {
                const auto& retreat = stock.retreats[i];
                const auto cancelled = static_cast<double>(retreat.quantity);
                const auto remaining = static_cast<double>(retreat.remaining);
                const auto retreat_tick = radius ? retreat_ticks[i] : 0;
                double last_quantity = -1, last_log = 0;
                std::optional<SaturationCache<32>> quantity_logs;
                if (wide) quantity_logs.emplace();
                OpeningCandidateCounts ignored;
                const auto record = [&](const OpeningCandidate& edge) {
                    const auto& order = stock.orders[edge.replacement];
                    if (edge.events < static_cast<double>(event_bins))
                        ++part->event_counts[static_cast<std::size_t>(edge.events)];
                    else local[events].add(edge.events);
                    if (radius) {
                        const auto tick = order_ticks[edge.replacement] - retreat_tick;
                        if (tick >= -radius && tick <= radius) ++part->wall_counts[tick + radius];
                        else local[wall].add(edge.seconds);
                    } else local[wall].add(edge.seconds);
                    const auto q = static_cast<double>(order.life->quantity);
                    if (q != last_quantity) {
                        last_quantity = q;
                        const auto log = [&](double size) {
                            return std::log1p(std::min(ratio_distance(size, cancelled), ratio_distance(size, remaining)));
                        };
                        last_log = quantity_logs ? quantity_logs->get(q, log) : log(q);
                    }
                    local[quantity].add(last_log);
                    if (std::isfinite(edge.price_distance)) {
                        const auto opponent = order.prestate->before.sides[order.side == Side::buy ? 1 : 0].levels[0].price;
                        local[price].add(edge.price_distance);
                        local[bbo].add(static_cast<double>(std::abs(opponent - order.life->price)) / day.tick);
                    }
                };
                const auto candidates = candidate_range(stock, pair, i);
                if (candidates.size() >= 8) visit_candidate_window<false, true>(stock, pair, i, candidates, ignored, record);
                else visit_candidate_window<false>(stock, pair, i, candidates, ignored, record);
            }
        });
    }
    Counters(&memory).swap(order_ticks);
    Counters(&memory).swap(retreat_ticks);
    for (auto& part : parts) {
        if (part) {
            for (std::size_t i = 0; i < part->event_counts.size(); ++i)
                if (const auto frequency = part->event_counts[i]) distances[events].add(static_cast<double>(i), frequency);
            for (std::size_t i = 0; i < part->wall_counts.size(); ++i)
                if (const auto frequency = part->wall_counts[i])
                    distances[wall].add(pair_seconds((static_cast<Integer>(i) - radius) * clock_step), frequency);
            for (std::size_t i = 0; i < distances.size(); ++i) distances[i].absorb(part->distances[i]);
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
