#include "assumed.hpp"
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
    test();
    std::cout << "cutoff, prefix, gaps, ordering, session, independent active probes passed\n";
}
