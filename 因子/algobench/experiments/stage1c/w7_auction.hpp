#pragma once

#include "../szse344_cpp/opening_replay.hpp"

#include <algorithm>
#include <cmath>
#include <map>
#include <limits>
#include <stdexcept>
#include <tuple>

namespace w7 {
using namespace szse344;
inline constexpr std::int64_t sec=1'000'000'000LL;
inline constexpr auto auction_start=(9*3600+15*60)*sec;
inline constexpr auto auction_match=(9*3600+25*60)*sec;
inline constexpr auto continuous_open=(9*3600+30*60)*sec;
inline constexpr auto decision=(9*3600+35*60)*sec;

struct AuctionResult {
    double value=std::numeric_limits<double>::quiet_NaN();
    const char* status="unconfirmed_auction";
    std::int64_t denominator=0, cancellation_buy=0, cancellation_sell=0;
};

// A phase witness requires actual same-price auction prints, a subsequent
// continuous-phase event, and a clearing state in which at least one side of
// the auction-price executable queue is exhausted. Time alone does not freeze
// the book, and a missing arrival in the auction phase invalidates the witness.
inline AuctionResult auction_withdrawal(std::vector<Event>& events,std::int64_t day,bool auction_clock_complete) {
    AuctionResult out;
    if(!auction_clock_complete) {out.status="incomplete_auction_receipt";return out;}
    if(events.empty()) {out.status="no_events";return out;}
    std::sort(events.begin(),events.end(),[](const auto& a,const auto& b){return std::tie(a.channel,a.sequence)<std::tie(b.channel,b.sequence);});
    std::size_t phase=events.size(),last_print=events.size();
    std::int64_t clearing=0;
    for(std::size_t i=0;i<events.size();++i) {
        const auto& e=events[i];
        if(e.quantity<=0||e.sequence<=0||e.timestamp<day+auction_start||e.timestamp>=day+decision||
            (e.kind==Kind::trade?(e.bid<=0||e.ask<=0||e.price<=0):e.id<=0)||
            (i&&(e.channel!=events[0].channel||e.sequence<=events[i-1].sequence))) {
            out.status="invalid_channel_sequence";return out;
        }
        if(e.timestamp>=day+continuous_open) {if(phase==events.size()) phase=i; continue;}
        if(phase!=events.size()) {out.status="nonprefix_auction";return out;}
        if(e.kind!=Kind::trade) continue;
        if(e.timestamp<day+auction_match||e.price<=0||(clearing&&clearing!=e.price)) {
            out.status="inconsistent_auction_prints";return out;
        }
        clearing=e.price;last_print=i;
    }
    if(phase==events.size()||last_print==events.size()) return out;
    // No additional phase ambiguity: all auction trades are in the fully
    // observed prefix; freeze exactly after the final clearing print, not at
    // a 09:25:00 timestamp. Subsequent orders never enter the fixed set.
    const std::span<const Event> prefix(events.data(),last_print+1);
    for(const auto& e:prefix)
        if(e.kind==Kind::order&&e.order_type!="L") {out.status="nonlimit_auction_order";return out;}
    struct Fixed {Side side;std::int64_t remaining;};
    std::map<std::int64_t,Fixed> fixed;
    std::int64_t buy=0,sell=0;
    try {
        const auto plan=make_replay_plan_until(prefix,day,{},day+continuous_open);
        for(std::size_t i=0;i<prefix.size();++i)if(prefix[i].kind==Kind::trade&&
            (plan.orders[plan.slots[i].first].side!=Side::buy||plan.orders[plan.slots[i].second].side!=Side::sell))
            throw std::runtime_error("Auction trade reference side conflicts");
        OpeningReplay replay(prefix,plan,day);
        for(std::size_t i=0;i<prefix.size();++i) replay.apply_next();
        for(std::size_t j=0;j<plan.orders.size();++j) {
            const auto& order=plan.orders[j];const auto& state=replay.order(j);
            const bool executable=order.side==Side::buy?state.price>=clearing:state.price<=clearing;
            if(!state.seen||!state.resting||!executable||state.remaining<=0) continue;
            const auto id=prefix[order.event].id;
            if(!fixed.emplace(id,Fixed{order.side,state.remaining}).second) throw std::runtime_error("duplicate fixed ID");
            (order.side==Side::buy?buy:sell)+=state.remaining;
        }
    } catch(const std::exception&) {out.status="auction_replay_rejected";return out;}
    if(buy>0&&sell>0) {out.status="uncleared_two_sided_book";return out;}
    if(buy+sell==0) {out.status="zero_executable_residual";return out;}
    out.denominator=buy+sell;
    // Track only the fixed original orders. Executions reduce remaining size
    // but are not cancellations. Any broken reference to the fixed cohort is
    // a missing observation, never a clipped or guessed value.
    const auto reduce=[&](std::int64_t id,std::int64_t qty,bool cancellation) {
        auto it=fixed.find(id);if(it==fixed.end()) return true;
        if(qty>it->second.remaining) return false;
        it->second.remaining-=qty;
        if(cancellation) (it->second.side==Side::buy?out.cancellation_buy:out.cancellation_sell)+=qty;
        return true;
    };
    for(std::size_t i=last_print+1;i<events.size();++i) {
        const auto& e=events[i];
        if(e.kind==Kind::order&&fixed.contains(e.id)) {out.status="duplicate_fixed_order";return out;}
        if(e.kind==Kind::trade&&(!reduce(e.bid,e.quantity,false)||!reduce(e.ask,e.quantity,false))) {out.status="fixed_quantity_conflict";return out;}
        if(e.kind==Kind::cancel&&!reduce(e.id,e.quantity,i>=phase)) {out.status="fixed_quantity_conflict";return out;}
    }
    out.value=double(out.cancellation_sell-out.cancellation_buy)/out.denominator;
    out.status="ok";
    return out;
}
}
