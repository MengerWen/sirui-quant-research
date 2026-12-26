#pragma once
#include "assumed.hpp"

namespace assumed {
inline constexpr I exit_decision=680*minute;
inline constexpr View exit_name="receipt_flow_assumed_1s_exit1120_v1";
static_assert(decision_cutoffs_v5[2]==anchor && decision_cutoffs_v5[11]==exit_decision);

inline Leg prior_entry(const Book& book,I d,int side,I size) {
    require(std::binary_search(decision_cutoffs_v5.begin(),decision_cutoffs_v5.end(),d) &&
            (side==0 || side==1) && (size==100 || size==200),"diagnostic schedule");
    Leg leg{size,d+latency};
    leg.final_ns=d+2*latency+ack_delay;
    leg.reason="no_fresh_book";
    const auto& b=book.frame;
    if (book.bundled) { leg.reason="same_r"; return leg; }
    if (!b.r) return leg;
    require(b.e>d && b.e<b.r && leg.arrival<=b.r && b.r<=d+2*latency &&
            b.r<end_of_session(d),"probe clock");
    leg.e=b.e;
    leg.r=b.r;
    leg.final_ns=b.r+ack_delay;
    const auto& original=b.levels[side];
    if (!valid(original[0])) { leg.reason="no_quote"; return leg; }
    leg.price=original[0].price/10000;
    leg.reason="depth_exhausted";
    auto left=original;
    sweep_levels(leg,side,original,left);
    return leg;
}

inline Leg reverse(const Leg& open,const Book& book,int side,bool star) {
    Leg unsubmitted{};
    if (!open.shares) unsubmitted.reason="no_entry";
    else if (!open.ack() || open.ack()>exit_decision || open.final_ns>exit_decision)
        unsubmitted.reason="ack_pending";
    else if (const I n=closing_size(open.shares,star))
        return probe(book,exit_decision,1-side,n,open.ack(),open.final_ns);
    else unsubmitted.reason="odd_lot";
    return unsubmitted;
}

inline constexpr View exit_fields=",exit_decision_ns,exit_side,entry_shares,entry_ack_ns,"
    "entry_fee_1e7,entry_fills,exit_requested,exit_arrival_ns,exit_event_ns,exit_received_ns,"
    "exit_price_cents,exit_shares,exit_cash_cents,exit_impact_cents,exit_fee_1e7,exit_ack_ns,"
    "exit_terminal_ack_ns,exit_reason,exit_fills,pending,status";

inline void prints(std::ostream& out,const Leg& leg,int side) {
    for (const auto& f:leg.fills)
        out << f.shares << ':' << f.cents << ':' << f.shares*f.cents*(side ? 59 : 9) << '|';
}

inline void exit_row(std::ostream& out,View day,View market,View code,int side,
                     const Leg& open,const Book& book) {
    const auto close=reverse(open,book,side,code.starts_with("688"));
    const auto pending=open.shares-close.shares;
    require(pending>=0,"position");
    out << exit_name << ",true,false," << day << ',' << market << ',' << code << ',' << anchor
        << ',' << (side ? "sell" : "buy") << ',' << exit_decision << ',' << (side ? "buy" : "sell")
        << ',' << open.shares << ',' << open.ack() << ',' << open.fee(side) << ',';
    prints(out,open,side);
    out << ',' << close.requested << ',' << close.arrival << ',' << close.e << ',' << close.r
        << ',' << close.price << ',' << close.shares << ',' << close.cash << ',' << close.impact
        << ',' << close.fee(1-side) << ',' << close.ack() << ',' << close.final_ns << ','
        << close.reason << ',';
    prints(out,close,1-side);
    out << ',' << pending << ',' << (!open.shares ? "not_opened" : pending ? "pending" : "closed")
        << '\n';
}
} // namespace assumed
