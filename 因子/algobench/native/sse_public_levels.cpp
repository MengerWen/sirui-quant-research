#include <algorithm>
#include <cstdint>
#include <limits>
#include <map>
#include <new>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {
using Sequence = std::int64_t;
using Quantity = std::int64_t;
using OrderId = std::int64_t;
using Side = std::int8_t;
using Level = std::pair<Side, std::int64_t>;

struct RestingOrder {
    Sequence public_start;
    Level level;
};

struct Change {
    Sequence sequence;
    Level level;
    Quantity quantity;
};

bool add(Quantity& total, Quantity delta) {
    if ((delta > 0 && total > std::numeric_limits<Quantity>::max() - delta)
            || (delta < 0 && total < std::numeric_limits<Quantity>::min() - delta)) return false;
    total += delta;
    return true;
}
}

extern "C" std::int64_t sse_public_levels_abi() { return 1; }

extern "C" int sse_public_level_before(
        std::size_t orders, const std::int64_t* const* facts, const Side* order_side,
        std::size_t events, const std::int64_t* const* messages, const std::int8_t* kind,
        std::size_t queries, const std::int64_t* const* requests, const Side* query_side,
        Quantity* output) noexcept {
    try {
        if (!queries) return 0;
        std::unordered_map<OrderId, RestingOrder> resting;
        resting.reserve(orders);
        std::vector<Change> changes;
        changes.reserve(orders + events);
        for (std::size_t i = 0; i < orders; ++i) {
            const Level level{order_side[i], facts[2][i]};
            if (!resting.emplace(facts[0][i], RestingOrder{facts[1][i], level}).second) return 1;
            changes.push_back({facts[1][i], level, facts[3][i]});
        }
        const auto decrease = [&](OrderId id, Sequence seq, Quantity quantity) {
            const auto found = resting.find(id);
            if (found != resting.end() && found->second.public_start < seq)
                changes.push_back({seq, found->second.level, -quantity});
        };
        for (std::size_t i = 0; i < events; ++i) {
            const auto seq = messages[0][i], quantity = messages[1][i];
            if (kind[i] == 1) {
                decrease(messages[2][i], seq, quantity);
                decrease(messages[3][i], seq, quantity);
            } else if (kind[i] == 2) {
                decrease(messages[4][i], seq, quantity);
            }
        }
        std::stable_sort(changes.begin(), changes.end(), [](const Change& left, const Change& right) {
            return std::tie(left.sequence, left.level) < std::tie(right.sequence, right.level);
        });
        std::map<Level, Quantity> levels;
        std::size_t next = 0;
        const auto consume = [&] {
            const auto sequence = changes[next].sequence;
            const auto level = changes[next].level;
            Quantity delta = 0;
            do {
                if (!add(delta, changes[next].quantity)) return false;
                ++next;
            } while (next < changes.size() && changes[next].sequence == sequence && changes[next].level == level);
            auto& quantity = levels[level];
            return add(quantity, delta) && quantity >= 0;
        };
        for (std::size_t i = 0; i < queries; ++i) {
            while (next < changes.size() && changes[next].sequence < requests[0][i]) {
                if (!consume()) return 1;
            }
            const auto found = levels.find({query_side[i], requests[1][i]});
            output[i] = found == levels.end() ? 0 : found->second;
        }
        // A level may become invalid after the final pre-state request.
        while (next < changes.size()) {
            if (!consume()) return 1;
        }
        return 0;
    } catch (const std::bad_alloc&) {
        return 2;
    }
}
