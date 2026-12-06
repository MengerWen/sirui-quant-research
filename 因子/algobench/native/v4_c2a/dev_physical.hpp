#pragma once
#include "n2_selection.hpp"
#include "w7_quotes.hpp"

namespace stage1c::dev_physical {
using namespace stage1c;
using namespace stage1c::n2;
inline Json l1_manifest(const Reader& r) {
    return r.control(std::string(l1_root)+"manifest.json","ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a");
}
inline std::vector<std::string> approved_days(const InputData& in) {
    std::vector<std::string> ds;
    for(const auto& d:in.calendar) if(d>=start&&d<=dev_end) ds.push_back(d);
    require(ds.size()==425 && ds[117]==oof_start && ds.back()==dev_end,"Dev calendar mismatch");
    return ds;
}
inline void install_boundary(const InputData& in,const std::vector<std::string>& ds,const Json& l1, const std::set<std::string>& extra={}) {
    std::set<std::string> paths=extra;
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
    bool buy_;
public:
    Refs(const Reader& source,const Json& manifest,const std::vector<std::string>& days,bool buy=false):n_(days.size()),buy_(buy) {
        std::map<std::string,std::size_t> times;
        for(std::size_t t=0;t<n_;++t)times.emplace(days[t],t);
        for(const auto& record:manifest.at("files")) {
            if(record.at("month").get<std::string>()>std::string(dev_end).substr(0,7))continue;
            auto file=source.parquet(record);
            const std::string limit_col=buy_?"limit_down":"limit_up";
            auto tab=project(*file,{"date","code","market",limit_col,"ex_cum_factor"});
            for(Row r=0;r<tab->num_rows();++r) {
                const auto day=date_at(column(*tab,"date"),r);
                require(day<=dev_end,"Non-Dev date inside monthly reference partition");
                const auto it=times.find(day);
                if(it==times.end()||string_at(column(*tab,"market"),r)!="szse")continue;
                auto& series=refs_[stock_code(string_at(column(*tab,"code"),r))];
                if(series.empty())series.resize(n_);
                auto& row=series[it->second];
                require(!std::isfinite(row.factor),"Repeated L1 stock-date");
                row={number(column(*tab,limit_col),r),number(column(*tab,"ex_cum_factor"),r)};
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
            if(v>0)return {buy_?v/entry-1.:1.-v/entry,static_cast<int>(t)};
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

inline void load_quotes(const InputData& input,MatrixDay& md,std::vector<StockQuotes>& output,bool sell=true) {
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
            if(!sell)continue;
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

inline std::vector<double> neutral(const Day& day,const std::vector<double>& raw,const std::vector<StockQuotes>& q,int h,bool event) {
    auto v=raw;
    for(std::size_t i=0;i<v.size();++i)
        if(!(event?q[i].event_eligible:day.stocks[i].labels[h].eligible))v[i]=missing;
    return orthogonalize(day,v,1);
}
inline void save_predictions(const fs::path& path,const std::vector<Day>& days,const Quotes& q,const Scores& scores,int h,std::size_t first) {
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

}
