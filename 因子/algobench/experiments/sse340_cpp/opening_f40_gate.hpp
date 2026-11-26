#pragma once

#include "opening_f40.hpp"

#include <bit>
#include <cmath>
#include <limits>

namespace sse340::f40_detail {

struct F40GateBounds {
    double first_sequence = INFINITY, last_sequence = -INFINITY;
    double low_price = INFINITY, high_price = -INFINITY;

    void include(const F40GateBounds& other) {
        first_sequence = std::min(first_sequence, other.first_sequence);
        last_sequence = std::max(last_sequence, other.last_sequence);
        low_price = std::min(low_price, other.low_price);
        high_price = std::max(high_price, other.high_price);
    }
};

// 复用沪市定参的区间上界。只有整个区间不可能通过门限时才剪枝。
// 混合叶块按时间窗里的全部位置计入。
class F40GateIndex {
public:
    static constexpr std::size_t block_size = 64;

    template<class Projection>
    F40GateIndex(std::size_t size, const Projection& project)
        : leaves_(std::bit_ceil((size + block_size - 1) / block_size)), bounds_(2 * leaves_) {
        for (std::size_t i = 0; i < size; ++i) {
            const auto [sequence, price] = project(i);
            bounds_[leaves_ + i / block_size].include({sequence, sequence, price, price});
        }
        for (auto i = leaves_ - 1; i != 0; --i) {
            bounds_[i] = bounds_[2 * i];
            bounds_[i].include(bounds_[2 * i + 1]);
        }
    }

    Integer upper_count(std::size_t first, std::size_t last, double sequence, double price,
        const F40CandidateOptions& options) const {
        return count(1, 0, leaves_ * block_size, first, last, Gate{sequence, price, options});
    }

    std::pair<std::size_t, std::size_t> clip(std::size_t first, std::size_t last, double sequence, double price,
        const F40CandidateOptions& options) const {
        const Gate gate{sequence, price, options};
        const auto left = endpoint<false>(1, 0, leaves_ * block_size, first, last, gate);
        if (left == missing) return {first, first};
        const auto right = endpoint<true>(1, 0, leaves_ * block_size, left, last, gate);
        return {left, right + 1};
    }

private:
    struct Gate {
        double sequence, price;
        const F40CandidateOptions& options;

        double ticks(double level) const { return std::abs(level - price) / options.raw_units_per_tick; }

        bool possible(const F40GateBounds& b) const {
            return b.low_price <= b.high_price && b.last_sequence - sequence > 0
                && b.first_sequence - sequence <= static_cast<double>(options.maximum_event_gap)
                && ticks(std::clamp(price, b.low_price, b.high_price)) <= options.maximum_price_gap;
        }

        bool entire(const F40GateBounds& b) const {
            return b.first_sequence - sequence > 0
                && b.last_sequence - sequence <= static_cast<double>(options.maximum_event_gap)
                && std::max(ticks(b.low_price), ticks(b.high_price)) <= options.maximum_price_gap;
        }
    };
    static constexpr auto missing = std::numeric_limits<std::size_t>::max();

    Integer count(std::size_t node, std::size_t begin, std::size_t end,
        std::size_t first, std::size_t last, const Gate& gate) const {
        if (end <= first || last <= begin || !gate.possible(bounds_[node])) return 0;
        if (node >= leaves_ || gate.entire(bounds_[node])) return std::min(end, last) - std::max(begin, first);
        const auto mid = begin + (end - begin) / 2;
        return count(2 * node, begin, mid, first, last, gate) + count(2 * node + 1, mid, end, first, last, gate);
    }

    template<bool Reverse>
    std::size_t endpoint(std::size_t node, std::size_t begin, std::size_t end,
        std::size_t first, std::size_t last, const Gate& gate) const {
        if (end <= first || last <= begin || !gate.possible(bounds_[node])) return missing;
        if (node >= leaves_ || gate.entire(bounds_[node]))
            return Reverse ? std::min(end, last) - 1 : std::max(begin, first);
        const auto mid = begin + (end - begin) / 2;
        const auto preferred = Reverse ? endpoint<Reverse>(2 * node + 1, mid, end, first, last, gate)
                                       : endpoint<Reverse>(2 * node, begin, mid, first, last, gate);
        if (preferred != missing) return preferred;
        return Reverse ? endpoint<Reverse>(2 * node, begin, mid, first, last, gate)
                       : endpoint<Reverse>(2 * node + 1, mid, end, first, last, gate);
    }

    std::size_t leaves_;
    std::vector<F40GateBounds> bounds_;
};

}  // namespace sse340::f40_detail
