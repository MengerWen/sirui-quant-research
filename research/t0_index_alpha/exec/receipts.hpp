#pragma once
#include "requests.hpp"
#include <iomanip>

namespace execution {
using Counts = std::map<std::string,I>;

inline void emit(std::ostream& os, const Leg& l, int side) {
    os << ',' << l.requested << ',' << l.arrival << ',' << l.e << ',' << l.r << ',' << l.price
       << ',' << l.ahead << ',' << l.shares << ',' << l.cash << ',' << l.impact << ',' << l.fee(side)
       << ',' << l.fill << ',' << l.ack() << ',' << l.prints
       << ',' << l.reason << ',' << l.final_ns << ',';
    for (const auto& f : l.fills)
        os << f.e << ':' << f.r << ':' << f.ack() << ':' << f.shares << ':' << f.cents
           << ':' << f.shares*f.cents*(side ? 59 : 9) << '|';
}

inline void process(std::ostream& os, const Stock& stock, Inputs& inputs, const Tape& tape, Counts& audit,
             const std::string& day, const std::string& market, bool fixture) {
    const bool star = stock.code.starts_with("688");
    ++audit["stocks"];
    audit["book_rows"] += tape.raw_books;
    audit["usable_books"] += tape.books.size();
    audit["ambiguous_frames"] += tape.ambiguous;
    audit["trade_rows"] += tape.raw_ticks;
    audit["trade_equal_clock"] += tape.equal_r;
    audit["trade_invalid"] += tape.invalid_ticks;
    audit["trade_duplicate"] += tape.duplicates;
    audit["usable_trades"] += tape.trades.size();
    audit["independent_trades"] += tape.independent;
    audit["directed_trades"] += tape.directed;
    audit["excess_depth"] += tape.excess_depth;
    auto rows = fixture ? fixture_orders(stock,inputs,tape) : std::move(inputs.frozen);
    replay(rows,tape,star);
    for (const auto& row : rows) {
        const auto& q = row.q;
        ++audit["intents"];
        audit["unproved"] += !q.proven();
        audit["rejected"] += !row.rejection.empty();
        audit["no_exit_window"] += row.rejection == "no_exit_window";
        audit["anchor_received"] += q.decision == anchor && q.received > 0;
        audit["tail"] += q.decision >= 875 * minute;
        audit["dynamic"] += row.trigger > 0;
        audit["queued"] += row.passive.open.ahead > 0;
        os << stock.code << ',' << q.decision << ',' << row.trigger << ',' << q.side << ','
           << q.received << ',' << q.available << ',' << row.exit;
        const auto pre = std::upper_bound(tape.books.begin(),tape.books.end(),q.decision,
            [](I t, const Snapshot& b){ return t < b.r; });
        const Snapshot empty{};
        const auto& seen = tape.observed(q.decision) ? *std::prev(pre) : empty;
        os << ',' << seen.e;
        for (auto& ladder : seen.levels)
            os << ',' << (valid(ladder[0]) ? ladder[0].price / 10000 : 0);
        for (bool post : {false,true}) {
            const Pair& p = post ? row.passive : row.active;
            const std::string prefix = post ? "passive_" : "active_";
            audit[prefix+"open_shares"] += p.open.shares;
            audit[prefix+"close_shares"] += p.close.shares;
            audit[prefix+"carry_shares"] += p.pending();
            audit[prefix+"zero"] += !p.open.shares;
            audit[prefix+"partial"] += p.open.shares && p.open.shares < q.shares;
            audit[prefix+"multilevel"] += p.open.impact > 0 || p.close.impact > 0;
            audit[prefix+"open_cents"] += p.open.cash;
            audit[prefix+"matched_open_cents"] += p.matched_cash();
            audit[prefix+"both_cents"] += p.open.cash + p.close.cash;
            audit[prefix+"filled_orders"] += p.open.shares > 0;
            audit[prefix+"open_prints"] += p.open.prints;
            emit(os,p.open,q.side);
            emit(os,p.close,1-q.side);
        }
        os << ',';
        if (!tape.trades.empty()) os << opportunity(row.active,row.passive,q.side);
        os << ',' << day << ',' << market
           << ',' << row.event_id << ',' << row.model_id << ',' << q.id << ',' << row.mark_cents
           << ',' << row.mark_r;
        for (const auto* p : {&row.active,&row.passive}) {
            const auto prefix = p == &row.active ? "A" : "P";
            const auto id = day + "-" + market + "-" + stock.code + "-" + std::to_string(q.id) + prefix;
            os << ',' << id << "O," << id << "C," << p->pending() << ','
               << (!p->pending() ? "flat" : row.mark_r ? "indicative" : "unpriced") << ','
               << (q.side ? -1 : 1)*p->pending()*row.mark_cents;
        }
        os << '\n';
    }
}

inline void write_header(std::ostream& os) {
    os << std::setprecision(16) << "code,decision_ns,trigger,side,source_received_ns,feature_available_ns,"
        "exit_ns,pre_event_ns,pre_ask_cents,pre_bid_cents";
    for (auto arm : {"active","passive"}) for (auto leg : {"open","close"})
        for (auto name : {"requested","arrival_ns","event_ns","received_ns","price_cents","ahead",
                          "shares","cash_cents","impact_cents","fee_1e7","fill_ns","ack_ns","prints",
                          "reason","terminal_ack_ns","fills"})
            os << ',' << arm << '_' << leg << '_' << name;
    os << ",d04_matched_rmb,date,exchange,event_id,model_id,order_id,mark_cents,mark_received_ns";
    for (auto arm : {"active","passive"})
        for (auto name : {"open_id","close_id","pending","mark_status","signed_mark_cents"})
            os << ',' << arm << '_' << name;
    os << '\n';
}
} // namespace execution
