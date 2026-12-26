#include "snapshot_source.hpp"

namespace {
using namespace assumed;
constexpr std::array<I,2> decisions{anchor,exit_decision};
constexpr I stop=exit_decision+2*latency;

View encode_book(const Snapshot& frame,Json& result) {
    Json book={{"event_ns",frame.e},{"received_ns",frame.r},{"official",frame.official}};
    for (int side:{0,1}) {
        I total=frame.total_qty[side];
        if (total<0 || total%scale) return "invalid_total";
        book[side ? "bid_total" : "ask_total"]=total/scale;
        Json levels=Json::array();
        I last=0;
        for (auto level:frame.levels[side]) {
            if (level.price==0 && level.qty==0) {
                levels.push_back({0,0});
                continue;
            }
            if (!valid(level) || level.price/10000>10000000 ||
                (last && (side ? level.price>=last : level.price<=last))) return "invalid_depth";
            last=level.price;
            levels.push_back({level.price/10000,level.qty/scale});
        }
        book[side ? "bids" : "asks"]=std::move(levels);
    }
    result=std::move(book);
    return "ok";
}

View reference(const Tape& tape,I cutoff,Json& book) {
    auto it=std::upper_bound(tape.receipts.begin(),tape.receipts.end(),cutoff,
        [](I r,const Tape::Receipt& x){ return r<x.r; });
    if (it==tape.receipts.begin()) return "no_reference";
    const auto& batch=*std::prev(it);
    if (batch.status(0)!="ok") return batch.status(0);
    return encode_book(tape.books.at(batch.index),book);
}

Json project(const Tape& tape,const std::string& day,const std::string& code,I d,bool post) {
    Json row={{"date",day},{"exchange",code[0]=='6' ? "XSHG" : "XSHE"},
              {"code",code},{"decision_ns",d}};
    Json book=nullptr;
    View reason;
    if (post) {
        const auto* batch=tape.arrival(d);
        reason=batch ? batch->status(d) : "no_fresh_book";
        if (reason=="ok") reason=encode_book(tape.books.at(batch->index),book);
        row["books"]=Json::array();
        if (reason=="ok") row["books"].push_back(std::move(book));
    } else {
        reason=reference(tape,d-sec,book);
        row["book"]=std::move(book);
        row["strength"]=nullptr;
        row["window_sha256"]=nullptr;
        if (d==anchor) {
            const auto w=signal(tape,d);
            if (!w.valid_window()) reason=w.reason;
            else if (reason=="ok") {
                row["strength"]=w.alignment;
                row["window_sha256"]=w.sha256;
                if (w.alignment==0) reason="neutral";
            }
        }
    }
    row["reason"]=reason;
    return row;
}

#ifdef ACCOUNT_FIXTURE
Snapshot sample(I r,I n) {
    Snapshot b{};
    b.e=r-ms; b.r=r; b.official=true;
    b.turnover=999*n*scale; b.volume=n*100*scale;
    b.levels[0][0]={10000000,250*scale};
    b.levels[1][0]={9990000,80*scale};
    b.total_qty={1000*scale,1000*scale};
    return b;
}

std::vector<Snapshot> fixture(View code,View variant) {
    if (code.starts_with("30")) return {};
    auto a=sample(anchor-16*sec,1);
    a.e=am_open_ns;
    const auto b=sample(anchor-9*sec,2),last=sample(anchor-sec,3);
    auto first=sample(anchor+latency,4),ref=sample(exit_decision-sec,5),close=sample(stop,6);
    close.e=stop-1;
    auto later=sample(anchor+5*sec,5);
    later.levels[0][0].price=9990000;
    later.levels[1][0].price=9980000;
    std::vector<Snapshot> rows{a,b,last};
    if (variant=="post") first.levels[0][0].qty+=scale;
    if (variant=="pre") rows.back().levels[1][0].qty+=scale;
    if (variant=="poison") {
        auto bad=last;
        bad.e=pm_open_ns+305*sec;
        rows.push_back(bad);
        bad.e=anchor+sec;
        rows.push_back(bad);
        bad.r=missing;
        rows.push_back(bad);
    }
    if (code.starts_with("60")) {
        auto conflict=first;
        conflict.levels[0][0].qty+=scale;
        rows.push_back(conflict);
        rows.push_back(close);
    }
    if (code.starts_with("688")) {
        rows.erase(rows.begin());
        first.levels[0][2]={10020000,200*scale};
        close.levels[0][0].price=10000001LL*10000;
    }
    rows.insert(rows.end(),{first,later,ref,close,sample(stop+sec,7),sample(pm_open_ns+sec,8)});
    return rows;
}
#endif

void run(const std::string& day,View mode) {
    I r=0,a=0;
    auto stocks=read_roster(day,true,r,a);
    Metrics metrics;
    std::map<std::string,ClockStats> clocks;
    std::array<std::array<std::vector<std::string>,2>,2> blocks;
    Json report={{"day",day},{"mode",mode},{"start_ns",am_open_ns},{"end_exclusive_ns",stop}};
#ifndef ACCOUNT_FIXTURE
    doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",2);
    Source source(gateway);
    auto intervals=[](size_t,size_t) {
        return std::vector<TimeIntervalSec>{{int(am_open_ns/sec),int(stop/sec)}};
    };
#endif
    for (size_t base=0;base<stocks.size();) {
        auto pool=Pool(stocks).subspan(base);
        pool=pool.first(width(pool,"snapshot"));
        std::vector<std::vector<Snapshot>> raw(pool.size());
#ifndef ACCOUNT_FIXTURE
        load_with_intervals<Snapshot>(source,day,"snapshot",base,pool,raw,metrics,4,
                                      am_open_ns/sec,stop/sec,intervals,32000);
#endif
        for (size_t j=0;j<pool.size();++j) {
            const auto& code=pool[j].code;
            auto& stats=clocks[code.substr(0,2)];
#ifdef ACCOUNT_FIXTURE
            auto all=fixture(code,mode);
            Tape full(all,{},code[0]=='6');
            for (auto& x:all) if (x.e>=am_open_ns && x.e<stop) raw[j].push_back(x);
            metrics.retained+=raw[j].size();
            metrics.max_stock_rows=std::max<U>(metrics.max_stock_rows,raw[j].size());
#endif
            stats.observe(raw[j]);
            Tape tape(std::move(raw[j]),{},code[0]=='6');
            stats.accepted(tape);
            for (int k:{0,1}) for (int post:{0,1}) {
                auto row=project(tape,day,code,decisions[k],post);
#ifdef ACCOUNT_FIXTURE
                require(row==project(full,day,code,decisions[k],post),"prefix equivalence");
#endif
                auto line=row.dump()+"\n";
                require(line.size()<=2048,"account row");
                blocks[post][k].push_back(std::move(line));
            }
        }
        base+=pool.size();
    }
    for (auto& phase:blocks) {
        Output out;
        for (const auto& block:phase) for (const auto& line:block) out.send(line);
        const auto sha=out.digest();
        std::cout<<"END "<<sha<<std::endl;
        std::string ack;
        require(bool(std::cin>>ack) && ack==sha,"unsigned feed");
    }
    for (auto& [board,c]:clocks) report["clock_by_board"][board]=c.json();
    report["rows"]=metrics.retained;
    report["max_stock_rows"]=metrics.max_stock_rows;
    report["queries"]=metrics.sql.query_count;
    report["max_bytes"]=metrics.sql.max_completed_query_bytes;
    report["max_rows"]=metrics.sql.max_completed_query_rows;
#ifdef ACCOUNT_FIXTURE
    report["source"]="synthetic";
    report["prefix_comparisons"]=stocks.size()*4;
#else
    report["source"]="l2.snapshot";
    report["source_sha256"]=source.digest();
#endif
    std::cout<<report.dump()<<std::endl;
}
}

int main(int argc,char** argv) try {
    t0::require(argc==3,"day and mode");
    const t0::View mode=argv[2];
#ifdef ACCOUNT_FIXTURE
    t0::require(mode=="synthetic" || mode=="poison" || mode=="pre" || mode=="post","fixture mode");
#else
    t0::require(mode=="snapshot","snapshot only");
#endif
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    std::cout.exceptions(std::ios::badbit|std::ios::failbit);
    run(argv[1],mode);
} catch (const std::exception& e) {
    std::cerr<<e.what()<<'\n';
    return 1;
}
