#include "day_pre.hpp"
#include <fstream>

namespace {
using namespace day_pre;
struct Fixture {
    bool projection;
    mutable Capture capture;
    mutable std::map<I,I> triggers;
    struct Page {
        std::string text;
        bool exceeded{};
        View view() const { return text; }
    };
    Page read(const Json& spec,doris::QueryMetrics& m) const {
        require(spec.at("table")=="snapshot" && spec.at("columns")==t0::projection("snapshot")
            && spec.at("data_time_intervals").size()==2 && spec.at("codes").size()==1,"scope");
        ++m.query_count;
        const std::string code=spec.at("codes").at(0),day=spec.at("date");
        capture={day,code[0]=='6'?"XSHG":"XSHE",code,{},{}};
        triggers.clear();
        if (code=="300001") return {};
        std::ostringstream os;
        I n=0;
        for (I e=am_open_ns;e<pm_auction_ns;e+=3*sec) {
            if (!end_of_session(e)) continue;
            I r=e+100*ms;
            if (code[0]=='0' && e<am_close_ns && day!="2024-09-25")
                r=day=="2024-07-09"?8*3600*sec:16*3600*sec;
            ++n;
            auto line=[&](bool conflict) {
                std::ostringstream row;
                row<<code<<'\t'<<day<<' '<<clock_text(e/sec)<<'\t'<<day<<' '<<clock_text(r/sec)
                   <<(r%sec?".100":".000")<<"\t0\t0\t5000\t5000\t"<<n*1000<<'\t'<<n*100
                   <<"\tOFFICIAL_MDDATE_MDTIME";
                for (int side:{0,1}) {
                    for (int i=0;i<10;++i) row<<'\t'<<std::fixed<<std::setprecision(2)
                        <<(side?999-i:1000+i)/100.;
                    for (int i=0;i<10;++i) row<<'\t'<<(side?200:100)+conflict;
                }
                os<<row.str()<<'\n';
                return row.str();
            };
            auto text=line(false);
            if (code=="000001" && e==anchor-11*sec && day=="2024-09-25") line(true);
            Cells cells{text};
            cells.take();cells.take();
            capture.arrivals.emplace(r,Arrival{read_snapshot(cells,e,day),n,r+10*ms});
            if (r>=tail_start && r<pm_auction_ns) triggers[r]=r+50*ms;
        }
        auto barrier=[&](I d) {
            auto lo=capture.arrivals.upper_bound(d-15*sec),hi=capture.arrivals.upper_bound(d);
            if (lo==capture.arrivals.begin()) return;
            capture.barriers[d]={d,d,std::prev(lo)->second.sequence,std::prev(hi)->second.sequence,d};
        };
        for (I d:decision_cutoffs_v5) barrier(d);
        for (auto [r,d]:triggers) barrier(d);
        if (code=="688001") capture.barriers.at(anchor).completed+=ms;
        return {os.str()};
    }
};

void controls() {
    const std::string day="2024-09-25",code="000001";
    auto make=[](I r,I n) {
        Snapshot b{};
        b.r=r;b.e=r-ms;b.official=true;
        b.levels[0][0]={10*scale,50*scale};
        b.levels[1][0]={9990000,80*scale};
        b.total_qty={100*scale,100*scale};
        b.volume=n*scale;b.turnover=10*n*scale;
        return b;
    };
    auto a=make(anchor-16*sec,1),b=make(anchor-9*sec,2),c=make(anchor-sec,3);
    auto changed=b;changed.levels[0][0].qty+=scale;
    Tape early({a,b,changed,c},{},false);
    require(!witness(early,anchor,true).valid_window() && latest(early,anchor,3*sec).reason=="ok","independent reference");
    changed=c;changed.levels[0][0].qty+=scale;
    require(latest(Tape({a,b,c,changed},{},false),anchor,3*sec).reason!="ok","latest conflict");
    require(latest(early,anchor,sec).reason=="stale","event age");
    auto proof=[&](std::vector<Snapshot> rows) {
        std::ostringstream out;
        emit(out,day,code,Tape(std::move(rows),{},false),anchor,-1,0,nullptr,3*sec);
        return out.str();
    };
    auto poison=c;poison.e=pm_open_ns;
    require(proof({a,b,c})==proof({a,b,c,make(anchor+sec,4)}),"future beyond anchor");
    const auto bad=Tape({a,b,c,poison},{},false);
    require(witness(bad,anchor,true).sha256==witness(Tape({a,b,c},{},false),anchor,true).sha256
            && latest(bad,anchor,3*sec).reason=="ok","invalid clock isolation");
}

} // namespace

int main(int argc,char** argv) {
    controls();
    require(argc==4,"DAY synthetic|projection OUTPUT");
    const std::string day=argv[1],mode=argv[2];
    require(mode=="synthetic" || mode=="projection","mode");
    Fixture fixture{mode=="projection",{},{}};
    std::ofstream out(argv[3]);
    std::vector<Stock> stocks;
    for (std::string code:{"000001","300001","600001","688001"})
        stocks.push_back({code,code.substr(0,2),0});
    Metrics m;
    const Json clocks=stream(fixture,day,stocks,m,[&](const auto& code) {
        require(fixture.capture.code==code,"capture");
        return fixture.projection?Evidence{}:Evidence{&fixture.capture,fixture.triggers};
    },6*sec,out);
    out.close();
    require(bool(out) && m.sql.query_count==4,"write");
    require(clocks.at("30").at("empty")==1,"no quote retained");
    require(clocks.at("00").at("outside")==(day=="2024-09-25"?0:2400),"AM clock quarantine");
    std::cout<<Json{{"date",day},{"mode",mode},{"rows",m.retained},{"clocks",clocks}}<<'\n';
}
