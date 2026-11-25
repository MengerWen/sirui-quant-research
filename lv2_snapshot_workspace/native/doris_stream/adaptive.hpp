#pragma once

#include "internal.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <numeric>

namespace sirui::doris_stream::detail {

inline constexpr std::uint64_t working_bytes(std::uint64_t wire_bytes) {
    // Tentative page reservation covers transport, decoded values and growth.
    return 3 * wire_bytes;
}

inline std::uint64_t page_load(const Metrics& m) {
    return std::max({m.bytes, m.text_wire_bytes, m.binary_wire_bytes});
}

class PageSizer {
public:
    void observe(const Metrics& sample, double weight, std::uint64_t retained_bytes = 0) {
        if (!weight) return;
        upper_retained_bytes_ = std::max(upper_retained_bytes_, retained_bytes / weight);
        if (sample.queries != 1 || sample.retries || sample.trading_window_wait_seconds > 0)
            return;
        const auto bytes = page_load(sample);
        upper_rows_ = std::max(upper_rows_, sample.read_rows / weight);
        upper_bytes_ = std::max(upper_bytes_, bytes / weight);
        if (bytes && sample.first_row_seconds > 0 && sample.after_first_row_seconds > 0) {
            useful_bytes_ += bytes;
            transfer_seconds_ += sample.after_first_row_seconds;
            first_row_seconds_ += sample.first_row_seconds;
            ++timed_;
        }
    }

    std::size_t width(const Plan& plan, std::span<const std::string> codes,
                      const Options& limits, double seconds_left) const {
        if (codes.empty()) return 0;
        if (!upper_bytes_) return std::min(codes.size(), plan.width);
        const auto admitted = std::min<double>(limits.max_bytes, limits.max_rows * upper_bytes_ / upper_rows_);
        const auto minimum = density_weight(plan, codes.front()) * upper_bytes_;
        const auto pace = timed_ ? useful_bytes_ / transfer_seconds_ : 0.0;
        const auto first = timed_ ? first_row_seconds_ / timed_ : 0.0;
        // Geometric mean balances per-query startup against time spent filling a
        // compliant page. The deadline and quiet-window horizon can only shrink it.
        const auto fill = pace ? std::min(std::sqrt(first * (admitted / pace)), seconds_left - first) : 0.0;
        const auto byte_target = std::max(std::min(minimum, admitted),
            std::min(admitted, pace ? pace * fill : admitted));
        double units = density_weight(plan, codes.front());
        std::size_t width = 1;
        while (width < codes.size()) {
            const auto next = units + density_weight(plan, codes[width]);
            if (next * upper_rows_ > limits.max_rows || next * upper_bytes_ > byte_target) break;
            units = next;
            ++width;
        }
        return width;
    }

    double bytes_per_weight() const { return upper_bytes_; }
    double window_bytes_per_weight() const { return std::max(upper_bytes_, upper_retained_bytes_); }

private:
    double upper_rows_ = 0, upper_bytes_ = 0, upper_retained_bytes_ = 0;
    double useful_bytes_ = 0, transfer_seconds_ = 0, first_row_seconds_ = 0;
    unsigned timed_ = 0;
};

class Concurrency {
public:
    struct Sample {
        std::size_t table;
        double page_bytes, aggregate_rate, first_row;
        double stock_bytes = 0;
    };

    explicit Concurrency(double target) : target_(target) {}

    void capacity(unsigned limit) {
        if (!limit) {
            if (level_ > 1) ++decreases_;
            level_ = 0;
            reference_ = {};
            reset();
        } else if (!level_) {
            level_ = 1;
        } else if (level_ > limit) {
            level_ = limit;
            ++decreases_;
            reset();
        } else if (limit == level_ && stage_) {
            reset();
        }
        ceiling_ = limit;
    }

    unsigned level() const { return level_; }
    unsigned probe_width() const { return std::min(ceiling_, level_ + (stage_ == 1 || stage_ == 2)); }
    bool can_probe(std::size_t table, unsigned available) const {
        return level_ && ceiling_ > level_ && available >= probe_width() && (!stage_ || table == block_[0].table);
    }

    void penalize() {
        if (level_ > 1) {
            --level_;
            ++decreases_;
        }
        reset();
    }

    bool latency_ok(std::size_t table, double latency, bool paired) {
        const auto& baseline = reference_.at(table);
        const auto limit = target_ > 0 ? target_ : baseline.high + (baseline.high - baseline.low);
        if ((target_ > 0 || baseline.high > 0) && latency > limit &&
                (level_ > 1 || (paired && (stage_ == 1 || stage_ == 2)))) {
            penalize();
            return false;
        }
        return true;
    }

    void observe(const Sample& sample, bool paired) {
        if (!latency_ok(sample.table, sample.first_row, paired)) return;
        auto& baseline = reference_.at(sample.table);
        const bool trial = paired && (stage_ == 1 || stage_ == 2);
        if (level_ == 1 && !trial) {
            baseline.low = std::min(baseline.low, sample.first_row);
            baseline.high = std::max(baseline.high, sample.first_row);
        }
        if (!paired) return;
        // Allow the variation explained by one indivisible stock. This also
        // filters out short groups at a block edge and projection changes.
        if (stage_ && !similar(sample, block_[0])) {
            reset();
            return;
        }
        block_[stage_++] = sample;
        if (stage_ != block_.size()) return;
        const auto lower_trial = std::min(block_[1].aggregate_rate, block_[2].aggregate_rate);
        const auto upper_base = std::max(block_[0].aggregate_rate, block_[3].aggregate_rate);
        stage_ = 0;
        if (lower_trial <= upper_base) {
            wins_ = 0;
            return;
        }
        // One-sided sign test on independent ABBA blocks. Five consecutive
        // strictly positive lower paired differences give p <= 1/32 at 95%.
        constexpr double alpha = 0.05;
        if (!wins_ || !similar(winning_baseline_, block_[0])) {
            wins_ = 0;
            winning_baseline_ = block_[0];
        }
        if (std::ldexp(1.0, -static_cast<int>(++wins_)) <= alpha) {
            ++level_;
            ++increases_;
            reset();
        }
    }

    unsigned increases() const { return increases_; }
    unsigned decreases() const { return decreases_; }
    void discard_probe() { reset(); }

private:
    static bool similar(const Sample& left, const Sample& right) {
        return left.table == right.table &&
            std::abs(left.page_bytes - right.page_bytes) <= std::min(left.stock_bytes, right.stock_bytes);
    }

    void reset() { stage_ = wins_ = 0; }

    struct Latency {
        double low = std::numeric_limits<double>::infinity(), high = 0;
    };
    std::array<Latency, 3> reference_{};
    std::array<Sample, 4> block_{};
    Sample winning_baseline_{};
    double target_;
    unsigned level_ = 1, ceiling_ = 1, stage_ = 0, wins_ = 0, increases_ = 0, decreases_ = 0;
};
}
