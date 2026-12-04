#include "calibrator.hpp"

#include <chrono>

namespace n04::v2 {
namespace {
Row serial_day(Text date) {
    check_date(date);
    const auto part = [&](std::size_t start, std::size_t size) {
        int result = 0;
        for (char c : date.substr(start, size)) result = 10 * result + c - '0';
        return result;
    };
    using namespace std::chrono;
    return sys_days(year(part(0, 4)) / part(5, 2) / part(8, 2)).time_since_epoch().count();
}
}  // namespace

void Calibrator::advance(DecisionTime decision) {
    require(decision.clock >= 0 && decision.clock < day_ns &&
        (last_date_ < decision.date || (last_date_ == decision.date && last_clock_ <= decision.clock)),
        "PIT violation: calibration decisions must be time ordered");
    if (last_date_ != decision.date) {
        const auto day = serial_day(decision.date);
        if (config_.half_life_days > 0. && !last_date_.empty()) {
            weight_scale_ *= std::exp2(-static_cast<double>(day - last_day_) / config_.half_life_days);
            if (weight_scale_ < 1e-100) {
                for (auto& [score, bucket] : samples_) {
                    (void)score;
                    bucket = {{bucket.weight.value * weight_scale_}, {bucket.returns.value * weight_scale_}};
                }
                std::erase_if(samples_, [](const auto& sample) { return sample.second.weight.value == 0.; });
                weight_scale_ = 1.;
                dirty_ = true;
            }
        }
        last_date_ = decision.date;
        last_day_ = day;
    }
    last_clock_ = decision.clock;
}

void Calibrator::update(double score, const SettledLabel& label, DecisionTime decision) {
    const auto bp = 10000. * label.before(decision);
    require(std::isfinite(score) && std::isfinite(bp), "Invalid calibration observation");
    advance(decision);
    const auto age = config_.half_life_days > 0. ? static_cast<double>(last_day_ - serial_day(label.available_date)) : 0.;
    const double weight = config_.half_life_days > 0. ? std::exp2(-age / config_.half_life_days) / weight_scale_ : 1.;
    if (weight == 0.) return;
    auto& bucket = samples_[score];
    bucket.weight.add(weight);
    bucket.returns.add(bp * weight);
    require(std::isfinite(bucket.returns.value), "Calibration return overflow");
    ++samples_count_;
    dirty_ = true;
}

void Calibrator::fit() {
    if (!dirty_) return;
    levels_.clear();
    dirty_ = false;
    Sum total;
    for (const auto& sample : samples_) total.add(sample.second.weight.value);
    require(std::isfinite(total.value), "Calibration weight overflow");
    if (total.value == 0.) return;
    const double step = total.value / static_cast<double>(config_.buckets);
    std::size_t boundary = 1;
    Sum seen, weight, returns;
    for (auto it = samples_.begin(); it != samples_.end(); ++it) {
        const auto& [score, bucket] = *it;
        weight.add(bucket.weight.value);
        returns.add(bucket.returns.value);
        seen.add(bucket.weight.value);
        if (std::next(it) != samples_.end() && (boundary == config_.buckets ||
            seen.value < static_cast<double>(boundary) * step)) continue;
        levels_.push_back({score, weight.value, returns.value});
        weight = returns = {};
        while (boundary < config_.buckets && seen.value >= static_cast<double>(boundary) * step) ++boundary;
        while (config_.isotonic && levels_.size() > 1) {
            const auto right = levels_.back();
            auto& left = levels_[levels_.size() - 2];
            if (left.returns / left.weight <= right.returns / right.weight) break;
            left = {right.upper_score, left.weight + right.weight, left.returns + right.returns};
            levels_.pop_back();
        }
    }
}

std::optional<double> Calibrator::alpha_bp(double score, DecisionTime decision) {
    require(std::isfinite(score), "Invalid calibration score");
    advance(decision);
    if (samples_count_ < static_cast<Row>(config_.min_samples)) return {};
    fit();
    if (levels_.empty()) return {};
    const auto it = std::lower_bound(levels_.begin(), levels_.end(), score,
        [](const Level& level, double value) { return level.upper_score < value; });
    const auto& level = it == levels_.end() ? levels_.back() : *it;
    return level.returns / level.weight;
}

std::vector<ImpactSegment> impact_curve(const Snapshot& view, DecisionTime decision, const DayPrice& profile,
                                       Row side, const AllocationConfig& config, double min_price, double max_price,
                                       double execution_depth_fraction) {
    check_date(decision.date);
    const auto& snapshot = checked_prior(view, decision.clock);
    require(side == 1 || side == -1, "Invalid impact side");
    const auto& book = snapshot.book;
    require(book.levels >= 1 && book.levels <= book.asks.size(), "Invalid PIT order book depth");
    const auto bid = book.bids[0].price, ask = book.asks[0].price;
    if (!positive(bid) || !positive(ask) || bid >= ask) return {};
    const auto mid = bid + (ask - bid) / 2.;
    const auto& quotes = side == 1 ? book.asks : book.bids;
    const auto effective_depth_fraction = config.level_depth_fraction.value_or(execution_depth_fraction);
    std::vector<ImpactSegment> result;
    for (std::size_t level = 0; level < book.levels; ++level) {
        const auto& quote = quotes[level];
        if (!positive(quote.price) || quote.price < min_price || quote.price > max_price || quote.displayed <= 0) continue;
        const auto available = shares_floor(static_cast<double>(quote.displayed) * effective_depth_fraction);
        if (available <= 0) continue;
        const auto bp = static_cast<double>(side) * (quote.price - mid) / mid * 10000.;
        require(bp >= 0. && (result.empty() || bp >= result.back().marginal_bp), "Nonconvex visible impact curve");
        result.push_back({available, bp, quote.price});
    }
    if (result.empty() || config.historical_capacity_fraction == 0. || !positive(profile.historical_depth)) return result;
    check_date(profile.risk_date);
    require(profile.risk_date < decision.date, "PIT violation: impact profile date must precede decision date");
    require(positive(profile.adv) && profile.historical_participation >= 0. &&
        profile.historical_participation <= 1., "Incomplete prior depth/participation profile");
    const auto tail = shares_floor(config.historical_capacity_fraction *
        std::min(profile.historical_depth, profile.adv / mid * profile.historical_participation));
    const auto bp = result.back().marginal_bp + config.historical_marginal_bp;
    const auto price = mid * (1. + static_cast<double>(side) * bp / 10000.);
    if (tail > 0 && positive(price) && price >= min_price && price <= max_price) result.push_back({tail, bp, price});
    return result;
}
}
