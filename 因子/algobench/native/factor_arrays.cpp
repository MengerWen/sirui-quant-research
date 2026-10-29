#include <cmath>
#include <cstdint>
#include <limits>
#include <algorithm>
#include <new>
#include <unordered_map>
#include <vector>

extern "C" std::int64_t factor_arrays_abi() { return 1; }

extern "C" int factor_maximum_primitives(
    std::int64_t rows, std::int64_t members,
    const double* const* values, const std::int64_t* value_strides,
    const std::uint8_t* const* observed, const std::int64_t* observed_strides,
    double* maximum, double* runner_up, std::uint64_t* ties,
    std::int16_t* observed_count) {
    if (rows < 0 || members < 1 || members > 63) return 1;
    const double missing = -std::numeric_limits<double>::infinity();
    for (std::int64_t row = 0; row < rows; ++row) {
        double best = missing, second = missing;
        std::uint64_t bits = 0;
        std::int16_t count = 0;
        for (std::int64_t member = 0; member < members; ++member) {
            const auto* address = reinterpret_cast<const char*>(values[member])
                + row * value_strides[member];
            const double raw = *reinterpret_cast<const double*>(address);
            const bool valid = observed[member][row * observed_strides[member]] != 0
                && std::isfinite(raw);
            const double value = valid ? raw : missing;
            const bool greater = valid && value > best;
            const bool equal = valid && value == best;
            // NumPy maximum 在相等时保留右侧值，包括有符号零。
            second = greater ? best : (second > value ? second : value);
            const auto bit = std::uint64_t{1} << member;
            bits = greater ? bit : (equal ? bits | bit : bits);
            best = best > value ? best : value;
            count += static_cast<std::int16_t>(valid);
        }
        maximum[row] = best;
        runner_up[row] = second;
        ties[row] = bits;
        observed_count[row] = count;
    }
    return 0;
}

struct CancelKey {
    std::int64_t order, sequence;
    bool operator==(const CancelKey&) const = default;
};

struct CancelKeyHash {
    std::size_t operator()(const CancelKey& key) const noexcept {
        const auto left = static_cast<std::uint64_t>(key.order);
        const auto right = static_cast<std::uint64_t>(key.sequence);
        return left ^ (right + 0x9e3779b97f4a7c15ULL + (left << 6) + (left >> 2));
    }
};

extern "C" int factor_cancel_price(
    std::int64_t event_count, std::int64_t selected_count, std::int64_t key_count,
    bool exact_keys, const std::int64_t* times, const double* micro,
    const double* endpoint_micro, const double* spread,
    const std::int64_t* selected, const std::int64_t* cancel_times,
    const std::int64_t* endpoint_times, const std::int64_t* order_ids,
    const double* first_sequences, const std::int64_t* key_positions,
    const std::int64_t* key_orders, const std::int64_t* key_sequences,
    double tick_size, double* result, std::uint8_t* coverage) {
    try {
        std::unordered_map<CancelKey, std::int64_t, CancelKeyHash> offsets;
        if (exact_keys) {
            offsets.reserve(static_cast<std::size_t>(key_count));
            for (std::int64_t row = 0; row < key_count; ++row)
                offsets[{key_orders[row], key_sequences[row]}] = key_positions[row];
        }
        std::vector<std::int64_t> previous(static_cast<std::size_t>(event_count));
        std::int64_t last = -1;
        for (std::int64_t row = 0; row < event_count; ++row) {
            if (std::isfinite(endpoint_micro[row])) last = row;
            previous[row] = last;
        }
        for (std::int64_t row = 0; row < selected_count; ++row) {
            const auto position = selected[row];
            std::int64_t start = -1;
            if (exact_keys) {
                const double sequence = first_sequences[position];
                if (std::isfinite(sequence)) {
                    const auto found = offsets.find({order_ids[position], static_cast<std::int64_t>(sequence)});
                    if (found != offsets.end()) start = found->second;
                }
            } else {
                start = std::lower_bound(times, times + event_count, cancel_times[position]) - times;
            }
            const auto raw_stop = std::upper_bound(times, times + event_count, endpoint_times[position]) - times - 1;
            const auto stop = raw_stop < 0 ? -1 : previous[raw_stop];
            if (start < 0 || start >= event_count || stop < start
                    || !std::isfinite(micro[start]) || !std::isfinite(endpoint_micro[stop])
                    || !std::isfinite(spread[start])) continue;
            const double scale = std::max(spread[start], tick_size);
            result[position] = std::tanh((endpoint_micro[stop] - micro[start]) / scale);
            coverage[position] = 1;
        }
        return 0;
    } catch (const std::bad_alloc&) {
        return 2;
    }
}
