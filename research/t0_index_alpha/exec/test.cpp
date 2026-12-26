#include "receipts.hpp"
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

Snapshot counter(I r, I n) {
    auto b = book(r-1,r);
    b.turnover = n*999*scale;
    b.volume = n*100*scale;
    return b;
}

void windows() {
    auto a = counter(d-16*sec,1), b = counter(d-10*sec,2), c = counter(d,3);
    auto measure = [](std::vector<Snapshot> v) { return witness(Tape(v,{},false),d); };
    const auto w = measure({a,b,c});
    require(w.valid_window() && w.frames==3 && w.first_r==a.r && w.last_r==d &&
            w.sha256.size()==64 && w.depth<0 && w.alignment<0 &&
            std::abs(w.flow+1998./(11998.+0.5*7497.5))<1e-10,"causal flow");
    require(measure({b,c}).reason=="no_predecessor" && measure({a}).reason=="empty_window",
            "window truncation");
    auto future = counter(d+1,0);
    require(measure({a,b,c,future}).sha256==w.sha256,"suffix invariance");
    auto older = b;
    --older.e;
    older.volume = 0;
    require(measure({c,b,b,older,a}).sha256==w.sha256,"latest E and exact duplicate");
    older.e = b.e;
    auto conflict = measure({a,b,older,c});
    require(conflict.reason=="conflict" && conflict.collisions==1 && conflict.last_r==d,
            "same receipt conflict inside window");
    require(measure({a,counter(b.r,0),c}).reason=="counter_break","counter reset");
    b.e = b.r;
    require(measure({a,b,c}).reason=="invalid_clock","strict event clock");
    require(witness(Tape({c},{},false),pm_open_ns+10*sec).reason=="session","lunch");
    require(event_group(d,1)=="anchor" && event_group(d+1,1)=="dynamic","trigger separation");
}

void regressions() {
    int failures = 0;
    auto check = [&](bool ok, const char* name) {
        if (!ok) { ++failures; std::cerr << "FAIL " << name << '\n'; }
    };
    Pair p{};
    p.open.requested = p.close.requested = 500;
    p.open.price = 1000; p.close.price = 1001;
    p.open.add(500,1000,0,d); p.close.add(500,1001,1,d+minute);
    check(std::abs(opportunity(p,{},0) - 1.59705) < 1e-10, "buy first D04");
    check(std::abs(opportunity(p,{},1) + 8.40045) < 1e-10, "sell first D04");
    Leg unit{};
    unit.requested = 10000;
    unit.price = 1000;
    unit.add(10000,1000,0,d);
    check(unit.fee(0) + unit.fee(1) == 680000000, "100k round trip");
    check(exit_time(pm_auction_ns - 17*sec)==0 && exit_time(am_close_ns - 10*sec)==0, "window");
    Request q{d,500,0,1,d,d};
    auto b = book(d+1,d+latency);
    auto later = book(d+2*sec+1,d+latency+2*sec);
    b.levels[1][0].qty = 500*scale;
    Tape fifo({b,later},{tick(2*sec+1,300,1)},false);
    Account acct(fifo);
    auto front = acct.execute(q,true);
    auto back = acct.execute({d+2*sec,500,0,2,d,d},true);
    check(!front.shares && !back.shares, "cross-frame FIFO");
    auto fresh = book(d+2,d+latency,1010);
    Tape bundled({fresh,b},{},false);
    check(Account(bundled).execute(q).price==1010, "latest event");
    Tape conflict({fresh,b,book(d+2,d+latency,1020)},{},false);
    check(!Account(conflict).execute(q).shares, "ambiguous frame");
    b.total_qty[0] = 201*scale;
    Tape invalid({b},{},false);
    check(!Account(invalid).execute(q).shares,"known total");
    require(!failures,"regressions");
}

void frozen_contract(bool emit_sample) {
    const std::string partition = "2024-10-08 XSHE 000001 ";
    const std::string stamp = std::to_string(d);
    const std::string clock = " " + stamp + " " + stamp + "\n";
    auto request = [&](std::string event, int id) {
        return partition + stamp + " " + event + " m 0 300 " + std::to_string(id) + clock;
    };
    auto parse = [&](const std::string& lines) {
        std::vector<Stock> stocks;
        std::vector<Inputs> inputs;
        std::istringstream in(lines);
        read_requests(in,"2024-10-08","XSHE",false,stocks,inputs);
        return inputs.at(0);
    };
    auto in = parse(request("b",2)+request("a",1));
    fails([&] { parse(request("a",1)+request("a",2)); });
    fails([&] { parse(request("a",1)+request("b",1)); });
    fails([&] { parse("2025-10-01 XSHE 000001 1"); });
    const auto entry = book(d+1,d+latency);
    const I c = exit_time(d);
    Tape t({counter(d-16*sec,1),counter(d,3),entry,book(c+1,c+latency,1010,1009),book(pm_auction_ns-2,pm_auction_ns-1)},
           {tick(10,200,1),tick(20,250,2)},false);
    auto orders = in.frozen;
    replay(orders,t,false);
    auto& a = orders[1];
    auto& b = orders[0];
    require(a.active.open.shares==300 && b.active.open.shares==150, "same-clock priority");
    require(a.active.close.shares==300 && b.active.pending()==150 &&
            b.mark_cents==999 && b.mark_r==pm_auction_ns-1,"pending valuation");
    require(a.passive.open.fills.size()==2 && a.passive.open.fills[0].shares==100 &&
            a.passive.open.fills[1].shares==200 && b.passive.open.shares==50,
            "partial receipt sequence");
    require(a.passive.open.fills.front().ack()==d+latency+11+ack_delay &&
            a.passive.open.fills.back().ack()==d+latency+21+ack_delay,
            "each receipt released separately");
    std::ostringstream csv;
    write_header(csv);
    Counts counts;
    process(csv,Stock{"000001","00"},in,t,counts,"2024-10-08","XSHE",false);
    const auto text = csv.str();
    if (emit_sample) std::cout << text;
    require(counts["intents"]==2 && counts["active_carry_shares"]==150 &&
            text.find("000001-1AO")!=std::string::npos && text.find("000001-2PC")!=std::string::npos &&
            text.find(":100:999:899100|")!=std::string::npos, "receipt contract");
    for (I end : {am_close_ns,pm_auction_ns}) {
        I when=end-17*sec;
        require(exit_time(when-1)==end-7*sec && !exit_time(when), "exact cutoff");
        auto late = parse(partition + std::to_string(when) + " late m 1 500 3" + clock);
        replay(late.frozen,t,false);
        auto& rejected = late.frozen.front();
        require(rejected.rejection=="no_exit_window" && !rejected.exit &&
                !rejected.active.open.arrival && !rejected.passive.open.shares,"retained rejection");
    }
    Tape sh({entry},{tick(1,800,1)},true);
    require(sh.trades.empty() && !Account(sh).execute(a.q,true).shares,"Shanghai clock");
    auto larger = entry;
    larger.levels[1][0].qty = 500*scale;
    const auto next = book(d+2*sec+1,d+latency+2*sec);
    Tape shared({larger,next},{tick(sec,200,1),tick(2*sec+1,650,2)},false);
    Account fifo(shared);
    require(fifo.execute(a.q,true).shares == 300 &&
            fifo.execute({d+2*sec,300,0,3,d,d},true).shares == 50, "FIFO residual");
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
    const I ledger = -14796899750LL;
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
int main(int argc, char** argv) {
    const bool emit_sample = argc == 2 && View(argv[1]) == "--sample";
    windows();
    if (argc == 2 && View(argv[1]) == "--fixture-sample") {
        const auto c = exit_time(d);
        Tape tape({counter(d-16*sec,1),counter(d,3),book(d+1,d+latency),
                   book(c+1,c+latency,1010,1009),book(pm_auction_ns-2,pm_auction_ns-1)},
                  {tick(10,200,1),tick(20,250,2)},false);
        Inputs inputs;
        inputs.times.emplace(decision_cutoffs[1],std::array<I,3>{0,d-5*sec,d-5*sec});
        Counts counts;
        write_header(std::cout);
        process(std::cout,Stock{"000001","00"},inputs,tape,counts,"2024-10-08","XSHE",true);
        return 0;
    }
    regressions();
    frozen_contract(emit_sample);
    verify();
    if (!emit_sample) std::cout << "clock, depth, cash, priority, queue and causality passed\n";
}
