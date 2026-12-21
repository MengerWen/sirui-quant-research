#define W5_LIBRARY
#include <map>
#include "../w5_three_engine/sim.cpp"

namespace d5 {
using namespace w5;
constexpr std::string_view cutoff="2025-09-30";
struct Keys {
    std::map<std::string,unsigned> dates,codes;
    explicit Keys(const Panel& p,const Paths& w){
        for(unsigned t=0;t<p.days.size();++t)dates.emplace(p.days[t].date,t);
        std::ifstream f(w/"joint-codes.txt");std::string code;unsigned i=0;
        while(f>>code){
            if(code.size()!=6||!std::all_of(code.begin(),code.end(),[](char c){return c>='0'&&c<='9';})||!codes.emplace(code,i++).second)
                throw std::runtime_error("D5 code contract");
        }
        if(i!=p.markets.size())throw std::runtime_error("D5 code count");
    }
    std::pair<unsigned,unsigned> key(const Panel& p,const std::string& date,const std::string& venue,const std::string& code)const{
        if(date>cutoff||!dates.contains(date)||!codes.contains(code))throw std::runtime_error("D5 date/code not in signed Dev panel");
        const auto i=codes.at(code);
        if(venue!=(i<p.sz?"XSHE":"XSHG"))throw std::runtime_error("D5 venue / projection code mismatch");
        return {dates.at(date),i};
    }
};
std::vector<Spec> specs(const Paths& path){
    std::ifstream f(path); if(!f)throw std::runtime_error("D5 config unavailable");
    std::vector<Spec> r;std::set<std::pair<std::string,double>> unique;
    for(std::string line;std::getline(f,line);){
        if(line.empty()||line[0]=='#')continue;
        std::istringstream in(line);Spec a;std::string ch,pool,scope,extra;int im,consensus;
        if(!(in>>a.name>>a.capital>>ch>>pool>>scope>>a.stock>>im>>a.pct>>a.reverse_pct>>a.reverse_scope>>consensus>>a.liquidity_floor>>a.down_margin>>a.up_margin))
            throw std::runtime_error("D5 config field count");
        if(!unique.emplace(a.name,a.capital).second||(ch!="morning"&&ch!="close")||(pool!="legacy"&&pool!="pre")||
           (scope!="joint"&&scope!="sz")||!positive(a.capital)||a.stock<=0||a.stock>1||
           (im!=0&&im!=1)||(consensus!=0&&consensus!=1)||a.pct<1||a.pct>5||
           (a.reverse_pct!=0&&a.reverse_pct!=1&&a.reverse_pct!=2&&a.reverse_pct!=5)||a.reverse_scope>2||
           bool(a.reverse_scope)!=bool(a.reverse_pct)||(scope=="sz"&&a.reverse_scope==2)||
           a.liquidity_floor<0||a.liquidity_floor>=1||a.down_margin<0||a.up_margin<0||
           (pool=="legacy"&&(a.reverse_pct||consensus)))throw std::runtime_error("D5 invalid config");
        if(in>>extra){
            std::string junk;
            if(in>>junk||scope!="sz"||pool!="pre"||a.reverse_pct||consensus||
               a.liquidity_floor||a.down_margin||a.up_margin||(a.pct!=2&&a.pct!=5))
                throw std::runtime_error("D5 incompatible allocation design");
            a.inactive=extra=="inactive";
            a.priority2=extra=="priority2"||extra=="priority2_flowA"||extra=="priority2_flowB"||
                        extra=="priority2_flowC"||extra=="priority2_flowD"||
                        extra=="priority2_spareB"||extra=="priority2_spareC"||
                        extra=="priority2_headfirstF"||extra=="priority2_roomtailV2"||
                        extra=="priority2_historylotW2";
            if(extra=="priority2_flowA")a.flow_mode=0;
            else if(extra=="priority2_flowB")a.flow_mode=1;
            else if(extra=="priority2_flowC")a.flow_mode=2;
            else if(extra=="priority2_flowD")a.flow_mode=3;
            else if(extra=="priority2_spareB")a.spare_mode=1;
            else if(extra=="priority2_spareC")a.spare_mode=2;
            else if(extra=="equal_headfirstE")a.spare_mode=3;
            else if(extra=="priority2_headfirstF")a.spare_mode=4;
            else if(extra=="equal_reservefirstR2")a.spare_mode=5;
            else if(extra=="equal_lotrestoreP2")a.spare_mode=6;
            else if(extra=="equal_cashroomU2")a.spare_mode=7;
            else if(extra=="priority2_roomtailV2")a.spare_mode=8;
            else if(extra=="priority2_historylotW2")a.spare_mode=9;
            a.prior_normal=extra=="normal"||extra=="normal_clear0934";
            a.clear0934=extra=="clear0934"||extra=="normal_clear0934";
            if((!a.inactive&&!a.priority2&&!a.prior_normal&&!a.clear0934&&extra!="equal"&&extra!="equal_headfirstE"&&extra!="equal_reservefirstR2"&&extra!="equal_lotrestoreP2"&&extra!="equal_cashroomU2")||
               (a.priority2&&a.pct!=5)||((extra=="equal_headfirstE"||extra=="equal_reservefirstR2"||extra=="equal_lotrestoreP2"||extra=="equal_cashroomU2")&&a.pct!=2))
                throw std::runtime_error("D5 unknown allocation design");
            a.audit_slots=!a.inactive;
        }
        a.d5=true;a.channel=ch=="close";a.signal=a.channel;a.sz_only=scope=="sz";a.pre_pool=pool=="pre";
        a.im=bool(im);a.consensus=bool(consensus);r.push_back(a);
    }
    if(r.empty())throw std::runtime_error("D5 empty config");return r;
}
void load_scores(const Panel& p,const Keys& k,std::vector<Input>& x,const Paths& path,bool buy){
    std::ifstream f(path);if(!f)throw std::runtime_error("D5 score file missing");
    for(std::string line;std::getline(f,line);){
        std::string date,venue,code,ch,extra;double score;
        std::istringstream row(line);
        if(!(row>>date>>venue>>code>>ch>>score)||row>>extra||!std::isfinite(score)||(ch!="morning"&&ch!="close"))
            throw std::runtime_error("D5 score format");
        const auto [t,i]=k.key(p,date,venue,code);const unsigned c=ch=="close";
        auto& value=(buy?x[t].buy_scores:x[t].sell_scores)[c][i];
        if(std::isfinite(value))throw std::runtime_error("D5 duplicate score key");value=score;
        if(buy&&i<p.sz)x[t].score[c][i]=score;
    }
    if(!f.eof())throw std::runtime_error("D5 score read error");
}
void load_prequotes(const Panel& p,const Keys& k,std::vector<Input>& x,const Paths& path){
    if(path=="-")return;
    std::ifstream f(path);if(!f)throw std::runtime_error("D5 prequote file missing");
    std::set<std::pair<unsigned,unsigned>> seen;
    for(std::string line;std::getline(f,line);){
        std::string date,venue,code,event,received,extra;double bid,ask,bq,aq;
        std::istringstream row(line);
        const auto valid_clock=[](const std::string& c){return c.size()==8&&c[2]==':'&&c[5]==':'&&
            std::isdigit(static_cast<unsigned char>(c[0]))&&std::isdigit(static_cast<unsigned char>(c[1]))&&
            c[3]>='0'&&c[3]<='5'&&std::isdigit(static_cast<unsigned char>(c[4]))&&
            c[6]>='0'&&c[6]<='5'&&std::isdigit(static_cast<unsigned char>(c[7]));};
        if(!(row>>date>>venue>>code>>event>>received>>bid>>ask>>bq>>aq)||row>>extra||!valid_clock(event)||!valid_clock(received)||
            event<"09:25:00"||event>received||received>"09:35:00"||
            !std::isfinite(bid)||!std::isfinite(ask)||!std::isfinite(bq)||!std::isfinite(aq)||bid<0||ask<0||bq<0||aq<0||
            (bq>0&&bid<=0)||(aq>0&&ask<=0)||(bq>0&&aq>0&&bid>ask))throw std::runtime_error("D5 invalid prequote clock/side");
        const auto [t,i]=k.key(p,date,venue,code);
        if(!seen.emplace(t,i).second)throw std::runtime_error("D5 duplicate prequote");
        // A nonpositive size is an empty side, even when a price was backfilled.
        if(bq>0)x[t].pre_bid[i]=bid;if(aq>0)x[t].pre_ask[i]=ask;
    }
}
Venues ranks(const Panel& p,const Input& x,unsigned t,const Spec& a,bool buy){
    if(buy&&!a.pre_pool)return w5::rank(p,x,t,a,true);
    Venues v;const auto& d=p.days[t];const auto& scores=buy?x.buy_scores:x.sell_scores;
    const auto& s=scores[a.channel];const bool consensus=buy&&a.consensus;
    // The planner does not inspect current-day within-window support, daily
    // traded amount, or the old selection_eligible mask. Support remains a
    // separate *execution* fact in the signed T5 fill kernel.
    for(auto i:d.observed){
        const bool sh=i>=p.sz;const auto& z=d.rows[i];
        if(sh&&(a.sz_only||(!buy&&a.reverse_scope==1)))continue;
        if(!positive(z[weight_index])||!positive(z[reference])||!positive(z[factor])||positive(z[retired])||!std::isfinite(s[i])||
           (consensus&&!std::isfinite(scores[1-a.channel][i])))continue;
        if(a.prior_normal&&!(x.risk.at(i)&1))continue;
        v[sh].push_back(i);
    }
    for(auto& ids:v){
        auto cmp=[&](unsigned c,unsigned i,unsigned j){return scores[c][i]!=scores[c][j]?scores[c][i]>scores[c][j]:i<j;};
        if(consensus){
            std::vector<unsigned> sum(s.size());auto ordered=ids;
            for(unsigned c=0;c<2;++c){std::sort(ordered.begin(),ordered.end(),[&](unsigned i,unsigned j){return cmp(c,i,j);});for(unsigned j=0;j<ordered.size();++j)sum[ordered[j]]+=j;}
            std::sort(ids.begin(),ids.end(),[&](unsigned i,unsigned j){return sum[i]!=sum[j]?sum[i]<sum[j]:i<j;});
        }else std::sort(ids.begin(),ids.end(),[&](unsigned i,unsigned j){return cmp(a.channel,i,j);});
    }
    if(v[0].empty()||(!a.sz_only&&(buy||a.reverse_scope==2)&&v[1].empty()))throw std::runtime_error("D5 missing required score market/channel "+d.date);
    return v;
}
void write_audit(const Paths& dest,const Panel& p,const std::vector<Spec>& a,const std::vector<std::vector<Row>>& all){
    std::ofstream slots;
    if(std::any_of(a.begin(),a.end(),[](const Spec& s){return s.audit_slots;})){
        slots.exceptions(std::ios::badbit|std::ios::failbit);
        slots.open(dest.string()+".slots.csv");
        slots<<std::setprecision(17)<<"date,arm,capital,id,head,blocked,submitted,capacity,allocation,spent\n";
    }
    std::ofstream f(dest.string()+".d5.csv"), cash(dest.string()+".cash.csv");f<<std::setprecision(17);cash<<std::setprecision(17);
    f<<"date,arm,capital,positive_direct,negative_direct,buy_carry,sell_carry,entry_sell,exit_buy,matched_reverse,selected_bottom,traded_bottom,reverse_released,buffer_available,buy_budget,buy_spent,buy_requested,min_cash,opening_margin,pre_filter_top,pre_filter_bottom\n";
    cash<<"date,arm,capital,panel_id,window,buy,qty,value,fee,cash_after\n";
    for(unsigned j=0;j<a.size();++j)for(unsigned t=0;t<all[j].size();++t){
        const auto& d=all[j][t];const auto& key=p.days[t].date;
        if(key>cutoff)throw std::runtime_error("D5 output cutoff");
        f<<key<<','<<a[j].name<<','<<a[j].capital<<','<<d.positive_direct<<','<<d.negative_direct<<','<<d.buy_carry<<','<<d.sell_carry<<','<<d.entry_sell<<','<<d.exit_buy<<','<<d.matched_reverse<<','<<d.selected_bottom<<','<<d.traded_bottom<<','<<d.reverse_released<<','<<d.buffer_available<<','<<d.buy_budget<<','<<d.buy_spent<<','<<d.buy_requested<<','<<d.min_cash<<','<<d.opening_margin<<','<<d.pre_filter_top<<','<<d.pre_filter_bottom<<'\n';
        for(const auto& x:d.slots)
            slots<<key<<','<<a[j].name<<','<<a[j].capital<<','<<x.id<<','<<x.head<<','<<x.blocked<<','
                 <<x.submitted<<','<<x.capacity<<','<<x.allocation<<','<<x.spent<<'\n';
        for(const auto& x:d.cash_audit)cash<<key<<','<<a[j].name<<','<<a[j].capital<<','<<x.id<<','<<x.window<<','<<x.buy<<','<<x.qty<<','<<x.value<<','<<x.fee<<','<<x.cash_after<<'\n';
    }
    if(slots.is_open())slots.close();
    if(!f||!cash)throw std::runtime_error("D5 output audit failure");
}
void selftest(){
    Spec a;Stock s{};Extra x;x.liquidity={{{10.e6,.9}}};Input in;in.pre_bid={w1::nan};in.pre_ask={w1::nan};
    s[limit_down]=10.;s[limit_up]=20.;a.down_margin=.03;a.up_margin=.05;
    auto expect=[](bool ok){if(!ok)throw std::runtime_error("D5 pre-risk synthetic test failure");};
    expect(!pre_risk_keep(a,s,x,in,0,true));expect(!pre_risk_keep(a,s,x,in,0,false));
    expect(slot_budget(100,60,5,2,1,true)==30&&slot_budget(100,60,5,2,2,true)==40./3);
    expect(slot_budget(100,120,5,2,0,true)==50&&slot_budget(100,120,5,2,2,true)==0);
    expect(slot_budget(100,0,5,2,4,true)==100./3&&slot_budget(100,60,5,2,1,false)==20);
    in.pre_bid[0]=10.2;in.pre_ask[0]=19.5;
    expect(!pre_risk_keep(a,s,x,in,0,true));expect(!pre_risk_keep(a,s,x,in,0,false));
    in.pre_bid[0]=10.4;in.pre_ask[0]=18.8;
    expect(pre_risk_keep(a,s,x,in,0,true));expect(pre_risk_keep(a,s,x,in,0,false));
    a.down_margin=.05;expect(!pre_risk_keep(a,s,x,in,0,true));
    a.down_margin=0.;a.liquidity_floor=.10;x.liquidity[0][1]=.05;expect(!pre_risk_keep(a,s,x,in,0,true));
    x.liquidity[0][1]=.11;expect(pre_risk_keep(a,s,x,in,0,true));
    std::cout<<"D5 synthetic risk tests passed: both sides, missing inputs, 3/5% margins, lagged liquidity\n";
}
}
#ifdef D5_LOT_AUDIT
#include "lot_audit.hpp"
#elif defined(D5_HOLDINGS_AUDIT)
#include "prefund_probe.hpp"
#include "holdings_audit.hpp"
#elif defined(D5_FLOWACCOUNT)
#include "prefund_probe.hpp"
#include "flowaccount_audit.hpp"
#include "cashbridge_audit.hpp"
#include "exitcapacity_audit.hpp"
#include "cashfive_audit.hpp"
#include "sparelot_audit.hpp"
#include "headfirst_audit.hpp"
#include "headcash_audit.hpp"
#include "reservefirst_audit.hpp"
#include "lotrestore_audit.hpp"
#include "restorescale_audit.hpp"
#include "cashroom_audit.hpp"
#include "roomtail_audit.hpp"
#include "historylot_audit.hpp"
#include "offscale_audit.hpp"
#include "replacebase_audit.hpp"
#elif defined(D5_PREFUND)
#include "prefund_probe.hpp"
#endif
int main(int argc,char** argv){
    using namespace d5;
    try{
        if(argc==2&&std::string_view(argv[1])=="--selftest"){
#ifdef D5_PREFUND
            prefund_test();
#endif
#ifdef D5_HOLDINGS_AUDIT
            holdings_test();
#endif
#ifdef D5_FLOWACCOUNT
            flowaccount_test();
            cashbridge_test();
            exitcapacity_test();
            cashfive_test();
            sparelot_test();
            headfirst_test();
            headcash_test();
            reservefirst_test();
            lotrestore_test();
            restorescale_test();
            cashroom_test();
            roomtail_test();
            historylot_test();
            offscale_test();
            replacebase_test();
#endif
            selftest();return 0;
        }
        if(argc<11||std::string_view(argv[9])!="--max-date"||std::string_view(argv[10])!=cutoff)
            throw std::runtime_error("d5-ledger projection work cfg buy.scores sell.scores|- prequotes|- out.csv workers --max-date 2025-09-30 [--sz-only] [--allow-missing-warmup] [--min-periods N]");
        unsigned workers=std::stoi(argv[8]);if(workers<1||workers>8)throw std::runtime_error("D5 WSL lease");
#ifdef D5_PREFUND
        unsigned sessions=0;
#endif
#ifdef D5_HOLDINGS_AUDIT
        Paths rosters_path;
#endif
#ifdef D5_FLOWACCOUNT
        Paths flow_groups_path;
        bool cashbridge_mode=false;
        bool exitcapacity_mode=false;
        bool cashfive_mode=false;
        bool sparelot_mode=false;
        bool headfirst_mode=false;
        bool headcash_mode=false;
        bool reservefirst_mode=false;
        bool lotrestore_mode=false;
        bool restorescale_mode=false;
        bool cashroom_mode=false;
        bool roomtail_mode=false;
        bool historylot_mode=false;
        bool offscale_mode=false;
        bool replacebase_mode=false;
#endif
        bool require_warmup=true,sz_only=false; unsigned min_periods=capacity_min_periods;
        for(int i=11;i<argc;++i) {
            const std::string_view flag=argv[i];
            if(flag=="--allow-missing-warmup")require_warmup=false;
            else if(flag=="--sz-only")sz_only=true;
#ifdef D5_PREFUND
            else if(flag=="--prefund-days"&&i+1<argc)sessions=std::stoi(argv[++i]);
#endif
#ifdef D5_HOLDINGS_AUDIT
            else if(flag=="--rosters"&&i+1<argc)rosters_path=argv[++i];
#endif
#ifdef D5_FLOWACCOUNT
            else if(flag=="--flow-groups"&&i+1<argc)flow_groups_path=argv[++i];
            else if(flag=="--cashbridge")cashbridge_mode=true;
            else if(flag=="--exitcapacity")exitcapacity_mode=true;
            else if(flag=="--cashfive")cashfive_mode=true;
            else if(flag=="--sparelot")sparelot_mode=true;
            else if(flag=="--headfirst")headfirst_mode=true;
            else if(flag=="--headcash")headcash_mode=true;
            else if(flag=="--reservefirst")reservefirst_mode=true;
            else if(flag=="--lotrestore")lotrestore_mode=true;
            else if(flag=="--restorescale")restorescale_mode=true;
            else if(flag=="--cashroom")cashroom_mode=true;
            else if(flag=="--roomtail")roomtail_mode=true;
            else if(flag=="--historylot")historylot_mode=true;
            else if(flag=="--offscale")offscale_mode=true;
            else if(flag=="--replacebase")replacebase_mode=true;
#endif
            else if(flag=="--min-periods"&&i+1<argc){
                const auto value=std::stoi(argv[++i]);
                if(value<1||value>int(capacity_lookback))throw std::runtime_error("Invalid capacity min periods");
                min_periods=unsigned(value);
            } else throw std::runtime_error("Unknown D5 option");
        }
        const Paths work=argv[2];const auto a=specs(argv[3]);
        if(sz_only && std::any_of(a.begin(),a.end(),[](const Spec& spec){return !spec.sz_only;}))
            throw std::runtime_error("SZ-only loader cannot run joint account");
        if(require_warmup && std::any_of(a.begin(),a.end(),[](const Spec& spec){return !spec.sz_only;}))
            throw std::runtime_error("Joint steady state requires signed same-token SSE June capacity; diagnostic override required");
        auto p=w1::load(argv[1],work,cutoff,min_periods,require_warmup,sz_only);Keys keys(p,work);
        std::vector<Input> x(p.days.size());
        for(auto& i:x){for(auto& z:i.score)z.assign(p.sz,w1::nan);for(auto& z:i.buy_scores)z.assign(p.markets.size(),w1::nan);for(auto& z:i.sell_scores)z.assign(p.markets.size(),w1::nan);i.pre_bid.assign(p.markets.size(),w1::nan);i.pre_ask=i.pre_bid;}
        load_scores(p,keys,x,argv[4],true);if(std::string_view(argv[5])!="-")load_scores(p,keys,x,argv[5],false);
        load_prequotes(p,keys,x,argv[6]);
        if(std::any_of(a.begin(),a.end(),[](const Spec& s){return s.prior_normal||s.clear0934;})){
            for(size_t t=0;t<x.size();++t){
                const auto& date=p.days[t].date;
                std::ifstream in(work/"risk"/(date+".bin"),std::ios::binary);
                char stamp[10];read_exact(in,stamp);
                auto& flags=x[t].risk;
                flags.resize(p.sz);
                in.read(reinterpret_cast<char*>(flags.data()),flags.size());
                if(!in||std::string_view(stamp,10)!=date||in.peek()!=std::char_traits<char>::eof()||
                   std::any_of(flags.begin(),flags.end(),[](unsigned v){return v>3;}))
                    throw std::runtime_error("D5 risk input identity");
            }
        }
        w1::ImpactMap impact{};std::ifstream f(work/"impact.bin",std::ios::binary);read_exact(f,impact);if(f.peek()!=std::char_traits<char>::eof())throw std::runtime_error("D5 impact payload");
        std::vector<double> sz_index;std::vector<double> prev(p.sz);
        for(const auto& d:p.days){double ret=0.;unsigned count=0;for(auto i:d.observed)if(i<p.sz){const auto& s=d.rows[i];const double prior=positive(s[reference])&&positive(s[factor])?s[reference]*s[factor]:prev[i];if(positive(s[weight_index])){++count;if(positive(prior)&&positive(s[close_mark]))ret+=s[close_mark]/prior-1.;}if(positive(s[close_mark]))prev[i]=s[close_mark];}if(!count)throw std::runtime_error("D5 SZ index");sz_index.push_back(ret/count);}
        std::vector<std::vector<Row>> out(a.size());std::vector<std::string> errors(a.size());std::atomic<unsigned> next=0;
#ifdef D5_LOT_AUDIT
        lot_audit(p,a,x,impact,sz_index,work,argv[7],out);
#elif defined(D5_HOLDINGS_AUDIT)
        if(!require_warmup||!sz_only||min_periods!=10)throw std::runtime_error("Prefund history");
        holdings_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,rosters_path);
#elif defined(D5_FLOWACCOUNT)
        if(!require_warmup||!sz_only||min_periods!=10)throw std::runtime_error("Prefund history");
        if(replacebase_mode){
            if(offscale_mode||historylot_mode||roomtail_mode||cashroom_mode||restorescale_mode||lotrestore_mode||reservefirst_mode||headcash_mode||headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --replacebase with other audit modes");
            replacebase_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(offscale_mode){
            if(historylot_mode||roomtail_mode||cashroom_mode||restorescale_mode||lotrestore_mode||reservefirst_mode||headcash_mode||headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --offscale with other audit modes");
            offscale_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(historylot_mode){
            if(roomtail_mode||cashroom_mode||restorescale_mode||lotrestore_mode||reservefirst_mode||headcash_mode||headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --historylot with other audit modes");
            historylot_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(roomtail_mode){
            if(cashroom_mode||restorescale_mode||lotrestore_mode||reservefirst_mode||headcash_mode||headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --roomtail with other audit modes");
            roomtail_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(cashroom_mode){
            if(restorescale_mode||lotrestore_mode||reservefirst_mode||headcash_mode||headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --cashroom with other audit modes");
            cashroom_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(restorescale_mode){
            if(lotrestore_mode||reservefirst_mode||headcash_mode||headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --restorescale with other audit modes");
            restorescale_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(lotrestore_mode){
            if(reservefirst_mode||headcash_mode||headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --lotrestore with other audit modes");
            lotrestore_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(reservefirst_mode){
            if(headcash_mode||headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --reservefirst with other audit modes");
            reservefirst_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(headcash_mode){
            if(headfirst_mode||sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --headcash with other audit modes");
            headcash_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(headfirst_mode){
            if(sparelot_mode||cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --headfirst with other audit modes");
            headfirst_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(sparelot_mode){
            if(cashfive_mode||exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --sparelot with other audit modes");
            sparelot_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(cashfive_mode){
            if(exitcapacity_mode||cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --cashfive with other audit modes");
            cashfive_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(exitcapacity_mode){
            if(cashbridge_mode||!flow_groups_path.empty())
                throw std::runtime_error("Cannot combine --exitcapacity with --cashbridge or --flow-groups");
            exitcapacity_run(p,a,x,impact,sz_index,work,argv[7],out,sessions,workers);
        }else if(cashbridge_mode){
            if(!flow_groups_path.empty())throw std::runtime_error("Cannot combine --cashbridge and --flow-groups");
            cashbridge_run(p,a,x,impact,sz_index,work,argv[7],out,sessions);
        }else if(flow_groups_path.empty()){
            prefund_run(p,a,x,impact,sz_index,work,argv[7],out,sessions);
        }else{
            load_flow_groups(p,x,flow_groups_path);
            flowaccount_run(p,a,x,impact,sz_index,work,argv[7],out,sessions);
        }
#elif defined(D5_PREFUND)
        if(!require_warmup||!sz_only||min_periods!=10)throw std::runtime_error("Prefund history");
        prefund_run(p,a,x,impact,sz_index,work,argv[7],out,sessions);
#else
        auto run=[&](){for(unsigned j;(j=next.fetch_add(1))<a.size();)try{w5::Account acct(p,a[j],impact);for(unsigned t=0;t<p.days.size();++t){const auto buy=ranks(p,x[t],t,a[j],true);const auto sell=a[j].reverse_pct?ranks(p,x[t],t,a[j],false):Venues{};out[j].push_back(acct.run(t,x[t],buy,{},sz_index[t],sell));}}catch(const std::exception& e){errors[j]=e.what();}};
        std::vector<std::thread> ts;for(unsigned j=1;j<workers;++j)ts.emplace_back(run);run();for(auto& t:ts)t.join();
        for(unsigned j=0;j<a.size();++j)if(!errors[j].empty())throw std::runtime_error(a[j].name+" "+std::to_string(a[j].capital)+": "+errors[j]);
#endif
        w5::write(argv[7],p,a,out);write_audit(argv[7],p,a,out);std::cout<<a.size()<<" Dev accounts x "<<out.front().size()<<" sessions\n";
    }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
}
