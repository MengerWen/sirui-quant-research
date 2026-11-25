#pragma once

#include <bit>
#include <compare>
#include <cstdint>
#include <mutex>
#include <vector>

namespace s4a {

struct Edge {
    std::uint64_t score;
    std::int32_t stock, factor, quote, replacement, cancel;
    auto operator<=>(const Edge&) const = default;
};

// Only the instrumented test DSOs include this header in opening_candidates.cpp.
inline std::vector<Edge>* audit = nullptr;
inline std::int32_t audit_stock = 0;
inline std::mutex audit_mutex;

template<class Graph>
void capture_graph(std::int64_t factor, const Graph& graph) {
    if (!audit) return;
    std::lock_guard lock(audit_mutex);
    audit->reserve(audit->size() + graph.count);
    for (std::int64_t i = 0; i < graph.count; ++i) {
        audit->push_back({std::bit_cast<std::uint64_t>(graph.score(i)), audit_stock, static_cast<std::int32_t>(factor),
            static_cast<std::int32_t>(graph.event_position(i)), static_cast<std::int32_t>(graph.replacement_position(i)),
            static_cast<std::int32_t>(graph.cancel_position(i))});
    }
}

}  // namespace s4a
