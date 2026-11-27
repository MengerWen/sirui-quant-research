#include "opening_f40.hpp"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdlib>
#include <exception>
#include <iostream>
#include <memory>
#include <mutex>
#include <numeric>
#include <optional>
#include <stdexcept>
#include <syncstream>
#include <thread>
#include <tuple>

#ifdef SZSE344_OPENING_CANDIDATES
#include "../../native/kernels/f40_assignment/f40_assignment_v1.hpp"
#include "../../native/opening_cpp/opening_f40_gate_shared.hpp"
#include "../../native/opening_cpp/opening_f40_scan.hpp"
#include "../../native/opening_cpp/opening_matching_resources.hpp"
#endif

namespace szse344 {

std::vector<F40Episode> opening_f40_episodes(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, double maximum_seconds, std::int64_t maximum_event_gap,
    std::span<const std::uint8_t> marketable_orders) {
    if (!std::isfinite(maximum_seconds) || maximum_seconds < 0 || maximum_event_gap < 0) {
        throw std::invalid_argument("invalid F40 episode gates");
    }
    const auto start = day + (9 * 3600 + 30 * 60) * 1000000000LL;
    struct LimitOrder {
        std::size_t previous;
        bool target = false, marketable = false;
    };
    struct Leg {
        std::size_t owner, trade;
    };
    std::vector<LimitOrder> orders(plan.orders.size(), {events.size()});
    std::vector<Leg> passive;
    std::optional<OpeningReplay> replay;
    if (marketable_orders.empty()) replay.emplace(events, plan, day);
    else if (marketable_orders.size() != plan.orders.size()) {
        throw std::invalid_argument("F40 marketability differs from the opening order axis");
    }
    for (std::size_t index = 0; index < events.size(); ++index) {
        const auto& event = events[index];
        const auto [left, right] = plan.slots[index];
        if (event.kind == Kind::order) {
            const auto& order = plan.orders[left];
            const bool projected = order.terminal || order.visibility == Visibility::immediate_no_residual;
            if (order.type == OrderType::limit && event.timestamp >= start && (!projected || order.initial_quantity > 0)) {
                bool marketable;
                if (replay) {
                    const auto opponent = replay->depth().best(order.side == Side::buy ? Side::sell : Side::buy);
                    const bool crosses = order.side == Side::buy ? event.price >= opponent : event.price <= opponent;
                    marketable = crosses && opponent > 0 && event.price > 0;
                } else {
                    marketable = marketable_orders[left] != 0;
                }
                orders[left] = {index, true, marketable};
            }
        } else if (event.kind == Kind::trade) {
            const auto classify = [&](std::size_t own, std::size_t other, Side expected) {
                const auto& order = plan.orders[own];
                auto& state = orders[own];
                if (!state.target) return;
                const auto& submit = events[order.event];
                const auto& opposite = events[plan.orders[other].event];
                const bool active = order.side == expected && order.event < index && plan.orders[other].event < index
                    && submit.sequence > opposite.sequence && event.sequence > submit.sequence
                    && state.previous + 1 == index && state.marketable;
                if (!active && event.price > 0 && event.quantity > 0) passive.push_back({own, index});
                state.previous = index;
            };
            classify(left, right, Side::buy);
            classify(right, left, Side::sell);
        } else {
            orders[left].previous = index;
        }
        if (replay) replay->apply_next();
    }
    std::sort(passive.begin(), passive.end(), [&](const Leg& left, const Leg& right) {
        const auto& lhs = events[left.trade];
        const auto& rhs = events[right.trade];
        return std::tie(events[plan.orders[left.owner].event].id, lhs.price, lhs.timestamp, lhs.sequence)
             < std::tie(events[plan.orders[right.owner].event].id, rhs.price, rhs.timestamp, rhs.sequence);
    });
    std::vector<F40Episode> result;
    for (const auto leg : passive) {
        const auto& trade = events[leg.trade];
        const auto& order = plan.orders[leg.owner];
        const auto id = events[order.event].id;
        if (!result.empty()) {
            auto& last = result.back();
            const auto event_gap = trade.sequence - last.end_sequence;
            const auto wall_gap = static_cast<double>(trade.timestamp - last.end_time) / 1e9;
            if (last.order_id == id && last.price == trade.price && event_gap >= 0 && event_gap <= maximum_event_gap
                && wall_gap >= 0 && wall_gap <= maximum_seconds) {
                last.end_time = trade.timestamp;
                last.end_sequence = trade.sequence;
                last.consumed += static_cast<double>(trade.quantity);
                continue;
            }
        }
        result.push_back({id, trade.price, trade.timestamp, trade.sequence, order.side,
            static_cast<double>(trade.quantity), leg.owner});
    }
    return result;
}

#ifdef SZSE344_OPENING_CANDIDATES
namespace {
std::pair<std::int64_t, std::int64_t> clip_f40_sequence_range(std::span<const double> sequences,
    std::int64_t begin, std::int64_t end, double episode_sequence, double maximum_gap) {
    const auto stop = sequences.begin() + end;
    const auto first = opening_cpp::f40_prefix_end(sequences.begin() + begin, stop,
        [&](double sequence) { return sequence <= episode_sequence; });
    const auto last = opening_cpp::f40_prefix_end(first, stop,
        [&](double sequence) { return sequence - episode_sequence <= maximum_gap; });
    return {first - sequences.begin(), last - sequences.begin()};
}
}  // namespace

std::array<F40CandidateScan, 2> visit_f40_scored_tiles(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    std::counting_semaphore<16>* idle_slots, const F40ParallelPrepare& prepare,
    const F40ScoredTileVisitor& visitor) {
    opening_cpp::opening_math::require_frozen_svml();
    if (options.wall_ns < 0 || options.wall_ns > 86400000000000LL || options.maximum_event_gap < 0
            || options.raw_units_per_tick <= 0 || !(options.penalty > 0 && options.penalty < 1)) {
        throw std::invalid_argument("invalid recorded F40 candidate parameters");
    }
    for (double scale : {options.maximum_price_gap, options.wall_scale, options.event_scale, options.price_scale,
            options.quantity_scale}) {
        if (!std::isfinite(scale) || scale <= 0) throw std::invalid_argument("invalid recorded F40 scales");
    }
    const auto start = day + (9 * 3600 + 30 * 60) * 1000000000LL;
    std::array<std::vector<std::size_t>, 2> order_axis, episode_axis;
    for (std::size_t slot = 0; slot < plan.orders.size(); ++slot) {
        const auto& order = plan.orders[slot];
        const auto& submit = events[order.event];
        if (order.type == OrderType::limit && submit.timestamp >= start && submit.price > 0
                && (!(order.terminal || order.visibility == Visibility::immediate_no_residual)
                    || order.initial_quantity > 0)) {
            order_axis[order.side == Side::buy ? 0 : 1].push_back(slot);
        }
    }
    for (std::size_t i = 0; i < episodes.size(); ++i) {
        episode_axis[episodes[i].side == Side::buy ? 0 : 1].push_back(i);
    }
    const auto log_penalty = -3.0 * std::log(options.penalty);
    // Each retained score adds only nonpositive terms. Allow for rounding in the
    // independent terms and frozen vector log/exp before rejecting a pair here.
    const auto limit = log_penalty + 1e-8 * std::max(1.0, log_penalty);
    const auto log_ratio_limit = limit * options.quantity_scale;
    const auto bounded_price = limit * options.price_scale;
    const std::array<double, 11> params{static_cast<double>(options.raw_units_per_tick),
        static_cast<double>(options.maximum_event_gap), options.maximum_price_gap, bounded_price,
        log_ratio_limit < 709.0 ? std::exp(log_ratio_limit) : INFINITY,
        log_ratio_limit < 709.0 ? std::exp(-log_ratio_limit) : 0.0,
        options.wall_scale, options.event_scale, options.price_scale, options.quantity_scale,
        -bounded_price / options.price_scale};
    const bool trace = std::getenv("SIRUI_SZSE344_TRACE_STAGES") != nullptr;
    std::int64_t untrimmed_count = 0, trimmed_count = 0;

    struct SideData {
        std::vector<std::size_t> selected, ids;
        std::vector<std::int64_t> order_time, starts, stops, end_sequence, end_time, cumulative;
        std::array<std::vector<double>, 6> floats;
        std::array<const std::int64_t*, 5> integers{};
        std::array<const double*, 6> values{};
        std::int64_t total = 0;
    };
    std::array<SideData, 2> sides;
    for (std::size_t side = 0; side < sides.size(); ++side) {
        auto& data = sides[side];
        data.selected = std::move(order_axis[side]);
        data.ids = std::move(episode_axis[side]);
        if (data.selected.empty() || data.ids.empty()) continue;
        const auto ordered_submit = [&](auto lhs, auto rhs) {
            const auto& left = events[plan.orders[lhs].event];
            const auto& right = events[plan.orders[rhs].event];
            return std::tie(left.timestamp, left.sequence, left.id) < std::tie(right.timestamp, right.sequence, right.id);
        };
        if (!std::is_sorted(data.selected.begin(), data.selected.end(), ordered_submit))
            std::stable_sort(data.selected.begin(), data.selected.end(), ordered_submit);
        data.order_time.reserve(data.selected.size());
        for (std::size_t c = 0; c < 3; ++c) data.floats[c].reserve(data.selected.size());
        for (auto slot : data.selected) {
            const auto& order = plan.orders[slot];
            const auto& submit = events[order.event];
            data.order_time.push_back(submit.timestamp);
            data.floats[0].push_back(static_cast<double>(submit.sequence));
            data.floats[1].push_back(static_cast<double>(submit.price));
            const auto quantity = order.terminal || order.visibility == Visibility::immediate_no_residual
                ? order.initial_quantity : submit.quantity;
            data.floats[2].push_back(static_cast<double>(quantity));
        }
        const bool monotone_sequences = std::is_sorted(data.floats[0].begin(), data.floats[0].end());
        data.starts.reserve(data.ids.size());
        data.stops.reserve(data.ids.size());
        data.end_sequence.reserve(data.ids.size());
        data.end_time.reserve(data.ids.size());
        data.cumulative.reserve(data.ids.size());
        data.floats[4].reserve(data.ids.size());
        data.floats[5].reserve(data.ids.size());
        std::int64_t total = 0;
        auto time_hint = data.order_time.begin();
        const auto timestamp = [](auto value) { return value; };
        for (auto i : data.ids) {
            const auto& episode = episodes[i];
            const auto end = episode.end_time;
            const auto latest = end > INT64_MAX - options.wall_ns ? INT64_MAX : end + options.wall_ns;
            const auto first = opening_cpp::f40_time_bound(data.order_time.begin(), data.order_time.end(),
                end, time_hint, timestamp);
            time_hint = first;
            const auto last = opening_cpp::f40_prefix_end(first, data.order_time.end(),
                [&](auto value) { return value <= latest; });
            auto begin_index = first - data.order_time.begin();
            auto end_index = last - data.order_time.begin();
            if (trace) untrimmed_count += end_index - begin_index;
            if (monotone_sequences && end_index - begin_index >= 64) {
                const auto episode_sequence = static_cast<double>(episode.end_sequence);
                std::tie(begin_index, end_index) = clip_f40_sequence_range(data.floats[0], begin_index, end_index,
                    episode_sequence, params[1]);
            }
            data.starts.push_back(begin_index);
            data.stops.push_back(end_index);
            data.end_sequence.push_back(episode.end_sequence);
            data.end_time.push_back(end);
            data.floats[4].push_back(static_cast<double>(episode.price));
            data.floats[5].push_back(episode.consumed);
            total += end_index - begin_index;
            data.cumulative.push_back(total);
        }
        data.total = total;
        if (trace) trimmed_count += total;
        data.integers = {data.starts.data(), data.stops.data(), data.end_sequence.data(),
            data.order_time.data(), data.end_time.data()};
        for (std::size_t col = 0; col < data.values.size(); ++col) data.values[col] = data.floats[col].data();
    }

    std::array<F40CandidateScan, 2> result{};
    const auto total_pairs = sides[0].total + sides[1].total;
    if (total_pairs == 0) {
        if (prepare) prepare(1, 0);
        if (trace) {
            std::osyncstream(std::clog) << "SZSE344_F40_SEQUENCE_WINDOW " << untrimmed_count << ' ' << trimmed_count << std::endl;
        }
        return result;
    }

    constexpr std::int64_t parallel_threshold = 4'000'000;
    constexpr std::ptrdiff_t max_workers = f40_assignment::maximum_workers;
    constexpr std::int64_t tile = 250000;

    struct Chunk {
        std::size_t id;
        std::size_t side;
        std::int64_t ep_begin, ep_end;
        std::int64_t base_offset, total;
    };
    std::vector<Chunk> chunks;
    const bool allow_parallel = idle_slots != nullptr && total_pairs >= parallel_threshold;
    for (std::size_t side = 0; side < sides.size(); ++side) {
        const auto& data = sides[side];
        if (data.total == 0) continue;
        const auto episode_count = static_cast<std::int64_t>(data.ids.size());
        if (!allow_parallel) {
            chunks.push_back({chunks.size(), side, 0, episode_count, 0, data.total});
            continue;
        }
        const auto target_chunks = std::max<std::int64_t>(1,
            std::min<std::int64_t>(episode_count, (64 * data.total + total_pairs - 1) / total_pairs));
        const auto target_pairs = std::max<std::int64_t>(tile, (data.total + target_chunks - 1) / target_chunks);
        std::int64_t ep = 0;
        while (ep < episode_count) {
            const auto start_offset = ep ? data.cumulative[ep - 1] : 0;
            if (data.cumulative.back() == start_offset) break;
            const auto ep_begin = ep;
            auto next = ep + 1;
            while (next < episode_count && data.cumulative[next - 1] - start_offset < target_pairs) ++next;
            const auto chunk_total = data.cumulative[next - 1] - start_offset;
            if (chunk_total > 0) {
                chunks.push_back({chunks.size(), side, ep_begin, next, start_offset, chunk_total});
            }
            ep = next;
        }
    }

    const auto borrow_limit = allow_parallel && chunks.size() > 1
        ? std::min<std::ptrdiff_t>(max_workers - 1, std::ssize(chunks) - 1) : 0;
    opening_cpp::OpeningWorkerLease permits(idle_slots, static_cast<int>(borrow_limit));
    const auto worker_count = static_cast<std::size_t>(permits.count());
    // 超过八个工位时缩小每个工位的暂存区，保持总的数值列容量。
    const auto worker_tile = worker_count > 8 ? tile / 2 : tile;
    if (prepare) prepare(worker_count, chunks.size());

    const auto scan_chunk = [&](std::size_t worker_id, const Chunk& chunk,
            std::vector<std::int64_t>& output_episode, std::vector<std::int64_t>& output_order,
            std::vector<double>& base, std::vector<double>& ratio,
            std::array<F40CandidateScan, 2>& local_scans,
            const std::atomic<bool>* stop_flag) {
        const auto& data = sides[chunk.side];
        const auto side_enum = chunk.side == 0 ? Side::buy : Side::sell;
        for (std::int64_t rel = 0; rel < chunk.total; rel += worker_tile) {
            if (stop_flag && stop_flag->load(std::memory_order_relaxed)) return;
            const auto global_pos = chunk.base_offset + rel;
            const auto episode = std::upper_bound(data.cumulative.begin() + chunk.ep_begin,
                data.cumulative.begin() + chunk.ep_end, global_pos) - data.cumulative.begin();
            const auto order = data.starts[episode] + global_pos - (episode ? data.cumulative[episode - 1] : 0);
            const auto count = std::min(worker_tile, chunk.total - rel);
            // 盘口回放使用有界整数事件生成数值列。
            const auto counts = opening_cpp::score_f40_tile(episode, order, count, data.integers.data(), data.values.data(),
                params.data(), output_episode, output_order, base, ratio, options.quantity_scale,
                "F40 native feature cursor failed");
            local_scans[chunk.side].eligible += counts[1];
            const auto size = static_cast<std::size_t>(counts[0]);
            const auto weights = std::span(base).first(size);
            const auto positive = std::count_if(weights.begin(), weights.end(),
                [&](double weight) { return weight > options.penalty; });
            if (positive) {
                local_scans[chunk.side].positive += positive;
                visitor(worker_id, chunk.id, side_enum, {std::span(output_episode).first(size),
                    std::span(output_order).first(size), data.ids, data.selected, weights, options.penalty, positive});
            }
        }
    };

    if (worker_count == 1) {
        // Both sides reuse the same scratch, so only the larger side needs a tile.
        const auto capacity = std::min(tile, std::max(sides[0].total, sides[1].total));
        std::vector<std::int64_t> output_episode(capacity), output_order(capacity);
        std::vector<double> base(capacity), ratio(capacity);
        for (const auto& chunk : chunks) {
            scan_chunk(0, chunk, output_episode, output_order, base, ratio, result, nullptr);
        }
    } else {
        const auto dispatch_order = opening_cpp::largest_blocks_first(chunks.size(),
            [&](auto index) { return chunks[index].total; });
        opening_cpp::OpeningBlockQueue next_chunk;
        std::atomic<bool> failed{false};
        std::mutex error_mutex;
        std::exception_ptr first_exception;
        std::vector<std::array<F40CandidateScan, 2>> worker_scans(worker_count);
        const auto run_worker = [&](std::size_t worker_id) {
            try {
                std::vector<std::int64_t> output_episode(worker_tile), output_order(worker_tile);
                std::vector<double> base(worker_tile), ratio(worker_tile);
                while (!failed.load(std::memory_order_relaxed)) {
                    const auto next = next_chunk.claim();
                    if (next >= dispatch_order.size()) break;
                    scan_chunk(worker_id, chunks[dispatch_order[next]], output_episode, output_order,
                        base, ratio, worker_scans[worker_id], &failed);
                }
            } catch (...) {
                failed.store(true, std::memory_order_relaxed);
                std::lock_guard lock(error_mutex);
                if (!first_exception) first_exception = std::current_exception();
            }
        };
        opening_cpp::run_opening_workers(worker_count, run_worker);
        permits.release();
        if (first_exception) std::rethrow_exception(first_exception);
        for (const auto& scans : worker_scans) {
            for (std::size_t side = 0; side < result.size(); ++side) {
                result[side].eligible += scans[side].eligible;
                result[side].positive += scans[side].positive;
            }
        }
        if (trace) {
            std::osyncstream(std::clog) << "SZSE344_F40_CANDIDATE_WORKERS " << worker_count << ' '
                << total_pairs << ' ' << chunks.size() << std::endl;
        }
    }
    if (trace) {
        std::osyncstream(std::clog) << "SZSE344_F40_SEQUENCE_WINDOW " << untrimmed_count << ' ' << trimmed_count << std::endl;
    }
    return result;
}

std::array<F40CandidateScan, 2> visit_f40_positions_parallel(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    std::counting_semaphore<16>* idle_slots, const F40ParallelPrepare& prepare,
    const F40ParallelBatchVisitor& visitor) {
    std::vector<std::vector<F40PositiveEdge>> buffers;
    return visit_f40_scored_tiles(events, plan, day, episodes, options, idle_slots,
        [&](std::size_t workers, std::size_t chunks) {
            buffers.resize(workers);
            if (prepare) prepare(workers, chunks);
        },
        [&](std::size_t worker, std::size_t chunk, Side side, const F40ScoredTile& tile) {
            auto& buffer = buffers[worker];
            buffer.clear();
            tile.visit_positive([&](std::size_t episode, std::size_t order, double weight) {
                buffer.push_back({episode, order, weight});
            });
            visitor(worker, chunk, side, buffer);
        });
}

std::array<F40CandidateScan, 2> visit_f40_positions(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    const F40PositionVisitor& visitor, std::counting_semaphore<16>* idle_slots) {
    struct ChunkBuffer {
        Side side = Side::buy;
        std::vector<F40PositiveEdge> edges;
    };
    bool parallel = false;
    std::vector<ChunkBuffer> buffers;
    const auto scans = visit_f40_positions_parallel(events, plan, day, episodes, options, idle_slots,
        [&](std::size_t workers, std::size_t chunk_count) {
            parallel = workers > 1;
            if (parallel) buffers.resize(chunk_count);
        },
        [&](std::size_t, std::size_t chunk_id, Side side, std::span<const F40PositiveEdge> batch) {
            if (!parallel) {
                for (const auto& edge : batch) visitor(side, edge.episode, edge.order, edge.weight);
                return;
            }
            auto& bucket = buffers[chunk_id];
            bucket.side = side;
            bucket.edges.insert(bucket.edges.end(), batch.begin(), batch.end());
        });
    if (parallel) {
        for (const auto& bucket : buffers) {
            for (const auto& edge : bucket.edges) visitor(bucket.side, edge.episode, edge.order, edge.weight);
        }
    }
    return scans;
}

std::array<F40CandidateScan, 2> visit_f40_positions(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    const F40PositionVisitor& visitor) {
    return visit_f40_positions(events, plan, day, episodes, options, visitor, nullptr);
}

std::array<F40CandidateScan, 2> visit_f40_candidates(std::span<const Event> events, const ReplayPlan& plan,
    std::int64_t day, std::span<const F40Episode> episodes, const F40CandidateOptions& options,
    const F40CandidateVisitor& visitor) {
    return visit_f40_positions(events, plan, day, episodes, options,
        [&](Side side, std::size_t episode, std::size_t order, double weight) {
            const auto& submit = events[plan.orders[order].event];
            visitor(side, {static_cast<std::int64_t>(episode), episodes[episode].end_sequence,
                submit.id, submit.sequence, weight, order});
        });
}
#endif

}  // namespace szse344
