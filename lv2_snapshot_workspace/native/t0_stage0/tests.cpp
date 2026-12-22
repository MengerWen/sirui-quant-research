#include "reader.hpp"
#include "columns.hpp"
#include <iostream>
#include <numeric>
#include <random>
#include <set>

extern "C" const char* doris_select(const char*,std::size_t,int*) noexcept;

namespace {
using namespace t0;
const std::string day = "2024-06-03";
const Stock stock{"600001","XSHG.main.other",100,99*scale,90*scale,false};

template<class F> void rejects(F f) {
    try { f(); } catch (const std::exception&) { return; }
    throw std::runtime_error("negative control incorrectly accepted");
}

void time_contract() {
    require(cutoffs.size()==90 && bin(start)==0 && bin(560*minute)==1 &&
        bin(565*minute)==2 && bin(570*minute)==3 && bin(t0::close)==89,"cutoff boundary");
    require(timestamp(day+" 09:15:00.001000",day) == start+ms,"fractional clock");
    require(timestamp("2024-06-02 23:59:59.999",day,true)==-ms,"prior day");
    rejects([]{validate_day("2024-02-30");});
    rejects([]{validate_day("2025-10-01");});
    rejects([]{timestamp("2024-06-04 09:15:00",day);});
    rejects([]{bin(t0::close+1);});
    Clock c;
    for (std::size_t i=0; i+1<limits.size(); ++i) c.sample(start,start+limits[i]);
    c.sample(start,start+3600*sec+1);
    c.sample(start,missing);
    c.sample(start,-ms);
    c.sample(start,start-ms);
    c.sample(start,86400*sec);
    require(c.rows==27 && c.r_null==1 && c.early==2 && c.other_day==2 && c.equal==1
            && c.causal==23 && std::all_of(c.latency.begin(),c.latency.end(),[](U n){return n==1;}),
            "clock histogram differs");
}

void book_contract() {
    Snapshot s;
    s.e = 570*minute;
    s.r = s.e + ms;
    s.official = true;
    s.cancel = {10*scale,30*scale};
    s.levels[0][0] = {101*scale,500*scale};
    s.levels[0][1] = {102*scale,10000*scale};
    s.levels[1][0] = {99*scale,500*scale};
    s.levels[1][1] = {98*scale,10000*scale};
    auto later = s;
    later.e += ms;
    later.r += ms;
    later.cancel = {12*scale,0};
    std::vector<Snapshot> rows{later,s};
    auto result = snapshots(stock,rows)[3];
    std::vector<SnapshotClock> sc;
    std::vector<SnapshotBook> sb;
    for (const auto& r : rows) {
        sc.push_back({r.e, r.r, r.cancel, r.turnover, r.volume, r.official});
        sb.push_back({r.e, r.total_qty, r.levels});
    }
    require(flatten(snapshots(stock,rows)) == flatten(snapshots_split(stock,sc,sb)),
            "split snapshot parity");
    const auto& buy = result.book.sides[0];
    require(result.clock.same_second==1 && result.clock.same_10ms==1 &&
            result.delta[0]==2*scale && result.reset[1]==1,"pulse or delta");
    require(buy.cost[0]==100*scale && result.book.half_spread==100*scale &&
            buy.cost[1]==U(std::llround((100000.L/(500+49500.L/102)/100-1)*10000*scale)) &&
            buy.count[4]==1 && std::is_sorted(buy.cost.begin(),buy.cost.end()) &&
            buy.matched_cost==buy.cost,"cash sweep");
    s.levels[0]={};
    rows={s};
    result=snapshots(stock,rows)[3];
    require(!result.book.valid && result.book.sides[0].locked==1 &&
            result.book.sides[0].insufficient[0]==1 && !result.book.sides[1].count[0],"lock");
    s.total_qty[0]=scale;
    rows={s};
    require(snapshots(stock,rows)[3].book.sides[0].unknown==1,"phantom lock");
    s.levels[0][0]={missing,missing};
    rows={s};
    require(snapshots(stock,rows)[3].book.sides[0].unknown==1,"null side");
    later.e = s.e;
    rows={s,later};
    require(snapshots(stock,rows)[3].book.ambiguous==1,"equal E conflict");
    std::mt19937 gen(41);
    for (int k=0; k<1000; ++k) {
        for (int j=0; j<10; ++j) for (int d=0; d<2; ++d)
            s.levels[d][j] = {(10000+(d?-1:1)*(j+1))*10000,(I(gen()%3000)+1)*scale};
        rows={s};
        const auto b = snapshots(stock,rows)[3].book;
        for (const auto& side : b.sides) {
            require(std::is_sorted(side.insufficient.begin(),side.insufficient.end()),"depth");
            U prev=0;
            for (std::size_t j=0; j<5; ++j) {
                require(side.count[j]+side.insufficient[j]==1,"coverage");
                if (side.count[j]) {
                    require(side.cost[j]>=prev && side.cost[j]>=b.half_spread,"monotonicity");
                    prev=side.cost[j];
                }
            }
        }
    }
}

void sse_contract() {
    const I t=570*minute;
    std::vector<Event> data;
    auto add = [&](I lag,Kind kind,I id,int side,I qty,I ask=0) {
        data.push_back({t+lag,t+lag,1,I(data.size()+1),qty,100*scale,id,ask,kind,side});
    };
    add(0,Kind::order,1,1,5000);
    add(ms,Kind::trade,2,0,300,1);
    add(ms,Kind::trade,2,0,100,1);
    add(ms,Kind::order,2,0,100);
    add(1001*ms,Kind::cancel,2,0,100);
    add(1001*ms,Kind::order,3,0,100);
    add(2000*ms,Kind::trade,4,0,100,1);
    add(2001*ms,Kind::order,5,0,100);
    add(2501*ms,Kind::order,6,0,100);
    data.push_back(data.back());
    std::reverse(data.begin(),data.end());
    auto stats=events(data)[3];
    const auto& b=stats.sides[0];
    require(b.submissions==5 && b.active_trades==3 && b.active_money==50000*scale &&
        b.observed_money==90000*scale && b.residual_money==40000*scale &&
        b.cancel_money==10000*scale && b.ages[2]==1 && b.opened[1]==1 &&
        b.live[0]==3 && b.live[1]==0 && stats.sides[1].live[3]==1 &&
        b.pairs_1s==1 && b.pairs_1500ms==2 && stats.duplicate==1 &&
        std::accumulate(stats.gaps.begin(),stats.gaps.end(),U{})==8, "SSE reconstruction");
    data.back().qty=101;
    rejects([&]{events(data);});
    data.clear();
    for (I dt : {0LL,100000000LL,1000000000LL,1500000000LL,3110000000LL,10000000000LL}) {
        add(0,Kind::order,10,0,1);
        add(dt,Kind::cancel,10,2,1);
        const auto a=events(data)[3].sides[0].ages;
        const std::array<I,6> bounds{0,100*ms,sec,1500*ms,3110*ms,10*sec};
        require(a[std::find(bounds.begin(),bounds.end(),dt)-bounds.begin()]==1,"age endpoints");
        data.clear();
    }
    // STAR Market 2% price-cage deferred order released into active sweep + passive residual fill.
    add(0,Kind::order,100,0,258);
    add(10*ms,Kind::order,101,1,200);
    add(20*ms,Kind::order,102,1,50);
    add(90*sec,Kind::trade,100,0,200,101);
    add(90*sec,Kind::trade,100,0,50,102);
    add(90*sec+ms,Kind::trade,100,1,8,103);
    const auto cage = events(data);
    require(cage[3].sides[0].submissions==1 && cage[4].sides[0].active_trades==2 &&
            cage[4].sides[0].ended[0]==1 && cage[4].sides[0].live[0]==0, "STAR price-cage conservation");
    data.clear();
}

struct SplitGateway {
    doris::Page read(const Json& spec,doris::QueryMetrics& m) const {
        ++m.query_count;
        if (m.query_count<=2) return {{},0,true};
        require(spec.at("codes").size()==1,"missing split");
        return {std::make_unique<char[]>(1),0,false};
    }
};

struct FixedPageGateway {
    std::string body;
    doris::Page read(const Json&,doris::QueryMetrics& m) const {
        ++m.query_count;
        auto buf = std::make_unique<char[]>(body.size()+1);
        std::copy(body.begin(),body.end(),buf.get());
        buf[body.size()] = '\0';
        return {std::move(buf),body.size(),false};
    }
};

void reader_contract() {
    require(max_stock_rows_limit >= 32'000'000 && sizeof(Event) == 72, "row limit or Event size contract");
    std::array<Stock,2> pool{stock,stock};
    pool[1].code="605999";
    const auto query=spec(day,"snapshot",pool,start/sec,t0::close/sec+1);
    require(query["columns"].size()==50 && width(pool,"snapshot")==2,"projection or sparse pool");
    const auto input=query.dump();
    int rc=1;
    const std::string sql=doris_select(input.data(),input.size(),&rc);
    require(!rc && sql.find("source_event_time")!=sql.npos && sql.find("15:00:01")!=sql.npos
        && sql.find("ORDER BY")==sql.npos && sql.find(" IN ")==sql.npos,"SQL shape");
    const auto book_q=spec(day,"snapshot_book",pool,start/sec,t0::close/sec+1).dump();
    int rc_book=1;
    const std::string sql_book=doris_select(book_q.data(),book_q.size(),&rc_book);
    require(!rc_book && sql_book.size() < 16384 && sql_book.find("09:19:45")!=sql_book.npos
        && sql_book.find("15:00:01")!=sql_book.npos,"90-window book SQL contract");
    Metrics m;
    Buffers<Snapshot> slots(2);
    load<Snapshot>(SplitGateway{},day,"snapshot",pool,slots,m,2);
    require(m.splits==2 && m.sql.query_count==5,"gateway bisection");
    std::string line=stock.code+"\t"+day+" 15:00:00\tNULL\t0\t0\t0\t0\t0\t0\tOFFICIAL_MDDATE_MDTIME";
    for (int i=0; i<40; ++i) line+="\t0.000000";
    line+="\n";
    auto data=parse<Snapshot>(line+stock.code+"\t"+day+" 15:00:00.001\n",day,"snapshot",pool);
    require(data[0].size()==1 && data[0][0].r==missing && data[1].empty(),"t0::close bound");
    const auto sample=stock.code+"\t"+day+" 09:15:00\t\\N\t1\t2\t100\tB\t7\t10.01\n";
    auto adds=parse<Event>(sample,day,"order",pool);
    require(adds[0].size()==1 && adds[0][0].price==10010000,"order decode");
    rejects([&]{parse<Event>(sample.substr(0,sample.size()-1),day,"order",pool);});
    Buffers<Event> bounded(2);
    Metrics bm;
    load<Event>(FixedPageGateway{sample+sample},day,"order",pool,bounded,bm,1,start/sec,t0::close/sec+1,2);
    require(bounded[0].size()==2 && bm.max_stock_rows==2,"exact row limit allowed");
    bool caught=false;
    try {
        load<Event>(FixedPageGateway{sample},day,"order",pool,bounded,bm,1,start/sec,t0::close/sec+1,2);
    } catch (const std::runtime_error& err) {
        caught=true;
        const std::string msg=err.what();
        require(msg.find("date=2024-06-03")!=std::string::npos &&
                msg.find("table=order")!=std::string::npos &&
                msg.find("current_rows=2")!=std::string::npos &&
                msg.find("add_rows=1")!=std::string::npos &&
                msg.find("limit=2")!=std::string::npos &&
                msg.find(stock.code)==std::string::npos &&
                msg.find(pool[1].code)==std::string::npos,
                "admission diagnostic leaked code or missed fields");
    }
    require(caught && bounded[0].size()==2,"row limit fail-closed");
    const auto schema=names<EventStats>();
    require(std::set<std::string>(schema.begin(),schema.end()).size()==schema.size(),"schema");
    require(flatten(events(adds[0])).size()==schema.size()*intervals,"shape");
}
}
int main() {
    time_contract();
    book_contract();
    sse_contract();
    reader_contract();
    std::cout<<"clock, book (1000 random ladders), SSE and gateway contracts passed\n";
}
