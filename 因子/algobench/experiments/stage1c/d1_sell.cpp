#include "n2_selection.hpp"
#include "w7_quotes.hpp"

// D1-344: the only opened parquet objects are signed physical Dev partitions.
// Signed collection/parameter JSON control metadata is not a price/prediction input.
namespace {
using namespace stage1c;
using namespace stage1c::n2;
constexpr std::array<int,4> ends{10,20,50,50};
constexpr std::array<int,4> starts{0,10,20,0};
constexpr std::array<const char*,4> bands{"0-1%","1-2%","2-5%","0-5%"};
constexpr std::array<const char*,5> causes{"no_short","paired","no_ask","both_missing","uncovered_or_invalid"};

Json l1_manifest(const Reader& r) {
    return r.control(std::string(l1_root)+"manifest.json","ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a");
}
std::vector<std::string> approved_days(const InputData& in) {
    std::vector<std::string> ds;
    for(const auto& d:in.calendar) if(d>=start&&d<=dev_end) ds.push_back(d);
    require(ds.size()==425 && ds[117]==oof_start && ds.back()==dev_end,"Dev calendar mismatch");
    return ds;
}
void install_boundary(const InputData& in,const std::vector<std::string>& ds,const Json& l1) {
    std::set<std::string> paths;
    const auto add=[&](const Json& rec,const std::string& suffix) {
        auto k=key(signed_path(rec));
        require(k.ends_with(suffix),"Physical partition differs: "+k);
        require(paths.insert(k).second,"Duplicate physical partition: "+k);
    };
    for(const auto& d:ds) {
        const auto& feature=in.feature_days.at(d).at("artifacts").at("features");
        // The signed W7 manifest names a physical daily file features/DATE.parquet.
        add(feature,"/features/"+d+".parquet");
        for(const auto name:{"windows","morning","close"})
            add(in.label_days.at(d).at("artifacts").at(name),"/"+d+"/"+name+".parquet");
    }
    for(const auto& rec:l1.at("files")) {
        const std::string month=rec.at("month");
        if(month<=std::string(dev_end).substr(0,7)) add(rec,"/"+month+".parquet");
    }
    const auto inds=in.source.control(std::string(industry_root)+"manifest.json",
        "1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db");
    for(auto rec:inds.at("files")) if(rec.at("kind")=="industry"&&rec.at("snapshot_date")<dev_end) {
        const std::string p=rec.at("path");
        require(p.ends_with(".parquet")&&p.find(rec.at("snapshot_date").get<std::string>())!=std::string::npos,
            "Industry record has no physical date identity: "+p);
        rec["path"]=std::string(industry_root)+p;
        add(rec,p);
    }
    in.source.restrict_parquet(std::move(paths));
}

struct Ref {double limit=missing, factor=missing;};
class Refs {
    std::unordered_map<int,std::vector<Ref>> refs_;
    std::size_t n_;
public:
    Refs(const Reader& source,const Json& manifest,const std::vector<std::string>& days):n_(days.size()) {
        std::map<std::string,std::size_t> times;
        for(std::size_t t=0;t<n_;++t)times.emplace(days[t],t);
        for(const auto& record:manifest.at("files")) {
            if(record.at("month").get<std::string>()>std::string(dev_end).substr(0,7))continue;
            auto file=source.parquet(record);
            auto tab=project(*file,{"date","code","market","limit_up","ex_cum_factor"});
            for(Row r=0;r<tab->num_rows();++r) {
                const auto day=date_at(column(*tab,"date"),r);
                require(day<=dev_end,"Non-Dev date inside monthly reference partition");
                const auto it=times.find(day);
                if(it==times.end()||string_at(column(*tab,"market"),r)!="szse")continue;
                auto& series=refs_[stock_code(string_at(column(*tab,"code"),r))];
                if(series.empty())series.resize(n_);
                auto& row=series[it->second];
                require(!std::isfinite(row.factor),"Repeated L1 stock-date");
                row={number(column(*tab,"limit_up"),r),number(column(*tab,"ex_cum_factor"),r)};
                // The signed L1 adjustment contract uses 1 before the first action.
                if(!std::isfinite(row.factor))row.factor=1.;
                require(row.factor>0,"Nonpositive adjustment factor");
            }
        }
    }
    Ref at(int code,std::size_t t) const {
        const auto it=refs_.find(code);return it==refs_.end()?Ref{}:it->second.at(t);
    }
    double adjusted(int code,std::size_t sale,std::size_t cover,double px)const {
        const auto a=at(code,sale),b=at(code,cover);
        return px>0&&a.factor>0&&b.factor>0?px*b.factor/a.factor:missing;
    }
    std::pair<double,int> final_mark(int code,std::size_t sale,std::size_t cutoff,double entry)const {
        require(sale<cutoff&&cutoff<=n_,"Mark beyond causal boundary");
        for(std::size_t t=cutoff;t-->sale;) {
            const double v=adjusted(code,sale,t,at(code,t).limit);
            if(v>0)return {1.-v/entry,static_cast<int>(t)};
        }
        return {missing,-1};
    }
};

struct Quote {
    double bid=missing, ask=missing, no_bid=0,no_ask=0,both=0,uncovered=0;
    bool bid_real=false,ask_real=false,start_present=false,missing_quote=true;
};
struct Outcome {
    double strict=missing,limit=missing,t1=missing;
    int cause=0,maturity=-1,mark=-1; // actual maturity or last available mark, never both
};
struct StockQuotes {
    std::array<Quote,3> q;
    std::array<Outcome,2> outcomes;
    bool event_eligible=false;
};
using Quotes=std::vector<std::vector<StockQuotes>>;

void load_quotes(const InputData& input,MatrixDay& md,std::vector<StockQuotes>& output) {
    auto& day=md.day;
    auto file=input.source.parquet(input.label_days.at(day.date).at("artifacts").at("windows"));
    auto tab=project(*file,{"date","code","window","bid_mean","ask_mean","bid_qty_mean","ask_qty_mean",
        "no_bid_seconds","no_ask_seconds","both_missing_seconds","uncovered_seconds","crossed_count","missing_quote",
        "start_search_complete","start_quote_present"});
    auto col=[&](const char* n)->const arrow::Array&{return column(*tab,n);};
    std::unordered_map<int,std::size_t> idx;
    output.resize(day.stocks.size());
    for(std::size_t j=0;j<day.stocks.size();++j)idx.emplace(day.stocks[j].code,j);
    std::vector<std::array<bool,3>> seen(output.size());
    for(Row r=0;r<tab->num_rows();++r) {
        require(date_at(col("date"),r)==day.date,"Wrong physical windows date");
        const auto name=string_at(col("window"),r);
        if(name=="m10") continue;
        const int h=name=="entry"?0:name=="morning"?1:name=="close"?2:-1;
        require(h>=0,"Unrecognized window");
        const auto j=idx.at(stock_code(string_at(col("code"),r)));
        require(!seen[j][h],"Duplicate window");seen[j][h]=true;
        auto& q=output[j].q[h];
        q.bid=number(col("bid_mean"),r);q.ask=number(col("ask_mean"),r);
        q.no_bid=number(col("no_bid_seconds"),r);q.no_ask=number(col("no_ask_seconds"),r);
        q.both=number(col("both_missing_seconds"),r);q.uncovered=number(col("uncovered_seconds"),r);
        q.start_present=flag(col("start_quote_present"),r);q.missing_quote=flag(col("missing_quote"),r);
        const bool complete=!q.missing_quote&&flag(col("start_search_complete"),r)&&q.uncovered==0&&number(col("crossed_count"),r)==0;
        q.bid_real=complete&&q.bid>0&&std::isfinite(q.bid)&&number(col("bid_qty_mean"),r)>0&&q.no_bid==0;
        q.ask_real=complete&&q.ask>0&&std::isfinite(q.ask)&&number(col("ask_qty_mean"),r)>0&&q.no_ask==0;
    }
    for(std::size_t i=0;i<output.size();++i) {
        require(std::ranges::all_of(seen[i],[](bool v){return v;}),"Incomplete stock windows");
        auto& s=day.stocks[i];auto& row=output[i];const auto& e=row.q[0];
        row.event_eligible=s.halt_known&&!s.halted&&e.start_present;
        for(int h=0;h<2;++h) {
            const auto& x=row.q[h+1];auto& old=s.reverse_labels[h];
            require(s.labels[h].eligible==(s.halt_known&&!s.halted&&!e.missing_quote),"Signed old selection mask differs from window");
            require(!s.labels[h].eligible||row.event_eligible,"Old pool not subset of event pool");
            // exact W7 strict training labels
            old.eligible=s.labels[h].eligible;old.no_long=!e.bid_real;
            if(old.eligible&&e.bid_real&&x.ask_real)old.raw=1.-x.ask/e.bid;
            auto& o=row.outcomes[h];
            if(!e.bid_real)continue;
            if(x.ask_real){o.cause=1;o.strict=1.-x.ask/e.bid;}
            else if(x.no_ask>x.both)o.cause=2;
            else if(x.both>0)o.cause=3;
            else o.cause=4;
        }
    }
}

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

std::vector<double> neutral(const Day& day,const std::vector<double>& raw,const std::vector<StockQuotes>& q,int h,bool event) {
    auto v=raw;
    for(std::size_t i=0;i<v.size();++i)
        if(!(event?q[i].event_eligible:day.stocks[i].labels[h].eligible))v[i]=missing;
    return orthogonalize(day,v,1);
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

void save_predictions(const fs::path& path,const std::vector<Day>& days,const Quotes& q,const Scores& scores,int h,std::size_t first) {
    arrow::StringBuilder dates,codes;arrow::DoubleBuilder values,raw_values;
    for(std::size_t j=0;j<scores.size();++j) {
        const auto t=first+j;const auto& d=days[t];auto n=neutral(d,scores[j],q[t],h,true);
        for(std::size_t i=0;i<d.stocks.size();++i)if(q[t][i].event_eligible) {
            check(dates.Append(d.date));check(codes.Append(stock_name(d.stocks[i].code)));
            if(std::isfinite(n[i]))check(values.Append(n[i]));else check(values.AppendNull());
            if(std::isfinite(scores[j][i]))check(raw_values.Append(scores[j][i]));else check(raw_values.AppendNull());
        }
    }
    publish_table(path,*arrow::Table::Make(arrow::schema({arrow::field("date",arrow::utf8()),arrow::field("code",arrow::utf8()),
        arrow::field("score",arrow::float64()),arrow::field("raw_score",arrow::float64())}),
        {finish(dates),finish(codes),finish(values),finish(raw_values)}));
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
