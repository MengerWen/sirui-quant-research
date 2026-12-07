#include "fixture.hpp"
#include "../../lv2_snapshot_workspace/native/research_cli/arrow_io.hpp"
#include <arrow/ipc/api.h>
#include <chrono>
#include <iomanip>
#include <random>
#include <sstream>

namespace eval_core {
namespace {
using research::check;using research::take;
std::string date_string(std::chrono::sys_days d){
    std::chrono::year_month_day ymd{d};
    std::ostringstream s;s<<int(ymd.year())<<'-'<<std::setw(2)<<std::setfill('0')<<unsigned(ymd.month())<<'-'<<std::setw(2)<<unsigned(ymd.day());return s.str();
}
std::string now_beijing(){
    using namespace std::chrono;
    auto t=floor<seconds>(system_clock::now())+hours(8);
    auto d=floor<days>(t);hh_mm_ss clock{t-d};
    std::ostringstream text;text<<date_string(d)<<'T'<<std::setfill('0')<<std::setw(2)<<clock.hours().count()<<':'<<std::setw(2)<<clock.minutes().count()<<':'<<std::setw(2)<<clock.seconds().count()<<"+08:00";
    return text.str();
}
double rnd(std::mt19937_64& rng){return double(rng()>>11)*0x1.0p-53*2-1;}
template<class Builder,class Rows,class F>
std::shared_ptr<arrow::Array> make(const Rows& rows,F f){
    Builder b;for(auto& row:rows)check(b.Append(f(row)));return take(b.Finish());
}
template<class Rows,class F>
std::shared_ptr<arrow::Array> doubles(const Rows& rows,F f){
    arrow::DoubleBuilder b;for(auto& row:rows){double v=f(row);if(std::isfinite(v))check(b.Append(v));else check(b.AppendNull());}return take(b.Finish());
}
void ipc(const std::filesystem::path& p,const arrow::Table& t,bool stream){
    auto out=take(arrow::io::FileOutputStream::Open(research::utf8(p)));
    auto w=stream?take(arrow::ipc::MakeStreamWriter(out,t.schema())):take(arrow::ipc::MakeFileWriter(out,t.schema()));
    check(w->WriteTable(t));check(w->Close());check(out->Close());
}
}
Input fixture(bool edge_cases){
    using namespace std::chrono;
    Input in; auto day=sys_days{year(2025)/7/28};
    for(int count=0;count<=40;day+=days(1)){
        weekday w{day};if(w==Saturday||w==Sunday)continue;
        in.calendar.push_back(date_string(day));++count;
    }
    std::mt19937_64 rng(7319);
    for(std::size_t d=1;d<in.calendar.size();++d){
        // Day-varying industry factor: no persistent name-level return signal.
        const double industry_factor=rnd(rng);
        for(int j=0;j<30;++j){
        Key key{{in.calendar[d],1428},"SYN"+std::to_string(100+j)};
        double style=rnd(rng),score=rnd(rng),noise=rnd(rng),vol=rnd(rng);
        in.signals.push_back({key,score+0.3*style+0.2*industry_factor*(j%3-1)});
        Panel p;p.key=key;p.label_time={key.time.date,1457};
        p.bid=9.99;p.ask=10.01;p.bid_size=p.ask_size=5000;p.lower=9;p.upper=11;p.halted=false;
        p.industry_date=in.calendar[d-1];p.industry="SW_SYN_"+std::to_string(j%3);p.regime=d<21?"rule_A":"rule_B";
        p.styles={style,vol};p.volatility=0.02+0.01*vol;p.liquidity=2e8*(1.+0.7*rnd(rng));p.market_cap=1e9*(2.+rnd(rng));
        p.forward_return=(d<21?0.003:0.0018)*score+0.001*style+0.0004*industry_factor*(j%3-1)+0.004*noise;
        in.panel.push_back(p);
    }
    }
    if(edge_cases){
        in.panel[0].halted.reset();
        in.panel[1].forward_return=missing;
        in.panel[2].ask=in.panel[2].upper;in.panel[2].ask_size=0;
        in.panel[3].styles[0]=missing;
        in.signals[4].score=missing;
    }
    return in;
}
Json fixture_manifest(const std::filesystem::path& root,const std::string& sha,bool edge_cases){
    auto in=fixture(edge_cases);std::filesystem::create_directories(root);
    Json parts=Json::array();
    for(std::size_t day=1;day<in.calendar.size();++day){
        auto date=in.calendar[day];std::vector<Signal> s;std::vector<Panel> p;
        for(auto& row:in.signals)if(row.key.time.date==date)s.push_back(row);
        for(auto& row:in.panel)if(row.key.time.date==date)p.push_back(row);
        std::reverse(s.begin(),s.end()); // prove native deterministic key sorting
        auto signals=research::table({"date","minute","second","code","signal"},{
            make<arrow::StringBuilder>(s,[](auto& r){return r.key.time.date;}),
            make<arrow::Int32Builder>(s,[](auto& r){return r.key.time.minute;}),
            make<arrow::Int32Builder>(s,[](auto& r){return r.key.time.second;}),
            make<arrow::StringBuilder>(s,[](auto& r){return r.key.code;}),
            doubles(s,[](auto& r){return r.score;})});
        auto panel=research::table({"date","minute","second","code","label_date","label_minute","label_second","bid","ask","bid_size","ask_size","limit_down","limit_up","halted",
            "industry_date","industry","regime","volatility","liquidity","market_cap","forward_return","style_0","style_1"},{
            make<arrow::StringBuilder>(p,[](auto& r){return r.key.time.date;}),
            make<arrow::Int32Builder>(p,[](auto& r){return r.key.time.minute;}),
            make<arrow::Int32Builder>(p,[](auto& r){return r.key.time.second;}),
            make<arrow::StringBuilder>(p,[](auto& r){return r.key.code;}),
            make<arrow::StringBuilder>(p,[](auto& r){return r.label_time.date;}),
            make<arrow::Int32Builder>(p,[](auto& r){return r.label_time.minute;}),
            make<arrow::Int32Builder>(p,[](auto& r){return r.label_time.second;}),
            doubles(p,[](auto& r){return r.bid;}),doubles(p,[](auto& r){return r.ask;}),
            doubles(p,[](auto& r){return r.bid_size;}),doubles(p,[](auto& r){return r.ask_size;}),
            doubles(p,[](auto& r){return r.lower;}),doubles(p,[](auto& r){return r.upper;}),
            [&](){arrow::BooleanBuilder b;for(auto& row:p){if(row.halted)check(b.Append(*row.halted));else check(b.AppendNull());}return take(b.Finish());}(),
            make<arrow::StringBuilder>(p,[](auto& r){return r.industry_date;}),
            make<arrow::StringBuilder>(p,[](auto& r){return r.industry;}),
            make<arrow::StringBuilder>(p,[](auto& r){return r.regime;}),
            doubles(p,[](auto& r){return r.volatility;}),doubles(p,[](auto& r){return r.liquidity;}),doubles(p,[](auto& r){return r.market_cap;}),
            doubles(p,[](auto& r){return r.forward_return;}),doubles(p,[](auto& r){return r.styles[0];}),doubles(p,[](auto& r){return r.styles[1];})});
        std::string sn=date+".signals.parquet",pn=date+".panel."+std::string(day%3==0?"parquet":day%3==1?"arrow":"arrows");
        research::write_parquet(root/sn,*signals);
        if(day%3==0)research::write_parquet(root/pn,*panel);else ipc(root/pn,*panel,day%3==2);
        parts.push_back({{"date",date},{"label_date_max",date},{"signals",sn},{"panel",pn}});
    }
    Json manifest{{"calendar",in.calendar},{"style_columns",{"style_0","style_1"}},{"partitions",parts},
        {"config",{{"impact",0.012},{"fee",0.00005},{"max_participation",0.5},{"q_grid",{1000.,10000.,100000.,1000000.,10000000.,100000000.}}}},
        {"metadata",{{"git_sha",sha},{"experiment_id","P1-D-synthetic-dev"},{"hypothesis_id","P1-D-engineering-fixture"},{"created_at",now_beijing()},
        {"universe","SYNTHETIC-30"},{"trial_count",0},{"synthetic_fixture",true},{"rule_regime","synthetic_known_rule_A_B"},{"valid_when","synthetic fixture only; labels mature at 14:57"},
        {"coordinates",{{"information_source","composite"},{"horizon_bucket","intraday_session"},{"execution_channel","twap_vwap"},{"role","structural_diagnostic"},{"explore_exploit","explore"}}}}}};
    write_json(root/"manifest.json",manifest);return manifest;
}
}
