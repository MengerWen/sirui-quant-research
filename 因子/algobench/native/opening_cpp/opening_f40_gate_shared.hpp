#pragma once

#include <algorithm>
#include <bit>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <iterator>
#include <limits>
#include <stdexcept>
#include <utility>
#include <vector>

namespace opening_cpp {

// accepts must be true for a prefix of this random-access range.
template<class Iterator, class Predicate>
Iterator f40_prefix_end(Iterator first, Iterator last, const Predicate& accepts) {
    if (first == last || accepts(last[-1])) return last;
    const auto probe = first + std::min<std::iter_difference_t<Iterator>>(last - first, 4);
    const auto end = std::find_if_not(first, probe, accepts);
    return end == probe ? std::partition_point(end, last, accepts) : end;
}

// The hint is the previous time boundary on this same axis. Episode order
// need not be monotone. Equal timestamps belong before this boundary.
template<class Iterator, class Timestamp>
Iterator f40_time_bound(Iterator first, Iterator last, std::int64_t time, Iterator hint,
    const Timestamp& timestamp) {
    if (hint != first && timestamp(hint[-1]) > time) last = hint;
    else if (hint != last && timestamp(*hint) <= time) first = hint + 1;
    else return hint;
    return f40_prefix_end(first, last, [&](const auto& row) { return timestamp(row) <= time; });
}

// The caller supplies a timestamp-sorted axis and a nonnegative wall window.
// Apply the original rounded event difference only on a monotone sequence
// axis. On an unordered axis the block index or the scorer handles that gate.
template<class Iterator, class Options, class Timestamp, class Sequence>
std::pair<Iterator, Iterator> f40_time_event_window(Iterator first, Iterator last, std::int64_t end_time,
    double end_sequence, Iterator& time_hint, bool ordered_sequence, const Options& options,
    const Timestamp& timestamp, const Sequence& sequence) {
    first = time_hint = f40_time_bound(first, last, end_time, time_hint, timestamp);
    constexpr auto maximum = std::numeric_limits<std::int64_t>::max();
    const auto latest = end_time > maximum - options.wall_ns ? maximum : end_time + options.wall_ns;
    last = f40_prefix_end(first, last, [&](const auto& row) { return timestamp(row) <= latest; });
    if (ordered_sequence) {
        first = f40_prefix_end(first, last, [&](const auto& row) { return sequence(row) <= end_sequence; });
        last = f40_prefix_end(first, last, [&](const auto& row) {
            return static_cast<double>(sequence(row)) - end_sequence <= static_cast<double>(options.maximum_event_gap);
        });
    }
    return {first, last};
}

// The input starts after end_time. Price and quantity can only add
// nonnegative distance. Unordered sequences use the safe event lower bound 0.
template<class Iterator, class Options, class Timestamp, class Sequence>
Iterator f40_penalty_prefix_end(Iterator first, Iterator last, std::int64_t end_time,
    double end_sequence, bool ordered_sequence, double cutoff, const Options& options,
    const Timestamp& timestamp, const Sequence& sequence) {
    if (!std::isfinite(cutoff)) return last;
    return f40_prefix_end(first, last, [&](const auto& row) {
        const auto wall = static_cast<double>(static_cast<std::uint64_t>(timestamp(row)) - end_time) / 1e9;
        const auto gap = ordered_sequence ? static_cast<double>(sequence(row)) - end_sequence : 0.0;
        return 0.5 * (wall / options.wall_scale) + 0.5 * (gap / options.event_scale) <= cutoff;
    });
}

struct F40GateBounds {
    static constexpr auto inf = std::numeric_limits<double>::infinity();
    double first_sequence = inf, last_sequence = -inf;
    double low_price = inf, high_price = -inf;

    void include(const F40GateBounds& other) {
        first_sequence = std::min(first_sequence, other.first_sequence);
        last_sequence = std::max(last_sequence, other.last_sequence);
        low_price = std::min(low_price, other.low_price);
        high_price = std::max(high_price, other.high_price);
    }
};

// The axis is in scanner order. No sequence or price sorting is required.
// Mixed leaves contribute their whole intersection with the time window.
// Use the scorer's validated tick size and finite price and event limits.
class F40GateIndex {
public:
    static constexpr std::size_t block_size = 64;

    template<class Projection>
    F40GateIndex(std::size_t size, const Projection& project)
        : size_(size), leaves_(leaf_count(size)), bounds_(2 * leaves_) {
        for (std::size_t i = 0; i < size; ++i) {
            const auto [sequence, price] = project(i);
            const auto seq = static_cast<double>(sequence);
            const auto level = static_cast<double>(price);
            bounds_[leaves_ + i / block_size].include({seq, seq, level, level});
        }
        for (auto i = leaves_ - 1; i != 0; --i) {
            bounds_[i] = bounds_[2 * i];
            bounds_[i].include(bounds_[2 * i + 1]);
        }
    }

    template<class Options>
    std::size_t upper_count(std::size_t first, std::size_t last, double sequence, double price,
        const Options& options) const {
        last = std::min(last, size_);
        if (first >= last) return 0;
        return count(1, 0, leaves_ * block_size, first, last, make_gate(sequence, price, options));
    }

    template<class Options>
    std::pair<std::size_t, std::size_t> clip(std::size_t first, std::size_t last, double sequence,
        double price, const Options& options) const {
        last = std::min(last, size_);
        if (first >= last) return {first, first};
        const auto gate = make_gate(sequence, price, options);
        const auto left = endpoint<false>(1, 0, leaves_ * block_size, first, last, gate);
        if (left == missing) return {first, first};
        const auto right = endpoint<true>(1, 0, leaves_ * block_size, left, last, gate);
        return {left, right + 1};
    }

private:
    struct Gate {
        double sequence, price, event_limit, tick, price_limit;

        double ticks(double level) const { return std::abs(level - price) / tick; }

        bool possible(const F40GateBounds& b) const {
            return b.low_price <= b.high_price && b.last_sequence - sequence > 0
                && b.first_sequence - sequence <= event_limit
                && ticks(std::clamp(price, b.low_price, b.high_price)) <= price_limit;
        }

        bool entire(const F40GateBounds& b) const {
            return b.first_sequence - sequence > 0 && b.last_sequence - sequence <= event_limit
                && std::max(ticks(b.low_price), ticks(b.high_price)) <= price_limit;
        }
    };

    template<class Options>
    static Gate make_gate(double sequence, double price, const Options& options) {
        return {sequence, price, static_cast<double>(options.maximum_event_gap),
            static_cast<double>(options.raw_units_per_tick), options.maximum_price_gap};
    }

    static std::size_t leaf_count(std::size_t size) {
        constexpr auto maximum = std::numeric_limits<std::size_t>::max();
        if (size > maximum / 2) throw std::length_error("opening F40 gate axis is too large");
        return std::bit_ceil((size + block_size - 1) / block_size);
    }

    static constexpr auto missing = std::numeric_limits<std::size_t>::max();

    std::size_t count(std::size_t node, std::size_t begin, std::size_t end,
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

    std::size_t size_, leaves_;
    std::vector<F40GateBounds> bounds_;
};

// Admission only needs to count up to the first edge that exceeds the
// available bytes after fixed costs. Saturate before adding another row.
class F40EdgeUpperBound {
public:
    explicit F40EdgeUpperBound(std::uint64_t stop_at) : stop_at_(stop_at) {}

    bool add(std::uint64_t row_bound) {
        edges_ += std::min(row_bound, stop_at_ - edges_);
        return edges_ == stop_at_;
    }

    std::uint64_t edges() const { return edges_; }

private:
    std::uint64_t stop_at_, edges_{};
};

}  // namespace opening_cpp
