#include "dev_physical.hpp"

// D1-344: the only opened parquet objects are signed physical Dev partitions.
// Signed collection/parameter JSON control metadata is not a price/prediction input.
namespace {
using namespace stage1c;
using namespace stage1c::n2;
using namespace stage1c::dev_physical;
constexpr std::array<int,4> ends{10,20,50,50};
constexpr std::array<int,4> starts{0,10,20,0};
constexpr std::array<const char*,4> bands{"0-1%","1-2%","2-5%","0-5%"};
constexpr std::array<const char*,5> causes{"no_short","paired","no_ask","both_missing","uncovered_or_invalid"};


void outcomes(const std::vector<MatrixDay>& matrix,Quotes& q,const Refs& refs) {
    struct Cover {std::size_t date;double ask;};
    std::unordered_map<int,Cover> next;
    for(std::size_t t=matrix.size();t-->0;) {
        for(std::size_t i=0;i<q[t].size();++i) {
            auto& row=q[t][i];const auto& stock=matrix[t].day.stocks[i];
            if(!row.q[0].bid_real)continue;
            for(auto& o:row.outcomes) {
                const auto entry=row.q[0].bid;
                if(o.cause==1){o.limit=o.t1=o.strict;o.maturity=static_cast<int>(t);continue;}
                const double limit=refs.at(stock.code,t).limit;
                if(limit>0)o.limit=1.-limit/entry;
                if(const auto it=next.find(stock.code);it!=next.end()) {
                    const auto cover=it->second;
                    const double px=refs.adjusted(stock.code,t,cover.date,cover.ask);
                    if(px>0){o.t1=1.-px/entry;o.maturity=static_cast<int>(cover.date);}
                }
                if(o.maturity<0)std::tie(o.t1,o.mark)=refs.final_mark(stock.code,t,matrix.size(),entry);
            }
        }
        // Current session becomes available only for earlier sales; no same-day substitution.
        for(std::size_t i=0;i<q[t].size();++i) {
            const auto& stock=matrix[t].day.stocks[i];const auto& row=q[t][i];
            if(stock.halt_known&&!stock.halted&&row.q[0].ask_real)next.insert_or_assign(stock.code,Cover{t,row.q[0].ask});
        }
    }
}


Json picks(const Day& day,const std::vector<StockQuotes>& q,const std::vector<double>& raw,int h,bool bottom,bool event) {
    auto score=neutral(day,raw,q,h,event);
    std::vector<std::size_t> order;
    for(std::size_t i=0;i<score.size();++i)if(std::isfinite(score[i]))order.push_back(i);
    std::sort(order.begin(),order.end(),[&](auto a,auto b){
        return score[a]==score[b]?day.stocks[a].code<day.stocks[b].code:bottom?score[a]<score[b]:score[a]>score[b];});
    Json out=Json::array();
    for(std::size_t b=0;b<bands.size();++b) {
        const auto first=(starts[b]*order.size()+999)/1000,last=(ends[b]*order.size()+999)/1000;
        const auto selected=last-first;
        std::array<int,5> count{};std::array<int,2> unpriced{};
        int entry_no_bid=0,entry_uncertain=0,ask_seconds=0,both_seconds=0,uncovered_seconds=0,marked=0,late_mark=0;
        std::vector<double> strict;std::array<double,2> sum{};
        for(std::size_t j=first;j<last;++j) {
            const auto& r=q[order[j]];const auto& e=r.q[0];const auto& x=r.q[h+1];const auto& o=r.outcomes[h];
            ++count[o.cause];
            if(o.cause==0){if(e.no_bid>e.both)++entry_no_bid;else ++entry_uncertain;continue;}
            ask_seconds+=x.no_ask>0;both_seconds+=x.both>0;uncovered_seconds+=x.uncovered>0;
            if(o.cause==1)strict.push_back(o.strict*10000.-fee_bp);
            if(o.maturity<0){++marked;if(o.mark<0)++late_mark;}
            const std::array<double,2> values{o.limit,o.t1};
            for(int k=0;k<2;++k)if(std::isfinite(values[k]))sum[k]+=values[k]*10000.-fee_bp;else ++unpriced[k];
        }
        Json row={{"band",bands[b]},{"ranked",order.size()},{"selected",selected},{"entered",selected-count[0]},
            {"paired",count[1]},{"no_short",count[0]},{"entry_no_bid",entry_no_bid},{"entry_uncertain",entry_uncertain},
            {"no_ask",count[2]},{"both_missing",count[3]},{"uncovered_or_invalid",count[4]},
            {"exit_no_ask_any",ask_seconds},{"exit_both_missing_any",both_seconds},{"exit_uncovered_any",uncovered_seconds},
            {"unresolved_marked",marked-late_mark},{"unresolved_unvalued",late_mark},{"strict_paired_net_bp",mean(strict)}};
        for(int k=0;k<2;++k) {
            const std::string name=k?"t1_ask":"limit_up";
            row[name+"_unpriced"]=unpriced[k];row[name+"_net_bp"]=selected&&!unpriced[k]?sum[k]/selected:missing;
            row[name+"_known_contribution_bp"]=selected?sum[k]/selected:missing;
        }
        out.push_back(row);
    }
    return out;
}

void add_delay(Json& picks,const Day& day,const std::vector<StockQuotes>& q,const std::vector<double>& raw,int h,bool bottom,bool event,std::size_t t) {
    auto score=neutral(day,raw,q,h,event);std::vector<std::size_t> order;
    for(std::size_t i=0;i<score.size();++i)if(std::isfinite(score[i]))order.push_back(i);
    std::sort(order.begin(),order.end(),[&](auto a,auto b){return score[a]==score[b]?day.stocks[a].code<day.stocks[b].code:bottom?score[a]<score[b]:score[a]>score[b];});
    for(std::size_t k=0;k<bands.size();++k) {
        std::map<std::string,int> delay;
        for(auto j=(starts[k]*order.size()+999)/1000;j<(ends[k]*order.size()+999)/1000;++j) {
            const auto& o=q[order[j]].outcomes[h];if(o.cause<2)continue;
            ++delay[o.maturity<0?"unresolved":std::to_string(o.maturity-static_cast<int>(t))];
        }
        picks[k]["carry_sessions"]=delay;
    }
}

Json evaluate(const std::vector<Day>& days,const Quotes& quotes,const Scores& scores,const Window& f,int h,bool bottom) {
    Json out=Json::array();
    for(std::size_t t=f.first;t<f.last;++t) {
        Json row={{"date",days[t].date}};
        for(bool event:{false,true}) {
            auto p=picks(days[t],quotes[t],scores[t-f.first],h,bottom,event);
            add_delay(p,days[t],quotes[t],scores[t-f.first],h,bottom,event,t);
            row[event?"event":"legacy"]=std::move(p);
        }
        out.push_back(row);
    }
    return out;
}

double val(const Json& a,const std::string& k){return a.at(k).is_null()?missing:a.at(k).get<double>();}
Json aggregate(const Json& a,const Json& b) {
    require(a.size()==308&&b.size()==308,"OOF coverage mismatch");Json out;
    for(const auto pool:{"legacy","event"})for(std::size_t k=0;k<bands.size();++k) {
        Json row={{"band",bands[k]}};
        for(const auto arm:{"old_buy_bottom","new_sell_top"}) {
            const auto& source=std::string(arm)=="old_buy_bottom"?a:b;
            std::map<std::string,std::int64_t> counts,delays;
            for(const auto& d:source) {
                const auto& p=d.at(pool)[k];
                for(const auto& [name,v]:p.items())if(v.is_number_integer()||v.is_number_unsigned())counts[name]+=v.get<std::int64_t>();
                for(const auto& [delay,count]:p.at("carry_sessions").items())delays[delay]+=count.get<int>();
            }
            row[arm]={{"counts",counts},{"carry_sessions",delays},{"pair_coverage",double(counts["paired"])/counts["selected"]}};
        }
        for(const auto metric:{"strict_paired_net_bp","limit_up_net_bp","t1_ask_net_bp","limit_up_known_contribution_bp","t1_ask_known_contribution_bp"}) {
            std::vector<double> old,newer,delta;
            for(std::size_t t=0;t<a.size();++t) {
                require(a[t].at("date")==b[t].at("date"),"Mismatched OOF dates");
                const auto& x=a[t].at(pool)[k];const auto& y=b[t].at(pool)[k];
                require(x.at("ranked")==y.at("ranked")&&x.at("selected")==y.at("selected"),"Selection pool mismatch");
                const double u=val(x,metric),v=val(y,metric);old.push_back(u);newer.push_back(v);delta.push_back(v-u);
            }
            row[metric]={{"old",estimate(hac(old))},{"new",estimate(hac(newer))},{"delta",estimate(hac(delta))}};
        }
        out[pool].push_back(row);
    }
    return out;
}


void run(const fs::path& work,int workers,const std::string& identity,const std::string& mode) {
    InputData input(work,false,"in/dev-contract.json");input.read_halted=true;
    const auto ds=approved_days(input);const auto l1=l1_manifest(input.source);
    install_boundary(input,ds,l1);
    const auto freeze=input.source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
    t2::smoke_parameters(freeze,344,1.);
    Refs refs(input.source,l1,ds);
    auto matrix=load_matrix(input,{},start,dev_end,workers);
    require(matrix.size()==ds.size()&&input.base_cols.size()==344,"Wrong signed feature scope");
    Quotes q(matrix.size());t2::parallel_work(matrix.size(),workers,[&](std::size_t t){load_quotes(input,matrix[t],q[t]);});
    outcomes(matrix,q,refs);
    std::size_t halt_unknown=0,legacy_pool=0,event_pool=0;
    for(std::size_t t=0;t<matrix.size();++t)for(std::size_t i=0;i<matrix[t].day.stocks.size();++i){
        const auto& s=matrix[t].day.stocks[i];halt_unknown+=!s.halt_known;
        legacy_pool+=s.labels[0].eligible;event_pool+=q[t][i].event_eligible;
    }
    const Json support={{"halt_unknown_fail_closed",halt_unknown},{"legacy_pool_stock_days_425",legacy_pool},
        {"event_pool_stock_days_425",event_pool},{"physical_parquet_audit",input.source.parquet_audit()}};
    write_json(work/"out"/"pre-fit-data-audit.json",support);
    std::vector<Day> days;for(auto& m:matrix)days.push_back(m.day);
    const auto folds=months(days,117,days.size());
    std::vector<std::size_t> chosen(344);std::iota(chosen.begin(),chosen.end(),0);
    Json result={{"schema","d1-344-dev-physical-v1"},{"identity",identity},{"mode",mode},{"base_width",344},{"dev_oof_days",308},
        {"initialization_days",117},{"data_blind_months_opened",0},{"mixed_containers_opened",0},{"non_dev_files_opened",0},
        {"dev_only_verified",true},{"seen_stress_blind_touched",false},{"entry_price","09:35-09:36 time weighted strict real quote"},
        {"score","event-pool previous-session industry and cap neutralized; raw_score is pre-neutralization"},
        {"industry_dates",input.industry_dates},{"physical_parquet_audit",input.source.parquet_audit()},{"input_support",support}};
    const auto a_path=work/"out"/"d1a.json";
    if(mode=="b")require(fs::exists(a_path),"D1a receipt required before D1b");
    const auto root=work/"out"/"predictions";fs::create_directories(root);
    for(int h=0;h<2;++h) {
        const auto members=t2::members_for(freeze,h);require(members.size()==25,"Wrong ensemble size");
        const auto pool=[&](std::size_t t,std::size_t i){return q[t][i].event_eligible;};
        const std::vector<std::string> arms=mode=="a"?std::vector<std::string>{"b0","w7"}:std::vector<std::string>{"limit_up","t1_ask"};
        for(const auto& arm:arms) {
            const auto prefix=std::string(horizons[h])+"-"+arm;
            const auto checkpoints=work/"out"/prefix;fs::create_directories(checkpoints);
            Json daily=Json::array(),receipts=Json::array();Scores all;
            for(std::size_t f0=0;f0<folds.size();) {
                const auto n=std::min<std::size_t>(workers>=15?2:1,folds.size()-f0);
                t2::parallel_work(n,static_cast<int>(n),[&](std::size_t j){
                    const auto& f=folds[f0+j];const auto p=checkpoints/(f.name+".json"),s=checkpoints/(f.name+".parquet");
                    if(fs::exists(p))return;
                    std::array<std::size_t,4> counts{};
                    TargetOverride target;
                    if(arm=="limit_up"||arm=="t1_ask")target=[&](std::size_t t,std::size_t i){
                        const auto& row=q[t][i];const auto& o=row.outcomes[h];
                        require(t<f.first,"Training row crosses fold boundary");
                        if(!row.event_eligible||o.cause==0)return missing;
                        if(arm=="limit_up")return o.limit;
                        if(o.maturity>=0&&std::size_t(o.maturity)<f.first)return o.t1;
                        ++counts[0];const auto& stock=days[t].stocks[i];
                        const auto [mark,asof]=refs.final_mark(stock.code,t,f.first,row.q[0].bid);
                        require(asof<static_cast<int>(f.first),"Cross-fold lookahead in fallback mark");
                        if(asof<0)++counts[1];else if(asof!=static_cast<int>(f.first-1))++counts[2];
                        return mark;
                    };
                    auto [scores,fit]=fit_arm(matrix,h,f.first,f.last,chosen,{},members,workers/static_cast<int>(n),{},nullptr,nullptr,arm=="w7",target,pool);
                    fit["cross_fold_censored_or_unmatured"]=counts[0];fit["cross_fold_unvalued"]=counts[1];fit["cross_fold_mark_prior_to_last_session"]=counts[2];
                    write_scores(s,days,f.first,f.last,{{"score",scores}});
                    write_json(p,{{"identity",identity},{"first",days[f.first].date},{"last",days[f.last-1].date},
                        {"fit",fit},{"scores",t2::file_identity(s)},{"daily",evaluate(days,q,scores,f,h,arm=="b0")}});
                });
                for(std::size_t j=0;j<n;++j) {
                    const auto& f=folds[f0+j];const auto path=checkpoints/(f.name+".parquet");auto r=local_json(checkpoints/(f.name+".json"));
                    require(r.at("identity")==identity&&r.at("first")==days[f.first].date&&r.at("last")==days[f.last-1].date&&r.at("scores")==t2::file_identity(path),"Checkpoint identity mismatch");
                    auto reader=Reader::parquet(path,r.at("scores"));auto table=project(*reader,{"date","code","score"});
                    ScoreLookup lookup(days,f.first,f.last,false);lookup.add(*table,"score","score");auto v=lookup.scores("score");
                    all.insert(all.end(),std::make_move_iterator(v.begin()),std::make_move_iterator(v.end()));
                    for(auto& d:r.at("daily"))daily.push_back(d);
                    r.erase("daily");receipts.push_back(r);
                    std::cout<<Json({{"stage","fold_done"},{"arm",arm},{"horizon",horizons[h]},{"month",f.name},{"fit_s",r.at("fit").at("wall_s")},{"fit_rows",r.at("fit").at("fit_rows")}}).dump()<<std::endl;
                }
                f0+=n;
            }
            require(all.size()==308,"Incomplete raw scores");
            const auto pred=root/(prefix+".parquet");save_predictions(pred,days,q,all,h,117);
            result["runs"][horizons[h]][arm]={{"daily",daily},{"folds",receipts},{"prediction",t2::file_identity(pred)}};
        }
        const auto prior=mode=="a"?result.at("runs").at(horizons[h]).at("b0").at("daily"):
            local_json(a_path).at("runs").at(horizons[h]).at("b0").at("daily");
        for(const auto& arm:arms)if(arm!="b0")result["runs"][horizons[h]][arm]["vs_b0"]=aggregate(prior,result["runs"][horizons[h]][arm]["daily"]);
        write_json(work/"out"/("d1"+mode+".json"),result);
    }
    if(mode=="a") {
        bool go=false,complete=true;
        for(const auto h:horizons)for(const auto p:{"legacy","event"}) {
            const auto& m=result.at("runs").at(h).at("w7").at("vs_b0").at(p).at(3).at("t1_ask_net_bp");
            complete=complete&&m.at("new").at("n")==308&&m.at("delta").at("n")==308;
            go=go||(val(m.at("new"),"mean")>0&&val(m.at("delta"),"mean")>0);
        }
        result["gate"]=!complete?"INCOMPLETE_PRICING":go?"GO":"NO_GO";
        write_json(a_path,result);
    }
}
}

int main(int argc,char** argv) {
    try {
        require(argc==5,"mode work workers identity");
        const std::string mode=argv[1];const fs::path work=argv[2];const int workers=std::stoi(argv[3]);
        require(workers>=1&&workers<=16&&(mode=="a"||mode=="b"||mode=="smoke"),"Invalid D1 mode or resource budget");
        lgb_check(LGBM_SetMaxThreads(1));
        if(mode=="smoke"){Reader r;auto freeze=r.control(t2::g2_freeze_path,t2::g2_freeze_sha);t2::smoke_parameters(freeze,344,1.);}
        else run(work,workers,argv[4],mode);
        return 0;
    } catch(const std::exception& e) {std::cerr<<e.what()<<std::endl;return 1;}
}
