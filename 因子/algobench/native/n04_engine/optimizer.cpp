#include "optimizer.hpp"

#include <numeric>
#include <functional>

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
constexpr double lp_epsilon = 1e-10;
struct Tranche { std::size_t name; Row begin, end; double net_bp, reward; };
struct Range { Row lo = 0, hi = 0; };
struct Constraint {
    std::vector<double> per_lot;
    double rhs, guard;
};
struct Segment { const Tranche* tranche; Row begin, capacity; };
struct Resource { const Constraint* row; double left; };
enum class LpStatus { optimal, infeasible, incomplete };
struct Relaxation {
    std::vector<double> lots, prices;
    bool phase_one = false;
};

// The tableau supplies branching guidance and nonnegative dual prices. The
// search checks the bound separately, even if the tableau stops early.
class Tableau {
public:
    Tableau(std::size_t rows, std::size_t columns)
        : rows_(rows), columns_(columns), basic_(rows), nonbasic_(columns + 1),
          values_(rows + 2, std::vector<double>(columns + 2)) {
        for (std::size_t i = 0; i < rows_; ++i) {
            basic_[i] = columns_ + i;
            values_[i][columns_] = -1.;
        }
        std::iota(nonbasic_.begin(), nonbasic_.end(), std::size_t{0});
        nonbasic_.back() = artificial;
        values_[rows_ + 1][columns_] = 1.;
    }

    void coefficient(std::size_t row, std::size_t column, double value) { values_[row][column] = value; }
    void rhs(std::size_t row, double value) { values_[row].back() = value; }
    void reward(std::size_t column, double value) { values_[rows_][column] = -value; }

    LpStatus solve() {
        std::size_t least = 0;
        for (std::size_t i = 1; i < rows_; ++i)
            if (values_[i].back() < values_[least].back()) least = i;
        if (values_[least].back() < -lp_epsilon) {
            pivot(least, columns_);
            if (!optimize(rows_ + 1)) return LpStatus::incomplete;
            const auto auxiliary = values_[rows_ + 1].back();
            if (auxiliary < -lp_epsilon) return LpStatus::infeasible;
            if (auxiliary > lp_epsilon) return LpStatus::incomplete;
            for (std::size_t i = 0; i < rows_; ++i) {
                if (basic_[i] != artificial) continue;
                std::size_t enter = 0;
                for (std::size_t j = 1; j <= columns_; ++j)
                    if (std::abs(values_[i][j]) > std::abs(values_[i][enter])) enter = j;
                if (std::abs(values_[i][enter]) > lp_epsilon) pivot(i, enter);
            }
        }
        return optimize(rows_) ? LpStatus::optimal : LpStatus::incomplete;
    }

    void read_amounts(std::vector<double>& amounts) const {
        for (std::size_t i = 0; i < rows_; ++i)
            if (basic_[i] < columns_) amounts[basic_[i]] = values_[i].back();
    }

    void read_prices(std::vector<double>& prices, bool phase_one) const {
        const auto objective = rows_ + (phase_one ? 1 : 0);
        for (std::size_t j = 0; j <= columns_; ++j)
            if (nonbasic_[j] >= columns_ && nonbasic_[j] - columns_ < prices.size())
                prices[nonbasic_[j] - columns_] = std::max(0., values_[objective][j]);
    }

private:
    static constexpr auto artificial = std::numeric_limits<std::size_t>::max();

    void pivot(std::size_t row, std::size_t column) {
        const double inverse = 1. / values_[row][column];
        for (std::size_t i = 0; i < values_.size(); ++i) {
            if (i == row) continue;
            const double factor = values_[i][column] * inverse;
            for (std::size_t j = 0; j < values_[i].size(); ++j)
                if (j != column) values_[i][j] -= values_[row][j] * factor;
            values_[i][column] = -factor;
        }
        for (std::size_t j = 0; j < values_[row].size(); ++j)
            if (j != column) values_[row][j] *= inverse;
        values_[row][column] = inverse;
        std::swap(basic_[row], nonbasic_[column]);
    }

    bool optimize(std::size_t objective) {
        // Bland's rule also gives deterministic ties for identical tranches.
        for (std::size_t step = 0; step < 32 * (rows_ + columns_); ++step) {
            auto enter = columns_ + 1;
            for (std::size_t j = 0; j <= columns_; ++j) {
                if (nonbasic_[j] != artificial && values_[objective][j] < -lp_epsilon &&
                    (enter > columns_ || nonbasic_[j] < nonbasic_[enter])) enter = j;
            }
            if (enter > columns_) return true;
            auto leave = rows_;
            double best_ratio = 0.;
            for (std::size_t i = 0; i < rows_; ++i) {
                if (values_[i][enter] <= lp_epsilon) continue;
                const auto ratio = values_[i].back() / values_[i][enter];
                if (leave == rows_ || ratio < best_ratio - lp_epsilon ||
                    (std::abs(ratio - best_ratio) <= lp_epsilon && basic_[i] < basic_[leave])) {
                    leave = i;
                    best_ratio = ratio;
                }
            }
            if (leave == rows_) return false;
            pivot(leave, enter);
        }
        return false;
    }

    std::size_t rows_, columns_;
    std::vector<std::size_t> basic_, nonbasic_;
    std::vector<std::vector<double>> values_;
};

class Search {
public:
    Search(std::span<const AllocationCandidate> candidates, double cash, std::span<const ExposureBox> boxes, Row limit)
        : candidates_(candidates), cash_(cash), boxes_(boxes), limit_(limit), ranges_(candidates.size()),
          by_name_(candidates.size()) {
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
                const double bp = prior * (nominal / c.lot_cash);
                const double reward = c.lot_cash * (bp / 10000.);
                require(std::isfinite(reward), "Invalid marginal net yuan");
                tranches_.push_back({i, begin, begin + segment.lots, bp, reward});
                begin += segment.lots;
            }
            ranges_[i].hi = begin;
        }
        for (auto box : boxes) require(std::isfinite(box.lower) && std::isfinite(box.upper) &&
            box.lower <= box.upper, "Invalid exposure box");
        std::sort(tranches_.begin(), tranches_.end(), [](const Tranche& a, const Tranche& b) {
            if (a.net_bp != b.net_bp) return a.net_bp > b.net_bp;
            return std::pair(a.name, a.begin) < std::pair(b.name, b.begin);
        });
        for (const auto& t : tranches_) by_name_[t.name].push_back(&t);

        add_constraint(cash, [&](std::size_t i) { return candidates[i].lot_cash; });
        for (std::size_t k = 0; k < boxes.size(); ++k) {
            add_constraint(boxes[k].upper + exposure_slack,
                [&](std::size_t i) { return candidates[i].exposure_per_lot[k]; });
            add_constraint(-(boxes[k].lower - exposure_slack),
                [&](std::size_t i) { return -candidates[i].exposure_per_lot[k]; });
        }
    }

    Allocation run(bool partition = true) {
        std::vector<Row> caps;
        for (const auto range : ranges_) caps.push_back(range.hi);
        const std::vector<Row> zero(candidates_.size());
        const bool zero_feasible = accept(zero);
        auto order = std::vector<const Tranche*>();
        for (const auto& t : tranches_) order.push_back(&t);
        const auto cash_seed = greedy(order, false);
        const bool cash_seed_feasible = accept(cash_seed);
        if (accept(caps) || (cash_seed_feasible && exact_cash_fill(cash_seed))) {
            best_.search_nodes = 1;
            return best_;
        }

        if (zero_feasible && !boxes_.empty()) {
            // Preserve the ordinary cash water fill and seed with three feasible
            // orderings: return per cash, per lot, and per unit of box usage.
            accept(greedy(order, true));
            const auto reorder = [&](auto score) {
                std::stable_sort(order.begin(), order.end(), [&](const Tranche* a, const Tranche* b) {
                    return score(*a) > score(*b);
                });
                accept(greedy(order, true));
            };
            reorder([](const Tranche& t) { return t.reward; });
            std::vector<double> pressure(candidates_.size());
            for (std::size_t k = 1; k < constraints_.size(); ++k) {
                const auto& row = constraints_[k];
                if (redundant(row)) continue;
                for (std::size_t i = 0; i < pressure.size(); ++i)
                    pressure[i] = std::max(pressure[i], row.per_lot[i] / std::max(row.rhs, row.guard));
            }
            reorder([&](const Tranche& t) {
                return pressure[t.name] > 0. ? t.reward / pressure[t.name] :
                    std::numeric_limits<double>::infinity();
            });
            improve_seed();
        }

        if (!partition || !solve_components(caps)) improve();
        best_.search_nodes = nodes_;
        return best_;
    }

private:
    // Covers products, integer-to-double conversion and both the compensated
    // acceptance sum and the ordinary sum used in the certificate.
    static double roundoff(double magnitude, std::size_t operations) {
        constexpr double eps = std::numeric_limits<double>::epsilon();
        return std::nextafter((magnitude + std::numeric_limits<double>::min()) *
            (8. + 4. * static_cast<double>(operations)) * eps, std::numeric_limits<double>::infinity());
    }

    template<class Coefficient>
    void add_constraint(double rhs, Coefficient per_lot) {
        Constraint row{{}, rhs, 0.};
        double magnitude = 0.;
        for (std::size_t i = 0; i < ranges_.size(); ++i) {
            row.per_lot.push_back(per_lot(i));
            magnitude += static_cast<double>(ranges_[i].hi) * std::abs(row.per_lot.back());
        }
        row.guard = roundoff(std::abs(rhs) + magnitude, ranges_.size());
        constraints_.push_back(std::move(row));
    }

    bool redundant(const Constraint& row) const {
        double worst = 0.;
        for (std::size_t i = 0; i < ranges_.size(); ++i)
            worst += static_cast<double>(ranges_[i].hi) * std::max(0., row.per_lot[i]);
        return worst + row.guard <= row.rhs;
    }

    static Row fit_lots(double room, double unit, Row cap) {
        if (room <= 0.) return 0;
        return room >= static_cast<double>(cap) * unit ? cap : shares_floor(room / unit);
    }

    std::vector<Row> greedy(std::span<const Tranche* const> order, bool boxed) const {
        std::vector<Row> lots(candidates_.size());
        std::vector<double> room(constraints_.size());
        for (std::size_t k = 0; k < room.size(); ++k) room[k] = constraints_[k].rhs;
        const auto rows = boxed ? room.size() : std::size_t{1};
        for (const auto* t : order) {
            if (lots[t->name] != t->begin) continue;
            auto count = t->end - t->begin;
            for (std::size_t k = 0; k < rows; ++k) {
                const auto per = constraints_[k].per_lot[t->name];
                if (per > 0.) count = fit_lots(room[k], per, count);
            }
            lots[t->name] += count;
            for (std::size_t k = 0; k < rows; ++k)
                room[k] -= static_cast<double>(count) * constraints_[k].per_lot[t->name];
        }
        return lots;
    }

    bool exact_cash_fill(const std::vector<Row>& lots) const {
        double left = cash_;
        for (const auto& t : tranches_) {
            const auto count = std::clamp(lots[t.name] - t.begin, Row{0}, t.end - t.begin);
            const auto unit = candidates_[t.name].lot_cash;
            // Verify each product and subtraction exactly. Reject quantities
            // or prices for which the product residual could be lost.
            constexpr Row exact_integer = Row{1} << std::numeric_limits<double>::digits;
            if (count > exact_integer || unit < std::ldexp(std::numeric_limits<double>::min(), 53)) return false;
            const double n = static_cast<double>(count);
            const double spent = n * unit;
            if (spent > left || std::fma(n, unit, -spent) != 0.) return false;
            const auto remaining = left - spent;
            if (remaining - left != -spent) return false;
            left = remaining;
            if (left == 0.) return true;
            if (count < t.end - t.begin) return false;
        }
        return true;
    }

    double objective(const std::vector<Row>& lots) const {
        Sum net;
        for (const auto& t : tranches_) {
            const auto count = std::clamp(lots[t.name] - t.begin, Row{0}, t.end - t.begin);
            net.add(static_cast<double>(count) * candidates_[t.name].lot_cash * (t.net_bp / 10000.));
        }
        return net.value;
    }

    std::optional<std::size_t> violation(const std::vector<Row>& lots, double& cash_used) const {
        for (std::size_t k = 0; k < constraints_.size(); ++k) {
            Sum used;
            const auto& row = constraints_[k];
            for (std::size_t i = 0; i < lots.size(); ++i)
                if (lots[i] && row.per_lot[i] != 0.) used.add(static_cast<double>(lots[i]) * row.per_lot[i]);
            if (k == 0) cash_used = used.value;
            if (!std::isfinite(used.value) || used.value > row.rhs) return k;
        }
        return {};
    }

    bool accept(const std::vector<Row>& lots) {
        double cash_used = 0.;
        if (violation(lots, cash_used)) return false;
        const double net = objective(lots);
        require(std::isfinite(net), "Invalid allocation net yuan");
        if (!best_.feasible || net > best_.net_yuan) {
            best_.lots = lots;
            best_.cash = cash_used;
            best_.net_yuan = net;
            best_.feasible = true;
        }
        return true;
    }

    double marginal(std::size_t i, Row lot) const {
        for (const auto* t : by_name_[i])
            if (t->begin <= lot && lot < t->end) return t->reward;
        return 0.;
    }

    void improve_seed() {
        if (!best_.feasible) return;
        auto lots = best_.lots;
        double gain = 0.;
        for (std::size_t from = 0; from < lots.size(); ++from) {
            if (lots[from] == 0) continue;
            --lots[from];
            const auto lost = marginal(from, lots[from]);
            for (std::size_t to = 0; to < lots.size(); ++to) {
                if (to == from || lots[to] == ranges_[to].hi) continue;
                const auto delta = marginal(to, lots[to]) - lost;
                if (delta <= gain) continue;
                ++lots[to];
                if (accept(lots)) gain = delta;
                --lots[to];
            }
            ++lots[from];
        }
    }

    bool solve_components(std::vector<Row> caps) {
        if (!redundant(constraints_.front())) return false;
        std::vector<std::size_t> parent(caps.size());
        std::iota(parent.begin(), parent.end(), std::size_t{0});
        const auto root = [&](std::size_t i) {
            while (parent[i] != i) i = parent[i];
            return i;
        };
        std::vector<bool> bound(caps.size());
        std::vector<std::size_t> active_boxes;
        for (std::size_t k = 0; k < boxes_.size(); ++k) {
            if (redundant(constraints_[2 * k + 1]) && redundant(constraints_[2 * k + 2])) continue;
            active_boxes.push_back(k);
            std::optional<std::size_t> first;
            for (std::size_t i = 0; i < caps.size(); ++i) {
                if (!caps[i] || candidates_[i].exposure_per_lot[k] == 0.) continue;
                bound[i] = true;
                if (first) parent[root(i)] = root(*first);
                else first = i;
            }
            if (!first) return false;
        }
        std::vector<std::vector<std::size_t>> components(caps.size());
        for (std::size_t i = 0; i < caps.size(); ++i)
            if (bound[i]) components[root(i)].push_back(i);
        const auto nonempty = static_cast<std::size_t>(std::ranges::count_if(caps, [](Row cap) { return cap > 0; }));
        if (active_boxes.empty() || std::ranges::any_of(components, [&](const auto& c) {
            return c.size() == nonempty;
        })) return false;

        ++nodes_;
        for (const auto& component : components) {
            if (component.empty()) continue;
            std::vector<ExposureBox> boxes;
            std::vector<AllocationCandidate> candidates;
            for (auto i : component) {
                candidates.push_back(candidates_[i]);
                candidates.back().exposure_per_lot.clear();
            }
            for (auto k : active_boxes) {
                if (std::ranges::none_of(component, [&](auto i) { return candidates_[i].exposure_per_lot[k] != 0.; }))
                    continue;
                boxes.push_back(boxes_[k]);
                for (std::size_t j = 0; j < component.size(); ++j)
                    candidates[j].exposure_per_lot.push_back(candidates_[component[j]].exposure_per_lot[k]);
            }
            require(nodes_ < limit_, "Cannot certify integer allocation within search_nodes");
            const auto part = Search(candidates, cash_, boxes, limit_ - nodes_).run(false);
            nodes_ += part.search_nodes;
            if (!part.feasible) return !best_.feasible;
            for (std::size_t j = 0; j < component.size(); ++j) caps[component[j]] = part.lots[j];
        }
        // The global feasibility check also protects the certificate across
        // rounding at the interface between the component sums.
        return accept(caps);
    }

    Relaxation relax(std::span<const Segment> segments, std::span<const Resource> rows) const {
        Relaxation result;
        for (const auto range : ranges_) result.lots.push_back(static_cast<double>(range.lo));
        result.prices.resize(rows.size());
        if (rows.size() == 1) {
            const auto& per = rows.front().row->per_lot;
            auto left = rows.front().left;
            std::vector<const Segment*> consumes;
            const auto ratio = [&](const Segment& s) { return s.tranche->reward / per[s.tranche->name]; };
            for (const auto& s : segments) {
                const auto i = s.tranche->name;
                if (per[i] > 0.) consumes.push_back(&s);
                else {
                    result.lots[i] += static_cast<double>(s.capacity);
                    left -= static_cast<double>(s.capacity) * per[i];
                }
            }
            std::stable_sort(consumes.begin(), consumes.end(), [&](const Segment* a, const Segment* b) {
                return ratio(*a) > ratio(*b);
            });
            for (const auto* s : consumes) {
                const auto i = s->tranche->name;
                const double count = std::min(static_cast<double>(s->capacity), std::max(0., left) / per[i]);
                result.lots[i] += count;
                left -= count * per[i];
                if (count < static_cast<double>(s->capacity)) {
                    result.prices[0] = ratio(*s);
                    break;
                }
            }
            return result;
        }

        // Fractional tranches have the same resource coefficients for a
        // given name. Concavity ensures that filling them in prefix order
        // can only raise the objective at the same total quantity.
        if (!rows.empty() && !segments.empty()) {
            Tableau lp(rows.size() + segments.size(), segments.size());
            std::vector<double> scale(rows.size());
            double objective_scale = 0.;
            for (const auto& s : segments) objective_scale = std::max(objective_scale, s.tranche->reward);
            for (std::size_t k = 0; k < rows.size(); ++k) {
                for (const auto& s : segments)
                    scale[k] = std::max(scale[k], std::abs(rows[k].row->per_lot[s.tranche->name]));
                if (scale[k] == 0.) scale[k] = 1.;
                lp.rhs(k, rows[k].left / scale[k]);
                for (std::size_t j = 0; j < segments.size(); ++j)
                    lp.coefficient(k, j, rows[k].row->per_lot[segments[j].tranche->name] / scale[k]);
            }
            for (std::size_t j = 0; j < segments.size(); ++j) {
                lp.coefficient(rows.size() + j, j, 1.);
                lp.rhs(rows.size() + j, static_cast<double>(segments[j].capacity));
                lp.reward(j, objective_scale > 0. ? segments[j].tranche->reward / objective_scale : 0.);
            }
            const auto status = lp.solve();
            result.phase_one = status == LpStatus::infeasible;
            if (status != LpStatus::incomplete) {
                lp.read_prices(result.prices, result.phase_one);
                const double price_scale = result.phase_one ? 1. : objective_scale;
                for (std::size_t k = 0; k < rows.size(); ++k)
                    result.prices[k] = result.prices[k] * price_scale / scale[k];
            }
            if (status == LpStatus::optimal) {
                std::vector<double> amounts(segments.size());
                lp.read_amounts(amounts);
                for (std::size_t j = 0; j < segments.size(); ++j)
                    result.lots[segments[j].tranche->name] +=
                        std::clamp(amounts[j], 0., static_cast<double>(segments[j].capacity));
                return result;
            }
        }
        // Without a verified certificate, continue the search. Follow
        // the unconstrained proposal, retaining phase-one prices for checking.
        for (std::size_t i = 0; i < ranges_.size(); ++i) result.lots[i] = static_cast<double>(ranges_[i].hi);
        return result;
    }

    static std::pair<double, double> reduced_reward(const Tranche& tranche, std::span<const Resource> rows,
                                                    std::span<const double> prices, bool phase_one = false) {
        double reduced = phase_one ? 0. : tranche.reward, scale = std::abs(reduced);
        for (std::size_t k = 0; k < rows.size(); ++k) {
            const double charge = prices[k] * rows[k].row->per_lot[tranche.name];
            reduced -= charge;
            scale += std::abs(charge);
        }
        return {reduced, scale};
    }

    double upper_bound(std::span<const Segment> segments, std::span<const Resource> rows,
                       std::span<const double> prices, double fixed, bool phase_one = false) const {
        // For any nonnegative lambda, the objective is at most
        // fixed + lambda * slack + sum(capacity * max(0, reduced reward)).
        // The same bound with a zero objective certifies infeasibility
        // when it is strictly negative.
        double upper = fixed, magnitude = std::abs(fixed);
        for (std::size_t k = 0; k < rows.size(); ++k) {
            if (!std::isfinite(prices[k])) return std::numeric_limits<double>::infinity();
            const double term = prices[k] * (rows[k].left + rows[k].row->guard);
            upper += term;
            magnitude += std::abs(term);
        }
        for (const auto& s : segments) {
            const auto [reduced, scale] = reduced_reward(*s.tranche, rows, prices, phase_one);
            const auto quantity = static_cast<double>(s.capacity);
            upper += quantity * std::max(0., reduced);
            magnitude += quantity * scale;
        }
        return std::nextafter(upper + roundoff(magnitude, segments.size() + tranches_.size() + rows.size()),
                              std::numeric_limits<double>::infinity());
    }

    bool tighten(std::span<const Segment> segments, std::span<const Resource> rows,
                 std::span<const double> prices, double upper) {
        if (!best_.feasible || !std::isfinite(upper)) return false;
        const double infinity = std::numeric_limits<double>::infinity();
        const double gap = std::nextafter(upper - best_.net_yuan, infinity);
        bool changed = false;
        for (const auto& segment : segments) {
            const auto& t = *segment.tranche;
            const auto [reward, scale] = reduced_reward(t, rows, prices);
            // Moving any integral lot away from its Lagrangian optimum loses
            // at least this much. Round the loss down and the usable gap up.
            const double loss = std::nextafter(std::abs(reward) - roundoff(scale, rows.size()), 0.);
            if (!(loss > 0.)) continue;
            const double allowed = std::nextafter(gap / loss, infinity);
            if (allowed >= static_cast<double>(segment.capacity)) continue;
            const auto keep = shares_floor(allowed);
            auto& range = ranges_[t.name];
            const auto lo = reward > 0. ? std::max(range.lo, segment.begin + segment.capacity - keep) : range.lo;
            const auto hi = reward < 0. ? std::min(range.hi, segment.begin + keep) : range.hi;
            changed |= lo != range.lo || hi != range.hi;
            range = {lo, hi};
        }
        return changed;
    }

    std::optional<std::pair<std::size_t, Row>> branch() {
        for (;;) {
            bool tightened = false;
            const auto split = branch_node(tightened);
            if (!tightened) return split;
            if (std::ranges::any_of(ranges_, [](auto range) { return range.lo > range.hi; })) return {};
        }
    }

    std::optional<std::pair<std::size_t, Row>> branch_node(bool& tightened) {
        require(++nodes_ <= limit_, "Cannot certify integer allocation within search_nodes");
        std::vector<Resource> rows;
        for (const auto& constraint : constraints_) {
            double fixed = 0., low = 0., high = 0.;
            for (std::size_t i = 0; i < ranges_.size(); ++i) {
                const auto per = constraint.per_lot[i];
                fixed += static_cast<double>(ranges_[i].lo) * per;
                const auto term = static_cast<double>(ranges_[i].hi - ranges_[i].lo) * per;
                low += std::min(0., term);
                high += std::max(0., term);
            }
            if (fixed + low > constraint.rhs + constraint.guard) return {};
            if (fixed + high + constraint.guard > constraint.rhs)
                rows.push_back({&constraint, constraint.rhs - fixed});
        }
        std::vector<Segment> segments;
        double fixed = 0.;
        for (const auto& t : tranches_) {
            const auto range = ranges_[t.name];
            const auto count = std::clamp(range.lo - t.begin, Row{0}, t.end - t.begin);
            fixed += static_cast<double>(count) * t.reward;
            const auto begin = std::max(range.lo, t.begin);
            const auto capacity = std::min(range.hi, t.end) - begin;
            if (capacity > 0) segments.push_back({&t, begin, capacity});
        }
        auto relaxation = relax(segments, rows);
        if (relaxation.phase_one) {
            if (upper_bound(segments, rows, relaxation.prices, 0., true) < 0.) return {};
            std::ranges::fill(relaxation.prices, 0.);
        }
        const double upper = upper_bound(segments, rows, relaxation.prices, fixed);
        if (best_.feasible && upper <= best_.net_yuan) return {};

        std::vector<Row> rounded;
        std::optional<std::pair<std::size_t, Row>> fractional;
        double fractionality = 0.;
        for (std::size_t i = 0; i < ranges_.size(); ++i) {
            const auto [lo, hi] = ranges_[i];
            const auto clamp = [&](double value) {
                if (value <= static_cast<double>(lo)) return lo;
                if (value >= static_cast<double>(hi)) return hi;
                return shares_floor(value);
            };
            const double q = std::isfinite(relaxation.lots[i]) ? relaxation.lots[i] : static_cast<double>(hi);
            const auto nearest = clamp(std::round(q));
            rounded.push_back(nearest);
            const double error = std::abs(q - static_cast<double>(nearest));
            const auto floor = clamp(std::floor(q));
            if (floor < hi && error > std::max(1e-9, fractionality)) {
                fractionality = error;
                fractional = {i, floor};
            }
        }
        const bool feasible = accept(rounded);
        if (feasible && std::ranges::equal(rounded, ranges_, {}, std::identity{}, &Range::hi)) return {};
        if (best_.feasible && upper <= best_.net_yuan) return {};
        tightened = tighten(segments, rows, relaxation.prices, upper);
        if (tightened) return {};
        if (fractional) return fractional;

        double cash_used = 0.;
        const auto violated = violation(rounded, cash_used);
        std::optional<std::pair<std::size_t, Row>> selected;
        double impact = 0.;
        for (std::size_t i = 0; i < ranges_.size(); ++i) {
            const auto [lo, hi] = ranges_[i];
            if (lo == hi) continue;
            const double per = violated ? constraints_[*violated].per_lot[i] : 1.;
            if (per <= 0.) continue;
            const auto span = hi - lo;
            const double potential = per * static_cast<double>(span);
            if (potential > impact) {
                impact = potential;
                const auto split = violated ? lo + span / 2 :
                    (rounded[i] == lo ? lo : rounded[i] - 1);
                selected = {i, split};
            }
        }
        if (selected || !violated) return selected;
        // A forced position may require a hedge when no contributor to
        // the violated side can move. Only opposite-signed names can repair it.
        for (std::size_t i = 0; i < ranges_.size(); ++i) {
            const auto range = ranges_[i];
            if (range.lo < range.hi && constraints_[*violated].per_lot[i] < 0.)
                return std::pair(i, range.lo + (range.hi - range.lo) / 2);
        }
        return {};
    }

    void improve() {
        struct Frame { std::size_t index; std::vector<Range> prior; Row split; bool upper = false; };
        std::vector<Frame> frames;
        while (true) {
            if (const auto split = branch()) {
                const auto [i, q] = *split;
                frames.push_back({i, ranges_, q});
                ranges_[i].hi = q;
                continue;
            }
            while (!frames.empty() && frames.back().upper) frames.pop_back();
            if (frames.empty()) return;
            auto& next = frames.back();
            next.upper = true;
            ranges_ = std::move(next.prior);
            ranges_[next.index].lo = next.split + 1;
        }
    }

    std::span<const AllocationCandidate> candidates_;
    double cash_;
    std::span<const ExposureBox> boxes_;
    Row limit_, nodes_ = 0;
    std::vector<Range> ranges_;
    std::vector<Tranche> tranches_;
    std::vector<std::vector<const Tranche*>> by_name_;
    std::vector<Constraint> constraints_;
    Allocation best_;
};
}  // namespace

Allocation allocate(std::span<const AllocationCandidate> candidates, double cash,
                    std::span<const ExposureBox> risk_boxes, Row search_nodes) {
    require(std::isfinite(cash) && cash >= 0. && search_nodes > 0, "Invalid allocation envelope");
    return Search(candidates, cash, risk_boxes, search_nodes).run();
}
}
