#pragma once
#define main w1_t5_legacy_main
#include "stage1a_ledger.cpp"
#undef main

namespace w1 {
struct Extra {
    std::vector<std::array<double,2>> liquidity; // signed lagged ADV and within-venue rank
    double im_reference{}, im_close{}, im_old_close{}, csi1000_ret{};
};
struct Panel {
    std::vector<Day> days;
    std::vector<Extra> extra;
    std::vector<Market> markets;
    unsigned sz{};
};
using Paths = std::filesystem::path;
constexpr double nan = std::numeric_limits<double>::quiet_NaN();

Panel load(const Paths& projection, const Paths& work, std::string_view max_date = {},
           unsigned min_periods = capacity_min_periods, bool require_warmup = false,
           bool sz_only = false) {
    Panel p;
    std::ifstream codes(work/"codes.txt");
    for (std::string code; codes>>code;) ++p.sz;
    std::ifstream calendar(work/"calendar.txt");
    const auto markets = read_markets(work/"codes.txt", p.sz);
    std::vector<std::string> dates;
    for (std::string date; calendar>>date;) dates.push_back(date);
    // Validate the entire calendar before opening even one daily data shard.
    if (!max_date.empty() && (max_date!="2025-09-30" || dates.size()!=308 ||
        dates.front()!="2024-07-01" || dates.back()!=max_date ||
        !std::is_sorted(dates.begin(),dates.end()) ||
        std::adjacent_find(dates.begin(),dates.end())!=dates.end()))
        throw std::runtime_error("Dev-only W1 calendar violation");
    if(dates.empty())throw std::runtime_error("Empty W1 calendar");
    if(sz_only && max_date!="2025-09-30")throw std::runtime_error("SZ-only requires Dev fence");
    if(sz_only && std::any_of(markets.begin(),markets.end(),[](Market m){return m!=Market::szse;}))
        throw std::runtime_error("SZ-only roster contains non-SZ instrument");
    auto warmup=read_capacity_warmup(work,p.sz,dates.front());
    if(require_warmup && warmup.size()<min_periods)
        throw std::runtime_error("Signed capacity warmup missing/insufficient; diagnostic override required");
    for (const auto& date:dates) {
        auto& d = p.days.emplace_back(read_day(projection, date, p.sz));
        prepare_t0(d, markets, work/"aligned");
        read_support(d, work/"support");
    }
    if (max_date.empty() && (p.days.size()!=566 || p.days[307].date!="2025-09-30" ||
        p.days[308].date!="2025-10-09" || p.days[483].date!="2026-06-30" ||
        p.days.back().date!="2026-10-30")) throw std::runtime_error("W1 calendar");
    std::ifstream in(work/"w1-extra.bin",std::ios::binary);
    uint32_t nd,sz,sh; read_exact(in,nd); read_exact(in,sz); read_exact(in,sh);
    if (nd!=p.days.size() || sz!=p.sz || sh!=(sz_only?0u:1026u)) throw std::runtime_error("W1 joined shape");
    const unsigned n=sz+sh;
    // June payload is keyed only by real Shenzhen code. The Shanghai token
    // namespace has no signed June crosswalk: keep that history missing.
    const std::array<double,4> unavailable{nan,nan,nan,nan};
    for(auto& historical:warmup)historical.resize(n,unavailable);
    p.markets=sz_only?markets:read_markets(work/"joint-codes.txt",n);
    std::ifstream external;
    if(sz_only) {
        external.open(work/"index2000.bin",std::ios::binary);
        uint32_t count;read_exact(external,count);
        if(count!=nd)throw std::runtime_error("SZ-only external benchmark shape");
    }
    std::vector<double> marks(n);
    for (auto& d:p.days) {
        char stamp[10]; read_exact(in,stamp);
        if (std::string_view(stamp,10)!=d.date) throw std::runtime_error("W1 date");
        auto& x=p.extra.emplace_back();
        read_exact(in,x.im_reference); read_exact(in,x.im_close);
        read_exact(in,x.im_old_close); read_exact(in,x.csi1000_ret);
        x.liquidity.resize(n);
        for (auto& row:x.liquidity) read_exact(in,row);
        d.rows.resize(n); d.support.resize(n); d.aligned.resize(n); d.lagged.resize(n);
        for (auto& b:d.bases) b.resize(n);
        for (unsigned i=sz;i<n;++i) read_exact(in,d.rows[i]);
        for (unsigned i=sz;i<n;++i) read_exact(in,d.support[i]);
        for (unsigned i=sz;i<n;++i) read_exact(in,d.aligned[i]);
        for (unsigned i=sz;i<n;++i) read_exact(in,d.lagged[i]);
        for (unsigned i=sz;i<n;++i) {
            d.observed.push_back(i);
            std::array<unsigned char,6> dir{}; read_exact(in,dir);
            for (int k=0;k<6;++k)
                if ((side_support(d,i,k/2,k%2)==QuoteStatus::usable)!=bool(dir[k]))
                    throw std::runtime_error("SSE directional state mismatch "+d.date);
        }
        double ret=0.,covered=0.; unsigned members=0;
        for(const auto i:d.observed) {
            const auto& r=d.rows[i];
            const auto prev=positive(r[reference]) && positive(r[factor]) ? r[reference]*r[factor] : marks[i];
            if(positive(r[weight_index])) {
                ++members;
                if(positive(prev)&&positive(r[close_mark])) {ret+=r[close_mark]/prev-1.;++covered;}
            }
            if(positive(r[close_mark])) marks[i]=r[close_mark];
        }
        if(sz_only) {
            if(!members || covered/members<.98)throw std::runtime_error("SZ mark support "+d.date);
            char benchmark_date[10];double value;
            read_exact(external,benchmark_date);read_exact(external,value);
            if(std::string_view(benchmark_date,10)!=d.date || !std::isfinite(value))
                throw std::runtime_error("SZ-only external benchmark date/value");
            d.index_members=members;
            d.benchmark_return[0]=value;
            // Joint coverage is not observable in a pure-SZ loader.
            d.benchmark_coverage[0]=nan;
        } else {
            if (members<1950 || members>2000 || covered/members<.98)
                throw std::runtime_error("Joint mark support "+d.date);
            d.index_members=members;
            d.benchmark_return[0]=ret/members; d.benchmark_coverage[0]=covered/members;
        }
    }
    if(sz_only && external.peek()!=std::char_traits<char>::eof())throw std::runtime_error("SZ-only trailing benchmark input");
    if(in.peek()!=std::char_traits<char>::eof()) throw std::runtime_error("W1 trailing input");
    // The joined Shanghai projection carried an old strict 20-of-20 median.
    // Recompute both venues from their own signed realized window history,
    // preserving the fixed T-1 boundary and excluding unknown June tokens.
    set_lagged_capacity(p.days,warmup,min_periods);
    return p;
}

// Separate venue ranks: raw G2 and SSE+ margins are not cross-market comparable.
using Venues = std::array<std::vector<unsigned>,2>;
Venues rank(const Panel& p, unsigned t, bool members) {
    Venues v; const auto& d=p.days[t];
    for (const auto i:d.observed) {
        const auto& s=d.rows[i];
        if ((!members||positive(s[weight_index])) && positive(s[reference]) &&
            positive(s[factor]) && positive(s[executable]) && !positive(s[retired]) &&
            std::isfinite(s[sig_morning])) v[i>=p.sz].push_back(i);
    }
    for(auto& a:v) std::sort(a.begin(),a.end(),[&](unsigned i,unsigned j){
        const double x=d.rows[i][sig_morning],y=d.rows[j][sig_morning];
        return x!=y ? x>y : i<j;
    });
    return v;
}
std::vector<unsigned> tail(const std::vector<unsigned>& ranked,unsigned pct,bool bottom) {
    const auto n=(ranked.size()*pct+99)/100;
    if(bottom) return {ranked.end()-n,ranked.end()};
    return {ranked.begin(),ranked.begin()+n};
}
std::vector<unsigned> tails(const Venues& r,unsigned pct,bool bottom) {
    auto a=tail(r[0],pct,bottom),b=tail(r[1],pct,bottom);
    a.insert(a.end(),b.begin(),b.end());return a;
}
struct Basket {
    std::array<std::vector<unsigned>,4> daily,monthly;
};
// 4 fixed variants: lagged liquidity 300/500, past 20 sessions Top2 hit frequency
// 300/500. Start only with 20 complete past ranked sessions. Ties by lagged
// within-venue liquidity rank then stable coded identity. Monthly selection is
// frozen on first eligible session of each calendar month.
std::vector<Basket> baskets(const Panel& p,const std::vector<Venues>& ranks) {
    const auto n=p.markets.size();
    std::vector<Basket> out(p.days.size());
    std::vector<std::vector<unsigned char>> eligible(p.days.size(),std::vector<unsigned char>(n)),
        hit=eligible;
    for(unsigned t=0;t<p.days.size();++t) {
        for(const auto& a:ranks[t]) for(const auto i:a) eligible[t][i]=1;
        for(const auto i:tails(ranks[t],2,false)) hit[t][i]=1;
        if(t<20) continue;
        auto& b=out[t];
        std::vector<unsigned> ids;
        std::vector<unsigned> hits(n);
        const auto& liq=p.extra[t].liquidity;
        for(unsigned i=0;i<n;++i) {
            if(!eligible[t-1][i] || !positive(liq[i][0]) || !positive(liq[i][1])) continue;
            unsigned coverage=0;
            for(unsigned j=t-20;j<t;++j) {coverage+=eligible[j][i];hits[i]+=hit[j][i];}
            if(coverage==20) ids.push_back(i);
        }
        if(ids.size()<500) throw std::runtime_error("Insufficient PIT concentration universe");
        auto by_liq=[&](unsigned i,unsigned j){return liq[i][1]!=liq[j][1] ?
            liq[i][1]>liq[j][1] : i<j;};
        std::sort(ids.begin(),ids.end(),by_liq);
        b.daily[0]={ids.begin(),ids.begin()+300}; b.daily[1]={ids.begin(),ids.begin()+500};
        std::sort(ids.begin(),ids.end(),[&](unsigned i,unsigned j){return hits[i]!=hits[j] ?
            hits[i]>hits[j] : by_liq(i,j);});
        b.daily[2]={ids.begin(),ids.begin()+300}; b.daily[3]={ids.begin(),ids.begin()+500};
        if(t==20 || p.days[t].date.substr(0,7)!=p.days[t-1].date.substr(0,7)) b.monthly=b.daily;
        else b.monthly=out[t-1].monthly;
    }
    return out;
}

Config clean_config() {
    Config c; c.stock=1.; c.strict_t0=true; c.corrections=15;
    c.slip=1.; c.participation=.10; c.market_high=false; return c;
}
void physical(const Panel& p,const std::vector<Venues>& full,const std::vector<Venues>& mem,
              const std::vector<Basket>& b,const Paths& out) {
    std::ofstream rr(out/"reverse-daily.csv"),ee(out/"eta-daily.csv");
    rr<<"date,scope,venue,pct,window,selected,paired,net_bp\n";
    ee<<"date,basket,schedule,pct,ranked,top,overlap,k,eta,p_mkt,u_theory,u_pair_bbo_cap\n";
    rr<<std::setprecision(17);ee<<std::setprecision(17);
    const auto n=p.markets.size();
    Book book(n,p.markets); auto c=clean_config();
    for(unsigned t=0;t<p.days.size();++t) {
        const auto& d=p.days[t];book.current_day=&d;
        for(int scope=0;scope<2;++scope) {
            const auto& ranks=scope?mem[t]:full[t];
            for(unsigned pct:{1,2,5}) for(int window:{1,2}) {
                std::array<unsigned,2> picked{},paired{};std::array<double,2> sum{};
                for(int m=0;m<2;++m) {
                    const auto lows=tail(ranks[m],pct,true); picked[m]=lows.size();
                    for(const auto i:lows) {
                        const auto& s=d.rows[i];
                        const double bid=book.price(s,i,0,false,c,nullptr),ask=book.price(s,i,window,true,c,nullptr);
                        if(!positive(bid)||!positive(ask))continue;
                        ++paired[m]; sum[m]+=10000.*(bid*(1.-sell_fee)-ask*(1.+buy_fee))/bid;
                    }
                }
                for(int m=0;m<3;++m) {
                    unsigned sel=m==2?picked[0]+picked[1]:picked[m],p2=m==2?paired[0]+paired[1]:paired[m];
                    double s=m==2?sum[0]+sum[1]:sum[m];
                    rr<<d.date<<','<<(scope?"csi2000":"signed_pool")<<','<<(m==0?"SZ":m==1?"SH":"joint")
                        <<','<<pct<<','<<window<<','<<sel<<','<<p2<<','<<(p2?s/p2:nan)<<'\n';
                }
            }
        }
        if(t<20)continue;
        for(unsigned pct:{1,2}) {
            auto high=tails(full[t],pct,false);
            const auto ranked=full[t][0].size()+full[t][1].size();
            const double p_mkt=double(high.size())/ranked;
            for(int j=0;j<4;++j)for(int mon=0;mon<2;++mon) {
                const auto& basket=mon?b[t].monthly[j]:b[t].daily[j];
                std::vector<bool> has(n);for(const auto i:basket)has[i]=true;
                unsigned overlap=0;double cap=0.;
                const double unit=100e6*.8/basket.size();
                for(const auto i:high)if(has[i]){
                    ++overlap;const auto& s=d.rows[i];
                    const double ask=book.price(s,i,0,true,c,nullptr);
                    const double bid=book.price(s,i,1,false,c,nullptr);
                    if(!positive(ask)||!positive(bid)||!positive(d.lagged[i][3])||!positive(d.lagged[i][1]))continue;
                    const double ref=s[reference],q=book.round_order(std::min({unit/ref,
                        .1*d.lagged[i][3]/ref,.1*d.lagged[i][1]/ref,
                        .1*execution_capacity(d,i,0,true)/ask,
                        .1*execution_capacity(d,i,1,true)/bid}),i,c);
                    cap+=q*ask*(1.+buy_fee)/100e6;
                }
                const double eta=(double(overlap)/basket.size())/p_mkt;
                ee<<d.date<<','<<j<<','<<(mon?"monthly":"daily")<<','<<pct<<','<<ranked<<','<<high.size()
                    <<','<<overlap<<','<<basket.size()<<','<<eta<<','<<p_mkt<<','
                    <<std::min(.2,eta*p_mkt*.8)<<','<<std::min(.2,cap)<<'\n';
            }
        }
    }
    if(!rr||!ee)throw std::runtime_error("Physical output");
}
}
