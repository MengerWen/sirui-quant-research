#pragma once
#include "evidence.hpp"
#include <iomanip>

namespace assumed {
using namespace execution;
inline constexpr View experiment = "receipt_flow_assumed_1s_v1";

inline Witness signal(const Tape& tape,I d) {
    const I cutoff=d-sec;
    auto w=witness(tape,cutoff,true);
    if (!end_of_session(d) || end_of_session(d)!=end_of_session(cutoff)) w.reason="session";
    if (!w.valid_window()) return w;
    const auto end=after_receipt(tape,cutoff);
    const auto first=end-w.frames;
    for (auto it=first;it!=end;++it) {
        if (tape.raw.at(it-tape.books.begin()).causal!=1) { w.reason="same_r"; break; }
        if (it->volume%scale || it->turnover%10000 || (!it->volume)!=(!it->turnover)) {
            w.reason="counter_units";
            break;
        }
        if (it!=first && it->volume>std::prev(it)->volume) {
            const auto& prev=*std::prev(it);
            const double price=double(it->turnover-prev.turnover)/(it->volume-prev.volume);
            if (price<double(prev.levels[1][0].price)/scale/2 ||
                price>double(prev.levels[0][0].price)/scale*2) {
                w.reason="price_units";
                break;
            }
        }
    }
    return w;
}

struct Book {
    Snapshot frame{};
    bool bundled{};
};

inline Book candidate(const Tape& tape,I d) {
    const auto* batch=tape.arrival(d);
    if (!batch) return {};
    if (batch->status(d)!="ok") return {{},batch->status(d)=="same_r"};
    return {tape.books[batch->index],false};
}

inline Leg probe(const Book& book,I d,I side,I size,I roster_r,I roster_available) {
    std::vector<Snapshot> frames;
    if (book.frame.r && !book.bundled) frames.push_back(book.frame);
    Tape one(std::move(frames),{},false);
    // The probe is fixed by the pre-open roster. It never uses the score as an input.
    auto leg=Account(one).execute({d,size,side,1,roster_r,roster_available});
    if (book.bundled) leg.reason="same_r";
    return leg;
}

inline constexpr View key="experiment,research_only,trading_eligible,date,exchange,code,decision_ns,side";
inline constexpr View score_fields=",cutoff_ns,reason,frames,first_r_ns,last_r_ns,bid10_rmb,ask10_rmb,"
    "depth_bias,flow_15s,strength,input_digest";
inline constexpr View fill_fields=",requested,arrival_ns,event_ns,received_ns,price_cents,shares,"
    "cash_cents,impact_cents,fee_1e7,ack_ns,terminal_ack_ns,reason,exit_status,pending";

inline void prefix(std::ostream& out,View day,View market,View code,I d,int side) {
    out << experiment << ",true,false," << day << ',' << market << ',' << code << ',' << d
        << ',' << (side ? "sell" : "buy");
}

inline void score(std::ostream& out,const Witness& w,I d,int side) {
    const auto reason=w.valid_window() && w.alignment==0 ? "neutral" : w.reason;
    out << ',' << d-sec << ',' << reason << ',' << w.frames << ',' << w.first_r << ',' << w.last_r;
    if (w.valid_window()) {
        out << std::setprecision(17) << ',' << w.bid10 << ',' << w.ask10 << ',' << w.depth
            << ',' << w.flow << ',' << (side ? -w.alignment : w.alignment) << ',' << w.sha256;
    } else out << ",,,,,,";
    out << '\n';
}

inline void fill(std::ostream& out,const Leg& l,int side) {
    out << ',' << l.requested << ',' << l.arrival << ',' << l.e << ',' << l.r << ',' << l.price
        << ',' << l.shares << ',' << l.cash << ',' << l.impact << ',' << l.fee(side)
        << ',' << l.ack() << ',' << l.final_ns << ',' << l.reason << ",pending_rule,"
        << l.shares << '\n';
}
} // namespace assumed
