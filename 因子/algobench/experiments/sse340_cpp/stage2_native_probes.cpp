#include "stage2_native_probes.hpp"

#include <algorithm>
#include <limits>
#include <stdexcept>

namespace sse340 {

std::size_t probe_side(Side side) { return side == Side::buy ? 0 : 1; }

double probe_ratio(double numerator, double denominator) {
    return denominator > 0 ? numerator / denominator : std::numeric_limits<double>::quiet_NaN();
}

void AggressiveStats::add(const AggressiveAtom& atom) {
    using A = AggressiveAtom;
    const auto& x = atom.values;
    const auto distance = static_cast<int>(atom.side) * (x[A::farthest] - x[A::first]);
    ++orders;
    unclosed += x[A::closed] == 0;
    level_sum += x[A::levels];
    level_ge2 += x[A::levels] >= 2;
    level_max = std::max(level_max, x[A::levels]);
    if (x[A::d1] > 0) {
        l1_sum += probe_ratio(x[A::quantity], x[A::d1]);
        ++l1_count;
        if (x[A::d2] > 0) {
            l1_l2_sum += probe_ratio(x[A::quantity], x[A::d1] + x[A::d2]);
            ++l1_l2_count;
        }
    }
    leg_sum += x[A::legs];
    leg_ge3 += x[A::legs] >= 3;
    ticks_sum += static_cast<double>(distance) / units_per_tick;
    bps_sum += 10'000.0 * distance / x[A::first];
}

void CancelFollow::cancel(Integer ts, Integer channel, Integer seq, Side side, Integer price,
                         Integer quantity, Integer l1_l2_depth) {
    if (!window_.evidence(ts) || l1_l2_depth <= 0 || price <= 0 || quantity <= 0 || side == Side::unknown)
        return;
    advance(ts);
    clock_cancels_[probe_side(side)].push_back({ts, channel, seq, price, probe_ratio(quantity, l1_l2_depth)});
}

void CancelFollow::trade(Integer ts, Integer channel, Integer seq, Side side, Integer price) {
    if (!window_.evidence(ts) || side == Side::unknown || price <= 0) return;
    advance(ts);
    clock_trades_[1 - probe_side(side)].push_back({channel, seq, price});
}

void CancelFollow::advance(Integer ts) {
    if (ts < clock_) throw std::invalid_argument("cancel follow timestamps must be monotone");
    if (ts == clock_) return;
    flush_clock();
    clock_ = ts;
    for (std::size_t side = 0; side < pending_.size(); ++side)
        for (std::size_t h = 0; h < cancel_horizons.size(); ++h) {
            expire(side, h, ts);
            fold_phases(side, h, ts);
        }
}

void CancelFollow::expire(std::size_t side, std::size_t h, Integer ts) {
    auto& queue = pending_[side][h];
    while (!queue.empty() && ts - queue.front().ts > cancel_horizons[h]) {
        record(side, h, queue.front(), 0, false);
        queue.pop_front();
    }
}

void CancelFollow::flush_clock() {
    for (std::size_t side = 0; side < pending_.size(); ++side) {
        auto& trades = clock_trades_[side];
        const auto first_channel = trades.empty() ? absent : trades.front().channel;
        const bool tied = std::any_of(trades.begin(), trades.end(), [&](const Trade& t) {
            return t.channel != first_channel;
        });
        if (!trades.empty()) {
            for (std::size_t h = 0; h < cancel_horizons.size(); ++h) {
                auto& queue = pending_[side][h];
                while (!queue.empty()) {
                    record(side, h, queue.front(), trades.front().price, tied);
                    queue.pop_front();
                }
            }
        }
        auto next = trades.begin();
        for (const auto& c : clock_cancels_[side]) {
            const bool ambiguous = tied || (!trades.empty() && first_channel != c.channel);
            // When there is only one candidate channel, cancels and trades on
            // that channel retain native sequence order within the group.
            if (!ambiguous)
                while (next != trades.end() && next->seq <= c.seq) ++next;
            for (std::size_t h = 0; h < cancel_horizons.size(); ++h) {
                if (ambiguous || next != trades.end())
                    record(side, h, c, ambiguous ? 0 : next->price, ambiguous);
                else
                    pending_[side][h].push_back(c);
            }
        }
        trades.clear();
        clock_cancels_[side].clear();
    }
}

void CancelFollow::record(std::size_t side, std::size_t h, const Cancel& c, Integer price, bool ambiguous) {
    auto& out = stats_[side][h];
    if (ambiguous) {
        ++out.ambiguous;
        return;
    }
    if (window_.end - c.ts <= cancel_horizons[h]) {
        ++out.censored;
        out.censored_weight += c.weight;
        return;
    }
    ++out.mature;
    out.weight += c.weight;
    auto& phase = phases_[side][h][(c.ts - window_.start) / cancel_baseline_phase];
    ++phase.mature;
    phase.prices[c.price].cancel_weight += c.weight;
    if (price == 0) return;
    ++out.matched;
    ++phase.prices[price].first_trades;
    const bool crossed = side == 0 ? price < c.price : price > c.price;
    if (crossed) {
        ++out.crossed;
        out.crossed_weight += c.weight;
    }
}

void CancelFollow::fold_phases(std::size_t side, std::size_t h, Integer ts) {
    auto& phases = phases_[side][h];
    for (auto at = phases.begin(); at != phases.end();) {
        const auto phase_end = (at->first + 1) * cancel_baseline_phase;
        if (ts != window_.end && ts - window_.start - cancel_horizons[h] < phase_end) break;
        const auto& phase = at->second;
        Integer price_prefix = 0;
        const auto fold = [&](auto begin, auto end) {
            for (auto p = begin; p != end; ++p) {
                const auto& mass = p->second;
                stats_[side][h].independent_weight += mass.cancel_weight * probe_ratio(price_prefix, phase.mature);
                price_prefix += mass.first_trades;
            }
        };
        if (side == 0) fold(phase.prices.begin(), phase.prices.end());
        else fold(phase.prices.rbegin(), phase.prices.rend());
        at = phases.erase(at);
    }
}

void CancelFollow::finish() {
    flush_clock();
    for (std::size_t side = 0; side < pending_.size(); ++side)
        for (std::size_t h = 0; h < cancel_horizons.size(); ++h) {
            auto& queue = pending_[side][h];
            while (!queue.empty()) {
                record(side, h, queue.front(), 0, false);
                queue.pop_front();
            }
            fold_phases(side, h, window_.end);
        }
}

CageRule cage_rule(Integer day) {
    return day < cage_version_cutover ? CageRule::rules_2023 : CageRule::rules_2026_07_06;
}

CageBound cage_bound(CageRule rule, CageBoard board, Side side, Integer best_bid,
    Integer best_ask, Integer last_trade, Integer previous_close) {
    const bool buy = side == Side::buy;
    const std::array candidates{buy ? best_ask : best_bid, buy ? best_bid : best_ask,
        last_trade, previous_close};
    const auto at = std::find_if(candidates.begin(), candidates.end(), [](Integer p) { return p > 0; });
    if (at == candidates.end() || *at % units_per_tick) return {};
    const auto base = *at / units_per_tick;
    const auto source = static_cast<CageSource>(1 + (at - candidates.begin()));
    Integer minimum = 0;
    switch (rule) {
    case CageRule::rules_2023:        // SSE 3.3.14 / 6.1.8
    case CageRule::rules_2026_07_06:  // SSE 3.3.14 / 6.8
        minimum = board == CageBoard::main ? 10 : 1;
        break;
    }
    const auto ratio = buy ? 102 : 98;
    const auto rounded = (base / 100) * ratio + ((base % 100) * ratio + 50) / 100;
    const auto percent_ticks = buy ? rounded - base : base - rounded;
    const auto width = std::max(percent_ticks, minimum);
    auto term = CageTerm::percent;
    // Compare exact rule terms before rounding onto the grid. For example,
    // 499 and 501 ticks both round to 10 ticks but bind on different terms.
    const auto equal_at = 50 * minimum;
    if (board == CageBoard::main && base <= equal_at)
        term = base == equal_at ? CageTerm::tie : CageTerm::ten_ticks;
    if (board == CageBoard::star && base < equal_at) term = CageTerm::minimum_tick;
    return {buy ? base + width : std::max(Integer{1}, base - width), source, term};
}

void CageSide::add(CageBound bound, Integer distance) {
    if (distance < 0) {
        ++outside;
        return;
    }
    const auto update = [&](CageBand& band) {
        ++band.eligible;
        for (Integer k = 0; k < std::ssize(band.near); ++k) {
            band.near[k] += distance <= k;
            band.neighbor[k] += distance > k && distance <= 2 * k + 1;
        }
    };
    update(total);
    update(by_term[static_cast<std::size_t>(bound.term)]);
}

NativeProbeResult::NativeProbeResult(const Window& window, std::string_view code, Integer channel, Integer close)
    : rule(cage_rule(window.day)), board(code.starts_with("688") || code.starts_with("689") ?
      CageBoard::star : CageBoard::main), channel(channel), previous_close_ticks(close),
      window(window), follow(window) {}

void NativeProbeResult::aggressive(AggressiveAtom atom) {
    const auto side = probe_side(atom.side);
    aggressiveness[1][side].add(atom);
    if (!atom.has_add) aggressiveness[0][side].add(atom);
    atoms.push_back(atom);
}

void NativeProbeResult::observe_add(const Event& add, const Event& entry, Integer deepest_execution,
    const Integer* book, Integer last_trade_before_entry) {
    // The boundary timestamp alone cannot distinguish a migrated order.
    if (!continuous_phase_proven || !window.evidence(entry.ts) || entry.ts == window.start) return;
    const auto side = probe_side(add.side);
    const auto own = book[4 * side], opposite = book[4 * (1 - side)];
    const bool complete = !(book[0] > 0 && book[4] > 0 && book[0] >= book[4]);
    const auto bound = complete ? cage_bound(rule, board, add.side, book[0], book[4],
        last_trade_before_entry, previous_close_ticks * units_per_tick) : CageBound{};
    auto& out = cage[side];
    ++out.observed_adds;
    ++out.base_sources[static_cast<std::size_t>(bound.source)];
    const bool buy = add.side == Side::buy;
    // Vendor L may label a displayed remainder. Geometric proof uses the
    // four market-order mechanisms in both SSE rule versions.
    const bool passive_limit = add.seq == entry.seq && complete && add.price != own
        && (opposite == 0 || (buy ? add.price < opposite : add.price > opposite));
    const bool active_limit = add.seq != entry.seq && add.ts == entry.ts
        && (buy ? add.price > deepest_execution : add.price < deepest_execution);
    const bool type_compatible = add.native_order_type == 0 || add.native_order_type == 'L';
    const bool known = type_compatible && (passive_limit || active_limit) && add.price % units_per_tick == 0;
    if (!known) ++out.unknown_limits;
    if (bound.source == CageSource::missing) {
        ++out.missing_base;
        return;
    }
    if (!known) {
        ++out.unknown_limits_with_base;
        return;
    }
    const auto limit = add.price / units_per_tick;
    out.add(bound, buy ? bound.ticks - limit : limit - bound.ticks);
}

}  // namespace sse340
