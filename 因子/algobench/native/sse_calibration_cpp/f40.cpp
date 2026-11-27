#include "calibration.hpp"
#include "f40_graph.hpp"
#include "opening_f40_matching.hpp"
#include "../kernels/f40_assignment/f40_assignment_v1.hpp"
#include "../szse_calibration_cpp/graph_pool.hpp"

#include <bit>
#include <cmath>
#include <numeric>

namespace sse_calibration {

Json StageParameters::json() const {
    return {{"theta_wall_seconds", scales.wall}, {"theta_events", scales.events}, {"theta_qty", scales.quantity},
        {"theta_price_ticks", scales.price}, {"theta_bbo_ticks", scales.bbo},
        {"theta_marketability_ticks", scales.marketability}, {"p", 1.0},
        {"f40_episode_wall_seconds", episode_wall}, {"f40_episode_event_gap", episode_gap},
        {"f40_search_wall_seconds", search_wall}, {"f40_search_event_gap", search_gap},
        {"f40_price_upper_ticks", static_cast<Integer>(maximum_price)}, {"lambda40", penalty}};
}

StageParameters StageParameters::from_json(const Json& value) {
    StageParameters out{Scales::from_json({
        {"theta_wall_seconds", value.at("theta_wall_seconds")}, {"theta_events", value.at("theta_events")},
        {"theta_qty", value.at("theta_qty")}, {"theta_price_ticks", value.at("theta_price_ticks")},
        {"theta_bbo_ticks", value.at("theta_bbo_ticks")}, {"theta_marketability_ticks", value.at("theta_marketability_ticks")}})};
    out.episode_wall = value.at("f40_episode_wall_seconds").get<double>();
    out.search_wall = value.at("f40_search_wall_seconds").get<double>();
    out.episode_gap = value.at("f40_episode_event_gap").get<Integer>();
    out.search_gap = value.at("f40_search_event_gap").get<Integer>();
    out.maximum_price = value.at("f40_price_upper_ticks").get<double>();
    out.penalty = value.at("lambda40").get<double>();
    if (value.at("p") != 1.0 || !(out.episode_wall > 0 && out.episode_wall <= 300)
            || !(out.search_wall > 0 && out.search_wall <= 300)
            || out.episode_gap < 0 || out.search_gap < 0 || !(out.maximum_price > 0 && out.maximum_price <= INT32_MAX)
            || !(out.penalty >= 0 && out.penalty <= 1))
        throw std::invalid_argument("invalid fixed F40 stage parameters");
    return out;
}

void StageParameters::accept(std::size_t stage, const Json& q) {
    const auto ns = [&](const char* key) { return std::ceil(q.at(key).get<double>() * 1e9) / 1e9; };
    const auto integer = [&](const char* key) { return static_cast<Integer>(std::ceil(q.at(key).get<double>())); };
    if (stage == 0) {
        episode_wall = ns("episode_wall_seconds");
        episode_gap = integer("episode_event_gate");
    } else if (stage == 1) {
        search_wall = ns("search_wall_seconds");
        search_gap = integer("search_event_gate");
        maximum_price = integer("price_upper_ticks");
    } else if (stage == 2) penalty = q.at("lambda40").get<double>();
}

namespace {
using namespace sse340;
using Axes = std::array<std::vector<std::size_t>, 2>;

std::size_t lane(Side side) { return side == Side::buy ? 0 : 1; }

Axes eligible_orders(const OpeningCandidateStock& stock, bool public_price = true) {
    Axes axes;
    for (std::size_t i = 0; i < stock.orders.size(); ++i) {
        const auto& order = stock.orders[i];
        if ((public_price || order.order->has_add()) && order.life->count_eligible
                && order.life->price > 0 && order.life->quantity > 0)
            axes[lane(order.side)].push_back(i);
    }
    const auto earlier = [&](auto a, auto b) {
        const auto& x = *stock.orders[a].life;
        const auto& y = *stock.orders[b].life;
        return std::tie(x.submit_ts, x.submit_seq, x.order_id) < std::tie(y.submit_ts, y.submit_seq, y.order_id);
    };
    for (auto& axis : axes) {
        const auto disordered = [&](auto a, auto b) { return !earlier(a, b); };
        if (std::adjacent_find(axis.begin(), axis.end(), disordered) != axis.end())
            std::ranges::sort(axis, earlier);
    }
    return axes;
}

struct F40Submission {
    Integer time;
    double sequence, price;
};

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

// Reject only complete blocks outside the matcher's event and price gates.
// Mixed blocks and partial boundary blocks are counted in full.
class F40GateIndex {
public:
    static constexpr std::size_t block_size = 64;

    explicit F40GateIndex(std::span<const F40Submission> axis)
        : leaves_(std::bit_ceil((axis.size() + block_size - 1) / block_size)), bounds_(2 * leaves_) {
        for (std::size_t i = 0; i < axis.size(); ++i) {
            const auto& item = axis[i];
            bounds_[leaves_ + i / block_size].include({item.sequence, item.sequence, item.price, item.price});
        }
        for (auto i = leaves_ - 1; i != 0; --i) {
            bounds_[i] = bounds_[2 * i];
            bounds_[i].include(bounds_[2 * i + 1]);
        }
    }

    Integer upper_count(std::size_t first, std::size_t last, double sequence, double price,
            const sse340::F40CandidateOptions& options) const {
        return count(1, 0, leaves_ * block_size, first, last, sequence, price, options);
    }

private:
    Integer count(std::size_t node, std::size_t begin, std::size_t end,
            std::size_t first, std::size_t last, double sequence, double price,
            const sse340::F40CandidateOptions& options) const {
        if (end <= first || last <= begin) return 0;
        const auto& b = bounds_[node];
        const auto event_limit = static_cast<double>(options.maximum_event_gap);
        const auto nearest_price = std::clamp(price, b.low_price, b.high_price);
        const auto ticks = [&](double p) { return std::abs(p - price) / options.raw_units_per_tick; };
        if (b.last_sequence - sequence <= 0 || b.first_sequence - sequence > event_limit
                || ticks(nearest_price) > options.maximum_price_gap) return 0;
        if (node >= leaves_
                || (b.first_sequence - sequence > 0 && b.last_sequence - sequence <= event_limit
                    && std::max(ticks(b.low_price), ticks(b.high_price)) <= options.maximum_price_gap))
            return std::min(end, last) - std::max(begin, first);
        const auto mid = begin + (end - begin) / 2;
        return count(2 * node, begin, mid, first, last, sequence, price, options)
             + count(2 * node + 1, mid, end, first, last, sequence, price, options);
    }

    std::size_t leaves_;
    std::vector<F40GateBounds> bounds_;
};

template<class Iterator, class Predicate>
Iterator f40_prefix_end(Iterator first, Iterator last, const Predicate& accepts) {
    if (first == last || accepts(last[-1])) return last;
    const auto probe = first + std::min<std::ptrdiff_t>(last - first, 4);
    const auto end = std::find_if_not(first, probe, accepts);
    return end == probe ? std::partition_point(end, last, accepts) : end;
}

}  // namespace

Integer f40_graph_reservation(const sse340::OpeningCandidateStock& stock,
        std::span<const sse340::F40Episode> episodes, const sse340::F40CandidateOptions& options,
        Integer maximum) {
    using namespace sse340;
    const auto nodes = std::ssize(episodes) + std::ssize(stock.orders);
    constexpr Integer node_bytes = 332, edge_bytes = 12, tile_bytes = 512LL << 10;
    constexpr Integer dense_workspace = 2 * 256 * 512 * sizeof(double);
    constexpr Integer scratch = f40_assignment::maximum_workers * tile_bytes + dense_workspace;
    if (maximum <= scratch || nodes > (maximum - scratch) / node_bytes) return maximum;
    const auto fixed = node_bytes * nodes + dense_workspace;
    // Small stocks cannot reach even the parallel fill threshold. A product
    // bound avoids building an index for graphs that cannot exhaust the pool.
    if (stock.orders.size() <= 256 && episodes.size() <= 256)
        return std::min(maximum, fixed + 2 * tile_bytes + 20 * std::ssize(episodes) * std::ssize(stock.orders));

    std::array<std::vector<F40Submission>, 2> axes;
    for (const auto& order : stock.orders)
        if ((options.public_price || order.order->has_add()) && order.life->count_eligible
                && order.life->price > 0 && order.life->quantity > 0)
            axes[lane(order.side)].push_back({order.life->submit_ts, static_cast<double>(order.life->submit_seq),
                static_cast<double>(order.life->price)});
    const auto earlier = [](const F40Submission& a, const F40Submission& b) {
        return std::tie(a.time, a.sequence) < std::tie(b.time, b.sequence);
    };
    std::array<bool, 2> ordered;
    for (std::size_t side = 0; side < axes.size(); ++side) {
        auto& axis = axes[side];
        if (!std::ranges::is_sorted(axis, earlier)) std::ranges::sort(axis, earlier);
        ordered[side] = std::ranges::is_sorted(axis, {}, &F40Submission::sequence);
    }
    const auto event_limit = static_cast<double>(options.maximum_event_gap);
    const auto cutoff = options.penalty > 0.0 ? 3.0 * (1.0 - std::log(options.penalty)) : INFINITY;
    const auto edge_limit = (maximum - fixed) / edge_bytes + 1;
    std::array<Integer, 2> row_count{}, scan_count{}, edges{};
    std::array<std::optional<F40GateIndex>, 2> indexes;
    constexpr Integer tighten_edges = 4'000'000;
    using Iterator = std::vector<F40Submission>::const_iterator;
    const auto time_bound = [](Iterator first, Iterator last, Integer time, Iterator hint) {
        if (hint != first && hint[-1].time > time) last = hint;
        else if (hint != last && hint->time <= time) first = hint + 1;
        else return hint;
        return f40_prefix_end(first, last, [time](const F40Submission& value) { return value.time <= time; });
    };
    std::array<Iterator, 2> starts{axes[0].begin(), axes[1].begin()};
    for (const auto& episode : episodes) {
        const auto side = lane(stock.orders[episode.order_slot].side);
        const auto& axis = axes[side];
        ++row_count[side];
        auto first = time_bound(axis.begin(), axis.end(), episode.end_time, starts[side]);
        starts[side] = first;
        auto last = f40_prefix_end(first, axis.end(), [&](const F40Submission& value) {
            return value.time <= episode.end_time + options.wall_ns;
        });
        const auto end_sequence = static_cast<double>(episode.end_sequence);
        if (ordered[side]) {
            first = f40_prefix_end(first, last, [&](const F40Submission& value) {
                return value.sequence <= end_sequence;
            });
            last = f40_prefix_end(first, last, [&](const F40Submission& value) {
                return value.sequence - end_sequence <= event_limit;
            });
        }
        scan_count[side] += last - first;
        // Preserve the shared scanner's relaxed score bound. Price and
        // quantity can only add nonnegative distance to it.
        if (std::isfinite(cutoff)) {
            last = f40_prefix_end(first, last, [&](const F40Submission& value) {
                const auto wall = static_cast<double>(value.time - episode.end_time) / 1e9;
                const auto gap = ordered[side] ? value.sequence - end_sequence : 0.0;
                return 0.5 * (wall / options.wall_scale) + 0.5 * (gap / options.event_scale) <= cutoff;
            });
        }
        auto bound = last - first;
        if (static_cast<std::size_t>(bound) >= F40GateIndex::block_size
                && std::ssize(episodes) * std::ssize(axis) >= tighten_edges) {
            if (!indexes[side]) indexes[side].emplace(axis);
            bound = indexes[side]->upper_count(first - axis.begin(), last - axis.begin(),
                end_sequence, static_cast<double>(episode.price), options);
        }
        edges[side] += bound;
        if (edges[side] >= edge_limit) return maximum;
    }

    Integer bytes = fixed;
    Integer scanner_tiles = 0;
    for (std::size_t side = 0; side < axes.size(); ++side) {
        if (row_count[side] && !axes[side].empty())
            scanner_tiles += scan_count[side] >= f40_assignment::reverse_threshold
                ? f40_assignment::maximum_workers : 1;
        // The component solver borrows the CSR. Matcher's sparse workspace
        // bound applies to the largest component per side, never every edge.
        const auto solver = std::min<Integer>(8 * edges[side],
            (1LL << 30) + 1024 * row_count[side] + 128 * std::ssize(axes[side]));
        bytes += edge_bytes * edges[side] + solver;
    }
    return std::min(maximum, bytes + std::min<Integer>(f40_assignment::maximum_workers, scanner_tiles) * tile_bytes);
}


bool same_f40_gates(const StageParameters& a, const StageParameters& b) {
    return std::tie(a.episode_wall, a.episode_gap, a.search_wall, a.search_gap, a.maximum_price,
                    a.scales.wall, a.scales.events, a.scales.price, a.scales.quantity)
        == std::tie(b.episode_wall, b.episode_gap, b.search_wall, b.search_gap, b.maximum_price,
                    b.scales.wall, b.scales.events, b.scales.price, b.scales.quantity);
}

F40Matching match_f40_staged(const OpeningCandidateStock& stock, std::span<const F40Episode> episodes,
        const F40CandidateOptions& options, szse_calibration::GraphPool& pool, OpeningWorkerSlots* slots,
        std::span<double> cost, F40GraphStages* stages, StockWorkerSlots* scheduled_slots) {
    if (!cost.empty() && cost.size() != episodes.size())
        throw std::invalid_argument("F40 cost support must have one position per episode");
    if (episodes.size() + stock.orders.size() > static_cast<std::size_t>(INT32_MAX))
        throw std::length_error("F40 graph exceeds native node ranks");

    // The stock replay workspace covers these axis vectors and the output
    // edges. The graph pool only admits one side's scan, CSR and solve.
    auto columns = eligible_orders(stock, options.public_price);
    Axes rows;
    for (std::size_t i = 0; i < episodes.size(); ++i)
        rows[lane(stock.orders.at(episodes[i].order_slot).side)].push_back(i);
    const auto key = [&](auto i) {
        const auto& row = episodes[i];
        return std::tuple(row.end_time, row.end_sequence, stock.orders[row.order_slot].life->order_id, i);
    };
    F40Matching result;
    for (std::size_t side = 0; side < rows.size(); ++side) {
        std::ranges::sort(rows[side], {}, key);
        result.scans[side] = f40_graph::match_side(stock, episodes, rows[side], columns[side],
            options, pool, slots, cost, result, stages, scheduled_slots);
    }
    const auto selected_key = [&](const F40Match& edge) {
        const auto& life = *stock.orders[edge.replacement].life;
        return std::tuple(episodes[edge.episode].end_sequence, life.submit_seq, life.order_id);
    };
    std::ranges::stable_sort(result.selected, {}, selected_key);
    return result;
}

static std::vector<sse340::F40Episode> combine_f40_legs(std::span<const sse340::F40Episode> legs,
        double maximum_seconds, Integer maximum_gap) {
    std::vector<sse340::F40Episode> episodes;
    episodes.reserve(legs.size());
    for (const auto& leg : legs) {
        if (!episodes.empty()) {
            auto& last = episodes.back();
            const auto gap = leg.end_sequence - last.end_sequence;
            const auto seconds = static_cast<double>(leg.end_time - last.end_time) / 1e9;
            if (last.order_slot == leg.order_slot && last.price == leg.price && gap >= 0 && gap <= maximum_gap
                    && seconds >= 0.0 && seconds <= maximum_seconds) {
                last.end_time = leg.end_time;
                last.end_sequence = leg.end_sequence;
                last.consumed += leg.consumed;
                continue;
            }
        }
        episodes.push_back(leg);
    }
    return episodes;
}

static Observations observe(const StockDay& day, const Evaluation& eval, const StageParameters& parameters,
                              std::size_t stage, const sse340::OpeningScoreResources& resources, Json& audit,
                              bool keep_selected, szse_calibration::GraphPool* pool = nullptr,
                              Observations* cost = nullptr, Json* cost_audit = nullptr, F40GraphStages* stages = nullptr,
                              StockWorkerSlots* scheduled_slots = nullptr, F40Legs shared_legs = {}) {
    using namespace sse340;
    const auto& stock = eval.candidates;
    if (stage == 0) {
        if (!std::isfinite(parameters.episode_wall) || parameters.episode_wall < 0.0 || parameters.episode_gap < 0)
            throw std::invalid_argument("invalid F40 episode gates");
        const auto owned_legs = shared_legs ? std::vector<F40Episode>{} : opening_f40_episodes(stock, 0, 0, true);
        const auto legs = shared_legs.value_or(std::span(owned_legs));
        Observations out{{"episode_wall_seconds", {}}, {"episode_event_gate", {}}};
        auto& walls = out.at("episode_wall_seconds");
        auto& events = out.at("episode_event_gate");
        auto count = legs.size();
        // Same-key, same-time legs were already coalesced by the shared
        // extractor. Count the wider episodes while collecting stage-0 gaps.
        for (std::size_t i = 1; i < legs.size(); ++i) {
            const auto& a = legs[i - 1];
            const auto& b = legs[i];
            if (a.order_slot != b.order_slot || a.price != b.price) continue;
            const auto wall = static_cast<double>(b.end_time - a.end_time) / 1e9;
            const auto gap = b.end_sequence - a.end_sequence;
            count -= gap >= 0 && gap <= parameters.episode_gap && wall >= 0.0 && wall <= parameters.episode_wall;
            walls.push_back(wall);
            events.push_back(static_cast<double>(gap));
        }
        audit = {{"code", day.code}, {"episodes", count}};
        return out;
    }
    const auto episodes = shared_legs
        ? combine_f40_legs(*shared_legs, parameters.episode_wall, parameters.episode_gap)
        : opening_f40_episodes(stock, parameters.episode_wall, parameters.episode_gap, true);
    audit = {{"code", day.code}, {"episodes", episodes.size()}};
    if (stage == 1) {
        const auto columns = eligible_orders(stock);
        Observations out{{"search_wall_seconds", {}}, {"search_event_gate", {}}, {"price_upper_ticks", {}}};
        auto& walls = out.at("search_wall_seconds");
        auto& events = out.at("search_event_gate");
        auto& prices = out.at("price_upper_ticks");
        for (const auto& episode : episodes) {
            const auto& axis = columns[lane(stock.orders[episode.order_slot].side)];
            const auto after = std::upper_bound(axis.begin(), axis.end(), episode.end_time,
                [&](auto time, auto slot) { return time < stock.orders[slot].life->submit_ts; });
            const auto found = std::find_if(after, axis.end(),
                [&](auto slot) { return stock.orders[slot].life->submit_seq > episode.end_sequence; });
            if (found == axis.end()) continue;
            const auto& next = *stock.orders[*found].life;
            walls.push_back(static_cast<double>(next.submit_ts - episode.end_time) / 1e9);
            events.push_back(static_cast<double>(next.submit_seq - episode.end_sequence));
            prices.push_back(static_cast<double>(std::abs(next.price - episode.price)) / day.tick);
        }
        audit["candidates"] = 0;
        audit["retained_candidates"] = 0;
        return out;
    }
    const auto& scales = parameters.scales;
    const F40CandidateOptions options{static_cast<Integer>(parameters.search_wall * 1e9), parameters.search_gap,
        parameters.maximum_price, scales.wall, scales.events, scales.price, scales.quantity,
        stage == 2 ? 0.0 : parameters.penalty, static_cast<double>(day.tick), true};
    if (stage == 2) {
        const auto columns = eligible_orders(stock);
        Axes rows;
        for (std::size_t i = 0; i < episodes.size(); ++i) rows[lane(stock.orders[episodes[i].order_slot].side)].push_back(i);
        Values best(episodes.size(), 0.0);
        Integer eligible = 0;
        for (std::size_t side = 0; side < 2; ++side) {
            constexpr auto tile_bytes = 512ULL << 10;
            const auto limit = std::clamp<std::uint64_t>(resources.graph_budget_bytes / tile_bytes, 1, 16);
            const auto scan = visit_f40_scored_tiles(stock, episodes, rows[side], columns[side], options,
                resources.idle_slots, limit, {}, [&](int, std::size_t, const F40ScoredTile& tile) {
                    // Each row belongs to one block, even when it spans
                    // multiple tiles. Different workers write distinct rows.
                    auto current = tile.rows.front();
                    double maximum = best[rows[side][current]];
                    Integer positive = 0;
                    for (std::size_t i = 0; i < tile.weights.size(); ++i) {
                        const auto row = tile.rows[i];
                        if (row != current) {
                            best[rows[side][current]] = maximum;
                            current = row;
                            maximum = best[rows[side][current]];
                        }
                        maximum = std::max(maximum, tile.weights[i]);
                        positive += tile.weights[i] > 0.0;
                    }
                    best[rows[side][current]] = maximum;
                    return positive;
                });
            eligible += scan.eligible;
        }
        audit["candidates"] = eligible;
        audit["retained_candidates"] = std::ranges::count_if(best, [](double x) { return x > 0; });
        return {{"lambda40", std::move(best)}};
    }
    if (stage != 3) throw std::logic_error("unknown F40 stage");
    Values maxima(cost ? episodes.size() : 0);
    const auto match = [&](Integer bytes) {
        return match_f40_opening_with_cost(stock, episodes, options, bytes, resources.idle_slots, maxima);
    };
    const auto matching = [&] {
        if (episodes.empty()) return F40Matching{};
        if (!pool) return match(resources.graph_budget_bytes);
        // Keep the existing small-stock path. Its bounded product estimate
        // avoids a second implementation on the ordinary hot loop.
        if (stock.orders.size() > 256 || episodes.size() > 256)
            return match_f40_staged(stock, episodes, options, *pool, resources.idle_slots, maxima, stages, scheduled_slots);
        const auto limit = static_cast<Integer>(pool->stock_limit());
        const auto bytes = f40_graph_reservation(stock, episodes, options, limit);
        const auto admitted = [&](Integer size) {
            const auto lease = pool->acquire(size, resources.idle_slots);
            return match(size);
        };
        try {
            return admitted(bytes);
        } catch (const OpeningBudgetExceeded&) {
            if (bytes == limit) throw;
            // The bounded matcher returned all graph storage. Retry against
            // the configured limit if its workspace model changes.
            std::ranges::fill(maxima, 0.0);
            return admitted(limit);
        }
    }();
    if (cost) {
        *cost_audit = {{"code", day.code}, {"episodes", episodes.size()},
            {"candidates", matching.scans[0].eligible + matching.scans[1].eligible},
            {"retained_candidates", std::ranges::count_if(maxima, [](double value) { return value > 0.0; })}};
        *cost = {{"lambda40", std::move(maxima)}};
    }
    std::vector<PathEdge> paths;
    paths.reserve(matching.selected.size());
    Json selected = Json::array();
    for (const auto& edge : matching.selected) {
        const auto& source = episodes[edge.episode];
        const auto& next = *stock.orders[edge.replacement].life;
        paths.push_back({stock.orders[source.order_slot].life->order_id, next.order_id, edge.weight, true});
        selected.push_back(Json::array({edge.episode, source.end_sequence, next.order_id, next.submit_seq, edge.weight}));
    }
    auto lengths = path_support(paths, false);
    audit["candidates"] = matching.scans[0].eligible + matching.scans[1].eligible;
    audit["retained_candidates"] = matching.scans[0].positive + matching.scans[1].positive;
    audit["matches"] = selected.size();
    audit["path_count"] = lengths.size();
    audit["single_edge_paths"] = std::ranges::count(lengths, 1.0);
    const auto simple_path_edges = std::accumulate(lengths.begin(), lengths.end(), Integer{0});
    audit["simple_path_edges"] = simple_path_edges;
    audit["nonzero_orders"] = simple_path_edges + lengths.size();
    audit["matching_sha256"] = hash(selected);
    if (keep_selected) audit["selected"] = std::move(selected);
    return {{"theta40_L", std::move(lengths)}};
}

Observations f40_observations(const StockDay& day, const Evaluation& eval, const StageParameters& parameters,
        std::size_t stage, const sse340::OpeningScoreResources& resources, Json& audit, bool selected, F40Legs legs) {
    return observe(day, eval, parameters, stage, resources, audit, selected, nullptr, nullptr, nullptr,
        nullptr, nullptr, legs);
}

Observations admitted_f40_observations(const StockDay& day, const Evaluation& eval,
        const StageParameters& parameters, szse_calibration::GraphPool& pool, sse340::OpeningWorkerSlots* slots,
        Json& audit, bool selected, Observations* cost, Json* cost_audit, F40GraphStages* stages,
        StockWorkerSlots* scheduled_slots, F40Legs legs) {
    return observe(day, eval, parameters, 3, {0, slots}, audit, selected, &pool, cost, cost_audit, stages,
        scheduled_slots, legs);
}

}  // namespace sse_calibration
