#include "prior.hpp"
#include "t0_stage0/reader.hpp"
#include <iostream>

namespace {
using namespace assumed;
constexpr I d=anchor,c=d-sec;
Snapshot snap(I r,I n,I ask=1000) {
    Snapshot b{};
    b.r=r; b.e=r-ms; b.official=true;
    b.turnover=999*n*scale; b.volume=n*100*scale;
    b.levels[1][0]={9990000,80*scale};
    b.levels[0][0]={ask*10000,250*scale};
    return b;
}
void reader_test() {
    const std::string day="2024-09-25";
    const std::vector<Stock> stocks{{"000001","00",0},{"000002","00",0}};
    auto row=[&](View code,View e,View r,int shares) {
        std::ostringstream line;
        line << code << '\t' << day << ' ' << e << '\t' << r
             << "\t0\t0\t1000\t1000\t999\t100\tOFFICIAL_MDDATE_MDTIME";
        for (int side:{0,1}) for (int field:{0,1}) for (int i=0;i<10;++i)
            line << '\t' << (i ? 0 : field ? shares : side ? 9.99 : 10.);
        return line.str()+"\n";
    };
    const auto r=day+" 09:35:04.000000001";
    const auto page=row("000001","09:35:03",r,100)+row("000001","09:35:03",r,600)+
        row("000002","09:35:03",r,200)+row("000001","09:35:00",day+" 00:00:00",100)+
        row("000001","00:00:00",r,100)+row("000002","09:35:00","NULL",100);
    auto data=parse<Snapshot>(page,day,"snapshot",stocks);
    require(data[0].size()==3 && data[1].size()==2 && data[0][2].r==0,"midnight");
    Tape first(data[0],{},false),second(data[1],{},false);
    require(first.ambiguous==1 && first.books.empty() && second.books.size()==1 &&
            second.books[0].r==c+1 && second.books[0].e==c-sec && second.missing_receipts==1,
            "per-stock ambiguity and local clock");
    require(timestamp(day+" 13:00:00",day)==pm_open_ns &&
            timestamp(day+" 11:30:00",day)==am_close_ns &&
            timestamp("2024-09-26 00:00:00",day,true)==86400*sec,"local sessions");
    bool refused=false;
    try { timestamp(day+" 09:35:04+08:00",day,true); }
    catch (const std::exception&) { refused=true; }
    require(refused,"ambiguous explicit offset");
}

void prior_test() {
    auto open=prior_entry({snap(d+latency,4)},d,0,100);
    assumed::Book closing{snap(exit_decision+latency,5)};
    auto part=reverse(open,closing,0,false);
    require(part.shares==80 && part.cash==80*999 && part.fee(1)==80*999*59 &&
            part.arrival==exit_decision+latency,"partial sale");
    auto sale=prior_entry({snap(d+latency,4)},d,1,100);
    require(reverse(sale,closing,1,false).reason=="odd_lot","residual");
    closing.frame.levels[1][0].qty=200*scale;
    auto full=prior_entry(closing,exit_decision,1,200);
    require(full.shares==200 && reverse(full,closing,1,true).reason=="ack_pending","late ack");
    auto b=snap(d+latency,4);
    b.levels[1][0].qty=200*scale;
    auto star=prior_entry({b},d,1,200);
    auto buy=reverse(star,closing,1,true);
    require(buy.shares==200 && buy.fee(0)==1800000 && buy.ack()==exit_decision+latency+ack_delay,
            "confirmed STAR buyback");
    b.levels[0][0].qty=0;
    require(prior_entry({b},d,0,100).reason=="no_quote","zero quantity");
    b.levels[0][0].qty=25*scale;
    b.levels[0][2]={10020000,500*scale};
    require(prior_entry({b},d,0,100).shares==25,"missing level");
    require(reverse(open,{},0,false).reason=="no_fresh_book" &&
            reverse(open,{closing.frame,true},0,false).reason=="same_r","missing or duplicate exit");
    auto a=snap(c-16*sec,1),last=snap(c,2);
    auto original=signal(Tape({a,last,closing.frame},{},false),d);
    closing.frame.levels[1][0].qty=0;
    require(original.valid_window() && signal(Tape({a,last,closing.frame},{},false),d).sha256==
            original.sha256 && !reverse(open,closing,0,false).shares,"exit poison");
    last.volume+=1;
    require(signal(Tape({a,last},{},false),d).reason=="counter_units","amount scale");
}

void clock_cases() {
    auto a=snap(d-16*sec,1),b=snap(d-9*sec,2),last=snap(d-sec,3);
    const auto clean=signal(Tape({a,b,last},{},false),d);
    bool pass=clean.valid_window();
    auto delayed=a;
    delayed.e=am_open_ns;
    require(signal(Tape({delayed,b,last},{},false),d).valid_window() &&
            signal(Tape({b,last},{},false),d).reason=="no_predecessor","opening dependency");
    for (I when:{d,exit_decision}) {
        auto first=snap(when+latency,4);
        auto better=snap(when+5*sec,5,998);
        better.levels[1][0].price=9970000;
        auto invalid=first;
        invalid.total_qty[0]=scale;
        Tape damaged({invalid,better},{},false);
        require(!candidate(damaged,when).frame.r &&
                Account(damaged).execute({when,100,0,1,when,when}).reason=="excess_depth",
                "first bad depth");
        auto poison=first;
        poison.e=pm_open_ns;
        Tape healthy({poison,first,better},{},false);
        require(candidate(healthy,when).frame==first && healthy.raw.front().count==2 &&
                healthy.raw.front().causal==1,"raw count and valid clock");
        for (I qty:{250,251}) {
            auto other=first;
            other.levels[0][0].qty=qty*scale;
            Tape t({first,other,better},{},false);
            auto k=candidate(t,when);
            auto leg=prior_entry(k,when,0,100);
            auto active=Account(t).execute({when,100,0,1,when,when});
            auto closed=when==d ? Leg{} : reverse(prior_entry({snap(d+latency,4)},d,0,100),k,0,false);
            std::cout << when << " qty=" << qty << " prior=" << leg.reason
                      << " active=" << active.shares << " exit=" << closed.shares << '\n';
            pass &= !leg.shares && !active.shares && leg.reason=="same_r"
                    && (when!=exit_decision || !closed.shares);
        }
    }
    for (I event:{pm_open_ns+305*sec,d+sec}) {
        auto poison=last;
        poison.e=event;
        auto seen=signal(Tape({a,b,last,poison},{},false),d);
        std::cout << event << " reason=" << seen.reason << " stable=" << (seen.sha256==clean.sha256) << std::endl;
        pass &= seen.valid_window() && seen.sha256==clean.sha256 && seen.alignment==clean.alignment;
        require(!witness(Tape({a,b,last,poison},{},false),c).valid_window(),"strict evidence");
        poison.r-=ms;
        require(signal(Tape({a,b,last,poison},{},false),d).sha256==clean.sha256,"isolated future");
        pass &= !signal(Tape({a,poison},{},false),d).valid_window();
    }
    require(pass,"first receipt and future isolation");
}

void test() {
    auto a=snap(c-15*sec,1),b=snap(c-8*sec,2),last=snap(c,3);
    auto measure=[](std::vector<Snapshot> rows) { return signal(Tape(rows,{},false),d); };
    const auto w=measure({a,b,last});
    require(w.valid_window() && w.last_r==c && w.frames==3 && w.alignment<0,"cutoff");
    auto changed=snap(c+1,4,1500);
    auto future=snap(d+latency,5,2000);
    require(measure({a,b,last,changed,snap(d,5,1900),future}).sha256==w.sha256,"suffix");
    require(witness(Tape({a,b,last,changed},{},false),d).sha256!=w.sha256,"wrong cutoff");
    require(measure({b,last}).reason=="no_predecessor","baseline");
    require(measure({a,b,last,last}).reason=="same_r","duplicate");
    auto old=b; --old.e;
    require(measure({a,old,b,last}).reason=="same_r","same receipt");
    auto clash=b; ++clash.volume;
    require(measure({a,clash,b,last}).reason=="conflict","conflict");
    auto stale=b; stale.e=a.e-1;
    require(measure({a,stale,last}).reason=="stale_event","event inversion");
    require(measure({last,b,a}).sha256==w.sha256,"unordered SQL pages");
    require(signal(Tape({a,b,last},{},false),pm_open_ns+15*sec).reason=="session","lunch");
    auto flat=last; flat.turnover=a.turnover; flat.volume=a.volume;
    require(measure({a,flat}).valid_window() && measure({a,flat}).alignment==0,"neutral");
    auto attempt=[](Snapshot frame,int side=0) {
        auto k=candidate(Tape({frame},{},false),d);
        return probe(k,d,side,100,am_open_ns-2,am_open_ns-1);
    };
    for (I r:{d+latency-1,d+2*latency+1}) require(!attempt(snap(r,5)).shares,"outside");
    for (I r:{d+latency,d+2*latency}) {
        auto buy=attempt(snap(r,5)),sell=attempt(snap(r,5),1);
        require(buy.shares==100 && buy.fee(0)==900000 && buy.ack()==r+ack_delay &&
                sell.shares==80 && sell.fee(1)==80*999*59,"independent fees");
    }
    auto near=snap(am_close_ns-1,5);
    require(!candidate(Tape({near},{},false),am_close_ns-2*sec).frame.r,"late arrival");
    require(!probe(candidate(Tape({future,future},{},false),d),d,0,100,1,2).shares,"bundled arrival");
}
}
int main() {
    clock_cases();
    reader_test();
    prior_test();
    test();
    std::cout << "cutoff, prefix, gaps, ordering, session, independent active probes passed\n";
}
