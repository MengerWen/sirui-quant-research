#include "snapshot_source.hpp"

namespace assumed {
#ifdef ASSUMED_SYNTHETIC
std::vector<Snapshot> synthetic(View code) {
    if (code.starts_with("30")) return {};
    std::set<I> times;
    for (I d: decision_cutoffs_v5)
        for (I delta: {-17,-10,-1,3}) times.insert(d+delta*sec);
    std::vector<Snapshot> result;
    I n=0;
    for (I r: times) {
        Snapshot b{};
        b.e=r-ms;
        b.r=r;
        b.official=true;
        b.volume=(++n)*100*scale;
        b.turnover=n*999*scale;
        b.levels[0][0]={1000*10000,50*scale};
        b.levels[0][1]={1001*10000,200*scale};
        b.levels[1][0]={999*10000,75*scale};
        result.push_back(b);
    }
    return result;
}
#endif

void run(const std::string& day,bool prior) {
    I received=0,available=0;
    auto stocks=read_roster(day,prior,received,available);
    Metrics metrics;
    std::map<std::string,ClockStats> clocks;
#ifndef ASSUMED_SYNTHETIC
    doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",2);
    Source source(gateway);
    auto intervals=[](size_t,size_t) {
        return std::vector<TimeIntervalSec>{{int(am_open_ns/sec),int(680*60+7)},
                                           {int(pm_open_ns/sec),int(890*60+7)}};
    };
#endif
    auto exchange=[](const std::string& code) { return code[0]=='6' ? "XSHG" : "XSHE"; };
    std::vector<Book> future;
    future.reserve(stocks.size()*decision_cutoffs_v5.size());
    Output signals;
    signals.send(std::string(key)+std::string(score_fields)+"\n");
    for (size_t base=0;base<stocks.size();) {
        auto pool=Pool(stocks).subspan(base);
        pool=pool.first(width(pool,"snapshot"));
        std::vector<std::vector<Snapshot>> raw(pool.size());
#ifdef ASSUMED_SYNTHETIC
        for (size_t j=0;j<pool.size();++j) {
            raw[j]=synthetic(pool[j].code);
            if (prior && pool[j].code.starts_with("60"))
                for (auto& b:raw[j]) b.levels[1][0].qty=100*scale;
            metrics.retained+=raw[j].size();
        }
#else
        load_with_intervals<Snapshot>(source,day,"snapshot",base,pool,raw,metrics,4,
            am_open_ns/sec,890*60+7,intervals,32000);
#endif
        for (size_t j=0;j<pool.size();++j) {
            const auto& code=pool[j].code;
            if (prior) clocks[code.substr(0,2)].observe(raw[j]);
            const Tape tape(std::move(raw[j]),{},code[0]=='6');
            if (prior) clocks[code.substr(0,2)].accepted(tape);
            std::ostringstream block;
            for (I d:decision_cutoffs_v5) {
                auto w=signal(tape,d);
                for (int side:{0,1}) {
                    prefix(block,day,exchange(code),code,d,side);
                    score(block,w,d,side);
                }
                future.push_back(candidate(tape,d));
            }
            signals.send(block.str());
        }
        base+=pool.size();
    }
    const auto hash=signals.digest();
    std::cout << "END " << hash << std::endl;
    std::string ack;
    require(bool(std::cin>>ack) && ack==hash,"unsigned signal roster");
    Output probes;
    probes.send(std::string(key)+std::string(fill_fields)+"\n");
    std::vector<Leg> opens;
    if (prior) opens.reserve(2*stocks.size());
    size_t k=0;
    for (const auto& stock:stocks) {
        const auto& code=stock.code;
        std::ostringstream block;
        for (I d:decision_cutoffs_v5) {
            const auto& book=future.at(k++);
            for (int side:{0,1}) {
                const I size=code.starts_with("688") ? 200 : 100;
                auto l=prior ? prior_entry(book,d,side,size) : probe(book,d,side,size,received,available);
                if (prior && d==anchor) opens.push_back(l);
                prefix(block,day,exchange(code),code,d,side);
                fill(block,l,side);
            }
        }
        probes.send(block.str());
    }
    const auto probe_hash=probes.digest();
    std::cout << "END " << probe_hash << std::endl;
    if (prior) {
        require(bool(std::cin>>ack) && ack==probe_hash,"unsigned entry probes");
        Output exits;
        exits.send(std::string(key)+std::string(exit_fields)+"\n");
        for (size_t i=0;i<stocks.size();++i) {
            const auto& code=stocks[i].code;
            std::ostringstream block;
            for (int side:{0,1}) exit_row(block,day,exchange(code),code,side,
                                         opens.at(2*i+side),future.at(i*decision_cutoffs_v5.size()+11));
            exits.send(block.str());
        }
        std::cout << "END " << exits.digest() << '\n';
    }
    Json report={{"day",day},{"stocks",stocks.size()},{"rows",metrics.retained},
                 {"queries",metrics.sql.query_count},{"max_bytes",metrics.sql.max_completed_query_bytes},
                 {"max_rows",metrics.sql.max_completed_query_rows},{"max_stock_rows",metrics.max_stock_rows},
                 {"book_cache_bytes",future.capacity()*sizeof(Book)}};
    for (const auto& [board,stats]:clocks) report["clock_by_board"][board]=stats.json();
#ifdef ASSUMED_SYNTHETIC
    report["source"]="synthetic";
#else
    report["source"]="l2.snapshot";
    report["source_sha256"]=source.digest();
#endif
    std::cout << report.dump() << std::endl;
}
} // namespace assumed

int main(int argc,char** argv) try {
#ifdef ASSUMED_SYNTHETIC
    t0::require((argc==3 || argc==4) && t0::View(argv[2])=="synthetic","local fixtures only");
#else
    t0::require((argc==3 || argc==4) && t0::View(argv[2])=="snapshot","snapshot mode only");
#endif
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    std::cout.exceptions(std::ios::badbit|std::ios::failbit);
    t0::require(argc==3 || t0::View(argv[3])=="prior_session_reference","unknown mode");
    assumed::run(argv[1],argc==4);
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
