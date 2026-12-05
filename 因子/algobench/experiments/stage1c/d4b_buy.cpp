#include "dev_physical.hpp"

// D4b: a single new target, strict buy entry and first subsequent strict bid.
// The B0 arm is a deterministic rebuild of D1's signed baseline, not a new trial.
namespace {
using namespace stage1c;
using namespace stage1c::n2;
using namespace stage1c::dev_physical;
constexpr std::array<int,3> widths{1,2,5};
constexpr std::array<const char*,2> b0_sha{
    "e3da241dbb19bbf4eea66fd11ed7f283d6cfe2bfa78247ca86865ac68fd9714e",
    "194613e48d06ec03afdd09426e436d426e465a57c10159d2cc0f01997c8199ed"};

void buy_outcomes(const std::vector<MatrixDay>& matrix,Quotes& q,const Refs& refs) {
    struct Exit {std::size_t date;double bid;};
    std::unordered_map<int,Exit> next;
    for(std::size_t t=matrix.size();t-->0;) {
        for(std::size_t i=0;i<q[t].size();++i) {
            auto& row=q[t][i];const auto& stock=matrix[t].day.stocks[i];
            if(!row.event_eligible||!row.q[0].ask_real)continue;
            const double entry=row.q[0].ask;
            for(int h=0;h<2;++h) {
                const auto& x=row.q[h+1];auto& o=row.outcomes[h];
                if(x.bid_real) {
                    o.cause=1;o.strict=o.limit=o.t1=x.bid/entry-1.;o.maturity=static_cast<int>(t);continue;
                }
                o.cause=x.no_bid>x.both?2:x.both>0?3:4;
                const double mark=refs.at(stock.code,t).limit;
                if(mark>0)o.limit=mark/entry-1.;
                if(const auto it=next.find(stock.code);it!=next.end()) {
                    const auto exit=it->second;
                    const double px=refs.adjusted(stock.code,t,exit.date,exit.bid);
                    // A real first sellable session lacking an adjustment factor
                    // is an input defect, not permission to pretend a later fill.
                    require(px>0,"Missing cross-day adjustment on strict buy exit");
                    o.t1=px/entry-1.;o.maturity=static_cast<int>(exit.date);
                } else std::tie(o.t1,o.mark)=refs.final_mark(stock.code,t,matrix.size(),entry);
            }
        }
        // Insert only after processing today's buys: never substitute same-day entry bid.
        for(std::size_t i=0;i<q[t].size();++i) {
            const auto& stock=matrix[t].day.stocks[i];const auto& e=q[t][i].q[0];
            if(stock.halt_known&&!stock.halted&&e.bid_real)next.insert_or_assign(stock.code,Exit{t,e.bid});
        }
    }
}

struct CensorCounts {std::size_t crossed{},prior_mark{},unpriced{},entry_failed{},entered{};};
template<class Reference>
double fold_target(const StockQuotes& row,int code,int h,std::size_t t,std::size_t cutoff,
                   const Reference& refs,CensorCounts& c) {
    require(t<cutoff,"Noncausal training day");
    if(!row.event_eligible)return missing;
    const auto& o=row.outcomes[h];
    if(!row.q[0].ask_real){++c.entry_failed;require(o.cause==0,"Non-bought row has outcome");return missing;}
    ++c.entered;
    if(o.maturity>=0&&static_cast<std::size_t>(o.maturity)<cutoff) {
        require(std::isfinite(o.t1),"Unpriced matured buy target");return o.t1;
    }
    ++c.crossed;
    const auto [mark,asof]=refs.final_mark(code,t,cutoff,row.q[0].ask);
    require(asof<static_cast<int>(cutoff),"Cross-fold lookahead in buy mark");
    if(asof<0||!std::isfinite(mark))++c.unpriced;
    else if(asof!=static_cast<int>(cutoff-1))++c.prior_mark;
    // A bought loss is not silently removed from the fitted sample.
    require(asof>=0&&std::isfinite(mark),"No causal L1 limit_down mark for bought row");
    return mark;
}

void target_smoke() {
    struct FakeRefs {
        std::pair<double,int> final_mark(int,std::size_t,std::size_t cut,double)const {
            require(cut==4,"Synthetic boundary mismatch");return {-.20,3};
        }
    } refs;
    StockQuotes row;row.event_eligible=true;row.q[0].ask=10.;CensorCounts c;
    require(std::isnan(fold_target(row,1,0,1,4,refs,c))&&c.entry_failed==1,"No-entry target test failed");
    row.q[0].ask_real=true;row.outcomes[0]={.01,.01,.01,1,1,-1};
    require(fold_target(row,1,0,1,4,refs,c)==.01,"Same-day target test failed");
    row.outcomes[0]={missing,-.1,-.3,2,3,-1};
    require(fold_target(row,1,0,1,4,refs,c)==-.3,"Matured T+k test failed");
    row.outcomes[0].maturity=4;
    require(fold_target(row,1,0,1,4,refs,c)==-.20&&c.crossed==1,"Fold-equality censor test failed");
    row.outcomes[0].maturity=-1;
    require(fold_target(row,1,0,1,4,refs,c)==-.20&&c.crossed==2,"Unresolved censor test failed");
}

Json daily_picks(const Day& day,const std::vector<StockQuotes>& q,const std::vector<double>& raw,int h,bool event,std::size_t t) {
    const auto score=neutral(day,raw,q,h,event);
    std::vector<std::size_t> order;
    for(std::size_t i=0;i<score.size();++i)if(std::isfinite(score[i]))order.push_back(i);
    std::sort(order.begin(),order.end(),[&](auto a,auto b){return score[a]==score[b]?day.stocks[a].code<day.stocks[b].code:score[a]>score[b];});
    Json out=Json::array();
    for(const int pct:widths) {
        const auto n=(order.size()*pct+99)/100;require(n>0,"Empty ranked day");
        int entered=0,paired=0,carry=0,no_bid=0,both=0,invalid=0,marked=0,prior_mark=0,unpriced_day=0,unpriced_tk=0;
        double m=0,dd=0,overnight=0,total=0;
        std::map<std::string,int> delays;
        for(std::size_t j=0;j<n;++j) {
            const auto& r=q[order[j]];const auto& o=r.outcomes[h];
            if(!r.q[0].ask_real)continue;
            ++entered;require(o.cause>0,"Selected bought row has no outcome");
            if(o.cause==1){++paired;const double net=o.strict*10000.-fee_bp;m+=net;total+=net;continue;}
            ++carry;no_bid+=r.q[h+1].no_bid>0;both+=o.cause==3;invalid+=o.cause==4;
            if(o.maturity<0){++marked;prior_mark+=o.mark>=0&&o.mark!=424;++delays["terminal_mark"];}
            else ++delays[std::to_string(o.maturity-static_cast<int>(t))];
            if(!std::isfinite(o.limit))++unpriced_day;else dd-=o.limit*10000.-fee_bp;
            if(!std::isfinite(o.t1))++unpriced_tk;else total+=o.t1*10000.-fee_bp;
            if(std::isfinite(o.limit)&&std::isfinite(o.t1))overnight-=(o.t1-o.limit)*10000.;
        }
        if(!unpriced_day&&!unpriced_tk)require(std::abs(m-dd-overnight-total)<1e-7,"Buy attribution identity failed");
        out.push_back({{"top_pct",pct},{"ranked",order.size()},{"selected",n},{"entered",entered},{"paired",paired},{"carry",carry},
            {"no_bid",no_bid},{"both_missing",both},{"invalid_exit",invalid},{"terminal_marked",marked},{"terminal_mark_prior_day",prior_mark},
            {"unpriced_day",unpriced_day},{"unpriced_tk",unpriced_tk},{"carry_sessions",delays},
            {"entry_rate",double(entered)/n},{"paired_rate",entered?double(paired)/entered:missing},{"no_bid_rate",entered?double(no_bid)/entered:missing},
            {"carry_rate",entered?double(carry)/entered:missing},{"M_bp",paired?m/paired:missing},{"M_contribution_bp",m/n},
            {"D_day_bp",unpriced_day?missing:dd/n},{"D_overnight_bp",unpriced_day||unpriced_tk?missing:overnight/n},
            {"D_bp",unpriced_day||unpriced_tk?missing:(dd+overnight)/n},{"tk_net_bp",unpriced_tk?missing:total/n}});
    }
    return out;
}

Json evaluate_buys(const std::vector<Day>& days,const Quotes& q,const Scores& scores,int h,std::size_t first) {
    Json out=Json::array();
    for(std::size_t j=0;j<scores.size();++j) {
        const auto t=first+j;out.push_back({{"date",days[t].date},
            {"legacy",daily_picks(days[t],q[t],scores[j],h,false,t)},
            {"event",daily_picks(days[t],q[t],scores[j],h,true,t)}});
    }
    return out;
}
double val(const Json& a,const char* k){return a.at(k).is_null()?missing:a.at(k).get<double>();}

Json paired_summary(const Json& b0,const Json& d4,std::size_t skip) {
    require(b0.size()==308&&d4.size()==308,"OOF coverage differs");Json result;
    for(const auto pool:{"legacy","event"})for(std::size_t k=0;k<widths.size();++k) {
        Json row={{"top_pct",widths[k]},{"calendar_days",308-skip},{"first_date",b0[skip]["date"]},{"last_date",b0.back()["date"]}};
        for(const auto label:{"b0","d4b"}) {
            const auto& source=std::string_view(label)=="b0"?b0:d4;
            std::map<std::string,std::int64_t> counts,delays;
            for(std::size_t t=skip;t<source.size();++t) {
                const auto& p=source[t][pool][k];
                for(const auto& [name,v]:p.items())if(name!="top_pct"&&(v.is_number_integer()||v.is_number_unsigned()))counts[name]+=v.get<std::int64_t>();
                for(const auto& [name,v]:p["carry_sessions"].items())delays[name]+=v.get<int>();
            }
            row[label]={{"counts",counts},{"carry_sessions",delays}};
        }
        for(const auto metric:{"entry_rate","paired_rate","no_bid_rate","carry_rate","M_bp","M_contribution_bp","D_day_bp","D_overnight_bp","D_bp","tk_net_bp"}) {
            std::vector<double> a,b,d;
            for(std::size_t t=skip;t<b0.size();++t) {
                require(b0[t]["date"]==d4[t]["date"],"Paired calendar mismatch");
                const auto& x=b0[t][pool][k];const auto& y=d4[t][pool][k];
                require(x["ranked"]==y["ranked"]&&x["selected"]==y["selected"],"Paired ranking support mismatch");
                const auto u=val(x,metric),v=val(y,metric);a.push_back(u);b.push_back(v);d.push_back(v-u);
            }
            row[metric]={{"b0",estimate(hac(a))},{"d4b",estimate(hac(b))},{"delta",estimate(hac(d))}};
        }
        result[pool].push_back(row);
    }
    return result;
}

void run(const fs::path& work,int workers,const std::string& identity) {
    InputData input(work,false,"in/dev-contract.json");input.read_halted=true;
    const auto ds=approved_days(input);const auto l1=l1_manifest(input.source);install_boundary(input,ds,l1);
    const auto freeze=input.source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
    target_smoke();t2::smoke_parameters(freeze,344,1.);
    Refs refs(input.source,l1,ds,true);
    auto matrix=load_matrix(input,{},start,dev_end,workers);
    require(matrix.size()==425&&input.base_cols.size()==344,"Wrong signed feature scope");
    Quotes q(matrix.size());t2::parallel_work(matrix.size(),workers,[&](std::size_t t){load_quotes(input,matrix[t],q[t],false);});
    buy_outcomes(matrix,q,refs);
    std::size_t halt_unknown=0,legacy_pool=0,event_pool=0;
    Json support;
    for(int h=0;h<2;++h) {
        std::map<std::string,std::size_t> counts;
        for(std::size_t t=0;t<matrix.size();++t)for(std::size_t i=0;i<matrix[t].day.stocks.size();++i) {
            const auto& s=matrix[t].day.stocks[i];const auto& row=q[t][i];const auto& o=row.outcomes[h];
            if(!h){halt_unknown+=!s.halt_known;legacy_pool+=s.labels[h].eligible;event_pool+=row.event_eligible;}
            if(!row.event_eligible)continue;
            ++counts["eligible"];if(!row.q[0].ask_real){++counts["entry_failed"];continue;}
            ++counts["entered"];if(o.cause==1){++counts["paired"];continue;}
            ++counts["carry"];counts["no_bid"]+=row.q[h+1].no_bid>0;counts["unpriced_day"]+=!std::isfinite(o.limit);
            counts["unpriced_tk"]+=!std::isfinite(o.t1);counts["terminal_marked"]+=o.maturity<0;
            counts["terminal_mark_prior_day"]+=o.maturity<0&&o.mark!=424;
        }
        support[horizons[h]]=counts;
        require(counts["unpriced_tk"]==0,"Unpriced bought outcome in input audit");
    }
    const auto audit=input.source.parquet_audit();
    require(audit.at("opened").size()==1748,"Physical Dev input object count differs from D1");
    std::vector<Day> days;for(auto& m:matrix)days.push_back(m.day);
    const auto folds=months(days,117,days.size());require(folds.size()==15,"Wrong expansion fold count");
    std::vector<std::size_t> chosen(344);std::iota(chosen.begin(),chosen.end(),0);
    Json causal_audit;
    for(int h=0;h<2;++h)for(const auto& f:folds) {
        CensorCounts c;
        for(std::size_t t=0;t<f.first;++t)for(std::size_t i=0;i<q[t].size();++i)
            fold_target(q[t][i],days[t].stocks[i].code,h,t,f.first,refs,c);
        causal_audit[horizons[h]][f.name]={{"cross_fold_censored_or_unmatured",c.crossed},{"cross_fold_mark_prior_to_last_session",c.prior_mark},
            {"cross_fold_unpriced",c.unpriced},{"entered",c.entered},{"entry_failed",c.entry_failed}};
    }
    Json result={{"schema","d4b-344-dev-physical-v1"},{"identity",identity},{"trial_count",1},{"new_target","d_aware_tk"},
        {"base_width",344},{"dev_oof_days",308},{"initialization_days",117},{"non_dev_files_opened",0},{"mixed_containers_opened",0},
        {"data_blind_months_opened",0},{"dev_only_verified",true},{"seen_stress_blind_touched",false},{"doris_queries",0},
        {"physical_objects_opened",audit.at("opened").size()},{"physical_objects_approved",audit.at("approved_paths")},
        {"halt_unknown_fail_closed",halt_unknown},{"legacy_pool_stock_days_425",legacy_pool},{"event_pool_stock_days_425",event_pool},
        {"input_support",support},{"causal_training_audit",causal_audit},{"fee_bp",fee_bp}};
    write_json(work/"out"/"pre-fit-data-audit.json",result);
    std::cout<<Json({{"stage","pre_fit_ready"},{"objects",audit.at("opened").size()},{"support",support}}).dump()<<std::endl;
    const auto root=work/"out"/"predictions";fs::create_directories(root);
    // Train the new target first for each horizon; reconstruct B0 in the same
    // physical universe and require its serialized signed artifact digest.
    for(int h=0;h<2;++h) {
        const auto members=t2::members_for(freeze,h);require(members.size()==25,"Wrong ensemble size");
        const auto pool=[&](std::size_t t,std::size_t i){return q[t][i].event_eligible;};
        for(const std::string arm:{"d4b-d-aware","b0"}) {
            const auto prefix=std::string(horizons[h])+"-"+arm;
            const auto checkpoints=work/"out"/prefix;fs::create_directories(checkpoints);
            Json receipts=Json::array();Scores all;
            for(std::size_t f0=0;f0<folds.size();) {
                const auto n=std::min<std::size_t>(workers>=15?2:1,folds.size()-f0);
                t2::parallel_work(n,static_cast<int>(n),[&](std::size_t j){
                    const auto& f=folds[f0+j];const auto p=checkpoints/(f.name+".json"),s=checkpoints/(f.name+".parquet");
                    if(fs::exists(p))return;
                    CensorCounts c;TargetOverride target;
                    if(arm!="b0")target=[&](std::size_t t,std::size_t i){return fold_target(q[t][i],days[t].stocks[i].code,h,t,f.first,refs,c);};
                    auto [scores,fit]=fit_arm(matrix,h,f.first,f.last,chosen,{},members,workers/static_cast<int>(n),{},nullptr,nullptr,false,target,pool);
                    if(arm!="b0") {
                        require(fit.at("fit_rows")==c.entered,"Bought training row dropped");
                        fit["cross_fold_censored_or_unmatured"]=c.crossed;fit["cross_fold_unpriced"]=c.unpriced;
                        fit["cross_fold_mark_prior_to_last_session"]=c.prior_mark;fit["entry_failed"]=c.entry_failed;
                    }
                    write_scores(s,days,f.first,f.last,{{"score",scores}});
                    write_json(p,{{"identity",identity},{"first",days[f.first].date},{"last",days[f.last-1].date},{"fit",fit},{"scores",t2::file_identity(s)}});
                });
                for(std::size_t j=0;j<n;++j) {
                    const auto& f=folds[f0+j];const auto path=checkpoints/(f.name+".parquet");auto r=local_json(checkpoints/(f.name+".json"));
                    require(r.at("identity")==identity&&r.at("first")==days[f.first].date&&r.at("last")==days[f.last-1].date&&r.at("scores")==t2::file_identity(path),"Checkpoint identity mismatch");
                    auto reader=Reader::parquet(path,r.at("scores"));auto table=project(*reader,{"date","code","score"});
                    ScoreLookup lookup(days,f.first,f.last,false);lookup.add(*table,"score","score");auto v=lookup.scores("score");
                    all.insert(all.end(),std::make_move_iterator(v.begin()),std::make_move_iterator(v.end()));receipts.push_back(r);
                    std::cout<<Json({{"stage","fold_done"},{"arm",arm},{"horizon",horizons[h]},{"month",f.name},{"fit_s",r.at("fit").at("wall_s")},{"fit_rows",r.at("fit").at("fit_rows")}}).dump()<<std::endl;
                }
                f0+=n;
            }
            require(all.size()==308&&receipts.size()==15,"Incomplete raw scores");
            const auto pred=root/(prefix+".parquet");save_predictions(pred,days,q,all,h,117);
            const auto id=t2::file_identity(pred);
            result["runs"][horizons[h]][arm]={{"daily",evaluate_buys(days,q,all,h,117)},{"folds",receipts},{"prediction",id}};
            if(arm=="b0")result["runs"][horizons[h]][arm]["d1_sha_exact"]=id.at("sha256")==b0_sha[h];
            write_json(work/"out"/"d4b-metrics.json",result);
        }
        const auto& b=result["runs"][horizons[h]]["b0"]["daily"];
        const auto& d=result["runs"][horizons[h]]["d4b-d-aware"]["daily"];
        result["comparison"][horizons[h]]["dev308"]=paired_summary(b,d,0);
        result["comparison"][horizons[h]]["ex20d288"]=paired_summary(b,d,20);
        write_json(work/"out"/"d4b-metrics.json",result);
    }
    result["new_member_fits"]=750;result["baseline_rebuild_member_fits"]=750;
    result["b0_d1_exact"]=result["runs"]["morning"]["b0"]["d1_sha_exact"].get<bool>()&&result["runs"]["close"]["b0"]["d1_sha_exact"].get<bool>();
    write_json(work/"out"/"d4b-metrics.json",result);
    require(result.at("b0_d1_exact").get<bool>(),"Reconstructed B0 does not match D1 serialized SHA");
}
}

int main(int argc,char** argv) {
    try {
        require(argc==5,"mode work workers identity");const std::string mode=argv[1];const fs::path work=argv[2];const int workers=std::stoi(argv[3]);
        require(workers>=1&&workers<=16&&(mode=="run"||mode=="smoke"),"Invalid D4b mode or resources");
        lgb_check(LGBM_SetMaxThreads(1));
        if(mode=="smoke"){target_smoke();Reader r;auto freeze=r.control(t2::g2_freeze_path,t2::g2_freeze_sha);t2::smoke_parameters(freeze,344,1.);}
        else run(work,workers,argv[4]);
        return 0;
    } catch(const std::exception& e){std::cerr<<e.what()<<std::endl;return 1;}
}
