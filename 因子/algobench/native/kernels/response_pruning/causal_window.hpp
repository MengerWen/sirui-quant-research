#pragma once

#include <algorithm>
#include <cstdint>
#include <utility>

namespace algobench::response_pruning {

// Both projections must be nondecreasing over the range. Each predicate then
// combines two prefixes, so four independent bounds reduce to two searches.
template <class Iterator, class Timestamp, class Sequence>
std::pair<Iterator, Iterator> causal_window_v1(Iterator first, Iterator last,
    std::int64_t earliest, std::int64_t latest, std::int64_t submitted, std::int64_t terminal,
    Timestamp timestamp, Sequence sequence) {
    first = std::partition_point(first, last, [&](const auto& item) {
        return timestamp(item) < earliest || sequence(item) <= submitted;
    });
    last = std::partition_point(first, last, [&](const auto& item) {
        return timestamp(item) <= latest && sequence(item) < terminal;
    });
    return {first, last};
}

}  // namespace algobench::response_pruning
