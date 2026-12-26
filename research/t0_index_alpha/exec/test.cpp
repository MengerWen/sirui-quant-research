#include "orders.hpp"
#include <iostream>

namespace {
using namespace execution;
constexpr I d = anchor;
Snapshot book(I e, I r, I ask = 1000, I bid = 999) {
    Snapshot b{};
    b.e = e;
    b.r = r;
    b.official = true;
    b.levels[0][0] = {ask * 10000, 200 * scale};
    b.levels[0][1] = {(ask+1) * 10000, 250 * scale};
    b.levels[1][0] = {bid * 10000, 100 * scale};
    b.levels[1][1] = {(bid-1) * 10000, 200 * scale};
    return b;
}
Event tick(I after, I size, I seq) {
    I t = d + latency + after;
    return {t,t+1,1,seq,size,9990000,1,2,Kind::trade,1};
}
template<class Fn>
void fails(Fn fn) {
    try { fn(); } catch (const std::exception&) { return; }
    throw std::runtime_error("expected rejection");
}

void verify() {
    check_clock(decision_cutoffs[2],2,0,d,d);
    fails([]{ check_clock(d,2,0,d,d); });
    fails([]{ check_clock(d,1,1,d+1,d); });
    fails([]{ check_clock(d,1,1,d,d+1); });
    fails([]{ validate_day("2025-10-01"); });
    require(timestamp("2025-09-30 09:35:05.000000001","2025-09-30") == d+1, "ns precision");
    const I c = d + minute;
    const auto pre = book(d-1,d);
    const auto first = book(d+1,d+latency);
    const auto last = book(c+1,c+latency,1010,1009);
    const Request q{d,500,0,1,d,d};
    Tape tape({pre,book(d,d+latency),first,last},{},false);
    std::vector<Intent> rows{{q,0,c}};
    replay(rows,tape,false);
    const auto& a = rows[0].active;
    require(a.open.shares == 450 && a.close.shares == 300 && a.pending() == 150, "partial");
    require(a.open.impact == 250 && a.close.impact == 200, "both impacts");
    require(a.open.cash == 450250 && a.close.cash == 302500, "both notionals");
    const I ledger = -450250LL * 10009 + 302500LL * 9941;
    require(a.open.net(0)+a.close.net(1) == ledger, "actual ledger cash");
    require(a.open.ack() == d+latency+ack_delay && !rows[0].passive.open.shares, "ack/zero");
    require(opportunity(a,rows[0].passive,0) > 0, "signed D04");
    require(closing_size(201,true)==201 && !closing_size(199,true), "star");
    Account acct(tape);
    Request small{d,200,0,1,d,d};
    require(acct.execute(small).shares == 200 && acct.execute(q).shares == 250, "depth shared");
    require(acct.execute({d,500,1,2,d,d}).shares == 300, "sell direction");
    Tape truncated({pre,first},{},false);
    Tape poisoned({pre,first,book(c,c+1,1,0)},{},false);
    require(truncated.observed(d)==poisoned.observed(d) &&
            Account(truncated).execute(q).cash == Account(poisoned).execute(q).cash, "future poison");
    require(!Account(tape).execute({d,100,0,1,d+1,d+1}).shares, "unproved");
    for (auto b : {book(d,d+latency),book(d+1,d+latency-1),book(d+1,d+2*latency+1),
                   book(d+latency,d+latency)}) {
        Tape invalid({b},{},false);
        require(!Account(invalid).execute(q).shares, "physical clock");
    }
    Tape edge({book(d+1,d+2*latency)},{},false);
    require(Account(edge).execute(q).shares == 450, "deadline inclusive");
    for (I end : {am_close_ns,pm_auction_ns}) {
        Tape boundary({book(end-1,end),book(end+1,end+2)},{},false);
        require(!Account(boundary).execute({end-latency,200,0,1,d,d}).shares, "session");
    }
    auto equal = tick(1,500,1);
    equal.r = equal.e;
    auto own = tick(2,500,2);
    own.id = 3;
    Tape nofill({first},{equal,own,tick(0,500,3),tick(3,100,4),tick(latency,500,6)},false);
    require(!Account(nofill).execute(q,true).shares, "queue threshold");
    auto hit = tick(4,250,5);
    Tape fifo({first},{hit,hit,tick(3,100,4)},false);
    Account resting(fifo);
    require(resting.execute(small,true).shares == 200 && resting.execute(q,true).shares == 50,
            "time priority");
    std::vector<Intent> duplicate{{q,0,c},{q,0,c}};
    fails([&]{ replay(duplicate,tape,false); });
}
}
int main() {
    verify();
    std::cout << "clock, depth, cash, priority, queue and causality passed\n";
}
