#include <algorithm>
#include <array>
#include <cstdint>
#include <span>
#include <unordered_map>
#include <vector>

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

namespace {
constexpr std::int64_t second = 1'000'000'000;
constexpr auto minute = 60 * second;
constexpr int opening = 570, morning_end = 690, afternoon = 780, closing = 897, end_of_day = 1440;
constexpr int order = 0, trade = 1, cancel = 2;
using Counts = std::array<std::uint64_t, 4>;

struct Columns {
    std::size_t rows;
    const std::int64_t* timestamps;
    const std::int32_t* channels;
    const std::int64_t* sequences;
    const std::int64_t* orders;
    const std::uint8_t* sides;
};

struct Identity {
    std::int64_t number;
    std::int32_t channel;
    bool operator==(const Identity&) const = default;
};

struct IdentityHash {
    std::size_t operator()(const Identity& value) const noexcept {
        return static_cast<std::uint64_t>(value.number) * 0x9e3779b97f4a7c15ULL ^ value.channel;
    }
};

struct Message {
    std::int64_t time;
    std::int64_t order_id;
    int table;
    std::uint8_t side;
    bool operator==(const Message&) const = default;
};

struct SideTimes {
    std::vector<std::int64_t> submits;
    std::vector<std::int64_t> cancels;
};

int section(int minute_of_day) {
    if (minute_of_day < opening) return 0;
    if (minute_of_day < morning_end) return 1;
    if (minute_of_day < afternoon) return 2;
    if (minute_of_day < closing) return 3;
    return 4;
}

void count_pairs(SideTimes& times, const std::array<std::size_t, end_of_day>& bin,
                 std::vector<Counts>& histogram) {
    if (!std::is_sorted(times.submits.begin(), times.submits.end()))
        std::sort(times.submits.begin(), times.submits.end());
    if (!std::is_sorted(times.cancels.begin(), times.cancels.end()))
        std::sort(times.cancels.begin(), times.cancels.end());

    // A pair first belongs to a prefix when its later submission is visible.
    auto left = times.cancels.begin();
    auto right = left;
    for (const auto submit : times.submits) {
        while (right != times.cancels.end() && *right < submit) ++right;
        while (left != right && *left < submit - second) ++left;
        histogram[bin[submit / minute]][3] += static_cast<std::uint64_t>(right - left);
    }
}
}

// One stock-day and three narrow Arrow projections. Cutoffs are exclusive clock minutes.
// 0: success; 1: malformed input; 2: conflicting sequence; 3: ambiguous order; 4: allocation failure.
extern "C" EXPORT int szse_intraday_counts(const Columns* tables, std::int64_t midnight,
    const int* cutoff_data, std::size_t cutoff_count, std::uint64_t* cumulative,
    std::uint64_t* phases, std::uint64_t* diagnostics) noexcept {
    const std::span<const int> cutoffs(cutoff_data, cutoff_count);
    if (cutoffs.empty() || cutoffs.front() < opening || cutoffs.back() > end_of_day ||
        std::adjacent_find(cutoffs.begin(), cutoffs.end(), std::greater_equal<int>{}) != cutoffs.end())
        return 1;
    try {
        std::array<std::size_t, end_of_day> bin{};
        std::size_t next = 0;
        for (int clock = 0; clock < end_of_day; ++clock) {
            while (next < cutoff_count && cutoffs[next] <= clock) ++next;
            bin[clock] = next;
        }

        std::vector<Counts> histogram(cutoff_count + 1);
        std::array<Counts, 3> outside{};
        std::array<std::array<SideTimes, 2>, 2> times;
        std::unordered_map<Identity, Message, IdentityHash> seen;
        std::unordered_map<Identity, std::uint8_t, IdentityHash> order_sides;
        seen.reserve(tables[order].rows + tables[trade].rows + tables[cancel].rows);
        order_sides.reserve(tables[order].rows);
        std::uint64_t duplicates = 0, unknown_cancels = 0;

        for (const int table : {order, trade, cancel}) {
            const auto& columns = tables[table];
            for (std::size_t row = 0; row < columns.rows; ++row) {
                const auto stamp = columns.timestamps[row];
                if (stamp < midnight || stamp - midnight >= end_of_day * minute) return 1;
                const auto time = stamp - midnight;
                const auto channel = columns.channels[row];
                const auto id = columns.orders ? columns.orders[row] : 0;
                const auto side = columns.sides ? columns.sides[row] : std::uint8_t{0};
                if (side > 2) return 1;
                const Message message{time, id, table, side};
                const auto [previous, fresh] = seen.emplace(Identity{columns.sequences[row], channel}, message);
                if (!fresh) {
                    if (previous->second != message) return 2;
                    ++duplicates;
                    continue;
                }
                const Identity origin{id, channel};
                if (table == order && !order_sides.emplace(origin, side).second) return 3;
                const auto clock = int(time / minute);
                const int phase = section(clock);
                std::uint8_t cancel_side = 0;
                if (table == cancel) {
                    const auto found = order_sides.find(origin);
                    if (found != order_sides.end()) cancel_side = found->second;
                    if (cancel_side == 0) ++unknown_cancels;
                }
                if (phase % 2 == 0) {
                    ++outside[phase / 2][table];
                    continue;
                }
                ++histogram[bin[clock]][table];
                auto& session = times[phase / 2];
                if (table == order && side != 0) session[side - 1].submits.push_back(time);
                if (table == cancel && cancel_side != 0) session[cancel_side - 1].cancels.push_back(time);
            }
        }

        for (auto& session : times)
            for (auto& side : session) count_pairs(side, bin, histogram);
        Counts prefix{};
        for (std::size_t i = 0; i < cutoff_count; ++i) {
            for (std::size_t j = 0; j < prefix.size(); ++j) prefix[j] += histogram[i][j];
            std::copy(prefix.begin(), prefix.end(), cumulative + i * prefix.size());
        }
        for (std::size_t i = 0; i < outside.size(); ++i)
            std::copy_n(outside[i].begin(), 3, phases + i * 3);
        diagnostics[0] = duplicates;
        diagnostics[1] = unknown_cancels;
        return 0;
    } catch (...) {
        return 4;
    }
}
