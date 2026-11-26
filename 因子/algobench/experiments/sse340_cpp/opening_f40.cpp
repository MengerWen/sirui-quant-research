#include "opening_f40.hpp"
#include "opening_f40_gate.hpp"

#include "../../native/opening_cpp/opening_f40_scan.hpp"

#include <numeric>
#include <optional>
#include <tuple>
#include <unordered_map>

namespace sse340 {

std::vector<F40Episode> opening_f40_episodes(const OpeningCandidateStock& stock,
    double maximum_seconds, Integer maximum_event_gap, bool public_price) {
    if (!std::isfinite(maximum_seconds) || maximum_seconds < 0.0 || maximum_event_gap < 0)
        throw std::invalid_argument("invalid F40 episode gates");

    // Include contextual submissions for the chronological aggressor test.
    std::unordered_map<Integer, Integer> submissions;
    submissions.reserve(stock.orders.size());
    for (const auto& message : stock.events)
        if (message.event.kind == Kind::order) submissions.emplace(message.event.order, message.event.seq);

    struct LegRow { std::size_t slot; const Event* trade; };
    std::vector<LegRow> passive;
    for (std::size_t slot = 0; slot < stock.orders.size(); ++slot) {
        const auto& order = stock.orders[slot];
        if ((!public_price && !order.order->has_add()) || !order.life->count_eligible) continue;
        const auto& life = *order.life;
        const auto opponent = order.prestate->before.sides[order.side == Side::buy ? 1 : 0].levels[0].price;
        const bool marketable = opponent > 0 && life.price > 0
            && (order.side == Side::buy ? life.price >= opponent : life.price <= opponent);
        auto previous = life.submit_pos;
        for (const auto& child : stock.children.subspan(life.child_begin, life.child_end - life.child_begin)) {
            const auto& trade = stock.events[child.event_pos].event;
            if (child.leg == Leg::trade_bid || child.leg == Leg::trade_ask) {
                const auto opposite = submissions.find(child.leg == Leg::trade_bid ? trade.ask : trade.bid);
                const bool expected_side = (child.leg == Leg::trade_bid) == (order.side == Side::buy);
                const bool active = marketable && expected_side && opposite != submissions.end()
                    && opposite->second < life.submit_seq && life.submit_seq < trade.seq
                    && previous + 1 == child.event_pos;
                if (!active && trade.price > 0 && trade.qty > 0 && stock.window.evidence(trade.ts))
                    passive.push_back({slot, &trade});
            }
            previous = child.event_pos;
        }
    }
    std::stable_sort(passive.begin(), passive.end(), [&](const auto& a, const auto& b) {
        return std::tie(stock.orders[a.slot].life->order_id, a.trade->price, a.trade->ts, a.trade->seq)
             < std::tie(stock.orders[b.slot].life->order_id, b.trade->price, b.trade->ts, b.trade->seq);
    });
    std::vector<F40Episode> episodes;
    for (const auto& [slot, event] : passive) {
        if (!episodes.empty()) {
            auto& last = episodes.back();
            const auto gap = event->seq - last.end_sequence;
            const auto seconds = static_cast<double>(event->ts - last.end_time) / 1e9;
            if (last.order_slot == slot && last.price == event->price && gap >= 0 && gap <= maximum_event_gap
                    && seconds >= 0.0 && seconds <= maximum_seconds) {
                last.end_time = event->ts;
                last.end_sequence = event->seq;
                last.consumed += static_cast<double>(event->qty);
                continue;
            }
        }
        episodes.push_back({slot, event->price, event->ts, event->seq, static_cast<double>(event->qty)});
    }
    return episodes;
}

void validate_opening_f40_candidate_options(const F40CandidateOptions& options) {
    if (options.wall_ns < 0 || options.wall_ns > day_ns || options.maximum_event_gap < 0
            || !(options.maximum_price_gap >= 0.0) || !std::isfinite(options.maximum_price_gap)
            || !(options.penalty >= 0.0 && options.penalty <= 1.0))
        throw std::invalid_argument("invalid F40 candidate gates");
    for (double scale : {options.raw_units_per_tick, options.wall_scale,
                        options.event_scale, options.price_scale, options.quantity_scale})
        if (!(scale > 0.0) || !std::isfinite(scale)) throw std::invalid_argument("invalid F40 candidate scale");
}

F40CandidateScan visit_f40_scored_tiles(const OpeningCandidateStock& stock,
    std::span<const F40Episode> episodes, std::span<const std::size_t> rows,
    std::span<const std::size_t> columns, const F40CandidateOptions& options,
    OpeningWorkerSlots* idle_slots, int worker_limit, const F40ScanPrepare& prepare, const F40TileVisitor& visit,
    Integer parallel_threshold) {
    using namespace opening_cpp::opening_math;
    validate_opening_f40_candidate_options(options);
    if (rows.empty() || columns.empty()) return {};
    require_frozen_svml();

    std::vector<Integer> order_time, starts, stops, end_sequence, end_time, cumulative;
    std::array<std::vector<double>, 6> values;
    for (auto slot : columns) {
        const auto& order = *stock.orders[slot].life;
        order_time.push_back(order.submit_ts);
        values[0].push_back(static_cast<double>(order.submit_seq));
        values[1].push_back(static_cast<double>(order.price));
        values[2].push_back(static_cast<double>(order.quantity));
    }
    const auto& sequence = values[0];
    const bool ordered_sequence = std::is_sorted(sequence.begin(), sequence.end());
    const auto event_limit = static_cast<double>(options.maximum_event_gap);
    Integer total = 0;
    std::optional<f40_detail::F40GateIndex> gate;
    for (auto row : rows) {
        const auto& episode = episodes[row];
        const auto first = std::upper_bound(order_time.begin(), order_time.end(), episode.end_time);
        const auto last = std::upper_bound(first, order_time.end(), episode.end_time + options.wall_ns);
        auto begin = first - order_time.begin(), end = last - order_time.begin();
        if (ordered_sequence) {
            const auto seq = static_cast<double>(episode.end_sequence);
            const auto lo = std::upper_bound(sequence.begin() + begin, sequence.begin() + end, seq);
            const auto hi = std::partition_point(lo, sequence.begin() + end,
                [&](double replacement) { return replacement - seq <= event_limit; });
            begin = lo - sequence.begin();
            end = hi - sequence.begin();
        }
        // 大时间窗只保留可能通过事件和价格门限的两端叶块。
        // 内部候选仍交给原扫描核，合格计数与边顺序不变。
        if (rows.size() >= 256 && end - begin >= 512) {
            if (!gate) gate.emplace(columns.size(), [&](auto i) { return std::pair(sequence[i], values[1][i]); });
            const auto [first_possible, last_possible] = gate->clip(begin, end,
                static_cast<double>(episode.end_sequence), static_cast<double>(episode.price), options);
            begin = static_cast<Integer>(first_possible);
            end = static_cast<Integer>(last_possible);
        }
        starts.push_back(begin);
        stops.push_back(end);
        end_sequence.push_back(episode.end_sequence);
        end_time.push_back(episode.end_time);
        values[4].push_back(static_cast<double>(episode.price));
        values[5].push_back(episode.consumed);
        total += end - begin;
        cumulative.push_back(total);
    }
    if (!total) return {};

    const auto limit = options.penalty > 0.0 ? 3.0 * (1.0 - std::log(options.penalty)) : INFINITY;
    const auto log_ratio = limit * options.quantity_scale;
    const std::array<double, 11> params{options.raw_units_per_tick, event_limit, options.maximum_price_gap,
        limit * options.price_scale, log_ratio < 709.0 ? std::exp(log_ratio) : INFINITY,
        log_ratio < 709.0 ? std::exp(-log_ratio) : 0.0, options.wall_scale, options.event_scale,
        options.price_scale, options.quantity_scale, -limit};
    const std::array<const Integer*, 5> integers{starts.data(), stops.data(), end_sequence.data(),
        order_time.data(), end_time.data()};
    std::array<const double*, 6> columns_data;
    for (std::size_t i = 0; i < values.size(); ++i) columns_data[i] = values[i].data();
    const auto tile = std::min<Integer>(total, 16'384);
    const bool parallel = idle_slots && worker_limit > 1 && total >= parallel_threshold;
    struct Block { Integer first, last; };
    std::vector<Block> blocks;
    if (parallel) {
        const Integer target = (total - 1) / 64 + 1;
        Integer first = 0;
        for (const auto end : cumulative) {
            if (end - first < target) continue;
            blocks.push_back({first, end});
            first = end;
        }
        if (first != total) blocks.push_back({first, total});
    } else {
        blocks.push_back({0, total});
    }
    OpeningWorkerLease slots(idle_slots, parallel ? std::min(worker_limit - 1, int(blocks.size()) - 1) : 0);
    if (slots.count() == 1) blocks = {{0, total}};
    if (prepare) prepare(slots.count(), blocks.size());
    const auto dispatch = opening_cpp::largest_blocks_first(blocks.size(),
        [&](auto index) { return blocks[index].last - blocks[index].first; });
    struct Scratch {
        std::vector<Integer> output_rows, output_columns;
        std::vector<double> bases, ratios;
        F40CandidateScan scan;
    };
    std::vector<Scratch> scratch(slots.count());
    score_opening_blocks(blocks.size(), slots, 1, [&](int worker, std::size_t job) {
        const auto index = dispatch[job];
        const auto& block = blocks[index];
        auto& [output_rows, output_columns, bases, ratios, scan] = scratch[worker];
        output_rows.resize(tile);
        output_columns.resize(tile);
        bases.resize(tile);
        ratios.resize(tile);
        for (Integer begin = block.first; begin < block.last; begin += tile) {
            const auto row = std::upper_bound(cumulative.begin(), cumulative.end(), begin) - cumulative.begin();
            const auto column = starts[row] + begin - (row ? cumulative[row - 1] : 0);
            const auto counts = opening_cpp::score_f40_tile(row, column, std::min(tile, block.last - begin),
                integers.data(), columns_data.data(), params.data(), output_rows, output_columns, bases, ratios,
                options.quantity_scale, "F40 feature cursor failed");
            scan.eligible += counts[1];
            const auto size = static_cast<std::size_t>(counts[0]);
            if (size) scan.positive += visit(worker, index, {std::span(output_rows).first(size),
                std::span(output_columns).first(size), std::span(bases).first(size)});
        }
    });
    F40CandidateScan scan;
    for (const auto& thread : scratch) {
        scan.eligible += thread.scan.eligible;
        scan.positive += thread.scan.positive;
    }
    return scan;
}

F40CandidateScan visit_f40_positions_parallel(const OpeningCandidateStock& stock,
    std::span<const F40Episode> episodes, std::span<const std::size_t> rows,
    std::span<const std::size_t> columns, const F40CandidateOptions& options,
    OpeningWorkerSlots* idle_slots, int worker_limit, const F40ScanPrepare& prepare, const F40BatchVisitor& visit) {
    return visit_f40_scored_tiles(stock, episodes, rows, columns, options, idle_slots, worker_limit, prepare,
        [&](int worker, std::size_t block, const F40ScoredTile& tile) {
            if (!visit) return tile.visit_positive(options.penalty, [](Integer, Integer, double) {});
            std::size_t positive = 0;
            tile.visit_positive(options.penalty, [&](Integer row, Integer column, double weight) {
                tile.rows[positive] = row;
                tile.columns[positive] = column;
                tile.weights[positive++] = weight;
            });
            if (positive) visit(worker, block, tile.rows.first(positive), tile.columns.first(positive),
                tile.weights.first(positive));
            return static_cast<Integer>(positive);
        });
}

F40CandidateScan visit_f40_positions(const OpeningCandidateStock& stock,
    std::span<const F40Episode> episodes, std::span<const std::size_t> rows,
    std::span<const std::size_t> columns, const F40CandidateOptions& options, const F40PositionVisitor& visit) {
    return visit_f40_positions_parallel(stock, episodes, rows, columns, options, nullptr, 1, {},
        [&](int, std::size_t, auto left, auto right, auto weights) {
            if (visit)
                for (std::size_t i = 0; i < weights.size(); ++i) visit(left[i], right[i], weights[i]);
        });
}

}  // namespace sse340
