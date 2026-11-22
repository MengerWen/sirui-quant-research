#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <queue>
#include <vector>

#ifdef _WIN32
#define MERGE_EXPORT __declspec(dllexport)
#else
#define MERGE_EXPORT
#endif

namespace {
// Error-free partials and the final half-even correction follow the frozen
// _append_positive_partial / _finish_positive_partials calibration contract.
class ExactSum {
public:
    void clear() { parts_.clear(); }
    void add(double value) {
        size_t used = 0;
        for (double part : parts_) {
            if (std::abs(value) < std::abs(part)) std::swap(value, part);
            double high = value + part;
            double low = part - (high - value);
            if (low != 0.0) parts_[used++] = low;
            value = high;
        }
        parts_.resize(used);
        parts_.push_back(value);
    }
    double total() const {
        if (parts_.empty()) return 0.0;
        size_t i = parts_.size() - 1;
        double high = parts_[i];
        while (i > 0) {
            double value = high;
            double part = parts_[--i];
            high = value + part;
            double low = part - (high - value);
            if (low == 0.0) continue;
            if (i > 0 && std::signbit(low) == std::signbit(parts_[i - 1])) {
                double twice = low * 2.0;
                double rounded = high + twice;
                if (twice == rounded - high) high = rounded;
            }
            break;
        }
        return high;
    }
private:
    std::vector<double> parts_;
};

struct Cursor {
    double value;
    std::int64_t run;
    std::int64_t offset;
};

struct Greater {
    bool operator()(const Cursor& a, const Cursor& b) const {
        return a.value != b.value ? a.value > b.value : a.run > b.run;
    }
};
}

// Each input run is sorted and unique. Output buffers have space for the sum
// of the input lengths. Equal values inherit the first contributing run's bits.
extern "C" MERGE_EXPORT std::int64_t calibration_merge_support_v1(
    std::int64_t runs, const std::int64_t* lengths, const double* const* values,
    const double* const* weights, double* out_values, double* out_weights,
    std::int64_t capacity) noexcept {
    if (runs < 0 || capacity < 0 || (runs && (!lengths || !values || !weights)) ||
        (capacity && (!out_values || !out_weights))) return -1;
    try {
        std::priority_queue<Cursor, std::vector<Cursor>, Greater> queue;
        std::vector<double> denominators(runs);
        std::int64_t size = 0;
        ExactSum sum;
        for (std::int64_t r = 0; r < runs; ++r) {
            if (lengths[r] < 0 || lengths[r] > capacity - size) return -1;
            size += lengths[r];
            if (lengths[r] == 0) continue;
            if (!values[r] || !weights[r]) return -1;
            sum.clear();
            for (std::int64_t i = 0; i < lengths[r]; ++i) {
                if (!std::isfinite(values[r][i]) || !std::isfinite(weights[r][i]) || weights[r][i] <= 0 ||
                    (i > 0 && values[r][i] <= values[r][i - 1])) return -1;
                sum.add(weights[r][i]);
            }
            denominators[r] = sum.total();
            queue.push({values[r][0], r, 0});
        }
        const auto present = static_cast<double>(queue.size());
        for (double& total : denominators) total *= present;
        std::int64_t written = 0;
        std::vector<double> group;
        while (!queue.empty()) {
            const double value = queue.top().value;
            group.clear();
            do {
                Cursor current = queue.top();
                queue.pop();
                const auto run = current.run;
                group.push_back(weights[run][current.offset] / denominators[run]);
                if (++current.offset < lengths[run]) {
                    current.value = values[run][current.offset];
                    queue.push(current);
                }
            } while (!queue.empty() && queue.top().value == value);
            double weight = group.front();
            if (group.size() == 2) weight += group[1];
            else if (group.size() > 2) {
                std::sort(group.begin(), group.end());
                sum.clear();
                for (double term : group) sum.add(term);
                weight = sum.total();
            }
            if (!std::isfinite(weight) || weight <= 0) return -1;
            out_values[written] = value;
            out_weights[written++] = weight;
        }
        return written;
    } catch (...) {
        return -2;
    }
}

// Keep the frozen equal-run normalization, compensated prefix sum and exact final endpoint.
extern "C" MERGE_EXPORT int calibration_support_quantiles_v1(
        std::int64_t count, const double* weights, std::int64_t requests,
        const double* probabilities, std::int64_t* positions, int normalize) noexcept {
    if (count <= 0 || requests <= 0 || !weights || !probabilities || !positions ||
            (normalize != 0 && normalize != 1)) return -1;
    try {
        ExactSum sum;
        double divisor = 1.;
        if (normalize) {
            for (std::int64_t i = 0; i < count; ++i) sum.add(weights[i]);
            divisor = sum.total();
            if (!std::isfinite(divisor)) return -3;
            if (!(divisor > 0.)) return -1;
            sum.clear();
        }
        std::vector<double> cumulative(count);
        double running = 0., compensation = 0.;
        for (std::int64_t i = 0; i < count; ++i) {
            const double weight = normalize ? weights[i] / divisor : weights[i];
            if (!std::isfinite(weight) || !(weight > 0.)) return -1;
            sum.add(weight);
            const double corrected = weight - compensation;
            const double updated = running + corrected;
            compensation = (updated - running) - corrected;
            cumulative[i] = running = updated;
        }
        const double total = sum.total();
        if (!std::isfinite(total)) return -3;
        cumulative.back() = total;
        for (std::int64_t i = 0; i < requests; ++i) {
            if (!(probabilities[i] >= 0. && probabilities[i] <= 1.)) return -1;
            positions[i] = std::lower_bound(cumulative.begin(), cumulative.end(),
                probabilities[i] * total) - cumulative.begin();
        }
        return 0;
    } catch (...) {
        return -2;
    }
}
