#pragma once

#include "opening_bbo.hpp"

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <limits>
#include <span>
#include <stdexcept>
#include <utility>
#include <vector>

#if defined(__x86_64__) && defined(__GNUC__)
#include <immintrin.h>
#endif

namespace opening_cpp {

namespace bbo_sweep = algobench::bbo_sweep;
using BboAmplitudes = std::array<std::array<double, 2>, 2>;

// A lower bound for the retained lane scores. Updates must be monotone;
// insertion and equal-score identity changes are permitted. The projection
// for a two-variant lane returns min(normal, priority).
class BboIncumbentTile {
public:
    void raise(std::size_t lane, double previous, double next) {
        if (!(next > previous)) return;
        if (!(incumbent_.occupied & (std::uint32_t{1} << lane))) {
            incumbent_.insert(lane, next);
        } else if (normalized(previous) == incumbent_.lower) {
            dirty_ = true;
        }
    }

    template<class Score>
    const bbo_sweep::IncumbentTile* bound(const Score& score) {
        if (dirty_) {
            incumbent_.lower = std::numeric_limits<double>::infinity();
            for (auto mask = incumbent_.occupied; mask; mask &= mask - 1)
                incumbent_.lower = std::min(incumbent_.lower, normalized(score(std::countr_zero(mask))));
            dirty_ = false;
        }
        return &incumbent_;
    }

private:
    static double normalized(double score) {
        return std::isfinite(score) && score > 0.0 ? score : 0.0;
    }

    bbo_sweep::IncumbentTile incumbent_;
    bool dirty_{};
};

struct BboQuoteWeight {
    double strength;
    std::int64_t opposing_price;
    bool retreat;
    bool eligible = true;
};

enum class BboWeightTiles { window, quote_axis };

// One preparation for a common action clock, market side and raw quote
// range. Each old order still applies its own lifetime and price filter.
// The caller supplies its frozen exponent and exp implementation.
struct BboReplacementWeights {
    // Payload estimate for one buffer reserved to the maximum quote count.
    static std::uint64_t workspace_bytes(std::size_t quotes, BboWeightTiles layout = BboWeightTiles::window) {
        const auto tiles = tile_count(quotes, maximum_padding(layout));
        constexpr auto tile_bytes = sizeof(bbo_sweep::AmplitudeBounds) + sizeof(std::int64_t);
        constexpr auto limit = std::numeric_limits<std::uint64_t>::max();
        if (quotes > (limit - sizeof(BboReplacementWeights)) / sizeof(double)) return limit;
        const auto fixed = sizeof(BboReplacementWeights) + quotes * sizeof(double);
        return tiles > (limit - fixed) / tile_bytes ? limit : fixed + tiles * tile_bytes;
    }

    void reserve(std::size_t quotes, BboWeightTiles layout = BboWeightTiles::window) {
        values.reserve(quotes);
        const auto tiles = tile_count(quotes, maximum_padding(layout));
        bounds.reserve(tiles);
        prices.reserve(tiles);
    }

    // quote_axis retains native quote-lane masks at an unaligned left edge.
    // Multiply receives (decay, strength) and may preserve a caller's operand order.
    template<class Argument, class Exp, class Quote, class Multiply = std::multiplies<double>>
    void prepare(bbo_sweep::QuoteWindow window, bool buy, bool shared_price, const Argument& argument,
        const Exp& exp, const Quote& quote, BboWeightTiles layout = BboWeightTiles::window,
        const Multiply& multiply = {}) {
        first = window.first;
        const auto padding = layout == BboWeightTiles::quote_axis ? first % bbo_sweep::tile_width : 0;
        tile_origin = first - padding;
        values.resize(window.last - first);
        for (std::size_t i = 0; i < values.size(); ++i) values[i] = argument(first + i);
        exp(std::span(values));

        const auto tiles = tile_count(values.size(), padding);
        const auto extreme = buy ? std::numeric_limits<std::int64_t>::max()
                                 : std::numeric_limits<std::int64_t>::min();
        bounds.resize(tiles);
        prices.resize(shared_price ? tiles : 0);
        maximum_by_kind = {};
        for (std::size_t tile = 0; tile < tiles; ++tile) {
            const auto base = tile_origin + tile * bbo_sweep::tile_width;
            const auto start = std::max(base, first);
            const auto end = start + std::min(bbo_sweep::tile_width - (start - base), window.last - start);
            bbo_sweep::AmplitudeBounds block;
            auto price = extreme;
            for (auto rank = start; rank < end; ++rank) {
                const auto [strength, opposing, kind, eligible] = quote(rank);
                auto& value = values[rank - first];
                if (!eligible) {
                    value = 0.0;
                    continue;
                }
                value = multiply(value, strength);
                block.add(rank - base, kind, value);
                if (shared_price) price = buy ? std::min(price, opposing) : std::max(price, opposing);
            }
            bounds[tile] = block;
            if (shared_price) prices[tile] = price;
            for (std::size_t kind = 0; kind < block.maximum.size(); ++kind)
                maximum_by_kind[kind] = std::max(maximum_by_kind[kind], block.maximum[kind]);
        }
    }

    std::size_t first{}, tile_origin{};
    std::vector<double> values;
    std::vector<bbo_sweep::AmplitudeBounds> bounds;
    std::vector<std::int64_t> prices;
    std::array<double, 2> maximum_by_kind{};

private:
    static std::size_t maximum_padding(BboWeightTiles layout) {
        return layout == BboWeightTiles::quote_axis ? bbo_sweep::tile_width - 1 : 0;
    }

    static std::size_t tile_count(std::size_t quotes, std::size_t padding) {
        if (!quotes) return 0;
        const auto last = quotes - 1;
        constexpr auto width = bbo_sweep::tile_width;
        return last / width + 1 + (last % width + padding >= width);
    }
};

// The calibration sweep groups by action rank, visits the strongest entry
// first and then the bucket in reverse arrival order. The consumer can
// prepare the shared weights lazily during the visit. Action ranks are local
// indices and the consumer visits each bucket synchronously during drain.
template<class Candidate>
class BboActionBuckets {
    struct Entry {
        Candidate candidate;
        std::int32_t next;
    };
    struct Bucket { std::int32_t first = -1, strongest = -1; };

public:
    static std::size_t capacity(std::size_t actions, std::uint64_t weight_bytes,
        std::uint64_t budget, std::size_t batch_limit = 131'072) {
        constexpr auto index_bytes = sizeof(Bucket) + sizeof(std::int32_t);
        constexpr auto rank_limit = std::numeric_limits<std::int32_t>::max();
        if (actions > rank_limit || budget < weight_bytes || actions > (budget - weight_bytes) / index_bytes)
            return 0;
        return std::min<std::uint64_t>({batch_limit, rank_limit,
            (budget - weight_bytes - actions * index_bytes) / sizeof(Entry)});
    }

    BboActionBuckets(std::size_t actions, std::size_t capacity)
        : buckets_(checked_size(actions)), capacity_(checked_size(capacity)) {
        touched_.reserve(std::min(actions, capacity));
        candidates_.reserve(capacity);
    }

    bool full() const { return candidates_.size() == capacity_; }

    template<class Peak>
    void collect(std::size_t action, Candidate candidate, const Peak& peak) {
        if (full()) throw std::length_error("opening BBO candidate batch is full");
        auto& bucket = buckets_[action];
        const auto index = static_cast<std::int32_t>(candidates_.size());
        const bool first = bucket.first < 0;
        const bool strongest = first || peak(candidate) > peak(candidates_[bucket.strongest].candidate);
        candidates_.push_back({std::move(candidate), bucket.first});
        if (first) touched_.push_back(static_cast<std::int32_t>(action));
        if (strongest) bucket.strongest = index;
        bucket.first = index;
    }

    template<class Consume>
    void drain(const Consume& consume) {
        for (const auto action : touched_) {
            auto& bucket = buckets_[action];
            consume(action, [&](const auto& visit) {
                visit(candidates_[bucket.strongest].candidate);
                for (auto i = bucket.first; i >= 0; i = candidates_[i].next)
                    if (i != bucket.strongest) visit(candidates_[i].candidate);
            });
        }
        for (const auto action : touched_) buckets_[action] = {};
        candidates_.clear();
        touched_.clear();
    }

private:
    static std::size_t checked_size(std::size_t size) {
        if (size > std::numeric_limits<std::int32_t>::max())
            throw std::length_error("opening BBO action batch exceeds the 32-bit rank axis");
        return size;
    }

    std::vector<Bucket> buckets_;
    std::vector<std::int32_t> touched_;
    std::vector<Entry> candidates_;
    std::size_t capacity_;
};

namespace bbo_detail {

#if defined(__x86_64__) && defined(__GNUC__)
template<bool KeepTies, std::size_t Variants>
[[gnu::target("avx2,no-fma,no-avx512f")]]
inline std::uint32_t competitive_avx2(std::uint32_t positions, std::uint32_t retreat,
    const double* weight, const std::array<const double*, Variants>& incumbent,
    const std::array<const std::array<double, 2>*, Variants>& amplitude) {
    __m256d chase[Variants], away[Variants];
    for (std::size_t v = 0; v < Variants; ++v) {
        chase[v] = _mm256_set1_pd((*amplitude[v])[0]);
        away[v] = _mm256_set1_pd((*amplitude[v])[1]);
    }
    const auto lane_bits = _mm256_setr_epi64x(1, 2, 4, 8);
    constexpr int comparison = KeepTies ? _CMP_GE_OQ : _CMP_GT_OQ;
    std::uint32_t competitive = 0;
    for (unsigned i = 0; i < bbo_sweep::tile_width; i += 4) {
        const auto present = (positions >> i) & 15U;
        if (!present) continue;
        const auto mask = _mm256_cmpeq_epi64(_mm256_and_si256(_mm256_set1_epi64x(present), lane_bits), lane_bits);
        const auto kind = _mm256_castsi256_pd(_mm256_cmpeq_epi64(
            _mm256_and_si256(_mm256_set1_epi64x(retreat >> i), lane_bits), lane_bits));
        const auto weights = present == 15 ? _mm256_loadu_pd(weight + i) : _mm256_maskload_pd(weight + i, mask);
        auto hits = _mm256_setzero_pd();
        for (std::size_t v = 0; v < Variants; ++v) {
            const auto* previous = incumbent[v] + i;
            const auto best = present == 15 ? _mm256_loadu_pd(previous) : _mm256_maskload_pd(previous, mask);
            const auto score = _mm256_mul_pd(weights, _mm256_blendv_pd(chase[v], away[v], kind));
            hits = _mm256_or_pd(hits, _mm256_cmp_pd(score, best, comparison));
        }
        competitive |= (static_cast<std::uint32_t>(_mm256_movemask_pd(hits)) & present) << i;
    }
    return competitive;
}
#endif

template<bool KeepTies, std::size_t Variants>
inline std::uint32_t competitive_quotes(std::uint32_t positions, std::uint32_t retreat,
    const double* weights, const std::array<const double*, Variants>& incumbent,
    const std::array<const std::array<double, 2>*, Variants>& amplitude) {
#if defined(__x86_64__) && defined(__GNUC__)
    if (__builtin_cpu_supports("avx2") && std::popcount(positions) >= 4)
        return competitive_avx2<KeepTies>(positions, retreat, weights, incumbent, amplitude);
#endif
    const auto compare = [](double score, double incumbent) {
        if constexpr (KeepTies) return score >= incumbent;
        else return score > incumbent;
    };
    std::uint32_t competitive = 0;
    for (auto mask = positions; mask; mask &= mask - 1) {
        const auto lane = std::countr_zero(mask);
        const auto kind = (retreat >> lane) & 1U;
        for (std::size_t v = 0; v < Variants; ++v) {
            if (compare(weights[lane] * (*amplitude[v])[kind], incumbent[v][lane])) {
                competitive |= std::uint32_t{1} << lane;
                break;
            }
        }
    }
    return competitive;
}

}  // namespace bbo_detail

// A set bit names a valid lane in the weights and every incumbent array.
// Calibration uses strict comparisons. Factor callers can retain equal
// scores and apply their existing identity tie-break to the returned lanes.
template<bool KeepTies = false>
inline std::uint32_t competitive_bbo_quotes(std::uint32_t positions, std::uint32_t retreat,
    const double* weights, const double* incumbent, const std::array<double, 2>& amplitude) {
    return bbo_detail::competitive_quotes<KeepTies>(positions, retreat, weights, std::array{incumbent},
        std::array{&amplitude});
}

template<bool KeepTies = false>
inline std::uint32_t competitive_bbo_quotes(std::uint32_t positions, std::uint32_t retreat,
    const double* weights, const double* normal, const double* priority, const BboAmplitudes& amplitude) {
    return bbo_detail::competitive_quotes<KeepTies>(positions, retreat, weights, std::array{normal, priority},
        std::array{&amplitude[0], &amplitude[1]});
}

}  // namespace opening_cpp
