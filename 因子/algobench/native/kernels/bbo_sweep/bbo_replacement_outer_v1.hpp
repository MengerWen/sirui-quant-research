#pragma once

#include "bbo_sweep.hpp"

#include <array>
#include <bit>
#include <cstdint>
#include <span>
#include <tuple>
#include <vector>

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#endif

namespace algobench::bbo_sweep {

struct ReplacementActionKey {
    std::int64_t time, sequence, old_id;
    std::int32_t cancel;

    auto tie() const { return std::tie(time, sequence, old_id, cancel); }
};

// One replacement and one quote side. Positions are relative to the start of
// the replacement window. Cancel ranks are the original enumeration ranks.
class ReplacementWinnersV1 {
public:
    static constexpr std::size_t maximum_quotes = 65'536;
    static constexpr std::size_t bytes_per_quote = sizeof(double) + sizeof(std::int32_t)
        + (sizeof(double) + sizeof(std::uint32_t) + tile_width - 1) / tile_width;

    void reset(std::size_t quotes, double penalty) {
        penalty_ = penalty;
        scores_.assign(quotes, penalty);
        cancels_.assign(quotes, -1);
        lower_.assign((quotes + tile_width - 1) / tile_width, penalty);
        dirty_.assign(lower_.size(), false);
    }

    // An incomplete tile includes its penalty sentinels in the bound.
    bool defeats(std::size_t first, std::size_t last, double upper) {
        if (upper <= penalty_) return true;
        while (first < last) {
            const auto tile = first / tile_width;
            if (!(upper < lower(tile))) return false;
            first = (tile + 1) * tile_width;
        }
        return true;
    }

    template<class PreviousKey>
    void consider(std::size_t position, double value, const ReplacementActionKey& action,
        const PreviousKey& previous_key) {
        const auto previous = scores_[position];
        if (value > previous) {
            scores_[position] = value;
            cancels_[position] = action.cancel;
            const auto tile = position / tile_width;
            dirty_[tile] = dirty_[tile] || previous == lower_[tile];
        } else if (value == previous && cancels_[position] >= 0
                && action.tie() < previous_key(cancels_[position]).tie()) {
            cancels_[position] = action.cancel;
        }
    }

    template<class PreviousKey>
    void consume(std::size_t first, std::size_t last, std::span<const double> weights,
        std::span<const std::uint32_t> retreat_masks, std::span<const std::array<double, 2>> maximum_weights,
        const std::array<double, 2>& amplitude, const ReplacementActionKey& action, const PreviousKey& previous_key,
        std::size_t winner_offset = 0) {
        while (first < last) {
            const auto tile = first / tile_width;
            const auto offset = tile * tile_width;
            const auto end = std::min(last, offset + tile_width);
            const auto& maximum = maximum_weights[tile];
            const auto upper = std::max(maximum[0] * amplitude[0], maximum[1] * amplitude[1]);
            if (!defeats(first + winner_offset, end + winner_offset, upper)) {
                const auto mask = retreat_masks[tile] >> (first - offset);
                const auto finish = [&](std::size_t position, double score) {
                    consider(position + winner_offset, score, action, previous_key);
                };
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
                if (end - first >= 8 && __builtin_cpu_supports("avx512f")) {
                    consume_avx512(first, end, weights.data(), winner_offset, mask, amplitude, finish);
                } else
#endif
                {
                    for (auto pos = first; pos < end; ++pos) {
                        finish(pos, weights[pos] * amplitude[(mask >> (pos - first)) & 1U]);
                    }
                }
            }
            first = end;
        }
    }

    std::span<const double> scores() const { return scores_; }
    std::span<const std::int32_t> cancels() const { return cancels_; }

private:
    double lower(std::size_t tile) {
        if (dirty_[tile]) {
            const auto end = scores_.begin() + std::min(scores_.size(), (tile + 1) * tile_width);
            lower_[tile] = *std::min_element(scores_.begin() + tile * tile_width, end);
            dirty_[tile] = false;
        }
        return lower_[tile];
    }

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    template<class Finish>
    __attribute__((target("avx512f")))
    void consume_avx512(std::size_t first, std::size_t end, const double* weights, std::size_t winner_offset, std::uint32_t kinds,
        const std::array<double, 2>& amplitude, const Finish& finish) const {
        const auto chase = _mm512_set1_pd(amplitude[0]);
        const auto retreat = _mm512_set1_pd(amplitude[1]);
        const auto penalty = _mm512_set1_pd(penalty_);
        auto pos = first;
        for (; pos + 8 <= end; pos += 8) {
            const auto mask = static_cast<__mmask8>(kinds >> (pos - first));
            const auto scale = _mm512_mask_blend_pd(mask, chase, retreat);
            const auto values = _mm512_mul_pd(_mm512_loadu_pd(weights + pos), scale);
            auto hits = static_cast<unsigned>(_mm512_cmp_pd_mask(values, _mm512_loadu_pd(scores_.data() + winner_offset + pos), _CMP_GE_OQ)
                & _mm512_cmp_pd_mask(values, penalty, _CMP_GT_OQ));
            if (!hits) continue;
            alignas(64) double products[8];
            _mm512_store_pd(products, values);
            while (hits) {
                const auto lane = std::countr_zero(hits);
                finish(pos + lane, products[lane]);
                hits &= hits - 1;
            }
        }
        for (; pos < end; ++pos) {
            finish(pos, weights[pos] * amplitude[(kinds >> (pos - first)) & 1U]);
        }
    }
#endif

    double penalty_ = 0.0;
    std::vector<double> scores_, lower_;
    std::vector<std::int32_t> cancels_;
    std::vector<bool> dirty_;
};

}  // namespace algobench::bbo_sweep
