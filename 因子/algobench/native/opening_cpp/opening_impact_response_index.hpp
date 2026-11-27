#pragma once

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <span>
#include <stdexcept>
#include <utility>
#include <vector>

#if defined(__x86_64__) && defined(__GNUC__)
#include <immintrin.h>
#endif

namespace opening_cpp {

inline constexpr std::int32_t response_block = 32;

// Borrow one immutable strength lane. Queries use valid half-open ranges;
// only positive strengths participate and equal strengths prefer the latest rank.
class ResponseStrengthIndex {
public:
    explicit ResponseStrengthIndex(std::span<const double> scores)
        : scores_(checked_scores(scores)), blocks_((scores_.size() + response_block - 1) / response_block),
          masks_(scores.size()), positive_(blocks_), maxima_(blocks_ * std::bit_width(blocks_), -1) {
        for (std::uint32_t block = 0; block < blocks_; ++block) {
            const auto first = static_cast<std::int32_t>(block * response_block);
            const auto last = first + std::min(response_block, static_cast<std::int32_t>(scores.size()) - first);
            std::uint32_t mask = 0, positive = 0;
            // 每个前缀保留单调栈。等强度保留较晚位置，区间左端可直接清掉较早的位。
            for (auto i = first; i < last; ++i) {
                if (scores_[i] > 0.0) {
                    positive |= std::uint32_t{1} << (i - first);
                    while (mask) {
                        const auto top = std::bit_width(mask) - 1;
                        if (scores_[first + top] > scores_[i]) break;
                        mask ^= std::uint32_t{1} << top;
                    }
                    mask |= std::uint32_t{1} << (i - first);
                }
                masks_[i] = mask;
            }
            positive_[block] = positive;
            maxima_[block] = within_block(first, last);
        }
        const auto levels = static_cast<std::uint32_t>(std::bit_width(blocks_));
        for (std::uint32_t level = 1; level < levels; ++level) {
            const auto half = 1U << (level - 1);
            for (std::uint32_t begin = 0; begin + 2 * half <= blocks_; ++begin)
                maxima_[level * blocks_ + begin] = more(entry(level - 1, begin), entry(level - 1, begin + half));
        }
    }

    std::int32_t maximum(std::int32_t left, std::int32_t right) const {
        if (left == right) return -1;
        const auto first = static_cast<std::uint32_t>(left / response_block);
        const auto last = static_cast<std::uint32_t>((right - 1) / response_block);
        if (first == last) return within_block(left, right);
        const auto edges = more(within_block(left, (first + 1) * response_block),
            within_block(last * response_block, right));
        const auto blocks = last - first - 1;
        if (!blocks) return edges;
        const auto level = std::bit_width(blocks) - 1;
        return more(edges, more(entry(level, first + 1), entry(level, last - (1U << level))));
    }

    // block_start is aligned and last is within this block (exclusive).
    std::uint32_t positive_through(std::int32_t block_start, std::int32_t last) const {
        if (last == block_start) return 0;
        return positive_[block_start / response_block]
            & (~std::uint32_t{0} >> (response_block - (last - block_start)));
    }

private:
    static std::span<const double> checked_scores(std::span<const double> scores) {
        if (scores.size() > std::numeric_limits<std::int32_t>::max())
            throw std::length_error("opening response exceeds the 32-bit event axis");
        return scores;
    }

    std::int32_t more(std::int32_t a, std::int32_t b) const {
        if (a < 0) return b;
        if (b < 0) return a;
        return scores_[a] > scores_[b] || (scores_[a] == scores_[b] && a > b) ? a : b;
    }

    std::int32_t within_block(std::int32_t first, std::int32_t last) const {
        const auto offset = first % response_block;
        const auto mask = masks_[last - 1] & (~std::uint32_t{0} << offset);
        return mask ? first - offset + std::countr_zero(mask) : -1;
    }

    std::int32_t entry(std::uint32_t level, std::uint32_t block) const {
        return maxima_[level * blocks_ + block];
    }

    std::span<const double> scores_;
    std::size_t blocks_;
    std::vector<std::uint32_t> masks_;
    std::vector<std::uint32_t> positive_;
    std::vector<std::int32_t> maxima_;
};

// can_win receives the maximum-strength rank and latest rank of a nonempty
// range. Its bound must allow equal scores that could win on the caller's tie
// key. The visitor still checks trigger exclusions and computes the exact score.
template<class CanWin, class Visit>
void visit_response_candidates(const ResponseStrengthIndex& index, std::int32_t first,
    std::int32_t last, const CanWin& can_win, const Visit& visit) {
    if (first == last) return;
    const auto maximum = index.maximum(first, last);
    if (maximum < 0 || !can_win(maximum, last - 1)) return;
    if (last - first > response_block) {
        const auto middle = first + (last - first) / 2;
        const auto aligned = middle / response_block * response_block;
        const auto split = aligned > first ? aligned : middle;
        visit_response_candidates(index, split, last, can_win, visit);
        visit_response_candidates(index, first, split, can_win, visit);
        return;
    }
    while (first < last) {
        const auto block = (last - 1) / response_block * response_block;
        auto positive = index.positive_through(block, last)
            & (~std::uint32_t{0} << std::max(0, first - block));
        while (positive) {
            const auto lane = std::bit_width(positive) - 1;
            positive ^= std::uint32_t{1} << lane;
            visit(block + lane);
        }
        last = block;
    }
}

struct ResponseDecayGap {
    std::int64_t wall_us;
    std::uint64_t events;
};

// Causal Shanghai input requires shock_time <= action_time. The unsigned
// differences protect the full integer axis and preserve the conversion.
inline ResponseDecayGap response_causal_gap(std::int64_t shock_time, std::int64_t action_time,
    std::int64_t shock_sequence, std::int64_t action_sequence) {
    return {static_cast<std::int64_t>((static_cast<std::uint64_t>(action_time) - shock_time) / 1000),
        action_sequence > shock_sequence ? static_cast<std::uint64_t>(action_sequence) - shock_sequence - 1 : 0};
}

// Shenzhen response_time_value floors the signed duration to a microsecond
// before taking the absolute value. The caller checks both trading boundaries.
inline ResponseDecayGap response_symmetric_gap(std::int64_t shock_time, std::int64_t action_time,
    std::int64_t shock_sequence, std::int64_t action_sequence) {
    auto gap = response_causal_gap(std::min(shock_time, action_time), std::max(shock_time, action_time),
        std::min(shock_sequence, action_sequence), std::max(shock_sequence, action_sequence));
    if (action_time < shock_time) {
        const auto ns = static_cast<std::uint64_t>(shock_time) - action_time;
        gap.wall_us = -gap.wall_us - (ns % 1000 != 0);
    }
    return gap;
}

namespace response_detail {

#if defined(__x86_64__) && defined(__GNUC__)
[[gnu::target("avx2,no-fma,no-avx512f")]]
inline void combine_avx2(const double* wall, const double* event, double* output, std::size_t count) {
    for (std::size_t i = 0; i < count; i += 4) {
        const auto product = _mm256_mul_pd(_mm256_loadu_pd(wall + i), _mm256_loadu_pd(event + i));
        _mm256_storeu_pd(output + i, _mm256_sqrt_pd(product));
    }
}
#endif

}  // namespace response_detail

// Each worker owns its cache, bound to one parameter set. Keep scalar libm
// for pow/exp and preserve sqrt(wall * event), including subnormal products.
class ResponseWindow {
public:
    ResponseWindow(double wall_scale, double event_scale, double power)
        : wall_scale_(wall_scale), event_scale_(event_scale), power_(power) {
        for (const auto value : {wall_scale, event_scale, power})
            if (!(value > 0.0) || !std::isfinite(value))
                throw std::invalid_argument("invalid opening response scale");
    }

    double decay(ResponseDecayGap gap) {
        const auto [wall, event] = terms(gap);
        return std::sqrt(wall * event);
    }

    double decay_symmetric(std::int64_t shock_time, std::int64_t action_time,
        std::int64_t shock_sequence, std::int64_t action_sequence,
        std::int64_t boundary_start, std::int64_t boundary_end) {
        if (!(boundary_start <= shock_time && shock_time < boundary_end
              && boundary_start <= action_time && action_time < boundary_end)) return 0.0;
        return decay(response_symmetric_gap(shock_time, action_time, shock_sequence, action_sequence));
    }

    // Output must have room for every gap. Dispatch once and keep a scalar
    // tail, so a partial batch never reads beyond either input.
    void decay(std::span<const ResponseDecayGap> gaps, std::span<double> output) {
        std::size_t i = 0;
#if defined(__x86_64__) && defined(__GNUC__)
        if (__builtin_cpu_supports("avx2")) {
            constexpr std::size_t lanes = 32;
            std::array<double, lanes> wall, event;
            for (; gaps.size() - i >= 4;) {
                const auto count = std::min(lanes, (gaps.size() - i) / 4 * 4);
                for (std::size_t lane = 0; lane < count; ++lane) {
                    const auto [wall_term, event_term] = terms(gaps[i + lane]);
                    wall[lane] = wall_term;
                    event[lane] = event_term;
                }
                response_detail::combine_avx2(wall.data(), event.data(), output.data() + i, count);
                i += count;
            }
        }
#endif
        for (; i < gaps.size(); ++i) output[i] = decay(gaps[i]);
    }

private:
    struct AxisEntry {
        std::uint64_t gap{};
        double value = 1.0;  // The decay at a zero gap is exactly one.
    };
    using AxisCache = std::array<AxisEntry, 2048>;

    template<class Convert>
    double axis_decay(AxisCache& cache, std::uint64_t gap, double scale, const Convert& convert) const {
        auto& entry = cache[(gap * 0x9e3779b97f4a7c15ULL) >> 53];
        if (entry.gap != gap) {
            const double input = convert() / scale;
            entry = {gap, std::exp(-(power_ == 1.0 ? input : std::pow(input, power_)))};
        }
        return entry.value;
    }

    std::pair<double, double> terms(ResponseDecayGap gap) {
        const auto wall = axis_decay(wall_cache_, static_cast<std::uint64_t>(gap.wall_us), wall_scale_, [&] {
            auto seconds = gap.wall_us / 1'000'000;
            auto fraction = gap.wall_us % 1'000'000;
            if (fraction < 0) {
                --seconds;
                fraction += 1'000'000;
            }
            return std::abs(static_cast<double>(seconds) + static_cast<double>(fraction) / 1e6);
        });
        const auto event = axis_decay(event_cache_, gap.events, event_scale_,
            [&] { return static_cast<double>(gap.events); });
        return {wall, event};
    }

    double wall_scale_, event_scale_, power_;
    AxisCache wall_cache_{}, event_cache_{};
};

}  // namespace opening_cpp
