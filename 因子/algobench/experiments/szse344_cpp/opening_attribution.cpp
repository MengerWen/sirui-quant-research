#include "opening_attribution.hpp"

#include <algorithm>
#include <bit>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string_view>

#include <openssl/evp.h>

namespace szse344 {
namespace {
constexpr std::array lifecycle{1, 2, 4, 5, 6};
constexpr std::array repost{8, 9, 7, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 34};
constexpr std::array chains{20, 21, 29, 22, 23, 24, 25, 30, 26, 27, 31, 28, 32, 35, 33};
constexpr std::array response{42, 43, 44, 45, 63, 64, 36, 46, 37, 47, 38, 39, 48, 49, 40, 50, 41, 51, 62,
    52, 53, 54, 55, 56, 57, 58, 59, 60, 61};
constexpr auto members = [] {
    std::array<int, lifecycle.size() + repost.size() + chains.size() + response.size()> result{};
    auto append = std::copy(lifecycle.begin(), lifecycle.end(), result.begin());
    append = std::copy(repost.begin(), repost.end(), append);
    append = std::copy(chains.begin(), chains.end(), append);
    std::copy(response.begin(), response.end(), append);
    return result;
}();
static_assert(members.size() == 63);
static_assert(std::endian::native == std::endian::little);
static_assert([] {
    std::array<bool, opening_scored_order_columns.size()> seen{};
    for (auto column : members) {
        if (seen[column]) return false;
        seen[column] = true;
    }
    return true;
}());

template<class Vector>
void update(EVP_MD_CTX* digest, const Vector& values) {
    if (!values.empty()
            && EVP_DigestUpdate(digest, values.data(), values.size() * sizeof(typename Vector::value_type)) != 1) {
        throw std::runtime_error("unable to hash opening order attribution");
    }
}

OpeningAttribution compare_group(std::span<const OpeningScoredOrder* const> orders, std::span<const int> group,
                                 std::int64_t group_index, std::int64_t side) {
    constexpr double negative = -std::numeric_limits<double>::infinity();
    std::vector<std::int64_t> ids;
    std::vector<std::uint64_t> tied;
    std::vector<double> maxima, runners;
    for (auto* storage : {&maxima, &runners}) storage->reserve(orders.size());
    ids.reserve(orders.size());
    tied.reserve(orders.size());
    OpeningAttribution proof{group_index, side, static_cast<std::int64_t>(orders.size()), 0, 0, {}};
    for (const auto* row : orders) {
        double first = negative, second = negative;
        std::uint64_t mask = 0;
        for (std::size_t i = 0; i < group.size(); ++i) {
            const auto column = group[i];
            if (!row->observed.test(column)) continue;
            const auto value = row->contributions[column];
            const auto bit = 1ULL << i;
            if (value > first) {
                second = first;
                first = value;
                mask = bit;
            } else {
                // NumPy maximum uses the last value on a tie, including signed zero.
                second = second > value ? second : value;
                if (value == first) {
                    first = value;
                    mask |= bit;
                }
            }
        }
        ids.push_back(row->id);
        tied.push_back(mask);
        maxima.push_back(first);
        runners.push_back(second);
        proof.observable += mask != 0;
        proof.positive += first > 0.0;
    }
    const std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> digest(EVP_MD_CTX_new(), EVP_MD_CTX_free);
    if (!digest || EVP_DigestInit_ex(digest.get(), EVP_sha256(), nullptr) != 1) {
        throw std::runtime_error("unable to initialize opening order attribution digest");
    }
    update(digest.get(), ids);
    update(digest.get(), tied);
    update(digest.get(), maxima);
    update(digest.get(), runners);
    std::array<unsigned char, 32> bytes;
    unsigned size = 0;
    if (EVP_DigestFinal_ex(digest.get(), bytes.data(), &size) != 1 || size != bytes.size()) {
        throw std::runtime_error("unable to finalize opening order attribution digest");
    }
    constexpr std::string_view hex = "0123456789abcdef";
    proof.digest.reserve(2 * bytes.size());
    for (auto value : bytes) {
        proof.digest.push_back(hex[value >> 4]);
        proof.digest.push_back(hex[value & 15]);
    }
    return proof;
}
}  // namespace

std::vector<OpeningAttribution> opening_attribution(std::span<const OpeningScoredOrder> orders) {
    const std::array<std::span<const int>, 5> groups{members, lifecycle, repost, chains, response};
    std::array<std::vector<const OpeningScoredOrder*>, 3> axes;
    for (const auto& row : orders) axes[row.side == Side::buy ? 0 : 1].push_back(&row);
    for (auto& side : axes) std::sort(side.begin(), side.end(), [](auto first, auto next) { return first->id < next->id; });
    constexpr std::array sides{1, -1, 0};
    std::vector<OpeningAttribution> output;
    for (std::size_t i = 0; i < groups.size(); ++i) {
        for (std::size_t side = 0; side < sides.size(); ++side) {
            output.push_back(compare_group(axes[side], groups[i], i, sides[side]));
        }
    }
    return output;
}

}  // namespace szse344
