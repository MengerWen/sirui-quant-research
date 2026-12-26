#pragma once
#include "digest.hpp"
#include "replay.hpp"

namespace execution {
struct Witness {
    View reason{"ok"};
    I first_e{}, first_r{}, last_e{}, last_r{}, frames{}, collisions{}, gaps{}, max_spacing{};
    double bid10{}, ask10{}, depth5{}, unsigned_rmb{}, signed_rmb{}, depth{}, flow{}, alignment{};
    std::string path, levels, sha256;

    bool valid_window() const { return reason == "ok"; }
};

inline auto after_receipt(const Tape& tape,I t) {
    return std::upper_bound(tape.books.begin(),tape.books.end(),t,
                            [](I stamp,const Snapshot& b){ return stamp < b.r; });
}

inline bool notional(const Ladder& ladder, bool ask, double& total, double& five,
                     std::ostream& levels) {
    I last = 0;
    bool ended = false;
    for (size_t k = 0; k < ladder.size(); ++k) {
        auto l = ladder[k];
        if (l.price == 0 && l.qty == 0) { ended = true; continue; }
        if (ended && l.price == missing && l.qty == missing) continue;
        if (ended || !valid(l) || (last && (ask ? l.price <= last : l.price >= last))) return false;
        last = l.price;
        const double amount = (double(l.price)/scale) * (double(l.qty)/scale);
        total += amount;
        if (k < 5) five += amount;
        levels << l.price/10000 << ':' << l.qty/scale << '|';
    }
    return total > 0;
}

// Inputs are exactly the last receipt at or before d-15s and its successors through d.
// No lookup of a completed-day feature or later quote can affect this window.
inline Witness witness(const Tape& tape,I d,bool causal_only=false) {
    Witness w;
    auto reject = [&](View why) { w.reason = why; return w; };
    const I boundary = d-15*sec;
    const auto session = end_of_session(d);
    if (!session || end_of_session(boundary)!=session) return reject("session");
    const auto stop = after_receipt(tape,d);
    const auto start = after_receipt(tape,boundary);
    const bool prior = start != tape.books.begin() && end_of_session(std::prev(start)->r)==session;
    const I since = prior ? std::prev(start)->r : (session==am_close_ns ? am_open_ns : pm_open_ns)-1;
    auto issue = std::upper_bound(tape.excluded.begin(),tape.excluded.end(),since,
                                [](I t,const Tape::Exclusion& x){ return t<x.r; });
    View problem{};
    for (; issue!=tape.excluded.end() && issue->r<=d; ++issue) {
        if (causal_only && issue->reason=="invalid_clock") continue;
        ++w.gaps;
        w.collisions += issue->reason=="conflict";
        if (problem.empty()) problem = issue->reason;
    }
    if (!prior) return reject(w.collisions ? "conflict" : "no_predecessor");
    auto first = std::prev(start);
    auto last = std::prev(stop);
    w.first_e = first->e;
    w.first_r = first->r;
    w.last_e = last->e;
    w.last_r = last->r;
    w.frames = stop-first;
    if (w.gaps) return reject(w.collisions ? "conflict" : problem);
    if (start == stop) return reject("empty_window");

    std::ostringstream path, levels;
    for (auto it=first; it!=stop; ++it) {
        if (end_of_session(it->e)!=session || it->e>=it->r || it->r>d) return reject("invalid_clock");
        const auto bid=it->levels[1][0], ask=it->levels[0][0];
        if (!valid(bid) || !valid(ask) || bid.price>=ask.price) return reject("missing_bbo");
        if (it->turnover<0 || it->volume<0) return reject("missing_counter");
        path << it->e << ':' << it->r << ':' << it->turnover << ':' << it->volume
             << ':' << bid.price/10000 << ':' << ask.price/10000 << '|';
        if (it==first) continue;
        const auto& prev = *std::prev(it);
        if (it->r<=prev.r || it->e<=prev.e) return reject("unordered");
        w.max_spacing = std::max(w.max_spacing,it->r-prev.r);
        const I dt = it->turnover-prev.turnover, dv = it->volume-prev.volume;
        if (dt<0 || dv<0 || (!dt)!=(!dv)) return reject("counter_break");
        if (!dt) continue;
        const double a = double(prev.levels[0][0].price)/scale;
        const double b = double(prev.levels[1][0].price)/scale;
        const double weight = std::clamp((double(dt)/dv - 0.5*(a+b))/(0.5*(a-b)),-1.,1.);
        w.unsigned_rmb += double(dt)/scale;
        w.signed_rmb += weight*(double(dt)/scale);
    }
    if (!notional(last->levels[1],false,w.bid10,w.depth5,levels)) return reject("bid_ladder");
    levels << '/';
    if (!notional(last->levels[0],true,w.ask10,w.depth5,levels)) return reject("ask_ladder");
    w.depth = (w.bid10-w.ask10)/(w.bid10+w.ask10);
    w.flow = w.signed_rmb/(w.unsigned_rmb+0.5*w.depth5+10000.);
    w.alignment = w.depth*w.flow>0 ? std::copysign(std::min(std::abs(w.depth),std::abs(w.flow)),w.depth) : 0;
    w.path = path.str();
    w.levels = levels.str();
    Digest h;
    h.update(w.path);
    h.update("#");
    h.update(w.levels);
    w.sha256 = h.digest();
    return w;
}

inline View event_group(I d,I trigger) {
    if (trigger==-3) return "frozen";
    if (d==anchor) return "anchor";
    if (!trigger) return "grid";
    return trigger>0 ? "dynamic" : "tail_frame";
}

inline void emit_proof(std::ostream& os, const Witness& w, View group, I d) {
    const bool proven = w.valid_window() && (group=="grid" || group=="anchor");
    os << ',' << group << ',' << (end_of_session(d)==am_close_ns ? "AM" : "PM")
       << ',' << w.reason << ',' << w.collisions << ',' << w.gaps << ',' << w.frames
       << ',' << w.first_e << ',' << w.first_r << ',' << w.last_e << ',' << w.last_r
       << ',' << w.max_spacing << ',' << proven << ',';
    if (proven) os << w.last_r;
    os << ',';
    if (proven) os << d;
    if (w.valid_window()) {
        os << ',' << w.bid10 << ',' << w.ask10 << ',' << w.depth5 << ',' << w.signed_rmb
           << ',' << w.unsigned_rmb << ',' << w.depth << ',' << w.flow << ',' << w.alignment
           << ',' << w.path << ',' << w.levels << ',' << w.sha256;
    } else os << ",,,,,,,,,,,";
}

inline constexpr View proof_header =
    ",proof_group,proof_session,proof_reason,same_r_conflicts,excluded_frames,input_frames"
    ",first_e_ns,first_r_ns,last_e_ns,last_r_ns,max_spacing_ns,window_proven"
    ",window_source_received_ns,window_asof_ns,window_bid10_rmb,window_ask10_rmb,window_depth5_rmb"
    ",window_signed_rmb,window_unsigned_rmb,window_depth_bias,window_flow_15s,window_alignment"
    ",window_path,window_levels,window_sha256";
} // namespace execution
