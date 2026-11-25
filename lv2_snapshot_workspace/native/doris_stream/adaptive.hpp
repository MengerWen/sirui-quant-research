#pragma once

#include "internal.hpp"

#include <algorithm>
#include <cmath>
#include <deque>
#include <limits>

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
        // 以 50 MiB 为目标，给页内密度变化预留字节余量。
        const auto target = std::min(50.0 * (1 << 20), .8 * admitted);
        const auto timely = pace ? pace * std::max(0.0, seconds_left - first) : target;
        const auto byte_target = std::max(std::min(minimum, admitted),
            std::min(target, timely));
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
        double bytes, first_row, transfer;
    };

    explicit Concurrency(double target) : target_(target) {}

    void capacity(unsigned limit) {
        if (limit == ceiling_) return;
        ceiling_ = limit;
        if (!limit) {
            if (level_ > 1) ++decreases_;
            level_ = 0;
            reference_ = {};
            rates_ = {};
            backoff_ = cooldown_ = 0;
            restart();
        } else if (!level_) {
            level_ = 1;
            restart();
        } else if (level_ > limit) {
            for (unsigned i = limit + 1; i <= level_; ++i) rates_[i].clear();
            level_ = limit;
            ++decreases_;
            restart();
        }
    }

    unsigned level() const { return level_; }
    std::uint64_t epoch() const { return epoch_; }

    void probe(unsigned available) {
        if (level_ && !trial_ && !cooldown_ && observations_ >= minimum_samples &&
                level_ < ceiling_ && level_ < available) {
            ++level_;
            restart();
            trial_ = true;
        }
    }

    void penalize() {
        if (level_ > 1) {
            rates_[level_].clear();
            --level_;
            ++decreases_;
            backoff_ = std::clamp(2 * backoff_, 8U, 64U);
            cooldown_ = backoff_;
            restart();
        }
    }

    void observe(const Sample& sample, std::uint64_t epoch, bool saturated) {
        if (epoch != epoch_ || !level_ || sample.first_row <= 0) return;
        auto& baseline = reference_.at(sample.table);
        const auto p95 = percentile(baseline, .95);
        const auto latency_limit = target_ > 0 ? target_ : std::max(1.5 * p95, p95 + .005);
        if (level_ > 1 && (target_ > 0 || p95 > 0) && sample.first_row > latency_limit) {
            penalize();
            return;
        }
        if (!saturated || sample.bytes <= 0 || sample.transfer < 0) return;
        if (level_ == 1) {
            push(baseline, sample);
            if (target_ > 0 && sample.first_row > target_) {
                observations_ = 0;
                return;
            }
        }
        if (baseline.empty()) return;
        push(rates_[level_], sample);
        ++observations_;
        if (cooldown_) --cooldown_;
        if (level_ == 1 || observations_ < minimum_samples) return;
        const auto marginal_gain = gain();
        if (marginal_gain && *marginal_gain < .10) {
            penalize();
            return;
        }
        if (trial_ && marginal_gain) {
            trial_ = false;
            backoff_ = 0;
            ++increases_;
        }
    }

    unsigned increases() const { return increases_; }
    unsigned decreases() const { return decreases_; }
private:
    using History = std::deque<Sample>;
    static constexpr unsigned minimum_samples = 3;
    static constexpr std::size_t history_size = 8;

    static void push(History& history, const Sample& sample) {
        if (history.size() == history_size) history.pop_front();
        history.push_back(sample);
    }

    static double percentile(const History& history, double fraction) {
        if (history.empty()) return 0;
        std::array<double, history_size> latencies{};
        std::transform(history.begin(), history.end(), latencies.begin(),
            [](const auto& sample) { return sample.first_row; });
        std::sort(latencies.begin(), latencies.begin() + history.size());
        return latencies[static_cast<std::size_t>(std::ceil(fraction * history.size())) - 1];
    }

    std::optional<double> gain() const {
        const auto& before = rates_[level_ - 1];
        const auto& after = rates_[level_];
        std::array<double, 3> first{}, cost{};
        for (std::size_t table = 0; table < reference_.size(); ++table) {
            const auto& baseline = reference_[table];
            if (baseline.empty()) continue;
            first[table] = percentile(baseline, .50);
            double bytes = 0, transfer = 0;
            for (const auto& sample : baseline) {
                bytes += sample.bytes;
                transfer += sample.transfer;
            }
            cost[table] = transfer / bytes;
        }
        // 折合为单路服务时间，比较不同页宽和表投影的吞吐。
        const auto rate = [&](const History& history, unsigned width) {
            double work = 0, wall = 0;
            unsigned count = 0;
            for (const auto& sample : history) {
                if (!first[sample.table]) continue;
                work += first[sample.table] + sample.bytes * cost[sample.table];
                wall += sample.first_row + sample.transfer;
                ++count;
            }
            return count >= minimum_samples ? width * work / wall : 0.;
        };
        const auto lower = rate(before, level_ - 1);
        const auto higher = rate(after, level_);
        if (!lower || !higher) return std::nullopt;
        return higher / lower - 1;
    }

    void restart() {
        ++epoch_;
        observations_ = 0;
        trial_ = false;
    }

    std::array<History, 3> reference_{};
    std::array<History, max_query_workers + 1> rates_{};
    double target_;
    std::uint64_t epoch_ = 0;
    unsigned level_ = 0, ceiling_ = 0, observations_ = 0, backoff_ = 0, cooldown_ = 0;
    unsigned increases_ = 0, decreases_ = 0;
    bool trial_ = false;
};
}
