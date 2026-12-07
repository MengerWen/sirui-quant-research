#include "eval.hpp"
#include "../../lv2_snapshot_workspace/native/research_cli/cli.hpp"
#include <algorithm>
#include <bit>
#include <cmath>
#include <numeric>
#include <random>
#include <regex>
#include <set>
#include <stdexcept>

namespace eval_core {
namespace {
using Vec = std::vector<double>;
using Triple = std::array<double,3>;
constexpr Triple nan3{missing,missing,missing};
bool finite(double x) { return std::isfinite(x); }
void require(bool ok, const std::string& why) { if (!ok) throw std::invalid_argument(why); }
void date_ok(const Day& d) {
    research::trading_day(d);
    require(d <= dev_end, "non-Dev date rejected: " + d);
}
void stamp_ok(const Stamp& s) {
    date_ok(s.date);
    require(s.minute >= 0 && s.minute <= 2359 && s.minute % 100 < 60 && s.second>=0 && s.second<60, "invalid HHMM/second");
}
double mean(const Vec& x) {
    double sum=0; std::size_t n=0;
    for(double a:x) if(finite(a)){sum+=a;++n;}
    return n ? sum/n : missing;
}
double sd(const Vec& x) {
    double m=mean(x), ss=0; std::size_t n=0;
    for(double a:x) if(finite(a)){ss+=(a-m)*(a-m);++n;}
    return n>1 ? std::sqrt(ss/(n-1)) : missing;
}
double corr(const Vec& x,const Vec& y) {
    Vec a,b;
    for(std::size_t i=0;i<x.size();++i) if(finite(x[i])&&finite(y[i])){a.push_back(x[i]);b.push_back(y[i]);}
    if(a.size()<3) return missing;
    const double ma=mean(a),mb=mean(b); double xx=0,yy=0,xy=0;
    for(std::size_t i=0;i<a.size();++i){double u=a[i]-ma,v=b[i]-mb;xx+=u*u;yy+=v*v;xy+=u*v;}
    return xx>0&&yy>0 ? std::clamp(xy/std::sqrt(xx*yy),-1.0,1.0) : missing;
}
double tstat(const Vec& x) {
    double m=mean(x),s=sd(x);
    auto n=std::count_if(x.begin(),x.end(),finite);
    return finite(s)&&s>0 ? m/s*std::sqrt(double(n)) : missing;
}
double metric(double x) { return finite(x)?x:0.; } // aggregate schema only; never used to fill return observations
double dot(const Vec& a,const Vec& b){return std::inner_product(a.begin(),a.end(),b.begin(),0.0);}
void subtract_projection(Vec& y,const Vec& q){double c=dot(y,q);for(std::size_t i=0;i<y.size();++i)y[i]-=c*q[i];}
// Deterministic, twice-reorthogonalized Gram-Schmidt; skip rank-deficient columns.
void add_basis(std::vector<Vec>& basis,Vec v){
    double initial=std::sqrt(dot(v,v));
    if(!finite(initial)||initial==0)return;
    for(int pass=0;pass<2;++pass) for(const auto& q:basis)subtract_projection(v,q);
    double norm=std::sqrt(dot(v,v));
    if(norm<=initial*1e-10)return;
    for(auto& x:v)x/=norm;
    basis.push_back(std::move(v));
}
Vec neutral(const Vec& raw,const std::vector<Panel>& p,const std::vector<Position>& pos,bool full){
    std::vector<std::size_t> ids;
    for(std::size_t i=0;i<p.size();++i)
        if(finite(raw[i])&&pos[i].industry_known&&pos[i].buyable&&pos[i].sellable&&(!full||std::all_of(p[i].styles.begin(),p[i].styles.end(),finite)))ids.push_back(i);
    Vec out(raw.size(),missing);
    if(ids.size()<3)return out;
    Vec y;std::set<std::string> industries;
    for(auto i:ids){y.push_back(raw[i]);industries.insert(p[i].industry);}
    std::vector<Vec> basis;
    for(const auto& industry:industries){
        Vec col;for(auto i:ids)col.push_back(p[i].industry==industry?1.:0.);
        add_basis(basis,std::move(col));
    }
    if(full)for(std::size_t k=0;k<p[ids.front()].styles.size();++k){
        Vec col;for(auto i:ids)col.push_back(p[i].styles[k]);
        add_basis(basis,std::move(col));
    }
    if(basis.size()+1>=ids.size())return out;
    double original=std::sqrt(dot(y,y));
    for(const auto& q:basis)subtract_projection(y,q);
    // Do not lever numerical roundoff into a full-gross portfolio.
    if(std::sqrt(dot(y,y))<=std::max(original,1e-15)*1e-10)return out;
    for(std::size_t j=0;j<ids.size();++j)out[ids[j]]=y[j];
    return out;
}
struct Stats { double ann{},sharpe{},ic{},ir{},dd{},turn{}; };
Stats stats(const std::vector<Daily>& ds,int layer) {
    Vec r,i,t;double equity=1,peak=1,dd=0;
    for(const auto& d:ds){
        double v=d.returns[layer]; if(finite(v)){r.push_back(v);equity*=1+v;peak=std::max(peak,equity);dd=std::min(dd,equity/peak-1);}
        if(finite(d.ic[layer]))i.push_back(d.ic[layer]);
        if(finite(d.turnover[layer]))t.push_back(d.turnover[layer]);
    }
    double m=mean(r),s=sd(r),im=mean(i),is=sd(i);
    return {metric(m*252),metric(m/s*std::sqrt(252.)),metric(im),metric(im/is),dd,metric(mean(t))};
}
Json stat_json(const Stats& s){
    return {{"ann_return",s.ann},{"sharpe",s.sharpe},{"ic_mean",s.ic},{"ic_ir",s.ir},{"max_drawdown",s.dd},{"turnover_daily",s.turn}};
}
std::vector<Daily> aggregate(const std::vector<Realized>& cohorts,const Stamp& cutoff){
    std::map<Day,std::vector<const Realized*>> groups;
    for(const auto& c:cohorts)if(Stamp{c.observed.date,2359,59}<=cutoff)groups[c.observed.date].push_back(&c);
    std::vector<Daily> out;
    for(auto& [date,cs]:groups){
        Daily d{date,nan3,nan3,nan3};
        for(int l=0;l<3;++l){
            Vec r,i,t;
            for(auto c:cs){r.push_back(c->returns[l]);i.push_back(c->ic[l]);t.push_back(c->turnover[l]);}
            // One missing cohort invalidates the daily P&L, without changing decision weights.
            if(std::all_of(r.begin(),r.end(),finite)) d.returns[l]=mean(r);
            d.ic[l]=mean(i);d.turnover[l]=mean(t);
        }
        out.push_back(d);
    }
    return out;
}
bool bit_equal(double a,double b){return std::bit_cast<std::uint64_t>(a)==std::bit_cast<std::uint64_t>(b);}
void compare_number(CausalGate& g,double a,double b){
    ++g.comparisons;
    if(!bit_equal(a,b)){g.passed=false; g.max_abs_diff=std::max(g.max_abs_diff,finite(a)&&finite(b)?std::abs(a-b):std::numeric_limits<double>::max());}
}
void compare_position(CausalGate& g,const Position& a,const Position& b){
    if(a.key!=b.key||a.halt_known!=b.halt_known||a.buyable!=b.buyable||a.sellable!=b.sellable||a.industry_known!=b.industry_known){g.passed=false;g.max_abs_diff=std::numeric_limits<double>::max();}
    for(int l=0;l<3;++l){compare_number(g,a.score[l],b.score[l]);compare_number(g,a.weight[l],b.weight[l]);}
}
void compare(CausalGate& g,const Result& a,const Result& b){
    if(a.positions.size()!=b.positions.size()||a.cohorts.size()!=b.cohorts.size()||a.daily.size()!=b.daily.size()){
        g.passed=false;g.max_abs_diff=std::numeric_limits<double>::max();return;
    }
    for(std::size_t i=0;i<a.positions.size();++i)compare_position(g,a.positions[i],b.positions[i]);
    for(std::size_t i=0;i<a.cohorts.size();++i){
        auto& x=a.cohorts[i];auto& y=b.cohorts[i];
        if(x.decision!=y.decision||x.observed!=y.observed||x.valid!=y.valid||x.missing_count!=y.missing_count){g.passed=false;g.max_abs_diff=std::numeric_limits<double>::max();}
        for(int l=0;l<3;++l){compare_number(g,x.returns[l],y.returns[l]);compare_number(g,x.ic[l],y.ic[l]);compare_number(g,x.turnover[l],y.turnover[l]);}
    }
    for(std::size_t i=0;i<a.daily.size();++i){
        auto& x=a.daily[i];auto& y=b.daily[i];
        if(x.date!=y.date){g.passed=false;g.max_abs_diff=std::numeric_limits<double>::max();}
        for(int l=0;l<3;++l){compare_number(g,x.returns[l],y.returns[l]);compare_number(g,x.ic[l],y.ic[l]);compare_number(g,x.turnover[l],y.turnover[l]);}
    }
}
Result prefix(Result r,const Stamp& t){
    std::erase_if(r.positions,[&](const auto& x){return x.key.time>t;});
    std::erase_if(r.cohorts,[&](const auto& x){return x.observed>t;});
    std::erase_if(r.daily,[&](const auto& x){return Stamp{x.date,2359,59}>t;});
    return r;
}
std::uint64_t bounded(std::mt19937_64& rng,std::uint64_t n){
    auto threshold=(std::uint64_t(0)-n)%n;
    for(;;){auto x=rng();if(x>=threshold)return x%n;}
}
template<class T>void permute(std::vector<T>& a,std::mt19937_64& rng){
    for(std::size_t i=a.size();i>1;--i)std::swap(a[i-1],a[bounded(rng,i)]);
}
} // namespace

bool tail_minute(int m){return m>=1428&&m<=1457&&m%100<60;}
bool tradeable(const Panel& p,bool buy){
    if(!p.halted.has_value()||*p.halted||!finite(p.lower)||!finite(p.upper)||p.lower<=0||p.upper<=p.lower)return false;
    // A positive imputed price is not evidence of a real opposite-side order.
    const double price=buy?p.ask:p.bid, qty=buy?p.ask_size:p.bid_size;
    if(!finite(price)||!finite(qty)||qty<=0||price<p.lower||price>p.upper)return false;
    if(finite(p.bid)&&finite(p.ask)&&p.bid_size>0&&p.ask_size>0&&p.bid>p.ask)return false;
    // Strict mode: do not enter at the adverse daily limit, even if a quote exists.
    return buy?price<p.upper:price>p.lower;
}
void validate(const Input& in){
    require(in.calendar.size()>=2,"calendar must include previous trading day");
    for(const auto& d:in.calendar)date_ok(d);
    require(std::is_sorted(in.calendar.begin(),in.calendar.end())&&std::adjacent_find(in.calendar.begin(),in.calendar.end())==in.calendar.end(),"calendar not sorted unique");
    auto trading=[&](const Stamp& s){stamp_ok(s);require(std::binary_search(in.calendar.begin(),in.calendar.end(),s.date),"date not on trading calendar");};
    std::set<Key> s,p;
    for(const auto& x:in.signals){trading(x.key.time);require(!x.key.code.empty()&&s.insert(x.key).second,"duplicate/empty signal key");require(x.key.time.date>in.calendar.front(),"missing predecessor trading date");}
    std::optional<std::size_t> k;
    std::map<Stamp,Stamp> maturity;
    for(const auto& x:in.panel){
        trading(x.key.time);trading(x.label_time);require(x.label_time>x.key.time,"label must mature strictly after decision");
        if(!x.industry_date.empty())date_ok(x.industry_date);
        require(!x.key.code.empty()&&p.insert(x.key).second,"duplicate/empty panel key");
        if(!k)k=x.styles.size();
        require(x.styles.size()==*k,"inconsistent style dimension");
        auto [it,ok]=maturity.emplace(x.key.time,x.label_time);
        require(ok||it->second==x.label_time,"cohort must have a common known label maturity");
    }
    for(const auto& key:s)require(p.contains(key),"signal is missing its explicit panel row");
}
void validate_config(const Config& c){
    require(finite(c.fee)&&c.fee>=0&&finite(c.impact)&&c.impact>=0,"invalid cost");
    require(finite(c.max_participation)&&c.max_participation>0&&c.max_participation<=1,"invalid participation");
    require(finite(c.session_seconds)&&c.session_seconds>0&&finite(c.reference_tau)&&c.reference_tau>0&&c.reference_tau<=c.session_seconds,"invalid reference capacity parameters");
    auto grid=[](const Vec& x){return x.size()>=2&&std::all_of(x.begin(),x.end(),[](double v){return finite(v)&&v>0;})&&std::is_sorted(x.begin(),x.end())&&std::adjacent_find(x.begin(),x.end())==x.end();};
    require(grid(c.q_grid)&&grid(c.tau_grid)&&c.tau_grid.back()<=c.session_seconds,"invalid Q/tau grid");
    require(c.placebo_repetitions>=16&&c.placebo_repetitions<=256,"placebo repetitions 16..256");
}
Result evaluate(const Input& in,const Config& cfg,const Stamp& cutoff){
    validate(in);validate_config(cfg);stamp_ok(cutoff);
    auto signals=in.signals;
    std::sort(signals.begin(),signals.end(),[](auto& a,auto& b){return a.key<b.key;});
    std::map<Key,const Panel*> panel;
    for(auto& p:in.panel)if(p.key.time<=cutoff)panel.emplace(p.key,&p);
    Result out;
    std::array<std::map<std::string,double>,3> prior;
    for(std::size_t start=0;start<signals.size();){
        Stamp t=signals[start].key.time;
        if(t>cutoff)break;
        std::size_t end=start+1;while(end<signals.size()&&signals[end].key.time==t)++end;
        if(cfg.tail_window&&!tail_minute(t.minute)){start=end;continue;}
        auto prev=*std::prev(std::lower_bound(in.calendar.begin(),in.calendar.end(),t.date));
        Realized cohort;cohort.decision=t;cohort.returns=cohort.ic=cohort.turnover=nan3;
        Vec raw;
        for(std::size_t j=start;j<end;++j){
            const auto& s=signals[j];auto it=panel.find(s.key);
            if(it==panel.end())continue; // no quote, no position
            auto p=*it->second;
            // Explicit availability: do not expose a label before its maturity.
            if(p.label_time>cutoff)p.forward_return=missing;
            Position pos;pos.key=s.key;pos.halt_known=p.halted.has_value();
            pos.buyable=tradeable(p,true);pos.sellable=tradeable(p,false);
            pos.industry_known=!p.industry.empty()&&!p.industry_date.empty()&&p.industry_date<=prev;
            pos.score=nan3;
            double v=(pos.buyable||pos.sellable)&&finite(s.score)?s.score:missing;
            raw.push_back(v);cohort.rows.push_back(std::move(p));cohort.positions.push_back(pos);
        }
        start=end;
        if(raw.empty())continue;
        cohort.observed=cohort.rows.front().label_time;
        // Raw scores centered cross-sectionally; no dependence on future labels.
        double avg=mean(raw);for(auto& x:raw)if(finite(x))x-=avg;
        std::array<Vec,3> scores{raw,neutral(raw,cohort.rows,cohort.positions,false),neutral(raw,cohort.rows,cohort.positions,true)};
        for(int l=0;l<3;++l){
            double gross=0;
            for(std::size_t j=0;j<raw.size();++j){
                auto& pos=cohort.positions[j];double v=scores[l][j];
                if(!finite(v)||(v>0&&!pos.buyable)||(v<0&&!pos.sellable))v=missing;
                pos.score[l]=v;if(finite(v))gross+=std::abs(v);
            }
            Vec xs,ys;double pnl=0;bool missing_weight=false;
            // For attribution IC, residualize realized labels on the same PIT design,
            // on finite matched scores only. P&L remains the actual weighted raw label.
            Vec labels;
            for(std::size_t j=0;j<raw.size();++j)labels.push_back(finite(cohort.positions[j].score[l])?cohort.rows[j].forward_return:missing);
            if(l!=0)labels=neutral(labels,cohort.rows,cohort.positions,l==2);
            auto old=prior[l];std::map<std::string,double> current;double turnover=0;
            for(std::size_t j=0;j<raw.size();++j){
                auto& pos=cohort.positions[j];auto& row=cohort.rows[j];
                double score=pos.score[l],w=gross>1e-14&&finite(score)?score/gross:0.;
                pos.weight[l]=w;current[pos.key.code]=w;
                turnover+=std::abs(w-old[pos.key.code]);old.erase(pos.key.code);
                if(finite(score)){
                    if(finite(row.forward_return)){xs.push_back(score);ys.push_back(labels[j]);++cohort.valid[l];}
                    else{++cohort.missing_count[l];if(w!=0)missing_weight=true;}
                }
                if(w!=0&&finite(row.forward_return))pnl+=w*row.forward_return;
            }
            for(auto& [_,w]:old)turnover+=std::abs(w);
            prior[l]=std::move(current);cohort.turnover[l]=turnover;
            if(gross>1e-14&&!missing_weight)cohort.returns[l]=pnl-cfg.fee*turnover;
            cohort.ic[l]=corr(xs,ys);
        }
        out.positions.insert(out.positions.end(),cohort.positions.begin(),cohort.positions.end());
        if(cohort.observed<=cutoff)out.cohorts.push_back(std::move(cohort));
    }
    out.daily=aggregate(out.cohorts,cutoff);
    return out;
}
CausalGate causal_gate(const Input& in,const Config& cfg,Evaluator engine){
    CausalGate gate{true,0,0};
    const auto full=engine(in,cfg,{dev_end,2359,59});
    std::set<Stamp> cuts;
    for(const auto& s:in.signals)cuts.insert(s.key.time);
    for(const auto& p:in.panel){cuts.insert(p.key.time);cuts.insert(p.label_time);cuts.insert({p.label_time.date,2359,59});}
    if(cuts.empty())return {false,0,0};
    // At all observable event boundaries and closing boundaries, the prefix is constant until next event.
    // Include the previous second for strict > (also tests time immediately before first observation).
    auto events=cuts;
    for(auto t:events)if(t.minute>0||t.second>0){
        if(t.second>0)--t.second;else{t.minute=t.minute%100?t.minute-1:t.minute-41;t.second=59;}cuts.insert(t);
    }
    for(const auto& t:cuts){
        auto base=prefix(full,t);
        compare(gate,base,engine(in,cfg,t));
        for(double poison:{missing,1e9,-1e9}){
            auto modified=in;
            for(auto& s:modified.signals)if(s.key.time>t)s.score=poison;
            for(auto& p:modified.panel){
                if(p.key.time>t){
                    p.bid=p.ask=p.bid_size=p.ask_size=p.lower=p.upper=p.volatility=p.liquidity=p.market_cap=poison;
                    std::fill(p.styles.begin(),p.styles.end(),poison);
                }
                if(p.label_time>t)p.forward_return=poison;
            }
            compare(gate,base,prefix(engine(modified,cfg,{dev_end,2359,59}),t));
            compare(gate,base,engine(modified,cfg,t));
        }
    }
    gate.passed=gate.passed&&gate.comparisons>0;
    return gate;
}
std::array<PlaceboGate,2> placebo_gates(const Input& in,const Config& cfg){
    validate(in);validate_config(cfg);
    auto sorted=in;
    std::sort(sorted.signals.begin(),sorted.signals.end(),[](auto& a,auto& b){return a.key<b.key;});
    std::map<Stamp,std::vector<std::size_t>> groups;
    std::map<Key,double> lookup;
    for(std::size_t i=0;i<sorted.signals.size();++i){
        const auto& s=sorted.signals[i];lookup.emplace(s.key,s.score);
        groups[s.key.time].push_back(i);
    }
    std::vector<Stamp> times;for(const auto& [t,_]:groups)times.push_back(t);
    std::array<PlaceboGate,2> out;
    if(times.size()<2)return out;
    for(int mode=0;mode<2;++mode){
        std::mt19937_64 rng(cfg.seed+mode);Vec replicate_means;
        for(std::size_t r=0;r<cfg.placebo_repetitions;++r){
            auto x=sorted;
            if(mode==0){
                // A common nonzero circular cohort offset keeps the signal cross-section
                // and identity intact. Missing source observations remain missing.
                auto offset=1+bounded(rng,times.size()-1);
                for(std::size_t j=0;j<times.size();++j)for(auto index:groups.at(times[j])){
                    Key source{times[(j+offset)%times.size()],x.signals[index].key.code};
                    auto it=lookup.find(source);x.signals[index].score=it==lookup.end()?missing:it->second;
                }
            }else{
                for(const auto& [_,ids]:groups){
                    std::vector<std::size_t> eligible;
                    for(auto i:ids)if(finite(sorted.signals[i].score))eligible.push_back(i);
                    auto source=eligible;permute(source,rng);
                    for(std::size_t j=0;j<eligible.size();++j)x.signals[eligible[j]].score=sorted.signals[source[j]].score;
                }
            }
            auto res=evaluate(x,cfg);Vec ics;for(auto& d:res.daily)if(finite(d.ic[0]))ics.push_back(d.ic[0]);
            if(ics.size()>=8)replicate_means.push_back(mean(ics));
        }
        auto n=replicate_means.size();double m=mean(replicate_means),t=tstat(replicate_means);
        // Equivalence bound + two-sided Monte-Carlo mean null check (conservative threshold).
        out[mode]={n==cfg.placebo_repetitions&&finite(t)&&std::abs(t)<=3.0&&std::abs(m)<=0.03,m,t,n};
    }
    return out;
}
Json attribution(const Result& r){
    Json out=Json::object();
    for(int l=0;l<3;++l)out[std::array{"raw","industry_neutral","full_risk_idio"}[l]]=stat_json(stats(r.daily,l));
    Vec delta;for(auto& d:r.daily)if(finite(d.returns[1])&&finite(d.returns[2]))delta.push_back(d.returns[2]-d.returns[1]);
    out["full_risk_idio"]["incremental_residual_tstat"]=metric(tstat(delta));
    return out;
}
Json conditional_slices(const Result& r){
    Json result=Json::array();
    // Per-cohort cross-sectional terciles (no whole-sample quantiles), raw signed exposure.
    for(int dim=0;dim<4;++dim){
        std::map<std::string,std::vector<Realized>> by;
        std::map<std::string,std::size_t> counts;
        for(const auto& c:r.cohorts){
            std::map<std::string,std::vector<std::size_t>> buckets;
            std::vector<std::pair<double,std::size_t>> sorted;
            for(std::size_t j=0;j<c.rows.size();++j){
                auto& p=c.rows[j];
                if(dim==3){if(!p.regime.empty())buckets[p.regime].push_back(j);}
                else{double v=dim==0?p.volatility:dim==1?p.liquidity:p.market_cap;if(finite(v))sorted.emplace_back(v,j);}
            }
            std::sort(sorted.begin(),sorted.end());
            for(std::size_t n=0;n<sorted.size();++n)buckets[std::array{"low","mid","high"}[std::min<std::size_t>(2,n*3/sorted.size())]].push_back(sorted[n].second);
            for(auto& [bucket,ids]:buckets){
                Realized b;b.observed=c.observed;b.returns=b.ic=b.turnover=nan3;Vec xs,ys;double pnl=0,gross=0;bool invalid=false;
                for(auto j:ids){
                    auto& p=c.positions[j];auto& row=c.rows[j];double w=p.weight[0];
                    if(finite(p.score[0])&&finite(row.forward_return)){xs.push_back(p.score[0]);ys.push_back(row.forward_return);++counts[bucket];}
                    if(w!=0){gross+=std::abs(w);if(!finite(row.forward_return))invalid=true;else pnl+=w*row.forward_return;}
                }
                if(gross>0&&!invalid)b.returns[0]=pnl/gross;
                b.ic[0]=corr(xs,ys);by[bucket].push_back(std::move(b));
            }
        }
        for(auto& [bucket,cs]:by){auto s=stats(aggregate(cs,{dev_end,2359,59}),0);
            result.push_back({{"dimension",std::array{"volatility","liquidity","market_cap","regime"}[dim]},{"bucket",bucket},{"n_obs",counts[bucket]},{"ic_mean",s.ic},{"sharpe",s.sharpe},{"ann_return",s.ann}});
        }
    }
    return result;
}
Json regime_decay(const Result& r,const std::string& rule,const std::string& when){
    Json sub=Json::array();Vec time,ics;
    // Consecutive runs of an ex-ante market regime; mixed cohorts explicitly classified.
    std::map<Day,std::set<std::string>> regimes;
    for(auto& c:r.cohorts)for(auto& p:c.rows)regimes[c.observed.date].insert(p.regime);
    for(std::size_t i=0;i<r.daily.size();){
        auto label=[&](const Day& d){auto& g=regimes[d];return g.size()==1&&!g.begin()->empty()?*g.begin():std::string("mixed_or_unknown");};
        auto name=label(r.daily[i].date);std::size_t j=i+1;
        while(j<r.daily.size()&&label(r.daily[j].date)==name)++j;
        std::vector<Daily> part(r.daily.begin()+i,r.daily.begin()+j);auto s=stats(part,0);
        sub.push_back({{"label",name},{"date_min",part.front().date},{"date_max",part.back().date},{"sharpe",s.sharpe},{"ic_mean",s.ic}});
        i=j;
    }
    if(!r.daily.empty())for(auto& d:r.daily)if(finite(d.ic[0])){
        time.push_back((research::trading_day(d.date)-research::trading_day(r.daily.front().date)).count()/365.25);ics.push_back(d.ic[0]);
    }
    double slope=corr(time,ics)*sd(ics)/sd(time);
    return {{"rule_regime",rule},{"valid_when",when},{"slope_per_year",metric(slope)},{"subperiods",sub}};
}
namespace {
struct Capacity {double net{missing},sharpe{missing},fill{missing};};
Capacity capacity_at(const Result& r,const Config& cfg,double q,double tau){
    std::map<Day,Vec> daily;double filled=0,requested=0;
    for(const auto& c:r.cohorts){
        double pnl=0,gross=0;bool valid=true;
        for(std::size_t i=0;i<c.rows.size();++i){
            const auto& p=c.rows[i];double w=c.positions[i].weight[0];
            if(w==0)continue;
            double wabs=std::abs(w);gross+=wabs;requested+=wabs;
            // Liquidity is PIT daily traded notional (CNY), scaled by execution duration.
            if(!finite(p.forward_return)||!finite(p.liquidity)||p.liquidity<=0){valid=false;continue;}
            double available=p.liquidity*tau/cfg.session_seconds;
            double participation=q*wabs/available;
            double fill=std::min(1.,cfg.max_participation/participation);
            double effective=participation*fill;
            filled+=wabs*fill;
            pnl+=fill*(w*p.forward_return-wabs*(2*cfg.fee+cfg.impact*std::sqrt(effective)));
        }
        daily[c.observed.date].push_back(valid&&gross>0?pnl:missing);
    }
    Vec net;
    for(auto& [_,v]:daily)if(std::all_of(v.begin(),v.end(),finite))net.push_back(mean(v));
    double m=mean(net),s=sd(net);
    return {252*m,s>0?m/s*std::sqrt(252.):missing,requested>0?filled/requested:missing};
}
std::array<double,2> marginals(const Result& r,const Config& cfg,double q,double tau){
    double delta=q*1e-4;auto a=capacity_at(r,cfg,q-delta,tau),b=capacity_at(r,cfg,q+delta,tau);
    return {((q+delta)*b.net-(q-delta)*a.net)/(2*delta),(b.sharpe-a.sharpe)/(2*delta)};
}
double root(const Result& r,const Config& cfg,int k){
    auto f=[&](double q){return marginals(r,cfg,q,cfg.reference_tau)[k];};
    // First positive-to-nonpositive derivative crossing in calibrated search interval.
    for(std::size_t i=1;i<cfg.q_grid.size();++i){
        double lo=cfg.q_grid[i-1],hi=cfg.q_grid[i],a=f(lo),b=f(hi);
        if(!finite(a)||!finite(b)||a<=0||b>0)continue;
        for(int k2=0;k2<48;++k2){double mid=std::sqrt(lo*hi);if(f(mid)>0)lo=mid;else hi=mid;}
        return (lo+hi)/2;
    }
    return 0.; // schema numeric sentinel: no positive-to-nonpositive crossing bracketed
}
}
Json capacity_surface(const Result& r,const Config& cfg){
    validate_config(cfg);Json pts=Json::array();
    for(double tau:cfg.tau_grid)for(double q:cfg.q_grid){
        auto c=capacity_at(r,cfg,q,tau);auto m=marginals(r,cfg,q,tau);
        pts.push_back({{"q_notional_cny",q},{"tau_exec_sec",tau},{"net_ann_return",metric(c.net)},{"net_sharpe",metric(c.sharpe)},
        {"marginal_return",metric(m[0])},{"marginal_sharpe",metric(m[1])},{"fill_rate",metric(c.fill)}});
    }
    return {{"points",pts},{"inflection_marginal_return_q_cny",root(r,cfg,0)},{"inflection_marginal_sharpe_q_cny",root(r,cfg,1)}};
}
Json audit_invariants(){
    Input x; x.calendar={"2025-09-25","2025-09-26","2025-09-29","2025-09-30"};
    for(int j=0;j<8;++j){
        Key key{{"2025-09-29",1428},std::to_string(j)};
        x.signals.push_back({key,double(j)});
        Panel p; p.key=key;p.label_time={"2025-09-29",1457};p.bid=9.9;p.ask=10.1;p.bid_size=p.ask_size=100;
        p.lower=9;p.upper=11;p.halted=false;p.industry_date="2025-09-26";p.industry=j<4?"A":"B";p.styles={double(j%3)};
        p.forward_return=0.01*j;p.liquidity=1e8;p.regime="normal";
        x.panel.push_back(p);
    }
    auto a=evaluate(x,Config{});
    auto halt=x;halt.panel[7].halted.reset();auto h=evaluate(halt,Config{});
    auto ind=x;ind.panel[7].industry_date="2025-09-28";auto i=evaluate(ind,Config{});
    auto ret=x;ret.panel[7].forward_return=missing;auto m=evaluate(ret,Config{});
    auto late=x;for(auto& s:late.signals)s.key.time.minute=1458;for(auto& p:late.panel){p.key.time.minute=1458;p.label_time.minute=1500;}
    return {{"halt_known_fail_closed_verified",!h.positions.back().halt_known&&!h.positions.back().buyable&&!h.positions.back().sellable&&h.positions.back().weight[0]==0},
        {"industry_t_minus_1_verified",a.positions.back().industry_known&&!i.positions.back().industry_known&&!finite(i.positions.back().score[1])},
        {"missing_return_no_zero_fill_verified",m.cohorts.front().missing_count[0]==1&&!finite(m.cohorts.front().returns[0])&&m.positions.back().weight[0]==a.positions.back().weight[0]},
        {"tail_window_1428_1457_verified",tail_minute(1428)&&tail_minute(1457)&&!tail_minute(1427)&&!tail_minute(1458)&&evaluate(late,Config{}).positions.empty()}};
}
Json evidence_card(const Input& in,const Config& cfg,const Json& meta){
    validate(in);validate_config(cfg);
    require(!in.signals.empty()&&!in.panel.empty(),"empty evidence input");
    auto result=evaluate(in,cfg);auto causal=causal_gate(in,cfg);auto placebo=placebo_gates(in,cfg);
    auto gates=audit_invariants();
    gates["causal_truncation_bit_exact"]=causal.passed;
    gates["causal_truncation_max_abs_diff"]=causal.max_abs_diff;
    gates["placebo_time_shift_passed"]=placebo[0].passed;gates["placebo_time_shift_ic"]=metric(placebo[0].ic);
    gates["placebo_cross_section_passed"]=placebo[1].passed;gates["placebo_cross_section_ic"]=metric(placebo[1].ic);
    auto sha=meta.at("git_sha").get<std::string>();
    auto timestamp=meta.at("created_at").get<std::string>();
    static const std::regex beijing(R"([0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]+)?\+08:00)");
    require(std::regex_match(timestamp,beijing),"created_at must be ISO Beijing time");
    research::trading_day(timestamp.substr(0,10));
    for(auto k:{"experiment_id","hypothesis_id","universe","rule_regime","valid_when"})
        require(meta.at(k).get<std::string>().find_first_not_of(" \t\r\n")!=std::string::npos,std::string("empty metadata: ")+k);
    require(sha.size()==40&&sha.find_first_not_of("0123456789abcdef")==std::string::npos,"git_sha must be 40 lowercase hexadecimal characters");
    auto coord=meta.at("coordinates");
    const std::map<std::string,std::set<std::string>> allowed{
        {"information_source",{"l2_orderbook","l1_bar","fundamental_pit","cross_asset","composite"}},
        {"horizon_bucket",{"intraday_sec_min","intraday_session","overnight_t1","multi_day_2_10","swing_10p"}},
        {"execution_channel",{"twap_vwap","active_limit","passive_queue","auction","inventory_t0"}},
        {"role",{"alpha","risk","cost_execution","capacity","structural_diagnostic"}},
        {"explore_exploit",{"explore","exploit"}}};
    require(coord.size()==allowed.size(),"coordinate fields mismatch");
    for(auto& [k,v]:allowed)require(v.contains(coord.at(k).get<std::string>()),"invalid coordinate: "+k);
    require(coord["execution_channel"]=="twap_vwap"||coord["execution_channel"]=="active_limit","unsupported execution channel in v1");
    require(meta.at("trial_count").is_number_integer(),"trial_count must be integer"); auto trial=meta.at("trial_count").get<int>();require(trial>0||(trial==0&&coord["role"]=="structural_diagnostic"),"zero trials reserved for engineering diagnostics");
    std::set<Day> dates;
    for(auto& s:in.signals)dates.insert(s.key.time.date);
    for(auto& p:in.panel){dates.insert(p.key.time.date);dates.insert(p.label_time.date);}
    Json series{{"dates",Json::array()},{"net_returns",Json::array()}};
    std::size_t missing_days=0,missing_labels=0,valid_labels=0;
    for(auto& c:result.cohorts){missing_labels+=c.missing_count[0];valid_labels+=c.valid[0];}
    // Frozen schema cannot represent null daily returns; omit invalid days and count them explicitly.
    for(auto& d:result.daily){if(finite(d.returns[0])){series["dates"].push_back(d.date);series["net_returns"].push_back(d.returns[0]);}else ++missing_days;}
    bool gates_ok=causal.passed&&placebo[0].passed&&placebo[1].passed&&!series["dates"].empty();
    for(auto key:{"halt_known_fail_closed_verified","industry_t_minus_1_verified","missing_return_no_zero_fill_verified","tail_window_1428_1457_verified"})gates_ok=gates_ok&&gates[key].get<bool>();
    std::string notes="Engineering evaluator; signed exposure diagnostic, not executable short inventory. Missing raw labels="+std::to_string(missing_labels)+
        "; valid raw labels="+std::to_string(valid_labels)+"; omitted invalid daily returns="+std::to_string(missing_days)+
        "; undefined aggregate metrics use schema sentinel 0; capacity root 0 means no bracketed crossing; net daily returns are fee-adjusted raw at unit notional (capacity separate). Placebo t="+
        std::to_string(placebo[0].tstat)+","+std::to_string(placebo[1].tstat)+
        "; causal comparisons="+std::to_string(causal.comparisons)+"; reference tau="+std::to_string(cfg.reference_tau)+"s.";
    // Stable ID is an explicit experiment/hypothesis/commit identity, not wall time.
    std::string id=meta.at("experiment_id").get<std::string>()+":"+meta.at("hypothesis_id").get<std::string>()+":"+sha;
    Json card={{"schema_version","evidence_card.v1"},{"card_id",id},{"experiment_id",meta.at("experiment_id").get<std::string>()},{"hypothesis_id",meta.at("hypothesis_id").get<std::string>()},
        {"created_at",meta.at("created_at").get<std::string>()},{"git_sha",sha},{"engine_version","eval_core.v1"},{"coordinates",coord},
        {"data_scope",{{"split","dev_only"},{"date_min",*dates.begin()},{"date_max",*dates.rbegin()},{"trading_days",dates.size()},{"universe",meta.at("universe").get<std::string>()},
                        {"mixed_container_io_filtered",false},{"trial_count",trial}}},
        {"ci_gates",gates},{"attribution",attribution(result)},{"conditional_slices",conditional_slices(result)},
        {"regime_decay",regime_decay(result,meta.at("rule_regime").get<std::string>(),meta.at("valid_when").get<std::string>())},
        {"capacity_surface",capacity_surface(result,cfg)},{"daily_returns_series",series},
        {"verdict",{{"status",gates_ok?"diagnostic_only":"reject"},{"death_reason",gates_ok?Json(nullptr):Json("ci_gate_failed")},{"notes",notes}}}};
    if(meta.value("synthetic_fixture",false)){
        require(trial==0&&coord["role"]=="structural_diagnostic","synthetic fixture must be zero-trial engineering diagnostic");
        card["extra"]={{"synthetic_fixture",true}};
    }
    return card;
}
} // namespace eval_core
