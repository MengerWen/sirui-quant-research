#include <algorithm>
#include <cstdint>
#include <limits>
#include <new>
#include <stdexcept>
#include <vector>

#ifdef _WIN32
#define AUCTION_API extern "C" __declspec(dllexport)
#else
#define AUCTION_API extern "C"
#endif
#define AUCTION_TEXT_(x) #x
#define AUCTION_TEXT(x) AUCTION_TEXT_(x)

namespace {
using Integer = std::int64_t;
using Distance = std::uint64_t;
struct Level { Integer price, bid, ask; };
struct Match { Integer price, volume, imbalance; };
enum Policy { legacy, shenzhen, shanghai };

Integer sum(Integer left, Integer right) {
    if (right < 0 || right > std::numeric_limits<Integer>::max() - left)
        throw std::overflow_error("auction volume exceeds int64");
    return left + right;
}

Distance distance(Integer a, Integer b) {
    return a >= b ? Distance(a) - Distance(b) : Distance(b) - Distance(a);
}

Integer midpoint(Integer low, Integer high, Integer tick) {
    const auto spread = high - low;
    const auto floor = low + spread / 2;
    const auto remainder = floor % tick;
    const bool up = 2 * Distance(remainder) + Distance(spread % 2) >= Distance(tick);
    const auto base = floor - remainder;
    return up ? sum(base, tick) : base;
}

Match clear(Policy policy, Integer reference, Integer tick, Integer market_bid, Integer market_ask,
            const Integer* bids, std::size_t bid_count, const Integer* asks, std::size_t ask_count) {
    std::vector<Level> levels;
    if (ask_count > levels.max_size() || bid_count > levels.max_size() - ask_count)
        throw std::length_error("auction level count exceeds capacity");
    levels.reserve(bid_count + ask_count);
    Integer total_bid = market_bid;
    auto append = [&](const Integer* input, std::size_t n, bool bid) {
        for (std::size_t i = 0; i < n; ++i) {
            const auto price = input[2 * i], quantity = input[2 * i + 1];
            if (price < 0 || quantity < 0) throw std::invalid_argument("negative price or quantity");
            levels.push_back({price, bid ? quantity : 0, bid ? 0 : quantity});
            if (bid) total_bid = sum(total_bid, quantity);
        }
    };
    append(bids, bid_count, true);
    append(asks, ask_count, false);
    std::sort(levels.begin(), levels.end(), [](const Level& a, const Level& b) { return a.price < b.price; });

    Match chosen{};
    Integer demand = total_bid, supply = market_ask, lowest = 0, highest = 0;
    std::size_t tied = 0, closest = 0;
    Distance best_distance = 0;
    for (std::size_t i = 0; i < levels.size();) {
        const Integer price = levels[i].price;
        Integer bid = 0, ask = 0;
        do {
            bid = sum(bid, levels[i].bid);
            ask = sum(ask, levels[i].ask);
            ++i;
        } while (i < levels.size() && levels[i].price == price);
        const Integer lower_supply = supply;
        supply = sum(supply, ask);
        const Match row{price, std::min(demand, supply), demand - supply};
        const bool eligible = policy == legacy || std::max(demand - bid, lower_supply) <= row.volume;
        demand -= bid;
        if (!eligible || row.volume == 0) continue;
        const Distance imbalance = distance(row.imbalance, 0), prior = distance(chosen.imbalance, 0);
        const Distance gap = reference ? distance(price, reference) : 0;
        if (!tied || row.volume > chosen.volume || (row.volume == chosen.volume && imbalance < prior)) {
            chosen = row;
            lowest = highest = price;
            tied = closest = 1;
            best_distance = gap;
        } else if (row.volume == chosen.volume && imbalance == prior) {
            ++tied;
            highest = price;
            if (gap < best_distance) {
                best_distance = gap;
                closest = 1;
                chosen = row;
            } else if (gap == best_distance) {
                ++closest;
                if (policy == legacy) chosen = row;
            }
        }
    }
    if (tied < 2 || policy == legacy) return chosen;
    if (policy == shenzhen) {
        if (reference <= 0) throw std::domain_error("ambiguous Shenzhen auction requires a positive reference price");
        if (closest != 1) throw std::range_error("auction reference does not uniquely determine price");
        return chosen;
    }
    const Integer price = midpoint(lowest, highest, tick);
    demand = market_bid;
    supply = market_ask;
    for (const auto& level : levels) {
        if (level.price >= price) demand = sum(demand, level.bid);
        if (level.price <= price) supply = sum(supply, level.ask);
    }
    return {price, std::min(demand, supply), demand - supply};
}
} // namespace

AUCTION_API const char* indicative_auction_source() noexcept { return AUCTION_TEXT(AUCTION_SOURCE_HASH); }

// Each input consists of (price, quantity) pairs. Output is price, matched volume, signed imbalance.
AUCTION_API int indicative_auction_v1(int policy, Integer reference, Integer tick, Integer market_bid,
    Integer market_ask, const Integer* bids, std::size_t bid_count, const Integer* asks,
    std::size_t ask_count, Integer* output) noexcept {
    if (policy < legacy || policy > shanghai || tick <= 0 || market_bid < 0 || market_ask < 0 ||
        (policy != legacy && (market_bid || market_ask)) || !output || (bid_count && !bids) || (ask_count && !asks))
        return 1;
    try {
        const auto result = clear(static_cast<Policy>(policy), reference, tick, market_bid, market_ask,
                                  bids, bid_count, asks, ask_count);
        output[0] = result.price;
        output[1] = result.volume;
        output[2] = result.imbalance;
        return 0;
    } catch (const std::domain_error&) { return 2; }
      catch (const std::range_error&) { return 3; }
      catch (const std::overflow_error&) { return 4; }
      catch (const std::bad_alloc&) { return 5; }
      catch (const std::length_error&) { return 5; }
      catch (const std::invalid_argument&) { return 1; }
}

#ifdef AUCTION_CLI
#include "../../third_party/nlohmann-json/json.hpp"
#include <iostream>
#include <string>
using Json = nlohmann::json;

Integer integer(const Json& value) {
    if (!value.is_number_integer() || (value.is_number_unsigned() &&
        value.get<Distance>() > Distance(std::numeric_limits<Integer>::max())))
        throw std::invalid_argument("expected an int64");
    return value.get<Integer>();
}

std::vector<Integer> levels(const Json& rows) {
    if (!rows.is_array()) throw std::invalid_argument("expected book levels");
    std::vector<Integer> result;
    for (const auto& row : rows) {
        if (!row.is_array() || row.size() != 2) throw std::invalid_argument("expected [price, quantity]");
        result.push_back(integer(row.at(0)));
        result.push_back(integer(row.at(1)));
    }
    return result;
}

int main() {
    try {
        std::string line;
        while (std::getline(std::cin, line)) {
            const auto book = Json::parse(line);
            const auto policy = book.at("policy").get<std::string>();
            const int mode = policy == "XSHE" ? shenzhen : policy == "XSHG" ? shanghai :
                             policy == "legacy" ? legacy : -1;
            const auto bids = levels(book.at("bids")), asks = levels(book.at("asks"));
            Integer result[3]{};
            const int status = indicative_auction_v1(mode, integer(book.value("reference_price_i", Json(0))),
                integer(book.value("tick_size_i", Json(100))), integer(book.value("market_buy", Json(0))),
                integer(book.value("market_sell", Json(0))), bids.data(), bids.size()/2,
                asks.data(), asks.size()/2, result);
            if (status) {
                std::cout << Json{{"error_code", status}}.dump() << '\n';
            } else {
                std::cout << Json{{"price_i", result[0]}, {"matched_vol", result[1]}, {"imbalance", result[2]}}.dump() << '\n';
            }
        }
        return std::cin.bad() || !std::cout ? 1 : 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
#endif
