#include "optimizer.hpp"

#include <numeric>
#include <queue>

namespace n04::v2 {
std::vector<double> score_weights(std::span<const double> scores, const AllocationConfig& config) {
    std::vector<double> weights(scores.size(), 1.);
    if (scores.empty() || config.mode != Allocator::score_weight) return weights;
    for (double score : scores) require(std::isfinite(score), "Invalid allocation score");
    const auto [low, high] = std::minmax_element(scores.begin(), scores.end());
    if (*low == *high) return weights;
    if (config.weighting == ScoreWeight::rank) {
        std::vector<std::size_t> order(scores.size());
        std::iota(order.begin(), order.end(), std::size_t{0});
        std::sort(order.begin(), order.end(), [&](auto a, auto b) { return scores[a] < scores[b]; });
        for (std::size_t i = 0; i < order.size();) {
            std::size_t end = i + 1;
            while (end < order.size() && scores[order[end]] == scores[order[i]]) ++end;
            const auto average_rank = (static_cast<double>(i) + static_cast<double>(end) + 1.) / 2.;
            for (; i < end; ++i) weights[order[i]] = average_rank;
        }
    } else if (config.weighting == ScoreWeight::softmax) {
        for (std::size_t i = 0; i < scores.size(); ++i) weights[i] = std::exp((scores[i] - *high) / config.temperature);
    } else {
        const auto scale = std::max(std::abs(*low), std::abs(*high));
        const auto lower = *low / scale;
        const auto range = *high / scale - lower;
        for (std::size_t i = 0; i < scores.size(); ++i)
            weights[i] = std::pow((scores[i] / scale - lower) / range, config.exponent);
    }
    return weights;
}

std::vector<MarginalLots> lot_curve(std::span<const ImpactSegment> impact, Row lot, Row max_lots,
                                    double alpha_bp, double fees_bp, double min_net_bp) {
    require(lot > 0 && max_lots >= 0 && std::isfinite(alpha_bp), "Invalid lot curve parameters");
    std::vector<MarginalLots> result;
    Row carry = 0;
    double carry_cost = 0.;
    const auto append = [&](Row count, double cost_bp) {
        const double net = alpha_bp - fees_bp - cost_bp;
        if (net < min_net_bp || net <= 0.) return false;
        if (result.empty() || result.back().net_bp != net) result.push_back({count, net});
        else result.back().lots += count;
        max_lots -= count;
        return true;
    };
    double previous = 0.;
    for (const auto& level : impact) {
        require(level.shares > 0 && std::isfinite(level.marginal_bp) && level.marginal_bp >= previous,
                "Impact curve must have nondecreasing marginal cost");
        if (max_lots == 0) break;
        previous = level.marginal_bp;
        Row remaining = level.shares;
        if (carry) {
            const auto consume = std::min(lot - carry, remaining);
            carry_cost += static_cast<double>(consume) * previous;
            carry += consume;
            remaining -= consume;
            if (carry < lot) continue;
            if (!append(1, carry_cost / static_cast<double>(lot))) break;
            carry = 0;
            if (max_lots == 0) break;
        }
        const auto whole = std::min(max_lots, remaining / lot);
        if (whole && !append(whole, previous)) break;
        carry = remaining % lot;
        carry_cost = static_cast<double>(carry) * previous;
    }
    return result;
}

namespace {
constexpr double exposure_slack = 1e-12;
struct Tranche { std::size_t name; Row begin, end; double net_bp; };
struct Range { Row lo, hi; };

class Search {
public:
    Search(std::span<const AllocationCandidate> candidates, double cash, std::span<const ExposureBox> boxes, Row limit)
        : candidates_(candidates), cash_(cash), boxes_(boxes), limit_(limit), ranges_(candidates.size()) {
        for (std::size_t i = 0; i < candidates.size(); ++i) {
            const auto& c = candidates[i];
            require(positive(c.lot_cash) && c.exposure_per_lot.size() == boxes.size(), "Invalid optimizer candidate");
            const double nominal = std::isnan(c.reference_notional) ? c.lot_cash : c.reference_notional;
            require(positive(nominal) && nominal <= c.lot_cash, "Invalid lot reference notional");
            for (double x : c.exposure_per_lot) require(std::isfinite(x), "Invalid candidate exposure");
            Row begin = 0;
            double prior = std::numeric_limits<double>::infinity();
            for (const auto& segment : c.curve) {
                require(segment.lots > 0 && begin <= std::numeric_limits<Row>::max() - segment.lots &&
                    positive(segment.net_bp) && segment.net_bp <= prior + 1e-10, "Invalid concave net-return curve");
                prior = std::min(prior, segment.net_bp);
                tranches_.push_back({i, begin, begin + segment.lots, prior * (nominal / c.lot_cash)});
                begin += segment.lots;
            }
            ranges_[i].hi = begin;
        }
        for (auto box : boxes) require(std::isfinite(box.lower) && std::isfinite(box.upper) &&
            box.lower <= box.upper, "Invalid exposure box");
        const auto less = [](const Tranche& a, const Tranche& b) {
            if (a.net_bp != b.net_bp) return a.net_bp < b.net_bp;
            return std::pair(a.name, a.begin) > std::pair(b.name, b.begin);
        };
        std::priority_queue<Tranche, std::vector<Tranche>, decltype(less)> queue(less, std::move(tranches_));
        while (!queue.empty()) {
            tranches_.push_back(queue.top());
            queue.pop();
        }
    }

    Allocation run() {
        std::vector<Row> zero(candidates_.size());
        accept(zero);
        // First obtain the integer water-fill incumbent, allowing later cheaper tranches to use the remainder.
        std::vector<Row> greedy(candidates_.size());
        double left = cash_;
        for (const auto& t : tranches_) {
            if (greedy[t.name] != t.begin) continue;
            const double unit = candidates_[t.name].lot_cash;
            const auto count = fit_lots(left, unit, t.end - t.begin);
            greedy[t.name] += count;
            left -= static_cast<double>(count) * unit;
        }
        accept(greedy);
        improve();
        best_.search_nodes = nodes_;
        return best_;
    }
private:
    static Row fit_lots(double cash, double unit, Row cap) {
        if (cash <= 0.) return 0;
        return cash >= static_cast<double>(cap) * unit ? cap : shares_floor(cash / unit);
    }

    bool accept(const std::vector<Row>& lots) {
        Sum cost, net;
        std::vector<Sum> exposures(boxes_.size());
        for (std::size_t i = 0; i < lots.size(); ++i) {
            cost.add(static_cast<double>(lots[i]) * candidates_[i].lot_cash);
            for (std::size_t k = 0; k < boxes_.size(); ++k)
                exposures[k].add(static_cast<double>(lots[i]) * candidates_[i].exposure_per_lot[k]);
        }
        if (cost.value > cash_) return false;
        for (std::size_t k = 0; k < boxes_.size(); ++k)
            if (exposures[k].value < boxes_[k].lower - exposure_slack ||
                exposures[k].value > boxes_[k].upper + exposure_slack) return false;
        for (const auto& t : tranches_) {
            const auto count = std::clamp(lots[t.name] - t.begin, Row{0}, t.end - t.begin);
            net.add(static_cast<double>(count) * candidates_[t.name].lot_cash * (t.net_bp / 10000.));
        }
        if (!best_.feasible || net.value > best_.net_yuan) best_ = {lots, cost.value, net.value, 0, true};
        return true;
    }

    bool risk_possible() const {
        for (std::size_t k = 0; k < boxes_.size(); ++k) {
            Sum low, high;
            for (std::size_t i = 0; i < ranges_.size(); ++i) {
                const auto per = candidates_[i].exposure_per_lot[k];
                const double a = static_cast<double>(ranges_[i].lo) * per, b = static_cast<double>(ranges_[i].hi) * per;
                low.add(std::min(a, b));
                high.add(std::max(a, b));
            }
            if (low.value > boxes_[k].upper + exposure_slack || high.value < boxes_[k].lower - exposure_slack)
                return false;
        }
        return true;
    }

    std::optional<std::pair<std::size_t, Row>> branch() {
        require(++nodes_ <= limit_, "Cannot certify integer allocation within search_nodes");
        if (!risk_possible()) return {};
        std::vector<Row> relaxed;
        relaxed.reserve(ranges_.size());
        Sum used, upper;
        for (std::size_t i = 0; i < ranges_.size(); ++i) {
            relaxed.push_back(ranges_[i].lo);
            used.add(static_cast<double>(ranges_[i].lo) * candidates_[i].lot_cash);
        }
        if (used.value > cash_) return {};
        double left = cash_ - used.value;
        for (const auto& t : tranches_) {
            const auto fixed = std::clamp(ranges_[t.name].lo - t.begin, Row{0}, t.end - t.begin);
            upper.add(static_cast<double>(fixed) * candidates_[t.name].lot_cash * (t.net_bp / 10000.));
        }
        std::optional<std::size_t> fractional;
        for (const auto& t : tranches_) {
            const auto count = std::min(t.end, ranges_[t.name].hi) - std::max(t.begin, ranges_[t.name].lo);
            if (count <= 0 || left <= 0.) continue;
            const auto unit = candidates_[t.name].lot_cash;
            const auto whole = fit_lots(left, unit, count);
            relaxed[t.name] += whole;
            const auto spent = static_cast<double>(whole) * unit;
            upper.add(spent * (t.net_bp / 10000.));
            left -= spent;
            if (whole < count) {
                if (left > 0.) {
                    upper.add(left * (t.net_bp / 10000.));
                    fractional = t.name;
                }
                break;
            }
        }
        if (best_.feasible && upper.value <= best_.net_yuan) return {};
        if (accept(relaxed) && !fractional) return {};
        if (best_.feasible && upper.value <= best_.net_yuan) return {};
        if (fractional) return std::pair(*fractional, relaxed[*fractional]);
        // An integral relaxation that violates a box still gives a valid bound.
        std::size_t index = 0;
        Row width = 0;
        for (std::size_t i = 0; i < ranges_.size(); ++i) {
            const auto span = ranges_[i].hi - ranges_[i].lo;
            if (span > width) { width = span; index = i; }
        }
        if (width == 0) return {};
        return std::pair(index, ranges_[index].lo + width / 2);
    }

    void improve() {
        struct Frame { std::size_t index; Range prior; Row split; bool upper = false; };
        std::vector<Frame> frames;
        while (true) {
            if (const auto split = branch()) {
                const auto [i, q] = *split;
                frames.push_back({i, ranges_[i], q});
                ranges_[i].hi = q;
                continue;
            }
            while (!frames.empty() && frames.back().upper) {
                auto& done = frames.back();
                ranges_[done.index] = done.prior;
                frames.pop_back();
            }
            if (frames.empty()) return;
            auto& next = frames.back();
            next.upper = true;
            ranges_[next.index] = {next.split + 1, next.prior.hi};
        }
    }

    std::span<const AllocationCandidate> candidates_;
    double cash_;
    std::span<const ExposureBox> boxes_;
    Row limit_, nodes_ = 0;
    std::vector<Range> ranges_;
    std::vector<Tranche> tranches_;
    Allocation best_;
};
}  // namespace

Allocation allocate(std::span<const AllocationCandidate> candidates, double cash,
                    std::span<const ExposureBox> risk_boxes, Row search_nodes) {
    require(std::isfinite(cash) && cash >= 0. && search_nodes > 0, "Invalid allocation envelope");
    return Search(candidates, cash, risk_boxes, search_nodes).run();
}
}
