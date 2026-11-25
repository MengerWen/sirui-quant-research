#include "calibration.hpp"

// Extend the stock cursor at its existing batch-scoring and support-only
// reduction boundaries without exporting production-private layouts.
#include "../../experiments/szse344_cpp/opening_candidates.cpp"

namespace szse_calibration {
namespace {
class Distance {
public:
    void add(double value) {
        if (!std::isfinite(value)) ++missing_;
        else if (value == 0) ++zero_;
        else if (value > 0) {
            ++positive_;
            ++histogram_[value];
        } else throw std::logic_error("negative calibration distance");
    }

    Json summary() const {
        Json median = nullptr;
        if (positive_ > 0) {
            double left = 0;
            std::int64_t count = 0;
            for (const auto& [value, frequency] : histogram_) {
                count += frequency;
                if (count > (positive_ - 1) / 2 && left == 0) left = value;
                if (count > positive_ / 2) {
                    median = positive_ % 2 ? value : (left + value) / 2;
                    break;
                }
            }
        }
        return Json::array({median, positive_, zero_, missing_});
    }

private:
    std::map<double, std::int64_t> histogram_;
    std::int64_t positive_ = 0, zero_ = 0, missing_ = 0;
};
}  // namespace

Scales Scales::from_json(const Json& values) {
    const auto get = [&](const char* key) {
        const auto value = values.at(key).get<double>();
        if (!std::isfinite(value) || value <= 0) throw std::invalid_argument(std::string("invalid kernel: ") + key);
        return value;
    };
    return {get("theta_wall_seconds"), get("theta_events"), get("theta_qty"), get("theta_price_ticks"),
            get("theta_bbo_ticks"), get("theta_marketability_ticks")};
}

Json kernel_observations(const StockDay& day) {
    enum Axis { bbo, events, marketability, price, quantity, wall, axis_count };
    std::array<Distance, axis_count> distances;
    if (!day.events.empty()) {
        const szse344::CandidateOptions config{horizon, -1, day.tick, 64LL << 20, .1, -1., false, false};
        szse344::visit_opening_candidates(day.events, day.replay, day.midnight, config, [&](const auto& edge) {
            const auto& x = edge.values;
            distances[events].add(x[6]);
            distances[quantity].add(std::log1p(x[0]));
            distances[wall].add(x[5]);
            if (edge.flags & (1U << 6)) {
                distances[bbo].add(x[12]);
                distances[price].add(x[2]);
            } else {
                distances[marketability].add(x[4]);
            }
            return true;
        });
    }
    // fit enumerates the lexicographically sorted contract keys.
    Json row = Json::array({day.date, day.code});
    for (const auto& distance : distances) row.push_back(distance.summary());
    return row;
}

Values path_support(std::span<const PathEdge> edges, bool bottleneck) {
    struct Node {
        std::int64_t parent;
        std::size_t incoming = 0, outgoing = 0, nodes = 0, edges = 0;
        bool valid = true;
        double minimum = 1.0;
    };
    std::map<std::int64_t, Node> graph;
    const auto root = [&](auto id) {
        while (graph.at(id).parent != id) {
            auto& parent = graph.at(id).parent;
            parent = graph.at(parent).parent;
            id = parent;
        }
        return id;
    };
    for (const auto& edge : edges) {
        ++graph.try_emplace(edge.source, Node{edge.source}).first->second.outgoing;
        ++graph.try_emplace(edge.target, Node{edge.target}).first->second.incoming;
        const auto a = root(edge.source), b = root(edge.target);
        graph.at(std::max(a, b)).parent = std::min(a, b);
    }
    for (const auto& [id, node] : graph) ++graph.at(root(id)).nodes;
    for (const auto& edge : edges) {
        auto& component = graph.at(root(edge.source));
        ++component.edges;
        component.valid &= graph.at(edge.source).outgoing == 1 && graph.at(edge.target).incoming == 1;
        if (bottleneck) {
            component.valid &= edge.causal && edge.quality > 0 && edge.quality <= 1;
            component.minimum = std::min(component.minimum, edge.quality);
        }
    }
    Values result;
    for (const auto& [id, node] : graph) {
        if (node.valid && node.edges >= (bottleneck ? 2 : 1) && node.edges + 1 == node.nodes)
            result.push_back(bottleneck ? node.minimum : static_cast<double>(node.edges));
    }
    return result;
}
}  // namespace szse_calibration

namespace szse344 {
namespace {
// These are the two frozen calibration signatures. The residual price-free
// scan also supplies the two own/opposite BBO support collectors.
std::array<OpeningPairWinners, 2> structural_pairs(
        const szse_calibration::StockDay& day, const szse_calibration::Scales& scales,
        const OpeningPrestate& tape, std::int64_t workspace, szse_calibration::Values& support) {
    const CandidateOptions options{szse_calibration::horizon, -1, day.tick, workspace / 4, .1, -1.,
                                   false, true, true};
    auto stock = prepare(day.events, day.replay, day.midnight, options, nullptr, false, false, true);
    const std::array<Signature, 2> signatures{{
        {scales.wall, scales.events, scales.quantity, scales.price, 1., 1., 1., 1., -1., scales.marketability, 0, 2, 1},
        {scales.wall, scales.events, scales.quantity, scales.price, 1., 1., 1., 1., .1, scales.marketability, 0, 1, 0},
    }};
    const auto moves = opening_bbo_moves(day.events, day.replay, day.midnight, &tape);
    std::vector<std::int64_t> time, seq;
    std::vector<double> bid, ask, delta, strength;
    std::vector<std::uint8_t> changed, limit;
    for (const auto& move : moves) {
        time.push_back(move.timestamp);
        seq.push_back(move.sequence);
        bid.push_back(static_cast<double>(move.bid));
        ask.push_back(static_cast<double>(move.ask));
        delta.push_back(static_cast<double>(move.delta));
        strength.push_back(move.strength);
        changed.push_back(move.bid_changed);
    }
    if (!std::is_sorted(time.begin(), time.end())) throw std::invalid_argument("BBO timestamps must be ordered");
    for (const auto value : stock.kind) limit.push_back(value == static_cast<int>(OrderType::limit) + 1);
    const auto& submitted = stock.integer[StockColumns::submit_seq];
    const std::vector<double> submit_seq(submitted.begin(), submitted.end());
    std::vector<double> terminal_seq;
    for (const auto value : stock.terminal_sequence) terminal_seq.push_back(value < 0 ? missing : static_cast<double>(value));
    const ResponseProfile profile{scales.price, 1., 1., 1., static_cast<double>(day.tick), 0,
                                  nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr};
    std::array<BboSpec, 2> bbo_specs;
    for (std::size_t i = 0; i < bbo_specs.size(); ++i) {
        bbo_specs[i] = {1, static_cast<std::int64_t>(i), static_cast<std::int64_t>(moves.size()), i == 0,
            true, workspace / 16, scales.wall, scales.events, 1., 0., time.data(), seq.data(),
            stock.integer[StockColumns::submit_time].data(), stock.terminal_time.data(), bid.data(), ask.data(),
            delta.data(), strength.data(), submit_seq.data(), terminal_seq.data(),
            stock.floating[StockColumns::submit_price].data(), changed.data(), limit.data(), &profile};
    }
    std::array<BboQuoteAxis, 2> quote_axes;
    for (std::size_t i = 0; i < changed.size(); ++i) {
        auto& axis = quote_axes[changed[i]];
        axis.timestamps.push_back(time[i]);
        axis.ranks.push_back(i);
    }
    const auto earliest_own = earliest_bbo_quotes(bbo_specs[0], stock, options.wall_limit_ns, quote_axes);
    const auto earliest_opposite = earliest_bbo_quotes(bbo_specs[1], stock, options.wall_limit_ns, quote_axes);
    const NumpyLoop exp{algobench::svml::vector_unary<__svml_exp8_ha>, nullptr, nullptr, 0, 0};
    const NumpyLoop expm1{algobench::svml::vector_unary<__svml_expm18_ha>, nullptr, nullptr, 0, 0};
    const BboMath math{&exp, &exp, &expm1};
    std::array<BboGeometry, 2> geometry{BboGeometry(bbo_specs[0], math), BboGeometry(bbo_specs[1], math)};
    std::array<BboState, 2> bbo{BboState(bbo_specs[0], geometry[0]), BboState(bbo_specs[1], geometry[1])};
    for (auto& state : bbo) {
        state.graph.admit = [&](std::int64_t bytes) {
            const auto used = bbo[0].retained() + bbo[1].retained() + geometry[0].retained() + geometry[1].retained();
            if (bytes > workspace - used) throw std::length_error("BBO calibration support exceeds worker budget");
        };
    }
    std::array<OpeningPairWinners, 2> winners{};
    with_candidate_cursor(stock, options, [&](CandidateCursor& cursor) {
        scan_opening_pair_rows(cursor, signatures, winners[0].counts,
            [&](const OpeningScoreCandidate& candidate, const auto& scores, std::size_t i, double) {
                const auto chain = score_at_row(scores[0], i);
                const auto residual = score_at_row(scores[1], i);
                consume_chain_link(winners[0], stock, candidate, chain, true);
                consume_chain_link(winners[1], stock, candidate, residual, true);
                CandidateRow row{};
                row.cancel = candidate.response.cancel;
                row.replacement = candidate.response.replacement;
                row.values[5] = candidate.response.delta_time;
                row.values[9] = candidate.response.directed_price;
                const auto action = std::min(cursor.p.integer[StockColumns::cancel_time][row.cancel],
                                             cursor.p.integer[StockColumns::submit_time][row.replacement]);
                if (earliest_own[row.cancel] <= action) bbo[0].consume(row, residual, cursor.p);
                if (earliest_opposite[row.cancel] <= action) bbo[1].consume(row, residual, cursor.p);
            }, 0.0);
    });
    for (const auto& state : bbo) {
        for (const auto value : state.best) if (value > 0) support.push_back(value);
    }
    return winners;
}
}  // namespace
}  // namespace szse344

namespace szse_calibration {
Observations structural_observations(const StockDay& day, const Scales& scales, std::int64_t workspace) {
    Observations result{{"f16.queue_improvement_ratio", {}}, {"f16.price_priority_ticks", {}},
        {"f31.bottleneck_quality", {}}, {"lambda42.best_R", {}}, {"f85.two_sided_best_depth", {}},
        {"lambda_RV.v32", {}}, {"p03.depletion", {}}};
    if (day.events.empty()) return result;
    const auto tape = szse344::prepare_opening_prestate(day.events, day.replay, day.midnight);
    const auto winners = szse344::structural_pairs(day, scales, *tape, workspace, result.at("lambda42.best_R"));
    for (const auto& row : winners[1].rows) {
        const auto old = row.old_queue_ahead, next = row.new_queue_ahead;
        if (old < 0 || next < 0 || !std::isfinite(row.directed_price_ticks)) continue;
        if (row.directed_price_ticks > 0)
            result.at("f16.price_priority_ticks").push_back(row.directed_price_ticks);
        if (row.directed_price_ticks == 0 && old > next)
            result.at("f16.queue_improvement_ratio").push_back(static_cast<double>(old - next) / old);
    }
    std::vector<PathEdge> paths;
    for (const auto& row : winners[0].rows) paths.push_back({row.old_order_id, row.new_order_id,
        row.scores[3], row.cancel_sequence < row.new_order_sequence});
    result["f31.bottleneck_quality"] = path_support(paths, true);
    collect_book_support(result, day, scales, *tape);
    return result;
}
}  // namespace szse_calibration
