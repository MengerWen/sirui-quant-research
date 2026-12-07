#include "fixture.hpp"
#include <algorithm>
#include <bit>
#include <cmath>
#include <chrono>
#include <fstream>
#include <iostream>
#include <stdexcept>

using namespace eval_core;
#define CHECK(x) do { if(!(x))throw std::runtime_error(std::string("check failed: ")+#x); } while(false)
template<class F>void rejects(F f){bool yes=false;try{f();}catch(const std::exception&){yes=true;}CHECK(yes);}
bool equal(double a,double b){return std::bit_cast<std::uint64_t>(a)==std::bit_cast<std::uint64_t>(b);}
Input tiny(){auto x=fixture();x.signals.resize(30);x.panel.resize(30);return x;}
void run(std::string name){
    Config c;auto x=tiny();
    if(name=="sorting"){
        auto a=evaluate(x,c);std::reverse(x.panel.begin(),x.panel.end());std::reverse(x.signals.begin(),x.signals.end());auto b=evaluate(x,c);
        CHECK(a.positions.size()==b.positions.size());
        for(std::size_t i=0;i<a.positions.size();++i)for(int l=0;l<3;++l){
            CHECK(a.positions[i].key==b.positions[i].key);CHECK(equal(a.positions[i].weight[l],b.positions[i].weight[l]));
        }
        CHECK(attribution(a)==attribution(b));x.signals.push_back(x.signals.front());rejects([&]{evaluate(x,c);});
    }else if(name=="limits"){
        auto p=x.panel[0];CHECK(tradeable(p,true)&&tradeable(p,false));
        p.ask=p.upper;p.ask_size=0;CHECK(!tradeable(p,true));p.ask_size=100;CHECK(!tradeable(p,true));
        p.ask=10.01;p.bid=p.lower;p.bid_size=0;CHECK(!tradeable(p,false));p.bid_size=100;CHECK(!tradeable(p,false));
        p.bid=10.02;CHECK(!tradeable(p,false)&&!tradeable(p,true));p.bid=9.99;p.upper=missing;CHECK(!tradeable(p,true));
        for(auto& q:x.panel){q.ask=q.upper;q.ask_size=0;q.bid=q.lower;q.bid_size=0;}
        auto r=evaluate(x,c);for(auto& pos:r.positions){CHECK(pos.weight[0]==0);CHECK(!pos.buyable&&!pos.sellable);}
    }else if(name=="missing"){
        auto a=evaluate(x,c);auto k=a.positions.front().key;CHECK(a.positions.front().weight[0]!=0);
        auto it=std::find_if(x.panel.begin(),x.panel.end(),[&](auto& p){return p.key==k;});it->forward_return=missing;
        auto b=evaluate(x,c);CHECK(b.cohorts.front().missing_count[0]==1);CHECK(!std::isfinite(b.daily.front().returns[0]));
        CHECK(equal(a.positions.front().weight[0],b.positions.front().weight[0]));
    }else if(name=="halt"){
        x.panel.front().halted.reset();auto r=evaluate(x,c);CHECK(!r.positions.front().halt_known&&!r.positions.front().buyable&&!r.positions.front().sellable);CHECK(r.positions.front().weight[0]==0);
        x.panel.front().halted=true;r=evaluate(x,c);CHECK(r.positions.front().halt_known&&!r.positions.front().buyable);
    }else if(name=="industry"){
        // July 29 is Tue; replace first decision with Monday, July 28, predecessor Friday.
        x.calendar.insert(x.calendar.begin(),"2025-07-25");
        for(auto& s:x.signals)s.key.time.date="2025-07-28";
        for(auto& p:x.panel){p.key.time.date=p.label_time.date="2025-07-28";p.industry_date="2025-07-25";}
        x.panel[0].industry_date="2025-07-27";x.panel[1].industry_date="2025-07-28";
        auto r=evaluate(x,c);CHECK(!r.positions[0].industry_known&&!r.positions[1].industry_known&&r.positions[2].industry_known);
        CHECK(!std::isfinite(r.positions[0].score[1])&&!std::isfinite(r.positions[1].score[2]));
    }else if(name=="tail"){
        CHECK(tail_minute(1428)&&tail_minute(1457)&&!tail_minute(1427)&&!tail_minute(1458));
        for(auto& s:x.signals)s.key.time.minute=1458;for(auto& p:x.panel){p.key.time.minute=1458;p.label_time.minute=1500;}
        CHECK(evaluate(x,c).positions.empty());c.tail_window=false;CHECK(evaluate(x,c).positions.size()==30);
    }else if(name=="dev"){
        x.signals.front().key.time.date="2025-10-01";rejects([&]{evaluate(x,c);});
        x=tiny();x.panel.front().label_time.date="2025-10-01";rejects([&]{evaluate(x,c);});
        x=tiny();x.panel.pop_back();rejects([&]{evaluate(x,c);});
        Json m{{"calendar",{"2025-09-29","2025-09-30"}},{"style_columns",{"style"}},{"partitions",Json::array({{{"date","2025-10-01"},{"signals","not-opened"},{"panel","not-opened"}}})}};
        try{read_input(m,"nonexistent");CHECK(false);}catch(const std::exception& e){CHECK(std::string(e.what()).find("non-Dev partition")!=std::string::npos);}
    }else if(name=="causal"){
        x=fixture();x.signals.resize(90);x.panel.resize(90);
        auto g=causal_gate(x,c);CHECK(g.passed&&g.max_abs_diff==0&&g.comparisons>0);
        // Deliberately leak the last future signal into the first decision.
        auto leak=[](const Input& in,const Config& cfg,const Stamp& cutoff){
            Input y=in;y.signals.front().score=in.signals.back().score;return evaluate(y,cfg,cutoff);
        };
        auto bad=causal_gate(x,c,leak);CHECK(!bad.passed&&bad.max_abs_diff>0);
        std::cout<<"max_abs_diff="<<g.max_abs_diff<<" comparisons="<<g.comparisons<<" leak_caught="<<!bad.passed<<'\n';
        auto before=evaluate(x,c,{x.signals.front().key.time.date,1428});CHECK(before.positions.size()==30&&before.cohorts.empty()&&before.daily.empty());
        auto seconds=tiny();for(auto& s:seconds.signals)s.key.time.second=30;for(auto& p:seconds.panel)p.key.time.second=30;
        CHECK(evaluate(seconds,c,{seconds.signals.front().key.time.date,1428,29}).positions.empty());CHECK(causal_gate(seconds,c).passed);
        auto overnight=tiny();for(auto& p:overnight.panel)p.label_time={overnight.calendar[2],931};
        auto partial=evaluate(overnight,c,{overnight.calendar[1],2359,59});CHECK(partial.positions.size()==30&&partial.cohorts.empty()&&partial.daily.empty());CHECK(causal_gate(overnight,c).passed);
    }else if(name=="placebo"){
        x=fixture();auto g=placebo_gates(x,c),g2=placebo_gates(x,c);
        for(int i=0;i<2;++i){std::cout<<"placebo "<<i<<" IC="<<g[i].ic<<" t="<<g[i].tstat<<" n="<<g[i].n<<'\n';CHECK(g[i].passed&&equal(g[i].ic,g2[i].ic));}
        // Persistent per-name signal and return: temporal shifting does NOT break the relation.
        for(std::size_t i=0;i<x.signals.size();++i){x.signals[i].score=double(i%30);x.panel[i].forward_return=0.0001*(i%30);}
        CHECK(!placebo_gates(x,c)[0].passed);
    }else if(name=="attribution"){
        auto r=evaluate(fixture(),c);auto a=attribution(r);
        CHECK(a.size()==3&&a["raw"]["ic_mean"].get<double>()>0.2);
        for(auto& cohort:r.cohorts){
            double styles[2]{};std::map<std::string,double> groups;
            for(std::size_t i=0;i<cohort.rows.size();++i){auto w=cohort.positions[i].weight[2];auto& p=cohort.rows[i];groups[p.industry]+=w;for(int k=0;k<2;++k)styles[k]+=w*p.styles[k];}
            for(auto& [_,w]:groups)CHECK(std::abs(w)<1e-10);
            for(auto w:styles)CHECK(std::abs(w)<1e-10);
        }
        CHECK(conditional_slices(r).size()==11);auto d=regime_decay(r,"rule","valid");
        CHECK(d["subperiods"].size()==2&&d["slope_per_year"].get<double>()<0);
    }else if(name=="capacity"){
        x=fixture();auto r=evaluate(x,c);c.fee=0.00005;c.impact=0.012;c.max_participation=0.5;c.q_grid={1000,10000,100000,1000000,10000000,100000000};
        auto s=capacity_surface(r,c);CHECK(s["points"].size()==c.q_grid.size()*c.tau_grid.size());
        CHECK(s["points"][0]["net_ann_return"].get<double>()>s["points"][5]["net_ann_return"].get<double>());
        CHECK(s["points"][0]["fill_rate"].get<double>()>s["points"][5]["fill_rate"].get<double>());
        CHECK(s["inflection_marginal_return_q_cny"].get<double>()>0);CHECK(s["inflection_marginal_sharpe_q_cny"].get<double>()>0);
        for(int k=0;k<2;++k){auto q=s[k==0?"inflection_marginal_return_q_cny":"inflection_marginal_sharpe_q_cny"].get<double>();
            auto around=c;around.q_grid={q*0.999,q,q*1.001};auto pts=capacity_surface(r,around)["points"];
            const auto key=k==0?"marginal_return":"marginal_sharpe";CHECK(pts[0][key].get<double>()>0&&pts[2][key].get<double>()<=0);
        }
        std::cout<<"return_root="<<s["inflection_marginal_return_q_cny"]<<" sharpe_root="<<s["inflection_marginal_sharpe_q_cny"]<<'\n';
    }else if(name=="io"||name=="evidence"){
        auto root=std::filesystem::path("fixture-"+name+"-"+std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
        auto meta=fixture_manifest(root,std::string(40,'a'),name=="io");
        auto loaded=read_input(meta,root);auto a=evaluate(loaded,c),b=evaluate(fixture(name=="io"),c);
        CHECK(attribution(a)==attribution(b));CHECK(a.positions.size()==1200);
        if(name=="io"){CHECK(!loaded.panel[0].halted.has_value());CHECK(!std::isfinite(loaded.panel[1].forward_return));CHECK(!tradeable(loaded.panel[2],true));CHECK(!std::isfinite(loaded.panel[3].styles[0]));}
        if(name=="evidence"){
            auto card=evidence_card(loaded,parse_config(meta["config"]),meta["metadata"]);
            CHECK(card["schema_version"]=="evidence_card.v1"&&card["data_scope"]["trial_count"]==0);
            CHECK(card["verdict"]["status"]=="diagnostic_only");CHECK(card["extra"]["synthetic_fixture"]==true);CHECK(card["daily_returns_series"]["dates"].size()==40);
            write_json(root/"sample_evidence_card.json",card);std::cout<<card["ci_gates"].dump()<<'\n';
        }
        std::filesystem::remove_all(root); // test-created unique fixture directory
    }else throw std::runtime_error("unknown test");
}
int main(int argc,char** argv){
    try{
        if(argc==4&&std::string(argv[1])=="fixture"){fixture_manifest(argv[2],argv[3]);return 0;}
        CHECK(argc==2);run(argv[1]);std::cout<<"PASS "<<argv[1]<<'\n';return 0;
    }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
}
