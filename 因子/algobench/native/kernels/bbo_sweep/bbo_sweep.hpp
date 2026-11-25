#pragma once

#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <exception>
#include <limits>
#include <memory>
#include <numeric>
#include <span>
#include <stdexcept>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

namespace algobench::bbo_sweep {

struct QuoteWindow {
    std::size_t first, last;
};

inline std::int64_t window_start(std::int64_t time, std::int64_t lookback) {
    return time < INT64_MIN + lookback ? INT64_MIN : time - lookback;
}

// Visit closed wall-clock windows in one pass over the sorted quote axis.
// Unsorted actions are visited in timestamp order and reported by original rank.
template<class Consume>
void linear_windows_v1(std::span<const std::int64_t> quotes, std::span<const std::int64_t> actions,
    std::int64_t lookback, const Consume& consume) {
    std::size_t first = 0, last = 0;
    const auto visit = [&](std::size_t rank) {
        const auto time = actions[rank];
        const auto lower = window_start(time, lookback);
        while (last < quotes.size() && quotes[last] <= time) ++last;
        while (first < last && quotes[first] < lower) ++first;
        consume(rank, QuoteWindow{first, last});
    };
    if (std::is_sorted(actions.begin(), actions.end())) {
        for (std::size_t rank = 0; rank < actions.size(); ++rank) visit(rank);
        return;
    }
    std::vector<std::size_t> order(actions.size());
    std::iota(order.begin(), order.end(), 0);
    std::sort(order.begin(), order.end(), [&](auto a, auto b) { return actions[a] < actions[b]; });
    for (auto rank : order) visit(rank);
}

template<class Value, class Better>
class WindowExtremum {
public:
    WindowExtremum(std::span<const Value> values, Better better) : values_(values), better_(better) {}

    Value advance(QuoteWindow window) {
        if (next_ < window.first) next_ = window.first;
        while (!positions_.empty() && positions_.front() < window.first) positions_.pop_front();
        for (; next_ < window.last; ++next_) {
            while (!positions_.empty() && better_(values_[next_], values_[positions_.back()])) positions_.pop_back();
            positions_.push_back(next_);
        }
        return values_[positions_.front()];
    }

private:
    std::span<const Value> values_;
    Better better_;
    std::size_t next_ = 0;
    std::deque<std::size_t> positions_;
};

inline constexpr std::size_t tile_width = 32;

struct AmplitudeBounds {
    std::array<double, 2> maximum{};
    std::array<double, 2> minimum{std::numeric_limits<double>::infinity(), std::numeric_limits<double>::infinity()};
    std::array<std::uint32_t, 2> positions{};

    void add(std::size_t lane, std::size_t kind, double weight) {
        positions[kind] |= std::uint32_t{1} << lane;
        maximum[kind] = std::max(maximum[kind], weight);
        minimum[kind] = std::min(minimum[kind], weight);
    }
};

struct IncumbentTile {
    double lower = std::numeric_limits<double>::infinity();
    std::uint32_t occupied = 0;

    // Call on first insertion and any update that can lower the bound.
    // Monotone score improvements may leave the cached lower bound in place.
    void insert(std::size_t lane, double score) {
        occupied |= std::uint32_t{1} << lane;
        lower = std::min(lower, std::isfinite(score) && score > 0.0 ? score : 0.0);
    }

    bool defeats(std::uint32_t positions, double upper) const {
        return (positions & occupied) == positions && upper < lower;
    }
};

// The caller supplies a rounded upper bound for every candidate product in
// the slice. Quotes excluded by later eligibility checks may be included.
template<class LowerBound>
bool defeats_window_v1(QuoteWindow window, double upper, const LowerBound& lower_bound) {
    while (window.first < window.last) {
        const auto tile = window.first / tile_width;
        const auto next = std::min((tile + 1) * tile_width, window.last);
        const auto first_lane = window.first % tile_width;
        const auto last_lane = next - tile * tile_width;
        const auto wanted = (UINT32_MAX << first_lane) & (UINT32_MAX >> (tile_width - last_lane));
        const auto* existing = lower_bound(tile);
        if (!existing || !existing->defeats(wanted, upper)) return false;
        window.first = next;
    }
    return true;
}

// Preserve rank even when skipping products. When raw support is requested,
// callers can count it by mask if the lower product is above the threshold.
inline int supported_tile_count_v1(std::uint32_t positions, double minimum, double maximum,
    double amplitude, double penalty) {
    if (maximum * amplitude <= penalty) return 0;
    if (minimum * amplitude > penalty) return std::popcount(positions);
    return -1;
}

struct CsrEdge {
    double score;
    std::int32_t right, source;
};
static_assert(sizeof(CsrEdge) == 16 && offsetof(CsrEdge, right) == 8);

struct Component {
    std::vector<std::int32_t> left;
    std::int32_t right_count = 0;
};

struct ComponentCsr {
    std::vector<std::int64_t> offsets;
    std::unique_ptr<CsrEdge[]> edges;
    std::vector<Component> components;
    bool whole_dense = false;
};

struct Endpoint {
    std::int32_t left, right;
};

inline std::int32_t root(std::span<std::int32_t> parent, std::int32_t node) {
    while (parent[node] != node) {
        parent[node] = parent[parent[node]];
        node = parent[node];
    }
    return node;
}

// Rank order is the order of the two input axes. A negative left endpoint
// marks an edge belonging to a different independent graph.
template<class Endpoints, class Score>
ComponentCsr component_csr_v1(std::int32_t left_count, std::int32_t right_count, std::int32_t source_count,
    double penalty, const Endpoints& endpoints, const Score& score) {
    if (left_count < 0 || right_count < 0 || left_count > INT32_MAX - right_count || source_count < 0
        || !std::isfinite(penalty) || penalty < 0.0) {
        throw std::invalid_argument("invalid BBO CSR axes or penalty");
    }
    const auto nodes = left_count + right_count;
    ComponentCsr result;
    result.offsets.resize(static_cast<std::size_t>(left_count) + 1);
    std::vector<std::int32_t> parent(nodes), right_rank(right_count, -1);
    std::iota(parent.begin(), parent.end(), 0);
    auto& offsets = result.offsets;
    std::int32_t edge_count = 0, active_left = 0, active_right = 0;
    for (std::int32_t source = 0; source < source_count; ++source) {
        const auto [left, right] = endpoints(source);
        if (left < 0) continue;
        if (left >= left_count || right < 0 || right >= right_count) {
            throw std::invalid_argument("BBO CSR edge outside its axes");
        }
        active_left += offsets[left + 1]++ == 0;
        active_right += right_rank[right] == -1;
        right_rank[right] = 0;
        ++edge_count;
        const auto a = root(parent, left), b = root(parent, left_count + right);
        parent[std::max(a, b)] = std::min(a, b);
    }
    if (!edge_count) return result;
    result.whole_dense = active_left <= 256 && active_right <= 256;
    std::vector<std::int32_t> component_rank(result.whole_dense ? 1 : left_count, -1);
    for (std::int32_t node = 0; node < nodes; ++node) {
        const bool left = node < left_count;
        if (left ? offsets[node + 1] == 0 : right_rank[node - left_count] < 0) continue;
        auto& rank = component_rank[result.whole_dense ? 0 : root(parent, node)];
        if (rank < 0) {
            rank = static_cast<std::int32_t>(result.components.size());
            result.components.emplace_back();
        }
        auto& component = result.components[rank];
        if (left) component.left.push_back(node);
        else right_rank[node - left_count] = component.right_count++;
    }
    std::partial_sum(offsets.begin(), offsets.end(), offsets.begin());
    std::vector<std::int64_t> next(offsets.begin(), offsets.end() - 1);
    std::vector<bool> ordered(left_count, true);
    result.edges = std::make_unique_for_overwrite<CsrEdge[]>(edge_count);
    for (std::int32_t source = 0; source < source_count; ++source) {
        const auto [left, right] = endpoints(source);
        if (left < 0) continue;
        const auto value = score(source);
        if (!(std::isfinite(value) && value > penalty)) throw std::invalid_argument("invalid positive BBO edge");
        const auto position = next[left]++;
        const auto column = right_rank[right];
        if (position > offsets[left] && result.edges[position - 1].right >= column) ordered[left] = false;
        result.edges[position] = {value, column, source};
    }
    for (std::int32_t row = 0; row < left_count; ++row) {
        if (ordered[row]) continue;
        const auto begin = result.edges.get() + offsets[row], end = result.edges.get() + offsets[row + 1];
        std::sort(begin, end, [](const auto& a, const auto& b) { return a.right < b.right; });
        if (std::adjacent_find(begin, end, [](const auto& a, const auto& b) { return a.right == b.right; }) != end) {
            throw std::invalid_argument("BBO CSR requires unique edges");
        }
    }
    return result;
}

namespace detail {

inline constexpr int csr_max_workers = 16;

template<class Task>
void run_csr_workers(int workers, const Task& task) {
    std::array<std::exception_ptr, csr_max_workers> errors;
    const auto run = [&](int worker) {
        try {
            task(worker);
        } catch (...) {
            errors[worker] = std::current_exception();
        }
    };
    {
        std::array<std::jthread, csr_max_workers - 1> threads;
        for (int worker = 1; worker < workers; ++worker) threads[worker - 1] = std::jthread(run, worker);
        run(0);
    }
    for (int worker = 0; worker < workers; ++worker) {
        if (errors[worker]) std::rethrow_exception(errors[worker]);
    }
}

template<class Endpoints, class Visit>
void visit_csr_sources(const Endpoints& endpoints, std::int32_t first, std::int32_t last, const Visit& visit) {
    if constexpr (requires { endpoints.visit_range(first, last, visit); }) {
        endpoints.visit_range(first, last, visit);
    } else {
        for (auto source = first; source < last; ++source) visit(source, endpoints(source));
    }
}

struct CsrRowSlice {
    static constexpr std::int32_t empty = -1, unordered = -2;
    std::int32_t next = 0;  // Initially a count, then the shard's write cursor.
    std::int32_t last_column = empty;
};

template<bool Sparse>
struct CsrShard;

template<>
struct CsrShard<false> {
    std::vector<CsrRowSlice> rows;
    std::vector<std::int32_t> parent;

    void init(std::int32_t left_count, std::int32_t nodes) {
        rows.resize(left_count);
        parent.resize(nodes);
        std::iota(parent.begin(), parent.end(), 0);
    }

    std::int32_t node_root(std::int32_t node) { return root(parent, node); }
    const CsrRowSlice* find_row(std::int32_t row) const { return &rows[row]; }

    template<class Visit>
    void visit_rows(const Visit& visit) {
        for (std::size_t row = 0; row < rows.size(); ++row) {
            if (rows[row].next) visit(row, rows[row]);
        }
    }

    template<class Visit>
    void visit_links(const Visit& visit) const {
        for (std::size_t node = 0; node < parent.size(); ++node) {
            if (parent[node] != static_cast<std::int32_t>(node)) visit(node, parent[node]);
        }
    }
};

template<>
struct CsrShard<true> {
    std::unordered_map<std::int32_t, CsrRowSlice> rows;
    std::unordered_map<std::int32_t, std::int32_t> parent;

    void init(std::int32_t, std::int32_t) {}

    std::int32_t node_root(std::int32_t node) {
        auto link = parent.try_emplace(node, node).first;
        while (link->second != link->first) {
            link->second = parent.find(link->second)->second;
            link = parent.find(link->second);
        }
        return link->first;
    }

    const CsrRowSlice* find_row(std::int32_t row) const {
        const auto found = rows.find(row);
        return found == rows.end() ? nullptr : &found->second;
    }

    template<class Visit>
    void visit_rows(const Visit& visit) {
        for (auto& [row, slice] : rows) visit(row, slice);
    }

    template<class Visit>
    void visit_links(const Visit& visit) const {
        for (const auto& [node, link] : parent) {
            if (node != link) visit(node, link);
        }
    }
};

template<bool Sparse>
void sort_csr_rows(ComponentCsr& csr, std::span<const CsrShard<Sparse>> shards, int workers) {
    const auto& offsets = csr.offsets;
    const auto left_count = static_cast<std::int32_t>(offsets.size() - 1);
    const auto target = 1 + (offsets.back() + left_count) / (workers * 8);
    std::vector<std::int32_t> bounds{0};
    for (std::int32_t row = 1; row < left_count; ++row) {
        const auto first = bounds.back();
        if (offsets[row] - offsets[first] + (row - first) >= target) bounds.push_back(row);
    }
    bounds.push_back(left_count);
    const auto ordered = [&](std::int32_t row, const CsrEdge* edges) {
        const auto begin = offsets[row];
        auto first = begin;
        for (const auto& shard : shards) {
            const auto* slice = shard.find_row(row);
            if (!slice || slice->last_column == CsrRowSlice::empty) continue;
            if (slice->last_column == CsrRowSlice::unordered
                || (first > begin && edges[first - 1].right >= edges[first].right)) return false;
            first = slice->next;
        }
        return true;
    };
    std::atomic<std::size_t> next_chunk{0};
    run_csr_workers(std::min(workers, static_cast<int>(bounds.size() - 1)), [&](int) {
        auto* edges = csr.edges.get();
        for (auto chunk = next_chunk.fetch_add(1, std::memory_order_relaxed); chunk < bounds.size() - 1;
             chunk = next_chunk.fetch_add(1, std::memory_order_relaxed)) {
            for (auto row = bounds[chunk]; row < bounds[chunk + 1]; ++row) {
                if (offsets[row + 1] - offsets[row] < 2 || ordered(row, edges)) continue;
                const auto begin = edges + offsets[row], end = edges + offsets[row + 1];
                std::sort(begin, end, [](const auto& a, const auto& b) { return a.right < b.right; });
                if (std::adjacent_find(begin, end, [](const auto& a, const auto& b) { return a.right == b.right; }) != end) {
                    throw std::invalid_argument("BBO CSR requires unique edges");
                }
            }
        }
    });
}

template<bool Sparse, class Endpoints, class Score>
ComponentCsr build_parallel_csr(std::int32_t left_count, std::int32_t right_count, std::int32_t source_count,
    double penalty, const Endpoints& endpoints, const Score& score, int workers) {
    const auto nodes = left_count + right_count;
    std::vector<CsrShard<Sparse>> shards(workers);
    const auto visit_shard = [&](int worker, const auto& visit) {
        const auto boundary = [&](int rank) {
            return static_cast<std::int32_t>(static_cast<std::int64_t>(source_count) * rank / workers);
        };
        visit_csr_sources(endpoints, boundary(worker), boundary(worker + 1), visit);
    };
    run_csr_workers(workers, [&](int worker) {
        auto& shard = shards[worker];
        shard.init(left_count, nodes);
        visit_shard(worker, [&](auto, const auto& endpoint) {
            const auto [left, right] = endpoint;
            if (left < 0) return;
            if (left >= left_count || right < 0 || right >= right_count) {
                throw std::invalid_argument("BBO CSR edge outside its axes");
            }
            ++shard.rows[left].next;
            const auto a = shard.node_root(left), b = shard.node_root(left_count + right);
            shard.parent[std::max(a, b)] = std::min(a, b);
        });
    });

    ComponentCsr result;
    auto& offsets = result.offsets;
    offsets.resize(static_cast<std::size_t>(left_count) + 1);
    for (auto& shard : shards) {
        shard.visit_rows([&](auto row, const auto& slice) { offsets[row + 1] += slice.next; });
    }
    const auto edge_count = std::accumulate(offsets.begin(), offsets.end(), std::int64_t{0});
    if (!edge_count) return result;

    std::vector<std::int32_t> right_rank(right_count, -1);
    {
        std::vector<std::int32_t> parent(nodes);
        std::iota(parent.begin(), parent.end(), 0);
        for (auto& shard : shards) {
            shard.visit_links([&](std::int32_t node, std::int32_t link) {
                const auto a = root(parent, node), b = root(parent, link);
                parent[std::max(a, b)] = std::min(a, b);
            });
            decltype(shard.parent){}.swap(shard.parent);
        }
        // Every active right has a strictly smaller left ancestor. Its link
        // doubles as an activity flag, including after forests are merged.
        std::int32_t active_left = 0, active_right = 0;
        for (std::int32_t row = 0; row < left_count; ++row) active_left += offsets[row + 1] != 0;
        for (std::int32_t right = 0; right < right_count; ++right) {
            if (parent[left_count + right] == left_count + right) continue;
            right_rank[right] = 0;
            ++active_right;
        }
        result.whole_dense = active_left <= 256 && active_right <= 256;
        std::vector<std::int32_t> component_rank(result.whole_dense ? 1 : left_count, -1);
        for (std::int32_t node = 0; node < nodes; ++node) {
            const bool left = node < left_count;
            if (left ? offsets[node + 1] == 0 : right_rank[node - left_count] < 0) continue;
            auto& rank = component_rank[result.whole_dense ? 0 : root(parent, node)];
            if (rank < 0) {
                rank = static_cast<std::int32_t>(result.components.size());
                result.components.emplace_back();
            }
            auto& component = result.components[rank];
            if (left) component.left.push_back(node);
            else right_rank[node - left_count] = component.right_count++;
        }
    }

    std::partial_sum(offsets.begin(), offsets.end(), offsets.begin());
    for (auto& shard : shards) {
        shard.visit_rows([&](auto row, auto& slice) {
            const auto count = std::exchange(slice.next, static_cast<std::int32_t>(offsets[row]));
            offsets[row] += count;
        });
    }
    // Advancing the per-row cursor to its end leaves a shifted copy of CSR offsets.
    std::move_backward(offsets.begin(), offsets.end() - 1, offsets.end());
    offsets.front() = 0;
    result.edges = std::make_unique_for_overwrite<CsrEdge[]>(edge_count);
    run_csr_workers(workers, [&](int worker) {
        auto& rows = shards[worker].rows;
        auto* edges = result.edges.get();
        visit_shard(worker, [&](auto source, const auto& endpoint) {
            const auto [left, right] = endpoint;
            if (left < 0) return;
            const auto value = score(source);
            if (!(std::isfinite(value) && value > penalty)) throw std::invalid_argument("invalid positive BBO edge");
            auto& slice = rows[left];
            const auto column = right_rank[right];
            if (slice.last_column != CsrRowSlice::unordered) {
                slice.last_column = slice.last_column < column ? column : CsrRowSlice::unordered;
            }
            edges[slice.next++] = {value, column, source};
        });
    });
    sort_csr_rows<Sparse>(result, shards, workers);
    return result;
}

}  // namespace detail

// Callbacks must be deterministic and safe for concurrent const calls. An
// endpoint provider can also implement visit_range(first, last, visit). It must
// visit each retained source in [first, last) exactly once, in increasing order,
// and report the same endpoints as operator(). It may omit negative-left sources.
// Score is called only for retained sources. Workers includes the calling thread.
template<class Endpoints, class Score>
ComponentCsr component_csr_parallel_v1(std::int32_t left_count, std::int32_t right_count, std::int32_t source_count,
    double penalty, const Endpoints& endpoints, const Score& score, int workers = 1) {
    if (workers <= 1 || source_count < 262'144) {
        return component_csr_v1(left_count, right_count, source_count, penalty, endpoints, score);
    }
    if (left_count < 0 || right_count < 0 || left_count > INT32_MAX - right_count
        || !std::isfinite(penalty) || penalty < 0.0) {
        throw std::invalid_argument("invalid BBO CSR axes or penalty");
    }
    workers = std::min(workers, detail::csr_max_workers);
    constexpr std::uint64_t dense_budget = 64 * 1024 * 1024;
    const auto dense_bytes = workers * (sizeof(detail::CsrRowSlice) * static_cast<std::uint64_t>(left_count)
        + sizeof(std::int32_t) * static_cast<std::uint64_t>(left_count + right_count));
    if (left_count <= 262'144 && dense_bytes <= dense_budget) {
        return detail::build_parallel_csr<false>(left_count, right_count, source_count, penalty, endpoints, score, workers);
    }
    return detail::build_parallel_csr<true>(left_count, right_count, source_count, penalty, endpoints, score, workers);
}

}  // namespace algobench::bbo_sweep
