// V4-C2a r2: task-local native experiment on a strict 372-column common base.
#include "dev_physical.hpp"
#include "n2_retention.hpp"
#include "feature_policy.hpp"
#include <arrow/util/thread_pool.h>
#include <bit>
#include <sys/resource.h>

namespace {
using namespace stage1c;
using namespace stage1c::n2;
using namespace stage1c::dev_physical;
fs::path work;
constexpr int workers=16;
struct RunOptions{
    std::size_t members=25;
    int fold_window=0;
    int benchmark_cores=16;
    int benchmark_width=24;
    int benchmark_rows=800;
    std::string scheduler_mode="auto";
    fs::path reuse_manifest;
    std::string reuse_sha;
};
constexpr auto repaired_schema="v4-c2a-f3-causal-v1";

constexpr double p1_fee=21.42, intra_fee=9.0, sensitivity_fee=6.8;
constexpr int first_oof=117;
constexpr std::array<const char*,4> target_names{"T2","T3","11:00","14:27"};
struct RefRow {
    double close=missing,limit=missing,volume=missing,adj=missing,econ=missing,minute_close=missing,minute_volume=missing;
    std::array<double,4> l4{missing,missing,missing,missing}; // log cap, log ADV20, vol20, ret20
};
using RefBook=std::vector<std::unordered_map<int,RefRow>>;
struct Exit {int date=-1; double px=missing;};
using ExitBook=std::vector<std::unordered_map<int,Exit>>;
struct OutcomeV4 {bool entered=false,delayed=false;int mature=-1,mark=-1,desired=-1;double gross=missing,entry=missing;};
using Outcomes=std::vector<std::vector<std::array<OutcomeV4,4>>>;

bool positive(double x){return std::isfinite(x)&&x>0.;}
bool complete_l4(const Stock& s){return s.style.industry>=0 && std::ranges::all_of(s.style.x,[](double v){return std::isfinite(v);});}
std::vector<FeatureSpec> added_specs(const Json& c){
    require(c.at("base_width")==372&&c.at("total_width")==384,"Unexpected matrix width");
    std::vector<FeatureSpec> cols;
    for(const auto& x:c.at("columns")){
        std::string id=x; Json reg={{"type","continuous"},{"column",id},{"source",{{"owner","task"},{"objects",c.at("objects")}}}};
        cols.push_back({id,"task-native",std::move(reg),{},{}});
    }
    require(cols.size()==40,"Wrong 28+6+6 columns");return cols;
}
std::set<std::string> retention_boundary(const InputData& in,const std::vector<std::string>& ds){
    std::set<std::string> paths;
    const auto banks=day_banks(in.source,dev_end);
    const auto minute=signed_szse_minute_objects(in.source,dev_end);
    require(banks.size()==ds.size()&&minute.size()==ds.size(),"Retention source coverage mismatch");
    for(const auto& d:ds){
        require(d<=dev_end && minute.at(d).size()==12,"Retention minute partition mismatch");
        for(const auto& r:minute.at(d)) require(paths.insert(key(signed_path(r))).second,"Repeated minute object");
        const auto rec=in.source.control(banks.at(d)+"/day_receipts/"+d+"/model328/receipt.json",in.feature_days.at(d).at("receipt_sha256"));
        require(rec.at("date")==d&&rec.at("status")=="accepted"&&rec.at("source")=="model328","Retention factor receipt mismatch");
        int count=0;
        for(const auto& o:rec.at("artifacts")) if(o.at("role")=="panel"){
            require(paths.insert(key(signed_path(o))).second,"Repeated raw factor object");
            ++count;
        }
        require(count==1,"Expected one signed raw factor panel per Dev date");
    }
    return paths;
}
void retention_mode(){
    InputData input(work,false,"in/native-contract.json");
    const auto ds=approved_days(input);const auto l1=l1_manifest(input.source);
    auto paths=retention_boundary(input,ds);
    require(paths.size()==425*(12+1),"Retention physical path set incomplete");
    install_boundary(input,ds,l1,paths);
    produce_retention(input,fs::path(work)/"retention-source",dev_end,workers);
    const auto receipt=local_json(fs::path(work)/"retention-source/retention-receipt.json");
    require(receipt.at("first")==start&&receipt.at("last")==dev_end,"Retention calendar not fully Dev");
    auto audit=input.source.parquet_audit();
    write_json(fs::path(work)/"retention-boundary.json",{{"approved_paths",audit.at("approved_paths")},{"opened_paths",audit.at("opened").size()},{"max_date",dev_end},{"self_test",receipt.at("time_order_synthetic_fixture")}});
}
std::map<std::string,Json> receipt_map(const fs::path& p){
    std::map<std::string,Json> out;
    const auto j=local_json(p);
    for(const auto& r:j.at("records")){
        const std::string d=r.at("date");require(d>=start&&d<=dev_end&&out.emplace(d,r).second,"Wrong receipt dates");
    }
    require(out.size()==425,"Wrong receipt count");return out;
}
RefBook load_refs(const std::vector<std::string>&ds){
    auto root=fs::path(work);
    auto refs=receipt_map(root/"refs-receipt.json"),mins=receipt_map(root/"minute-receipt.json");
    RefBook out(ds.size());
    t2::parallel_work(ds.size(),workers,[&](std::size_t t){
        const auto& d=ds[t];auto& m=out[t];
        auto rf=Reader::parquet(root/"refs"/(d+".parquet"),refs.at(d));
        auto a=project(*rf,{"date","code","close","limit_down","volume","factor","econ_close","log_mcap","log_adv20","vol20","ret20"});
        for(Row i=0;i<a->num_rows();++i){
            require(date_at(column(*a,"date"),i)==d,"Unapproved L1 derived day");
            int code=stock_code(string_at(column(*a,"code"),i));auto get=[&](const char* k){return number(column(*a,k),i);};
            RefRow r;
            r.close=get("close");r.limit=get("limit_down");r.volume=get("volume");r.adj=get("factor");r.econ=get("econ_close");
            r.l4={get("log_mcap"),get("log_adv20"),get("vol20"),get("ret20")};
            require(m.emplace(code,r).second,"Repeated L1 key");
        }
        auto mf=Reader::parquet(root/"minute"/(d+".parquet"),mins.at(d));
        auto b=project(*mf,{"date","code","close1500","volume1500"});
        for(Row i=0;i<b->num_rows();++i){
            require(date_at(column(*b,"date"),i)==d,"Unapproved derived minute day");
            int code=stock_code(string_at(column(*b,"code"),i)); auto it=m.find(code);
            if(it==m.end()) continue;
            it->second.minute_close=number(column(*b,"close1500"),i);
            it->second.minute_volume=number(column(*b,"volume1500"),i);
        }
    });
    return out;
}
const RefRow& refat(const RefBook& b,int t,int code){
    static const RefRow none;auto it=b.at(t).find(code);return it==b.at(t).end()?none:it->second;
}
double adjusted(const RefBook& b,int origin,int dest,int code,double price){
    const auto f=refat(b,origin,code).adj,g=refat(b,dest,code).adj;
    return positive(f)&&positive(g)&&positive(price)?price*g/f:missing;
}
std::map<int,Exit> final_marks(const RefBook& b){
    std::map<int,Exit> result;
    for(int t=static_cast<int>(b.size())-1;t>=0;--t)
        for(const auto& [code,r]:b[t]) if(positive(r.adj)&&positive(r.limit)&&!result.contains(code))
            result.emplace(code,Exit{t,r.limit});
    return result;
}
bool sellable_close(const RefRow& r){
    // Close price proxy, not order-book execution proof: a traded 15:00 print
    // agreeing with signed L1, not locked at the lower limit.
    return positive(r.adj)&&positive(r.close)&&positive(r.limit)&&
        positive(r.volume)&&positive(r.minute_volume)&&positive(r.minute_close)&&
        std::abs(r.minute_close/r.close-1.)<=0.0002&&
        r.close>r.limit+1e-6&&r.minute_close>r.limit+1e-6;
}
ExitBook closing_exit(const RefBook& b){
    ExitBook out(b.size());std::unordered_map<int,Exit> next;
    for(int t=static_cast<int>(b.size())-1;t>=0;--t){
        for(const auto& [code,r]:b[t])if(sellable_close(r))next.insert_or_assign(code,Exit{t,r.close});
        out[t]=next;
    }
    return out;
}
ExitBook bid_exit(const std::vector<MatrixDay>& matrix,const Quotes& q){
    ExitBook out(matrix.size());std::unordered_map<int,Exit> next;
    for(int t=static_cast<int>(matrix.size())-1;t>=0;--t){
        for(std::size_t i=0;i<q[t].size();++i){
            const auto& s=matrix[t].day.stocks[i];const auto& e=q[t][i].q[0];
            if(s.halt_known&&!s.halted&&e.bid_real)next.insert_or_assign(s.code,Exit{t,e.bid});
        }
        out[t]=next;
    }
    return out;
}
void value_outcome(OutcomeV4& o,const RefBook& refs,const std::map<int,Exit>& final,int t,int code,double entry,int desired,std::optional<Exit> exit){
    o.entered=true; o.desired=desired; o.entry=entry;
    if(exit){
        require(exit->date>=desired&&exit->date>=t&&exit->date<static_cast<int>(refs.size()),"Exit maturity outside Dev");
        const double px=(exit->date==t)?exit->px:adjusted(refs,t,exit->date,code,exit->px);
        o.mature=exit->date;
        o.delayed=exit->date>desired;
        if(positive(px))o.gross=px/entry-1.;
        // Invalid adjustment stays unpriced, never substitute a later sale.
        return;
    }
    o.delayed=true;
    const auto it=final.find(code);
    if(it!=final.end()&&it->second.date>=t){
        const double px=adjusted(refs,t,it->second.date,code,it->second.px);
        if(positive(px)){o.mark=it->second.date;o.gross=px/entry-1.;}
    }
}
Outcomes all_outcomes(std::vector<MatrixDay>& matrix,const Quotes& q,const RefBook& refs){
    const auto ce=closing_exit(refs), be=bid_exit(matrix,q);const auto marks=final_marks(refs);
    Outcomes o(matrix.size());
    t2::parallel_work(matrix.size(),workers,[&](std::size_t j){
        auto t=static_cast<int>(j);auto& day=matrix[t].day;auto& a=o[t];a.resize(day.stocks.size());
        for(std::size_t i=0;i<a.size();++i){
            auto& s=day.stocks[i];const auto& r=q[t][i];const auto& v=refat(refs,t,s.code);
            s.style.x=v.l4;
            if(!r.event_eligible||!r.q[0].ask_real)continue;
            const auto& e=r.q[0];
            // P1 gross uses entry midpoint if both sides genuinely exist;
            // the registered cost wall charges both half-spreads explicitly.
            if(e.bid_real&&positive(e.bid)&&positive(e.ask))for(int k=0;k<2;++k){
                const double entry=(e.bid+e.ask)*.5;
                const int desired=t+2+k;
                std::optional<Exit> x;
                if(desired<static_cast<int>(matrix.size())){
                    auto it=ce[desired].find(s.code);if(it!=ce[desired].end())x=it->second;
                }
                value_outcome(a[i][k],refs,marks,t,s.code,entry,desired,x);
            }
            // Intraday uses actual signed executable ask/bid, so spread is
            // already embedded; the fee is commission + stamp duty only.
            for(int h=0;h<2;++h){
                auto& v=a[i][2+h];const auto& x=r.q[h+1];
                if(x.bid_real){value_outcome(v,refs,marks,t,s.code,e.ask,t,Exit{t,x.bid});continue;}
                std::optional<Exit> next;
                if(t+1<static_cast<int>(matrix.size())){
                    auto it=be[t+1].find(s.code);if(it!=be[t+1].end())next=it->second;
                }
                value_outcome(v,refs,marks,t,s.code,e.ask,t,next);
            }
        }
    });
    return o;
}
void causal_smoke(){
    RefBook b(5);for(int i=0;i<5;++i){RefRow r;r.adj=i<2?1.:2.;r.limit=4.;b[i][7]=r;}
    std::map<int,Exit> final{{7,Exit{4,4.}}};
    OutcomeV4 a;value_outcome(a,b,final,1,7,10.,3,Exit{3,6.});
    require(a.mature==3&&std::abs(a.gross-.2)<1e-12&&!a.delayed,"Cumulative adjustment fixture failed");
    OutcomeV4 x;value_outcome(x,b,final,1,7,10.,3,Exit{4,4.});
    require(x.mature==4&&x.delayed,"Delayed maturity fixture failed");
    OutcomeV4 z;value_outcome(z,b,final,3,7,10.,5,{});
    require(z.mark==4&&z.mature==-1&&z.delayed&&std::isfinite(z.gross),"Terminal mark fixture failed");
    require(!(x.mature<4)&&a.mature<4,"Strict fold equality fixture failed");
    self_test_retention();
}
struct Arm {std::string name;int target=0;int channel=0;bool residual=false;bool intraday=false;std::vector<std::size_t> cols;};
std::vector<std::size_t> range(std::size_t n){std::vector<std::size_t> x(n);std::iota(x.begin(),x.end(),0);return x;}
std::vector<Arm> arms(bool e4,const std::vector<FeatureSpec>& specs){
    std::vector<Arm> a;
    auto base=range(372);
    std::vector<std::string> names;
    for(const auto& spec:specs)names.push_back(spec.id);
    auto with_features=[&](std::vector<std::size_t> cols,int target,bool early){
        for(const auto& name:v4_feature_policy::approved(target,early)){
            const auto it=std::find(names.begin(),names.end(),name);
            require(it!=names.end()&&std::count(names.begin(),names.end(),name)==1,
                "Missing or duplicate approved V4B feature: "+name);
            const auto col=344+static_cast<std::size_t>(it-names.begin());
            require(col>=378,"V4B feature mapped into non-minute columns");
            cols.push_back(col);
        }
        std::sort(cols.begin(),cols.end());
        return cols;
    };
    if(!e4){
        a.push_back({"XDAY_372_T2_RAW_V4B_T1",0,1,false,false,with_features(base,0,false)});
        a.push_back({"XDAY_372_T3_RAW_V4B_T1",1,1,false,false,with_features(base,1,false)});
        a.push_back({"XDAY_372_T2_L4RESID_V4B_T1",0,1,true,false,with_features(base,0,false)});
        a.push_back({"XDAY_344_T2_L4RESID",0,1,true,false,range(344)});
    }
    for(int h=0;h<2;++h){
        const int target=h+2;
        if(e4){
            const std::string mode=local_json(fs::path(work)/"joint-decision.json").at("joint_mode");
            require(mode=="t1"||mode=="all4","Joint arm lacks preregistered positive component gate");
            a.push_back({"E4_372_PLUS_RET_V4B",target,h,false,true,with_features(range(378),target,mode=="all4")});
            continue;
        }
        a.push_back({"E0_372",target,h,false,true,base});
        a.push_back({"E1_372_PLUS_RETENTION",target,h,false,true,range(378)});
        a.push_back({"E2_372_PLUS_V4B_T1",target,h,false,true,with_features(base,target,false)});
        a.push_back({"E3_372_PLUS_V4B_ALL4",target,h,false,true,with_features(base,target,true)});
    }
    return a;
}
// Planned cross-day exits at/after the fold boundary are embargoed, not losses.
// Only a position whose desired sale is already due can receive the D4b causal mark.
struct FoldLabel {double gross=missing;int asof=-1;bool embargo=false,marked=false;};
FoldLabel fold_label(const OutcomeV4& z,const RefBook& refs,int t,int code,int cutoff,bool intraday){
    require(z.entered&&t<cutoff&&z.desired>=t&&positive(z.entry),"Invalid entered fold label");
    if(!intraday&&z.desired>=cutoff)return {missing,-1,true,false};
    if(z.mature>=0&&z.mature<cutoff){
        require(z.mature>=z.desired,"Training maturity before desired exit");
        return {z.gross,z.mature,false,false};
    }
    for(int d=cutoff-1;d>=t;--d){
        const double px=adjusted(refs,t,d,code,refat(refs,d,code).limit);
        if(positive(px))return {px/z.entry-1.,d,false,true};
    }
    // D4b refuses to silently delete an entered position with an unknown causal mark.
    throw std::runtime_error("No causal L1 lower-limit mark for due entered row");
}
std::vector<std::vector<double>> training_targets(const Arm& a,const std::vector<MatrixDay>& data,const Outcomes& o,const RefBook& refs,std::size_t cutoff,Json& audit){
    std::vector<std::vector<double>> result(cutoff);
    std::int64_t immature=0,marked=0,prior_mark=0,rows=0,unpriced=0,residual_missing=0,entered=0;
    int last_maturity=-1;
    for(std::size_t t=0;t<cutoff;++t){
        const auto& d=data[t].day;auto& y=result[t];y.resize(d.stocks.size(),missing);
        std::vector<double> valid;
        for(std::size_t i=0;i<y.size();++i){
            const auto& z=o[t][i][a.target];
            if(!z.entered)continue;
            ++entered;
            const auto label=fold_label(z,refs,static_cast<int>(t),d.stocks[i].code,static_cast<int>(cutoff),a.intraday);
            if(label.embargo){++immature;continue;}
            if(label.marked){++marked;prior_mark+=label.asof!=static_cast<int>(cutoff)-1;}
            if(!std::isfinite(label.gross)){++unpriced;continue;}
            if(!a.intraday&&!complete_l4(d.stocks[i])){++residual_missing;continue;}
            y[i]=label.gross;valid.push_back(label.gross);last_maturity=std::max(last_maturity,label.asof);
        }
        if(a.residual)y=orthogonalize(d,y,4);
        else if(!a.intraday&&!valid.empty()){
            const auto b=mean(valid);for(auto& v:y)if(std::isfinite(v))v-=b;
        }
        for(auto v:y)rows+=std::isfinite(v);
    }
    require(last_maturity<static_cast<int>(cutoff)&&rows>0,"Fold maturity leakage or empty training pool");
    audit={{"rows",rows},{"entered",entered},{"excluded_cross_fold",immature},{"causal_marked",marked},{"causal_mark_prior_day",prior_mark},{"excluded_unresolved",0},{"excluded_unpriced",unpriced},
        {"excluded_incomplete_l4",residual_missing},{"last_maturity_date",data[last_maturity].day.date},{"fold_test_first_day",data[cutoff].day.date}};
    return result;
}
void fix_selftest(){
    RefBook refs(6);
    for(int i=0;i<6;++i){RefRow r;r.adj=1.;r.limit=4.+i;refs[i][7]=r;}
    const auto final=final_marks(refs);
    OutcomeV4 intra;value_outcome(intra,refs,final,1,7,10.,1,Exit{4,8.});
    const auto i=fold_label(intra,refs,1,7,4,true);
    require(i.marked&&i.asof==3&&i.gross==7./10.-1.,"Intraday causal mark incorrect");
    OutcomeV4 due;value_outcome(due,refs,final,1,7,10.,3,Exit{4,8.});
    const auto d=fold_label(due,refs,1,7,4,false);
    require(d.marked&&d.asof==3&&d.gross==i.gross,"Due cross-day causal mark incorrect");
    for(const int desired:{4,5,6}){
        OutcomeV4 embargo;value_outcome(embargo,refs,final,2,7,10.,desired,{});
        const auto e=fold_label(embargo,refs,2,7,4,false);
        require(e.embargo&&!e.marked&&e.asof==-1&&!std::isfinite(e.gross),"Embargo became training loss");
    }
    OutcomeV4 matured;value_outcome(matured,refs,final,1,7,10.,3,Exit{3,8.});
    const auto m=fold_label(matured,refs,1,7,4,false);
    require(!m.marked&&!m.embargo&&m.asof==3&&m.gross==matured.gross,"Mature label changed");
    OutcomeV4 unresolved;value_outcome(unresolved,refs,final,1,7,10.,3,{});
    require(fold_label(unresolved,refs,1,7,4,false).gross==d.gross,"Unresolved due mark incorrect");
    require(v4_feature_policy::approved(2,false)==std::vector<std::string>{"return_excess_kurtosis"},"11:00 T1 map");
    require(v4_feature_policy::approved(3,true)==std::vector<std::string>{"close_vs_vwap","return_excess_kurtosis","early4_return"},"14:27 E-clock map");
    std::vector<FeatureSpec> specs;
    for(int j=0;j<34;++j)specs.push_back({"base"+std::to_string(j),"fixture",{}, {}, {}});
    for(auto name:{"early4_return","amount_hhi","amihud_median","return_excess_kurtosis","signed_jump","close_vs_vwap"})
        specs.push_back({name,"fixture",{}, {}, {}});
    const auto mapped=arms(false,specs);
    for(const auto& arm:mapped){
        for(const auto col:arm.cols)if(col>=378){
            require(specs[col-344].id!="amihud_median"&&specs[col-344].id!="early4_rebound","Failed feature entered an arm");
        }
        if(arm.name=="E2_372_PLUS_V4B_T1"&&arm.target==2)
            require(arm.cols.size()==373&&specs[arm.cols.back()-344].id=="return_excess_kurtosis","E2 column order mapping");
    }
    // Exercise actual training_targets, not merely the classification helper.
    std::vector<MatrixDay> matrix(5);Outcomes out(5);
    for(int t=0;t<5;++t){
        matrix[t].day.date="2024-01-0"+std::to_string(t+1);
        Stock stock{}; stock.code=7;stock.style.industry=1;stock.style.x={1.,2.,3.,4.};
        matrix[t].day.stocks.push_back(stock);out[t].resize(1);
    }
    out[1][0][0]=due;out[2][0][0].entered=true;out[2][0][0].desired=4;out[2][0][0].entry=10.;
    Json audit;
    const auto y=training_targets(Arm{"fixture",0,0,false,false,{}},matrix,out,refs,4,audit);
    require(std::isfinite(y[1][0])&&!std::isfinite(y[2][0])&&audit.at("rows")==1&&
            audit.at("causal_marked")==1&&audit.at("excluded_cross_fold")==1,"Training population seam failed");
    causal_smoke();
}
Json daily_metrics(const Arm& a,const Day& day,const std::vector<StockQuotes>& q,const std::vector<std::array<OutcomeV4,4>>& o,
                   const std::vector<double>& raw){
    auto scores=raw;
    if(a.intraday)scores=orthogonalize(day,scores,1);
    std::vector<std::size_t> order;
    std::vector<double> target(day.stocks.size(),missing),xs,ys,bm;
    for(std::size_t i=0;i<scores.size();++i){
        if(!std::isfinite(scores[i]))continue;
        order.push_back(i);
        const auto& z=o[i][a.target];
        if(z.entered&&std::isfinite(z.gross)){
            target[i]=z.gross;
            if(z.mature>=0){xs.push_back(scores[i]);ys.push_back(z.gross);}
        }
        if(!z.entered)bm.push_back(0.);
        else if(std::isfinite(z.gross))bm.push_back(z.gross);
    }
    require(!order.empty(),"Empty ranking pool");
    auto residual=a.intraday?std::vector<double>{}:orthogonalize(day,target,4);
    const double benchmark=mean(bm)*1e4,ic=pearson(ranks(xs),ranks(ys));
    std::sort(order.begin(),order.end(),[&](auto i,auto j){return scores[i]==scores[j]?day.stocks[i].code<day.stocks[j].code:scores[i]>scores[j];});
    Json result=Json::array();
    for(int pct:{1,2,5,10}){
        if(a.intraday&&pct==10)continue;
        const auto n=(order.size()*pct+99)/100;require(n>0,"Empty top selection");
        for(const std::string weight:{"EW","ADV20"}){
            if(a.intraday&&weight!="EW")continue;
            const auto fee=a.intraday?intra_fee:p1_fee;
            int entered=0,realized=0,delayed=0,unresolved=0,unpriced=0,specmissing=0,carry=0;
            double g=0.,net=0.,sens=0.,specific=0.,specsens=0.,D=0.,den=0.,entw=0.;
            for(std::size_t j=0;j<n;++j){
                const auto i=order[j]; const auto& s=day.stocks[i];const auto& z=o[i][a.target];
                const double w=weight=="EW"?1.:std::exp(s.style.x[1]);
                require(positive(w),"ADV20 weight missing in common P1 pool");
                den+=w;if(!z.entered)continue;
                ++entered;entw+=w;delayed+=z.delayed;unresolved+=z.mature<0;realized+=z.mature>=0;
                if(!std::isfinite(z.gross)){++unpriced;continue;}
                const double ret=1e4*z.gross;
                g+=w*ret;net+=w*(ret-fee);sens+=w*(ret-sensitivity_fee);
                if(z.delayed){D-=w*(ret-fee);++carry;}
                if(!a.intraday){
                    if(!std::isfinite(residual[i]))++specmissing;
                    else {specific+=w*(residual[i]*1e4-fee);specsens+=w*(residual[i]*1e4-sensitivity_fee);}
                }
            }
            result.push_back({{"date",day.date},{"arm",a.name},{"channel",target_names[a.target]},{"top_pct",pct},{"weight",weight},
                {"ranked",order.size()},{"selected",n},{"entered",entered},{"realized",realized},{"delayed",delayed},
                {"unresolved",unresolved},{"unpriced",unpriced},{"specific_missing",specmissing},
                {"entry_rate",double(entered)/n},{"weighted_entry_rate",entw/den},{"delay_rate",double(delayed)/n},
                {"gross_bp",unpriced?missing:g/den},{"net_bp",unpriced?missing:net/den},{"net_fee6p8_bp",unpriced?missing:sens/den},
                {"benchmark_bp",benchmark},{"excess_bp",unpriced?missing:net/den-benchmark},
                {"specific_net_bp",a.intraday||unpriced||specmissing?missing:specific/den},
                {"specific_fee6p8_bp",a.intraday||unpriced||specmissing?missing:specsens/den},
                {"D_bp",unpriced?missing:D/den},{"rank_ic",ic},{"rank_ic_support",xs.size()}});
        }
    }
    return result;
}
Json correlations(const std::vector<MatrixDay>& data,const std::vector<std::string>& names){
    std::vector<Json> result(12);
    t2::parallel_work(12,12,[&](std::size_t j){
        const auto add=372+j;std::vector<Moments> m(372);
        std::size_t valid=0,total=0;
        for(const auto& md:data){
            const auto w=md.values.size()/md.day.stocks.size();require(w==384,"Wrong wide matrix");
            for(std::size_t i=0;i<md.day.stocks.size();++i){
                const auto* row=md.values.data()+i*w;
                ++total;const auto x=row[add];if(!std::isfinite(x))continue;
                ++valid;for(int k=0;k<372;++k)if(std::isfinite(row[k]))m[k].add(x,row[k]);
            }
        }
        double best=-1.;int arg=-1;
        for(int k=0;k<372;++k){const auto r=m[k].correlation();if(std::isfinite(r)&&std::abs(r)>best){best=std::abs(r);arg=k;}}
        result[j]={{"column",names[28+j]},{"finite_rows",valid},{"total_rows",total},{"max_abs_corr",best<0?missing:best},
            {"argmax_base_index",arg},{"pair_rows",arg<0?0:m[arg].n},{"method","pooled pairwise Pearson on within-day R1 scaled aligned Dev features"}};
    });
    return Json(result);
}
// Explicitly pinned, accepted baseline receipts. No reuse based only on a
// filename: scientific identity, fold, target, feature order, members/seeds,
// support and artifact digest all have to agree.
struct BaselineReuse {
    fs::path root;
    Json entries=Json::array();
    BaselineReuse(const RunOptions& options,const std::string& identity){
        require(options.reuse_manifest.empty()==options.reuse_sha.empty(),"B0 manifest and pinned SHA must be paired");
        if(options.reuse_manifest.empty())return;
        const auto digest=pub::hash_file(options.reuse_manifest);
        require(digest.sha256==options.reuse_sha,"B0 manifest digest mismatch");
        const auto manifest=local_json(options.reuse_manifest);
        require(manifest.at("schema")=="v4-c2a-accepted-baseline-v1"&&manifest.at("status")=="accepted"&&
                manifest.at("science_identity")==identity,"B0 scientific identity differs");
        root=fs::canonical(options.reuse_manifest).parent_path();
        entries=manifest.at("entries");
        for(const auto& e:entries){
            require(e.at("first").get<std::string>()<=e.at("last").get<std::string>()&&
                    e.at("last").get<std::string>()<=dev_end,"B0 outside approved Dev fold");
            require(e.at("arm")=="E0_372"||e.at("arm")=="XDAY_344_T2_L4RESID","Not an accepted baseline arm");
        }
    }
    fs::path file(const std::string& name)const{
        require(!fs::path(name).is_absolute(),"B0 artifact path must be relative to receipt");
        const auto result=fs::canonical(root/name);
        const auto rel=result.lexically_relative(root);
        require(!rel.empty()&&*rel.begin()!="..","B0 artifact escaped signed receipt root");
        return result;
    }
    const Json* find(const Arm& arm,const Window& fold,const std::vector<Day>& days)const{
        const Json* found=nullptr;
        for(const auto& e:entries)if(e.at("arm")==arm.name&&e.at("channel")==target_names[arm.target]&&
            e.at("first")==days[fold.first].date&&e.at("last")==days[fold.last-1].date){
            require(found==nullptr,"Duplicate B0 fold receipt");found=&e;
        }
        return found;
    }
};
std::pair<Scores,Json> reuse_baseline(const BaselineReuse& source,const Json& e,
        const Arm& a,const Window& f,const std::vector<MatrixDay>& matrix,const std::vector<Day>& days,
        const std::vector<const Json*>& members,const Json& causal,const PredictionPool& pool,
        const std::string& stage,const std::vector<std::string>& feature_names){
    const auto started=std::chrono::steady_clock::now();
    require(e.at("status")=="accepted"&&e.at("stage")==stage&&e.at("features")==feature_names&&
            e.at("fit").at("fit_rows")==causal.at("rows"),"B0 fold contract differs");
    auto fit=e.at("fit");const auto& signed_members=fit.at("members");
    require(signed_members.size()==members.size(),"B0 member count differs");
    for(std::size_t i=0;i<members.size();++i){
        const auto& r=signed_members[i];const auto& m=*members[i];
        require(r.at("id")==m.at("id")&&r.at("seed")==m.at("seed")&&r.at("tree")==m.at("tree_id")&&
                r.at("iterations")==m.at("iteration")&&r.at("updates")==m.at("iteration")&&
                r.at("effective_parameters")==m.at("effective_parameters"),"B0 member receipt differs");
    }
    Scores scores;
    if(e.at("kind")=="predictions"){
        const auto& artifact=e.at("artifact");
        auto pq=Reader::parquet(source.file(artifact.at("path")),artifact);
        auto table=project(*pq,{"date","code","score"});
        ScoreLookup lookup(days,f.first,f.last);
        lookup.add(*table,"b0","score");scores=lookup.scores("b0");
    }else if(e.at("kind")=="models"){
        const auto test=rows_for(matrix,a.channel,f.first,f.last,a.cols,false,nullptr,nullptr,false,{},pool);
        std::vector<std::vector<double>> predictions;
        for(const auto& m:signed_members){
            const auto& r=m.at("model");const auto path=source.file(r.at("path"));
            const auto observed=pub::hash_file(path);
            require(observed.sha256==r.at("sha256").get<std::string>()&&observed.bytes==r.at("bytes"),"B0 model hash differs");
            void* raw=nullptr;int rounds=0;
            lgb_check(LGBM_BoosterCreateFromModelfile(path.string().c_str(),&rounds,&raw));
            std::unique_ptr<void,decltype(&LGBM_BoosterFree)> booster(raw,&LGBM_BoosterFree);
            require(rounds==m.at("iterations"),"B0 model rounds differ");
            predictions.push_back(predict_member(booster.get(),test,static_cast<int>(a.cols.size()),rounds));
        }
        scores=reduce_scores(predictions,test,matrix,f.first);
    }else throw std::runtime_error("Unrecognized B0 receipt kind");
    std::size_t scored=0;
    for(std::size_t t=f.first;t<f.last;++t){
        require(scores.at(t-f.first).size()==days[t].stocks.size(),"B0 stock support differs");
        for(std::size_t i=0;i<days[t].stocks.size();++i){
            const bool finite=std::isfinite(scores[t-f.first][i]);
            require(finite==pool(t,i),"B0 prediction pool differs");
            scored+=finite;
        }
    }
    require(scored==fit.at("scored_rows"),"B0 scored count differs");
    fit["reused_signed_baseline"]=true;fit["reuse_kind"]=e.at("kind");fit["new_member_fits"]=0;fit["wall_s"]=std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count();
    return {std::move(scores),std::move(fit)};
}
void reuse_selftest(const fs::path& root){
    require(root.is_absolute()&&root.filename()=="reuse-fixture","Use a dedicated synthetic fixture directory");
    fs::create_directories(root);
    std::vector<MatrixDay> matrix(3);std::vector<Day> days;
    for(int t=0;t<3;++t){
        matrix[t].day.date="2024-01-0"+std::to_string(t+1);
        for(int i=0;i<64;++i){
            Stock row{};row.code=1+i;matrix[t].day.stocks.push_back(row);
            for(int k=0;k<4;++k)matrix[t].values.push_back(std::sin((i+1.)*(k+2.)*.17+t*.13));
        }
        days.push_back(matrix[t].day);
    }
    Json params={{"max_bin",63},{"data_random_seed",20260918},{"device_type","cpu"},{"num_threads",1},
        {"bin_construct_sample_cnt",50000},{"min_data_in_bin",3},{"verbosity",-1},{"feature_pre_filter",0},{"zero_as_missing",0},
        {"use_missing",1},{"enable_bundle",1},{"is_enable_sparse",1},{"learning_rate",.08},{"num_leaves",15},
        {"max_depth",6},{"min_data_in_leaf",2},{"feature_fraction",.9},{"bagging_fraction",.9},{"bagging_freq",1},
        {"lambda_l1",0.},{"lambda_l2",1.},{"objective","regression"},{"seed",20260918},{"bagging_seed",20260918},
        {"feature_fraction_seed",20260918},{"boosting","gbdt"},{"deterministic",1},{"force_col_wise",1},{"force_row_wise",0},
        {"use_quantized_grad",0},{"boost_from_average",1}};
    Json member={{"id","fixture"},{"tree_id","fixture"},{"seed",20260918},{"iteration",5},{"effective_parameters",params}};
    std::vector<const Json*> members{&member};auto chosen=range(4);
    Arm arm{"E0_372",2,0,false,true,chosen};Window fold{"fixture",2,3};
    const TargetOverride target=[&](std::size_t t,std::size_t i){return matrix[t].values[i*4]+.5*matrix[t].values[i*4+1];};
    const PredictionPool pool=[](std::size_t,std::size_t){return true;};
    lgb_check(LGBM_SetMaxThreads(1));
    auto [scores,fit]=fit_arm(matrix,0,2,3,chosen,{},members,1,root,nullptr,nullptr,false,target,pool);
    const Json causal={{"rows",fit.at("fit_rows")}};
    const std::vector<std::string> features{"a","b","c","d"};
    const auto path=root/"accepted-predictions.parquet";
    write_scores(path,days,2,3,{{"score",scores}});
    const auto digest=pub::hash_file(path);
    Json entry={{"status","accepted"},{"stage","screen_1_2"},{"arm",arm.name},{"channel","11:00"},
        {"first",days[2].date},{"last",days[2].date},{"features",features},{"fit",fit},
        {"kind","predictions"},{"artifact",{{"path",path.filename().string()},{"sha256",digest.sha256},{"bytes",digest.bytes}}}};
    const auto receipt=root/"accepted.json";
    auto make=[&](const Json& e){
        write_json(receipt,{{"schema","v4-c2a-accepted-baseline-v1"},{"status","accepted"},{"science_identity","fixture"},
            {"entries",Json::array({e})}});
        RunOptions options;options.reuse_manifest=receipt;options.reuse_sha=pub::hash_file(receipt).sha256;
        return options;
    };
    auto verify=[&](const Json& e){
        const auto options=make(e);
        const BaselineReuse accepted(options,"fixture");
        const auto* source=accepted.find(arm,fold,days);require(source!=nullptr,"Receipt not found");
        auto [prediction,receipt]=reuse_baseline(accepted,*source,arm,fold,matrix,days,members,causal,pool,"screen_1_2",features);
        require(prediction==scores&&receipt.at("new_member_fits")==0,"B0 reuse changed score or refit");
    };
    verify(entry);
    auto model=entry;model["kind"]="models";model["fit"]["members"][0]["model"]["path"]="fixture.lgb";
    verify(model);
    auto rejected=[&](const Json& bad){
        bool threw=false;try{verify(bad);}catch(const std::exception&){threw=true;}
        require(threw,"Invalid B0 receipt was accepted");
    };
    auto bad=entry;bad["artifact"]["sha256"]="invalid";rejected(bad);
    bad=entry;bad["features"][0]="wrong";rejected(bad);
    bad=model;bad["fit"]["members"][0]["seed"]=20260919;rejected(bad);
    auto options=make(entry);options.reuse_sha="invalid";
    bool threw=false;try{BaselineReuse invalid(options,"fixture");}catch(const std::exception&){threw=true;}
    require(threw,"Invalid manifest SHA accepted");
    std::cout<<"B0 prediction and model reuse fixture passed; zero refits; digest/feature/member guards passed\n";
}

// Synthetic fixture, no corporate inputs. Both schedules call the same
// frozen fit_arm, with exactly the same matrices, labels, parameters and seeds.
void scheduler_benchmark(int cores,int window,int ncol,int nrow,std::size_t member_count){
    constexpr int nt=20,nfold=10;
    std::vector<MatrixDay> matrix(nt);
    for(int t=0;t<nt;++t){
        auto& day=matrix[t];
        day.day.date="2024-01-"+std::string(t+1<10?"0":"")+std::to_string(t+1);
        for(int i=0;i<nrow;++i){
            Stock stock{};stock.code=i+1;day.day.stocks.push_back(stock);
            for(int k=0;k<ncol;++k)day.values.push_back(std::sin((i+1.)*(k+2.)*.017+t*.14)+std::cos(i*.041+t*(k+1.)*.13));
        }
    }
    std::vector<Json> freeze;
    for(int tree=0;tree<5;++tree)for(int seed=20260918;seed<=20260922;++seed){
        Json params={{"max_bin",tree<2?63:127},{"data_random_seed",seed},{"device_type","cpu"},{"num_threads",1},
            {"bin_construct_sample_cnt",50000},{"min_data_in_bin",3},{"verbosity",-1},{"feature_pre_filter",0},{"zero_as_missing",0},
            {"use_missing",1},{"enable_bundle",1},{"is_enable_sparse",1},{"learning_rate",.08},{"num_leaves",15+tree*4},
            {"max_depth",6},{"min_data_in_leaf",15},{"feature_fraction",.9},{"bagging_fraction",.9},{"bagging_freq",1},
            {"lambda_l1",0.},{"lambda_l2",1.},{"objective","regression"},{"seed",seed},{"bagging_seed",seed},
            {"feature_fraction_seed",seed},{"boosting","gbdt"},{"deterministic",1},{"force_col_wise",1},{"force_row_wise",0},
            {"use_quantized_grad",0},{"boost_from_average",1}};
        freeze.push_back({{"id",std::to_string(tree)+"_"+std::to_string(seed)},{"tree_id",std::to_string(tree)},
                          {"seed",seed},{"iteration",50+tree*7},{"effective_parameters",params}});
    }
    std::vector<const Json*> frozen;for(const auto& row:freeze)frozen.push_back(&row);
    require(selected_members(frozen,1).size()==1&&selected_members(frozen,2).size()==2&&
        selected_members(frozen,2)[1]->at("seed")==20260918&&selected_members(frozen,25)==frozen,"Member mode contract");
    const auto members=selected_members(frozen,member_count);
    std::set<std::string> groups;
    for(auto member:members)groups.insert(t2::parameters(member->at("effective_parameters"),true));
    const auto target=[&](std::size_t t,std::size_t i){
        const auto* x=matrix[t].values.data()+i*ncol;
        return .7*x[0]-.4*x[3]+.5*x[5]*x[6]+.1*std::sin(i*.27+t);
    };
    const auto pool=[](std::size_t,std::size_t){return true;};
    const auto chosen=range(ncol);
    struct Result {std::vector<Scores> prediction;std::vector<std::vector<std::vector<double>>> raw;double wall=0.,cpu=0.;};
    auto cpu=[](){rusage r{};require(getrusage(RUSAGE_SELF,&r)==0,"getrusage failed");return
        r.ru_utime.tv_sec+r.ru_utime.tv_usec/1e6+r.ru_stime.tv_sec+r.ru_stime.tv_usec/1e6;};
    lgb_check(LGBM_SetMaxThreads(1));
    auto run=[&](bool legacy,int cores)->Result{
        Result res;res.prediction.resize(nfold);res.raw.resize(nfold);
        const auto start=std::chrono::steady_clock::now();const auto cpu0=cpu();
        auto one=[&](std::size_t j,int w,c1::FoldGroupScheduler* scheduler){
            const auto first=static_cast<std::size_t>(8+j);
            auto [p,f]=fit_arm(matrix,0,first,first+1,chosen,{},members,w,{},nullptr,nullptr,false,target,pool,scheduler,&res.raw[j]);
            require(f.at("members").size()==member_count&&f.at("bin_groups")==groups.size(),"Benchmark fixture lost frozen groups");
            res.prediction[j]=std::move(p);
        };
        if(legacy)for(int j=0;j<nfold;j+=2)t2::parallel_work(2,2,[&](std::size_t k){one(j+k,cores/2,nullptr);});
        else{
            c1::FoldGroupScheduler shared(cores);
            t2::parallel_work(nfold,window,[&](std::size_t j){one(j,cores,&shared);});
        }
        res.cpu=cpu()-cpu0;res.wall=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
        return res;
    };
    const auto old=run(true,cores),optimized=run(false,cores);
    double diff=0.;std::size_t compared=0;
    auto check_equal=[&](const std::vector<double>& a,const std::vector<double>& b){
        require(a.size()==b.size(),"Benchmark prediction shape differs");
        for(std::size_t i=0;i<a.size();++i){diff=std::max(diff,std::abs(a[i]-b[i]));
            require(std::bit_cast<std::uint64_t>(a[i])==std::bit_cast<std::uint64_t>(b[i]),"Non-bit-identical prediction");++compared;}
    };
    for(int j=0;j<nfold;++j){
        for(std::size_t m=0;m<members.size();++m)check_equal(old.raw[j][m],optimized.raw[j][m]);
        check_equal(old.prediction[j].at(0),optimized.prediction[j].at(0));
    }
    rusage rss{};getrusage(RUSAGE_SELF,&rss);
    std::cout<<Json({{"fixture","synthetic_no_trial"},{"workers",cores},{"fold_window",window},{"folds",nfold},{"members_per_fold",member_count},{"capacity_stage",member_count==25?"final_25":"screen_1_2"},{"rows_per_day",nrow},
        {"columns",ncol},{"bin_groups",groups.size()},{"max_abs_diff",diff},{"bitwise_equal",true},{"compared_values",compared},
        {"legacy_wall_s",old.wall},{"legacy_cpu_s",old.cpu},{"legacy_effective_cores",old.cpu/old.wall},
        {"optimized_wall_s",optimized.wall},{"optimized_cpu_s",optimized.cpu},{"optimized_effective_cores",optimized.cpu/optimized.wall},
        {"speedup",old.wall/optimized.wall},{"peak_rss_kib",rss.ru_maxrss},{"trial_count",0}}).dump()<<'\n';
}
void fit_mode(bool e4,bool smoke_only,const RunOptions& options){
    const auto root=fs::path(work);
    InputData input(work,false,"in/native-contract.json");input.read_halted=true;
    require(input.spec.at("original_columns")==input.base_cols,"Original 344 column order differs");
    auto ds=approved_days(input);const auto l1=l1_manifest(input.source);install_boundary(input,ds,l1);
    auto combined=local_json(root/"combined-features.json");
    const auto cols=added_specs(combined);
    auto matrix=load_matrix(input,cols,start,dev_end,workers);
    require(matrix.size()==425&&input.base_cols.size()==344,"Wrong DEV matrix");
    Quotes q(matrix.size());t2::parallel_work(matrix.size(),workers,[&](std::size_t t){load_quotes(input,matrix[t],q[t],false);});
    const auto refs=load_refs(ds);const auto o=all_outcomes(matrix,q,refs);
    auto audit=input.source.parquet_audit();
    require(audit.at("opened").size()==1748,"Unexpected physical daily input count");
    const auto freeze=input.source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
    causal_smoke();t2::smoke_parameters(freeze,384,5.);
    std::vector<Day> days;for(auto& m:matrix)days.push_back(m.day);
    auto folds=months(days,first_oof,days.size());require(folds.size()==15,"Incorrect fold count");
    std::map<std::string,Json> support;
    for(int k=0;k<4;++k){
        std::map<std::string,std::int64_t> c;
        for(std::size_t t=0;t<o.size();++t)for(std::size_t i=0;i<o[t].size();++i){
            const auto& v=o[t][i][k];
            c["event_eligible"]+=q[t][i].event_eligible;c["complete_l4"]+=q[t][i].event_eligible&&complete_l4(days[t].stocks[i]);
            if(!v.entered)continue;
            ++c["entered"];c["unpriced"]+=!std::isfinite(v.gross);c["delayed"]+=v.delayed;c["unresolved"]+=v.mature<0;c["matured"]+=v.mature>=0;
        }
        support[target_names[k]]=c;
    }
    write_json(root/"pre-fit-audit.json",{{"days",ds.size()},{"last",ds.back()},{"width",384},{"native_width",372},{"physical_objects",audit.at("opened").size()},
        {"support",support},{"causal_smoke",true},{"folds",folds.size()},{"max_date",dev_end},{"full_378_assembled",false},{"features",combined.at("columns")}});
    std::cout<<Json({{"stage","matrix_ready"},{"input_objects",audit.at("opened").size()},{"support",support}}).dump()<<std::endl;
    if(!fs::exists(root/"added-correlations.json")){
        write_json(root/"added-correlations.json",correlations(matrix,combined.at("columns").get<std::vector<std::string>>()));
    }
    if(smoke_only)return;
    const std::string identity=local_json(root/"run-identity.json").at("identity");
    require(!e4||options.members==25,"Screening may not release the formal joint-arm gate");
    const std::string stage=options.members==25?"final_25":"screen_1_2";
    const BaselineReuse reuse(options,identity);
    // Conservative admission: matrix and potential bin-group working copies.
    // The production guard also enforces the hard 100 GB scope limit.
    std::uint64_t matrix_bytes=0;
    for(const auto& day:matrix)matrix_bytes+=day.values.size()*sizeof(double);
    // Reserve 8 GB for references, quotes, Arrow, receipts, allocator, etc.
    // At most 2 dense projections per admitted fold and one dense-equivalent
    // transient working allowance per simultaneously active bin group.
    auto estimate=[&](int window){
        return matrix_bytes*(1+window*2+std::min<std::size_t>(workers,window*options.members))+8000000000ULL;
    };
    int fold_window=options.fold_window?options.fold_window:(options.members==25?3:16);
    if(!options.fold_window)while(fold_window>1&&estimate(fold_window)>=100000000000ULL)--fold_window;
    require(estimate(fold_window)<100000000000ULL,"Fold/group conservative memory admission exceeds 100 GB");
    std::cout<<Json({{"stage","resource_admission"},{"fold_window",fold_window},{"workers",workers},
                     {"estimated_upper_bytes",estimate(fold_window)},{"member_count",options.members}}).dump()<<std::endl;
    lgb_check(LGBM_SetMaxThreads(1));
    // The wide 25-member local throughput gate has not passed. Preserve the
    // legacy formal default pending formal-environment acceptance; screens
    // use the shared scheduler. An explicit opt-in enables paired diagnostics.
    const bool legacy=options.scheduler_mode=="legacy"||(options.scheduler_mode=="auto"&&options.members==25);
    c1::FoldGroupScheduler shared(workers);
    for(const auto& a:arms(e4,cols)){
        auto name=a.name+"-"+target_names[a.target];
        std::replace(name.begin(),name.end(),':','_');
        const auto outdir=root/"folds"/name;fs::create_directories(outdir);
        const auto members=selected_members(t2::members_for(freeze,a.channel),options.members);
        std::vector<std::string> feature_names;
        for(auto col:a.cols)feature_names.push_back(col<344?input.base_cols.at(col):cols.at(col-344).id);
        const auto pool=[&](std::size_t t,std::size_t i){
            const auto& s=days[t].stocks[i];
            return q[t][i].event_eligible&&(a.intraday?s.style.industry>=0&&std::isfinite(s.style.x[0]):complete_l4(s));
        };
        auto run_fold=[&](std::size_t j,int fold_workers,c1::FoldGroupScheduler* scheduler){
                const auto& f=folds[j];
                const auto path=outdir/(f.name+".json");
                if(fs::exists(path)){
                    auto r=local_json(path);
                    require(r.at("identity")==identity&&r.at("arm")==a.name&&r.at("channel")==target_names[a.target]&&r.at("first")==days[f.first].date&&r.at("last")==days[f.last-1].date&&r.at("schema")==repaired_schema&&r.at("stage")==stage&&r.at("fit").at("members").size()==options.members,"Bad checkpoint identity");
                    return;
                }
                Json causal;
                auto targets=[&]{return training_targets(a,matrix,o,refs,f.first,causal);};
                const auto y=scheduler?scheduler->submit(targets).get():targets();
                TargetOverride target=[&](std::size_t t,std::size_t i){return y.at(t).at(i);};
                auto result=[&]{
                    if(const auto* receipt=reuse.find(a,f,days)){
                        auto replay=[&]{return reuse_baseline(reuse,*receipt,a,f,matrix,days,members,causal,pool,stage,feature_names);};
                        return scheduler?scheduler->submit(replay).get():replay();
                    }
                    return fit_arm(matrix,a.channel,f.first,f.last,a.cols,cols,members,fold_workers,{},nullptr,nullptr,false,target,pool,scheduler);
                }();
                auto& [scores,fit]=result;
                if(!fit.contains("new_member_fits"))fit["new_member_fits"]=options.members;
                fit["features_order"]=feature_names;
                require(fit.at("fit_rows")==causal.at("rows")&&scores.size()==f.last-f.first,"Fold fit support differs");
                auto publish=[&]{
                Json daily=Json::array();
                for(std::size_t t=f.first;t<f.last;++t){
                    auto r=daily_metrics(a,days[t],q[t],o[t],scores[t-f.first]);
                    for(auto& row:r)daily.push_back(std::move(row));
                }
                const auto rec=Json{{"schema",repaired_schema},{"stage",stage},{"scheduler",legacy?"legacy":"shared"},{"member_count",options.members},{"identity",identity},{"arm",a.name},{"channel",target_names[a.target]},
                    {"first",days[f.first].date},{"last",days[f.last-1].date},{"fit",fit},{"causal",causal},{"daily",daily}};
                write_json(path,rec);
                std::osyncstream(std::cout)<<Json({{"stage","fold_done"},{"arm",a.name},{"channel",target_names[a.target]},{"month",f.name},
                    {"fit_s",fit.at("wall_s")},{"fit_rows",fit.at("fit_rows")},{"members",options.members},{"stage",stage},{"width",a.cols.size()}}).dump()<<'\n';
                };
                if(scheduler)scheduler->submit(publish).get();else publish();
        };
        if(legacy){
            for(std::size_t f0=0;f0<folds.size();){
                const auto n=std::min<std::size_t>(2,folds.size()-f0);
                t2::parallel_work(n,static_cast<int>(n),[&](std::size_t j){run_fold(f0+j,workers/static_cast<int>(n),nullptr);});
                f0+=n;
            }
        }else{
            // As soon as any fold is received, admit its successor. Idle
            // workers consume groups from any admitted fold, not fixed 8-core partitions.
            t2::parallel_work(folds.size(),fold_window,[&](std::size_t j){run_fold(j,workers,&shared);});
        }
    }
}
} // namespace
int main(int argc,char**argv){
    try{
        require(argc>=2,"Usage: v4c2a retention|preflight|fit|fit-e4|selftest [--members 1|2|25] [--fold-window N] [--work-root PATH]");
        RunOptions options;
        for(int i=2;i<argc;++i){
            std::string flag=argv[i];
            if(flag=="--legacy-scheduler"||flag=="--shared-scheduler"){
                require(options.scheduler_mode=="auto","Choose exactly one scheduler");
                options.scheduler_mode=flag=="--legacy-scheduler"?"legacy":"shared";continue;
            }
            require(i+1<argc,"Missing option value");
            const std::string value=argv[++i];
            if(flag=="--members")options.members=std::stoul(value);
            else if(flag=="--fold-window")options.fold_window=std::stoi(value);
            else if(flag=="--benchmark-cores")options.benchmark_cores=std::stoi(value);
            else if(flag=="--benchmark-width")options.benchmark_width=std::stoi(value);
            else if(flag=="--benchmark-rows")options.benchmark_rows=std::stoi(value);
            else if(flag=="--work-root")work=value;
            else if(flag=="--reuse-manifest")options.reuse_manifest=value;
            else if(flag=="--reuse-sha")options.reuse_sha=value;
            else throw std::runtime_error("Unknown option: "+flag);
        }
        require(options.members==1||options.members==2||options.members==25,"Expected 1/2 screen or 25 final members");
        require(options.fold_window>=0&&options.fold_window<=16,"Fold admission must be auto (0) or 1..16");
        require(options.benchmark_cores==4||options.benchmark_cores==8||options.benchmark_cores==16,"Benchmark cores must be 4, 8 or 16");
        require((options.benchmark_width==24||options.benchmark_width==344)&&options.benchmark_rows>=200&&options.benchmark_rows<=800,"Benchmark fixture size outside bounded envelope");

        if(std::string(argv[1])=="reuse-selftest"){reuse_selftest(work);return 0;}
        if(std::string(argv[1])=="benchmark"){scheduler_benchmark(options.benchmark_cores,options.fold_window?options.fold_window:3,options.benchmark_width,options.benchmark_rows,options.members);return 0;}
        if(std::string(argv[1])=="selftest"){fix_selftest();std::cout<<"F3 causal and mapping selftest passed\n";return 0;}
        check(arrow::SetCpuThreadPoolCapacity(1));
        require(!work.empty()&&work.is_absolute()&&fs::canonical(work)==work&&work!=fs::path("/tmp/v4-c2a"),"Use a new explicit absolute work root; r2 root is reserved");
        std::string mode=argv[1];
        if(mode=="retention")retention_mode();
        else if(mode=="preflight")fit_mode(false,true,options);
        else if(mode=="fit")fit_mode(false,false,options);
        else if(mode=="fit-e4")fit_mode(true,false,options);
        else throw std::runtime_error("Unknown mode");
        return 0;
    }catch(const std::exception& e){std::cerr<<"fatal: "<<e.what()<<std::endl;return 2;}
}
