#pragma once

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstdint>
#include <limits>
#include <span>
#include <vector>

namespace algobench::response_pruning {

struct TriggerAxis {
    std::span<const std::int64_t> offsets, ids;

    std::span<const std::int64_t> at(std::int32_t event) const {
        return ids.subspan(offsets[event], offsets[event + 1] - offsets[event]);
    }

    bool contains(std::int32_t event, std::int64_t id) const {
        if (event < 0) return false;
        const auto triggers = at(event);
        return std::find(triggers.begin(), triggers.end(), id) != triggers.end();
    }
};

struct ExcludedTriggers {
    std::int64_t first, second;
    bool two;
};

class ExclusionIndexV1 {
    // For each trigger on the maximum, retain the best event without it.
    // Repeat once for the triggers on each of those alternatives.
    using Summary = std::array<std::int32_t, 7>;
    static constexpr std::int32_t block_size = 32;

public:
    static std::uint64_t storage_bytes(std::int32_t events) {
        const auto blocks = blocks_for(events);
        return blocks * static_cast<std::uint64_t>(std::bit_width(blocks)) * sizeof(Summary);
    }

    ExclusionIndexV1(TriggerAxis triggers, std::span<const double> scores)
        : triggers_(triggers), scores_(scores), blocks_(blocks_for(scores.size())),
          table_(blocks_ * std::bit_width(blocks_)) {
        for (std::uint32_t block = 0; block < blocks_; ++block) {
            std::array<std::int32_t, block_size> events_in_block;
            const auto first = static_cast<std::int32_t>(block * block_size);
            const auto count = std::min(block_size, static_cast<std::int32_t>(scores_.size()) - first);
            for (std::int32_t i = 0; i < count; ++i) events_in_block[i] = first + i;
            entry(0, block) = summarize({events_in_block.data(), static_cast<std::size_t>(count)});
        }
        for (std::uint32_t level = 1; level < static_cast<std::uint32_t>(std::bit_width(blocks_)); ++level) {
            const auto half = 1U << (level - 1);
            for (std::uint32_t block = 0; block + 2 * half <= blocks_; ++block) {
                std::array<std::int32_t, 2 * Summary{}.size()> merged;
                const auto& left = entry(level - 1, block);
                const auto& right = entry(level - 1, block + half);
                std::copy(right.begin(), right.end(), std::copy(left.begin(), left.end(), merged.begin()));
                entry(level, block) = summarize(merged);
            }
        }
    }

    // Half-open event interval. The trigger axis has at most two IDs per event.
    std::int32_t query(std::int32_t left, std::int32_t right, ExcludedTriggers ids) const {
        if (right <= left) return -1;
        const auto full_left = left / block_size + (left % block_size != 0);
        const auto full_right = right / block_size;
        std::int32_t best = -1;
        const auto consider = [&](std::int32_t event) {
            if (better(event, best) && allowed(event, ids)) best = event;
        };
        if (full_left < full_right) {
            const auto level = std::bit_width(static_cast<std::uint32_t>(full_right - full_left)) - 1;
            best = summary_max(entry(level, full_left), ids);
            const auto other = full_right - (1U << level);
            if (other != static_cast<std::uint32_t>(full_left)) {
                const auto event = summary_max(entry(level, other), ids);
                if (better(event, best)) best = event;
            }
        }
        const auto head_end = static_cast<std::int32_t>(
            std::min<std::int64_t>(right, static_cast<std::int64_t>(full_left) * block_size));
        for (auto event = left; event < head_end; ++event) consider(event);
        for (auto event = std::max(head_end, full_right * block_size); event < right; ++event) consider(event);
        return best;
    }

private:
    std::int32_t summary_max(const Summary& summary, ExcludedTriggers ids) const {
        const auto top = summary[0];
        if (top < 0) return -1;
        const auto excludes = [&](auto id) { return id == ids.first || (ids.two && id == ids.second); };
        std::size_t branch = 1;
        for (const auto first : triggers_.at(top)) {
            if (excludes(first)) {
                const auto next = summary[branch];
                if (!ids.two || next < 0) return next;
                const auto remaining = first == ids.first ? ids.second : ids.first;
                for (const auto second : triggers_.at(next)) {
                    ++branch;
                    if (second == remaining) return summary[branch];
                }
                return next;
            }
            branch += 3;
        }
        return top;
    }

    static std::uint32_t blocks_for(std::int32_t events) {
        return events / block_size + (events % block_size != 0);
    }

    bool better(std::int32_t event, std::int32_t best) const {
        if (event < 0) return false;
        const auto value = scores_[event];
        return best < 0 ? value > 0.0
            : value > scores_[best] || (value == scores_[best] && event > best);
    }

    bool allowed(std::int32_t event, ExcludedTriggers ids) const {
        for (const auto id : triggers_.at(event)) {
            if (id == ids.first || (ids.two && id == ids.second)) return false;
        }
        return true;
    }

    Summary summarize(std::span<const std::int32_t> events) const {
        Summary result;
        result.fill(-1);
        for (const auto event : events) {
            if (better(event, result[0])) result[0] = event;
        }
        if (result[0] < 0) return result;
        std::size_t branch = 1;
        for (const auto first : triggers_.at(result[0])) {
            auto& next = result[branch];
            for (const auto event : events) {
                if (better(event, next) && allowed(event, {first, 0, false})) next = event;
            }
            if (next >= 0) {
                auto leaf = branch + 1;
                for (const auto second : triggers_.at(next)) {
                    auto& last = result[leaf++];
                    for (const auto event : events) {
                        if (better(event, last) && allowed(event, {first, second, true})) last = event;
                    }
                }
            }
            branch += 3;
        }
        return result;
    }

    const Summary& entry(std::uint32_t level, std::uint32_t block) const {
        return table_[level * blocks_ + block];
    }
    Summary& entry(std::uint32_t level, std::uint32_t block) {
        return table_[level * blocks_ + block];
    }

    TriggerAxis triggers_;
    std::span<const double> scores_;
    std::uint32_t blocks_;
    std::vector<Summary> table_;
};

// Every eligible event has strength <= min(1, weighted_max / min_weight).
// Use outward rounding for the stored product, division, and final bound.
inline double weighted_decay_upper_v1(double weighted_max, double min_weight, double window_decay) {
    constexpr auto infinity = std::numeric_limits<double>::infinity();
    const auto strength = weighted_max >= min_weight ? 1.0
        : std::min(1.0, std::nextafter(std::nextafter(weighted_max, infinity) / min_weight, infinity));
    return std::min(1.0, std::nextafter(strength * window_decay, infinity));
}

struct ImpactChoiceV1 {
    double value = -std::numeric_limits<double>::infinity();
    std::int64_t sequence = -1, kind = -1;

    void consider(double score, std::int64_t shock, std::int64_t source) {
        if (value == -std::numeric_limits<double>::infinity() || score > value
            || (score == value && (shock > sequence || (shock == sequence && source > kind)))) {
            value = score;
            sequence = shock;
            kind = source;
        }
    }
};

}  // namespace algobench::response_pruning
