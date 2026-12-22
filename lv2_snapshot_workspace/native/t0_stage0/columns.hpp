#pragma once
#include "physics.hpp"

namespace t0 {
// Each numeric array is paired with its explicit name. The same traversal is
// used to form the schema and to encode stock-day vectors for exact comparison.
template<class Emit> void fields(const Clock& x, Emit emit) {
    emit("rows",x.rows);
    emit("null",x.r_null);
    emit("other_day",x.other_day);
    emit("before",x.early);
    emit("equal",x.equal);
    emit("causal",x.causal);
    emit("in_window",x.in_window);
    emit("pairs",x.received);
    emit("same_s",x.same_second);
    emit("same_10ms",x.same_10ms);
    emit("same_stamp",x.same_stamp);
    emit("latency",x.latency);
}

template<class Emit> void fields(const SnapshotStats& x, Emit emit) {
    fields(x.clock,[&](View name,const auto& n){ emit("clock",name,n); });
    emit("clock","pulse_rows",x.pulse_rows);
    emit("clock","occupied_s",x.occupied_s);
    emit("clock","occupied_10ms",x.occupied_10ms);
    emit("book","sampled",x.book.sampled);
    emit("book","valid",x.book.valid);
    emit("book","crossed",x.book.crossed);
    emit("book","ambiguous",x.book.ambiguous);
    emit("book","half_spread",x.book.half_spread);
    emit("book","conflicts",x.conflicts);
    emit("book","unofficial",x.unofficial);
    emit("book","turnover_delta",x.turnover_delta);
    emit("book","turnover_comparisons",x.turnover_comparisons);
    emit("book","volume_reset",x.volume_reset);
    for (int d=0; d<2; ++d) {
        const auto side = d ? "sell" : "buy";
        const auto& s = x.book.sides[d];
        emit(side,"known",s.known);
        emit(side,"empty",s.empty);
        emit(side,"unknown",s.unknown);
        emit(side,"locked",s.locked);
        emit(side,"count",s.count);
        emit(side,"cost",s.cost);
        emit(side,"matched_cost",s.matched_cost);
        emit(side,"insufficient",s.insufficient);
        emit(side,"cancel_delta",x.delta[d]);
        emit(side,"cancel_compared",x.compared[d]);
        emit(side,"cancel_reset",x.reset[d]);
        emit(side,"cancel_missing",x.absent[d]);
    }
}

template<class Emit> void fields(const EventStats& x, Emit emit) {
    constexpr std::array tables{"order","trade","cancel"};
    for (int j=0; j<3; ++j)
        fields(x.clocks[j],[&](View name,const auto& n){ emit(tables[j],name,n); });
    emit("events","duplicate",x.duplicate);
    emit("events","neutral_trades",x.neutral_trades);
    emit("events","neutral_money",x.neutral_money);
    emit("events","reverse_time",x.reverse_time);
    emit("events","isolated_gap",x.isolated_gap);
    emit("events","gaps",x.gaps);
    for (int d=0; d<2; ++d) {
        const auto side = d ? "sell" : "buy";
        const auto& s = x.sides[d];
        emit(side,"submissions",s.submissions);
        emit(side,"observed_money",s.observed_money);
        emit(side,"residual_money",s.residual_money);
        emit(side,"active_money",s.active_money);
        emit(side,"active_trades",s.active_trades);
        emit(side,"cancels",s.cancels);
        emit(side,"cancel_money",s.cancel_money);
        emit(side,"pairs_1s",s.pairs_1s);
        emit(side,"pairs_1500ms",s.pairs_1500ms);
        emit(side,"with_prior_1s",s.with_prior_1s);
        emit(side,"with_prior_1500ms",s.with_prior_1500ms);
        emit(side,"ages",s.ages);
        emit(side,"opened",s.opened);
        emit(side,"ended",s.ended);
        emit(side,"live",s.live);
    }
}

template<class Stats> std::vector<std::string> names() {
    std::vector<std::string> result;
    fields(Stats{},[&](View group,View name,const auto& value) {
        const auto base = std::string(group) + "." + std::string(name);
        if constexpr (std::is_integral_v<std::decay_t<decltype(value)>>) result.push_back(base);
        else for (std::size_t j=0; j<value.size(); ++j) result.push_back(base+"."+std::to_string(j));
    });
    return result;
}

template<class Stats> std::vector<U> flatten(const Series<Stats>& series) {
    static const auto width = names<Stats>().size();
    std::vector<U> result;
    result.reserve(width*intervals);
    for (const auto& x : series) fields(x,[&](View,View,const auto& value) {
        if constexpr (std::is_integral_v<std::decay_t<decltype(value)>>) result.push_back(value);
        else result.insert(result.end(),value.begin(),value.end());
    });
    return result;
}
} // namespace t0
