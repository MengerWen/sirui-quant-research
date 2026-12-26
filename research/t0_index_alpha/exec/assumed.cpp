#include "assumed.hpp"
#include "t0_stage0/reader.hpp"
#include <iostream>

namespace assumed {
struct Source : Digest {
    const doris::ResearchGateway& gateway;
    explicit Source(const doris::ResearchGateway& g): gateway(g) {}
    auto read(const Json& spec,doris::QueryMetrics& metrics) const {
        require(spec.at("table")=="snapshot","snapshot only");
        auto page=gateway.read(spec,metrics);
        if (!page.exceeded) {
            update(spec.dump());
            update(page.view());
        }
        return page;
    }
};

struct Output : Digest {
    void send(const std::string& bytes) {
        update(bytes);
        std::cout << bytes;
    }
};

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

void run(const std::string& day) {
    validate_day(day);
    I available=0,received=0,n=0;
    require(bool(std::cin>>received>>available>>n) && received>0 && received<=available &&
            available<am_open_ns && n>=4 && n<=8192,"pre-open universe");
    std::vector<Stock> stocks;
    std::set<std::string> boards;
    for (I j=0;j<n;++j) {
        std::string code;
        require(bool(std::cin>>code) && code.size()==6 &&
                code.find_first_not_of("0123456789")==std::string::npos &&
                (stocks.empty() || stocks.back().code<code),"ordered universe");
        auto board=code.substr(0,2);
        require(board=="00" || board=="30" || board=="60" || code.starts_with("688"),"board");
        boards.insert(board);
        stocks.push_back({code,board,0});
    }
    require(boards.size()==4,"incomplete universe");
    Metrics metrics;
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
            metrics.retained+=raw[j].size();
        }
#else
        load_with_intervals<Snapshot>(source,day,"snapshot",base,pool,raw,metrics,4,
            am_open_ns/sec,890*60+7,intervals,32000);
#endif
        for (size_t j=0;j<pool.size();++j) {
            const auto& code=pool[j].code;
            const Tape tape(std::move(raw[j]),{},code[0]=='6');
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
    size_t k=0;
    for (const auto& stock:stocks) {
        const auto& code=stock.code;
        std::ostringstream block;
        for (I d:decision_cutoffs_v5) {
            const auto& book=future.at(k++);
            for (int side:{0,1}) {
                auto l=probe(book,d,side,code.starts_with("688") ? 200 : 100,received,available);
                prefix(block,day,exchange(code),code,d,side);
                fill(block,l,side);
            }
        }
        probes.send(block.str());
    }
    std::cout << "END " << probes.digest() << '\n';
    Json report={{"day",day},{"stocks",stocks.size()},{"rows",metrics.retained},
                 {"queries",metrics.sql.query_count},{"max_bytes",metrics.sql.max_completed_query_bytes},
                 {"max_rows",metrics.sql.max_completed_query_rows},{"max_stock_rows",metrics.max_stock_rows},
                 {"book_cache_bytes",future.capacity()*sizeof(Book)}};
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
    t0::require(argc==3 && t0::View(argv[2])=="synthetic","local fixtures only");
#else
    t0::require(argc==3 && t0::View(argv[2])=="snapshot","snapshot mode only");
#endif
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    std::cout.exceptions(std::ios::badbit|std::ios::failbit);
    assumed::run(argv[1]);
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
