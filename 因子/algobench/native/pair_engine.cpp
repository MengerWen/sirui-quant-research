// 两市场共用的有界配对数值内核；索引句柄借用的输入由绑定层保持存活。
#include "pair_frozen_loop.hpp"
#include "kernels/f40_assignment/f40_assignment_v1.hpp"

#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <unordered_map>
#include <cmath>
#include <cfenv>
#include <cstddef>
#include <cstring>
#include <cstdint>
#include <chrono>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <deque>
#include <exception>
#include <functional>
#include <future>
#include <limits>
#include <memory>
#include <numeric>
#include <optional>
#include <queue>
#include <span>
#include <string>
#include <stdexcept>
#include <thread>
#include <tuple>
#include <type_traits>
#include <utility>
#include <vector>

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#endif

namespace {
thread_local std::string error;
constexpr double missing = std::numeric_limits<double>::quiet_NaN();

struct Signature {
    double wall, events, quantity, price, power, wt, wq, wp, quantity_gate, marketability;
    std::int64_t sequence, quantity_source, include_price;
};
static_assert(sizeof(Signature) == 104);

void numpy_unary(const NumpyLoop& loop, const double* input, std::span<double> output) {
    if (output.empty()) return;
    char* data[] = {reinterpret_cast<char*>(const_cast<double*>(input)), reinterpret_cast<char*>(output.data())};
    const std::intptr_t dimensions[] = {static_cast<std::intptr_t>(output.size())}, strides[] = {8, 8};
    if (loop.loop(loop.context, data, dimensions, strides, loop.auxdata) != 0)
        throw std::runtime_error("NumPy float64 unary loop failed");
}

void numpy_unary(const NumpyLoop& loop, std::span<double> values) {
    numpy_unary(loop, values.data(), values);
}

void numpy_power(const NumpyLoop& loop, std::vector<double>& values, double power) {
    if (values.empty() || power == 1.) return;
    char* data[] = {reinterpret_cast<char*>(values.data()), reinterpret_cast<char*>(&power),
        reinterpret_cast<char*>(values.data())};
    const std::intptr_t dimensions[] = {static_cast<std::intptr_t>(values.size())}, strides[] = {8, 0, 8};
    if (loop.loop(loop.context, data, dimensions, strides, loop.auxdata) != 0)
        throw std::runtime_error("NumPy float64 power loop failed");
}

struct Amplitude {
    const double* values;
    const std::int64_t* offsets;
    const double* maximum;
    const double* minimum;
    std::int64_t value_count;
};
struct BboVariant { Amplitude aggressive, retreat; double* best; };

std::uint32_t bbo_edge_hash(std::int64_t event, std::int64_t side, std::int64_t replacement) {
    const auto id = static_cast<std::uint64_t>(replacement);
    auto hash = static_cast<std::uint32_t>(id ^ (id >> 32)
        ^ (static_cast<std::uint64_t>(event)*2654435761ULL)
        ^ (static_cast<std::uint64_t>(side)*2246822519ULL));
    hash = (hash ^ (hash >> 16))*0x85ebca6bU;
    hash = (hash ^ (hash >> 13))*0xc2b2ae35U;
    return hash ^ (hash >> 16);
}

struct BboSlot {
    std::int64_t row;
    bool hash_matches;
};

template<class Graph, class Matches>
std::pair<std::int64_t, bool> find_or_insert_bbo_edge(Graph& graph, std::uint32_t hash, Matches matches) {
    auto index = hash & static_cast<std::uint64_t>(graph.slot_count-1);
    auto slot = graph.lookup_slot(index, hash);
    for (std::int64_t probe = 0; slot.row >= 0 && (!slot.hash_matches || !matches(slot.row)); ++probe) {
        if (probe >= graph.slot_count) throw std::invalid_argument("native BBO graph hash table is full");
        index = (index+1)&(graph.slot_count-1);
        slot = graph.lookup_slot(index, hash);
    }
    if (slot.row >= 0) return {slot.row, false};
    if (graph.prepare_insert()) {
        index = hash & static_cast<std::uint64_t>(graph.slot_count-1);
        while (graph.lookup_slot(index, hash).row >= 0) index = (index+1)&(graph.slot_count-1);
    }
    const auto row = graph.count++;
    graph.set_slot(index, row, hash);
    return {row, true};
}

template<class Graph>
void put_bbo_edge(Graph& graph, std::int64_t event, std::int64_t side, std::int64_t replacement, double score,
                  std::int64_t action_ts, std::int64_t action_seq, std::int64_t cancel,
                  std::int64_t new_ts, std::int64_t new_seq, std::int64_t ordinal) {
    const auto [row, inserted] = find_or_insert_bbo_edge(graph, bbo_edge_hash(event, side, replacement),
        [&](auto index) { return graph.at(0,index) == event && graph.at(1,index) == side
            && graph.at(2,index) == replacement; });
    if (inserted) {
        graph.at(0, row) = event; graph.at(1, row) = side; graph.at(2, row) = replacement;
    } else {
        if (score < graph.score(row)) return;
        if (score == graph.score(row)) {
            const auto next = std::tie(action_ts,action_seq,cancel);
            const auto previous = std::tie(graph.at(3,row),graph.at(4,row),graph.at(5,row));
            if (next >= previous) return;
        }
    }
    graph.score(row) = score;
    graph.at(3, row) = action_ts; graph.at(4, row) = action_seq; graph.at(5, row) = cancel;
    graph.at(6, row) = new_ts; graph.at(7, row) = new_seq; graph.at(8, row) = ordinal;
}

struct BboGraph {
    static constexpr std::int64_t packed_slots = -4;
    static constexpr auto empty_packed = std::numeric_limits<std::uint32_t>::max();
    void* slots;
    std::int64_t* data;
    double* scores;
    std::int64_t count, capacity, slot_count, slot_width;
    std::int64_t& at(std::int64_t column, std::int64_t row) { return data[column*capacity+row]; }
    void validate() const {
        if (count < 0 || capacity < count || slot_count < 2 || count >= slot_count || (slot_count & (slot_count-1)))
            throw std::invalid_argument("invalid native BBO graph dimensions");
        if ((slot_width != 4 && slot_width != 8 && slot_width != packed_slots)
                || (slot_width == 4 && count > compact_capacity)
                || (slot_width == packed_slots && (slot_count > 2*compact_capacity || count > slot_count/2)))
            throw std::invalid_argument("invalid native BBO graph index width");
    }
    std::int64_t slot_value(std::int64_t index) const {
        if (slot_width == packed_slots) {
            const auto value = static_cast<const std::uint32_t*>(slots)[index];
            return value == empty_packed ? -1 : static_cast<std::int64_t>(value & packed_row_mask());
        }
        if (slot_width == 4) return static_cast<const std::int32_t*>(slots)[index];
        return static_cast<const std::int64_t*>(slots)[index];
    }
    BboSlot lookup_slot(std::int64_t index, std::uint32_t hash) const {
        if (slot_width != packed_slots) return {slot_value(index), true};
        const auto value = static_cast<const std::uint32_t*>(slots)[index];
        if (value == empty_packed) return {-1, false};
        const auto mask = packed_row_mask();
        return {value & mask, ((value ^ hash) & ~mask) == 0};
    }
    void set_slot(std::int64_t index, std::int64_t row, std::uint32_t hash) {
        if (slot_width == packed_slots)
            static_cast<std::uint32_t*>(slots)[index] = (hash & ~packed_row_mask()) | static_cast<std::uint32_t>(row);
        else if (slot_width == 4) static_cast<std::int32_t*>(slots)[index] = static_cast<std::int32_t>(row);
        else static_cast<std::int64_t*>(slots)[index] = row;
    }
    void clear_slots() {
        if (slot_width == packed_slots) std::fill_n(static_cast<std::uint32_t*>(slots), slot_count, empty_packed);
        else if (slot_width == 4) std::fill_n(static_cast<std::int32_t*>(slots), slot_count, -1);
        else std::fill_n(static_cast<std::int64_t*>(slots), slot_count, -1);
    }
    double& score(std::int64_t row) { return scores[row]; }
    bool prepare_insert() {
        if (count >= capacity || (slot_width == 4 && count == compact_capacity)
                || (slot_width == packed_slots && count >= slot_count/2))
            throw std::invalid_argument("native BBO graph capacity exhausted");
        return false;
    }
    void put(std::int64_t event, std::int64_t side, std::int64_t replacement, double value,
             std::int64_t action_ts, std::int64_t action_seq, std::int64_t cancel,
             std::int64_t new_ts, std::int64_t new_seq, std::int64_t ordinal) {
        put_bbo_edge(*this, event, side, replacement, value, action_ts, action_seq, cancel, new_ts, new_seq, ordinal);
    }

private:
    static constexpr auto compact_capacity = std::int64_t{1} + std::numeric_limits<std::int32_t>::max();
    // At most half of the slots are occupied, so a row cannot encode the empty sentinel.
    std::uint32_t packed_row_mask() const { return static_cast<std::uint32_t>(slot_count-1); }
};
static_assert(sizeof(BboGraph) == 56);

double weighted(double value, double power) {
    return power == 1.0 ? value : std::pow(value, power);
}

double response_time_value(std::int64_t shock, std::int64_t action,
                          std::int64_t shock_seq, std::int64_t action_seq,
                          double wall_scale, double event_scale, double power,
                          std::int64_t boundary_start, std::int64_t boundary_end) {
    if (!(boundary_start <= shock && shock < boundary_end
          && boundary_start <= action && action < boundary_end)) return 0;
    const auto delta = static_cast<__int128>(action)-shock;
    auto seconds = delta / 1000000000;
    auto fraction = delta % 1000000000;
    if (fraction < 0) { --seconds; fraction += 1000000000; }
    const double wall = std::abs(static_cast<double>(seconds)
        + static_cast<double>(fraction / 1000) / 1000000.0);
    auto gap = static_cast<__int128>(action_seq)-shock_seq;
    if (gap < 0) gap = -gap;
    const double events = static_cast<double>(gap > 0 ? gap-1 : 0);
    return std::sqrt(std::exp(-weighted(wall/wall_scale, power))
        * std::exp(-weighted(events/event_scale, power)));
}

struct StrengthColumn {
    const double* dense;
    const void* positions;
    const double* values;
    std::int64_t count, index_width;
    double at(std::int64_t index) const {
        if (dense) return dense[index];
        std::int64_t left = 0, right = count;
        while (left < right) {
            const auto middle = left+(right-left)/2;
            const auto value = index_width == 4 ? static_cast<const std::int32_t*>(positions)[middle]
                : static_cast<const std::int64_t*>(positions)[middle];
            if (value < index) left = middle+1; else right = middle;
        }
        if (left == count) return 0;
        const auto value = index_width == 4 ? static_cast<const std::int32_t*>(positions)[left]
            : static_cast<const std::int64_t*>(positions)[left];
        return value == index ? values[left] : 0;
    }
};
static_assert(sizeof(StrengthColumn) == 40);

struct ResponseIndexConfig {
    std::int64_t events, rules, blocks, levels, block_size, index_width;
    std::int64_t boundary_start, boundary_end, evidence_start, lookback, cache_budget;
    double wall_scale, event_scale, power;
    const std::int64_t *timestamps, *sequences, *trigger_offsets, *trigger_ids;
    const void* sparse_levels;
    const double* weighted_values;
    const StrengthColumn* strengths;
};
static_assert(sizeof(ResponseIndexConfig) == 168);

struct ResponseCacheSlot {
    std::int64_t timestamp, sequence, side, rule, winner;
    double raw;
    std::atomic<std::uint8_t> ready{0};
};
static_assert(sizeof(ResponseCacheSlot) == 56);

struct ResponseRuleHit {
    std::int64_t winner = -1;
    double raw = 0.0;
    bool known = false;
};

using ResponseBounds = std::pair<std::int64_t, std::int64_t>;

std::uint64_t mix_key(std::uint64_t x) {
    x ^= x >> 30; x *= 0xbf58476d1ce4e5b9ULL;
    x ^= x >> 27; x *= 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

struct ResponseIndex {
    ResponseIndexConfig p;
    std::vector<StrengthColumn> strengths;
    std::unique_ptr<ResponseCacheSlot[]> cache;
    std::uint64_t capacity = 0;
    std::atomic<std::uint64_t> used{0};
    explicit ResponseIndex(const ResponseIndexConfig& config) : p(config),
        strengths(config.strengths, config.strengths+config.rules) {
        const auto maximum = static_cast<std::uint64_t>(p.cache_budget)/sizeof(ResponseCacheSlot);
        if (maximum >= 2) {
            capacity = 2;
            while (capacity <= maximum/2) capacity *= 2;
            cache = std::make_unique<ResponseCacheSlot[]>(capacity);
        }
    }
    std::int64_t retained() const { return sizeof(ResponseIndex)+strengths.size()*sizeof(StrengthColumn)
        +capacity*sizeof(ResponseCacheSlot); }
    std::uint64_t key(std::int64_t ts, std::int64_t seq, std::int64_t side, std::int64_t rule) const {
        return mix_key(static_cast<std::uint64_t>(ts)) ^ mix_key(static_cast<std::uint64_t>(seq)+0x9e3779b97f4a7c15ULL)
            ^ mix_key(static_cast<std::uint64_t>(side)*p.rules+rule+17);
    }
    bool cached(std::int64_t ts, std::int64_t seq, std::int64_t side, std::int64_t rule,
                std::int64_t& winner, double& raw) const {
        if (!capacity) return false;
        const auto hash = key(ts, seq, side, rule);
        for (std::uint64_t probe = 0; probe < capacity; ++probe) {
            const auto& slot = cache[(hash+probe)&(capacity-1)];
            const auto ready = slot.ready.load(std::memory_order_acquire);
            if (!ready) return false;
            if (ready == 2 && slot.timestamp == ts && slot.sequence == seq && slot.side == side && slot.rule == rule) {
                winner = slot.winner; raw = slot.raw; return true;
            }
        }
        return false;
    }
    void remember(std::int64_t ts, std::int64_t seq, std::int64_t side, std::int64_t rule,
                  std::int64_t winner, double raw) {
        if (!capacity) return;
        auto count = used.load(std::memory_order_relaxed);
        do { if (count >= capacity/2) return; }
        while (!used.compare_exchange_weak(count, count+1, std::memory_order_relaxed));
        const auto hash = key(ts, seq, side, rule);
        for (std::uint64_t probe = 0; probe < capacity; ++probe) {
            auto& slot = cache[(hash+probe)&(capacity-1)];
            std::uint8_t empty = 0;
            if (!slot.ready.compare_exchange_strong(empty, 1, std::memory_order_acquire)) continue;
            slot.timestamp = ts; slot.sequence = seq; slot.side = side; slot.rule = rule;
            slot.winner = winner; slot.raw = raw;
            slot.ready.store(2, std::memory_order_release);
            return;
        }
        used.fetch_sub(1, std::memory_order_relaxed);
    }
    double value(std::int64_t side, std::int64_t rule, std::int64_t event) const {
        return p.weighted_values[(side*p.rules+rule)*p.events+event];
    }
    std::int64_t tree(std::int64_t level, std::int64_t side, std::int64_t rule, std::int64_t block) const {
        const auto at = ((level*2+side)*p.rules+rule)*p.blocks+block;
        return p.index_width == 4 ? static_cast<const std::int32_t*>(p.sparse_levels)[at]
            : static_cast<const std::int64_t*>(p.sparse_levels)[at];
    }
    bool excluded(std::int64_t event, std::int64_t cancel, std::int64_t replacement) const {
        if (event < 0) return false;
        for (auto position = p.trigger_offsets[event]; position < p.trigger_offsets[event+1]; ++position) {
            const auto id = p.trigger_ids[position];
            if (id == cancel || id == replacement) return true;
        }
        return false;
    }
    std::int64_t range(std::int64_t left, std::int64_t right, std::int64_t side, std::int64_t rule) const {
        if (right <= left) return -1;
        const auto full_left = (left+p.block_size-1)/p.block_size, full_right = right/p.block_size;
        std::int64_t best = -1;
        double maximum = -std::numeric_limits<double>::infinity();
        auto consider = [&](std::int64_t event) {
            if (event < 0) return;
            const auto score = value(side, rule, event);
            if (score > maximum || (score == maximum && event > best)) { best = event; maximum = score; }
        };
        const auto length = full_right-full_left;
        if (length > 0) {
            std::int64_t level = 0, width = 1;
            while ((width << 1) <= length) { width <<= 1; ++level; }
            const auto first = tree(level, side, rule, full_left);
            if (first >= 0) { best = first; maximum = value(side, rule, first); }
            consider(tree(level, side, rule, full_right-width));
        }
        const auto first_end = std::min(right, full_left*p.block_size);
        for (auto event = left; event < first_end; ++event) consider(event);
        for (auto event = std::max(first_end, full_right*p.block_size); event < right; ++event) consider(event);
        return maximum > 0 ? best : -1;
    }
    std::int64_t excluding_range(std::int64_t left, std::int64_t right, std::int64_t side,
                                std::int64_t rule, std::int64_t cancel, std::int64_t replacement) const {
        std::int64_t best = -1;
        double maximum = 0;
        for (auto event = left; event < right; ++event) {
            const auto score = value(side, rule, event);
            if (score < maximum || (score == maximum && event <= best)) continue;
            if (!excluded(event, cancel, replacement) && score > 0) { best = event; maximum = score; }
        }
        return best;
    }
    double score(std::int64_t event, std::int64_t ts, std::int64_t seq, std::int64_t side, std::int64_t rule) const {
        return event < 0 ? 0 : strengths[rule].at(side*p.events+event)
            *response_time_value(p.timestamps[event], ts, p.sequences[event], seq,
                p.wall_scale, p.event_scale, p.power, p.boundary_start, p.boundary_end);
    }
    ResponseBounds bounds(std::int64_t ts, std::int64_t seq) const {
        const auto lower = std::max(static_cast<__int128>(ts)-p.lookback, static_cast<__int128>(p.evidence_start));
        const auto safe = static_cast<std::int64_t>(std::clamp(lower,
            static_cast<__int128>(std::numeric_limits<std::int64_t>::min()),
            static_cast<__int128>(std::numeric_limits<std::int64_t>::max())));
        return {std::lower_bound(p.timestamps, p.timestamps+p.events, safe)-p.timestamps,
            std::min(std::upper_bound(p.timestamps, p.timestamps+p.events, ts)-p.timestamps,
                std::lower_bound(p.sequences, p.sequences+p.events, seq)-p.sequences)};
    }
    std::int64_t generic_range(std::int64_t left, std::int64_t right, std::int64_t ts, std::int64_t seq,
                               std::int64_t side, std::int64_t rule,
                               bool exclude, std::int64_t cancel, std::int64_t replacement) const {
        std::int64_t winner = -1;
        double maximum = -std::numeric_limits<double>::infinity();
        for (auto event = left; event < right; ++event) {
            if (!(strengths[rule].at(side*p.events+event) > 0) || (exclude && excluded(event, cancel, replacement))) continue;
            const auto raw = score(event, ts, seq, side, rule);
            if (raw > maximum || (raw == maximum && winner >= 0 && p.sequences[event] > p.sequences[winner])) {
                maximum = raw; winner = event;
            }
        }
        return winner;
    }
    std::pair<std::int64_t, double> query_rule(std::int64_t left, std::int64_t right,
            std::int64_t ts, std::int64_t seq, std::int64_t side, std::int64_t rule,
            std::int64_t cancel, std::int64_t replacement, std::int64_t* counters = nullptr,
            ResponseRuleHit* action_hit = nullptr) {
        std::int64_t winner = -1;
        double raw = 0;
        const bool weighted_mode = p.weighted_values && p.power == 1 && ts%1000 == 0;
        if (action_hit && action_hit->known) {
            winner = action_hit->winner;
            raw = action_hit->raw;
            if (counters) ++counters[0];
        } else if (cached(ts, seq, side, rule, winner, raw)) {
            if (counters) ++counters[0];
        } else {
            if (counters) ++counters[1];
            winner = weighted_mode ? range(left, right, side, rule)
                : generic_range(left, right, ts, seq, side, rule, false, cancel, replacement);
            raw = score(winner, ts, seq, side, rule);
            remember(ts, seq, side, rule, winner, raw);
        }
        if (action_hit && !action_hit->known) *action_hit = {winner, raw, true};
        if (excluded(winner, cancel, replacement)) {
            if (counters) ++counters[2];
            winner = weighted_mode ? excluding_range(left, right, side, rule, cancel, replacement)
                : generic_range(left, right, ts, seq, side, rule, true, cancel, replacement);
            raw = score(winner, ts, seq, side, rule);
        }
        return {winner, raw};
    }
};

struct CandidateGates { double values[5]; std::uint32_t flags; };

CandidateGates gate_one(const double* input, std::int8_t side, std::int8_t old_kind,
                        std::int8_t new_kind, double quantity_fraction, double price_limit,
                        bool scalar_math = true, bool materialize_quantity = true) {
    CandidateGates result;
    const double qty = input[0], cancel = input[1], residual = input[2];
    const auto distance = [&](double reference) {
        return std::isfinite(qty) && qty > 0 && std::isfinite(reference) && reference > 0
            ? std::max(qty, reference) / std::min(qty, reference) - 1 : std::numeric_limits<double>::infinity();
    };
    const bool same_reference = cancel == residual;
    // Division by a finite quantity of at least one cannot overflow. With one
    // reference the production consumer only needs its observable/accepted flags.
    const bool flags_only = !materialize_quantity && same_reference
        && qty >= 1.0 && cancel >= 1.0 && std::isfinite(qty) && std::isfinite(cancel);
    const double cancelled = flags_only ? 0.0 : distance(cancel);
    const double remaining = same_reference ? cancelled : distance(residual);
    const bool choose_cancelled = cancelled <= remaining;
    const double selected = choose_cancelled ? cancel : residual;
    const double qty_distance = std::min(cancelled, remaining);
    const bool quantity_observable = std::isfinite(qty_distance) && std::isfinite(selected) && selected > 0;
    const bool quantity_accepted = quantity_observable && (quantity_fraction < 0
        || std::max(qty, selected) <= std::min(qty, selected) * (1 + quantity_fraction));
    const double old_price = input[3], new_price = input[4];
    const double opponent = input[5], effective = input[6];
    const bool recognised = side != 0 && old_kind >= 1 && old_kind <= 3
        && new_kind >= 1 && new_kind <= 4;
    const bool market = new_kind == 2 || new_kind == 4;
    const bool observable = std::isfinite(opponent) && opponent > 0 && std::isfinite(effective) && effective > 0;
    const bool immediately_marketable = observable && (side == 1 ? effective >= opponent : effective <= opponent);
    const bool special_lane = recognised && (market || old_kind != new_kind
        || new_kind == 3 || immediately_marketable);
    const bool limit_lane = recognised && old_kind == 1 && new_kind == 1
        && observable && !immediately_marketable;
    const bool limit_observable = limit_lane && std::isfinite(old_price) && old_price > 0
        && std::isfinite(new_price) && new_price > 0;
    const double limit_distance = limit_observable ? std::abs(new_price-old_price) : missing;
    const bool limit_accepted = limit_observable && (price_limit < 0 || limit_distance <= price_limit);
    const double adverse = side == 1 ? std::max(opponent-effective, 0.0) : std::max(effective-opponent, 0.0);
    const bool special_non_market = special_lane && !market && observable;
    double marketability = market && recognised ? 1.0 : missing;
    if (special_non_market) marketability = scalar_math
        ? std::max(std::exp(-adverse), std::numeric_limits<double>::denorm_min()) : 1.;
    const bool special_accepted = special_lane && std::isfinite(marketability) && marketability > 0 && marketability <= 1;
    const bool price_accepted = limit_accepted || special_accepted;
    const bool ordinary_unobservable = quantity_accepted && limit_lane && !limit_observable;
    const bool limit_rejected = quantity_accepted && limit_lane && limit_observable && !limit_accepted;
    const bool special_unobservable = quantity_accepted && !ordinary_unobservable && !limit_rejected && !price_accepted;
    result.values[0] = materialize_quantity ? qty_distance : missing;
    result.values[1] = !materialize_quantity ? missing
        : quantity_observable ? (scalar_math ? std::abs(std::log(qty/selected)) : qty/selected)
        : std::numeric_limits<double>::infinity();
    result.values[2] = limit_distance;
    result.values[3] = marketability;
    result.values[4] = adverse;
    result.flags = static_cast<std::uint32_t>(choose_cancelled)
        | static_cast<std::uint32_t>(quantity_observable) << 1 | static_cast<std::uint32_t>(quantity_accepted) << 2
        | static_cast<std::uint32_t>(recognised) << 3 | static_cast<std::uint32_t>(market) << 4
        | static_cast<std::uint32_t>(special_lane) << 5 | static_cast<std::uint32_t>(limit_lane) << 6
        | static_cast<std::uint32_t>(limit_observable) << 7 | static_cast<std::uint32_t>(limit_accepted) << 8
        | static_cast<std::uint32_t>(special_non_market) << 9 | static_cast<std::uint32_t>(price_accepted) << 10
        | static_cast<std::uint32_t>(quantity_accepted && price_accepted) << 11
        | static_cast<std::uint32_t>(ordinary_unobservable) << 12 | static_cast<std::uint32_t>(limit_rejected) << 13
        | static_cast<std::uint32_t>(special_unobservable) << 14;
    return result;
}

struct CandidateStock {
    std::int64_t orders, cancels, children, axis_count, event_limit, wall_limit, canonical_axis, workspace_limit;
    double quantity_fraction, price_limit;
    const std::int64_t* const* integer;
    const double* const* floating;
    const std::int8_t *side, *kind;
};
static_assert(sizeof(CandidateStock) == 112);

struct CandidateRow {
    std::int64_t cancel, replacement;
    double values[13];
    std::uint32_t flags;
    std::uint8_t mode;
    std::int16_t clock_delta = 0;
};


struct AuditField {
    std::int64_t kind, index;
    std::uint64_t constant;
    const std::uint64_t* values;
};
struct AuditHistogram {
    std::int64_t value, lane;
    std::int64_t positive = 0, zero = 0, missing_count = 0;
    std::unordered_map<double, std::int64_t> counts;
};
struct CandidateAudit {
    CandidateStock p;
    std::vector<AuditField> fields;
    std::vector<AuditHistogram> histograms;
    std::vector<std::uint8_t> replacements;
    std::int64_t sequence[2]{}, lanes[3]{}, price[2][13]{}, samples[128]{};
    std::int64_t sample_count = 0, units, budget, entries = 0, special_positive = 0;
    std::uint64_t* hashes = nullptr;
    std::function<void(std::int64_t)> admit;
    CandidateAudit(const CandidateStock& stock, std::int64_t count, const AuditField* columns,
                   std::int64_t histogram_count, const std::int64_t* specs, std::int64_t tick_units,
                   std::int64_t state_budget) : p(stock), replacements(stock.orders), units(tick_units), budget(state_budget) {
        if (count < 0 || histogram_count < 0 || units <= 0 || budget < stock.orders+2048)
            throw std::invalid_argument("invalid native candidate audit configuration");
        if (count) fields.assign(columns, columns+count);
        for (std::int64_t i = 0; i < histogram_count; ++i) {
            AuditHistogram h; h.value = specs[2*i]; h.lane = specs[2*i+1];
            if (h.value < 0 || h.value >= 15 || h.lane < 0 || h.lane > 2)
                throw std::invalid_argument("invalid native calibration histogram");
            histograms.push_back(std::move(h));
        }
    }
    static std::uint64_t mix(std::uint64_t value) {
        value ^= value >> 30; value *= UINT64_C(0xBF58476D1CE4E5B9);
        value ^= value >> 27; value *= UINT64_C(0x94D049BB133111EB);
        return value ^ (value >> 31);
    }
    static double value(const CandidateRow& row, std::int64_t index) {
        if (index < 13) return row.values[index];
        if (index == 13) return std::abs(row.values[9]);
        return std::isfinite(row.values[11]) ? std::abs(row.values[9])/std::max(1.0, row.values[11]) : missing;
    }
    std::int64_t retained() const { return p.orders+2048+static_cast<std::int64_t>(fields.size())*32
        +static_cast<std::int64_t>(histograms.size())*128+entries*128; }
    void observe_gate(std::int64_t cancel, std::int64_t replacement, const CandidateGates& gate) {
        if (!(gate.flags & (1U<<2))) return;
        const bool limit = gate.flags & (1U<<6), special = gate.flags & (1U<<5);
        ++lanes[limit ? 0 : special ? 1 : 2];
        if (sample_count < 64) { samples[sample_count] = cancel; samples[64+sample_count++] = replacement; }
        if (!limit && !special) return;
        auto* counters = price[limit ? 0 : 1];
        ++counters[0];
        const auto old = p.integer[4][cancel];
        double raw = missing;
        if (limit && (gate.flags & (1U<<7))) raw = std::abs(p.floating[1][replacement]-p.floating[1][old]);
        if (special && (gate.flags & (1U<<4))) raw = 0;
        if (special && (gate.flags & (1U<<9))) {
            const double opponent = p.floating[p.side[old] == 1 ? 5 : 3][replacement];
            const double effective = p.floating[p.kind[replacement] == 1 ? 1 : 7][replacement];
            raw = std::max((p.side[old] == 1 ? 1 : -1)*(opponent-effective), 0.0);
        }
        if (!std::isfinite(raw)) { ++counters[2]; return; }
        if (raw < 0 || raw >= static_cast<double>(INT64_MAX) || raw != std::floor(raw))
            throw std::invalid_argument("native raw price gap is not an exact nonnegative integer");
        const auto gap = static_cast<std::int64_t>(raw);
        if (gap%units) throw std::invalid_argument("native raw price gap is not quote-tick aligned");
        const auto ticks = gap/units;
        ++counters[1]; counters[3] += gap; counters[4] = std::max(counters[4], gap);
        ++counters[5+(ticks <= 5 ? ticks : ticks <= 10 ? 6 : 7)];
    }
    void consume(const CandidateRow& row, std::int64_t output) {
        replacements[row.replacement] = 1;
        special_positive += (row.flags & (1U<<5)) && row.values[4] > 0;
        ++sequence[(row.mode & 1) ? 0 : 1];
        for (auto& h : histograms) {
            if ((h.lane == 1 && !(row.flags & (1U<<6))) || (h.lane == 2 && !(row.flags & (1U<<5)))) continue;
            const double number = value(row, h.value);
            if (!std::isfinite(number)) ++h.missing_count;
            else if (number == 0) ++h.zero;
            else if (number > 0) {
                ++h.positive;
                auto found = h.counts.find(number);
                if (found == h.counts.end()) {
                    if (retained()+128 > budget) throw std::length_error("native calibration histogram exceeds state budget");
                    if (admit) admit(128);
                    h.counts.emplace(number, 1); ++entries;
                } else ++found->second;
            }
        }
        if (!hashes) return;
        std::uint64_t hash = 0x345678, multiplier = 1000003;
        const auto old = p.integer[4][row.cancel];
        for (std::size_t i = 0; i < fields.size(); ++i) {
            const auto& f = fields[i];
            std::uint64_t column;
            switch (f.kind) {
                case 0: column = f.constant; break;
                case 1: column = f.values[old]; break;
                case 2: column = f.values[row.replacement]; break;
                case 3: column = f.values[row.cancel]; break;
                case 4: column = mix(std::bit_cast<std::uint64_t>(value(row, f.index))); break;
                case 5: column = f.values[(row.flags & 1) ? 0 : 1]; break;
                case 6: column = f.values[(row.flags & (1U<<6)) ? 0 : 1]; break;
                case 7: column = f.values[(row.mode & 1) ? 0 : 1]; break;
                default: throw std::invalid_argument("invalid native row hash field");
            }
            hash = (hash ^ column)*multiplier;
            multiplier += 82520+2*(fields.size()-i);
        }
        hashes[output] = hash+97531;
    }
};

struct CandidateCursor {
    static constexpr std::int64_t clock_tick_ns = 10'000'000;
    static constexpr std::int64_t max_clock_tick = 1'000;
    CandidateStock p;
    const double* clock_seconds;
    CandidateAudit* audit = nullptr;
    std::int64_t cancel = 0, offset = 0, stop;
    std::function<bool()> pause_after_row;
    std::function<std::optional<std::span<const std::int64_t>>(
        std::int64_t, std::int64_t, std::int64_t, std::vector<std::int64_t>&)> select_window;
    bool prepared = false, filtered = false, monotone_identity = false;
    std::int64_t identity_prefix_skips = 0;
    std::shared_ptr<const std::vector<std::int64_t>> sequence_breaks;
    std::vector<std::int64_t> canonical_window;
    std::span<const std::int64_t> selected_window;
    explicit CandidateCursor(const CandidateStock& stock, const double* aligned_seconds = nullptr)
        : p(stock), clock_seconds(aligned_seconds), stop(stock.cancels) {}
    CandidateCursor(const CandidateCursor&) = delete;
    CandidateCursor& operator=(const CandidateCursor&) = delete;

    void certify_sequence_windows() {
        if (!p.canonical_axis || p.event_limit >= 0 || p.axis_count < 32) return;
        const auto* axis = p.integer[10];
        const auto* sequence = p.integer[1];
        const auto maximum_breaks = std::min(p.axis_count/32, p.workspace_limit/32);
        auto breaks = std::make_shared<std::vector<std::int64_t>>();
        for (std::int64_t pos = 0; pos < p.axis_count; ++pos) {
            const auto order = axis[pos];
            if (order < 0 || order >= p.orders)
                throw std::invalid_argument("native candidate window has an invalid order reference");
            if (pos && sequence[order] < sequence[axis[pos-1]]) {
                if (std::ssize(*breaks) >= maximum_breaks) return;
                breaks->push_back(pos);
            }
        }
        sequence_breaks = std::move(breaks);
    }

    static std::uint64_t absolute_gap(std::int64_t left, std::int64_t right) {
        const auto a = static_cast<std::uint64_t>(left), b = static_cast<std::uint64_t>(right);
        return left >= right ? a - b : b - a;
    }
    static double seconds_abs(std::int64_t later, std::int64_t earlier) {
        constexpr std::uint64_t day_ns = 86400000000000ULL;
        const auto delta = absolute_gap(later, earlier);
        auto days = static_cast<std::int64_t>(delta / day_ns);
        auto remainder = delta % day_ns;
        if (later < earlier) {
            days = -days;
            if (remainder) { --days; remainder = day_ns - remainder; }
        }
        const auto seconds = remainder/1000000000, fraction = remainder%1000000000;
        return std::abs(static_cast<double>(days)*86400.0+static_cast<double>(seconds)
            +static_cast<double>(fraction/1000)/1000000.0+static_cast<double>(fraction%1000)/1000000000.0);
    }
    static const double* aligned_clock_seconds() {
        // The negative timestamp difference follows the original floor-and-remainder calculation.
        static const auto seconds = [] {
            std::array<double, 2 * max_clock_tick + 1> result{};
            for (auto tick = -max_clock_tick; tick <= max_clock_tick; ++tick) {
                result[tick + max_clock_tick] = seconds_abs(tick * clock_tick_ns, 0);
            }
            return result;
        }();
        return seconds.data() + max_clock_tick;
    }
    bool event_eligible(std::int64_t replacement) const {
        if (p.event_limit < 0) return true;
        const auto gap = absolute_gap(p.integer[1][replacement], p.integer[5][cancel]);
        return (gap > 0 ? gap-1 : 0) <= static_cast<std::uint64_t>(p.event_limit);
    }
    void prepare() {
        const auto begin = p.integer[11][cancel], end = p.integer[12][cancel];
        if (begin < 0 || end < begin || end > p.axis_count)
            throw std::invalid_argument("native candidate window is outside order axis");
        const auto selected = select_window ? select_window(cancel, begin, end, canonical_window) : std::nullopt;
        filtered = selected.has_value();
        if (filtered) {
            selected_window = *selected;
            offset = 0;
        } else if (p.canonical_axis) offset = begin;
        else {
            if ((end-begin)*8 > p.workspace_limit)
                throw std::length_error("native candidate canonical window exceeds workspace bound");
            canonical_window.clear();
            for (auto i = begin; i < end; ++i) {
                const auto replacement = p.integer[10][i];
                if (event_eligible(replacement)) canonical_window.push_back(replacement);
            }
            std::sort(canonical_window.begin(), canonical_window.end());
            selected_window = canonical_window;
            offset = 0;
        }
        prepared = true;
    }
    std::int64_t rejected_identity_prefix(std::int64_t remaining, bool certified) const {
        const bool direct = p.canonical_axis && !filtered;
        const auto end = direct ? p.integer[12][cancel] : static_cast<std::int64_t>(selected_window.size());
        if (end - offset < 32) return 0;
        const auto* axis = direct ? p.integer[10] : selected_window.data();
        const auto old_sequence = p.integer[1][p.integer[4][cancel]];
        if (p.integer[1][axis[offset]] > old_sequence) return 0;
        const auto limit = offset + std::min(remaining, end - offset);
        if (certified) {
            const auto first_break = std::upper_bound(sequence_breaks->begin(), sequence_breaks->end(), offset);
            if (first_break != sequence_breaks->end() && *first_break < limit) return 0;
        }
        const auto next = std::upper_bound(axis + offset, axis + limit, old_sequence,
            [&](auto seq, auto order) { return seq < p.integer[1][order]; });
        return next - (axis + offset);
    }

    template<bool ScalarScoreInputs = true, bool MaterializeQuantity = true, class Visitor>
    std::int64_t advance(std::int64_t bound, std::int64_t* counts, Visitor visit) {
        static_assert(!ScalarScoreInputs || MaterializeQuantity);
        if constexpr (!ScalarScoreInputs) {
            if (audit) throw std::logic_error("candidate audit requires scalar row evidence");
        }
        std::fill(counts, counts+15, 0);
        std::int64_t scanned = 0, emitted = 0, skipped = 0;
        const auto quantity_band = 1.0 + p.quantity_fraction;
        while (cancel < stop && scanned < bound) {
            if (!prepared) {
                prepare();
                if (filtered) skipped += p.integer[12][cancel] - p.integer[11][cancel]
                    - static_cast<std::int64_t>(selected_window.size());
                const bool certified = sequence_breaks && !filtered;
                if (p.event_limit < 0 && (certified || (!ScalarScoreInputs && monotone_identity))) {
                    // 这些位置在事件窗内，并且在审计和数值门槛之前即被基本条件拒绝。
                    const auto rejected = rejected_identity_prefix(bound - scanned, certified);
                    counts[0] += rejected;
                    counts[1] += rejected;
                    offset += rejected;
                    scanned += rejected;
                    identity_prefix_skips += rejected;
                    if (scanned == bound) break;
                }
            }
            const bool direct = p.canonical_axis && !filtered;
            const auto end = direct ? p.integer[12][cancel] : static_cast<std::int64_t>(selected_window.size());
            if (offset >= end) { ++cancel; prepared = false; continue; }
            const auto replacement = direct ? p.integer[10][offset++] : selected_window[offset++];
            ++scanned;
            if (!event_eligible(replacement)) continue;
            ++counts[0];
            const auto old = p.integer[4][cancel];
            if (p.integer[0][replacement] == p.integer[0][old] || p.side[replacement] != p.side[old]
                || !p.side[old] || p.integer[1][replacement] <= p.integer[1][old]
                || p.integer[2][replacement] < p.integer[2][old]) { ++counts[1]; continue; }
            if (p.integer[13][replacement] < 0 || p.integer[14][cancel] < 0) { ++counts[3]; continue; }
            if (p.integer[13][replacement] != p.integer[14][cancel]) { ++counts[2]; continue; }
            const auto quantity = p.floating[0][replacement];
            const auto cancelled = p.floating[9][cancel];
            const auto remaining = p.floating[10][cancel];
            if constexpr (!ScalarScoreInputs) {
                // Opening stock quantities come from bounded integer events, so positive ratios are finite.
                if (p.quantity_fraction >= 0.0 && quantity > 0.0 && cancelled > 0.0 && remaining > 0.0
                        && std::max(quantity, cancelled) > std::min(quantity, cancelled) * quantity_band
                        && std::max(quantity, remaining) > std::min(quantity, remaining) * quantity_band) {
                    ++counts[5];
                    continue;
                }
            }
            const auto new_kind = p.kind[replacement], old_kind = p.kind[old];
            const bool market = new_kind == 2 || new_kind == 4;
            const double gate_input[7] = {quantity, cancelled, remaining,
                old_kind == 1 && new_kind == 1 ? p.floating[2][old] : missing,
                new_kind == 1 ? p.floating[2][replacement] : missing,
                !market ? p.floating[p.side[old] == 1 ? 6 : 4][replacement] : missing,
                !market ? p.floating[new_kind == 1 ? 2 : 8][replacement] : missing};
            const auto gate = gate_one(gate_input, p.side[old], old_kind, new_kind, p.quantity_fraction, p.price_limit,
                ScalarScoreInputs, MaterializeQuantity);
            if (!(gate.flags & (1U << 1))) ++counts[4];
            else if (!(gate.flags & (1U << 2))) ++counts[5];
            if (gate.flags & (1U << 12)) ++counts[6];
            if (gate.flags & (1U << 13)) ++counts[7];
            if (gate.flags & (1U << 14)) ++counts[8];
            if (audit) audit->observe_gate(cancel, replacement, gate);
            if (!(gate.flags & (1U << 11))) continue;
            ++counts[9]; ++counts[10];
            const auto new_seq = p.integer[1][replacement], cancel_seq = p.integer[5][cancel];
            const auto new_ts = p.integer[2][replacement], cancel_ts = p.integer[6][cancel];
            const bool cancel_first = new_seq > cancel_seq && new_ts >= cancel_ts;
            bool live = false, traded = false;
            if (ScalarScoreInputs || !cancel_first) {
                const auto child_begin = p.integer[7][replacement], child_end = p.integer[7][replacement+1];
                const auto found = std::lower_bound(p.integer[8]+child_begin, p.integer[8]+child_end, cancel_seq);
                const auto child = found-p.integer[8]-1;
                const double consumed = child >= child_begin ? p.floating[13][child] : 0;
                live = p.floating[0][replacement]-consumed > 0;
                traded = child >= child_begin && p.integer[9][child] > 0;
            }
            const bool replace_first = new_seq < cancel_seq && new_ts <= cancel_ts && (live || traded);
            if (!cancel_first && !replace_first) continue;
            counts[11] += replace_first && live; counts[12] += replace_first && traded; ++counts[13];
            CandidateRow row;
            row.cancel = cancel; row.replacement = replacement; row.flags = gate.flags;
            row.mode = static_cast<std::uint8_t>(cancel_first) | static_cast<std::uint8_t>(live) << 1
                | static_cast<std::uint8_t>(traded) << 2;
            std::copy_n(gate.values, 5, row.values);
            const bool bbo_observable = std::isfinite(gate_input[5]) && gate_input[5] > 0
                && std::isfinite(gate_input[6]) && gate_input[6] > 0;
            row.values[4] = market && (gate.flags & (1U << 3)) ? 0
                : (gate.flags & (1U << 5)) && bbo_observable ? gate.values[4] : missing;
            if (clock_seconds) {
                row.clock_delta = static_cast<std::int16_t>((new_ts - cancel_ts) / clock_tick_ns);
                row.values[5] = clock_seconds[row.clock_delta];
            } else {
                row.values[5] = seconds_abs(new_ts, cancel_ts);
            }
            const auto gap = absolute_gap(new_seq, cancel_seq);
            row.values[6] = static_cast<double>(gap > 0 ? gap-1 : 0);
            if constexpr (ScalarScoreInputs) {
                row.values[7] = std::abs(std::log((p.floating[0][replacement]+1e-12)/(p.floating[9][cancel]+1e-12)));
                row.values[8] = std::abs(std::log((p.floating[0][replacement]+1e-12)/(p.floating[10][cancel]+1e-12)));
            } else {
                row.values[7] = row.values[8] = missing;
            }
            row.values[9] = old_kind == 1 && new_kind == 1 ? (p.side[old] == 1 ? 1 : -1)
                *(p.floating[2][replacement]-p.floating[2][old]) : missing;
            row.values[10] = old_kind == 1 ? p.floating[2][old] : missing;
            row.values[11] = p.floating[12][cancel];
            row.values[12] = bbo_observable ? std::abs(gate_input[6]-gate_input[5]) : missing;
            if (audit) audit->consume(row, emitted);
            visit(row, emitted++);
            if (pause_after_row && pause_after_row()) break;
        }
        counts[14] = scanned + skipped;
        return emitted;
    }
};

template<class Function> int checked(Function function) noexcept {
    error.clear();
    try { function(); return 0; }
    catch (const std::exception& failure) { error = failure.what(); return 1; }
    catch (...) { error = "native pair engine failure"; return 1; }
}

struct ScoreComponents { double time, quantity, price, score; };

std::array<double, 3> frozen_quantity_ratios(const CandidateStock& stock, const CandidateRow& row) {
    const auto quantity = stock.floating[0][row.replacement];
    const auto cancelled = stock.floating[9][row.cancel];
    const auto residual = stock.floating[10][row.cancel];
    const auto reference = (row.flags & 1U) ? cancelled : residual;
    const auto padded_quantity = quantity + 1e-12;
    return {padded_quantity / (cancelled + 1e-12), padded_quantity / (residual + 1e-12),
        quantity / reference};
}

double numpy_scalar_power(const NumpyLoop& loop, double value, double power) {
    if (power == 1.) return value;
    char* data[] = {reinterpret_cast<char*>(&value), reinterpret_cast<char*>(&power),
                    reinterpret_cast<char*>(&value)};
    const std::intptr_t dimensions[] = {1}, strides[] = {8, 0, 8};
    if (loop.loop(loop.context, data, dimensions, strides, loop.auxdata) != 0)
        throw std::runtime_error("NumPy float64 power loop failed");
    return value;
}

template<class Input, class Previous>
ScoreComponents score_candidate(const Signature& p, std::int8_t lane, std::int8_t sequence,
                                 const std::int64_t* reuse, Input input, Previous previous,
                                 const NumpyLoop* const* exact = nullptr) {
    ScoreComponents result{missing, missing, missing, missing};
    if (p.sequence != 0 && p.sequence != sequence) return result;
    auto power = [&](double value, double exponent) {
        return exact ? numpy_scalar_power(*exact[3],value,exponent) : weighted(value,exponent);
    };
    auto exp = [&](double value) {
        if (!exact) return std::exp(value);
        numpy_unary(*exact[0],std::span(&value,1));
        return value;
    };
    if (reuse[0] >= 0) result.time = previous(reuse[0], 0);
    else {
        const double wall = exp(-power(input(0)/p.wall, p.power));
        const double event = exp(-power(input(1)/p.events, p.power));
        const double product = wall*event;
        result.time = product;
        if (exact) numpy_unary(*exact[2],std::span(&result.time,1));
        else result.time = std::sqrt(product);
    }
    const double distance = input(2+p.quantity_source);
    result.quantity = reuse[1] >= 0 ? previous(reuse[1], 1) : exp(-distance/p.quantity);
    if (p.include_price) result.price = reuse[2] >= 0 ? previous(reuse[2], 2)
        : lane == 1 ? exp(-input(5)/p.price)
        : std::max(std::exp(-input(7)/p.marketability), std::numeric_limits<double>::denorm_min());
    if (std::isfinite(result.time) && std::isfinite(result.quantity)
        && (p.quantity_gate < 0 || distance <= std::log1p(p.quantity_gate))
        && (!p.include_price || std::isfinite(result.price))) {
        result.score = power(result.time, p.wt)*power(result.quantity, p.wq);
        if (p.include_price) result.score *= power(result.price, p.wp);
    }
    return result;
}

std::vector<std::int64_t> score_reuse(std::int64_t count, const Signature* signatures) {
    std::vector<std::int64_t> reuse(static_cast<std::size_t>(count*3), -1);
    for (std::int64_t s = 0; s < count; ++s) {
        const auto& p = signatures[s];
        for (std::int64_t previous = 0; previous < s; ++previous) {
            const auto& q = signatures[previous];
            if (p.sequence != q.sequence) continue;
            if (p.wall == q.wall && p.events == q.events && p.power == q.power) reuse[s*3] = previous;
            if (p.quantity == q.quantity && p.quantity_source == q.quantity_source) reuse[s*3+1] = previous;
            if (p.include_price && q.include_price && p.price == q.price && p.marketability == q.marketability)
                reuse[s*3+2] = previous;
        }
    }
    return reuse;
}

void score_rows(std::int64_t begin, std::int64_t end, std::int64_t rows,
                std::int64_t count, const Signature* signatures,
                const double* const* inputs, const std::int8_t* lanes,
                const std::int8_t* sequences, const std::int64_t* reuse, double* output) {
    for (std::int64_t row = begin; row < end; ++row) {
        for (std::int64_t s = 0; s < count; ++s) {
            const auto result = score_candidate(signatures[s], lanes[row], sequences[row], reuse+s*3,
                [&](std::int64_t column) { return inputs[column][row]; },
                [&](std::int64_t previous, std::int64_t column) { return output[(previous*4+column)*rows+row]; });
            output[(s*4+0)*rows+row] = result.time;
            output[(s*4+1)*rows+row] = result.quantity;
            output[(s*4+2)*rows+row] = result.price;
            output[(s*4+3)*rows+row] = result.score;
        }
    }
}

void update_group_candidate(std::int64_t group, std::int64_t groups, std::int64_t maximum,
                            std::int64_t ordinal, bool merge, const std::int64_t* integers,
                            const double* values, std::int8_t* counts, std::int64_t* state_i, double* state_f) {
    if (group < 0) return;
    if (group >= groups) throw std::invalid_argument("bounded group position outside stock");
    auto count = static_cast<std::int64_t>(counts[group]);
    if (count < 0 || count > maximum) throw std::invalid_argument("bounded group count outside state");
    const auto base = group * maximum * 6;
    std::int64_t duplicate = -1;
    for (std::int64_t slot = 0; slot < count; ++slot) {
        const auto k = base + slot*6;
        const bool same = merge ? state_i[k] == integers[0] && state_i[k+1] == integers[1]
            : state_i[k+3] == integers[3];
        if (same) { duplicate = slot; break; }
    }
    auto insert_at = count;
    for (std::int64_t slot = 0; slot < count; ++slot) {
        const auto k = base + slot*6;
        const auto a = values[2], b = state_f[k+2], c = values[3], d = state_f[k+3];
        const auto e = integers[merge ? 1 : 4], f = state_i[k+(merge ? 1 : 4)];
        bool less = false;
        if (std::isnan(b)) less = !std::isnan(a);
        else if (!std::isnan(a)) {
            if (a < b) less = true;
            else if (a == b) {
                if (std::isnan(d)) less = !std::isnan(c);
                else if (!std::isnan(c)) {
                    if (c < d) less = true;
                    else if (c == d) less = e < f || (e == f && ordinal < state_i[k+5]);
                }
            }
        }
        if (less) { insert_at = slot; break; }
    }
    if (duplicate >= 0) {
        if (insert_at > duplicate) return;
        for (auto slot = duplicate; slot < count-1; ++slot) {
            std::copy_n(state_i+base+(slot+1)*6, 6, state_i+base+slot*6);
            std::copy_n(state_f+base+(slot+1)*6, 6, state_f+base+slot*6);
        }
        --count;
    }
    if (count >= maximum && insert_at >= maximum) return;
    const auto output_count = std::min(count+1, maximum);
    for (auto slot = output_count-1; slot > insert_at; --slot) {
        std::copy_n(state_i+base+(slot-1)*6, 6, state_i+base+slot*6);
        std::copy_n(state_f+base+(slot-1)*6, 6, state_f+base+slot*6);
    }
    const auto k = base+insert_at*6;
    for (std::int64_t column = 0; column < 5; ++column) state_i[k+column] = integers[column];
    state_i[k+5] = ordinal;
    for (std::int64_t column = 0; column < 6; ++column) state_f[k+column] = values[column];
    counts[group] = static_cast<std::int8_t>(output_count);
}

struct LocalWinner {
    std::int64_t cancel = -1, replacement = -1;
    double values[4] = {missing, missing, missing, -std::numeric_limits<double>::infinity()};
    double delta_time = std::numeric_limits<double>::infinity();
};
static_assert(sizeof(LocalWinner) == 56);

struct PairResponseInput {
    std::int64_t cancel, replacement;
    double delta_time, directed_price;
};

PairResponseInput response_input(const CandidateRow& row) {
    return {row.cancel, row.replacement, row.values[5], row.values[9]};
}

bool update_local_winner(LocalWinner& winner, const PairResponseInput& row,
                         const ScoreComponents& score, const CandidateStock& stock) {
    if (!std::isfinite(score.score)) return false;
    if (score.score < 0 || score.score > 1) throw std::invalid_argument("edge score outside [0, 1]");
    bool better = winner.replacement < 0 || score.score > winner.values[3];
    if (!better && score.score == winner.values[3]) {
        if (row.delta_time != winner.delta_time) better = row.delta_time < winner.delta_time;
        else {
            const auto next_seq = stock.integer[1][row.replacement], previous_seq = stock.integer[1][winner.replacement];
            better = next_seq < previous_seq || (next_seq == previous_seq
                && stock.integer[0][row.replacement] < stock.integer[0][winner.replacement]);
        }
    }
    if (better) {
        winner.cancel = row.cancel; winner.replacement = row.replacement; winner.delta_time = row.delta_time;
        winner.values[0] = score.time; winner.values[1] = score.quantity;
        winner.values[2] = score.price; winner.values[3] = score.score;
    }
    return better;
}

bool update_local_winner(LocalWinner& winner, const CandidateRow& row,
                         const ScoreComponents& score, const CandidateStock& stock) {
    return update_local_winner(winner, response_input(row), score, stock);
}

struct NativeLocalPlan {
    CandidateCursor& cursor;
    std::vector<Signature> signatures;
    std::vector<std::uint8_t> signature_display;
    const std::uint8_t* order_display;
    std::vector<std::int64_t> reuse;
    std::vector<ScoreComponents> components;
    std::vector<LocalWinner> winners;
    std::int64_t winner_first, winner_count;
    const NumpyLoop* const* exact_score_math = nullptr;
    NativeLocalPlan(CandidateCursor& source, std::int64_t count, const Signature* parameters,
                    const std::uint8_t* displayed, const std::uint8_t* visible, std::int64_t budget,
                    bool retain_winners = true, std::int64_t first = 0, std::int64_t last = -1)
        : cursor(source), order_display(visible), winner_first(first),
          winner_count(retain_winners ? (last < 0 ? source.p.cancels : last) - first : 0) {
        if (first < 0 || winner_count < 0 || winner_count > source.p.cancels - first)
            throw std::invalid_argument("native local reducer cancellation range is invalid");
        const auto required = static_cast<__int128>(count)*(static_cast<__int128>(winner_count)*sizeof(LocalWinner)
            +sizeof(Signature)+sizeof(ScoreComponents)+25)+sizeof(NativeLocalPlan);
        if (count < 0 || budget < 0 || required > budget)
            throw std::length_error("native local reducer state exceeds configured budget");
        signatures.assign(parameters, parameters+count);
        signature_display.assign(displayed, displayed+count);
        reuse = score_reuse(count, parameters);
        components.resize(count);
        winners.resize(static_cast<std::size_t>(count*winner_count));
    }
    std::int64_t retained() const {
        return sizeof(NativeLocalPlan)+signatures.capacity()*sizeof(Signature)+signature_display.capacity()
            +reuse.capacity()*8+components.capacity()*sizeof(ScoreComponents)+winners.capacity()*sizeof(LocalWinner);
    }
    void consume(const CandidateRow& row) {
        const auto& stock = cursor.p;
        double input[8] = {row.values[5], row.values[6], row.values[7], row.values[8], row.values[1],
            row.values[2], row.values[3], row.values[4]};
        if (exact_score_math) {
            auto ratios = frozen_quantity_ratios(stock, row);
            numpy_unary(*exact_score_math[1], ratios);
            std::transform(ratios.begin(), ratios.end(), input + 2, [](double value) { return std::abs(value); });
        }
        const auto lane = static_cast<std::int8_t>(row.flags & (1U << 6) ? 1 : 2);
        const auto sequence = static_cast<std::int8_t>(row.mode & 1 ? 1 : 2);
        for (std::size_t s = 0; s < signatures.size(); ++s) {
            const auto& p = signatures[s];
            if ((p.sequence == 0 || p.sequence == sequence) && p.include_price && lane == 2
                && !(std::isfinite(p.marketability) && p.marketability > 0))
                throw std::invalid_argument("native special lane requires a positive marketability scale");
            const auto score = score_candidate(p, lane, sequence, reuse.data()+s*3,
                [&](std::int64_t column) { return input[column]; },
                [&](std::int64_t previous, std::int64_t column) {
                    return column == 0 ? components[previous].time
                        : column == 1 ? components[previous].quantity : components[previous].price;
                }, exact_score_math);
            consume_scored(row, s, score);
        }
    }
    void consume_scored(const CandidateRow& row, std::size_t signature, ScoreComponents score) {
        if (signature_display[signature] && !order_display[row.replacement]) score.score = missing;
        components[signature] = score;
        auto& winner = winners[signature * winner_count + (row.cancel - winner_first)];
        update_local_winner(winner, row, score, cursor.p);
    }
    std::int64_t count() const {
        return std::count_if(winners.begin(), winners.end(), [](const auto& winner) { return winner.cancel >= 0; });
    }
};

struct GroupBuffer {
    std::vector<std::int8_t> counts;
    std::vector<std::int64_t> integers;
    std::vector<double> floating;
    GroupBuffer(std::int64_t size, std::int64_t maximum)
        : counts(size, 0), integers(size*maximum*6, 0), floating(size*maximum*6, 0) {}
    std::int64_t retained() const { return counts.capacity()+integers.capacity()*8+floating.capacity()*8; }
    std::int64_t count() const {
        std::int64_t result = 0;
        for (const auto value : counts) result += value;
        return result;
    }
};

struct GroupState {
    std::int64_t signature, maximum;
    GroupBuffer split, merge;
    GroupState(std::int64_t s, std::int64_t m, const CandidateStock& stock)
        : signature(s), maximum(m), split(stock.cancels, m), merge(stock.orders, m) {}
    std::int64_t retained() const { return split.retained()+merge.retained(); }
};

std::int64_t component_root(std::int64_t* parent, std::int64_t node, std::int64_t nodes) {
    while (parent[node] != node) {
        const auto next = parent[node];
        if (next < 0 || next >= nodes || parent[next] < 0 || parent[next] >= nodes)
            throw std::invalid_argument("burst parent outside stock");
        parent[node] = parent[next];
        node = parent[node];
    }
    return node;
}

void burst_union_one(std::int64_t nodes, std::int64_t* const* integers, double* const* sums,
                     std::uint8_t* const* flags, std::int64_t cancel, std::int64_t replacement,
                     double time, double price) {
    auto* parent = integers[0];
    if (cancel < 0 || cancel >= nodes || replacement < 0 || replacement >= nodes)
        throw std::invalid_argument("burst node outside stock");
    const auto left = component_root(parent, cancel, nodes), right = component_root(parent, replacement, nodes);
    auto root = left;
    if (left != right) {
        const auto keep = std::min(left, right), drop = std::max(left, right);
        parent[drop] = keep;
        integers[1][keep] = std::min(integers[1][keep], integers[1][drop]);
        for (std::int64_t component = 0; component < 2; ++component) {
            integers[component+2][keep] += integers[component+2][drop];
            sums[component][keep] += sums[component][drop];
            flags[component*2][keep] = flags[component*2][keep] || flags[component*2][drop];
            flags[component*2+1][keep] = flags[component*2+1][keep] || flags[component*2+1][drop];
        }
        root = keep;
    }
    for (std::int64_t component = 0; component < 2; ++component) {
        const double value = component == 0 ? time : price;
        ++integers[component+2][root];
        if (!std::isfinite(value) || value < 0) flags[component*2+1][root] = true;
        else if (value == 0) flags[component*2][root] = true;
        else sums[component][root] += std::log(value);
    }
}

struct BurstState {
    std::int64_t signature, edges = 0;
    double wall_limit, event_limit;
    std::vector<std::int64_t> integers;
    std::vector<double> sums;
    std::vector<std::uint8_t> flags;
    std::int64_t nodes;
    BurstState(std::int64_t s, const Signature& p, const CandidateStock& stock)
        : signature(s), nodes(stock.cancels+stock.orders) {
        const auto horizon = std::pow(-std::log(0.01), 1.0/p.power);
        wall_limit = p.wall*horizon;
        event_limit = p.events*horizon;
        integers.resize(nodes*5, 0);
        std::fill_n(integers.data(), nodes, -1);
        sums.resize(nodes*2, 0);
        flags.resize(nodes*4, 0);
    }
    std::int64_t retained() const { return integers.capacity()*8+sums.capacity()*8+flags.capacity(); }
    void consume(const CandidateRow& row, const ScoreComponents& score, const CandidateStock& stock) {
        if (!(row.values[5] <= wall_limit && row.values[6] <= event_limit)) return;
        const auto left = row.cancel, right = stock.cancels+row.replacement;
        for (const auto node : {left, right}) if (integers[node] < 0) {
            integers[node] = node;
            integers[nodes+node] = edges;
            integers[nodes*4+node] = edges;
        }
        std::int64_t* ip[4]; double* fp[2]; std::uint8_t* bp[4];
        for (std::int64_t i = 0; i < 4; ++i) { ip[i] = integers.data()+i*nodes; bp[i] = flags.data()+i*nodes; }
        for (std::int64_t i = 0; i < 2; ++i) fp[i] = sums.data()+i*nodes;
        burst_union_one(nodes, ip, fp, bp, left, right, score.time, score.price);
        ++edges;
    }
};

struct TransformSpec {
    std::int64_t signature, kind;
    double scale;
    const double *left, *right;
    const double* extra;
    const std::int64_t* identities;
};
static_assert(sizeof(TransformSpec) == 56);

double transform_score(const TransformSpec& p, const CandidateRow& row, double score, const CandidateStock& stock) {
    const auto directed = row.values[9];
    if (p.kind == 1) return score*std::exp(-std::abs(directed)/p.scale);
    if (p.kind == 2 || p.kind == 3) {
        const auto evidence = std::isnan(directed) ? missing : std::max((p.kind == 2 ? 1 : -1)*directed, 0.0);
        return score*(1.0-std::exp(-evidence/p.scale));
    }
    if (p.kind == 4) {
        const auto old = p.left[row.cancel], next = p.right[row.replacement];
        if (!std::isfinite(old) || old < 0 || !std::isfinite(next) || next < 0) return missing;
        const auto improvement = old > 0 ? 1.0-std::exp(-(std::max(old-next, 0.0)/old)/p.scale) : 0.0;
        return score*improvement;
    }
    if (p.kind == 5) return (score*p.left[row.replacement])*p.right[row.replacement];
    if (p.kind == 6) return score*p.left[row.cancel];
    if (p.kind == 7) {
        const auto strength = p.left[row.cancel], old = p.extra[row.cancel], next = p.right[row.replacement];
        if (!std::isfinite(strength) || !std::isfinite(old) || old < 0 || !std::isfinite(next) || next < 0) return missing;
        if (strength == 0) return 0;
        const auto new_id = stock.integer[0][row.replacement];
        std::int64_t choice = -1;
        for (std::int64_t i = 0; i < 2; ++i)
            if (p.identities[i*stock.cancels+row.cancel] >= 0 && p.identities[i*stock.cancels+row.cancel] != new_id) {
                choice = i; break;
            }
        if (choice < 0 || !std::isfinite(score)) return missing;
        const auto time = p.extra[(choice+1)*stock.cancels+row.cancel];
        if (!std::isfinite(time)) return missing;
        const auto improvement = old > 0 ? 1.0-std::exp(-(std::max(old-next, 0.0)/old)/p.scale) : 0.0;
        return (strength*time)*(score*improvement);
    }
    throw std::invalid_argument("unknown native pair transform kind");
}

double response_saturation(double evidence, double scale, const NumpyLoop* exp = nullptr) {
    if (evidence == 0.0 && scale > 0.0) return 0.0;
    double kernel = -evidence / scale;
    if (exp) numpy_unary(*exp, std::span(&kernel, 1));
    else kernel = std::exp(kernel);
    return 1.0 - kernel;
}

double bbo_price_amplitude(double directed, double scale, const NumpyLoop* expm1) {
    double kernel = -std::max(directed, 0.0)/scale;
    if (expm1) numpy_unary(*expm1, std::span(&kernel, 1));
    else kernel = std::expm1(kernel);
    return -kernel;
}

struct ResponseProfile {
    double price, quantity, queue, marketability, raw_tick;
    std::int64_t public_mode;
    const double *cancel_ahead, *new_ahead, *cancel_quantity, *new_quantity, *old_price, *side_sign, *opponent;
    const std::uint8_t *pure, *cancel_valid, *new_valid;
};
static_assert(sizeof(ResponseProfile) == 128);
struct ActionProfile { double values[3]; };

ActionProfile response_profile(const ResponseProfile& p, const PairResponseInput& row, const CandidateStock& stock,
                               bool bbo = false, const NumpyLoop* expm1 = nullptr, const NumpyLoop* action_exp = nullptr) {
    const auto directed = row.directed_price, old = stock.floating[10][row.cancel], next = stock.floating[0][row.replacement];
    const auto quantity_evidence = [](double a, double b) {
        return std::isfinite(a) && a > 0 && std::isfinite(b) && b >= 0 ? std::max(a-b, 0.0)/a : 0.0;
    };
    const auto aggressive = std::isfinite(directed) ? std::max(directed, 0.0) : 0.0;
    const auto retreat = std::isfinite(directed) ? std::max(-directed, 0.0) : 0.0;
    ActionProfile result{{bbo ? bbo_price_amplitude(directed, p.price, expm1) : response_saturation(aggressive, p.price),
        std::max(response_saturation(retreat, p.price), response_saturation(quantity_evidence(old, next), p.quantity)),
        bbo ? 0.0 : response_saturation(quantity_evidence(p.cancel_ahead[row.cancel], p.new_ahead[row.replacement]), p.queue)}};
    if (p.public_mode && p.pure[row.replacement]) {
        if (p.public_mode <= 2) {
            const auto raw = old > 0 ? p.cancel_quantity[row.cancel]/old : 0.0;
            result.values[1] = std::clamp(raw, 0.0, 1.0);
        } else result.values[1] = response_saturation(quantity_evidence(old, p.new_quantity[row.replacement]), p.quantity);
        if (p.public_mode == 2 || p.public_mode == 4) {
            const auto directed_gap = p.side_sign[row.replacement]*(p.opponent[row.replacement]-p.old_price[row.cancel]);
            const auto gap = std::isnan(directed_gap) ? missing : std::max(directed_gap, 0.0);
            result.values[0] = std::clamp(response_saturation(gap, p.raw_tick*p.marketability, action_exp), 0.0, 1.0);
        }
    }
    return result;
}

struct ResponseSpec {
    ResponseIndex* index;
    std::int64_t signature, profile, rules, no_shock;
    const std::int64_t* descriptors;
};
static_assert(sizeof(ResponseSpec) == 48);
struct ResponsePlanConfig {
    std::int64_t profiles, groups;
    const ResponseProfile* profile;
    const ResponseSpec* spec;
};
static_assert(sizeof(ResponsePlanConfig) == 32);
struct ResponseWinner { LocalWinner local; std::int64_t kind = -1, shock_sequence = -1, action_timestamp = 0; };
static_assert(sizeof(ResponseWinner) == 80);

struct BboRecord {
    std::int64_t event, cancel;
    std::uint64_t replacement_and_side;
    std::int64_t ordinal, origin;
    double value;
    std::int64_t replacement() const { return replacement_and_side >> 1; }
    std::int64_t side() const { return replacement_and_side & 1; }
    auto action(const CandidateStock& stock) const {
        return std::tuple(std::min(stock.integer[6][cancel], stock.integer[2][replacement()]),
            std::min(stock.integer[5][cancel], stock.integer[1][replacement()]),
            stock.integer[0][stock.integer[4][cancel]]);
    }
};
static_assert(sizeof(BboRecord) == 48);
struct OwnedBboGraph {
    static constexpr std::int64_t block_size = 4096;
    static constexpr auto empty_slot = std::numeric_limits<std::uint64_t>::max();
    std::int64_t count = 0, capacity = 0, slot_count = 128;
    // Compare full hashes before loading record keys and reuse those hashes when growing the table.
    std::vector<std::uint64_t> slots = std::vector<std::uint64_t>(slot_count, empty_slot);
    std::vector<std::unique_ptr<BboRecord[]>> blocks;
    std::vector<std::int64_t> source_offsets;
    std::function<void(std::int64_t)> admit;
    bool exported = false;
    void seal() { decltype(slots){}.swap(slots); }
    void release_edges() {
        decltype(blocks){}.swap(blocks);
        decltype(source_offsets){}.swap(source_offsets);
        capacity = 0;
        exported = true;
    }
    BboRecord& record(std::int64_t row) { return blocks[row/block_size][row%block_size]; }
    void put(const CandidateStock& stock, BboRecord candidate) {
        const auto* ids = stock.integer[0];
        const auto replacement = ids[candidate.replacement()];
        const auto hash = bbo_edge_hash(candidate.event,candidate.side(),replacement);
        const auto [row, inserted] = find_or_insert_bbo_edge(*this, hash, [&](auto index) {
            const auto& edge = record(index);
            return edge.event == candidate.event && edge.side() == candidate.side()
                && ids[edge.replacement()] == replacement;
        });
        auto& incumbent = record(row);
        if (!inserted) {
            if (candidate.value < incumbent.value) return;
            if (candidate.value == incumbent.value) {
                const auto next = candidate.action(stock), previous = incumbent.action(stock);
                if (next > previous || (next == previous
                    && std::tie(candidate.origin,candidate.ordinal) >= std::tie(incumbent.origin,incumbent.ordinal))) return;
            }
        }
        incumbent = candidate;
    }
    BboSlot lookup_slot(std::int64_t index, std::uint32_t hash) const {
        const auto value = slots[index];
        if (value == empty_slot) return {-1, false};
        return {static_cast<std::uint32_t>(value), static_cast<std::uint32_t>(value >> 32) == hash};
    }
    void set_slot(std::int64_t index, std::int64_t row, std::uint32_t hash) {
        slots[index] = (static_cast<std::uint64_t>(hash) << 32) | static_cast<std::uint32_t>(row);
    }
    std::int64_t retained() const { return slots.capacity()*8+capacity*sizeof(BboRecord)+blocks.capacity()*sizeof(void*)
        +source_offsets.capacity()*8; }
    bool prepare_insert() {
        if (count == std::numeric_limits<std::uint32_t>::max())
            throw std::length_error("native BBO graph row exceeds packed slot capacity");
        const bool grow = count == capacity, rehash = (count+1)*2 >= slot_count;
        const bool grow_pointers = grow && blocks.size() == blocks.capacity();
        const auto pointer_capacity = std::max<std::size_t>(1, blocks.capacity()*2);
        if (grow || rehash) admit((grow ? block_size*static_cast<std::int64_t>(sizeof(BboRecord)) : 0)
            +(grow_pointers ? pointer_capacity*sizeof(void*) : 0)
            +(rehash ? slot_count*16 : 0));
        if (grow) {
            if (grow_pointers) blocks.reserve(pointer_capacity);
            blocks.push_back(std::make_unique_for_overwrite<BboRecord[]>(block_size));
            capacity += block_size;
        }
        if (rehash) {
            const auto mask = static_cast<std::uint64_t>(slot_count*2-1);
            std::vector<std::uint64_t> next(slot_count*2, empty_slot);
            for (const auto value : slots) {
                if (value == empty_slot) continue;
                auto index = (value >> 32) & mask;
                while (next[index] != empty_slot) index = (index+1)&mask;
                next[index] = value;
            }
            slots.swap(next); slot_count *= 2;
        }
        return rehash;
    }
};

void copy_bbo_graph(OwnedBboGraph& graph, const CandidateStock& stock, std::int64_t offset, std::int64_t count,
                    std::int64_t stride, std::int64_t* integers, double* values) {
    if (graph.exported) throw std::invalid_argument("native BBO graph has already been transferred");
    std::int64_t emitted = 0;
    while (emitted < count) {
        const auto position = offset+emitted;
        const auto start = position%OwnedBboGraph::block_size;
        const auto length = std::min(count-emitted,OwnedBboGraph::block_size-start);
        const auto* records = graph.blocks[position/OwnedBboGraph::block_size].get()+start;
        for (std::int64_t row = 0; row < length; ++row) {
            const auto& edge = records[row];
            const auto [timestamp,sequence,cancel] = edge.action(stock);
            const auto replacement = edge.replacement();
            const auto destination = emitted+row;
            const auto ordinal = edge.ordinal+(graph.source_offsets.empty() ? 0 : graph.source_offsets[edge.origin]);
            const std::int64_t columns[] = {edge.event,edge.side(),stock.integer[0][replacement],timestamp,
                sequence,cancel,stock.integer[2][replacement],stock.integer[1][replacement],ordinal};
            for (std::int64_t column = 0; column < 9; ++column) integers[column*stride+destination] = columns[column];
            values[destination] = edge.value;
        }
        emitted += length;
    }
}

std::pair<bool, double> bbo_response_exponent(bool buying, bool own, double old_price, double submit_seq,
        std::int64_t submit_ts, std::int64_t terminal_ts, double terminal_seq,
        std::int64_t action_seq, std::int64_t action_ts, std::int64_t ts, std::int64_t seq,
        double bid, double ask, bool changed, double wall_scale, double event_scale, double power) {
    if (!((changed == buying) == own && (buying ? old_price < ask : old_price > bid)
        && submit_seq < seq && seq < action_seq && submit_ts < ts && ts <= terminal_ts
        && (!std::isfinite(terminal_seq) || seq <= terminal_seq))) return {false, 0};
    const double wall = static_cast<double>(action_ts-ts)/1e9;
    const double gap = static_cast<double>(std::max<std::int64_t>(action_seq-seq-1, 0));
    return {true, -.5*weighted(wall/wall_scale, power)-.5*weighted(gap/event_scale, power)};
}

struct BboSpec {
    std::int64_t signature, geometry, events, own, support_only, cache_budget;
    double wall, event_scale, power, penalty;
    const std::int64_t *timestamps, *sequences, *submit_timestamps, *terminal_timestamps;
    const double *bid, *ask, *delta, *strength, *submit_sequences, *terminal_sequences, *old_price;
    const std::uint8_t *changed, *is_limit;
    const ResponseProfile* profile;
};
static_assert(sizeof(BboSpec) == 192);
struct BboPlanConfig { std::int64_t count; const BboSpec* specs; };
struct BboMath {
    const NumpyLoop* window_exp = nullptr;
    const NumpyLoop* action_exp = nullptr;
    const NumpyLoop* action_expm1 = nullptr;
};
struct BboWindowRow { std::int64_t event; double weight; std::int64_t kind; };
static_assert(sizeof(BboWindowRow) == 24);

struct BboGeometry {
    BboSpec p;
    BboMath math;
    std::int64_t old = -1, timestamp = 0, sequence = 0, generation = 0, left = 0, right = 0;
    std::vector<BboWindowRow> window;
    std::int64_t positive[2] = {0, 0}, traversals = 0, hits = 0;
    double minimum[2] = {0, 0}, maximum[2] = {0, 0};
    bool cached = false;
    BboGeometry(const BboSpec& spec, BboMath loops) : p(spec), math(loops) {}
    std::int64_t retained() const { return sizeof(BboGeometry)+window.capacity()*sizeof(BboWindowRow); }
    std::pair<bool, double> exponent(std::int64_t event, bool buy) const {
        return bbo_response_exponent(buy, p.own, p.old_price[old], p.submit_sequences[old],
            p.submit_timestamps[old], p.terminal_timestamps[old], p.terminal_sequences[old], sequence, timestamp,
            p.timestamps[event], p.sequences[event], p.bid[event], p.ask[event], p.changed[event],
            p.wall, p.event_scale, p.power);
    }
    std::pair<bool, double> weight(std::int64_t event, bool buy) const {
        auto [eligible, value] = exponent(event, buy);
        if (!eligible) return {false, 0.};
        if (math.window_exp) numpy_unary(*math.window_exp, std::span(&value, 1));
        else value = std::exp(value);
        return {true, p.strength[event]*value};
    }
    void prepare(std::int64_t old_position, std::int64_t ts, std::int64_t seq, bool buy,
                 const std::function<void(std::int64_t)>& admit) {
        if (old == old_position && timestamp == ts && sequence == seq) { ++hits; return; }
        old = old_position; timestamp = ts; sequence = seq; ++generation; ++traversals;
        const auto lower = static_cast<std::int64_t>(std::max(static_cast<__int128>(ts)-3110000000LL,
            static_cast<__int128>(std::numeric_limits<std::int64_t>::min())));
        left = std::max(std::lower_bound(p.timestamps, p.timestamps+p.events, lower)-p.timestamps,
            std::upper_bound(p.timestamps, p.timestamps+p.events, p.submit_timestamps[old])-p.timestamps);
        right = std::max(left, std::min(std::upper_bound(p.timestamps, p.timestamps+p.events, ts)-p.timestamps,
            std::upper_bound(p.timestamps, p.timestamps+p.events, p.terminal_timestamps[old])-p.timestamps));
        cached = static_cast<__int128>(right-left)*sizeof(BboWindowRow) <= p.cache_budget;
        window.clear();
        if (!cached) return;
        if (static_cast<std::uint64_t>(right-left) > window.capacity()) {
            admit((right-left)*sizeof(BboWindowRow));
            window.reserve(right-left);
        }
        std::fill_n(positive, 2, 0);
        std::fill_n(minimum, 2, std::numeric_limits<double>::infinity());
        std::fill_n(maximum, 2, 0.);
        const auto record = [&](const BboWindowRow& row) {
            if (std::isfinite(row.weight) && row.weight > 0) {
                ++positive[row.kind];
                minimum[row.kind] = std::min(minimum[row.kind], row.weight);
                maximum[row.kind] = std::max(maximum[row.kind], row.weight);
            }
        };
        if (math.window_exp) {
            std::array<double, 256> inputs;
            std::size_t count = 0;
            auto flush = [&] {
                numpy_unary(*math.window_exp, std::span(inputs).first(count));
                auto first = window.size()-count;
                for (std::size_t i = 0; i < count; ++i) {
                    auto& row = window[first+i];
                    row.weight = p.strength[row.event]*inputs[i];
                    record(row);
                }
                count = 0;
            };
            for (auto event = left; event < right; ++event) {
                const auto [eligible, value] = exponent(event, buy);
                if (!eligible) continue;
                const std::int64_t kind = (buy ? 1 : -1)*p.delta[event] > 0 ? 0 : 1;
                window.push_back({event, 0., kind});
                inputs[count++] = value;
                if (count == inputs.size()) flush();
            }
            flush();
            return;
        }
        for (auto event = left; event < right; ++event) {
            const auto value = weight(event, buy);
            if (!value.first) continue;
            const std::int64_t kind = (buy ? 1 : -1)*p.delta[event] > 0 ? 0 : 1;
            window.push_back({event, value.second, kind});
            record(window.back());
        }
    }
};

struct BboSupportKey {
    std::int64_t old, timestamp, sequence;
    bool operator==(const BboSupportKey&) const = default;
};
struct BboSupportHash {
    std::size_t operator()(const BboSupportKey& key) const {
        return mix_key(static_cast<std::uint64_t>(key.old))
            ^ mix_key(static_cast<std::uint64_t>(key.timestamp))
            ^ mix_key(static_cast<std::uint64_t>(key.sequence));
    }
};
struct BboSupportMemo {
    std::int64_t positive[2];
    double minimum[2], maximum[2];
};

struct BboState {
    BboSpec p;
    BboGeometry& geometry;
    std::vector<double> best;
    OwnedBboGraph graph;
    std::int64_t positive = 0, rejected = 0, sources = 0, generation = -1;
    double maximum[2] = {0, 0};
    std::int64_t work[8]{};
    std::unordered_map<BboSupportKey,BboSupportMemo,BboSupportHash> support_memos;
    BboSupportMemo* active_memo = nullptr;
    BboState(const BboSpec& spec, BboGeometry& windows) : p(spec), geometry(windows), best(p.events*2, 0) {}
    std::int64_t retained() const { return sizeof(BboState)+best.capacity()*8+graph.retained()
        +support_memos.size()*256+support_memos.bucket_count()*sizeof(void*); }
    void consume(const CandidateRow& row, const ScoreComponents& components, const CandidateStock& stock, bool collect_work = false) {
        if (collect_work) ++work[0];
        const auto old = stock.integer[4][row.cancel];
        if (!(std::isfinite(components.score) && components.score > 0 && p.is_limit[old] && p.old_price[old] > 0)
            || p.submit_timestamps[old] == std::numeric_limits<std::int64_t>::min()) return;
        const auto profile = response_profile(*p.profile, response_input(row), stock, true,
            geometry.math.action_expm1, geometry.math.action_exp);
        const double amplitude[2] = {std::clamp(components.score*profile.values[0], 0.0, 1.0),
            std::clamp(components.score*profile.values[1], 0.0, 1.0)};
        if (!(amplitude[0] > 0 || amplitude[1] > 0)) return;
        if (collect_work) ++work[1];
        const bool buy = stock.side[old] == 1;
        const auto ts = std::min(stock.integer[6][row.cancel], stock.integer[2][row.replacement]);
        const auto seq = std::min(stock.integer[5][row.cancel], stock.integer[1][row.replacement]);
        const BboSupportKey key{old,ts,seq};
        const bool multiple = (row.cancel > 0 && stock.integer[4][row.cancel-1] == old)
            || (row.cancel+1 < stock.cancels && stock.integer[4][row.cancel+1] == old);
        const bool memo_enabled = p.support_only && p.penalty == 0 && multiple;
        const bool continuing = geometry.cached && generation == geometry.generation
            && geometry.old == old && geometry.timestamp == ts && geometry.sequence == seq;
        auto memo = memo_enabled && !continuing ? support_memos.find(key) : support_memos.end();
        if (memo != support_memos.end()) {
            bool unchanged = true;
            for (std::int64_t kind = 0; kind < 2; ++kind)
                if (std::isfinite(amplitude[kind]) && amplitude[kind] > 0
                    && (amplitude[kind] > memo->second.maximum[kind]
                        || !(memo->second.minimum[kind]*amplitude[kind] > 0))) unchanged = false;
            if (unchanged) {
                if (collect_work) ++work[2];
                for (std::int64_t kind = 0; kind < 2; ++kind)
                    if (std::isfinite(amplitude[kind]) && amplitude[kind] > 0) positive += memo->second.positive[kind];
                return;
            }
        }
        geometry.prepare(old, ts, seq, buy, graph.admit);
        if (generation != geometry.generation) { generation = geometry.generation; std::fill_n(maximum, 2, 0); }
        if (!continuing) active_memo = nullptr;
        if (memo_enabled && !continuing && geometry.cached) {
            if (memo == support_memos.end() && support_memos.size() < static_cast<std::uint64_t>(p.cache_budget/512)) {
                const bool grow = support_memos.size()+1 > support_memos.max_load_factor()*support_memos.bucket_count();
                graph.admit(512+(grow ? support_memos.bucket_count()*sizeof(void*)*2 : 0));
                BboSupportMemo value{{geometry.positive[0],geometry.positive[1]},
                    {geometry.minimum[0],geometry.minimum[1]},{0,0}};
                memo = support_memos.emplace(key,value).first;
            }
            if (memo != support_memos.end()) {
                active_memo = &memo->second;
                std::copy_n(active_memo->maximum,2,maximum);
            }
        }
        const auto apply = [&](const BboWindowRow& entry, bool count, bool update) {
            const double value = entry.weight*amplitude[entry.kind];
            if (!std::isfinite(value) || value <= 0) return;
            if (count) {
                ++positive;
                if (value <= p.penalty) ++rejected;
                else if (!p.support_only) graph.put(stock, {entry.event,row.cancel,
                    (static_cast<std::uint64_t>(row.replacement) << 1) | static_cast<std::uint64_t>(!buy),
                    sources++,0,value});
            }
            auto& previous = best[(buy ? 0 : p.events)+entry.event];
            if (update && value > previous) previous = value;
        };
        if (geometry.cached && p.support_only && p.penalty == 0) {
            for (std::int64_t kind = 0; kind < 2; ++kind) {
                if (!std::isfinite(amplitude[kind]) || amplitude[kind] <= 0) continue;
                const bool direct_count = geometry.minimum[kind]*amplitude[kind] > 0;
                if (collect_work && direct_count) ++work[3];
                if (direct_count) positive += geometry.positive[kind];
                const bool update = amplitude[kind] > maximum[kind];
                if (!direct_count || update) {
                    if (collect_work) {
                        work[4] += !direct_count;
                        work[5] += update;
                        work[6] += geometry.window.size();
                    }
                    for (const auto& entry : geometry.window)
                        if (entry.kind == kind) apply(entry, !direct_count, update);
                }
                maximum[kind] = std::max(maximum[kind], amplitude[kind]);
            }
            if (active_memo) std::copy_n(maximum,2,active_memo->maximum);
        } else if (geometry.cached) {
            bool count[2]{}, update[2]{};
            for (std::int64_t kind = 0; kind < 2; ++kind) {
                const auto cap = geometry.maximum[kind]*amplitude[kind];
                if (!(std::isfinite(cap) && cap > 0)) continue;
                if (cap <= p.penalty && geometry.minimum[kind]*amplitude[kind] > 0) {
                    // The same rounded products are positive and below or equal to the penalty.
                    positive += geometry.positive[kind];
                    rejected += geometry.positive[kind];
                    if (collect_work) ++work[3];
                } else count[kind] = true;
                update[kind] = amplitude[kind] > maximum[kind];
                if (update[kind]) maximum[kind] = amplitude[kind];
            }
            if (count[0] || count[1] || update[0] || update[1]) {
                if (collect_work) work[6] += geometry.window.size();
                for (const auto& entry : geometry.window)
                    if (count[entry.kind] || update[entry.kind])
                        apply(entry, count[entry.kind], update[entry.kind]);
            }
        } else {
            if (collect_work) work[7] += geometry.right-geometry.left;
            for (auto event = geometry.left; event < geometry.right; ++event) {
                const auto value = geometry.weight(event, buy);
                if (value.first) apply({event, value.second, (buy ? 1 : -1)*p.delta[event] > 0 ? 0 : 1}, true, true);
            }
        }
    }
};

struct NativePairPlan {
    bool profile_components = false;
    NativeLocalPlan local;
    const std::int64_t state_budget;
    std::int64_t score_tile_bytes = 0;
    std::vector<GroupState> groups;
    std::vector<BurstState> bursts;
    std::vector<TransformSpec> transforms;
    std::vector<LocalWinner> transformed_winners;
    std::vector<ResponseSpec> responses;
    std::vector<ResponseProfile> response_profiles;
    std::vector<ActionProfile> action_profiles;
    std::vector<ResponseWinner> response_winners;
    std::int64_t response_first_cancel = 0, response_cancel_count = 0;
    std::vector<ResponseRuleHit> response_action_hits;
    std::array<std::int64_t, 3> response_action_key{0, 0, -1};
    ResponseBounds response_action_bounds;
    std::span<const ResponseBounds> response_cancel_bounds, response_submit_bounds;
    std::vector<std::unique_ptr<BboGeometry>> bbo_geometries;
    std::vector<std::unique_ptr<BboState>> bbos;
    std::int64_t bbo_budget = 0;
    std::int64_t response_counters[3] = {0, 0, 0};
    std::int64_t response_work[5]{};
    std::vector<std::int64_t> source_rows;
    NativePairPlan(CandidateCursor& cursor, std::int64_t signatures, const Signature* parameters,
                   const std::uint8_t* displayed, const std::uint8_t* visible,
                   std::int64_t group_count, const std::int64_t* group_specs,
                   std::int64_t burst_count, const std::int64_t* burst_specs,
                   std::int64_t transform_count, const TransformSpec* transform_specs, std::int64_t budget,
                   bool retain_local_winners = true)
        : local(cursor, signatures, parameters, displayed, visible, budget, retain_local_winners), state_budget(budget) {
        auto required = static_cast<__int128>(local.retained())+sizeof(NativePairPlan)-sizeof(NativeLocalPlan)
            +static_cast<__int128>(signatures)*8+static_cast<__int128>(group_count)*sizeof(GroupState);
        if (group_count < 0 || required > budget) throw std::length_error("native pair reducer state exceeds budget");
        for (std::int64_t i = 0; i < group_count; ++i) {
            const auto signature = group_specs[i*2], maximum = group_specs[i*2+1];
            if (signature < 0 || signature >= signatures || maximum < 1 || maximum > 127)
                throw std::invalid_argument("invalid native bounded group specification");
            required += (static_cast<__int128>(cursor.p.cancels)+cursor.p.orders)*(1+maximum*96);
        }
        if (burst_count < 0) throw std::invalid_argument("invalid native burst specification count");
        required += static_cast<__int128>(burst_count)*(sizeof(BurstState)
            +(static_cast<__int128>(cursor.p.cancels)+cursor.p.orders)*60);
        for (std::int64_t i = 0; i < burst_count; ++i)
            if (burst_specs[i] < 0 || burst_specs[i] >= signatures)
                throw std::invalid_argument("invalid native burst signature");
        if (transform_count < 0) throw std::invalid_argument("invalid native transform specification count");
        required += static_cast<__int128>(transform_count)*(sizeof(TransformSpec)
            +static_cast<__int128>(cursor.p.cancels)*sizeof(LocalWinner));
        for (std::int64_t i = 0; i < transform_count; ++i) {
            const auto& p = transform_specs[i];
            if (p.signature < 0 || p.signature >= signatures || p.kind < 1 || p.kind > 7
                || !std::isfinite(p.scale) || p.scale <= 0
                || (p.kind >= 4 && !p.left) || ((p.kind == 4 || p.kind == 5 || p.kind == 7) && !p.right)
                || (p.kind == 7 && (!p.extra || !p.identities)))
                throw std::invalid_argument("invalid native pair transform specification");
        }
        if (required > budget) throw std::length_error("native pair reducer state exceeds budget");
        groups.reserve(group_count);
        for (std::int64_t i = 0; i < group_count; ++i)
            groups.emplace_back(group_specs[i*2], group_specs[i*2+1], cursor.p);
        bursts.reserve(burst_count);
        for (std::int64_t i = 0; i < burst_count; ++i)
            bursts.emplace_back(burst_specs[i], local.signatures[burst_specs[i]], cursor.p);
        transforms.assign(transform_specs, transform_specs+transform_count);
        transformed_winners.resize(transform_count*cursor.p.cancels);
        source_rows.resize(signatures, 0);
    }
    std::int64_t retained() const {
        std::int64_t result = local.retained()+sizeof(NativePairPlan)-sizeof(NativeLocalPlan)
            +groups.capacity()*sizeof(GroupState)+bursts.capacity()*sizeof(BurstState)+source_rows.capacity()*8
            +transforms.capacity()*sizeof(TransformSpec)+transformed_winners.capacity()*sizeof(LocalWinner)+score_tile_bytes;
        result += responses.capacity()*sizeof(ResponseSpec)+response_profiles.capacity()*sizeof(ResponseProfile)
            +action_profiles.capacity()*sizeof(ActionProfile)+response_winners.capacity()*sizeof(ResponseWinner);
        result += response_action_hits.capacity()*sizeof(ResponseRuleHit);
        result += bbo_geometries.capacity()*sizeof(void*)+bbos.capacity()*sizeof(void*);
        for (const auto& geometry : bbo_geometries) if (geometry) result += geometry->retained();
        for (const auto& state : bbos) result += state->retained();
        for (const auto& group : groups) result += group.retained();
        for (const auto& burst : bursts) result += burst.retained();
        return result;
    }
    void bind_bbo(const BboPlanConfig& config, std::int64_t budget, BboMath math = {}) {
        if (!bbos.empty() || local.cursor.cancel || local.cursor.offset || config.count < 0)
            throw std::invalid_argument("native BBO binding requires an unconsumed pair plan");
        auto required = static_cast<__int128>(retained())+static_cast<__int128>(config.count)
            *(sizeof(BboState)+sizeof(BboGeometry)+1024+16);
        for (std::int64_t i = 0; i < config.count; ++i) {
            const auto& p = config.specs[i];
            if (p.signature < 0 || static_cast<std::size_t>(p.signature) >= local.signatures.size()
                || p.geometry < 0 || p.geometry >= config.count || p.events < 0 || p.cache_budget < 0 || !p.profile
                || !(std::isfinite(p.wall) && p.wall > 0 && std::isfinite(p.event_scale) && p.event_scale > 0
                    && std::isfinite(p.power) && p.power > 0 && std::isfinite(p.penalty) && p.penalty >= 0))
                throw std::invalid_argument("invalid native BBO specification");
            if (math.window_exp && p.power != 1.)
                throw std::invalid_argument("exact native BBO exponential requires a linear kernel and a GIL-free loop");
            required += static_cast<__int128>(p.events)*16;
        }
        if (required > budget) throw std::length_error("native BBO state exceeds configured budget");
        bbo_budget = budget;
        bbo_geometries.resize(config.count);
        bbos.reserve(config.count);
        for (std::int64_t i = 0; i < config.count; ++i) {
            const auto& p = config.specs[i];
            if (!bbo_geometries[p.geometry]) bbo_geometries[p.geometry] = std::make_unique<BboGeometry>(p, math);
            auto state = std::make_unique<BboState>(p, *bbo_geometries[p.geometry]);
            state->graph.admit = [this](std::int64_t extra) {
                if (extra < 0 || static_cast<__int128>(retained())+extra > bbo_budget)
                    throw std::length_error("native BBO growth exceeds configured state budget");
            };
            bbos.push_back(std::move(state));
        }
    }
    void bind_response(const ResponsePlanConfig& config, std::int64_t budget, bool reuse_action = false,
                       std::int64_t first_cancel = 0, std::int64_t last_cancel = -1) {
        if (!responses.empty() || local.cursor.cancel || local.cursor.offset)
            throw std::invalid_argument("native response binding requires an unconsumed pair plan");
        if (last_cancel == -1) last_cancel = local.cursor.p.cancels;
        if (first_cancel < 0 || last_cancel < first_cancel || last_cancel > local.cursor.p.cancels)
            throw std::invalid_argument("native response winner range is outside the cancel axis");
        response_first_cancel = first_cancel;
        response_cancel_count = last_cancel - first_cancel;
        const auto required = static_cast<__int128>(retained())+static_cast<__int128>(config.profiles)
            *(sizeof(ResponseProfile)+sizeof(ActionProfile))+static_cast<__int128>(config.groups)
            *(sizeof(ResponseSpec)+static_cast<__int128>(response_cancel_count)*sizeof(ResponseWinner));
        if (config.groups < 0 || config.profiles < 0 || required > budget)
            throw std::length_error("native response reducer state exceeds configured budget");
        for (std::int64_t i = 0; i < config.groups; ++i) {
            const auto& p = config.spec[i];
            if (!p.index || p.signature < 0 || static_cast<std::size_t>(p.signature) >= local.signatures.size()
                || p.profile < 0 || p.profile >= config.profiles || p.rules < 0)
                throw std::invalid_argument("invalid native response group");
            for (std::int64_t r = 0; r < p.rules; ++r)
                if (p.descriptors[r*3] < 0 || p.descriptors[r*3] >= p.index->p.rules
                    || p.descriptors[r*3+1] < 0 || p.descriptors[r*3+1] > 2)
                    throw std::invalid_argument("invalid native response rule");
        }
        for (std::int64_t i = 0; i < config.profiles; ++i) {
            const auto& p = config.profile[i];
            if (!(std::isfinite(p.price) && p.price > 0 && std::isfinite(p.quantity) && p.quantity > 0
                && std::isfinite(p.queue) && p.queue > 0) || p.public_mode < 0 || p.public_mode > 4
                || !p.cancel_ahead || !p.new_ahead || !p.cancel_valid || !p.new_valid)
                throw std::invalid_argument("invalid native response profile");
        }
        responses.assign(config.spec, config.spec+config.groups);
        response_profiles.assign(config.profile, config.profile+config.profiles);
        action_profiles.resize(config.profiles);
        response_winners.resize(config.groups*response_cancel_count);
        if (reuse_action && !responses.empty()) {
            const auto* index = responses.front().index;
            if (std::any_of(responses.begin(), responses.end(), [&](const auto& spec) { return spec.index != index; })) {
                throw std::invalid_argument("response action cache requires one shared index");
            }
            if (required+static_cast<__int128>(index->p.rules)*sizeof(ResponseRuleHit) > budget) {
                throw std::length_error("response action cache exceeds configured budget");
            }
            response_action_hits.resize(index->p.rules);
        }
    }
    void consume_responses(const CandidateRow& row) {
        consume_responses(response_input(row));
    }
    void consume_responses(const PairResponseInput& row) {
        if (profile_components) ++response_work[0];
        const auto& stock = local.cursor.p;
        const bool reuse_action = !response_action_hits.empty();
        bool prepared_action = false;
        std::int64_t ts = 0, seq = 0, side = 0, old_id = 0, new_id = 0;
        for (std::size_t i = 0; i < responses.size(); ++i) {
            const auto& p = responses[i];
            auto score = local.components[p.signature];
            if (!std::isfinite(score.score) || !response_profiles[p.profile].cancel_valid[row.cancel]
                || !response_profiles[p.profile].new_valid[row.replacement]) {
                if (profile_components) ++response_work[1];
                continue;
            }
            auto& winner = response_winners[i*response_cancel_count+row.cancel-response_first_cancel];
            // 开盘索引的冲击强度和衰减均在 [0,1]。同分仍走原查询和决胜。
            if (reuse_action && winner.local.replacement >= 0 && score.score < winner.local.values[3]) continue;
            if (!prepared_action) {
                const auto old = stock.integer[4][row.cancel];
                side = stock.side[old] == 1 ? 0 : 1;
                ts = std::min(stock.integer[6][row.cancel], stock.integer[2][row.replacement]);
                seq = std::min(stock.integer[5][row.cancel], stock.integer[1][row.replacement]);
                old_id = stock.integer[0][old];
                new_id = stock.integer[0][row.replacement];
                if (reuse_action) {
                    const std::array<std::int64_t, 3> key{ts, seq, side};
                    if (response_action_key != key) {
                        response_action_key = key;
                        if (response_cancel_bounds.empty()) {
                            response_action_bounds = responses.front().index->bounds(ts, seq);
                        } else {
                            const auto& cancel = response_cancel_bounds[row.cancel];
                            const auto& submit = response_submit_bounds[row.replacement];
                            // Both searches are monotone in their action coordinates. Combining
                            // their minima gives the joint window even when time and sequence disagree.
                            response_action_bounds = {std::min(cancel.first, submit.first),
                                                      std::min(cancel.second, submit.second)};
                        }
                        std::fill(response_action_hits.begin(), response_action_hits.end(), ResponseRuleHit{});
                    }
                }
                for (std::size_t j = 0; j < response_profiles.size(); ++j)
                    action_profiles[j] = response_profile(response_profiles[j], row, stock);
                prepared_action = true;
            }
            const auto& profile = action_profiles[p.profile];
            double best = -std::numeric_limits<double>::infinity();
            std::int64_t shock = -1, kind = -1;
            const auto [left, right] = reuse_action ? response_action_bounds : p.index->bounds(ts, seq);
            if (profile_components) ++response_work[2];
            for (std::int64_t rule = 0; rule < p.rules; ++rule) {
                const auto* d = p.descriptors+rule*3;
                const auto consistency = std::clamp(score.score*profile.values[d[1]], 0.0, 1.0);
                if (consistency == 0) {
                    if (profile_components) ++response_work[3];
                    continue;
                }
                if (reuse_action && (consistency < best
                        || (winner.local.replacement >= 0 && consistency < winner.local.values[3]))) continue;
                if (profile_components) ++response_work[4];
                auto* action_hit = reuse_action ? &response_action_hits[d[0]] : nullptr;
                const auto hit = p.index->query_rule(left, right, ts, seq, side, d[0], old_id, new_id,
                    response_counters, action_hit);
                if (hit.first < 0) continue;
                const auto value = std::clamp(hit.second*consistency, 0.0, 1.0);
                const auto shock_seq = p.index->p.sequences[hit.first];
                if (best == -std::numeric_limits<double>::infinity() || value > best || (value == best
                    && (shock_seq > shock || (shock_seq == shock && d[2] > kind)))) {
                    best = value; shock = shock_seq; kind = d[2];
                }
            }
            if (best == -std::numeric_limits<double>::infinity()) { best = 0; kind = p.no_shock; }
            score.score = best;
            if (update_local_winner(winner.local, row, score, stock)) {
                winner.kind = kind; winner.shock_sequence = shock; winner.action_timestamp = ts;
            }
        }
    }
    void consume_structural(const CandidateRow& row) {
        const auto& stock = local.cursor.p;
        const auto old = stock.integer[4][row.cancel];
        const std::int64_t iv[5] = {stock.integer[0][old], stock.integer[5][row.cancel],
            stock.integer[6][row.cancel], stock.integer[0][row.replacement], stock.integer[1][row.replacement]};
        const auto sequence = row.mode & 1 ? 1 : 2;
        for (auto& group : groups) {
            const auto& signature = local.signatures[group.signature];
            if (signature.sequence != 0 && signature.sequence != sequence) continue;
            const auto& score = local.components[group.signature];
            const double fv[6] = {stock.floating[9][row.cancel], stock.floating[0][row.replacement],
                row.values[5], row.values[6], score.time, score.price};
            update_group_candidate(row.cancel, stock.cancels, group.maximum, source_rows[group.signature], false,
                iv, fv, group.split.counts.data(), group.split.integers.data(), group.split.floating.data());
            update_group_candidate(row.replacement, stock.orders, group.maximum, source_rows[group.signature], true,
                iv, fv, group.merge.counts.data(), group.merge.integers.data(), group.merge.floating.data());
        }
        for (auto& burst : bursts) {
            const auto& signature = local.signatures[burst.signature];
            if (signature.sequence == 0 || signature.sequence == sequence)
                burst.consume(row, local.components[burst.signature], stock);
        }
        for (std::size_t i = 0; i < transforms.size(); ++i) {
            const auto& p = transforms[i];
            const auto& signature = local.signatures[p.signature];
            if (signature.sequence != 0 && signature.sequence != sequence) continue;
            auto score = local.components[p.signature];
            score.score = transform_score(p, row, score.score, stock);
            update_local_winner(transformed_winners[i*stock.cancels+row.cancel], row, score, stock);
        }
        for (std::size_t s = 0; s < local.signatures.size(); ++s)
            if (local.signatures[s].sequence == 0 || local.signatures[s].sequence == sequence) ++source_rows[s];
    }
    void consume_bbo(const CandidateRow& row) {
        for (auto& state : bbos) state->consume(row, local.components[state->p.signature], local.cursor.p, profile_components);
    }
    void consume(const CandidateRow& row) {
        local.consume(row);
        consume_scored(row);
    }
    void consume_scored(const CandidateRow& row) {
        consume_structural(row);
        consume_responses(row);
        consume_bbo(row);
    }
};

std::int64_t advance_pair_plan(NativePairPlan& plan, std::int64_t bound, std::int64_t* counts,
                               std::int64_t scratch_budget);
}


void merge_burst(BurstState& target, const BurstState& part) {
    const auto n = target.nodes, shift = target.edges;
    const auto root_of = [&](std::int64_t node) {
        while (target.integers[node] != node) {
            target.integers[node] = target.integers[target.integers[node]];
            node = target.integers[node];
        }
        return node;
    };
    const auto join = [&](std::int64_t left, std::int64_t right) {
        left = root_of(left); right = root_of(right);
        if (left == right) return left;
        const auto keep = std::min(left,right), drop = std::max(left,right);
        target.integers[drop] = keep;
        target.integers[n+keep] = std::min(target.integers[n+keep],target.integers[n+drop]);
        for (std::int64_t j = 0; j < 2; ++j) {
            target.integers[(j+2)*n+keep] += target.integers[(j+2)*n+drop];
            target.sums[j*n+keep] += target.sums[j*n+drop];
            for (std::int64_t k = 0; k < 2; ++k)
                target.flags[(2*j+k)*n+keep] |= target.flags[(2*j+k)*n+drop];
        }
        return keep;
    };
    for (std::int64_t node = 0; node < n; ++node) if (part.integers[node] >= 0) {
        const auto first = part.integers[4*n+node]+shift;
        if (target.integers[node] < 0) {
            target.integers[node] = node;
            target.integers[n+node] = first;
            target.integers[4*n+node] = first;
        } else target.integers[4*n+node] = std::min(target.integers[4*n+node], first);
    }
    for (std::int64_t node = 0; node < n; ++node) if (part.integers[node] >= 0)
        join(node, part.integers[node]);
    for (std::int64_t node = 0; node < n; ++node) if (part.integers[node] == node) {
        const auto root = root_of(node);
        target.integers[n+root] = std::min(target.integers[n+root],part.integers[n+node]+shift);
        for (std::int64_t j = 0; j < 2; ++j) {
            target.integers[(j+2)*n+root] += part.integers[(j+2)*n+node];
            target.sums[j*n+root] += part.sums[j*n+node];
            for (std::int64_t k = 0; k < 2; ++k)
                target.flags[(2*j+k)*n+root] |= part.flags[(2*j+k)*n+node];
        }
    }
    target.edges += part.edges;
}

void merge_pair_plan(NativePairPlan& target, NativePairPlan& part) {
    for (std::size_t i = 0; i < part.local.winners.size(); ++i)
        if (part.local.winners[i].cancel >= 0) target.local.winners[i] = part.local.winners[i];
    for (std::size_t i = 0; i < part.transformed_winners.size(); ++i)
        if (part.transformed_winners[i].cancel >= 0) target.transformed_winners[i] = part.transformed_winners[i];
    for (std::size_t i = 0; i < part.response_winners.size(); ++i)
        if (part.response_winners[i].local.cancel >= 0) target.response_winners[i] = part.response_winners[i];
    for (std::size_t i = 0; i < part.groups.size(); ++i) {
        const auto& from = part.groups[i]; auto& to = target.groups[i];
        for (const bool merge : {false,true}) {
            const auto& source = merge ? from.merge : from.split;
            auto& destination = merge ? to.merge : to.split;
            const auto count = static_cast<std::int64_t>(source.counts.size());
            for (std::int64_t group = 0; group < count; ++group)
                for (std::int64_t slot = 0; slot < source.counts[group]; ++slot) {
                    const auto offset = (group*from.maximum+slot)*6;
                    update_group_candidate(group,count,from.maximum,
                        source.integers[offset+5]+target.source_rows[from.signature],merge,
                        source.integers.data()+offset,source.floating.data()+offset,
                        destination.counts.data(),destination.integers.data(),destination.floating.data());
                }
        }
    }
    for (std::size_t i = 0; i < part.bursts.size(); ++i) merge_burst(target.bursts[i],part.bursts[i]);
    for (std::size_t i = 0; i < part.bbos.size(); ++i) {
        auto& from = *part.bbos[i]; auto& to = *target.bbos[i];
        for (std::size_t j = 0; j < from.best.size(); ++j) to.best[j] = std::max(to.best[j],from.best[j]);
        for (std::int64_t j = 0; j < from.graph.count; ++j) {
            auto edge = from.graph.record(j);
            edge.ordinal += to.sources;
            to.graph.put(target.local.cursor.p,edge);
        }
        to.positive += from.positive; to.rejected += from.rejected; to.sources += from.sources;
        for (std::int64_t j = 0; j < 8; ++j) to.work[j] += from.work[j];
    }
    for (std::size_t i = 0; i < part.bbo_geometries.size(); ++i) if (part.bbo_geometries[i]) {
        target.bbo_geometries[i]->traversals += part.bbo_geometries[i]->traversals;
        target.bbo_geometries[i]->hits += part.bbo_geometries[i]->hits;
    }
    for (std::size_t i = 0; i < part.source_rows.size(); ++i) target.source_rows[i] += part.source_rows[i];
    for (std::int64_t i = 0; i < 3; ++i) target.response_counters[i] += part.response_counters[i];
}

void merge_candidate_audit(CandidateAudit& target, const CandidateAudit& part) {
    target.special_positive += part.special_positive;
    for (std::size_t i = 0; i < part.replacements.size(); ++i) target.replacements[i] |= part.replacements[i];
    for (std::int64_t i = 0; i < 2; ++i) target.sequence[i] += part.sequence[i];
    for (std::int64_t i = 0; i < 3; ++i) target.lanes[i] += part.lanes[i];
    for (std::int64_t i = 0; i < 2; ++i) for (std::int64_t j = 0; j < 13; ++j)
        target.price[i][j] = j == 4 ? std::max(target.price[i][j],part.price[i][j]) : target.price[i][j]+part.price[i][j];
    for (std::int64_t i = 0; i < part.sample_count && target.sample_count < 64; ++i) {
        target.samples[target.sample_count] = part.samples[i];
        target.samples[64+target.sample_count++] = part.samples[64+i];
    }
    for (std::size_t i = 0; i < part.histograms.size(); ++i) {
        auto& to = target.histograms[i]; const auto& from = part.histograms[i];
        to.positive += from.positive; to.zero += from.zero; to.missing_count += from.missing_count;
        for (const auto& item : from.counts) {
            auto found = to.counts.find(item.first);
            if (found == to.counts.end()) {
                if (target.retained()+128 > target.budget) throw std::length_error("native merged histogram exceeds state budget");
                to.counts.emplace(item.first,item.second); ++target.entries;
            } else found->second += item.second;
        }
    }
}

struct PairPartition {
    CandidateCursor cursor;
    std::unique_ptr<NativePairPlan> plan;
    std::unique_ptr<CandidateAudit> audit;
    std::vector<std::uint64_t> hashes;
    std::int64_t counts[15]{}, emitted = 0, start, budget, last_scanned = 0, last_emitted = 0;
    bool streamed = false;
    double component_cpu[5]{}, component_wall[5]{};
    std::vector<CandidateRow> profile_rows;
    std::vector<ScoreComponents> profile_scores;
    std::int64_t profile_batches = 0;
    PairPartition(NativePairPlan& source, std::int64_t begin, std::int64_t end, bool fingerprint,
                  std::int64_t state_budget) : cursor(source.local.cursor.p), start(begin), budget(state_budget) {
        if (begin < 0 || end < begin || end > cursor.p.cancels) throw std::invalid_argument("native partition outside cancel axis");
        cursor.sequence_breaks = source.local.cursor.sequence_breaks;
        std::vector<std::int64_t> groups, bursts;
        for (const auto& group : source.groups) { groups.push_back(group.signature); groups.push_back(group.maximum); }
        for (const auto& burst : source.bursts) bursts.push_back(burst.signature);
        plan = std::make_unique<NativePairPlan>(cursor,source.local.signatures.size(),source.local.signatures.data(),
            source.local.signature_display.data(),source.local.order_display,source.groups.size(),groups.data(),
            bursts.size(),bursts.data(),source.transforms.size(),source.transforms.data(),budget);
        plan->local.exact_score_math = source.local.exact_score_math;
        plan->profile_components = source.profile_components;
        if (plan->profile_components) {
            const auto bytes = 1024*(sizeof(CandidateRow)+plan->local.signatures.size()*sizeof(ScoreComponents));
            if (static_cast<__int128>(retained())+bytes > budget)
                throw std::length_error("native component profile batch exceeds state budget");
            profile_rows.reserve(1024);
            profile_scores.resize(1024*plan->local.signatures.size());
        }
        if (!source.responses.empty()) {
            const ResponsePlanConfig config{static_cast<std::int64_t>(source.response_profiles.size()),
                static_cast<std::int64_t>(source.responses.size()),source.response_profiles.data(),source.responses.data()};
            plan->bind_response(config,budget);
        }
        if (!source.bbos.empty()) {
            std::vector<BboSpec> specs;
            for (const auto& state : source.bbos) specs.push_back(state->p);
            const BboPlanConfig config{static_cast<std::int64_t>(specs.size()),specs.data()};
            plan->bind_bbo(config,budget,source.bbos.front()->geometry.math);
        }
        if (source.local.cursor.audit) {
            const auto& original = *source.local.cursor.audit;
            std::vector<std::int64_t> specs;
            for (const auto& histogram : original.histograms) { specs.push_back(histogram.value); specs.push_back(histogram.lane); }
            audit = std::make_unique<CandidateAudit>(cursor.p,original.fields.size(),original.fields.data(),
                original.histograms.size(),specs.data(),original.units,budget);
            cursor.audit = audit.get();
        }
        if (fingerprint) {
            __int128 rows = 0;
            for (auto c = begin; c < end; ++c) rows += cursor.p.integer[12][c]-cursor.p.integer[11][c];
            if (!audit || rows*8+retained() > budget) throw std::length_error("native partition audit output exceeds state budget");
            hashes.resize(static_cast<std::size_t>(rows));
            audit->hashes = hashes.data();
        }
        if (retained() > budget) throw std::length_error("native partition exceeds state budget");
        if (audit) audit->admit = [this](std::int64_t extra) {
            if (static_cast<__int128>(retained())+extra > budget)
                throw std::length_error("native partition histogram growth exceeds state budget");
        };
        // BBO graph/window admission shares this partition's total budget.
        for (auto& state : plan->bbos) state->graph.admit = [this](std::int64_t extra) {
            if (static_cast<__int128>(retained())+extra > budget)
                throw std::length_error("native partition BBO growth exceeds state budget: retained="
                    +std::to_string(retained())+" extra="+std::to_string(extra)+" budget="+std::to_string(budget));
        };
        cursor.cancel = begin; cursor.stop = end;
    }
    std::int64_t retained() const { return plan->retained()+(audit ? audit->retained() : 0)+hashes.capacity()*8
        +profile_rows.capacity()*sizeof(CandidateRow)+profile_scores.capacity()*sizeof(ScoreComponents); }
    static double thread_cpu() {
#ifdef _WIN32
        return static_cast<double>(std::clock())/CLOCKS_PER_SEC;
#else
        timespec value{};
        if (clock_gettime(CLOCK_THREAD_CPUTIME_ID,&value)) throw std::runtime_error("thread CPU clock unavailable");
        return static_cast<double>(value.tv_sec)+value.tv_nsec*1e-9;
#endif
    }
    template<class Function> void measure(std::int64_t stage, Function function) {
        const auto wall = std::chrono::steady_clock::now();
        const auto cpu = thread_cpu();
        function();
        component_cpu[stage] += thread_cpu()-cpu;
        component_wall[stage] += std::chrono::duration<double>(std::chrono::steady_clock::now()-wall).count();
    }
    void advance_profiled(std::int64_t bound, std::int64_t* current) {
        const auto signatures = plan->local.signatures.size();
        std::int64_t scanned = 0;
        last_emitted = 0;
        while (cursor.cancel < cursor.stop && scanned < bound) {
            profile_rows.clear();
            std::int64_t batch_counts[15]{};
            if (!hashes.empty()) audit->hashes = hashes.data()+emitted+last_emitted;
            measure(0,[&] {
                cursor.advance(std::min<std::int64_t>(1024,bound-scanned),batch_counts,
                    [&](const CandidateRow& row,std::int64_t) { profile_rows.push_back(row); });
            });
            measure(1,[&] {
                for (std::size_t i = 0; i < profile_rows.size(); ++i) {
                    plan->local.consume(profile_rows[i]);
                    if (signatures) std::copy_n(plan->local.components.data(),signatures,profile_scores.data()+i*signatures);
                }
            });
            const auto stage_rows = [&](auto consume) {
                for (std::size_t i = 0; i < profile_rows.size(); ++i) {
                    if (signatures) std::copy_n(profile_scores.data()+i*signatures,signatures,plan->local.components.data());
                    consume(profile_rows[i]);
                }
            };
            measure(2,[&] { stage_rows([&](const CandidateRow& row) { plan->consume_structural(row); }); });
            measure(3,[&] { stage_rows([&](const CandidateRow& row) { plan->consume_responses(row); }); });
            measure(4,[&] { stage_rows([&](const CandidateRow& row) { plan->consume_bbo(row); }); });
            for (std::int64_t i = 0; i < 15; ++i) current[i] += batch_counts[i];
            scanned += batch_counts[14];
            last_emitted += profile_rows.size();
            ++profile_batches;
            if (cursor.pause_after_row && cursor.pause_after_row()) break;
        }
    }
    void advance(std::int64_t bound) {
        std::int64_t current[15]{};
        if (!hashes.empty()) audit->hashes = hashes.data()+emitted;
        std::int64_t emitted_rows;
        if (plan->profile_components) {
            advance_profiled(bound,current);
            emitted_rows = last_emitted;
        } else emitted_rows = advance_pair_plan(*plan, bound, current, budget - retained());
        emitted += emitted_rows;
        last_scanned = current[14]; last_emitted = emitted_rows;
        for (std::int64_t i = 0; i < 15; ++i) counts[i] += current[i];
    }
    void run() { advance(INT64_MAX); }
};

class AssignmentFrontier {
public:
    explicit AssignmentFrontier(const std::vector<double>& distance) : distance_(distance), position_(distance.size(), -1) {
        heap_.reserve(distance.size());
    }

    void clear() {
        for (auto column : heap_) position_[column] = -1;
        heap_.clear();
    }

    void decrease(std::int64_t column) {
        if (!(distance_[column] < std::numeric_limits<double>::infinity())) return;
        auto at = position_[column];
        if (at < 0) {
            at = static_cast<std::int64_t>(heap_.size());
            heap_.push_back(column);
            position_[column] = at;
        }
        while (at > 0) {
            const auto parent = (at - 1) / 2;
            if (!earlier(column, heap_[parent])) break;
            exchange(at, parent);
            at = parent;
        }
    }

    template<class IsSettled>
    std::int64_t pending(const IsSettled& is_settled) {
        while (!heap_.empty() && is_settled(heap_.front())) pop();
        return heap_.empty() ? -1 : heap_.front();
    }

    void pop() {
        exchange(0, heap_.size() - 1);
        position_[heap_.back()] = -1;
        heap_.pop_back();
        std::size_t at = 0;
        for (auto child = 2 * at + 1; child < heap_.size(); child = 2 * at + 1) {
            if (child + 1 < heap_.size() && earlier(heap_[child + 1], heap_[child])) ++child;
            if (!earlier(heap_[child], heap_[at])) break;
            exchange(at, child);
            at = child;
        }
    }

private:
    bool earlier(std::int64_t a, std::int64_t b) const {
        return std::tie(distance_[a], a) < std::tie(distance_[b], b);
    }
    void exchange(std::size_t a, std::size_t b) {
        std::swap(heap_[a], heap_[b]);
        position_[heap_[a]] = a;
        position_[heap_[b]] = b;
    }

    const std::vector<double>& distance_;
    std::vector<std::int64_t> position_, heap_;
};


namespace {

struct CsrAssignmentRows {
    struct Row {
        const std::int64_t* columns;
        const double* costs;
        std::int64_t count;

        std::int64_t size() const { return count; }
        std::int64_t column(std::int64_t at) const { return columns[at]; }
        double cost(std::int64_t at) const { return costs[at]; }
        double cost_for_column(std::int64_t key) const { return costs[std::lower_bound(columns, columns + count, key) - columns]; }
    };

    const std::int64_t* offsets;
    const std::int64_t* columns;
    const double* costs;

    Row row(std::int64_t i) const {
        return {columns + offsets[i], costs + offsets[i], offsets[i + 1] - offsets[i]};
    }
};

struct PackedAssignmentRows {
    struct Row {
        const std::byte* edges;
        std::int64_t count, dummy;
        double penalty;

        std::int64_t size() const { return count + 1; }
        std::int64_t column(std::int64_t at) const {
            if (at == count) return dummy;
            std::int32_t result;
            std::memcpy(&result, edges + 16 * at + 8, sizeof(result));
            return result;
        }
        double cost(std::int64_t at) const {
            if (at == count) return -std::numeric_limits<double>::denorm_min();
            double weight;
            std::memcpy(&weight, edges + 16 * at, sizeof(weight));
            return -(weight - penalty);
        }
        double cost_for_column(std::int64_t key) const {
            if (key == dummy) return cost(count);
            std::int64_t first = 0, end = count;
            while (first < end) {
                const auto middle = first + (end - first) / 2;
                if (column(middle) < key) first = middle + 1;
                else end = middle;
            }
            return cost(first);
        }
    };

    const std::int32_t* left;
    const std::int64_t* offsets;
    const std::byte* edges;
    std::int64_t real_columns;
    double penalty;

    Row row(std::int64_t i) const {
        const auto global = left[i];
        const auto first = offsets[global];
        return {edges + 16 * first, offsets[global + 1] - first, real_columns + i, penalty};
    }
};

template<class Offset, class Column = Offset, bool PrecomputedCost = false>
struct BorrowedWeightRows {
    struct Row {
        const Column* columns;
        const double* weights;
        std::int64_t count, origin, dummy;
        double penalty;
        std::int64_t size() const { return count + 1; }
        std::int64_t column(std::int64_t at) const {
            if constexpr (PrecomputedCost) return columns[at];
            return at == count ? dummy : columns[at] - origin;
        }
        double cost(std::int64_t at) const {
            if constexpr (PrecomputedCost) return weights[at];
            return at == count ? -std::numeric_limits<double>::denorm_min() : -(weights[at] - penalty);
        }
        double cost_for_column(std::int64_t key) const {
            if (key == dummy) return cost(count);
            return cost(std::lower_bound(columns, columns + count, key + origin) - columns);
        }
    };

    const Offset* offsets;
    const Column* columns;
    const double* weights;
    std::int64_t origin, real_columns;
    double penalty;
    Row row(std::int64_t i) const {
        const auto first = offsets[i];
        return {columns + first, weights + first, offsets[i + 1] - first - PrecomputedCost, origin, real_columns + i, penalty};
    }
};

using F40CompleteRows = BorrowedWeightRows<std::int64_t, std::int32_t>;
using F40PricedRows = BorrowedWeightRows<std::int64_t, std::int32_t, true>;

struct F40PricingState {
    std::vector<std::int32_t> owners;
    // The row dual is the assigned cost minus the price of its column.
    std::vector<double> assigned_cost;
};

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
[[gnu::target("avx2")]]
static inline __attribute__((always_inline)) __m256d f40_gather_prices(
        const double* values, __m128i columns) {
    return _mm256_mask_i32gather_pd(_mm256_setzero_pd(), values, columns,
        _mm256_castsi256_pd(_mm256_set1_epi64x(-1)), 8);
}

template<bool Dense>
[[gnu::target("avx2")]]
static inline __attribute__((always_inline)) unsigned f40_relaxation_lanes(
        const F40CompleteRows::Row& row, std::int64_t first, std::int64_t begin, unsigned pending,
        const std::uint64_t* seen, const double* dual, const double* distance,
        std::uint64_t initial_visit, double offset, double bound, double* values) {
    const auto indices = Dense ? _mm_setzero_si128() : _mm_sub_epi32(
        _mm_loadu_si128(reinterpret_cast<const __m128i*>(row.columns + first)), _mm_set1_epi32(row.origin));
    const auto visit = Dense ? _mm256_loadu_si256(reinterpret_cast<const __m256i*>(seen + begin))
        : _mm256_i32gather_epi64(reinterpret_cast<const long long*>(seen), indices, 8);
    const auto known = _mm256_cmpeq_epi64(_mm256_and_si256(visit, _mm256_set1_epi64x(-4)),
        _mm256_set1_epi64x(initial_visit));
    // 连续列的 pending 已由本轮的 settled_columns 位图过滤。
    if constexpr (!Dense) {
        const auto closed = _mm256_and_si256(known, _mm256_slli_epi64(visit, 62));
        pending &= ~static_cast<unsigned>(_mm256_movemask_pd(_mm256_castsi256_pd(closed)));
        if (!pending) return 0;
    }
    const auto prices = Dense ? _mm256_loadu_pd(dual + begin) : f40_gather_prices(dual, indices);
    const auto weights = _mm256_loadu_pd(row.weights + first);
    const auto cost = _mm256_xor_pd(_mm256_sub_pd(weights, _mm256_set1_pd(row.penalty)), _mm256_set1_pd(-0.));
    const auto candidate = _mm256_sub_pd(_mm256_sub_pd(cost, prices), _mm256_set1_pd(offset));
    const auto within = _mm256_cmp_pd(candidate, _mm256_set1_pd(bound), _CMP_NGT_UQ);
    pending &= _mm256_movemask_pd(within);
    if (!pending) return 0;
    const auto stored = Dense ? _mm256_loadu_pd(distance + begin) : f40_gather_prices(distance, indices);
    const auto old = _mm256_blendv_pd(_mm256_set1_pd(std::numeric_limits<double>::infinity()),
        stored, _mm256_castsi256_pd(known));
    pending &= _mm256_movemask_pd(_mm256_cmp_pd(candidate, old, _CMP_LT_OQ));
    if (pending) _mm256_storeu_pd(values, candidate);
    return pending;
}

// 各列在同一批内只出现一次。向量只过滤松弛候选，仍按 CSR 次序修改求解状态。
[[gnu::target("avx2")]]
std::uint64_t f40_relaxations(const F40CompleteRows::Row& row, std::int64_t first, unsigned count,
        std::int64_t begin, std::uint64_t active,
        const std::uint64_t* seen, const double* dual, const double* distance,
        std::uint64_t initial_visit, double offset, double bound, double (&values)[64]) {
    std::uint64_t selected = 0;
    if (begin >= 0) {
        while (active) {
            const auto position = std::countr_zero(active) & ~3U;
            const auto lanes = f40_relaxation_lanes<true>(row, first + position, begin + position,
                (active >> position) & 0xfU, seen, dual, distance, initial_visit,
                offset, bound, values + position);
            selected |= std::uint64_t{lanes} << position;
            active &= ~(std::uint64_t{0xf} << position);
        }
    } else {
        for (unsigned position = 0; position < count; position += 4) {
            const auto lanes = f40_relaxation_lanes<false>(row, first + position, 0, 0xf,
                seen, dual, distance, initial_visit, offset, bound, values + position);
            selected |= std::uint64_t{lanes} << position;
        }
    }
    return selected;
}
#endif

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
[[gnu::target("avx2")]]
double f40_block_max_weight(const double* weights, std::int64_t count);
#endif

class PackedAssignmentBounds {
    static constexpr std::int64_t minimum_block_edges = 16;

public:
    struct Block {
        std::int32_t first, last;
        std::size_t group;
        double minimum_cost;
    };

    static constexpr std::int64_t default_block_budget = (144 * 1024 * 1024) / sizeof(Block);

    template<class Rows>
    PackedAssignmentBounds(const Rows& rows, std::int64_t nr, std::int64_t nc, std::int64_t block_budget)
        : offsets_(nr + 1), initial_candidates_(nr, -1) {
        std::int64_t edges = 0;
        for (std::int64_t i = 0; i < nr; ++i) edges += rows.row(i).count;
        if constexpr (std::is_same_v<Rows, PackedAssignmentRows>) {
            if (edges >= 256'000'000 && block_budget == default_block_budget) {
                // Large stock graphs release well over this index budget when pending edges become CSR.
                group_shift_ = 6;
                block_budget *= 2;
            }
        }
        const auto group_width = std::int64_t{1} << group_shift_;
        equal_.assign(((nc - 1) >> group_shift_) + 1, group_width);
        // If even dense column groups exhaust the budget, partition by edge rank instead.
        const auto chunk = edges > block_budget * group_width ? 1 + (edges - 1) / block_budget : 0;
        if (chunk) leaf_base_ = std::bit_ceil(equal_.size());
        maximum_.resize(chunk ? 2 * leaf_base_ : equal_.size());
        const auto maximum_blocks = static_cast<std::size_t>(std::min(block_budget, edges / minimum_block_edges));
        blocks_.reserve(maximum_blocks);
        equal_.back() = ((nc - 1) & (group_width - 1)) + 1;
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
        [[maybe_unused]] const bool vector_bounds = __builtin_cpu_supports("avx2");
#endif
        for (std::int64_t i = 0; i < nr; ++i) {
            const auto row = rows.row(i);
            if (row.count > INT32_MAX) {
                offsets_[i + 1] = blocks_.size();
                continue;
            }
            if (chunk) {
                for (std::int64_t first = 0; row.count - first >= chunk; first += chunk) {
                    const auto end = first + chunk;
                    const auto left = leaf_base_ + (row.column(first) >> group_shift_);
                    const auto right = leaf_base_ + (row.column(end - 1) >> group_shift_);
                    // Sorted columns put every dual in the subtree common to both endpoints.
                    const auto group = left >> std::bit_width(left ^ right);
                    auto least_cost = row.cost(first);
                    for (auto k = first + 1; k < end; ++k) least_cost = std::min(least_cost, row.cost(k));
                    blocks_.push_back({static_cast<std::int32_t>(first), static_cast<std::int32_t>(end),
                                       group, least_cost});
                }
                offsets_[i + 1] = blocks_.size();
                continue;
            }
            if constexpr (std::is_same_v<Rows, F40CompleteRows>) {
                const auto begin = row.count ? row.column(0) : 0;
                // Sorted unique columns with this span have no gaps. The column
                // group determines the block end without examining each index.
                if (row.count && row.column(row.count - 1) - begin == row.count - 1) {
                    for (std::int64_t first = 0, last = 0; first < row.count && blocks_.size() < maximum_blocks; first = last) {
                        const auto column = begin + first;
                        last = std::min(row.count, first + group_width - (column & (group_width - 1)));
                        if (last - first < minimum_block_edges) continue;
                        const auto* weights = row.weights + first;
                        const auto maximum =
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
                            vector_bounds ? f40_block_max_weight(weights, last - first) :
#endif
                            *std::max_element(weights, row.weights + last);
                        blocks_.push_back({static_cast<std::int32_t>(first), static_cast<std::int32_t>(last),
                            static_cast<std::size_t>(column >> group_shift_), -(maximum - row.penalty)});
                    }
                    offsets_[i + 1] = blocks_.size();
                    continue;
                }
            }
            for (std::int64_t first = 0, last = 0; first < row.count && blocks_.size() < maximum_blocks; first = last) {
                const auto group = row.column(first) >> group_shift_;
                last = first + 1;
                double least_cost = row.cost(first);
                for (; last < row.count && (row.column(last) >> group_shift_) == group; ++last) {
                    least_cost = std::min(least_cost, row.cost(last));
                }
                if (last - first >= minimum_block_edges) {
                    blocks_.push_back({static_cast<std::int32_t>(first), static_cast<std::int32_t>(last),
                        static_cast<std::size_t>(group), least_cost});
                }
            }
            offsets_[i + 1] = blocks_.size();
        }
        for (std::int64_t i = 0; i < nr; ++i) {
            const auto range = row(i);
            if (range.empty()) continue;
            const auto best = std::min_element(range.begin(), range.end(),
                [](const Block& a, const Block& b) { return a.minimum_cost < b.minimum_cost; });
            const auto input = rows.row(i);
            for (auto t = best->first; t < best->last; ++t) {
                if (input.cost(t) == best->minimum_cost) {
                    initial_candidates_[i] = t;
                    break;
                }
            }
        }
    }

    std::int32_t initial_candidate(std::int64_t i) const { return initial_candidates_[i]; }

    std::span<const Block> row(std::int64_t i) const {
        return std::span(blocks_).subspan(offsets_[i], offsets_[i + 1] - offsets_[i]);
    }

    double lower_bound(const Block& block, double offset) const {
        return block.minimum_cost - maximum_[block.group] - offset;
    }

    void refresh_duals(std::span<const double> dual) {
        const auto width = std::size_t{1} << group_shift_;
        for (std::size_t group = 0; group < equal_.size(); ++group) {
            const auto begin = group * width;
            const auto values = dual.subspan(begin, std::min(width, dual.size() - begin));
            const auto maximum = *std::max_element(values.begin(), values.end());
            maximum_[leaf_base_ + group] = maximum;
            equal_[group] = static_cast<std::int16_t>(std::count(values.begin(), values.end(), maximum));
        }
        for (auto node = leaf_base_; node > 1;) {
            --node;
            maximum_[node] = std::max(maximum_[2 * node], maximum_[2 * node + 1]);
        }
    }

    void update(std::span<double> dual, std::int64_t j, double value) {
        const auto group = j >> group_shift_;
        auto node = leaf_base_ + group;
        auto& maximum = maximum_[node];
        auto& equal = equal_[group];
        const auto old_maximum = maximum;
        const auto previous = std::exchange(dual[j], value);
        if (value > maximum) {
            maximum = value;
            equal = 1;
        } else if (value == maximum && previous != maximum) {
            ++equal;
        } else if (value < maximum && previous == maximum && --equal == 0) {
            const auto begin = group << group_shift_;
            const auto end = std::min((group + 1) << group_shift_, static_cast<std::int64_t>(dual.size()));
            const auto entries = dual.subspan(begin, end - begin);
            maximum = *std::max_element(entries.begin(), entries.end());
            equal = std::count(entries.begin(), entries.end(), maximum);
        }
        if (leaf_base_ && maximum != old_maximum) {
            while (node > 1) {
                node /= 2;
                const auto next = std::max(maximum_[2 * node], maximum_[2 * node + 1]);
                if (next == maximum_[node]) break;
                maximum_[node] = next;
            }
        }
    }

private:
    int group_shift_ = 7;
    std::size_t leaf_base_ = 0;
    std::vector<std::int64_t> offsets_;
    std::vector<std::int32_t> initial_candidates_;
    std::vector<Block> blocks_;
    std::vector<double> maximum_;
    std::vector<std::int16_t> equal_;
};

template<bool Trace = false, bool Bound = false, bool Blocks = false, bool Reverse = false, bool Warm = false, class Rows>
void solve_sparse_assignment(const Rows& rows, std::int64_t nr, std::int64_t nc, std::int64_t* x,
                             std::int64_t block_budget = PackedAssignmentBounds::default_block_budget,
                             double* dual = nullptr, F40PricingState* pricing_state = nullptr,
                             std::span<const std::int32_t> unmatched = {}) {
    static_assert(!Bound || !std::is_same_v<Rows, CsrAssignmentRows>);
    static_assert(!Blocks || Bound);
    [[maybe_unused]] constexpr std::uint64_t alternate_predecessor = 1, column_settled = 2;
    std::int64_t initial_edges = 0, relaxed_rows = 0, relaxed_edges = 0, settled_edges = 0;
    std::int64_t improvements = 0, new_columns = 0, scanned_frontier = 0, indexed_searches = 0, above_bound = 0;
    std::int64_t skipped_block_edges = 0;
    std::chrono::steady_clock::time_point started;
    if constexpr (Trace) started = std::chrono::steady_clock::now();
    std::vector<double> v(nc, 0), distance(nc);
    constexpr bool optimize_borrowed = !Trace && Blocks && !Reverse && std::is_same_v<Rows, F40CompleteRows>;
    constexpr bool priced_proposal = !Trace && Blocks && !Reverse && std::is_same_v<Rows, F40PricedRows>;
    constexpr bool cache_assigned_cost = optimize_borrowed || priced_proposal;
    std::vector<double> assigned_cost(!Warm && cache_assigned_cost ? nr : 0);
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    const bool vector_relax = [&] {
        if constexpr (optimize_borrowed) {
            return rows.origin >= INT32_MIN && rows.origin <= INT32_MAX
                && nc - nr <= INT32_MAX && __builtin_cpu_supports("avx2");
        }
        return false;
    }();
    std::vector<std::uint64_t> settled_columns(vector_relax ? 1 + (nc - 1) / 64 : 0);
#endif
    std::unique_ptr<PackedAssignmentBounds> block_bounds;
    if constexpr (Blocks) block_bounds = std::make_unique<PackedAssignmentBounds>(rows, nr, nc, block_budget);
    // 定价入口最多允许 200 万列和 1200 万条实边。行数也受边预算约束，增广访问标记与局部索引可用 32 位。
    using VisitStamp = std::conditional_t<priced_proposal, std::int8_t, std::uint64_t>;
    using LocalIndex = std::conditional_t<priced_proposal, std::int32_t, std::int64_t>;
    std::vector<VisitStamp> seen(nc);
    std::vector<LocalIndex> y(Warm ? 0 : nc, -1), todo(nc), lab(nc), extra_reached(nc);
    std::unique_ptr<AssignmentFrontier> frontier;
    std::unique_ptr<LocalIndex[]> pending_position;
    static_assert(!Warm || priced_proposal);
    if constexpr (Warm) {
        std::copy_n(dual, nc, v.begin());
        y = std::move(pricing_state->owners);
        assigned_cost = std::move(pricing_state->assigned_cost);
        block_bounds->refresh_duals(v);
    } else {
        std::fill(x, x + nr, -1);
    }
    const auto assign = [&](std::int64_t j, std::int64_t i0) {
        while (true) {
            const auto i = (priced_proposal || (seen[j] & alternate_predecessor)) ? lab[j] : i0;
            y[j] = i;
            const auto k = j;
            j = x[i];
            x[i] = k;
            // 一行在改派前可能被反复探查。只在改派时读取匹配边的代价。
            if constexpr (cache_assigned_cost) assigned_cost[i] = rows.row(i).cost_for_column(k);
            if (i == i0) return;
        }
    };
    const auto steps = Warm ? std::ssize(unmatched) : nr;
    for (std::int64_t step = 0; step < steps; ++step) {
        const auto i0 = Warm ? unmatched[step] : (Reverse ? nr - 1 - step : step);
        if (frontier) frontier->clear();
        const auto epoch = static_cast<std::uint64_t>(step) + 1;
        const auto initial_visit = [&] {
            if constexpr (priced_proposal) {
                // 正、负标记分别表示活跃、已确定。复用标记前清空上一轮编号。
                constexpr auto period = std::numeric_limits<VisitStamp>::max();
                const auto stamp = static_cast<VisitStamp>(step % period + 1);
                if (stamp == 1) std::fill(seen.begin(), seen.end(), 0);
                return stamp;
            } else {
                return epoch << 2;
            }
        }();
        const auto settled_visit = [&] {
            if constexpr (priced_proposal) return static_cast<VisitStamp>(-initial_visit);
            else return initial_visit | column_settled;
        }();
        // The heap can retain an entry settled after its last decrease.
        const auto is_settled = [&](std::int64_t j) { return priced_proposal ? seen[j] == settled_visit : (seen[j] & ~alternate_predecessor) == settled_visit; };
        std::int64_t extra_count = 0, trimmed_reached = 0;
        bool compact_frontier = false;
        const auto settle = [&](std::int64_t j) {
            if constexpr (priced_proposal) {
                if (compact_frontier) {
                    const auto position = pending_position[j];
                    const auto last_column = extra_reached[--extra_count];
                    extra_reached[position] = last_column;
                    pending_position[last_column] = position;
                }
            }
            if constexpr (priced_proposal) seen[j] = settled_visit;
            else seen[j] |= column_settled;
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
            if (vector_relax) settled_columns[j / 64] |= std::uint64_t{1} << (j % 64);
#endif
        };
        std::int64_t head = -1;
        bool indexed = false;
        int wide_scans = 0;
        double minimum = std::numeric_limits<double>::infinity();
        double free_distance = std::numeric_limits<double>::infinity();
        const auto update_dual = [&](std::int64_t last) {
            for (auto k = last; k < nc; ++k) {
                const auto column = todo[k];
                const auto change = distance[column] - minimum;
                if constexpr (Blocks) block_bounds->update(v, column, v[column] + change);
                else v[column] += change;
            }
        };
        const auto initial = rows.row(i0);
        const auto initial_count = initial.size();
        if constexpr (Bound) {
            const auto dummy = initial.column(initial_count - 1);
            free_distance = initial.cost(initial_count - 1) - v[dummy];
            if constexpr (Blocks) {
                const auto candidate = block_bounds->initial_candidate(i0);
                if (candidate >= 0) {
                    const auto column = initial.column(candidate);
                    // Seed the bound with a feasible free endpoint. The ordered
                    // scan still determines the selected column, including ties.
                    if (y[column] == -1) {
                        free_distance = std::min(free_distance, initial.cost(candidate) - v[column]);
                    }
                }
            }
        }
        if constexpr (Trace) initial_edges += initial_count;
        const auto reached_column = [&](std::int64_t rank) -> std::int64_t {
            if constexpr (Bound) return extra_reached[rank];
            return rank < initial_count ? initial.column(rank) : extra_reached[rank - initial_count];
        };
        const auto scan_initial = [&](std::int64_t first, std::int64_t end) {
            for (auto t = first; t < end; ++t) {
                const auto j = initial.column(t);
                const auto value = initial.cost(t) - v[j];
                if constexpr (Bound) {
                    if (value > free_distance) {
                        if constexpr (Trace) ++above_bound;
                        continue;
                    }
                    if (value < free_distance && y[j] == -1) free_distance = value;
                    extra_reached[extra_count++] = j;
                }
                // An initial column already has a known predecessor and position in the CSR row.
                distance[j] = value; seen[j] = initial_visit;
                // 子图的状态标记不再携带前驱位，由 lab 同样记录初始前驱。
                if constexpr (priced_proposal) lab[j] = i0;
                if (value <= minimum) {
                    if (value < minimum) { head = -1; minimum = value; }
                    todo[++head] = j;
                }
            }
        };
        std::int64_t initial_position = 0;
        if constexpr (Blocks) {
            for (const auto& block : block_bounds->row(i0)) {
                if (initial_position < block.first) scan_initial(initial_position, block.first);
                // Equal-distance columns still take part in the original ordered tie break.
                if (block_bounds->lower_bound(block, 0.) > free_distance) {
                    if constexpr (Trace) skipped_block_edges += block.last - block.first;
                } else {
                    scan_initial(block.first, block.last);
                }
                initial_position = block.last;
            }
        }
        scan_initial(initial_position, initial_count);
        bool finished = false;
        for (std::int64_t position = 0; position <= head; ++position) {
            const auto j = todo[position];
            if (y[j] == -1) { assign(j, i0); finished = true; break; }
        }
        if (finished) continue;
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
        if (vector_relax) std::fill(settled_columns.begin(), settled_columns.end(), 0);
#endif
        for (std::int64_t position = 0; position <= head; ++position) settle(todo[position]);
        auto tail = nc-1, last = nc;
        while (true) {
            if (head < 0) throw std::invalid_argument("no full matching exists");
            const auto j0 = todo[head--], i = y[j0];
            todo[tail--] = j0;
            const auto reached_row = rows.row(i);
            const auto matched_cost = [&] {
                if constexpr (cache_assigned_cost) return assigned_cost[i];
                else return reached_row.cost_for_column(j0);
            }();
            const auto offset = matched_cost - v[j0] - minimum;
            if constexpr (Bound) {
                const auto last_edge = reached_row.size() - 1;
                const auto dummy = reached_row.column(last_edge);
                if (y[dummy] == -1) {
                    free_distance = std::min(free_distance, reached_row.cost(last_edge) - v[dummy] - offset);
                }
            }
            // A free endpoint remains available until augmentation. Keep the current layer as
            // well, since floating-point relaxation can produce a value below its minimum.
            double bound = std::max(free_distance, minimum);
            if constexpr (Trace) ++relaxed_rows;
            const auto improve = [&](std::int64_t j, VisitStamp visit, double value) {
                const auto known = priced_proposal ? visit == initial_visit : (visit >> 2) == epoch;
                if constexpr (Trace) { ++improvements; new_columns += !known; }
                if constexpr (Bound) {
                    if (value < free_distance && y[j] == -1) {
                        free_distance = value;
                        bound = std::max(free_distance, minimum);
                    }
                }
                if (!known) {
                    if constexpr (priced_proposal) {
                        if (compact_frontier) pending_position[j] = extra_count;
                    }
                    extra_reached[extra_count++] = j;
                }
                distance[j] = value; seen[j] = priced_proposal ? initial_visit : initial_visit | alternate_predecessor; lab[j] = i;
                if (indexed) frontier->decrease(j);
                if (value != minimum) return false;
                if (y[j] == -1) {
                    update_dual(last);
                    assign(j, i0);
                    return true;
                }
                todo[++head] = j;
                settle(j);
                return false;
            };
            const auto relax = [&](std::int64_t first, std::int64_t end) {
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
                if constexpr (optimize_borrowed) {
                    if (vector_relax) {
                        const auto real_end = std::min(end, reached_row.count);
                        for (; real_end - first >= 4;) {
                            const auto count = static_cast<unsigned>(std::min<std::int64_t>(64, real_end - first)) & ~3U;
                            const auto start_column = reached_row.column(first);
                            const auto end_column = reached_row.column(first + count - 1);
                            const auto start_word = start_column / 64, end_word = end_column / 64;
                            const auto start_bit = start_column % 64;
                            const bool contiguous = end_column == start_column + count - 1;
                            auto active = ~settled_columns[start_word] >> start_bit;
                            if (contiguous) {
                                if (end_word != start_word) active |= ~settled_columns[end_word] << (64 - start_bit);
                                active &= ~std::uint64_t{0} >> (64 - count);
                            } else if (end_word == start_word) {
                                active &= ~std::uint64_t{0} >> (63 - (end_column - start_column));
                            } else if (end_word == start_word + 1) {
                                const auto end_mask = ~std::uint64_t{0} >> (63 - end_column % 64);
                                active |= ~settled_columns[end_word] & end_mask;
                            } else active = 1;
                            if (!active) { first += count; continue; }
                            double values[64];
                            auto pending = f40_relaxations(reached_row, first, count, contiguous ? start_column : -1,
                                active, seen.data(), v.data(),
                                distance.data(), initial_visit, offset, bound, values);
                            while (pending) {
                                const auto lane = std::countr_zero(pending);
                                pending &= pending - 1;
                                const auto j = reached_row.column(first + lane);
                                const auto value = values[lane];
                                if (!(value > bound) && improve(j, seen[j], value)) return true;
                            }
                            first += count;
                        }
                    }
                }
#endif
                for (auto t = first; t < end; ++t) {
                    if constexpr (Trace) ++relaxed_edges;
                    const auto j = reached_row.column(t);
                    const auto visit = seen[j];
                    if (priced_proposal ? visit == settled_visit : (visit & ~alternate_predecessor) == settled_visit) {
                        if constexpr (Trace) ++settled_edges;
                        continue;
                    }
                    const auto value = reached_row.cost(t) - v[j] - offset;
                    if constexpr (Bound) {
                        if (value > bound) {
                            if constexpr (Trace) ++above_bound;
                            continue;
                        }
                    }
                    const auto known = priced_proposal ? visit == initial_visit : (visit >> 2) == epoch;
                    const auto old = known ? distance[j] : std::numeric_limits<double>::infinity();
                    if (value < old && improve(j, visit, value)) return true;
                }
                return false;
            };
            std::int64_t first = 0;
            if constexpr (Blocks) {
                for (const auto& block : block_bounds->row(i)) {
                    if (first < block.first && relax(first, block.first)) { finished = true; break; }
                    if (block_bounds->lower_bound(block, offset) > bound) {
                        if constexpr (Trace) skipped_block_edges += block.last - block.first;
                    } else if (relax(block.first, block.last)) {
                        finished = true;
                        break;
                    }
                    first = block.last;
                }
            }
            if (!finished) finished = relax(first, reached_row.size());
            if (finished) break;
            if (head == -1) {
                minimum = std::numeric_limits<double>::infinity(); last = tail + 1;
                if constexpr (Bound) {
                    // The epoch stamp still identifies settled columns. Drop them from the
                    // linear frontier once enough have accumulated to amortize the pass.
                    // With an empty current layer, every settled column is on the tail.
                    const auto stale_reached = nc - 1 - tail - trimmed_reached;
                    if (!indexed && !compact_frontier && stale_reached >= 32 && stale_reached * 4 >= extra_count) {
                        const auto end = std::remove_if(extra_reached.begin(), extra_reached.begin() + extra_count,
                            is_settled);
                        extra_count = end - extra_reached.begin();
                        trimmed_reached += stale_reached;
                        if constexpr (priced_proposal) {
                            // Long searches can now remove a settled column in constant time.
                            // The order of equal-distance columns is restored before settling.
                            if (!pending_position) pending_position = std::make_unique_for_overwrite<LocalIndex[]>(nc);
                            for (std::int64_t r = 0; r < extra_count; ++r)
                                pending_position[extra_reached[r]] = r;
                            compact_frontier = true;
                        }
                    }
                }
                const auto reached_count = Bound ? extra_count : initial_count + extra_count;
                if (!indexed && reached_count >= 4096 && ++wide_scans == 3) {
                    if constexpr (Trace) ++indexed_searches;
                    if (!frontier) frontier = std::make_unique<AssignmentFrontier>(distance);
                    for (std::int64_t r = 0; r < reached_count; ++r) {
                        const auto j = reached_column(r);
                        if (!is_settled(j)) frontier->decrease(j);
                    }
                    indexed = true;
                }
                if (indexed) {
                    auto j = frontier->pending(is_settled);
                    if (j >= 0) {
                        minimum = distance[j];
                        do {
                            todo[++head] = j;
                            frontier->pop();
                            j = frontier->pending(is_settled);
                        } while (j >= 0 && distance[j] == minimum);
                    }
                } else {
                    if constexpr (Trace) scanned_frontier += reached_count;
                    auto first_minimum_column = nc;
                    for (std::int64_t r = 0; r < reached_count; ++r) {
                        const auto j = reached_column(r);
                        const auto value = distance[j];
                        if constexpr (priced_proposal) {
                            if (!compact_frontier && is_settled(j)) continue;
                        } else {
                            if (value == std::numeric_limits<double>::infinity() || !(value <= minimum) || is_settled(j))
                                continue;
                        }
                        if (value < minimum) {
                            head = -1; minimum = value; first_minimum_column = j;
                        } else {
                            if constexpr (priced_proposal) {
                                if (value != minimum || head < 0) continue;
                            }
                            if (j < first_minimum_column) {
                                // 相等的有符号零沿用原升序扫描的最低列。
                                minimum = value; first_minimum_column = j;
                            }
                        }
                        todo[++head] = j;
                    }
                    if (head > 0) std::sort(todo.begin(), todo.begin()+head+1);
                }
                for (std::int64_t position = 0; position <= head; ++position) {
                    const auto j = todo[position];
                    if (y[j] == -1) {
                        update_dual(last);
                        assign(j, i0); finished = true; break;
                    }
                    settle(j);
                }
                if (finished) break;
            }
        }
    }
    if (dual) std::copy(v.begin(), v.end(), dual);
    if constexpr (priced_proposal) {
        pricing_state->owners = std::move(y);
        pricing_state->assigned_cost = std::move(assigned_cost);
    }
    if constexpr (Trace) {
        const auto elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        std::fprintf(stderr, "SZSE344_PACKED_ASSIGNMENT rows=%" PRId64 " cols=%" PRId64 " seconds=%.6f"
            " initial_edges=%" PRId64 " relaxed_rows=%" PRId64 " relaxed_edges=%" PRId64
            " settled_edges=%" PRId64 " improvements=%" PRId64 " new_columns=%" PRId64
            " scanned_frontier=%" PRId64 " indexed_searches=%" PRId64 " above_bound=%" PRId64
            " skipped_block_edges=%" PRId64 "\n",
            nr, nc, elapsed, initial_edges, relaxed_rows, relaxed_edges, settled_edges,
            improvements, new_columns, scanned_frontier, indexed_searches, above_bound, skipped_block_edges);
    }
}

constexpr std::int64_t bound_edge_threshold = 2'000'000, block_edge_threshold = 32'000'000;

class F40PricingRows {
    using Index = std::int64_t;
    struct Block { Index begin, end, edges; };

public:
    template<class Offset>
    F40PricingRows(const Offset* offsets, Index rows, int workers) : rows_(rows), workers_(workers) {
        if (workers_ <= 1) return;
        const auto target = std::max<Index>(8'192, offsets[rows] / (workers_ * 8));
        for (Index begin = 0; begin < rows;) {
            auto end = begin + 1;
            while (end < rows && end - begin < 64 && offsets[end] - offsets[begin] < target) ++end;
            blocks_.push_back({begin, end, offsets[end] - offsets[begin]});
            begin = end;
        }
        std::stable_sort(blocks_.begin(), blocks_.end(), [](const Block& a, const Block& b) {
            return a.edges > b.edges;
        });
    }

    template<class Work>
    void run(const Work& work) const {
        if (workers_ <= 1 || blocks_.size() <= 1) {
            for (Index row = 0; row < rows_; ++row) work(row);
            return;
        }
        opening_cpp::OpeningBlockQueue queue;
        const auto process = [&] {
            for (auto i = queue.claim(); i < blocks_.size(); i = queue.claim()) {
                const auto& block = blocks_[i];
                for (auto row = block.begin; row < block.end; ++row) work(row);
            }
        };
        std::vector<std::future<void>> jobs;
        const auto count = std::min(static_cast<std::size_t>(workers_), blocks_.size());
        jobs.reserve(count - 1);
        for (std::size_t worker = 1; worker < count; ++worker)
            jobs.push_back(std::async(std::launch::async, process));
        process();
        for (auto& job : jobs) job.get();
    }

private:
    Index rows_;
    int workers_;
    std::vector<Block> blocks_;
};

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
[[gnu::target("avx2")]]
double f40_block_max_weight(const double* weights, std::int64_t count) {
    auto maximum = _mm256_loadu_pd(weights);
    std::int64_t first = 4;
    for (; count - first >= 4; first += 4)
        maximum = _mm256_max_pd(maximum, _mm256_loadu_pd(weights + first));
    const auto halves = _mm_max_pd(_mm256_castpd256_pd128(maximum), _mm256_extractf128_pd(maximum, 1));
    auto result = _mm_cvtsd_f64(_mm_max_sd(halves, _mm_unpackhi_pd(halves, halves)));
    for (; first < count; ++first) result = std::max(result, weights[first]);
    return result;
}
#endif

// Fixed edge-rank blocks give disjoint construction ranges even when a row
// has gaps in its column ranks. The sparse table bounds exactly the column
// groups touched by a block, without including a larger tree ancestor.
class F40PricingBounds {
    using Index = std::int64_t;
    struct Block {
        double cost;
        std::uint32_t left, right;
    };
    static constexpr Index group_width = 128;
    static constexpr Index max_blocks = (144LL << 20) / sizeof(Block);

public:
    F40PricingBounds(const F40CompleteRows& graph, Index rows, Index columns, const F40PricingRows& work)
        : width_(std::max<Index>(256, 1 + (graph.offsets[rows] - 1) / max_blocks)),
          groups_(1 + (columns - 1) / group_width), offsets_(rows + 1), initial_blocks_(rows, -1),
          maxima_(groups_ * std::bit_width(static_cast<std::uint64_t>(groups_))) {
        for (Index i = 0; i < rows; ++i)
            offsets_[i + 1] = offsets_[i] + graph.row(i).count / width_;
        blocks_ = std::make_unique_for_overwrite<Block[]>(offsets_.back());
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
        const bool vector_bounds = __builtin_cpu_supports("avx2");
#endif
        work.run([&](Index i) {
            const auto row = graph.row(i);
            Index first = 0;
            double best = std::numeric_limits<double>::infinity();
            for (auto k = offsets_[i]; k < offsets_[i + 1]; ++k, first += width_) {
                const auto weights = row.weights + first;
                const auto maximum =
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
                    vector_bounds ? f40_block_max_weight(weights, width_) :
#endif
                    *std::max_element(weights, weights + width_);
                const auto left = row.column(first) / group_width;
                const auto right = row.column(first + width_ - 1) / group_width;
                const auto level = std::bit_width(static_cast<std::uint64_t>(right - left + 1)) - 1;
                const auto table = groups_ * level;
                blocks_[k] = {-(maximum - row.penalty), static_cast<std::uint32_t>(table + left),
                    static_cast<std::uint32_t>(table + right + 1 - (Index{1} << level))};
                if (blocks_[k].cost < best) {
                    best = blocks_[k].cost;
                    initial_blocks_[i] = first;
                }
            }
        });
    }

    Index initial_block(Index row) const { return initial_blocks_[row]; }
    Index block_width() const { return width_; }

    void refresh_duals(std::span<const double> dual) {
        for (Index i = 0; i < groups_; ++i) {
            const auto group = dual.subspan(i * group_width, std::min<std::size_t>(group_width,
                dual.size() - i * group_width));
            maxima_[i] = *std::max_element(group.begin(), group.end());
        }
        for (Index width = 2, level = groups_; width <= groups_; width *= 2, level += groups_) {
            const auto previous = level - groups_;
            for (Index i = 0; i <= groups_ - width; ++i)
                maxima_[level + i] = std::max(maxima_[previous + i], maxima_[previous + i + width / 2]);
        }
    }

    template<class Visit>
    Index visit_row(Index i, const Visit& visit) const {
        Index first = 0;
        for (auto k = offsets_[i]; k < offsets_[i + 1]; ++k, first += width_) {
            const auto& block = blocks_[k];
            if (!visit(first, first + width_, block.cost, std::max(maxima_[block.left], maxima_[block.right])))
                return -1;
        }
        return first;
    }

private:
    const Index width_, groups_;
    std::vector<Index> offsets_, initial_blocks_;
    std::vector<double> maxima_;
    std::unique_ptr<Block[]> blocks_;
};

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
[[gnu::target("avx2")]]
bool f40_positive_ordered_row(const std::int32_t* columns, const double* weights, std::int64_t count,
        std::int64_t origin, std::int64_t end, double penalty) {
    if (columns[0] < origin || columns[count - 1] >= end || !(weights[0] > penalty && weights[0] <= 1.))
        return false;
    const auto floor = _mm256_set1_pd(penalty), ceiling = _mm256_set1_pd(1.);
    std::int64_t i = 1;
    for (; count - i >= 4; i += 4) {
        const auto current = _mm_loadu_si128(reinterpret_cast<const __m128i*>(columns + i));
        const auto previous = _mm_loadu_si128(reinterpret_cast<const __m128i*>(columns + i - 1));
        const auto values = _mm256_loadu_pd(weights + i);
        if (_mm_movemask_epi8(_mm_cmpgt_epi32(current, previous)) != 0xffff
                || _mm256_movemask_pd(_mm256_and_pd(_mm256_cmp_pd(values, floor, _CMP_GT_OQ),
                    _mm256_cmp_pd(values, ceiling, _CMP_LE_OQ))) != 0xf)
            return false;
    }
    for (; i < count; ++i) {
        if (columns[i] <= columns[i - 1] || !(weights[i] > penalty && weights[i] <= 1.)) return false;
    }
    return true;
}

[[gnu::target("avx2")]]
std::uint32_t f40_certificate_lanes(const F40CompleteRows::Row& row, std::int64_t first,
        const std::int64_t* dual, double scale, std::int64_t base, std::int64_t bound,
        std::int64_t (&ranks)[4]) {
    const auto weights = _mm256_loadu_pd(row.weights + first);
    const auto cost = _mm256_xor_pd(_mm256_sub_pd(weights, _mm256_set1_pd(row.penalty)), _mm256_set1_pd(-0.));
    const auto scaled = _mm256_mul_pd(cost, _mm256_set1_pd(scale));
    // 可签证成本在 (-2^60, 0)。按 2^31 拆分后，两次截断都在 int32 范围内。
    // 低位的浮点减法精确，合并时保留原 int64 截断，不把对偶转换回浮点。
    constexpr double radix = 0x1p31;
    const auto high = _mm256_cvttpd_epi32(_mm256_mul_pd(scaled, _mm256_set1_pd(1. / radix)));
    const auto low = _mm256_cvttpd_epi32(_mm256_sub_pd(scaled,
        _mm256_mul_pd(_mm256_cvtepi32_pd(high), _mm256_set1_pd(radix))));
    const auto integer_cost = _mm256_add_epi64(_mm256_slli_epi64(_mm256_cvtepi32_epi64(high), 31),
        _mm256_cvtepi32_epi64(low));
    const auto indices = _mm_sub_epi32(_mm_loadu_si128(reinterpret_cast<const __m128i*>(row.columns + first)),
        _mm_set1_epi32(static_cast<std::int32_t>(row.origin)));
    const auto prices = _mm256_i32gather_epi64(reinterpret_cast<const long long*>(dual), indices, 8);
    const auto reduced = _mm256_sub_epi64(_mm256_sub_epi64(integer_cost, prices), _mm256_set1_epi64x(base));
    const auto mask = static_cast<std::uint32_t>(~_mm256_movemask_pd(_mm256_castsi256_pd(
        _mm256_cmpgt_epi64(reduced, _mm256_set1_epi64x(bound))))) & 0xf;
    if (mask) _mm256_storeu_si256(reinterpret_cast<__m256i*>(ranks), reduced);
    return mask;
}
#endif

enum class F40Certificate { inconclusive, unique, nonunique };

template<class Offset, class Column, class RunRows>
F40Certificate certify_f40_assignment(const BorrowedWeightRows<Offset, Column>& graph, std::int64_t n,
        std::int64_t real_columns, const std::int64_t* x, std::span<const double> v, int exponent,
        const RunRows& run_rows, const F40PricingBounds* bounds) {
    using Index = std::int64_t;
    struct Arc { Index to, cost; };
    const auto source = n, sink = n + 1, vertices = n + 2;
    const auto nc = real_columns + n;
    // Positive F40 weights at or above the penalty have an exact integer scale.
    // Private dummy costs round to zero at this scale. Uniqueness on that graph
    // also rules out a tie from the strictly smaller dummy adjustment.
    const auto scale = std::ldexp(1., 53 - exponent);
    const auto rounding = 64 * std::numeric_limits<double>::epsilon() * scale;
    const auto edge_error = static_cast<Index>(std::ceil(rounding));
    const auto omitted_cost = static_cast<Index>(std::ceil(2 * rounding * (n + 4)));
    std::vector<Index> owner(nc, -1), dual(nc);
    for (Index j = 0; j < nc; ++j) {
        if (!std::isfinite(v[j]) || std::abs(v[j]) >= 2.) return F40Certificate::inconclusive;
        dual[j] = std::llround(v[j] * scale);
    }
    for (Index i = 0; i < n; ++i) {
        const auto j = x[i];
        if (j < 0 || j >= nc || (j >= real_columns && j != real_columns + i) || owner[j] >= 0)
            return F40Certificate::inconclusive;
        owner[j] = i;
    }
    for (Index j = 0; j < nc; ++j) {
        if (owner[j] < 0 && dual[j] != 0) return F40Certificate::inconclusive;
    }
    std::vector<std::vector<Arc>> arcs(vertices);
    std::atomic<Index> retained{0};
    std::atomic_bool failed{false};
    const auto record = [&](Index from, Index to, Index cost) {
        if (cost > omitted_cost) return true;
        if (cost < -edge_error || retained.fetch_add(1, std::memory_order_relaxed) >= 2'000'000) return false;
        arcs[from].push_back({to, cost});
        return true;
    };
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    const bool vector_prices = __builtin_cpu_supports("avx2");
#endif
    const auto collect_row = [&](Index i) {
        const auto j = x[i];
        const auto row = graph.row(i);
        auto assigned_position = row.count;
        if (j < real_columns) {
            const auto key = j + row.origin;
            const auto* end = row.columns + row.count;
            const auto* member = std::lower_bound(row.columns, end, key);
            if (member == end || *member != key) return false;
            assigned_position = member - row.columns;
        }
        const auto assigned = static_cast<Index>(row.cost(assigned_position) * scale);
        const auto base = assigned - dual[j];
        const auto arc = [&](Index other, Index cost) {
            return other == j || record(i, owner[other] < 0 ? sink : owner[other], cost);
        };
        const auto scan = [&](Index t, Index end) {
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
            if constexpr (std::is_same_v<BorrowedWeightRows<Offset, Column>, F40CompleteRows>) {
                if (vector_prices) {
                    const auto real_end = std::min(end, row.count);
                    for (; real_end - t >= 4; t += 4) {
                        Index ranks[4];
                        auto mask = f40_certificate_lanes(row, t, dual.data(), scale, base, omitted_cost, ranks);
                        while (mask) {
                            const auto lane = std::countr_zero(mask);
                            if (!arc(row.column(t + lane), ranks[lane])) return false;
                            mask &= mask - 1;
                        }
                    }
                }
            }
#endif
            for (; t < end; ++t) {
                const auto other = row.column(t);
                if (other == j) continue;
                const auto alternative = static_cast<Index>(row.cost(t) * scale);
                if (!arc(other, alternative - dual[other] - base)) return false;
            }
            return true;
        };
        Index first = 0;
        if (bounds) {
            first = bounds->visit_row(i, [&](Index begin, Index end, double cost, double price) {
                // Both integer conversions are monotone. Apply them before
                // checking the bound so it also covers rounded duals.
                const auto lower = static_cast<Index>(cost * scale) - std::llround(price * scale) - base;
                return lower > omitted_cost || scan(begin, end);
            });
            if (first < 0) return false;
        }
        return scan(first, row.size());
    };
    // Each worker writes one row's arcs. Preserve the original order within
    // rows and on the common source so correction and tie detection agree.
    for (Index i = 0; i < n; ++i) {
        if (!record(source, i, -dual[x[i]])) return F40Certificate::inconclusive;
    }
    if (!record(sink, source, 0)) return F40Certificate::inconclusive;
    run_rows([&](Index i) {
        if (!failed.load(std::memory_order_relaxed) && !collect_row(i))
            failed.store(true, std::memory_order_relaxed);
    });
    if (failed.load(std::memory_order_relaxed)) return F40Certificate::inconclusive;
    std::vector<Index> potential(vertices), path_length(vertices), indegree(vertices);
    std::vector<bool> queued(vertices, true);
    std::deque<Index> pending;
    for (Index i = 0; i < vertices; ++i) pending.push_back(i);
    Index relaxations = 0;
    while (!pending.empty()) {
        const auto i = pending.front();
        pending.pop_front();
        queued[i] = false;
        for (const auto& arc : arcs[i]) {
            if (++relaxations > 32'000'000) return F40Certificate::inconclusive;
            const auto proposal = potential[i] + arc.cost;
            if (proposal >= potential[arc.to]) continue;
            path_length[arc.to] = path_length[i] + 1;
            if (path_length[arc.to] >= vertices) return F40Certificate::inconclusive;
            potential[arc.to] = proposal;
            if (!queued[arc.to]) {
                pending.push_back(arc.to);
                queued[arc.to] = true;
            }
        }
    }
    const auto [least, most] = std::minmax_element(potential.begin(), potential.end());
    // A skipped arc stays strictly positive after the exact correction.
    if (*most - *least >= omitted_cost) return F40Certificate::inconclusive;
    for (Index i = 0; i < vertices; ++i) {
        for (const auto& arc : arcs[i]) {
            const auto reduced = arc.cost + potential[i] - potential[arc.to];
            if (reduced < 0) return F40Certificate::inconclusive;
            if (!reduced) ++indegree[arc.to];
        }
    }
    std::vector<Index> order;
    order.reserve(vertices);
    for (Index i = 0; i < vertices; ++i) {
        if (!indegree[i]) order.push_back(i);
    }
    for (std::size_t i = 0; i < order.size(); ++i) {
        const auto vertex = order[i];
        for (const auto& arc : arcs[vertex]) {
            if (!(arc.cost + potential[vertex] - potential[arc.to]) && !--indegree[arc.to])
                order.push_back(arc.to);
        }
    }
    // A zero-cost alternating cycle, including a path closed through the
    // unmatched-column vertices, would give a second minimum.
    return order.size() == static_cast<std::size_t>(vertices) ? F40Certificate::unique : F40Certificate::nonunique;
}

template<class Rows>
void solve_weight_assignment(const Rows& rows, std::int64_t nr, std::int64_t real_columns,
                             std::int64_t edges, std::int64_t* x) {
    const auto columns = real_columns + nr;
    const bool trace = nr >= 4096 && std::getenv("SIRUI_SZSE344_TRACE_ASSIGNMENT");
    if (nr >= 4096 && edges >= block_edge_threshold) {
        if (trace) solve_sparse_assignment<true, true, true>(rows, nr, columns, x);
        else solve_sparse_assignment<false, true, true>(rows, nr, columns, x);
    } else if (nr >= 4096 && edges >= bound_edge_threshold) {
        if (trace) solve_sparse_assignment<true, true>(rows, nr, columns, x);
        else solve_sparse_assignment<false, true>(rows, nr, columns, x);
    } else if (trace) {
        solve_sparse_assignment<true>(rows, nr, columns, x);
    } else {
        solve_sparse_assignment(rows, nr, columns, x);
    }
}

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
// 按原顺序计算浮点差值，进入堆的候选仍按 CSR 顺序访问。
template<bool Reprice, class Threshold, class Retain>
[[gnu::target("avx2")]]
std::int64_t scan_f40_prices(const F40CompleteRows::Row& row, std::int64_t first, std::int64_t end,
        const double* dual, double base, const Threshold& threshold, const Retain& retain) {
    const auto penalty = _mm256_set1_pd(row.penalty);
    const auto sign = _mm256_set1_pd(-0.);
    const auto origin = _mm_set1_epi32(static_cast<std::int32_t>(row.origin));
    const auto base_vector = _mm256_set1_pd(base);
    for (; end - first >= 8; first += 8) {
        auto low = _mm256_xor_pd(_mm256_sub_pd(_mm256_loadu_pd(row.weights + first), penalty), sign);
        auto high = _mm256_xor_pd(_mm256_sub_pd(_mm256_loadu_pd(row.weights + first + 4), penalty), sign);
        if constexpr (Reprice) {
            const auto c = row.columns[first];
            __m256d lo, hi;
            if (row.columns[first + 7] - std::int64_t{c} == 7) {
                const auto* prices = dual + (c - row.origin);
                lo = _mm256_loadu_pd(prices);
                hi = _mm256_loadu_pd(prices + 4);
            } else {
                lo = f40_gather_prices(dual, _mm_sub_epi32(
                    _mm_loadu_si128(reinterpret_cast<const __m128i*>(row.columns + first)), origin));
                hi = f40_gather_prices(dual, _mm_sub_epi32(
                    _mm_loadu_si128(reinterpret_cast<const __m128i*>(row.columns + first + 4)), origin));
            }
            low = _mm256_sub_pd(_mm256_sub_pd(low, lo), base_vector);
            high = _mm256_sub_pd(_mm256_sub_pd(high, hi), base_vector);
        }
        const auto [bound, tie] = threshold(first);
        const auto limit = _mm256_set1_pd(bound);
        const auto front = tie ? _mm256_cmp_pd(low, limit, _CMP_LE_OQ) : _mm256_cmp_pd(low, limit, _CMP_LT_OQ);
        const auto back = tie ? _mm256_cmp_pd(high, limit, _CMP_LE_OQ) : _mm256_cmp_pd(high, limit, _CMP_LT_OQ);
        auto mask = static_cast<unsigned>(_mm256_movemask_pd(front) | (_mm256_movemask_pd(back) << 4));
        if (!mask) continue;
        double ranks[8];
        _mm256_storeu_pd(ranks, low);
        _mm256_storeu_pd(ranks + 4, high);
        do {
            const auto lane = std::countr_zero(mask);
            retain(ranks[lane], first + lane);
            mask &= mask - 1;
        } while (mask);
    }
    return first;
}
#endif

std::vector<std::int32_t> prepare_f40_warm_start(const F40PricedRows& graph, std::span<const unsigned char> added,
        std::int64_t* matches, std::span<double> dual, F40PricingState& state, double tolerance) {
    const auto rows = std::ssize(added);
    const auto limit = rows / 2;
    std::vector<std::int32_t> unmatched;
    bool releases_priced_column = false;
    for (std::int64_t i = 0; i < rows; ++i) {
        if (!added[i]) continue;
        if (std::ssize(unmatched) == limit) return {};
        unmatched.push_back(i);
        releases_priced_column |= dual[matches[i]] < 0.;
    }
    if (unmatched.empty() || std::any_of(dual.begin(), dual.end(), [](double price) {
        return !(price > -2. && price <= 0.);
    })) return {};

    if (releases_priced_column) {
        struct Dependency { std::int32_t row, next; };
        std::vector<Dependency> dependencies;
        std::vector<std::int32_t> first(dual.size(), -1);
        std::vector<unsigned char> detached(added.begin(), added.end());
        for (std::int64_t i = 0; i < rows; ++i) {
            if (detached[i]) continue;
            const auto row = graph.row(i);
            const auto base = state.assigned_cost[i] - dual[matches[i]];
            for (std::int64_t edge = 0; edge < row.size(); ++edge) {
                const auto j = row.column(edge);
                const auto cost = row.cost(edge);
                if (cost - dual[j] - base < -tolerance) return {};
                if (dual[j] < 0. && cost - base < -tolerance) {
                    const auto next = std::exchange(first[j], static_cast<std::int32_t>(dependencies.size()));
                    dependencies.push_back({static_cast<std::int32_t>(i), next});
                }
            }
        }
        // Resetting a freed column to zero can invalidate another row. A retained
        // row's own price stays fixed, so these dependencies do not change.
        for (std::size_t cursor = 0; cursor < unmatched.size(); ++cursor) {
            const auto column = matches[unmatched[cursor]];
            for (auto arc = first[column]; arc >= 0; arc = dependencies[arc].next) {
                const auto i = dependencies[arc].row;
                if (detached[i]) continue;
                if (std::ssize(unmatched) == limit) return {};
                detached[i] = 1;
                unmatched.push_back(i);
            }
        }
        std::sort(unmatched.begin(), unmatched.end());
    }
    for (const auto i : unmatched) {
        const auto column = std::exchange(matches[i], -1);
        dual[column] = 0.;
        state.owners[column] = -1;
    }
    return unmatched;
}

bool check_f40_warm_solution(const F40PricedRows& graph, std::int64_t rows, const std::int64_t* matches,
        std::span<const double> dual, const F40PricingState& state, const F40PricingRows& work_rows, double tolerance) {
    for (std::int64_t i = 0; i < rows; ++i) {
        const auto j = matches[i];
        if (j < 0 || j >= std::ssize(dual) || state.owners[j] != i) return false;
    }
    for (std::size_t j = 0; j < dual.size(); ++j) {
        if (!(dual[j] > -2. && dual[j] <= 0.) || (state.owners[j] < 0 && dual[j] != 0.)) return false;
    }
    std::atomic_bool invalid{false};
    work_rows.run([&](std::int64_t i) {
        if (invalid.load(std::memory_order_relaxed)) return;
        const auto row = graph.row(i);
        const auto j = matches[i];
        const auto base = state.assigned_cost[i] - dual[j];
        for (std::int64_t edge = 0; edge < row.size(); ++edge) {
            if (row.cost(edge) - dual[row.column(edge)] - base < -tolerance) {
                invalid.store(true, std::memory_order_relaxed);
                return;
            }
        }
    });
    return !invalid.load(std::memory_order_relaxed);
}

bool f40_independent_minima(const F40CompleteRows& graph, std::int64_t rows, std::int64_t* matches,
        const F40PricingRows& work, const F40PricingBounds& bounds) {
    using Index = std::int64_t;
    const auto row_winner = [&](Index i) {
        const auto row = graph.row(i);
        auto best = -std::numeric_limits<double>::denorm_min();
        Index column = -1;
        bool tied = false;
        const auto scan = [&](Index first, Index end) {
            for (auto edge = first; edge < end; ++edge) {
                const auto cost = row.cost(edge);
                if (cost < best) {
                    best = cost;
                    column = row.column(edge);
                    tied = false;
                } else if (cost == best) {
                    tied = true;
                }
            }
        };
        const auto seed = bounds.initial_block(i);
        if (seed >= 0) scan(seed, seed + bounds.block_width());
        const auto tail = bounds.visit_row(i, [&](Index begin, Index end, double minimum, double) {
            if (begin != seed && minimum <= best) scan(begin, end);
            return true;
        });
        scan(tail, row.count);
        return tied ? Index{-1} : column;
    };
    std::vector<unsigned char> occupied(graph.real_columns);
    const auto admit = [&](Index column) {
        if (column < 0 || occupied[column]) return false;
        occupied[column] = 1;
        return true;
    };
    const auto prefix = std::min<Index>(32, rows);
    for (Index i = 0; i < prefix; ++i) {
        matches[i] = row_winner(i);
        if (!admit(matches[i])) return false;
    }
    work.run([&](Index i) {
        if (i >= prefix) matches[i] = row_winner(i);
    });
    for (Index i = prefix; i < rows; ++i) {
        if (!admit(matches[i])) return false;
    }
    return true;
}

bool price_f40_assignment(const BorrowedWeightRows<std::int64_t, std::int32_t>& complete,
        std::int64_t rows, std::int64_t columns, std::int64_t* matches, double* dual,
        const F40PricingRows& work_rows, std::unique_ptr<F40PricingBounds>* certificate_bounds = nullptr) {
    using Index = std::int64_t;
    using Score = std::pair<double, Index>;
    constexpr Index best_width = 24, keep_width = 8, sample_intervals = 40, edge_budget = 12'000'000;
    constexpr Index pricing_block_threshold = 64'000'000;
    constexpr double tolerance = 32 * std::numeric_limits<double>::epsilon();
    if (rows > edge_budget / (sample_intervals + best_width)) return false;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(210);
    std::unique_ptr<F40PricingBounds> pricing_bounds;
    if (complete.offsets[rows] >= pricing_block_threshold)
        pricing_bounds = std::make_unique<F40PricingBounds>(complete, rows, columns, work_rows);
    // Distinct strict row minima give the same restricted solution at zero
    // column prices. The caller still runs the full integer certificate.
    if (pricing_bounds && std::chrono::steady_clock::now() < deadline
            && f40_independent_minima(complete, rows, matches, work_rows, *pricing_bounds)
            && std::chrono::steady_clock::now() < deadline) {
        std::fill_n(dual, columns, 0.);
        if (certificate_bounds) *certificate_bounds = std::move(pricing_bounds);
        return true;
    }
    std::vector<std::vector<Index>> selected(rows);
    std::vector<Index> offsets(rows + 1);
    F40PricingState state;
    std::unique_ptr<std::int32_t[]> indices;
    std::unique_ptr<double[]> costs;
    Index capacity = 0;
    std::vector<unsigned char> added(rows);
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
    const bool vector_pricing = __builtin_cpu_supports("avx2");
#endif
    const auto retain = [](auto& heap, Score score, std::size_t limit) {
        if (heap.size() < limit) {
            heap.push(score);
        } else if (score < heap.top()) {
            heap.pop();
            heap.push(score);
        }
    };
    for (int iteration = 0; iteration < 64 && std::chrono::steady_clock::now() < deadline; ++iteration) {
        if (iteration && pricing_bounds) pricing_bounds->refresh_duals({dual, static_cast<std::size_t>(columns)});
        work_rows.run([&](Index i) {
            const auto row = complete.row(i);
            const auto base = iteration ? state.assigned_cost[i] - dual[matches[i]] : 0.;
            auto& keep = selected[i];
            if (!iteration) {
                for (Index interval = 0; interval < sample_intervals; ++interval) {
                    const auto begin = row.count * interval / sample_intervals;
                    const auto end = row.count * (interval + 1) / sample_intervals;
                    if (begin == end) continue;
                    const auto seed = static_cast<std::uint64_t>(i + 1) * 0x9e3779b97f4a7c15ULL + interval;
                    keep.push_back(begin + static_cast<Index>(mix_key(seed) % (end - begin)));
                }
            }
            auto next = keep.begin();
            std::priority_queue<Score> added_edges, nearby_edges;
            std::vector<Index> retained;
            const auto rank_at = [&](Index j) {
                const auto cost = -(row.weights[j] - row.penalty);
                return iteration ? cost - dual[row.columns[j] - row.origin] - base : cost;
            };
            const auto visit_kept = [&](Index j) {
                ++next;
                if (iteration) {
                    const auto rank = rank_at(j);
                    if (row.columns[j] - row.origin == matches[i] || rank <= tolerance) retained.push_back(j);
                    else retain(nearby_edges, {rank, j}, keep_width);
                }
            };
            const auto visit_new = [&](Index first, Index end) {
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
                if (vector_pricing && end - first >= 8) {
                    const auto threshold = [&](Index position) {
                        auto bound = iteration ? -tolerance : std::numeric_limits<double>::infinity();
                        if (added_edges.size() < best_width) return std::pair{bound, false};
                        bound = std::min(bound, added_edges.top().first);
                        // 首轮种子块可能在当前块之后。同分仍按 CSR 位置决定。
                        return std::pair{bound, !iteration && position < added_edges.top().second};
                    };
                    const auto append = [&](double rank, Index position) {
                        retain(added_edges, {rank, position}, best_width);
                    };
                    first = iteration ? scan_f40_prices<true>(row, first, end, dual, base, threshold, append)
                        : scan_f40_prices<false>(row, first, end, dual, base, threshold, append);
                }
#endif
                for (auto j = first; j < end; ++j) {
                    const auto rank = rank_at(j);
                    if (!iteration || rank < -tolerance) retain(added_edges, {rank, j}, best_width);
                }
            };
            const auto visit = [&](Index first, Index end) {
                while (next != keep.end() && *next < end) {
                    const auto j = *next;
                    visit_new(first, j);
                    visit_kept(j);
                    first = j + 1;
                }
                visit_new(first, end);
            };
            Index first = 0;
            if (pricing_bounds) {
                const auto seed = iteration ? -1 : pricing_bounds->initial_block(i);
                if (seed >= 0) {
                    next = std::lower_bound(keep.begin(), keep.end(), seed);
                    visit(seed, seed + pricing_bounds->block_width());
                    next = keep.begin();
                }
                first = pricing_bounds->visit_row(i, [&](Index begin, Index end, double cost, double price) {
                    const double bound = iteration ? (cost - price) - base : cost;
                    double limit = iteration ? -tolerance : std::numeric_limits<double>::infinity();
                    const auto full = added_edges.size() == best_width;
                    if (full) limit = std::min(limit, added_edges.top().first);
                    // 先扫描权重最大的块来收紧上界。随后遇到较早的同分边时，
                    // 仍按原 (代价, CSR 位置) 决定是否入堆。
                    const bool earlier_tie = !iteration && full && bound == limit && begin < added_edges.top().second;
                    if (begin != seed && (bound < limit || earlier_tie)) visit(begin, end);
                    // Previously selected edges must still be considered.
                    else while (next != keep.end() && *next < end) visit_kept(*next);
                    return true;
                });
            }
            visit(first, row.count);
            if (iteration) {
                while (!nearby_edges.empty()) {
                    retained.push_back(nearby_edges.top().second);
                    nearby_edges.pop();
                }
                keep.swap(retained);
            }
            added[i] = !added_edges.empty();
            while (!added_edges.empty()) {
                keep.push_back(added_edges.top().second);
                added_edges.pop();
            }
            std::sort(keep.begin(), keep.end());
        });
        if (iteration && std::none_of(added.begin(), added.end(), [](auto value) { return value != 0; })) {
            if (certificate_bounds) *certificate_bounds = std::move(pricing_bounds);
            return true;
        }

        for (Index row = 0; row < rows; ++row)
            offsets[row + 1] = offsets[row] + static_cast<Index>(selected[row].size()) + 1;
        const auto edges = offsets.back();
        if (edges - rows > edge_budget) return false;
        if (edges > capacity) {
            indices.reset();
            costs.reset();
            indices = std::make_unique_for_overwrite<std::int32_t[]>(edges);
            costs = std::make_unique_for_overwrite<double[]>(edges);
            capacity = edges;
        }
        work_rows.run([&](Index row) {
            const auto source = complete.row(row);
            auto destination = offsets[row];
            for (const auto index : selected[row]) {
                indices[destination] = source.column(index);
                costs[destination++] = source.cost(index);
            }
            // Materialize the private dummy in the small pricing proposal
            // so the exact relaxation can read both lanes without a branch.
            indices[destination] = source.dummy;
            costs[destination] = -std::numeric_limits<double>::denorm_min();
        });
        const F40PricedRows proposal{offsets.data(), indices.get(), costs.get(), 0, complete.real_columns, complete.penalty};
        const auto prices = std::span(dual, static_cast<std::size_t>(columns));
        if (iteration) {
            const auto unmatched = prepare_f40_warm_start(proposal, added, matches, prices, state, tolerance);
            if (!unmatched.empty()) {
                try {
                    solve_sparse_assignment<false, true, true, false, true>(proposal, rows, columns, matches,
                        PackedAssignmentBounds::default_block_budget, dual, &state, unmatched);
                    if (check_f40_warm_solution(proposal, rows, matches, prices, state, work_rows, tolerance)) continue;
                } catch (const std::invalid_argument&) {
                    // Restart the same restricted graph from a clean matching.
                }
            }
        }
        solve_sparse_assignment<false, true, true>(proposal, rows, columns, matches,
            PackedAssignmentBounds::default_block_budget, dual, &state);
    }
    return false;
}

bool f40_proven_duplicate_optima(const F40CompleteRows& graph, std::int64_t rows) {
    const auto first = graph.row(0);
    if (first.count >= rows) {
        for (std::int64_t i = 1; i < std::min<std::int64_t>(rows, 3); ++i) {
            const auto row = graph.row(i);
            if (row.count < rows || first.columns[0] != row.columns[0]) continue;
            const auto count = std::min(first.count, row.count);
            const auto common = std::mismatch(first.columns, first.columns + count, row.columns).first - first.columns;
            if (common < rows || std::memcmp(first.weights, row.weights, common * sizeof(double))) continue;
            const auto least_shared = *std::min_element(first.weights, first.weights + common);
            const auto shared_cost = -(least_shared - graph.penalty);
            const auto worse_tail = [&](const auto& input) {
                for (auto j = common; j < input.size(); ++j) {
                    if (input.cost(j) <= shared_cost) return false;
                }
                return true;
            };
            // If either row uses its worse tail, at least one cheaper
            // shared column is free. Hence both must use the common prefix.
            if (worse_tail(first) && worse_tail(row)) return true;
        }
    }

    std::int64_t twins = 0, degree = 0, comparisons_left = 64'000'000;
    bool previous_was_duplicate = false;
    for (std::int64_t i = 1; i < rows; ++i) {
        const auto previous = graph.row(i - 1);
        const auto row = graph.row(i);
        const bool same_endpoints = row.count && row.count == previous.count &&
            row.columns[0] == previous.columns[0] && row.columns[row.count - 1] == previous.columns[row.count - 1];
        bool duplicate = false;
        if (same_endpoints) {
            comparisons_left -= row.count;
            // Leave the full-graph proof to the existing certificate if this
            // cheap sufficient condition would need another large CSR scan.
            if (comparisons_left < 0) return false;
            duplicate = !std::memcmp(row.columns, previous.columns, row.count * sizeof(std::int32_t)) &&
                !std::memcmp(row.weights, previous.weights, row.count * sizeof(double));
        }
        if (duplicate) {
            twins += previous_was_duplicate ? 1 : 2;
            degree = std::max(degree, row.count);
            // An optimum must use at least one real edge in a duplicate row.
            // Otherwise at most rows - twins real columns would be occupied.
            if (degree > rows - twins) return true;
        }
        previous_was_duplicate = duplicate;
        if (i == 31 && twins < 16) return false;
    }
    return false;
}

template<class Offset, class Column>
int borrowed_weight_assignment(std::int64_t nr, std::int64_t nc, std::int64_t edges, const Offset* first,
        const Column* columns, const double* weights, std::int64_t* x, std::int64_t origin, double penalty,
        int* certified = nullptr, int pricing_workers = 0) noexcept {
    return checked([&] {
        if (nr < 0 || nc <= nr || edges < 0 || !first || !columns || !weights || !x || origin < 0
                || origin > INT64_MAX - (nc - nr) || !std::isfinite(penalty) || first[0] || first[nr] != edges
                || pricing_workers < 0 || pricing_workers > f40_assignment::maximum_workers)
            throw std::invalid_argument("invalid borrowed assignment axes");
        int exponent = 0;
        std::frexp(penalty, &exponent);
        bool eligible = certified && nr > 0 && nr <= 1'000'000 && nc <= 2'000'000
            && penalty > 0 && penalty < 1 && exponent >= -7;
        for (std::int64_t i = 0; i < nr; ++i) {
            if (first[i] < 0 || first[i] > first[i + 1] || first[i + 1] > edges)
                throw std::invalid_argument("invalid borrowed row offsets");
        }
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
        const bool vector_validation = __builtin_cpu_supports("avx2");
#endif
        const auto check_row = [&](std::int64_t i, bool check_certificate) {
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
            if constexpr (std::is_same_v<Column, std::int32_t>) {
                const auto first_edge = first[i], degree = first[i + 1] - first_edge;
                if (check_certificate && vector_validation && degree >= 16
                        && f40_positive_ordered_row(columns + first_edge, weights + first_edge,
                            degree, origin, origin + (nc - nr), penalty))
                    return true;
            }
#endif
            bool can_certify = true;
            auto previous = origin - 1;
            for (std::int64_t k = first[i]; k < first[i + 1]; ++k) {
                const double cost = weights[k] - penalty;
                if (columns[k] <= previous || columns[k] >= origin + (nc - nr) || !std::isfinite(cost) || cost == 0.)
                    throw std::invalid_argument("borrowed assignment needs sorted unique finite nonzero edges");
                if (check_certificate && (cost < 0. || weights[k] > 1.)) can_certify = false;
                previous = columns[k];
            }
            return can_certify;
        };
        const F40PricingRows work_rows(first, nr, eligible ? pricing_workers : 1);
        if (eligible && pricing_workers > 1 && edges >= f40_assignment::parallel_priced_threshold) {
            std::atomic<bool> ineligible{false};
            work_rows.run([&](std::int64_t i) {
                if (!check_row(i, true)) ineligible.store(true, std::memory_order_relaxed);
            });
            eligible = !ineligible.load(std::memory_order_relaxed);
        } else {
            for (std::int64_t i = 0; i < nr; ++i) eligible &= check_row(i, eligible);
        }
        const BorrowedWeightRows<Offset, Column> rows{first, columns, weights, origin, nc - nr, penalty};
        if (certified) *certified = 0;
        if (eligible) {
            if constexpr (std::is_same_v<Offset, std::int64_t> && std::is_same_v<Column, std::int32_t>) {
                if (pricing_workers && edges >= 64'000'000 && f40_proven_duplicate_optima(rows, nr)) {
                    // Exchange the two identical real assignments (or a real
                    // assignment and its private dummy). Use the original
                    // forward solver to select the canonical optimum.
                    solve_weight_assignment(rows, nr, nc - nr, edges, x);
                    return;
                }
            }
            std::vector<double> dual(nc);
            const auto verify = [&](const F40PricingBounds* bounds) {
                return certify_f40_assignment(rows, nr, nc - nr, x, dual, exponent, [&](const auto& work) {
                    if (edges >= f40_assignment::parallel_priced_threshold) work_rows.run(work);
                    else for (std::int64_t i = 0; i < nr; ++i) work(i);
                }, bounds);
            };
            auto certificate = F40Certificate::inconclusive;
            if constexpr (std::is_same_v<Offset, std::int64_t> && std::is_same_v<Column, std::int32_t>) {
                bool priced = false;
                std::unique_ptr<F40PricingBounds> bounds;
                if (pricing_workers) {
                    try {
                        priced = price_f40_assignment(rows, nr, nc, x, dual.data(), work_rows, &bounds);
                    } catch (const std::exception&) {
                        // A failed proposal still permits the full-graph solver.
                    }
                }
                if (priced) certificate = verify(bounds.get());
                if (certificate == F40Certificate::unique) {
                    *certified = 2;
                    return;
                }
            }
            // 已证明整数代价存在多个最优解时，逆序求解也无法通过唯一性签证。
            // 直接进入原正序求解，沿用它的同分选择。
            if (certificate != F40Certificate::nonunique) {
                solve_sparse_assignment<false, true, true, true>(rows, nr, nc, x,
                    PackedAssignmentBounds::default_block_budget, dual.data());
                if (verify(nullptr) == F40Certificate::unique) {
                    *certified = 1;
                    return;
                }
            }
        }
        solve_weight_assignment(rows, nr, nc - nr, edges, x);
    });
}

}  // namespace


namespace {

using ProductionComponentColumns = std::array<const double*, 4>;

class ProductionScoreWorkspace {
public:
    ProductionScoreWorkspace(std::int64_t count, const Signature* signatures)
        : signatures_(signatures), count_(count), reuse(score_reuse(count, signatures)),
          unit_weights_(count != 0 && std::all_of(signatures, signatures + count, [](const Signature& p) {
              return p.sequence == 0 && p.power == 1.0 && p.wt == 1.0 && p.wq == 1.0
                  && (!p.include_price || p.wp == 1.0);
          })) {}

    bool unit_weights() const { return unit_weights_; }

    void score(std::int64_t rows, const double* const* inputs, const std::int8_t* lanes,
        const std::int8_t* sequences, double* output, const NumpyLoop* const* loops, bool wall_decay_ready = false,
        std::span<ProductionComponentColumns> columns = {}) {
        if (rows == 0 || count_ == 0) return;
        if (unit_weights_) {
            score_unit_weights(static_cast<std::size_t>(rows), inputs, lanes, output, loops, wall_decay_ready, columns);
            return;
        }
        const auto count = count_;
        const auto* signatures = signatures_;
        selected.reserve(rows); subset.reserve(rows);
        a.reserve(rows); b.reserve(rows); c.reserve(rows);
        std::fill_n(output, count*4*rows, missing);
        for (std::int64_t s = 0; s < count; ++s) {
            const auto& p = signatures[s];
            selected.clear();
            for (std::int64_t row = 0; row < rows; ++row)
                if (p.sequence == 0 || p.sequence == sequences[row]) selected.push_back(row);
            const auto size = selected.size();
            auto* time = output+(s*4)*rows;
            auto* quantity = time+rows;
            auto* price = quantity+rows;
            auto* score = price+rows;
            if (!columns.empty()) columns[s] = {time, quantity, price, score};
            if (reuse[s*3] >= 0) std::copy_n(output+(reuse[s*3]*4)*rows, rows, time);
            else {
                a.resize(size); b.resize(size);
                for (std::size_t i = 0; i < size; ++i) {
                    a[i] = inputs[0][selected[i]]/p.wall;
                    b[i] = inputs[1][selected[i]]/p.events;
                }
                numpy_power(*loops[3], a, p.power); numpy_power(*loops[3], b, p.power);
                for (std::size_t i = 0; i < size; ++i) { a[i] = -a[i]; b[i] = -b[i]; }
                numpy_unary(*loops[0], a); numpy_unary(*loops[0], b);
                for (std::size_t i = 0; i < size; ++i) a[i] *= b[i];
                numpy_unary(*loops[2], a);
                for (std::size_t i = 0; i < size; ++i) time[selected[i]] = a[i];
            }
            if (reuse[s*3+1] >= 0) std::copy_n(output+(reuse[s*3+1]*4+1)*rows, rows, quantity);
            else {
                a.resize(size);
                for (std::size_t i = 0; i < size; ++i) a[i] = -inputs[2+p.quantity_source][selected[i]]/p.quantity;
                numpy_unary(*loops[0], a);
                for (std::size_t i = 0; i < size; ++i) quantity[selected[i]] = a[i];
            }
            if (p.include_price) {
                if (reuse[s*3+2] >= 0) std::copy_n(output+(reuse[s*3+2]*4+2)*rows, rows, price);
                else for (std::int8_t lane = 1; lane <= 2; ++lane) {
                    subset.clear();
                    for (auto row : selected) if (lanes[row] == lane) subset.push_back(row);
                    a.resize(subset.size());
                    for (std::size_t i = 0; i < subset.size(); ++i)
                        a[i] = -inputs[lane == 1 ? 5 : 7][subset[i]]/(lane == 1 ? p.price : p.marketability);
                    if (lane == 1) numpy_unary(*loops[0], a);
                    else for (auto& value : a) value = std::exp(value);
                    for (std::size_t i = 0; i < subset.size(); ++i)
                        price[subset[i]] = lane == 1 ? a[i] : std::max(a[i], std::numeric_limits<double>::denorm_min());
                }
            }
            subset.clear();
            const auto limit = p.quantity_gate < 0 ? 0. : std::log1p(p.quantity_gate);
            for (auto row : selected)
                if (std::isfinite(time[row]) && std::isfinite(quantity[row])
                    && (p.quantity_gate < 0 || inputs[2+p.quantity_source][row] <= limit)
                    && (!p.include_price || std::isfinite(price[row]))) subset.push_back(row);
            a.resize(subset.size()); b.resize(subset.size()); c.resize(subset.size());
            for (std::size_t i = 0; i < subset.size(); ++i) {
                a[i] = time[subset[i]]; b[i] = quantity[subset[i]]; c[i] = price[subset[i]];
            }
            numpy_power(*loops[3], a, p.wt); numpy_power(*loops[3], b, p.wq);
            if (p.include_price) numpy_power(*loops[3], c, p.wp);
            for (std::size_t i = 0; i < subset.size(); ++i) {
                score[subset[i]] = a[i]*b[i];
                if (p.include_price) score[subset[i]] *= c[i];
            }
        }
    }

private:
    void score_unit_weights(std::size_t rows, const double* const* inputs, const std::int8_t* lanes,
        double* output, const NumpyLoop* const* loops, bool wall_decay_ready,
        std::span<ProductionComponentColumns> columns) {
        a.reserve(rows);
        subset.reserve(rows);
        const bool shared_quantity = !columns.empty() && inputs[2] == inputs[3];
        for (std::int64_t s = 0; s < count_; ++s) {
            const auto& p = signatures_[s];
            auto* time_output = output + s * 4 * rows;
            auto* quantity_output = time_output + rows;
            auto* price_output = quantity_output + rows;
            auto* score = price_output + rows;
            const double* time = time_output;
            const double* quantity = quantity_output;
            const double* price = price_output;
            const auto repeated = [&](std::size_t component, double* target) -> const double* {
                const auto previous = reuse[s * 3 + component];
                if (!columns.empty()) return columns[previous][component];
                std::copy_n(output + (previous * 4 + component) * rows, rows, target);
                return target;
            };
            if (reuse[s * 3] >= 0) {
                time = repeated(0, time_output);
            } else {
                a.resize(rows);
                if (wall_decay_ready) std::copy_n(inputs[0], rows, time_output);
                for (std::size_t row = 0; row < rows; ++row) {
                    if (!wall_decay_ready) time_output[row] = -(inputs[0][row] / p.wall);
                    a[row] = -(inputs[1][row] / p.events);
                }
                if (!wall_decay_ready) numpy_unary(*loops[0], std::span(time_output, rows));
                numpy_unary(*loops[0], a);
                for (std::size_t row = 0; row < rows; ++row) time_output[row] *= a[row];
                numpy_unary(*loops[2], std::span(time_output, rows));
            }
            const auto* distance = inputs[2 + p.quantity_source];
            if (reuse[s * 3 + 1] >= 0) {
                quantity = repeated(1, quantity_output);
            } else {
                if (shared_quantity && p.quantity_source < 2) {
                    for (std::int64_t previous = 0; previous < s; ++previous) {
                        const auto& other = signatures_[previous];
                        if (other.quantity_source < 2 && other.quantity == p.quantity) {
                            quantity = columns[previous][1];
                            break;
                        }
                    }
                }
                if (quantity == quantity_output) {
                    for (std::size_t row = 0; row < rows; ++row) quantity_output[row] = -distance[row] / p.quantity;
                    numpy_unary(*loops[0], std::span(quantity_output, rows));
                }
            }
            if (!p.include_price && !columns.empty()) {
                price = nullptr;
            } else if (p.include_price && reuse[s * 3 + 2] >= 0) {
                price = repeated(2, price_output);
            } else {
                std::fill_n(price_output, rows, missing);
                if (p.include_price) {
                    a.clear();
                    subset.clear();
                    for (std::size_t row = 0; row < rows; ++row) {
                        if (lanes[row] == 1) {
                            subset.push_back(row);
                            a.push_back(-inputs[5][row] / p.price);
                        } else if (lanes[row] == 2) {
                            price_output[row] = std::max(std::exp(-inputs[7][row] / p.marketability),
                                std::numeric_limits<double>::denorm_min());
                        }
                    }
                    numpy_unary(*loops[0], a);
                    for (std::size_t i = 0; i < subset.size(); ++i) price_output[subset[i]] = a[i];
                }
            }
            if (!columns.empty()) columns[s] = {time, quantity, price, score};
            const auto limit = p.quantity_gate < 0 ? 0.0 : std::log1p(p.quantity_gate);
            for (std::size_t row = 0; row < rows; ++row) {
                score[row] = missing;
                if (std::isfinite(time[row]) && std::isfinite(quantity[row])
                        && (p.quantity_gate < 0 || distance[row] <= limit)
                        && (!p.include_price || std::isfinite(price[row]))) {
                    score[row] = time[row] * quantity[row];
                    if (p.include_price) score[row] *= price[row];
                }
            }
        }
    }

    const Signature* signatures_;
    std::int64_t count_;
    std::vector<std::int64_t> reuse, selected, subset;
    bool unit_weights_;
    std::vector<double> a, b, c;
};

std::int64_t advance_pair_plan(NativePairPlan& plan, std::int64_t bound, std::int64_t* counts,
                              std::int64_t scratch_budget) {
    // Graph continuation can pause after any row. A batch may run ahead only when there is no such barrier.
    auto& local = plan.local;
    auto& cursor = local.cursor;
    const auto signatures = local.signatures.size();
    constexpr std::int64_t maximum_tile = 256;
    const auto tile = std::min(bound, maximum_tile);
    const auto tile_bytes = static_cast<__int128>(tile) * (sizeof(CandidateRow) + 128 + 32 * signatures)
        + 24 * signatures + sizeof(ProductionScoreWorkspace) + 512;
    if (!local.exact_score_math || !signatures || cursor.pause_after_row || tile_bytes > scratch_budget)
        return cursor.advance(bound, counts, [&](const CandidateRow& row, std::int64_t) { plan.consume(row); });

    struct TileReservation {
        std::int64_t& bytes;
        ~TileReservation() { bytes = 0; }
    } reservation{plan.score_tile_bytes};
    plan.score_tile_bytes = static_cast<std::int64_t>(tile_bytes);
    ProductionScoreWorkspace scorer(signatures, local.signatures.data());
    std::vector<CandidateRow> candidates;
    candidates.reserve(tile);
    std::vector<double> inputs(8 * tile), output(4 * signatures * tile);
    std::vector<std::int8_t> lanes(tile), sequences(tile);
    std::array<const double*, 8> columns;
    for (std::size_t i = 0; i < columns.size(); ++i) columns[i] = inputs.data() + i * tile;
    static constexpr std::array<std::size_t, 8> value_columns{5, 6, 7, 8, 1, 2, 3, 4};
    std::fill_n(counts, 15, 0);
    std::int64_t emitted = 0, scanned = 0;
    while (scanned < bound && cursor.cancel < cursor.stop) {
        std::int64_t current[15]{};
        candidates.clear();
        cursor.advance(std::min(tile, bound - scanned), current,
            [&](const CandidateRow& row, std::int64_t) { candidates.push_back(row); });
        for (std::size_t i = 0; i < std::size(current); ++i) counts[i] += current[i];
        scanned += current[14];
        const auto size = candidates.size();
        if (!size) continue;
        for (std::size_t i = 0; i < size; ++i) {
            const auto& row = candidates[i];
            const auto ratios = frozen_quantity_ratios(cursor.p, row);
            for (std::size_t j = 0; j < columns.size(); ++j)
                inputs[j * tile + i] = j >= 2 && j <= 4 ? ratios[j - 2] : row.values[value_columns[j]];
            lanes[i] = row.flags & (1U << 6) ? 1 : 2;
            sequences[i] = row.mode & 1 ? 1 : 2;
        }
        for (std::size_t j = 2; j <= 4; ++j) {
            auto distances = std::span(inputs).subspan(j * tile, size);
            numpy_unary(*local.exact_score_math[1], distances);
            for (auto& value : distances) value = std::abs(value);
        }
        for (const auto& signature : local.signatures) {
            if (!signature.include_price || (std::isfinite(signature.marketability) && signature.marketability > 0)) continue;
            for (std::size_t i = 0; i < size; ++i)
                if (lanes[i] == 2 && (signature.sequence == 0 || signature.sequence == sequences[i]))
                    throw std::invalid_argument("native special lane requires a positive marketability scale");
        }
        scorer.score(size, columns.data(), lanes.data(), sequences.data(), output.data(), local.exact_score_math);
        for (std::size_t i = 0; i < size; ++i) {
            const auto& row = candidates[i];
            for (std::size_t s = 0; s < signatures; ++s) {
                const auto* value = output.data() + s * 4 * size + i;
                local.consume_scored(row, s, {value[0], value[size], value[2 * size], value[3 * size]});
            }
            plan.consume_scored(row);
        }
        emitted += size;
    }
    return emitted;
}

}  // namespace

extern "C" {
std::int64_t pair_engine_abi() noexcept { return 1; }
std::int64_t pair_signature_size() noexcept { return sizeof(Signature); }
const char* pair_engine_error() noexcept { return error.c_str(); }
std::int64_t pair_candidate_stock_size() noexcept { return sizeof(CandidateStock); }
int pair_candidate_create(const CandidateStock* stock, void** output) noexcept {
    return checked([&] {
        *output = nullptr;
        if (stock->orders < 0 || stock->cancels < 0 || stock->children < 0 || stock->axis_count < 0
            || stock->event_limit < -1 || stock->wall_limit < 0 || stock->workspace_limit < 1)
            throw std::invalid_argument("invalid native candidate stock dimensions");
        auto cursor = std::make_unique<CandidateCursor>(*stock);
        cursor->certify_sequence_windows();
        *output = cursor.release();
    });
}
void pair_candidate_destroy(void* handle) noexcept { delete static_cast<CandidateCursor*>(handle); }
std::int64_t pair_candidate_finished(const void* handle) noexcept {
    const auto& cursor = *static_cast<const CandidateCursor*>(handle);
    return cursor.cancel >= cursor.stop;
}
std::int64_t pair_candidate_identity_prefix_skips(const void* handle) noexcept {
    return static_cast<const CandidateCursor*>(handle)->identity_prefix_skips;
}
int pair_candidate_next(void* handle, std::int64_t bound, std::int64_t* const* indices,
                         double* values, std::uint32_t* flags, std::uint8_t* modes,
                         std::int64_t* counts, std::int64_t* emitted) noexcept {
    return checked([&] {
        if (bound < 1) throw std::invalid_argument("native candidate scan bound must be positive");
        auto& cursor = *static_cast<CandidateCursor*>(handle);
        *emitted = cursor.advance(bound, counts, [&](const CandidateRow& row, std::int64_t output) {
            indices[0][output] = row.cancel; indices[1][output] = row.replacement;
            for (std::int64_t column = 0; column < 13; ++column) values[column*bound+output] = row.values[column];
            flags[output] = row.flags; modes[output] = row.mode;
        });
    });
}


int pair_partition_create(void* root, std::int64_t begin, std::int64_t end, std::int64_t fingerprint,
                          std::int64_t budget, void** output) noexcept {
    return checked([&] { *output = new PairPartition(*static_cast<NativePairPlan*>(root),begin,end,fingerprint != 0,budget); });
}
int pair_partition_run(void* handle) noexcept { return checked([&] { static_cast<PairPartition*>(handle)->run(); }); }
int pair_plan_profile(void* handle, std::int64_t enabled) noexcept {
    return checked([&] { static_cast<NativePairPlan*>(handle)->profile_components = enabled != 0; });
}
int pair_partition_profile(void* handle, double* output, std::int64_t* batches) noexcept {
    return checked([&] {
        const auto& part = *static_cast<PairPartition*>(handle);
        std::copy_n(part.component_cpu,5,output);
        std::copy_n(part.component_wall,5,output+5);
        *batches = part.profile_batches;
        std::copy_n(part.plan->response_work,5,batches+1);
    });
}
int pair_partition_stream(void* root, void* handle, std::int64_t graph_limit) noexcept {
    return checked([&] {
        auto& target = *static_cast<NativePairPlan*>(root); auto& part = *static_cast<PairPartition*>(handle);
        if (part.emitted || graph_limit < 4096 || graph_limit >= part.budget)
            throw std::invalid_argument("invalid native partition graph continuation limit");
        for (auto& state : target.bbos) if (!state->p.support_only && state->graph.source_offsets.empty()) {
            if (state->graph.count) throw std::invalid_argument("partition graph continuation requires an unused root graph");
            state->graph.admit((target.local.cursor.p.cancels+1)*8);
            state->graph.source_offsets.resize(target.local.cursor.p.cancels+1,0);
        }
        part.streamed = true;
        part.cursor.pause_after_row = [&part,graph_limit] {
            std::int64_t bytes = 0;
            for (const auto& state : part.plan->bbos) if (!state->p.support_only) bytes += state->graph.retained();
            return bytes >= graph_limit;
        };
    });
}
int pair_partition_advance(void* handle, std::int64_t bound, std::int64_t* info) noexcept {
    return checked([&] {
        if (bound < 1) throw std::invalid_argument("native partition continuation bound must be positive");
        auto& part = *static_cast<PairPartition*>(handle);
        part.advance(bound);
        info[0] = part.cursor.cancel == part.cursor.stop; info[1] = part.retained(); info[2] = part.emitted;
        info[3] = part.last_scanned; info[4] = part.last_emitted;
    });
}
int pair_partition_flush_bbo(void* root, void* handle) noexcept {
    return checked([&] {
        auto& target = *static_cast<NativePairPlan*>(root); auto& part = *static_cast<PairPartition*>(handle);
        if (!part.streamed || part.plan->bbos.size() != target.bbos.size()
            || target.local.cursor.cancel >= target.local.cursor.stop)
            throw std::invalid_argument("BBO continuation graph requires an open matching root plan");
        for (std::size_t i = 0; i < part.plan->bbos.size(); ++i) {
            auto& source = part.plan->bbos[i]->graph; auto& destination = target.bbos[i]->graph;
            for (std::int64_t row = 0; row < source.count; ++row) {
                auto edge = source.record(row);
                edge.origin = part.start;
                destination.put(target.local.cursor.p,edge);
            }
            const auto admission = source.admit;
            source = OwnedBboGraph{};
            source.admit = admission;
        }
    });
}
int pair_partition_merge(void* root, void* handle, std::int64_t* counts, std::int64_t* info) noexcept {
    return checked([&] {
        auto& target = *static_cast<NativePairPlan*>(root); auto& part = *static_cast<PairPartition*>(handle);
        if (target.local.cursor.cancel != part.start || part.cursor.cancel != part.cursor.stop)
            throw std::invalid_argument("native partitions must merge exactly once in cancel order");
        if (part.streamed) for (std::size_t i = 0; i < part.plan->bbos.size(); ++i) {
            if (part.plan->bbos[i]->graph.count) throw std::invalid_argument("native partition graph must flush before final merge");
            auto& graph = target.bbos[i]->graph;
            if (!graph.source_offsets.empty()) graph.source_offsets[part.start] = target.bbos[i]->sources;
        }
        merge_pair_plan(target,*part.plan);
        if (part.audit) merge_candidate_audit(*target.local.cursor.audit,*part.audit);
        target.local.cursor.cancel = part.cursor.stop;
        target.local.cursor.identity_prefix_skips += part.cursor.identity_prefix_skips;
        std::copy_n(part.counts,15,counts);
        info[0] = part.emitted; info[1] = part.retained();
    });
}
void* pair_partition_hashes(void* handle) noexcept { return static_cast<PairPartition*>(handle)->hashes.data(); }
void pair_partition_destroy(void* handle) noexcept { delete static_cast<PairPartition*>(handle); }
int pair_audit_create(void* handle, std::int64_t fields, const AuditField* columns,
                      std::int64_t histograms, const std::int64_t* specs, std::int64_t units,
                      std::int64_t budget, void** output) noexcept {
    return checked([&] {
        auto& cursor = *static_cast<CandidateCursor*>(handle);
        if (cursor.audit || cursor.cancel || cursor.prepared) throw std::invalid_argument("candidate audit requires an unused cursor");
        auto audit = std::make_unique<CandidateAudit>(cursor.p, fields, columns, histograms, specs, units, budget);
        *output = audit.get(); cursor.audit = audit.release();
    });
}
void pair_audit_destroy(void* cursor, void* audit) noexcept {
    static_cast<CandidateCursor*>(cursor)->audit = nullptr;
    delete static_cast<CandidateAudit*>(audit);
}
void pair_audit_hash_output(void* handle, std::uint64_t* hashes) noexcept {
    static_cast<CandidateAudit*>(handle)->hashes = hashes;
}
std::int64_t pair_audit_retained(const void* handle) noexcept { return static_cast<const CandidateAudit*>(handle)->retained(); }
std::int64_t pair_audit_special_positive(const void* handle) noexcept { return static_cast<const CandidateAudit*>(handle)->special_positive; }
int pair_audit_export(const void* handle, std::uint8_t* replacements, std::int64_t* sequence,
                      std::int64_t* lanes, std::int64_t* price, std::int64_t* samples) noexcept {
    return checked([&] { const auto& audit = *static_cast<const CandidateAudit*>(handle);
        std::copy(audit.replacements.begin(), audit.replacements.end(), replacements);
        std::copy_n(audit.sequence, 2, sequence); std::copy_n(audit.lanes, 3, lanes);
        std::copy_n(&audit.price[0][0], 26, price);
        samples[0] = audit.sample_count; std::copy_n(audit.samples, 128, samples+1);
    });
}
std::int64_t pair_audit_histogram_count(const void* handle, std::int64_t index) noexcept {
    const auto& audit = *static_cast<const CandidateAudit*>(handle);
    return index >= 0 && index < static_cast<std::int64_t>(audit.histograms.size())
        ? static_cast<std::int64_t>(audit.histograms[index].counts.size()) : -1;
}
int pair_audit_histogram_export(const void* handle, std::int64_t index, double* values,
                                std::int64_t* counts, std::int64_t* summary) noexcept {
    return checked([&] { const auto& audit = *static_cast<const CandidateAudit*>(handle);
        if (index < 0 || index >= static_cast<std::int64_t>(audit.histograms.size())) throw std::out_of_range("native audit histogram index");
        const auto& histogram = audit.histograms[index];
        std::size_t row = 0; for (const auto& item : histogram.counts) { values[row] = item.first; counts[row++] = item.second; }
        summary[0] = histogram.positive; summary[1] = histogram.zero; summary[2] = histogram.missing_count;
    });
}
int pair_local_plan_create(void* cursor, std::int64_t count, const Signature* signatures,
                            const std::uint8_t* signature_display, const std::uint8_t* order_display,
                            std::int64_t budget, void** output) noexcept {
    return checked([&] {
        *output = nullptr;
        *output = new NativeLocalPlan(*static_cast<CandidateCursor*>(cursor), count, signatures,
            signature_display, order_display, budget);
    });
}
void pair_local_plan_destroy(void* handle) noexcept { delete static_cast<NativeLocalPlan*>(handle); }
std::int64_t pair_local_plan_count(const void* handle) noexcept { return static_cast<const NativeLocalPlan*>(handle)->count(); }
std::int64_t pair_local_plan_retained(const void* handle) noexcept { return static_cast<const NativeLocalPlan*>(handle)->retained(); }
int pair_local_plan_advance(void* handle, std::int64_t bound, std::int64_t* counts, std::int64_t* emitted) noexcept {
    return checked([&] {
        if (bound < 1) throw std::invalid_argument("native local reducer scan bound must be positive");
        auto& plan = *static_cast<NativeLocalPlan*>(handle);
        *emitted = plan.cursor.advance(bound, counts, [&](const CandidateRow& row, std::int64_t) { plan.consume(row); });
    });
}
int pair_local_plan_export(const void* handle, std::int64_t* signatures, std::int64_t* cancels,
                            std::int64_t* replacements, double* values) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativeLocalPlan*>(handle);
        const auto count = plan.count();
        std::int64_t output = 0;
        for (std::size_t s = 0; s < plan.signatures.size(); ++s)
            for (std::int64_t cancel = 0; cancel < plan.winner_count; ++cancel) {
                const auto& winner = plan.winners[s * plan.winner_count + cancel];
                if (winner.cancel < 0) continue;
                signatures[output] = s; cancels[output] = winner.cancel; replacements[output] = winner.replacement;
                for (std::int64_t column = 0; column < 4; ++column) values[column*count+output] = winner.values[column];
                ++output;
            }
    });
}
int pair_plan_create(void* cursor, std::int64_t signatures, const Signature* parameters,
                      const std::uint8_t* displayed, const std::uint8_t* visible,
                      std::int64_t group_count, const std::int64_t* groups,
                      std::int64_t burst_count, const std::int64_t* bursts,
                      std::int64_t transform_count, const TransformSpec* transforms,
                      std::int64_t budget, void** output) noexcept {
    return checked([&] {
        *output = nullptr;
        *output = new NativePairPlan(*static_cast<CandidateCursor*>(cursor), signatures, parameters,
            displayed, visible, group_count, groups, burst_count, bursts, transform_count, transforms, budget);
    });
}
void pair_plan_destroy(void* handle) noexcept { delete static_cast<NativePairPlan*>(handle); }
std::int64_t pair_plan_count(const void* handle) noexcept { return static_cast<const NativePairPlan*>(handle)->local.count(); }
std::int64_t pair_plan_retained(const void* handle) noexcept { return static_cast<const NativePairPlan*>(handle)->retained(); }
int pair_plan_advance(void* handle, std::int64_t bound, std::int64_t* counts, std::int64_t* emitted) noexcept {
    return checked([&] {
        if (bound < 1) throw std::invalid_argument("native pair reducer scan bound must be positive");
        auto& plan = *static_cast<NativePairPlan*>(handle);
        *emitted = advance_pair_plan(plan, bound, counts, plan.state_budget - plan.retained());
    });
}
int pair_plan_export(const void* handle, std::int64_t* signatures, std::int64_t* cancels,
                      std::int64_t* replacements, double* values) noexcept {
    return pair_local_plan_export(&static_cast<const NativePairPlan*>(handle)->local, signatures, cancels, replacements, values);
}
std::int64_t pair_plan_group_count(const void* handle, std::int64_t index, std::int64_t merge) noexcept {
    const auto& plan = *static_cast<const NativePairPlan*>(handle);
    if (index < 0 || static_cast<std::size_t>(index) >= plan.groups.size()) return -1;
    return (merge ? plan.groups[index].merge : plan.groups[index].split).count();
}
int pair_plan_group_export(const void* handle, std::int64_t index, std::int64_t merge,
                            std::int64_t* integers, double* floating) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        if (index < 0 || static_cast<std::size_t>(index) >= plan.groups.size())
            throw std::invalid_argument("native group index outside plan");
        const auto& spec = plan.groups[index];
        const auto& state = merge ? spec.merge : spec.split;
        const auto rows = state.count();
        std::int64_t output = 0;
        for (std::size_t group = 0; group < state.counts.size(); ++group)
            for (std::int64_t slot = 0; slot < state.counts[group]; ++slot) {
                const auto source = (group*spec.maximum+slot)*6;
                for (std::int64_t column = 0; column < 6; ++column) {
                    integers[column*rows+output] = state.integers[source+column];
                    floating[column*rows+output] = state.floating[source+column];
                }
                ++output;
            }
    });
}
int pair_plan_burst_export(const void* handle, std::int64_t index, std::int64_t* integers,
                          double* sums, std::uint8_t* flags) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        if (index < 0 || static_cast<std::size_t>(index) >= plan.bursts.size())
            throw std::invalid_argument("native burst index outside plan");
        const auto& state = plan.bursts[index];
        std::copy(state.integers.begin(), state.integers.end(), integers);
        std::copy(state.sums.begin(), state.sums.end(), sums);
        std::copy(state.flags.begin(), state.flags.end(), flags);
    });
}
std::int64_t pair_plan_transform_count(const void* handle) noexcept {
    const auto& winners = static_cast<const NativePairPlan*>(handle)->transformed_winners;
    return std::count_if(winners.begin(), winners.end(), [](const auto& winner) { return winner.cancel >= 0; });
}
int pair_plan_transform_export(const void* handle, std::int64_t* indices, double* values) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        const auto count = pair_plan_transform_count(handle), cancels = plan.local.cursor.p.cancels;
        std::int64_t output = 0;
        for (std::size_t i = 0; i < plan.transformed_winners.size(); ++i) {
            const auto& winner = plan.transformed_winners[i];
            if (winner.cancel < 0) continue;
            indices[output] = static_cast<std::int64_t>(i)/cancels;
            indices[count+output] = winner.cancel;
            indices[count*2+output] = winner.replacement;
            for (std::int64_t column = 0; column < 4; ++column) values[column*count+output] = winner.values[column];
            ++output;
        }
    });
}
int pair_plan_bind_response(void* handle, const ResponsePlanConfig* config, std::int64_t budget) noexcept {
    return checked([&] { static_cast<NativePairPlan*>(handle)->bind_response(*config, budget); });
}
int pair_plan_bind_bbo(void* handle, const BboPlanConfig* config, std::int64_t budget) noexcept {
    return checked([&] { static_cast<NativePairPlan*>(handle)->bind_bbo(*config, budget); });
}

int pair_plan_bind_bbo_frozen_math(void* handle, const BboPlanConfig* config, std::int64_t budget,
                                 const NumpyLoop* window_exp, const NumpyLoop* action_exp,
                                 const NumpyLoop* action_expm1) noexcept {
    return checked([&] {
        for (const auto* loop : {window_exp, action_exp, action_expm1})
            if (loop && (!loop->loop || loop->requires_pyapi))
                throw std::invalid_argument("exact BBO arithmetic requires GIL-free float64 loops");
        static_cast<NativePairPlan*>(handle)->bind_bbo(*config, budget, {window_exp, action_exp, action_expm1});
    });
}

int pair_plan_bind_exact_score_math(void* handle, const NumpyLoop* const* loops) noexcept {
    return checked([&] {
        auto& plan = static_cast<NativePairPlan*>(handle)->local;
        if (plan.cursor.cancel || plan.cursor.offset || !loops)
            throw std::invalid_argument("exact score arithmetic requires an unconsumed pair plan");
        for (const auto index : {0, 1, 2, 3})
            if (!loops[index] || !loops[index]->loop || loops[index]->requires_pyapi)
                throw std::invalid_argument("exact score arithmetic requires GIL-free float64 loops");
        plan.exact_score_math = loops;
    });
}
int pair_plan_bbo_info(const void* handle, std::int64_t index, std::int64_t* output) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        if (index < 0 || static_cast<std::size_t>(index) >= plan.bbos.size())
            throw std::invalid_argument("native BBO index outside pair plan");
        const auto& state = *plan.bbos[index];
        const std::int64_t values[] = {state.graph.count, state.positive, state.rejected, state.sources,
            state.geometry.traversals, state.geometry.hits, state.retained(), state.p.events};
        std::copy_n(values, 8, output);
    });
}
int pair_plan_bbo_work(const void* handle, std::int64_t index, std::int64_t* output) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        if (index < 0 || static_cast<std::size_t>(index) >= plan.bbos.size())
            throw std::invalid_argument("native BBO index outside pair plan");
        std::copy_n(plan.bbos[index]->work,8,output);
        output[8] = plan.profile_components;
    });
}
int pair_plan_bbo_best(const void* handle, std::int64_t index, double* output) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        if (index < 0 || static_cast<std::size_t>(index) >= plan.bbos.size())
            throw std::invalid_argument("native BBO index outside pair plan");
        const auto& state = *plan.bbos[index];
        std::copy(state.best.begin(), state.best.end(), output);
    });
}
int pair_plan_bbo_graph(const void* handle, std::int64_t index, std::int64_t offset, std::int64_t bound,
                         std::int64_t* integers, double* values) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        if (index < 0 || static_cast<std::size_t>(index) >= plan.bbos.size() || offset < 0 || bound < 0)
            throw std::invalid_argument("invalid native BBO graph export");
        auto& graph = plan.bbos[index]->graph;
        const auto count = std::min(bound, std::max<std::int64_t>(graph.count-offset, 0));
        copy_bbo_graph(graph,plan.local.cursor.p,offset,count,count,integers,values);
    });
}
int pair_plan_bbo_graph_into(const void* handle, std::int64_t index, std::int64_t offset, std::int64_t bound,
                            std::int64_t stride, std::int64_t* integers, double* values) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        if (index < 0 || static_cast<std::size_t>(index) >= plan.bbos.size() || offset < 0 || bound < 0 || stride < bound)
            throw std::invalid_argument("invalid native BBO strided graph export");
        auto& graph = plan.bbos[index]->graph;
        const auto count = std::min(bound,std::max<std::int64_t>(graph.count-offset,0));
        copy_bbo_graph(graph,plan.local.cursor.p,offset,count,stride,integers,values);
    });
}
int pair_plan_seal_bbo_graphs(void* handle) noexcept {
    return checked([&] {
        auto& plan = *static_cast<NativePairPlan*>(handle);
        if (plan.local.cursor.cancel < plan.local.cursor.stop)
            throw std::invalid_argument("native BBO graph sealing requires a complete pair plan");
        for (auto& state : plan.bbos) state->graph.seal();
    });
}
int pair_plan_release_bbo_graph(void* handle, std::int64_t index) noexcept {
    return checked([&] {
        auto& plan = *static_cast<NativePairPlan*>(handle);
        if (index < 0 || static_cast<std::size_t>(index) >= plan.bbos.size()
            || !plan.bbos[index]->graph.slots.empty())
            throw std::invalid_argument("native BBO graph release requires a sealed graph");
        plan.bbos[index]->graph.release_edges();
    });
}
std::int64_t pair_plan_response_count(const void* handle) noexcept {
    const auto& winners = static_cast<const NativePairPlan*>(handle)->response_winners;
    return std::count_if(winners.begin(), winners.end(), [](const auto& winner) { return winner.local.cancel >= 0; });
}
int pair_plan_response_export(const void* handle, std::int64_t* indices, double* values,
                              std::int64_t* counters) noexcept {
    return checked([&] {
        const auto& plan = *static_cast<const NativePairPlan*>(handle);
        const auto count = pair_plan_response_count(handle), cancels = plan.local.cursor.p.cancels;
        std::int64_t output = 0;
        for (std::size_t i = 0; i < plan.response_winners.size(); ++i) {
            const auto& winner = plan.response_winners[i];
            if (winner.local.cancel < 0) continue;
            const std::int64_t row[] = {static_cast<std::int64_t>(i)/cancels, winner.local.cancel,
                winner.local.replacement, winner.kind, winner.shock_sequence, winner.action_timestamp};
            for (std::int64_t column = 0; column < 6; ++column) indices[column*count+output] = row[column];
            for (std::int64_t column = 0; column < 4; ++column) values[column*count+output] = winner.local.values[column];
            ++output;
        }
        std::copy_n(plan.response_counters, 3, counters);
    });
}
std::int64_t pair_bbo_graph_size() noexcept { return sizeof(BboGraph); }
std::int64_t pair_bbo_graph_packed_slot_width() noexcept { return BboGraph::packed_slots; }

int pair_bbo_graph_rehash(BboGraph* graph) noexcept {
    return checked([&] {
        graph->validate();
        graph->clear_slots();
        for (std::int64_t row = 0; row < graph->count; ++row) {
            const auto hash = bbo_edge_hash(graph->at(0, row), graph->at(1, row), graph->at(2, row));
            auto slot = hash & static_cast<std::uint64_t>(graph->slot_count-1);
            while (graph->slot_value(slot) >= 0) slot = (slot+1)&(graph->slot_count-1);
            graph->set_slot(slot, row, hash);
        }
    });
}

int pair_bbo_graph_edges(BboGraph* graph, std::int64_t rows, std::int64_t source_offset,
                         const std::int64_t* const* input, const double* scores,
                         const std::int64_t* ordinals) noexcept {
    return checked([&] {
        graph->validate();
        for (std::int64_t row = 0; row < rows; ++row)
            graph->put(input[0][row], input[1][row], input[2][row], scores[row],
                input[3][row], input[4][row], input[5][row], input[6][row], input[7][row],
                source_offset+(ordinals ? ordinals[row] : row));
    });
}

void bbo_flush_event(BboGraph& graph, std::int64_t event, std::int64_t used,
                     const std::int64_t* const* input, const std::uint8_t* buy,
                     std::int64_t* const* work, const double* scores, std::uint8_t* present) {
    for (std::int64_t i = 0; i < used; ++i) {
        const auto row = work[2][i], original = work[0][row], source = input[4][original];
        graph.put(event, buy[original] ? 0 : 1, input[5][source], scores[row],
            input[6][original], input[7][original], input[8][source],
            input[9][original], input[10][original], work[1][row]);
        present[row] = 0;
    }
}

int pair_bbo_graph_flush(BboGraph* graph, std::int64_t event, std::int64_t used,
                         const std::int64_t* const* input, const std::uint8_t* buy,
                         std::int64_t* const* work, const double* scores, std::uint8_t* present) noexcept {
    return checked([&] {
        graph->validate();
        bbo_flush_event(*graph, event, used, input, buy, work, scores, present);
    });
}

static int bbo_graph_ranges(BboGraph* graph, std::int64_t windows, std::int64_t limit,
                          std::int64_t source_offset, std::int64_t event_mode,
                          const std::int64_t* const* input, const double* const* values,
                          const std::uint8_t* buy, std::int64_t* const* work,
                          double* local_scores, std::uint8_t* present, std::int64_t* state,
                          const std::int64_t* live_ranks, const std::int64_t* live_positions) noexcept {
    return checked([&] {
        graph->validate();
        auto candidate = state[0], amplitude = state[1], event = state[3], used = state[4];
        std::int64_t consumed = 0, evaluated = 0;
        if (candidate < 0 || candidate > windows || amplitude < 0 || limit < 0)
            throw std::invalid_argument("invalid native BBO range cursor");
        while (candidate < windows && consumed < limit) {
            const auto window = event_mode ? input[12][candidate] : candidate;
            if (amplitude >= input[1][window]) {
                ++candidate;
                if (candidate < windows) amplitude = input[0][event_mode ? input[12][candidate] : candidate];
                continue;
            }
            const auto next_event = input[2][window];
            if (event_mode && next_event != event) {
                bbo_flush_event(*graph, event, used, input, buy, work, local_scores, present);
                used = 0; event = next_event;
            }
            const auto kernel = values[0][window];
            const auto stop = std::min(input[1][window], amplitude+limit-consumed);
            const auto ordinal_offset = source_offset+(event_mode ? input[13][window]-input[0][window] : consumed-amplitude);
            consumed += stop-amplitude;
            auto visit = [&](std::int64_t amplitude) {
                const auto score = kernel*values[1][amplitude];
                if (event_mode) {
                    const auto row = input[11][amplitude];
                    if (present[row] && !(score >= local_scores[row])) return;
                    const auto original = input[3][amplitude];
                    bool wins = !present[row] || score > local_scores[row];
                    if (!wins && score == local_scores[row]) {
                        const auto previous = work[0][row];
                        wins = std::tie(input[6][original], input[7][original], input[8][input[4][original]])
                            < std::tie(input[6][previous], input[7][previous], input[8][input[4][previous]]);
                    }
                    if (wins) {
                        if (!present[row]) { present[row] = 1; work[2][used++] = row; }
                        local_scores[row] = score; work[0][row] = original; work[1][row] = ordinal_offset+amplitude;
                    }
                } else {
                    const auto original = input[3][amplitude];
                    const auto source = input[4][original];
                    graph->put(next_event, buy[original] ? 0 : 1, input[5][source], score,
                        input[6][original], input[7][original], input[8][source],
                        input[9][original], input[10][original], ordinal_offset+amplitude);
                }
            };
            if (live_ranks) {
                const auto first = live_ranks[amplitude], last = live_ranks[stop];
                evaluated += last-first;
                if (last-first != stop-amplitude) {
                    // Original positions preserve score-tie ordinals across covered gaps.
                    for (auto i = first; i < last; ++i) visit(live_positions[i]);
                    amplitude = stop;
                    continue;
                }
            }
            for (; amplitude < stop; ++amplitude) visit(amplitude);
        }
        state[0] = candidate; state[1] = amplitude; state[2] = consumed; state[3] = event; state[4] = used;
        if (live_ranks) state[5] = consumed-evaluated;
    });
}

int pair_bbo_graph_ranges(BboGraph* graph, std::int64_t windows, std::int64_t limit,
                          std::int64_t source_offset, std::int64_t event_mode,
                          const std::int64_t* const* input, const double* const* values,
                          const std::uint8_t* buy, std::int64_t* const* work,
                          double* local_scores, std::uint8_t* present, std::int64_t* state) noexcept {
    return bbo_graph_ranges(graph, windows, limit, source_offset, event_mode, input, values,
                            buy, work, local_scores, present, state, nullptr, nullptr);
}

int pair_bbo_graph_covered_ranges_v3(BboGraph* graph, std::int64_t windows, std::int64_t limit,
                          std::int64_t source_offset, std::int64_t event_mode,
                          const std::int64_t* const* input, const double* const* values,
                          const std::uint8_t* buy, std::int64_t* const* work,
                          double* local_scores, std::uint8_t* present, std::int64_t* state,
                          const std::int64_t* live_ranks, const std::int64_t* live_positions) noexcept {
    return bbo_graph_ranges(graph, windows, limit, source_offset, event_mode, input, values,
                            buy, work, local_scores, present, state, live_ranks, live_positions);
}

static std::int64_t bbo_first_product_over(const double* values, double kernel, double cutoff,
                                          std::int64_t first, std::int64_t last) {
    if (first == last || !(kernel * values[first] <= cutoff)) return first;
    if (kernel * values[last - 1] <= cutoff) return last;
    ++first;
    --last;
    while (first < last) {
        const auto middle = first + (last - first) / 2;
        if (kernel * values[middle] <= cutoff) first = middle + 1;
        else last = middle;
    }
    return first;
}

int pair_bbo_product_ranges(std::int64_t value_count, std::int64_t offset_count, std::int64_t query_count,
                            double penalty, const double* values, const std::int64_t* offsets,
                            const std::int64_t* groups, const double* kernels,
                            std::int64_t* starts, std::int64_t* stops, std::int64_t* counts) noexcept {
    return checked([&] {
        std::int64_t positive = 0, rejected = 0;
        for (std::int64_t i = 0; i < query_count; ++i) {
            const auto group = groups[i];
            if (group < 0 || group >= offset_count - 1)
                throw std::invalid_argument("BBO product group is outside the amplitude axis");
            const auto first = offsets[group], last = offsets[group + 1];
            if (first < 0 || first > last || last > value_count)
                throw std::invalid_argument("BBO product offsets are outside the amplitude array");
            starts[i] = stops[i] = last;
            const auto kernel = kernels[i];
            if (!std::isfinite(kernel) || kernel <= 0.0) continue;
            const auto begin = bbo_first_product_over(values, kernel, 0.0, first, last);
            const auto accepted = penalty == 0.0 ? begin :
                bbo_first_product_over(values, kernel, penalty, begin, last);
            positive += last - begin;
            rejected += accepted - begin;
            starts[i] = accepted;
        }
        counts[0] = positive;
        counts[1] = rejected;
    });
}

int pair_bbo_connected_components(std::int64_t edges, std::int64_t left_count, std::int64_t right_count,
                                  const std::int64_t* rows, const std::int64_t* columns,
                                  std::int64_t* labels, std::int64_t* count) noexcept {
    return checked([&] {
        if (edges < 0 || left_count < 0 || right_count < 0 ||
            left_count > std::numeric_limits<std::int64_t>::max() - right_count)
            throw std::invalid_argument("invalid BBO component axes");
        const auto nodes = left_count + right_count;
        std::iota(labels, labels + nodes, std::int64_t{0});
        auto remaining = nodes;
        for (std::int64_t edge = 0; edge < edges; ++edge) {
            const auto row = rows[edge], column = columns[edge];
            if (row < 0 || row >= left_count || column < 0 || column >= right_count)
                throw std::invalid_argument("BBO component edge is outside its axes");
            if (remaining <= 1) continue;
            const auto left = component_root(labels, row, nodes);
            const auto right = component_root(labels, left_count + column, nodes);
            if (left != right) {
                labels[std::max(left, right)] = std::min(left, right);
                --remaining;
            }
        }
        // Label components by their first node, as in the reference graph traversal.
        for (std::int64_t node = 0; node < nodes; ++node)
            labels[node] = component_root(labels, node, nodes);
        *count = 0;
        for (std::int64_t node = 0; node < nodes; ++node) {
            const auto root = labels[node];
            labels[node] = root == node ? (*count)++ : labels[root];
        }
    });
}

int pair_bbo_single_side_nodes(std::int64_t edges, std::int64_t events, std::int64_t order_budget,
                              const std::int64_t* const* graph, const std::int64_t* ts,
                              const std::int64_t* seq, std::int64_t* left, std::int64_t* right,
                              std::int64_t* accepted) noexcept {
    return checked([&] {
        *accepted = 0;
        if (edges <= 0 || events <= 0 || order_budget <= 0)
            throw std::invalid_argument("invalid BBO graph dimensions");
        const auto side = graph[1][0];
        if ((side != 0 && side != 1) ||
            !std::all_of(graph[1], graph[1] + edges, [side](auto value) { return side == value; }))
            return;

        std::vector<std::int64_t> event_rank(events, -1), event_ids;
        std::unordered_map<std::int64_t, std::int64_t> order_codes;
        std::vector<std::int64_t> first_action;
        const auto action = [&](auto edge) {
            return std::tie(graph[3][edge], graph[4][edge], graph[5][edge]);
        };
        for (std::int64_t edge = 0; edge < edges; ++edge) {
            const auto event = graph[0][edge], order = graph[2][edge];
            if (event < 0 || event >= events)
                throw std::invalid_argument("BBO graph event is outside its axis");
            if (event_rank[event] < 0) {
                event_ids.push_back(event);
                event_rank[event] = 0;
            }
            const auto [position, inserted] = order_codes.try_emplace(order, std::ssize(first_action));
            if (inserted) {
                if (std::ssize(first_action) == order_budget) return;
                first_action.push_back(edge);
            } else {
                auto& first = first_action[position->second];
                if (action(edge) < action(first)) first = edge;
            }
            right[edge] = position->second;
        }
        const auto event_key = [&](auto event) { return std::tie(ts[event], seq[event]); };
        std::sort(event_ids.begin(), event_ids.end(),
            [&](auto a, auto b) { return event_key(a) < event_key(b); });
        for (std::int64_t rank = 0; rank < std::ssize(event_ids); ++rank) {
            const auto event = event_ids[rank];
            // 相同时间和序号的不同事件沿用逐边稳定排序。
            if (rank && event_key(event_ids[rank - 1]) == event_key(event)) return;
            event_rank[event] = rank;
        }
        std::vector<std::int64_t> order_ranks(first_action.size());
        std::iota(order_ranks.begin(), order_ranks.end(), std::int64_t{0});
        std::sort(order_ranks.begin(), order_ranks.end(), [&](auto a, auto b) {
            const auto x = first_action[a], y = first_action[b];
            return std::tie(graph[3][x], graph[4][x], graph[5][x], graph[2][x])
                 < std::tie(graph[3][y], graph[4][y], graph[5][y], graph[2][y]);
        });
        // 排序已结束，复用最早动作的位置数组保存新单的最终排名。
        for (std::int64_t rank = 0; rank < std::ssize(order_ranks); ++rank)
            first_action[order_ranks[rank]] = rank;
        for (std::int64_t edge = 0; edge < edges; ++edge) {
            left[edge] = event_rank[graph[0][edge]];
            right[edge] = first_action[right[edge]];
        }
        *accepted = 1;
    });
}

int pair_bbo_positive_axes(std::int64_t edges, std::int64_t left_count, std::int64_t right_count,
                           double penalty, const std::int64_t* left, const std::int64_t* right,
                           const double* scores, std::int64_t* left_ids, std::int64_t* right_ids,
                           std::int64_t* rows, std::int64_t* columns, double* weights,
                           std::int64_t* counts) noexcept {
    return checked([&] {
        if (edges < 0 || left_count < 0 || right_count < 0)
            throw std::invalid_argument("invalid BBO matching axes");
        std::vector<std::int64_t> left_rank(left_count, -1), right_rank(right_count, -1);
        std::int64_t kept = 0;
        for (std::int64_t edge = 0; edge < edges; ++edge) {
            const auto weight = scores[edge] - penalty;
            if (!std::isfinite(weight) || weight <= 0.0) continue;
            const auto row = left[edge], column = right[edge];
            if (row < 0 || row >= left_count || column < 0 || column >= right_count)
                throw std::invalid_argument("BBO matching edge is outside its axes");
            left_rank[row] = right_rank[column] = 0;
            rows[kept] = row;
            columns[kept] = column;
            weights[kept++] = weight;
        }
        // The solver expects the surviving axis ranks in ascending order and edges in source order.
        const auto number_axis = [](auto& rank, auto* ids) {
            std::int64_t count = 0;
            for (std::int64_t node = 0; node < std::ssize(rank); ++node) {
                if (rank[node] < 0) continue;
                ids[count] = node;
                rank[node] = count++;
            }
            return count;
        };
        counts[0] = number_axis(left_rank, left_ids);
        counts[1] = number_axis(right_rank, right_ids);
        counts[2] = kept;
        for (std::int64_t edge = 0; edge < kept; ++edge) {
            rows[edge] = left_rank[rows[edge]];
            columns[edge] = right_rank[columns[edge]];
        }
    });
}

int pair_bbo_graph_indexed(BboGraph* graph, std::int64_t rows, std::int64_t event,
                           const std::int64_t* winners, const double* scores, const std::int64_t* ordinals,
                           const std::int64_t* const* input, const std::uint8_t* buy) noexcept {
    return checked([&] {
        graph->validate();
        for (std::int64_t row = 0; row < rows; ++row) {
            const auto amplitude = winners[row];
            if (amplitude < 0) continue;
            const auto original = input[3][amplitude], source = input[4][original];
            graph->put(event, buy[original] ? 0 : 1, input[5][source], scores[row], input[6][original],
                input[7][original], input[8][source], input[9][original], input[10][original], ordinals[row]);
        }
    });
}

int pair_bbo_component_csr(std::int64_t edges, std::int64_t left_count, std::int64_t right_count,
                           const std::int64_t* rows, const std::int64_t* columns, const double* weights,
                           const std::int64_t* row_ranks, const std::int64_t* column_ranks,
                           std::int32_t* offsets, std::int32_t* indices, double* output) noexcept {
    return checked([&] {
        if (edges < 0 || edges >= std::numeric_limits<std::int32_t>::max()
            || left_count < 0 || right_count < 0 || right_count > std::numeric_limits<std::int32_t>::max())
            throw std::invalid_argument("BBO component CSR dimensions exceed int32");
        std::fill_n(offsets, left_count + 1, 0);
        for (std::int64_t edge = 0; edge < edges; ++edge) {
            const auto row = rows[edge];
            if (row < 0 || row >= left_count || row_ranks[row] < 0 || row_ranks[row] >= left_count)
                throw std::invalid_argument("BBO component CSR row is outside its axis");
            ++offsets[row_ranks[row] + 1];
        }
        std::partial_sum(offsets, offsets + left_count + 1, offsets);
        std::vector<std::int32_t> cursor(offsets, offsets + left_count);
        for (std::int64_t edge = 0; edge < edges; ++edge) {
            const auto column = columns[edge];
            if (column < 0 || column >= right_count || column_ranks[column] < 0 || column_ranks[column] >= right_count)
                throw std::invalid_argument("BBO component CSR column is outside its axis");
            const auto position = cursor[row_ranks[rows[edge]]]++;
            indices[position] = static_cast<std::int32_t>(column_ranks[column]);
            output[position] = weights[edge];
        }
    });
}

static int bbo_graph_side_intervals(BboGraph* direct, BboGraph* fallback, std::int32_t* slots,
                             const std::int64_t* const* grid, const std::int8_t* event_sides,
                             const std::int64_t* const* input, const double* const* values,
                             const std::int8_t* sides, std::int64_t windows, std::int64_t limit,
                             std::int64_t source_offset, std::int64_t multiply, double* bounds,
                             std::uint8_t* populations, std::int64_t* state, bool striped) noexcept {
    return checked([&] {
        fallback->validate();
        constexpr std::int64_t width = 16;
        constexpr std::int64_t stripe_width = 64;
        auto candidate = state[0], amplitude = state[1];
        std::int64_t consumed = 0, direct_count = 0;
        std::int64_t outside_directory = 0, before_interval = 0, after_interval = 0, wrong_side = 0;
        std::int64_t pruned = 0, striped_products = 0, grouped_windows = 0;
        const auto tile_position = [&](auto code, auto base) {
            return grid[5][code] + base - grid[3][code] / width;
        };
        auto write_direct = [&](auto code, auto side, auto position, auto ordinal,
                                auto event, auto event_code, auto cell, auto score) {
            auto row = static_cast<std::int64_t>(slots[cell]);
            if (row >= 0 && score < direct->scores[row]) return;
            const auto original = input[3][position], source = input[4][original];
            if (row >= 0 && score == direct->scores[row]
                && std::tie(input[6][original], input[7][original], input[8][source])
                    >= std::tie(direct->at(3, row), direct->at(4, row), direct->at(5, row))) return;
            const bool inserted = row < 0;
            if (inserted) {
                if (direct->count >= direct->capacity || direct->count > std::numeric_limits<std::int32_t>::max())
                    throw std::invalid_argument("native BBO interval storage capacity exhausted");
                row = direct->count++; slots[cell] = static_cast<std::int32_t>(row);
                direct->at(0, row) = event; direct->at(1, row) = side; direct->at(2, row) = input[5][source];
            }
            direct->scores[row] = score;
            direct->at(3, row) = input[6][original]; direct->at(4, row) = input[7][original];
            direct->at(5, row) = input[8][source]; direct->at(6, row) = input[9][original];
            direct->at(7, row) = input[10][original]; direct->at(8, row) = ordinal;
            if (bounds && (inserted || !std::isfinite(score) || score <= 0.0)) {
                const auto base = event_code / width;
                const auto tile = tile_position(code, base);
                if (!std::isfinite(score) || score <= 0.0) bounds[tile] = 0.0;
                const auto offset = grid[2][code] - grid[3][code];
                const auto first = std::max(grid[2][code], offset + base * width);
                const auto last = std::min(grid[2][code + 1], offset + (base + 1) * width);
                if (inserted && ++populations[tile] == last - first) {
                    auto lower = std::numeric_limits<double>::infinity();
                    for (auto at = first; at < last; ++at) {
                        const auto old = direct->scores[slots[at]];
                        // A cached lower bound is usable only for positive finite incumbents.
                        lower = std::isfinite(old) && old > 0.0 ? std::min(lower, old) : 0.0;
                    }
                    bounds[tile] = lower;
                }
            }
        };
        auto write = [&](auto window, auto position, auto ordinal, auto event, auto event_code) {
            const auto code = input[11][position];
            const auto side = sides[position];
            const auto score = multiply ? values[0][window]*values[1][position] : values[1][position];
            if (code >= 0 && grid[0][code] <= event && event < grid[1][code]
                    && side == event_sides[event]) {
                ++direct_count;
                const auto cell = grid[2][code] + event_code - grid[3][code];
                write_direct(code, side, position, ordinal, event, event_code, cell, score);
                return;
            }
            if (code < 0) ++outside_directory;
            else if (event < grid[0][code]) ++before_interval;
            else if (event >= grid[1][code]) ++after_interval;
            else ++wrong_side;
            const auto original = input[3][position], source = input[4][original];
            fallback->put(event, side, input[5][source], score, input[6][original], input[7][original],
                input[8][source], input[9][original], input[10][original], ordinal);
        };
        while (candidate < windows && consumed < limit) {
            if (amplitude >= input[1][candidate]) {
                ++candidate;
                if (candidate < windows) amplitude = input[0][candidate];
                continue;
            }
            const auto event = input[2][candidate];
            const auto event_code = grid[4][event];
            const auto last_amplitude = input[1][candidate];
            if ((bounds || striped) && multiply && amplitude == input[0][candidate]
                    && std::isfinite(values[0][candidate]) && values[0][candidate] > 0.0) {
                const auto base = event_code / width;
                const auto event_side = event_sides[event];
                std::array<std::int64_t, stripe_width> ordinal_offsets;
                const auto group_width = striped ? stripe_width : width;
                auto group_stop = candidate, products = std::int64_t{0};
                auto first_amplitude = last_amplitude, latest_start = std::int64_t{0};
                auto previous_code = event_code - 1;
                double kernel_max = 0.0;
                while (group_stop < windows && group_stop - candidate < group_width) {
                    const auto start = input[0][group_stop];
                    const auto next_event = input[2][group_stop], next_code = grid[4][next_event];
                    const auto kernel = values[0][group_stop];
                    if (input[1][group_stop] != last_amplitude || start == last_amplitude
                            || next_code <= previous_code || (bounds && next_code / width != base)
                            || event_sides[next_event] != event_side || !(std::isfinite(kernel) && kernel > 0.0)
                            || last_amplitude - start > limit - consumed - products)
                        break;
                    ordinal_offsets[group_stop - candidate] = source_offset + consumed + products - start;
                    products += last_amplitude - start;
                    first_amplitude = std::min(first_amplitude, start);
                    latest_start = std::max(latest_start, start);
                    kernel_max = std::max(kernel_max, kernel);
                    previous_code = next_code;
                    ++group_stop;
                }
                if (group_stop - candidate >= (striped ? 4 : 2)) {
                    grouped_windows += group_stop - candidate;
                    const auto last_event = input[2][group_stop - 1];
                    for (auto position = first_amplitude; position < last_amplitude; ++position) {
                        const auto code = input[11][position];
                        const auto value = values[1][position];
                        const bool covers_group = code >= 0 && sides[position] == event_side
                            && grid[0][code] <= event && last_event < grid[1][code];
                        const auto cell_offset = striped && covers_group ? grid[2][code] - grid[3][code] : 0;
                        const bool prune = bounds && covers_group
                            && std::isfinite(value) && value > 0.0
                            && bounds[tile_position(code, base)] > kernel_max * value;
                        if (prune && position >= latest_start) {
                            pruned += group_stop - candidate;
                            direct_count += group_stop - candidate;
                            continue;
                        }
                        for (auto window = candidate; window < group_stop; ++window) {
                            if (position < input[0][window]) continue;
                            if (prune) {
                                ++pruned;
                                ++direct_count;
                                continue;
                            }
                            const auto next_event = input[2][window];
                            const auto ordinal = ordinal_offsets[window - candidate] + position;
                            const auto next_code = grid[4][next_event];
                            if (striped && covers_group) {
                                // Distinct events keep each graph key in its original amplitude order.
                                ++direct_count;
                                ++striped_products;
                                write_direct(code, event_side, position, ordinal,
                                    next_event, next_code, cell_offset + next_code, values[0][window] * value);
                            } else {
                                write(window, position, ordinal, next_event, next_code);
                            }
                        }
                    }
                    consumed += products;
                    candidate = group_stop;
                    if (candidate < windows) amplitude = input[0][candidate];
                    continue;
                }
            }
            const auto stop = std::min(last_amplitude, amplitude+limit-consumed);
            const auto ordinal_offset = source_offset+consumed-amplitude;
            consumed += stop-amplitude;
            for (; amplitude < stop; ++amplitude) {
                write(candidate, amplitude, ordinal_offset+amplitude, event, event_code);
            }
        }
        state[0] = candidate; state[1] = amplitude; state[2] = consumed; state[3] = direct_count;
        state[4] = outside_directory; state[5] = before_interval; state[6] = after_interval; state[7] = wrong_side;
        state[8] = striped ? striped_products : pruned;
        state[9] = grouped_windows;
    });
}

int pair_bbo_graph_side_intervals(BboGraph* direct, BboGraph* fallback, std::int32_t* slots,
                             const std::int64_t* const* grid, const std::int8_t* event_sides,
                             const std::int64_t* const* input, const double* const* values,
                             const std::int8_t* sides, std::int64_t windows, std::int64_t limit,
                             std::int64_t source_offset, std::int64_t multiply, double* bounds,
                             std::uint8_t* populations, std::int64_t* state) noexcept {
    return bbo_graph_side_intervals(direct, fallback, slots, grid, event_sides, input, values,
        sides, windows, limit, source_offset, multiply, bounds, populations, state, false);
}

int pair_bbo_graph_striped_side_intervals(BboGraph* direct, BboGraph* fallback, std::int32_t* slots,
                             const std::int64_t* const* grid, const std::int8_t* event_sides,
                             const std::int64_t* const* input, const double* const* values,
                             const std::int8_t* sides, std::int64_t windows, std::int64_t limit,
                             std::int64_t source_offset, std::int64_t multiply,
                             std::int64_t* state) noexcept {
    return bbo_graph_side_intervals(direct, fallback, slots, grid, event_sides, input, values,
        sides, windows, limit, source_offset, multiply, nullptr, nullptr, state, true);
}
std::int64_t pair_response_index_config_size() noexcept { return sizeof(ResponseIndexConfig); }
std::int64_t pair_response_strength_size() noexcept { return sizeof(StrengthColumn); }

int pair_response_index_create(const ResponseIndexConfig* config, void** output) noexcept {
    return checked([&] {
        *output = nullptr;
        const auto& p = *config;
        if (p.events < 0 || p.rules < 0 || p.blocks < 0 || p.levels < 0 || p.block_size <= 0
            || (p.index_width != 4 && p.index_width != 8) || p.lookback < 0 || p.cache_budget < 0
            || !(std::isfinite(p.wall_scale) && p.wall_scale > 0 && std::isfinite(p.event_scale) && p.event_scale > 0
                && std::isfinite(p.power) && p.power > 0))
            throw std::invalid_argument("invalid native response index configuration");
        if (p.blocks != (p.events+p.block_size-1)/p.block_size)
            throw std::invalid_argument("native response block count differs from event axis");
        *output = new ResponseIndex(p);
    });
}
void pair_response_index_destroy(void* handle) noexcept { delete static_cast<ResponseIndex*>(handle); }
std::int64_t pair_response_index_retained(const void* handle) noexcept {
    return static_cast<const ResponseIndex*>(handle)->retained();
}

int pair_response_index_query(void* handle, std::int64_t rows, std::int64_t rules,
                              const std::int64_t* const* input, const std::int8_t* sides,
                              const std::uint8_t* active, const std::int64_t* rule_positions,
                              std::int64_t* bounds, double* raw, std::int64_t* winners,
                              std::int64_t* shock_sequences, std::int64_t* counters) noexcept {
    return checked([&] {
        auto& index = *static_cast<ResponseIndex*>(handle);
        const auto& p = index.p;
        if (rows < 0 || rules < 0) throw std::invalid_argument("invalid response query dimensions");
        std::fill(counters, counters+3, 0);
        for (std::int64_t rule = 0; rule < rules; ++rule)
            if (rule_positions[rule] < 0 || rule_positions[rule] >= p.rules)
                throw std::invalid_argument("response query rule outside index");
        for (std::int64_t row = 0; row < rows; ++row) {
            const auto ts = input[0][row], seq = input[1][row];
            const auto [left, right] = index.bounds(ts, seq);
            bounds[row] = left; bounds[rows+row] = right;
            if (sides[row] < 0 || sides[row] > 1) throw std::invalid_argument("invalid response query side");
            for (std::int64_t selected = 0; selected < rules; ++selected) {
                const auto at = selected*rows+row, rule = rule_positions[selected];
                std::int64_t winner = -1;
                double score = 0;
                if (active[row]) {
                    const auto hit = index.query_rule(left, right, ts, seq, sides[row], rule,
                        input[2][row], input[3][row], counters);
                    winner = hit.first; score = hit.second;
                }
                winners[at] = winner; raw[at] = score;
                shock_sequences[at] = winner >= 0 ? p.sequences[winner] : -1;
            }
        }
    });
}

int pair_score_many_production(std::int64_t rows, std::int64_t count, const Signature* signatures,
                    const double* const* inputs, const std::int8_t* lanes,
                    const std::int8_t* sequences, double* output, const NumpyLoop* const* loops) noexcept {
    return checked([&] {
        if (rows < 0 || count < 0) throw std::invalid_argument("invalid production score shape");
        ProductionScoreWorkspace workspace(count, signatures);
        workspace.score(rows, inputs, lanes, sequences, output, loops);
    });
}

int pair_score_many(std::int64_t rows, std::int64_t count, const Signature* signatures,
                    const double* const* inputs, const std::int8_t* lanes,
                    const std::int8_t* sequences, double* output, std::int64_t threads) noexcept {
    return checked([&] {
        if (rows < 0 || count < 0 || threads < 1 || threads > 16)
            throw std::invalid_argument("invalid score shape or thread count");
        const auto reuse = score_reuse(count, signatures);
        // jthread 在创建后续线程失败时仍会回收已创建线程。
        std::vector<std::jthread> workers;
        for (std::int64_t t = 1; t < threads; ++t)
            workers.emplace_back(score_rows, rows * t / threads, rows * (t + 1) / threads,
                                 rows, count, signatures, inputs, lanes, sequences, reuse.data(), output);
        score_rows(0, rows / threads, rows, count, signatures, inputs, lanes, sequences, reuse.data(), output);
    });
}

int pair_local_best(std::int64_t rows, std::int64_t anchors,
                    const std::int64_t* anchor, const double* score, const double* time,
                    const std::int64_t* sequence, const std::int64_t* ids,
                    std::int64_t* winners, std::int64_t prefer_last) noexcept {
    return checked([&] {
        if (rows < 0 || anchors < 0) throw std::invalid_argument("invalid local best shape");
        std::fill(winners, winners + anchors, -1);
        for (std::int64_t row = 0; row < rows; ++row) {
            if (anchor[row] < 0 || anchor[row] >= anchors)
                throw std::invalid_argument("local best anchor outside stock");
            if (!std::isfinite(score[row])) continue;
            const auto previous = winners[anchor[row]];
            bool better = previous < 0;
            if (!better) {
                if (score[row] != score[previous]) better = score[row] > score[previous];
                else if (time[row] != time[previous]) better = time[row] < time[previous];
                else if (sequence[row] != sequence[previous]) better = sequence[row] < sequence[previous];
                else if (ids[row] != ids[previous]) better = ids[row] < ids[previous];
                else better = prefer_last != 0;
            }
            if (better) winners[anchor[row]] = row;
        }
    });
}

// 有界窗口过滤与现行 grouped-time 路径共用 cursor/offset 协议。
int pair_time_window_workload(std::int64_t order_count, const std::int64_t* submitted,
        std::int64_t cancel_count, const std::int64_t* cancelled, std::int64_t radius,
        std::int64_t* counts) noexcept {
    return checked([&] {
        if (order_count < 0 || cancel_count < 0 || radius < 0 ||
                (order_count && !submitted) || (cancel_count && (!cancelled || !counts)))
            throw std::invalid_argument("invalid pair workload clock axes");
        if (!cancel_count) return;
        if (!order_count) {
            std::fill_n(counts, cancel_count, 0);
            return;
        }
        const auto [first, last] = std::minmax_element(cancelled, cancelled + cancel_count);
        if (*first < INT64_MIN + radius || *last > INT64_MAX - radius) {
            std::fill_n(counts, cancel_count, order_count);
            return;
        }
        std::vector<std::int64_t> sorted;
        if (!std::is_sorted(submitted, submitted + order_count)) {
            sorted.assign(submitted, submitted + order_count);
            std::sort(sorted.begin(), sorted.end());
            submitted = sorted.data();
        }
        const auto end = submitted + order_count;
        const bool increasing = std::is_sorted(cancelled, cancelled + cancel_count);
        const bool decreasing = !increasing &&
            std::is_sorted(cancelled, cancelled + cancel_count, std::greater<std::int64_t>{});
        auto left = submitted, right = submitted;
        for (std::int64_t step = 0; step < cancel_count; ++step) {
            const auto i = decreasing ? cancel_count - 1 - step : step;
            const auto lower = cancelled[i] - radius, upper = cancelled[i] + radius;
            if (increasing || decreasing) {
                while (left != end && *left < lower) ++left;
                right = std::max(left, right);
                while (right != end && *right <= upper) ++right;
            } else {
                left = std::lower_bound(submitted, end, lower);
                right = std::upper_bound(left, end, upper);
            }
            counts[i] = right - left;
        }
    });
}

int pair_filter_window(std::int64_t groups, const std::int64_t* starts,
                       const std::int64_t* stops, const std::int64_t* axis,
                       const std::int64_t* positions, const std::int64_t* old_positions,
                       const std::int64_t* ids, const std::int64_t* sequence,
                       const std::int64_t* timestamps, const double* quantity,
                       const double* cancelled, const double* residual,
                       std::int64_t cursor, std::int64_t offset, double limit,
                       std::int64_t bound, std::int64_t* left, std::int64_t* right,
                       std::int64_t* state) noexcept {
    return checked([&] {
        std::int64_t count = 0, scanned = 0, basic = 0, unknown = 0, distant = 0;
        if (groups < 0 || cursor < 0 || cursor > groups || bound < 1)
            throw std::invalid_argument("invalid window cursor or shape");
        while (cursor < groups && scanned < bound) {
            offset = std::max(offset, starts[cursor]);
            if (offset >= stops[cursor]) { ++cursor; offset = 0; continue; }
            const auto cancel = positions[cursor], old = old_positions[cancel], replacement = axis[offset++];
            ++scanned;
            if (ids[replacement] == ids[old] || sequence[replacement] <= sequence[old]
                || timestamps[replacement] < timestamps[old]) { ++basic; continue; }
            const auto qty = quantity[replacement], a = cancelled[cancel], b = residual[cancel];
            const bool va = std::isfinite(a) && a > 0, vb = std::isfinite(b) && b > 0;
            if (!(std::isfinite(qty) && qty > 0 && (va || vb))) { ++unknown; continue; }
            if (!((va && std::max(qty, a) <= std::min(qty, a) * limit)
                  || (vb && std::max(qty, b) <= std::min(qty, b) * limit))) { ++distant; continue; }
            left[count] = cancel; right[count++] = replacement;
        }
        state[0] = count; state[1] = cursor; state[2] = offset;
        state[3] = basic; state[4] = unknown; state[5] = distant;
    });
}

int pair_bbo_support(std::int64_t rows, std::int64_t events, std::int64_t groups, std::int64_t variants,
                     const std::int64_t* edge, const std::int64_t* event,
                     const std::int64_t* const* event_i, const double* const* event_f,
                     const std::uint8_t* changed, const std::int64_t* const* action_i,
                     const double* const* action_f, const std::uint8_t* buy,
                     std::int64_t own, double theta_wall, double theta_events, double power,
                     const BboVariant* state, std::int64_t* positive, std::int64_t* eligible) noexcept {
    return checked([&] {
        std::fill(positive, positive + variants, 0);
        *eligible = 0;
        for (std::int64_t i = 0; i < rows; ++i) {
            const auto group = edge[i], position = event[i];
            if (static_cast<std::uint64_t>(group) >= static_cast<std::uint64_t>(groups)
                || static_cast<std::uint64_t>(position) >= static_cast<std::uint64_t>(events))
                throw std::invalid_argument("native BBO window positions are outside their axes");
            const bool buying = buy[group] != 0;
            const auto value = bbo_response_exponent(buying, own != 0, action_f[0][group], action_f[1][group],
                action_i[0][group], action_i[1][group], action_f[2][group], action_i[2][group], action_i[3][group],
                event_i[0][position], event_i[1][position], event_f[0][position], event_f[1][position],
                changed[position] != 0, theta_wall, theta_events, power);
            if (!value.first) continue;
            ++*eligible;
            const bool chase = (buying ? 1 : -1) * event_f[2][position] > 0;
            const auto kernel = event_f[3][position]*std::exp(value.second);
            for (std::int64_t v = 0; v < variants; ++v) {
                const auto& amplitude = chase ? state[v].aggressive : state[v].retreat;
                const double response = kernel * amplitude.maximum[group];
                auto& best = state[v].best[(buying ? 0 : events) + position];
                if (std::isfinite(response) && response > 0 && response > best) best = response;
                if (!std::isfinite(kernel) || kernel <= 0) continue;
                const auto begin = amplitude.offsets[group], end = amplitude.offsets[group + 1];
                if (kernel * amplitude.minimum[group] > 0) positive[v] += end - begin;
                else {
                    if (end > amplitude.value_count)
                        throw std::runtime_error("compact BBO amplitude needs an observable underflow expansion");
                    for (auto cell = begin; cell < end; ++cell)
                        if (kernel * amplitude.values[cell] > 0) ++positive[v];
                }
            }
        }
    });
}

int pair_gate_many_production(std::int64_t rows, const double* const* input, const std::int8_t* side,
                   const std::int8_t* old_kind, const std::int8_t* new_kind,
                   double quantity_fraction, double price_limit, double* output,
                   std::uint32_t* flags, const NumpyLoop* const* loops) noexcept {
    return checked([&] {
        if (rows < 0) throw std::invalid_argument("invalid production gate shape");
        std::vector<double> values;
        std::vector<std::int64_t> selected;
        values.reserve(rows); selected.reserve(rows);
        for (std::int64_t row = 0; row < rows; ++row) {
            const double fields[7] = {input[0][row], input[1][row], input[2][row],
                input[3][row], input[4][row], input[5][row], input[6][row]};
            const auto result = gate_one(fields, side[row], old_kind[row], new_kind[row], quantity_fraction, price_limit, false);
            for (std::int64_t component = 0; component < 5; ++component)
                output[component*rows+row] = result.values[component];
            flags[row] = result.flags;
            if (result.flags & (1U << 1)) { selected.push_back(row); values.push_back(result.values[1]); }
        }
        numpy_unary(*loops[1], values);
        for (std::size_t i = 0; i < selected.size(); ++i) output[rows+selected[i]] = std::abs(values[i]);
        selected.clear(); values.clear();
        for (std::int64_t row = 0; row < rows; ++row)
            if (flags[row] & (1U << 9)) { selected.push_back(row); values.push_back(-output[4*rows+row]); }
        for (auto& value : values) value = std::exp(value);
        for (std::size_t i = 0; i < selected.size(); ++i)
            output[3*rows+selected[i]] = std::max(values[i], std::numeric_limits<double>::denorm_min());
    });
}

int pair_gate_many(std::int64_t rows, const double* const* input, const std::int8_t* side,
                   const std::int8_t* old_kind, const std::int8_t* new_kind,
                   double quantity_fraction, double price_limit, double* output,
                   std::uint32_t* flags) noexcept {
    return checked([&] {
        for (std::int64_t row = 0; row < rows; ++row) {
            const double values[7] = {input[0][row], input[1][row], input[2][row],
                input[3][row], input[4][row], input[5][row], input[6][row]};
            const auto result = gate_one(values, side[row], old_kind[row], new_kind[row], quantity_fraction, price_limit);
            for (std::int64_t component = 0; component < 5; ++component)
                output[component*rows+row] = result.values[component];
            flags[row] = result.flags;
        }
    });
}

int pair_range_top_two(std::int64_t rows, std::int64_t points, const std::int64_t* starts,
                        const std::int64_t* stops, const double* priorities, std::int64_t budget,
                        std::int64_t* first, std::int64_t* second) noexcept {
    return checked([&] {
        struct Node {
            double first_priority = -std::numeric_limits<double>::infinity();
            double second_priority = -std::numeric_limits<double>::infinity();
            std::int64_t first = -1, second = -1;
        };
        std::int64_t size = 1;
        if (rows < 0 || points < 0) throw std::invalid_argument("invalid F42 interval axes");
        while (size < points) {
            if (size > std::numeric_limits<std::int64_t>::max()/2)
                throw std::length_error("F42 interval tree exceeds integer range");
            size *= 2;
        }
        if (static_cast<__int128>(size)*2*sizeof(Node)+static_cast<__int128>(points)*16
            +static_cast<__int128>(rows)*24 > budget)
            throw std::length_error("F42 interval tree exceeds configured workspace");
        std::vector<Node> tree(size*2);
        const auto insert = [&](std::int64_t node, double priority, std::int64_t edge) {
            auto& state = tree[node];
            if (edge < 0 || !std::isfinite(priority) || edge == state.first) return;
            if (priority > state.first_priority || (priority == state.first_priority
                && (state.first < 0 || edge < state.first))) {
                state.second_priority = state.first_priority; state.second = state.first;
                state.first_priority = priority; state.first = edge;
            } else if (edge != state.second && (priority > state.second_priority || (priority == state.second_priority
                && (state.second < 0 || edge < state.second)))) {
                state.second_priority = priority; state.second = edge;
            }
        };
        for (std::int64_t edge = 0; edge < rows; ++edge) {
            if (starts[edge] < 0 || stops[edge] > points)
                throw std::invalid_argument("F42 interval outside point axis");
            if (!std::isfinite(priorities[edge]) || starts[edge] >= stops[edge]) continue;
            auto left = starts[edge]+size, right = stops[edge]+size;
            while (left < right) {
                if (left & 1) insert(left++, priorities[edge], edge);
                if (right & 1) insert(--right, priorities[edge], edge);
                left /= 2; right /= 2;
            }
        }
        for (std::int64_t node = 1; node < size; ++node)
            for (const auto child : {node*2, node*2+1}) {
                insert(child, tree[node].first_priority, tree[node].first);
                insert(child, tree[node].second_priority, tree[node].second);
            }
        for (std::int64_t point = 0; point < points; ++point) {
            first[point] = tree[size+point].first;
            second[point] = tree[size+point].second;
        }
    });
}

int pair_f40_candidates(std::int64_t episodes, std::int64_t orders, std::int64_t count,
                        std::int64_t episode, std::int64_t order,
                        const std::int64_t* const* integers, const double* const* values,
                        const double* p, std::int64_t linear_pruning, std::int64_t best_only,
                        std::int64_t* out_episode, std::int64_t* out_order,
                        double* weights, std::int64_t* stats) noexcept {
    return checked([&] {
        if (episodes < 0 || orders < 0 || count < 0 || episode < 0 || order < 0)
            throw std::invalid_argument("invalid F40 candidate axes");
        std::int64_t retained = 0, full = 0, previous = -1;
        double lower_bound = -std::numeric_limits<double>::infinity();
        const bool bounded = std::isfinite(p[3]) || std::isfinite(p[4]);
        for (std::int64_t cell = 0; cell < count; ++cell) {
            while (episode < episodes && order >= integers[1][episode]) {
                ++episode;
                if (episode < episodes) order = integers[0][episode];
            }
            if (episode >= episodes || order >= orders)
                throw std::invalid_argument("F40 candidate cursor outside input axes");
            if (episode != previous) {
                lower_bound = -std::numeric_limits<double>::infinity();
                previous = episode;
            }
            const double gap = values[0][order] - static_cast<double>(integers[2][episode]);
            const double price = values[1][order], qty = values[2][order];
            const double ep_price = values[4][episode], consumed = values[5][episode];
            const double distance = std::abs(price - ep_price) / p[0];
            const bool eligible = std::isfinite(gap) && gap > 0 && gap <= p[1]
                && std::isfinite(price) && std::isfinite(qty) && std::isfinite(values[3][order])
                && std::isfinite(ep_price) && std::isfinite(consumed) && consumed > 0
                && distance <= p[2];
            if (eligible) {
                ++full;
                const double ratio = qty / consumed;
                if (!bounded || (distance <= p[3] && ratio >= p[5] && ratio <= p[4])) {
                    const double wall = static_cast<double>(integers[3][order] - integers[4][episode]) / 1e9;
                    const double base = -0.5 * weighted(wall / p[6], p[10])
                        -0.5 * weighted(gap / p[7], p[10]) - distance / p[8];
                    if (!(linear_pruning && (base < p[11] || (best_only && base < lower_bound)))) {
                        const double score = base - std::abs(std::log(ratio)) / p[9];
                        out_episode[retained] = episode;
                        out_order[retained] = order;
                        weights[retained++] = std::exp(score / 3.0);
                        if (linear_pruning && best_only && ratio > 0 && std::isfinite(score))
                            lower_bound = std::max(lower_bound, score - 1e-10 * std::max(1.0, std::abs(score)));
                    }
                }
            }
            ++order;
        }
        stats[0] = retained;
        stats[1] = full;
    });
}

/* Rectangular LAPJVsp follows formal_sparse_assignment.py and SciPy 1.18.0.
Copyright (c) 2001-2002 Enthought, Inc. 2003, SciPy Developers.
Copyright A. Volgenant/Amsterdam School of Economics, University of Amsterdam.
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:
1. Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its contributors
   may be used to endorse or promote products derived from this software
   without specific prior written permission.
THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
*/
int pair_sparse_assignment(std::int64_t nr, std::int64_t nc, std::int64_t edges,
                           const std::int64_t* first, const std::int64_t* columns,
                           const double* costs, std::int64_t* x) noexcept {
    return checked([&] {
        if (nr < 0 || nc <= nr || edges < 0 || first[0] != 0 || first[nr] != edges)
            throw std::invalid_argument("invalid rectangular assignment axes");
        for (std::int64_t i = 0; i < nr; ++i) {
            if (first[i] < 0 || first[i] > first[i+1] || first[i+1] > edges)
                throw std::invalid_argument("invalid assignment CSR offsets");
            std::int64_t previous = -1;
            for (auto t = first[i]; t < first[i+1]; ++t) {
                if (columns[t] <= previous || columns[t] >= nc || !std::isfinite(costs[t]) || costs[t] == 0)
                    throw std::invalid_argument("assignment requires sorted unique finite nonzero edges");
                previous = columns[t];
            }
        }
        solve_sparse_assignment(CsrAssignmentRows{first, columns, costs}, nr, nc, x);
    });
}

int pair_sparse_assignment_borrowed32(std::int64_t nr, std::int64_t nc, std::int64_t edges,
        const std::int32_t* first, const std::int32_t* columns, const double* weights,
        std::int64_t* x, std::int64_t origin, double penalty) noexcept {
    return borrowed_weight_assignment(nr, nc, edges, first, columns, weights, x, origin, penalty);
}

int pair_sparse_assignment_borrowed64(std::int64_t nr, std::int64_t nc, std::int64_t edges,
        const std::int64_t* first, const std::int64_t* columns, const double* weights,
        std::int64_t* x, std::int64_t origin, double penalty) noexcept {
    return borrowed_weight_assignment(nr, nc, edges, first, columns, weights, x, origin, penalty);
}

int pair_sparse_assignment_borrowed64_32(std::int64_t nr, std::int64_t nc, std::int64_t edges,
        const std::int64_t* first, const std::int32_t* columns, const double* weights,
        std::int64_t* x, std::int64_t origin, double penalty) noexcept {
    return borrowed_weight_assignment(nr, nc, edges, first, columns, weights, x, origin, penalty);
}

int pair_f40_assignment_certified_reverse64_32(std::int64_t nr, std::int64_t nc, std::int64_t edges,
        const std::int64_t* first, const std::int32_t* columns, const double* weights,
        std::int64_t* x, std::int64_t origin, double penalty, int* certified) noexcept {
    return borrowed_weight_assignment(nr, nc, edges, first, columns, weights, x, origin, penalty, certified);
}

int pair_f40_assignment_certified_priced64_32(std::int64_t nr, std::int64_t nc, std::int64_t edges,
        const std::int64_t* first, const std::int32_t* columns, const double* weights,
        std::int64_t* x, std::int64_t origin, double penalty, int* certified, int workers) noexcept {
    return borrowed_weight_assignment(nr, nc, edges, first, columns, weights, x, origin, penalty, certified, workers);
}

// The opening graph has already validated distinct, sorted real edges in each row.
int pair_sparse_assignment_packed(std::int64_t nr, std::int64_t real_columns, const std::int32_t* left,
    const std::int64_t* offsets, const void* edges, double penalty, std::int64_t* x) noexcept {
    return checked([&] {
        if (nr < 0 || real_columns <= 0 || real_columns > INT64_MAX - nr || !std::isfinite(penalty) || penalty < 0
                || !left || !offsets || !edges || !x) {
            throw std::invalid_argument("invalid packed assignment axes");
        }
        const PackedAssignmentRows rows{left, offsets, static_cast<const std::byte*>(edges), real_columns, penalty};
        std::int64_t inspected_edges = 0;
        if (nr >= 4096) {
            for (std::int64_t row = 0; row < nr && inspected_edges < block_edge_threshold; ++row)
                inspected_edges += offsets[left[row] + 1] - offsets[left[row]];
        }
        solve_weight_assignment(rows, nr, real_columns, inspected_edges, x);
    });
}

int pair_group_update(std::int64_t rows, std::int64_t groups, std::int64_t maximum,
                      std::int64_t ordinal, std::int64_t merge,
                      const std::int64_t* const* integers, const double* const* values,
                      std::int8_t* counts, std::int64_t* state_i, double* state_f) noexcept {
    return checked([&] {
        if (rows < 0 || groups < 0 || maximum < 1 || maximum > 127 || ordinal < 0
            || ordinal > std::numeric_limits<std::int64_t>::max()-rows)
            throw std::invalid_argument("invalid bounded group axes or ordinal");
        for (std::int64_t row = 0; row < rows; ++row) {
            const std::int64_t iv[5] = {integers[1][row], integers[2][row], integers[3][row],
                integers[4][row], integers[5][row]};
            const double fv[6] = {values[0][row], values[1][row], values[2][row],
                values[3][row], values[4][row], values[5][row]};
            update_group_candidate(integers[0][row], groups, maximum, ordinal+row, merge != 0,
                iv, fv, counts, state_i, state_f);
        }
    });
}

int pair_burst_union(std::int64_t rows, std::int64_t nodes,
                     std::int64_t* const* integers, double* const* sums,
                     std::uint8_t* const* flags, const std::int64_t* cancel,
                     const std::int64_t* replacement, const double* time,
                     const double* price) noexcept {
    return checked([&] {
        if (rows < 0 || nodes < 0) throw std::invalid_argument("invalid burst axes");
        for (std::int64_t edge = 0; edge < rows; ++edge)
            burst_union_one(nodes, integers, sums, flags, cancel[edge], replacement[edge], time[edge], price[edge]);
    });
}

int pair_response_features(std::int64_t rows, const double* const* input,
                           const std::uint8_t* buy, const std::uint8_t* market,
                           const double* p, double* values, std::uint8_t* reasons) noexcept {
    return checked([&] {
        std::fill(values, values+5*rows, missing);
        std::fill(reasons, reasons+3*rows, 0);
        for (std::int64_t i = 0; i < rows; ++i) {
            const auto t = input[0][i], e = input[1][i], q = input[2][i], r = input[3][i];
            std::uint8_t reason = 0;
            if (!std::isfinite(t)) reason = 1;
            else if (!std::isfinite(e)) reason = 2;
            else if (!std::isfinite(q)) reason = 3;
            else if (!std::isfinite(r)) reason = 4;
            else if (t < 0 || t > 3.11 || e < 0) values[i] = 0;
            else if (q <= 0 || r <= 0) reason = 5;
            else if (std::max(q, r) / std::min(q, r) - 1.0 > 0.10) values[i] = 0;
            else {
                const auto residual = std::abs(std::log(q/r));
                const auto strength = std::sqrt(std::exp(-t/p[0]) * std::exp(-e/p[1])) * std::exp(-residual/p[2]);
                values[i] = std::clamp(strength, 0.0, 1.0);
            }
            reasons[i] = reason;
            const auto directed = input[4][i], old_price = input[5][i], new_price = input[6][i], bbo = input[7][i];
            if (std::isfinite(directed)) {
                values[rows+i] = std::clamp(1.0-std::exp(-std::max(directed, 0.0)/p[3]), 0.0, 1.0);
                values[4*rows+i] = std::clamp(1.0-std::exp(-std::max(-directed, 0.0)/p[3]), 0.0, 1.0);
            } else reasons[rows+i] = 6;
            if (!std::isfinite(old_price)) reasons[2*rows+i] = 7;
            else if (!std::isfinite(bbo)) reasons[2*rows+i] = 8;
            else if (!market[i] && !std::isfinite(new_price)) reasons[2*rows+i] = 9;
            else {
                const auto sign = buy[i] ? 1 : -1;
                const auto old_m = std::exp(-std::max(sign*(bbo-old_price), 0.0)/p[4]);
                const auto new_m = market[i] ? 1.0 : std::exp(-std::max(sign*(bbo-new_price), 0.0)/p[4]);
                values[2*rows+i] = std::clamp(new_m-old_m, 0.0, 1.0);
            }
            if (reasons[rows+i] == 0 && reasons[2*rows+i] == 0)
                values[3*rows+i] = std::max(values[rows+i], values[2*rows+i]);
        }
    });
}

int pair_response_time(std::int64_t rows, const std::int64_t* const* input,
                       double wall_scale, double event_scale, double power,
                       std::int64_t boundary_start, std::int64_t boundary_end, double* output) noexcept {
    return checked([&] {
        for (std::int64_t i = 0; i < rows; ++i) {
            output[i] = response_time_value(input[0][i], input[1][i], input[2][i], input[3][i],
                wall_scale, event_scale, power, boundary_start, boundary_end);
        }
    });
}

int pair_response_profiles(std::int64_t rows, std::int64_t count, const double* const* input,
                           const double* parameters, double* output) noexcept {
    return checked([&] {
        std::vector<std::int64_t> reuse(count*3, -1);
        for (std::int64_t s = 0; s < count; ++s)
            for (std::int64_t previous = 0; previous < s; ++previous)
                for (std::int64_t component = 0; component < 3; ++component)
                    if (parameters[s*3+component] == parameters[previous*3+component])
                        reuse[s*3+component] = previous;
        std::vector<double> price_aggressive(count), price_retreat(count), shrink(count), queue_score(count);
        for (std::int64_t row = 0; row < rows; ++row) {
            const auto directed = input[0][row], old_qty = input[1][row], new_qty = input[2][row];
            const auto old_queue = input[3][row], new_queue = input[4][row];
            const double aggressive = std::isfinite(directed) ? std::max(directed, 0.0) : 0;
            const double retreat_price = std::isfinite(directed) ? std::max(-directed, 0.0) : 0;
            const double quantity = std::isfinite(old_qty) && old_qty > 0 && std::isfinite(new_qty) && new_qty >= 0
                ? std::max(old_qty-new_qty, 0.0)/old_qty : 0;
            const double queue = std::isfinite(old_queue) && old_queue > 0 && std::isfinite(new_queue) && new_queue >= 0
                ? std::max(old_queue-new_queue, 0.0)/old_queue : 0;
            for (std::int64_t s = 0; s < count; ++s) {
                const auto* p = parameters+s*3;
                if (reuse[s*3] < 0) {
                    price_aggressive[s] = response_saturation(aggressive, p[0]);
                    price_retreat[s] = response_saturation(retreat_price, p[0]);
                } else {
                    price_aggressive[s] = price_aggressive[reuse[s*3]];
                    price_retreat[s] = price_retreat[reuse[s*3]];
                }
                shrink[s] = reuse[s*3+1] < 0 ? response_saturation(quantity, p[1]) : shrink[reuse[s*3+1]];
                queue_score[s] = reuse[s*3+2] < 0 ? response_saturation(queue, p[2]) : queue_score[reuse[s*3+2]];
                output[(s*3)*rows+row] = price_aggressive[s];
                output[(s*3+1)*rows+row] = std::isnan(price_retreat[s]) || std::isnan(shrink[s])
                    ? missing : std::max(price_retreat[s], shrink[s]);
                output[(s*3+2)*rows+row] = queue_score[s];
            }
        }
    });
}

int pair_response_range(std::int64_t rows, std::int64_t events, std::int64_t rules,
                        std::int64_t blocks, std::int64_t block_size, std::int64_t index_width,
                        std::int64_t rule, const double* weighted, const void* levels,
                        const std::int64_t* left, const std::int64_t* right,
                        const std::int8_t* sides, std::int64_t* output) noexcept {
    return checked([&] {
        if (rows < 0 || events < 0 || rules < 1 || rule < 0 || rule >= rules || block_size < 1
                || (index_width != 4 && index_width != 8))
            throw std::invalid_argument("invalid production response range axes");
        ResponseIndexConfig p{};
        p.events = events; p.rules = rules; p.blocks = blocks; p.block_size = block_size;
        p.index_width = index_width; p.sparse_levels = levels; p.weighted_values = weighted;
        std::vector<StrengthColumn> strengths(rules);
        p.strengths = strengths.data();
        const ResponseIndex index(p);
        for (std::int64_t row = 0; row < rows; ++row) {
            if (left[row] < 0 || right[row] > events)
                throw std::invalid_argument("production response range outside event axis");
            output[row] = sides[row] < 0 || sides[row] > 1 ? -1 : index.range(left[row], right[row], sides[row], rule);
        }
    });
}

int pair_response_excluding(std::int64_t rows, std::int64_t events, std::int64_t rules,
                            std::int64_t rule, const double* weighted, const std::int64_t* left,
                            const std::int64_t* right, const std::int8_t* sides,
                            const std::int64_t* cancel, const std::int64_t* replacement,
                            const std::int64_t* offsets, const std::int64_t* triggers,
                            std::int64_t* output) noexcept {
    return checked([&] {
        if (rows < 0 || events < 0 || rules < 1 || rule < 0 || rule >= rules)
            throw std::invalid_argument("invalid production response exclusion axes");
        ResponseIndexConfig p{};
        p.events = events; p.rules = rules; p.weighted_values = weighted;
        p.trigger_offsets = offsets; p.trigger_ids = triggers;
        std::vector<StrengthColumn> strengths(rules);
        p.strengths = strengths.data();
        const ResponseIndex index(p);
        for (std::int64_t row = 0; row < rows; ++row) {
            if (left[row] < 0 || right[row] > events || sides[row] < 0 || sides[row] > 1)
                throw std::invalid_argument("production response exclusion outside event axis");
            output[row] = index.excluding_range(left[row], right[row], sides[row], rule, cancel[row], replacement[row]);
        }
    });
}

int pair_bbo_weighted_support(std::int64_t rows, std::int64_t events,
                              const std::int64_t* edge, const std::int64_t* event,
                              const std::uint8_t* buy, const std::uint8_t* chase,
                              const double* weighted, const BboVariant* variant,
                              std::int64_t* positive) noexcept {
    return checked([&] {
        std::int64_t count = 0;
        for (std::int64_t row = 0; row < rows; ++row) {
            const auto group = edge[row];
            const auto& amplitude = chase[row] ? variant->aggressive : variant->retreat;
            const auto start = amplitude.offsets[group], stop = amplitude.offsets[group+1];
            const double kernel = weighted[row], response = kernel*amplitude.maximum[group];
            if (std::isfinite(response) && response > 0) {
                auto& best = variant->best[(buy[group] ? 0 : events)+event[row]];
                if (response > best) best = response;
            }
            if (!std::isfinite(kernel) || kernel <= 0) continue;
            if (kernel*amplitude.minimum[group] > 0) count += stop-start;
            else {
                if (stop > amplitude.value_count)
                    throw std::invalid_argument("BBO product underflow requires uncompressed amplitudes");
                for (auto position = start; position < stop; ++position)
                    if (kernel*amplitude.values[position] > 0) ++count;
            }
        }
        positive[0] = count;
    });
}

int pair_bbo_range_query(std::int64_t rows, std::int64_t groups, std::int64_t levels,
                         std::int64_t successor_count, double penalty,
                         const std::int64_t* const* in, const double* const* values,
                         std::int64_t* winners, double* scores, std::int64_t* ordinals,
                         std::int64_t* counts) noexcept {
    return checked([&] {
        if (rows < 0 || groups < 1 || levels < 1 || (successor_count != 0 && successor_count != groups))
            throw std::invalid_argument("invalid BBO range query axes");
        const auto bound = [&](std::int64_t node) {
            const auto start = in[5][node], stop = in[6][node];
            double kernel;
            if (successor_count) {
                const auto first = in[14][start];
                kernel = first <= stop ? values[3][first] : 0.;
            } else {
                const auto level = in[12][stop-start+1];
                kernel = std::max(values[3][level*groups+start], values[3][level*groups+stop-(1LL<<level)+1]);
            }
            return kernel*values[0][node];
        };
        std::int64_t visits = 0, evaluated = 0;
        for (std::int64_t row = 0; row < rows; ++row) {
            winners[row] = -1; scores[row] = 0; ordinals[row] = 0;
            const auto root = in[0][in[13][row]];
            if (root < 0) continue;
            std::int64_t stack[64], pending = 1;
            stack[0] = root;
            double best = penalty;
            auto best_priority = std::numeric_limits<std::int64_t>::max();
            auto best_ordinal = best_priority;
            while (pending) {
                const auto node = stack[--pending];
                ++visits;
                const auto upper_bound = bound(node);
                if (upper_bound <= penalty || upper_bound < best
                        || (upper_bound == best && in[7][node] > best_priority)) continue;
                auto a = in[3][node], b = in[4][node];
                if (a >= 0) {
                    const auto a_bound = bound(a), b_bound = bound(b);
                    if (a_bound < b_bound || (a_bound == b_bound && in[7][a] > in[7][b])) std::swap(a,b);
                    if (pending > 62) throw std::length_error("BBO range stack exceeds production depth");
                    stack[pending++] = b; stack[pending++] = a;
                    continue;
                }
                for (auto position = in[1][node]; position < in[2][node]; ++position) {
                    const auto amplitude = in[8][position], group = in[9][amplitude];
                    const auto kernel = values[2][group];
                    if (kernel <= 0) continue;
                    const auto score = kernel*values[1][amplitude];
                    ++evaluated;
                    if (score <= penalty || score <= 0) continue;
                    const auto priority = in[10][group], ordinal = in[11][group]+amplitude;
                    if (score > best || (score == best && (priority < best_priority
                            || (priority == best_priority && ordinal < best_ordinal)))) {
                        best = score; best_priority = priority; best_ordinal = ordinal;
                        winners[row] = amplitude; scores[row] = score; ordinals[row] = ordinal;
                    }
                }
            }
        }
        counts[0] = visits; counts[1] = evaluated;
    });
}

}  // extern "C"

namespace {
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
template<bool FiniteColumns, bool RoundToNearest, bool ClippedSequence>
__attribute__((target("avx512f,avx512dq")))
void scan_f40_vectors(std::int64_t episode, std::int64_t& order, std::int64_t end,
    std::int64_t timestamp, double sequence, double price, double consumed,
    double minimum_quantity, double maximum_quantity, bool bounded,
    const std::int64_t* order_time, const double* const* values, const double* p,
    std::int64_t* episodes, std::int64_t* orders, double* bases, double* ratios,
    std::int64_t& retained, std::int64_t& full_count) {
    const auto lanes = _mm512_setr_epi64(0, 1, 2, 3, 4, 5, 6, 7);
    const auto episode_index = _mm512_set1_epi64(episode);
    const auto end_time = _mm512_set1_epi64(timestamp);
    const auto end_sequence = _mm512_set1_pd(sequence);
    const auto end_price = _mm512_set1_pd(price);
    const auto end_quantity = _mm512_set1_pd(consumed);
    const auto half = _mm512_set1_pd(0.5);
    const auto negative_half = _mm512_set1_pd(-0.5);
    constexpr int nonfinite = 0x99;  // Both infinities and both NaN classes.
    for (; order <= end - 8; order += 8) {
        const auto gap = _mm512_sub_pd(_mm512_loadu_pd(values[0] + order), end_sequence);
        __mmask8 selected = 0xff;
        if constexpr (!ClippedSequence) {
            selected = _mm512_cmp_pd_mask(gap, _mm512_setzero_pd(), _CMP_GT_OQ)
                & _mm512_cmp_pd_mask(gap, _mm512_set1_pd(p[1]), _CMP_LE_OQ);
            if (!selected) continue;
        }
        const auto order_price = _mm512_loadu_pd(values[1] + order);
        __m512d quantity;
        if constexpr (!FiniteColumns) {
            quantity = _mm512_loadu_pd(values[2] + order);
            const auto order_id = _mm512_loadu_pd(values[3] + order);
            selected &= ~(_mm512_fpclass_pd_mask(gap, nonfinite) |
                          _mm512_fpclass_pd_mask(order_price, nonfinite) |
                          _mm512_fpclass_pd_mask(quantity, nonfinite) |
                          _mm512_fpclass_pd_mask(order_id, nonfinite));
            if (!selected) continue;
        }
        const auto price_delta = FiniteColumns ? _mm512_sub_pd(order_price, end_price)
            : _mm512_maskz_sub_pd(selected, order_price, end_price);
        const auto absolute_delta = _mm512_abs_pd(price_delta);
        __m512d distance;
        if constexpr (FiniteColumns && RoundToNearest) {
            if (p[0] == 100.) {
                // 沪市常用的 tick 除数 100 的奇因子是 25。在该范围内，
                // 拆分倒数和时间换算同理，舍入结果与除法一致。极端值仍走除法。
                const auto safe = _mm512_cmp_pd_mask(absolute_delta, _mm512_set1_pd(0x1p900), _CMP_LE_OQ)
                    & (_mm512_cmp_pd_mask(absolute_delta, _mm512_set1_pd(0x1p-900), _CMP_GE_OQ)
                        | _mm512_cmp_pd_mask(absolute_delta, _mm512_setzero_pd(), _CMP_EQ_OQ));
                const auto normal = _mm512_maskz_mov_pd(selected & safe, absolute_delta);
                const auto low = _mm512_mul_pd(normal, _mm512_set1_pd(-0x1.eb851eb851eb8p-63));
                distance = _mm512_fmadd_pd(normal, _mm512_set1_pd(0x1.47ae147ae147bp-7), low);
                if (const auto fallback = selected & ~safe)
                    distance = _mm512_mask_div_pd(distance, fallback, absolute_delta, _mm512_set1_pd(100.));
            } else {
                distance = _mm512_maskz_div_pd(selected, absolute_delta, _mm512_set1_pd(p[0]));
            }
        } else {
            distance = _mm512_maskz_div_pd(selected, absolute_delta, _mm512_set1_pd(p[0]));
        }
        selected &= _mm512_cmp_pd_mask(distance, _mm512_set1_pd(p[2]), _CMP_LE_OQ);
        full_count += std::popcount(static_cast<unsigned int>(selected));
        if (!selected) continue;
        if constexpr (FiniteColumns) quantity = _mm512_loadu_pd(values[2] + order);
        if (bounded) {
            selected &= _mm512_cmp_pd_mask(distance, _mm512_set1_pd(p[3]), _CMP_LE_OQ)
                & _mm512_cmp_pd_mask(quantity, _mm512_set1_pd(minimum_quantity), _CMP_GE_OQ)
                & _mm512_cmp_pd_mask(quantity, _mm512_set1_pd(maximum_quantity), _CMP_LE_OQ);
            if (!selected) continue;
        }
        const auto ratio = _mm512_maskz_div_pd(selected, quantity, end_quantity);
        if (bounded) {
            selected &= _mm512_cmp_pd_mask(ratio, _mm512_set1_pd(p[5]), _CMP_GE_OQ)
                & _mm512_cmp_pd_mask(ratio, _mm512_set1_pd(p[4]), _CMP_LE_OQ);
            if (!selected) continue;
        }
        const auto elapsed = _mm512_sub_epi64(_mm512_loadu_si512(order_time + order), end_time);
        const auto elapsed_double = _mm512_maskz_cvtepi64_pd(selected, elapsed);
        __m512d wall;
        if constexpr (RoundToNearest) {
            // 整数纳秒差除以 1e9 的精确值离舍入中点至少有
            // 1/1953125 个半 ULP，其中 1953125 是 1e9 的奇因子。
            // 拆分倒数的误差（含低位乘积舍入）小于 2^-49 ULP，
            // 因而融合乘加与除法的舍入结果相同。
            const auto low = _mm512_mul_pd(elapsed_double, _mm512_set1_pd(-0x1.34674bfabb83bp-84));
            wall = _mm512_fmadd_pd(elapsed_double, _mm512_set1_pd(0x1.12e0be826d695p-30), low);
        } else {
            wall = _mm512_maskz_div_pd(selected, elapsed_double, _mm512_set1_pd(1e9));
        }
        const auto wall_term = _mm512_mul_pd(negative_half, _mm512_maskz_div_pd(selected, wall, _mm512_set1_pd(p[6])));
        const auto gap_term = _mm512_mul_pd(half, _mm512_maskz_div_pd(selected, gap, _mm512_set1_pd(p[7])));
        const auto distance_term = _mm512_maskz_div_pd(selected, distance, _mm512_set1_pd(p[8]));
        const auto score = _mm512_sub_pd(_mm512_sub_pd(wall_term, gap_term), distance_term);
        selected &= _mm512_cmp_pd_mask(score, _mm512_set1_pd(p[10]), _CMP_NLT_UQ);
        if (!selected) continue;
        const auto order_index = _mm512_add_epi64(_mm512_set1_epi64(order), lanes);
        const auto size = std::popcount(static_cast<unsigned int>(selected));
        // 稠密窗口常保留全部通道，可以直接按序写出。
        if (selected == 0xff) {
            _mm512_storeu_si512(episodes + retained, episode_index);
            _mm512_storeu_si512(orders + retained, order_index);
            _mm512_storeu_pd(bases + retained, score);
            _mm512_storeu_pd(ratios + retained, ratio);
        } else {
            // 在寄存器中压紧结果，仅写有效前缀。片段编号各通道相同。
            const auto prefix = static_cast<__mmask8>((1U << size) - 1);
            _mm512_mask_storeu_epi64(episodes + retained, prefix, episode_index);
            _mm512_mask_storeu_epi64(orders + retained, prefix, _mm512_maskz_compress_epi64(selected, order_index));
            _mm512_mask_storeu_pd(bases + retained, prefix, _mm512_maskz_compress_pd(selected, score));
            _mm512_mask_storeu_pd(ratios + retained, prefix, _mm512_maskz_compress_pd(selected, ratio));
        }
        retained += size;
    }
}
#endif

template<bool FiniteColumns, bool OrderedSequence = false>
int f40_linear_features(std::int64_t episode, std::int64_t order, std::int64_t count,
                             const std::int64_t* const* integers, const double* const* values,
                             const double* p, std::int64_t best_only, std::int64_t* episodes,
                             std::int64_t* orders, double* bases, double* ratios,
                             std::int64_t* counts) noexcept {
    return checked([&] {
        std::int64_t retained = 0, full_count = 0;
        const bool bounded = std::isfinite(p[3]) || std::isfinite(p[4]);
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
        const bool use_vectors = (FiniteColumns || OrderedSequence) && !best_only
            && __builtin_cpu_supports("avx512f") && __builtin_cpu_supports("avx512dq");
        const bool nearest = use_vectors && std::fegetround() == FE_TONEAREST;
        constexpr bool clipped = FiniteColumns && OrderedSequence;
#endif
        while (count > 0) {
            while (order >= integers[1][episode]) {
                ++episode;
                order = integers[0][episode];
            }
            const auto tile_end = order + std::min(count, integers[1][episode] - order);
            count -= tile_end - order;
            auto end = tile_end;
            const auto price = values[4][episode];
            const auto consumed = values[5][episode];
            if (!std::isfinite(consumed) || consumed <= 0 || (!FiniteColumns && !std::isfinite(price))) {
                order = end;
                continue;
            }
            const auto sequence = static_cast<double>(integers[2][episode]);
            const auto timestamp = integers[4][episode];
            if constexpr (OrderedSequence) {
                // Keep the original tile budget so the accepted features reach
                // NumPy in exactly the same batches after clipping the window.
                const auto* axis = values[0];
                if (end - order >= 64) {
                    const auto* first = std::upper_bound(axis + order, axis + end, sequence);
                    const auto* last = std::partition_point(first, axis + end,
                        [&](double candidate) { return candidate - sequence <= p[1]; });
                    order = first - axis;
                    end = last - axis;
                }
            }
            constexpr auto infinity = std::numeric_limits<double>::infinity();
            double minimum_quantity = -infinity, maximum_quantity = infinity;
            if constexpr (FiniteColumns) {
                if (bounded && std::isfinite(p[5]) && p[5] >= 0.0 && p[4] >= p[5]) {
                    // Expand past both the rounded division boundary and the rounded product.
                    minimum_quantity = std::nextafter(std::nextafter(p[5], -infinity) * consumed, -infinity);
                    maximum_quantity = std::nextafter(std::nextafter(p[4], infinity) * consumed, infinity);
                }
            }
            double lower_bound = -std::numeric_limits<double>::infinity();
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
            if (use_vectors && end - order >= 64) {
                // Compress the accepted lanes in order and leave the partial tail to the scalar cursor.
                const auto scan = nearest ? scan_f40_vectors<FiniteColumns, true, clipped>
                    : scan_f40_vectors<FiniteColumns, false, false>;
                scan(episode, order, end, timestamp, sequence, price, consumed, minimum_quantity, maximum_quantity,
                    bounded, integers[3], values, p, episodes, orders, bases, ratios, retained, full_count);
            }
#endif
            for (; order < end; ++order) {
                const auto gap = values[0][order] - sequence;
                if (!(gap > 0 && gap <= p[1])) continue;
                if constexpr (!FiniteColumns) {
                    if (!std::isfinite(gap) || !std::isfinite(values[1][order])
                            || !std::isfinite(values[2][order]) || !std::isfinite(values[3][order])) continue;
                }
                const auto distance = std::abs(values[1][order] - price) / p[0];
                if (!(distance <= p[2])) continue;
                ++full_count;
                const auto quantity = values[2][order];
                if constexpr (FiniteColumns) {
                    if (bounded && (distance > p[3] || quantity < minimum_quantity || quantity > maximum_quantity)) {
                        continue;
                    }
                }
                const auto ratio = quantity / consumed;
                if (bounded && !(distance <= p[3] && ratio >= p[5] && ratio <= p[4])) continue;
                const double wall = static_cast<double>(integers[3][order] - timestamp) / 1e9;
                const double score = -0.5 * (wall / p[6]) - 0.5 * (gap / p[7]) - distance / p[8];
                if (score < p[10] || (best_only && score < lower_bound)) continue;
                episodes[retained] = episode;
                orders[retained] = order;
                bases[retained] = score;
                ratios[retained] = ratio;
                ++retained;
                if (best_only && ratio > 0) {
                    const auto feasible = score - std::abs(std::log(ratio)) / p[9];
                    if (std::isfinite(feasible)) {
                        lower_bound = std::max(lower_bound, feasible - 1e-10 * std::max(1., std::abs(feasible)));
                    }
                }
            }
            if constexpr (OrderedSequence) order = tile_end;
        }
        counts[0] = retained; counts[1] = full_count;
    });
}
}  // namespace

extern "C" {

int pair_f40_linear_features(std::int64_t episode, std::int64_t order, std::int64_t count,
                             const std::int64_t* const* integers, const double* const* values,
                             const double* p, std::int64_t best_only, std::int64_t* episodes,
                             std::int64_t* orders, double* bases, double* ratios,
                             std::int64_t* counts) noexcept {
    return f40_linear_features<false>(episode, order, count, integers, values, p, best_only,
        episodes, orders, bases, ratios, counts);
}

int pair_f40_ordered_linear_features(std::int64_t episode, std::int64_t order, std::int64_t count,
    const std::int64_t* const* integers, const double* const* values, const double* p, std::int64_t best_only,
    std::int64_t* episodes, std::int64_t* orders, double* bases, double* ratios, std::int64_t* counts) noexcept {
    return f40_linear_features<false, true>(episode, order, count, integers, values, p, best_only,
        episodes, orders, bases, ratios, counts);
}

int pair_f40_finite_ordered_linear_features(std::int64_t episode, std::int64_t order, std::int64_t count,
    const std::int64_t* const* integers, const double* const* values, const double* p, std::int64_t best_only,
    std::int64_t* episodes, std::int64_t* orders, double* bases, double* ratios, std::int64_t* counts) noexcept {
    return f40_linear_features<true, true>(episode, order, count, integers, values, p, best_only,
        episodes, orders, bases, ratios, counts);
}

int pair_f40_finite_linear_features(std::int64_t episode, std::int64_t order, std::int64_t count,
    const std::int64_t* const* integers, const double* const* values, const double* p,
    std::int64_t* episodes, std::int64_t* orders, double* bases, double* ratios, std::int64_t* counts) noexcept {
    return f40_linear_features<true>(episode, order, count, integers, values, p, 0,
        episodes, orders, bases, ratios, counts);
}

int pair_f40_ordered_weights(std::int64_t count, const double* bases, const double* ratios,
    double theta, double* weights, const NumpyLoop* const* loops) noexcept {
    // Raw loops bypass np.errstate. Retry exceptional batches through the ufuncs.
    std::fenv_t original;
    if (!(theta > 0. && std::isfinite(theta)) || std::feholdexcept(&original) != 0) return 0;
    constexpr int errors = FE_INVALID | FE_DIVBYZERO | FE_OVERFLOW | FE_UNDERFLOW;
    bool complete = false;
    try {
        const auto output = std::span(weights, static_cast<std::size_t>(count));
        numpy_unary(*loops[1], ratios, output);
        if (!std::fetestexcept(errors)) {
            for (std::int64_t i = 0; i < count; ++i) {
                output[i] = (bases[i] - std::abs(output[i]) / theta) / 3.0;
            }
            if (!std::fetestexcept(errors)) {
                numpy_unary(*loops[0], output);
                complete = !std::fetestexcept(errors);
            }
        }
    } catch (const std::runtime_error&) {
        complete = false;
    }
    std::fesetenv(&original);
    return complete;
}

int pair_response_group(std::int64_t rows, std::int64_t rules, std::int64_t kind0,
                        std::int64_t kind1, std::int64_t no_shock,
                        const double* const* floating, const std::int64_t* const* integer,
                        double* const* out_f, std::int64_t* sequences, std::int32_t* kinds,
                        std::uint8_t* zero) noexcept {
    return checked([&] {
        if (rows < 0 || rules < 1 || rules > 2) throw std::invalid_argument("invalid response rule group");
        for (std::int64_t row = 0; row < rows; ++row) {
            const double first = floating[2][row], second = rules == 2 ? floating[3][row] : 0;
            zero[row] = first == 0 && second == 0;
            out_f[0][row] = rules == 2 && second > first ? second : first;
            double best = -std::numeric_limits<double>::infinity();
            std::int64_t sequence = -1;
            std::int32_t kind = -1;
            if (integer[2][row] >= 0 && first != 0) {
                best = floating[0][row]*first;
                if (best < 0) best = 0; else if (best > 1) best = 1;
                sequence = integer[0][row]; kind = static_cast<std::int32_t>(kind0);
            }
            if (rules == 2 && integer[3][row] >= 0 && second != 0) {
                double score = floating[1][row]*second;
                if (score < 0) score = 0; else if (score > 1) score = 1;
                const auto candidate_sequence = integer[1][row];
                const auto candidate_kind = static_cast<std::int32_t>(kind1);
                if (score > best || (score == best && (candidate_sequence > sequence
                    || (candidate_sequence == sequence && candidate_kind > kind)))) {
                    best = score; sequence = candidate_sequence; kind = candidate_kind;
                }
            }
            if (best == -std::numeric_limits<double>::infinity()) {
                best = 0; kind = static_cast<std::int32_t>(no_shock);
            }
            out_f[1][row] = best; sequences[row] = sequence; kinds[row] = kind;
        }
    });
}
}
