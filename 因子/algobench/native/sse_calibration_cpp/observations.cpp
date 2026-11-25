#include "calibration.hpp"

// The support collector uses the existing BBO window and score without constructing an assignment.
#include "../../experiments/sse340_cpp/opening_candidates.cpp"

namespace sse340 {
namespace {

std::array<std::vector<double>, 2> bbo_support(const OpeningCandidateStock& stock,
        std::span<const OpeningBboMove> moves, OpeningBboOptions options) {
    std::array<BboQuoteAxis, 2> axes;
    for (std::size_t i = 0; i < moves.size(); ++i) {
        const auto& move = moves[i];
        auto& axis = axes[move.bid_changed ? 0 : 1];
        axis.moves.push_back(i);
        axis.times.push_back(move.timestamp);
        axis.sequences.push_back(move.sequence);
        axis.strengths.push_back(-std::abs(static_cast<double>(move.delta)) / (move.ask - move.bid));
    }
    std::vector<Integer> cancelled, submitted;
    for (const auto& order : stock.orders) submitted.push_back(order.life->submit_ts);
    for (const auto& retreat : stock.retreats) cancelled.push_back(retreat.timestamp);
    std::array<std::vector<double>, 2> result;
    for (std::size_t side = 0; side < axes.size(); ++side) {
        auto& axis = axes[side];
        axis.ordered_sequence = std::is_sorted(axis.sequences.begin(), axis.sequences.end());
        opening_cpp::opening_math::numpy_expm1(axis.strengths);
        for (auto& x : axis.strengths) x = -x;
        std::vector<sweep::QuoteWindow> cancels(cancelled.size()), submits(submitted.size());
        sweep::linear_windows_v1(axis.times, cancelled, opening_pair_window_ns,
            [&](auto i, auto range) { cancels[i] = range; });
        sweep::linear_windows_v1(axis.times, submitted, opening_pair_window_ns,
            [&](auto i, auto range) { submits[i] = range; });
        for (auto& best : result) best.reserve(best.size() + axis.moves.size());
        std::array<std::vector<double>, 2> winners{std::vector<double>(axis.moves.size()), std::vector<double>(axis.moves.size())};
        OpeningBboWindow window(axis, moves, options.pair, 1);
        BboAmplitudeCache amplitudes;
        visit_opening_candidates(stock, options.pair, [&](const OpeningCandidate& edge) {
            const auto& old = stock.orders[stock.retreats[edge.retreat].owner];
            if (!old.order->has_add()) return;
            const auto action = bbo_action(stock, edge.retreat, edge.replacement);
            const auto range = action.time == cancelled[edge.retreat] ? cancels[edge.retreat] : submits[edge.replacement];
            if (range.first == range.last) return;
            auto& best = winners[side ^ side_index(old.side)];
            window.consume(range, bbo_old_order(stock, edge.retreat), action, bbo_amplitudes(stock, edge, options, amplitudes),
                0.0, [](auto) -> const sweep::IncumbentTile* { return nullptr; },
                [&](auto quote, double score) { best[quote] = std::max(best[quote], score); }, nullptr);
        });
        for (std::size_t lane = 0; lane < winners.size(); ++lane)
            result[lane].insert(result[lane].end(), winners[lane].begin(), winners[lane].end());
    }
    return result;
}

}  // namespace
}  // namespace sse340

namespace sse_calibration {
namespace {

struct Distance {
    std::map<double, Integer> histogram;
    Integer positive = 0, zero = 0, missing = 0;
    void add(double value) {
        if (!std::isfinite(value)) ++missing;
        else if (value == 0) ++zero;
        else if (value > 0) {
            ++histogram[value];
            ++positive;
        } else throw std::logic_error("negative kernel distance");
    }
    Json summary() const {
        Json median = nullptr;
        Integer count = 0;
        double left = 0;
        for (const auto& [value, frequency] : histogram) {
            count += frequency;
            if (!left && count > (positive - 1) / 2) left = value;
            if (count > positive / 2) {
                median = positive % 2 ? value : (left + value) / 2;
                break;
            }
        }
        return Json::array({median, positive, zero, missing});
    }
};

sse340::OpeningPairOptions pair_options(const Scales& scale) {
    return {scale.wall, scale.events, scale.quantity, scale.price, scale.marketability};
}

}  // namespace

Json kernel_observations(const StockDay& day, const Evaluation& eval) {
    using namespace sse340;
    enum Axis { bbo, events, marketability, price, quantity, wall, axis_count };
    std::array<Distance, axis_count> distances;
    const auto& stock = eval.candidates;
    visit_opening_candidates(stock, {1, 1, 1, 1, 1}, [&](const OpeningCandidate& edge) {
        const auto& retreat = stock.retreats[edge.retreat];
        const auto& order = stock.orders[edge.replacement];
        distances[events].add(edge.events);
        distances[wall].add(edge.seconds);
        const auto q = static_cast<double>(order.life->quantity);
        const auto relative = [q](Integer ref) { return ratio_distance(q, static_cast<double>(ref)); };
        distances[quantity].add(std::log1p(std::min(relative(retreat.quantity), relative(retreat.remaining))));
        if (std::isfinite(edge.price_distance)) {
            const auto opponent = order.prestate->before.sides[order.side == Side::buy ? 1 : 0].levels[0].price;
            distances[price].add(edge.price_distance);
            distances[bbo].add(static_cast<double>(std::abs(opponent - order.life->price)) / day.tick);
        }
    });
    for (const auto& order : stock.orders) {
        const auto& life = *order.life;
        if (!day.window.evidence(life.submit_ts)) continue;
        if (!order.prestate->reference_complete || life.quantity <= 0 || life.price <= 0
                || life.visible_initial_quantity < 0 || life.visible_initial_quantity > life.quantity
                || (!life.visible_has_add && life.visible_initial_quantity == 0))
            throw std::invalid_argument("invalid public marketability facts or references");
        if (!life.visible_has_add || life.visible_initial_quantity != 0) continue;
        const auto opponent = order.prestate->before.sides[order.side == Side::buy ? 1 : 0].levels[0].price;
        distances[marketability].add(opponent > 0 ? std::max(0.0, static_cast<int>(order.side)
            * static_cast<double>(opponent - life.price) / day.tick) : opening_missing);
    }
    Json result = Json::array({day.date, day.code});
    for (const auto& distance : distances) result.push_back(distance.summary());
    return result;
}

Values path_support(std::span<const PathEdge> edges, bool bottleneck) {
    struct Node {
        const PathEdge* edge = nullptr;
        std::size_t incoming = 0, outgoing = 0;
    };
    std::map<Integer, Node> graph;
    for (const auto& edge : edges) {
        auto& source = graph[edge.source];
        source.edge = &edge;
        ++source.outgoing;
        ++graph[edge.target].incoming;
    }
    Values result;
    for (const auto& [id, first] : graph) {
        if (first.incoming != 0) continue;
        const Node* node = &first;
        std::size_t length = 0;
        double minimum = 1.0;
        bool valid = true;
        while (node->outgoing == 1) {
            const auto& edge = *node->edge;
            node = &graph.at(edge.target);
            if (node->incoming != 1 || (bottleneck && (!edge.causal || !(edge.quality > 0.0 && edge.quality <= 1.0)))) {
                valid = false;
                break;
            }
            minimum = std::min(minimum, edge.quality);
            ++length;
        }
        if (valid && node->outgoing == 0 && node->incoming == 1 && length >= (bottleneck ? 2u : 1u))
            result.push_back(bottleneck ? minimum : static_cast<double>(length));
    }
    return result;
}

Observations structural_observations(const StockDay& day, const Evaluation& eval, const Scales& scales) {
    using namespace sse340;
    Observations out{{"f16.queue_improvement_ratio", {}}, {"f16.price_priority_ticks", {}},
        {"f31.bottleneck_quality", {}}, {"lambda42.best_R", {}}, {"lambda42_px", {}}, {"lambda42_act", {}},
        {"f85.two_sided_best_depth", {}}, {"lambda_RV.v32", {}}, {"p03.depletion", {}}};
    const auto& stock = eval.candidates;
    auto pair = pair_options(scales);
    const auto priority = match_opening_candidates(stock, pair,
        {OpeningPairSequence::both, OpeningPairQuantity::residual, false, false, true});
    for (const auto& row : priority) {
        const auto& retreat = stock.retreats[row.candidate.retreat];
        const auto& replacement = stock.orders[row.candidate.replacement];
        const auto ahead = retreat.prestate->qty_ahead;
        const auto next = replacement.prestate->qty_ahead;
        if (ahead >= 0 && next >= 0) {
            if (row.candidate.directed == 0 && ahead > next)
                out.at("f16.queue_improvement_ratio").push_back(static_cast<double>(ahead - next) / ahead);
            out.at("f16.price_priority_ticks").push_back(row.candidate.directed);
        }
    }
    std::vector<PathEdge> paths;
    for (const auto& row : match_opening_candidates(stock, pair)) {
        const auto& retreat = stock.retreats[row.candidate.retreat];
        const auto& replacement = *stock.orders[row.candidate.replacement].life;
        paths.push_back({stock.orders[retreat.owner].life->order_id, replacement.order_id,
            row.score, retreat.sequence < replacement.submit_seq && retreat.timestamp <= replacement.submit_ts});
    }
    out["f31.bottleneck_quality"] = path_support(paths, true);
    const auto moves = opening_bbo_moves(day.replay, day.window, eval.prestate.get());
    for (auto active : {false, true}) {
        auto lanes = sse340::bbo_support(stock, moves, {pair, scales.price, 1.0, 0.0, active});
        lanes[0].insert(lanes[0].end(), lanes[1].begin(), lanes[1].end());
        if (!active) out["lambda42.best_R"] = lanes[0];
        out[active ? "lambda42_act" : "lambda42_px"] = std::move(lanes[0]);
    }
    collect_book_support(out, day, eval, scales);
    return out;
}

}  // namespace sse_calibration
