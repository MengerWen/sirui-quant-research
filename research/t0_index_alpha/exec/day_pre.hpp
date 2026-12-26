#pragma once
#include "raw_window.hpp"
#include "snapshot_source.hpp"

namespace day_pre {
using namespace execution;
constexpr I tail_start=875*minute;

// A trigger is an external (receipt, actual completion) pair, never a replay timer.
struct Evidence {
    const Capture* capture{};
    std::map<I,I> triggers;
};

struct Reference {
    View reason{"absent"};
    I event{},received{},bid{},ask{};
    std::string levels;
};

inline Reference latest(const Tape& tape,I d,I max_age) {
    Reference b;
    auto end=std::upper_bound(tape.receipts.begin(),tape.receipts.end(),d,
        [](I t,const Tape::Receipt& x){return t<x.r;});
    if (end==tape.receipts.begin()) return b;
    const auto& batch=*std::prev(end);
    b.event=batch.e;
    b.received=batch.r;
    b.reason=batch.status(0);
    if (b.reason!="ok") return b;
    auto reject=[&](View why){ b.reason=why; return b; };
    const auto& x=tape.books.at(batch.index);
    if (end_of_session(x.e)!=end_of_session(d) || !(x.e<x.r && x.r<=d)) return reject("clock");
    if (d-x.r>max_age || d-x.e>max_age) return reject("stale");
    std::ostringstream levels;
    double five=0;
    for (int side:{1,0}) {
        if (x.total_qty[side]<0 || x.total_qty[side]%scale) return reject("total");
        double amount=0;
        if (!notional(x.levels[side],!side,amount,five,levels)) return reject("depth");
        for (auto l:x.levels[side]) if (l.price>10000000LL*10000) return reject("price");
        if (side) levels<<'/';
    }
    b.bid=x.levels[1][0].price/10000;
    b.ask=x.levels[0][0].price/10000;
    b.levels=levels.str();
    return b;
}

inline void emit(std::ostream& os,View day,View code,const Tape& tape,I d,I trigger,
                 I trigger_r,const Capture* source,I max_age) {
    const auto group=event_group(d,trigger);
    const auto w=witness(tape,d,true);
    const auto b=latest(tape,d,max_age);
    const auto a=raw_window(tape,w,group,d,source,trigger_r);
    const View why=!w.valid_window() ? w.reason : b.reason!="ok" ? b.reason : a.reason;
    const bool ok=why=="ok";
    os<<std::setprecision(17)<<day<<','<<(code[0]=='6'?"XSHG":"XSHE")<<','<<code<<','
      <<d<<','<<trigger<<','<<d<<','<<b.event<<','<<b.ask<<','<<b.bid<<','<<group<<','
      <<(d<am_close_ns?"AM":"PM")<<','<<why<<','<<w.collisions<<','<<w.gaps<<','<<w.frames
      <<','<<w.first_e<<','<<w.first_r<<','<<w.last_e<<','<<w.last_r<<','<<w.max_spacing
      <<','<<ok<<',';
    if (w.valid_window()) os<<w.last_r;
    os<<',';
    if (ok) os<<d;
    os<<','<<w.path<<','<<w.levels<<','<<w.sha256<<',';
    if (w.valid_window())
        os<<w.bid10<<','<<w.ask10<<','<<w.depth5<<','<<w.signed_rmb<<','<<w.unsigned_rmb
          <<','<<w.depth<<','<<w.flow<<','<<w.alignment;
    else os<<",,,,,,,";
    os<<','<<a.sequences<<','<<a.counts<<',';
    if (ok) os<<a.through;
    os<<','<<a.available<<',';
    if (ok) os<<a.completed;
    os<<','<<b.reason<<','<<b.received<<','<<b.levels<<'\n';
}

inline void stock(std::ostream& os,const std::string& day,const std::string& code,
                  const Tape& tape,const Evidence& input,I max_age) {
    validate_day(day);
    require(code.size()==6 && code.find_first_not_of("0123456789")==std::string::npos &&
            max_age>0 && max_age<86400*sec && tape.raw_books<=32000,"stock bounds");
    const auto* source=input.capture;
    if (source) require(source->day==day && source->code==code &&
        source->market==(code[0]=='6'?"XSHG":"XSHE"),"capture identity");
    require(source || input.triggers.empty(),"trigger without capture");
    std::map<I,I> keys;
    for (I d:decision_cutoffs_v5) keys.emplace(d,0);
    // Unmeasured tail receipts are rejection keys only. A fixed key has precedence.
    std::set<I> tail;
    for (const auto& r:tape.receipts)
        if (r.r>=tail_start && r.r<pm_auction_ns) tail.insert(r.r);
    for (const auto& [r,d]:input.triggers) {
        require(r>=tail_start && r<pm_auction_ns,"trigger session");
        if (d<r || d>=pm_auction_ns) {
            keys.try_emplace(r,-1);
            continue;
        }
        if (keys.contains(d) && keys.at(d)==0) continue;
        if (!keys.emplace(d,tail.contains(r)?r:-1).second) keys.at(d)=-1;
    }
    for (auto r:tail) if (!input.triggers.contains(r)) keys.try_emplace(r,-1);
    for (auto [d,r]:keys)
        emit(os,day,code,tape,d,r ? -2 : d==anchor ? -1 : 0,r,source,max_age);
    require(bool(os),"evidence stream");
}

// The caller owns the single-day gateway and the ordered, externally pinned roster.
template<class Gateway,class Captures>
Json stream(Gateway& source,const std::string& day,Pool stocks,Metrics& metrics,
            Captures captures,I max_age,std::ostream& out) {
    validate_day(day);
    require(!stocks.empty() && stocks.size()<=8192 && max_age>0 && max_age<86400*sec,"roster size");
    View previous{};
    for (const auto& x:stocks) {
        require(x.code.size()==6 && x.code.find_first_not_of("0123456789")==std::string::npos
                && previous<x.code && (x.code.starts_with("00") || x.code.starts_with("30")
                || x.code.starts_with("60") || x.code.starts_with("688")),"ordered roster");
        previous=x.code;
    }
    auto intervals=[](size_t,size_t) {
        return std::vector<TimeIntervalSec>{{int(am_open_ns/sec),int(am_close_ns/sec)},
                                           {int(pm_open_ns/sec),int(pm_auction_ns/sec)}};
    };
    std::map<std::string,assumed::ClockStats> clocks;
    for (size_t base=0;base<stocks.size();) {
        auto pool=stocks.subspan(base);
        pool=pool.first(width(pool,"snapshot"));
        std::vector<std::vector<Snapshot>> raw(pool.size());
        load_with_intervals<Snapshot>(source,day,"snapshot",base,pool,raw,metrics,4,
            am_open_ns/sec,pm_auction_ns/sec,intervals,32000);
        for (size_t i=0;i<pool.size();++i) {
            const auto& code=pool[i].code;
            auto& audit=clocks[code.substr(0,2)];
            audit.observe(raw[i]);
            const Tape tape(std::move(raw[i]),{},code[0]=='6');
            audit.accepted(tape);
            stock(out,day,code,tape,captures(code),max_age);
        }
        base+=pool.size();
    }
    Json stats;
    for (const auto& [board,value]:clocks) stats[board]=value.json();
    return stats;
}
} // namespace day_pre
