#include "impact_query_v1.hpp"

#include <bit>
#include <cassert>
#include <iostream>
#include <random>

using namespace algobench::response_pruning;

int main() {
    constexpr std::int32_t count = 1027;
    std::vector<std::int64_t> offsets{0}, ids;
    std::vector<double> weighted;
    std::mt19937 random(344);
    for (std::int32_t i = 0; i < count; ++i) {
        if (i % 17) ids.push_back(i < 512 ? 0 : random() % 12);
        if (i % 3 == 0) ids.push_back(1);
        offsets.push_back(ids.size());
        weighted.push_back(i % 9 ? static_cast<double>(random() % 6) : std::numeric_limits<double>::quiet_NaN());
    }
    const TriggerAxis triggers{offsets, ids};
    const ExclusionIndexV1 index(triggers, weighted);
    const auto compare = [&](std::int32_t left, std::int32_t right, ExcludedTriggers excluded) {
        std::int32_t expected = -1;
        for (auto i = left; i < right; ++i) {
            if (weighted[i] > 0.0 && !triggers.contains(i, excluded.first)
                && (!excluded.two || !triggers.contains(i, excluded.second))
                && (expected < 0 || weighted[i] >= weighted[expected])) expected = i;
        }
        assert(index.query(left, right, excluded) == expected);
    };
    for (std::int32_t i = 0; i < 50000; ++i) {
        auto a = static_cast<std::int32_t>(random() % (count + 1));
        auto b = static_cast<std::int32_t>(random() % (count + 1));
        if (i % 2 == 0) std::swap(a, b);
        const auto first = static_cast<std::int64_t>(random() % 12);
        const auto second = static_cast<std::int64_t>(random() % 12);
        compare(std::min(a, b), std::max(a, b), {first, second, i % 3 != 0});
    }
    compare(0, 512, {0, 1, true});
    compare(0, count, {0, 1, true});
    compare(32, 32, {0, 0, false});
    compare(32, 31, {0, 0, false});

    for (const auto strength : {0.0, std::numeric_limits<double>::denorm_min(), 1e-300, 0.5, 1.0}) {
        for (const auto phase : {1.0, 1.1, 1e300}) {
            for (const auto decay : {0.0, std::numeric_limits<double>::denorm_min(), 0.5, 1.0}) {
                assert(weighted_decay_upper_v1(strength * phase, phase, decay) >= strength * decay);
            }
        }
    }
    ImpactChoiceV1 choice;
    choice.consider(-0.0, 120, 5);
    choice.consider(+0.0, 120, 4);
    assert(choice.sequence == 120 && choice.kind == 5 && std::signbit(choice.value));
    choice.consider(+0.0, 121, 2);
    choice.consider(-0.0, 121, 6);
    assert(choice.sequence == 121 && choice.kind == 6 && std::signbit(choice.value));
    std::cout << "50004 exclusion intervals, outward rounding, tie order and signed zero passed\n";
}
