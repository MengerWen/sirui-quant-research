#include "eval.hpp"
#include "../../lv2_snapshot_workspace/native/research_cli/arrow_io.hpp"
#include <arrow/ipc/api.h>
#include <fstream>
#include <set>

namespace eval_core {
namespace {
using research::check;
using research::take;
using Table=std::shared_ptr<arrow::Table>;
void require(bool b,const std::string& why){if(!b)throw std::invalid_argument(why);}
void dev_date(const std::string& d){research::trading_day(d);require(d<=dev_end,"non-Dev partition: "+d);}
Table read_table(const std::filesystem::path& path,const std::vector<std::string>& fields={}){
    if(path.extension()==".parquet")return research::read_parquet(path,fields);
    auto file=take(arrow::io::ReadableFile::Open(research::utf8(path)));
    auto options=arrow::ipc::IpcReadOptions::Defaults();options.use_threads=false;
    auto select=[&](const std::shared_ptr<arrow::Schema>& schema){
        for(auto& field:fields){int i=schema->GetFieldIndex(field);require(i>=0,"missing or ambiguous date field "+field);options.included_fields.push_back(i);}
    };
    if(path.extension()==".arrow"){
        auto reader=take(arrow::ipc::RecordBatchFileReader::Open(file,options));
        if(!fields.empty()){select(reader->schema());reader=take(arrow::ipc::RecordBatchFileReader::Open(file,options));}
        std::vector<std::shared_ptr<arrow::RecordBatch>> batches;
        for(int i=0;i<reader->num_record_batches();++i)batches.push_back(take(reader->ReadRecordBatch(i)));
        return take(arrow::Table::FromRecordBatches(reader->schema(),batches));
    }
    if(path.extension()==".arrows"){
        auto reader=take(arrow::ipc::RecordBatchStreamReader::Open(file,options));
        if(!fields.empty()){select(reader->schema());check(file->Seek(0));reader=take(arrow::ipc::RecordBatchStreamReader::Open(file,options));}
        return take(reader->ToTable());
    }
    throw std::invalid_argument("unsupported Arrow/Parquet extension");
}
template<class A>
std::shared_ptr<A> exact(const Table& t,const std::string& name,const std::shared_ptr<arrow::DataType>& type){
    auto c=research::column(*t,name);
    require(c->type()->Equals(type),"wrong Arrow type for "+name);
    if(c->num_chunks()==0)return std::static_pointer_cast<A>(take(arrow::MakeArrayOfNull(type,0)));
    return std::static_pointer_cast<A>(take(arrow::Concatenate(c->chunks())));
}
auto strs(const Table& t,const std::string& field){return exact<arrow::StringArray>(t,field,arrow::utf8());}
auto ints(const Table& t,const std::string& field){return exact<arrow::Int32Array>(t,field,arrow::int32());}
auto opt_ints(const Table& t,const std::string& field){return t->schema()->GetFieldIndex(field)>=0?ints(t,field):std::shared_ptr<arrow::Int32Array>{};}
auto nums(const Table& t,const std::string& field){return exact<arrow::DoubleArray>(t,field,arrow::float64());}
std::string str(const std::shared_ptr<arrow::StringArray>& a,int64_t i,bool nullable=false){
    if(a->IsNull(i)){require(nullable,"null mandatory string");return {};}
    return a->GetString(i);
}
int integer(const std::shared_ptr<arrow::Int32Array>& a,int64_t i){require(!a->IsNull(i),"null mandatory integer");return a->Value(i);}
double number(const std::shared_ptr<arrow::DoubleArray>& a,int64_t i){return a->IsNull(i)?missing:a->Value(i);}
std::filesystem::path partition_path(const std::filesystem::path& root,const std::string& d,const std::string& role,const std::string& filename){
    // No glob, directory discovery, or unrestricted input. Manifest lists exact day-typed filenames.
    auto p=research::path(filename);
    require(!p.has_parent_path()&&p.stem()==research::path(d+"."+role),"expected day-partition filename "+d+"."+role);
    require(p.extension()==".parquet"||p.extension()==".arrow"||p.extension()==".arrows","invalid partition extension");
    auto full=root/p;
    require(!std::filesystem::is_symlink(full),"symlink partition rejected");
    return full;
}
void check_date_column(const Table& t,const Day& day){
    auto date=strs(t,"date");for(int64_t i=0;i<t->num_rows();++i)require(str(date,i)==day,"partition date mismatch");
}
}
Input read_input(const Json& manifest,const std::filesystem::path& root){
    Input input;
    input.calendar=manifest.at("calendar").get<std::vector<Day>>();
    for(const auto& d:input.calendar)dev_date(d);
    const auto styles=manifest.at("style_columns").get<std::vector<std::string>>();
    require(!styles.empty()&&std::set<std::string>(styles.begin(),styles.end()).size()==styles.size(),"style columns must be explicit unique");
    std::set<Day> seen;
    struct Partition {Day day,label_max;std::filesystem::path s,p;};
    std::vector<Partition> parts;
    // All declared bounds checked before any data file is opened.
    for(auto& part:manifest.at("partitions")){
        Day day=part.at("date").get<Day>();dev_date(day);
        Day label_max=part.at("label_date_max").get<Day>();dev_date(label_max);require(label_max>=day,"label bound predates decision day");
        require(seen.insert(day).second,"duplicate partition");
        parts.push_back({day,label_max,partition_path(root,day,"signals",part.at("signals").get<std::string>()),
            partition_path(root,day,"panel",part.at("panel").get<std::string>())});
    }
    require(!parts.empty(),"no partitions");
    // Date-only projection for every partition before decoding any numerical fields.
    // Arrow stream transport may fetch whole batch buffers; no mixed containers are admitted.
    for(const auto& part:parts){
        auto s=read_table(part.s,{"date"}),p=read_table(part.p,{"date","label_date","industry_date"});
        check_date_column(s,part.day);check_date_column(p,part.day);
        auto ld=strs(p,"label_date"),id=strs(p,"industry_date");
        for(int64_t i=0;i<p->num_rows();++i){
            auto date=str(ld,i);dev_date(date);require(date>=part.day&&date<=part.label_max,"label date outside declared range");
            auto industry=str(id,i,true);if(!industry.empty())dev_date(industry);
        }
    }
    for(auto& part:parts){
        auto s=read_table(part.s),p=read_table(part.p);
        check(s->ValidateFull());check(p->ValidateFull());check_date_column(s,part.day);check_date_column(p,part.day);
        auto sc=strs(s,"code");auto sm=ints(s,"minute");auto ss=opt_ints(s,"second");auto score=nums(s,"signal");
        for(int64_t i=0;i<s->num_rows();++i)input.signals.push_back({{{part.day,integer(sm,i),ss?integer(ss,i):0},str(sc,i)},number(score,i)});
        auto code=strs(p,"code"),ld=strs(p,"label_date"),id=strs(p,"industry_date"),industry=strs(p,"industry"),regime=strs(p,"regime");
        auto minute=ints(p,"minute"),lm=ints(p,"label_minute"),second=opt_ints(p,"second"),ls=opt_ints(p,"label_second");
        auto bid=nums(p,"bid"),ask=nums(p,"ask"),bs=nums(p,"bid_size"),as=nums(p,"ask_size"),lo=nums(p,"limit_down"),hi=nums(p,"limit_up");
        auto vol=nums(p,"volatility"),liq=nums(p,"liquidity"),cap=nums(p,"market_cap"),ret=nums(p,"forward_return");
        auto halted=exact<arrow::BooleanArray>(p,"halted",arrow::boolean());
        std::vector<std::shared_ptr<arrow::DoubleArray>> exposures;
        for(auto& col:styles)exposures.push_back(nums(p,col));
        for(int64_t i=0;i<p->num_rows();++i){
            Panel r;r.key={{part.day,integer(minute,i),second?integer(second,i):0},str(code,i)};
            r.label_time={str(ld,i),integer(lm,i),ls?integer(ls,i):0};
            require(r.label_time.date<=part.label_max,"label date exceeds preflight declaration");
            r.bid=number(bid,i);r.ask=number(ask,i);r.bid_size=number(bs,i);r.ask_size=number(as,i);
            r.lower=number(lo,i);r.upper=number(hi,i);
            if(!halted->IsNull(i))r.halted=halted->Value(i);
            r.industry_date=str(id,i,true);r.industry=str(industry,i,true);r.regime=str(regime,i,true);
            r.volatility=number(vol,i);r.liquidity=number(liq,i);r.market_cap=number(cap,i);r.forward_return=number(ret,i);
            for(auto& a:exposures)r.styles.push_back(number(a,i));
            input.panel.push_back(std::move(r));
        }
    }
    validate(input);return input;
}
Config parse_config(const Json& j){
    Config c;
    c.tail_window=j.value("tail_window",c.tail_window);c.fee=j.value("fee",c.fee);c.impact=j.value("impact",c.impact);
    c.max_participation=j.value("max_participation",c.max_participation);
    c.session_seconds=j.value("session_seconds",c.session_seconds);c.reference_tau=j.value("reference_tau",c.reference_tau);
    c.q_grid=j.value("q_grid",c.q_grid);c.tau_grid=j.value("tau_grid",c.tau_grid);
    c.seed=j.value("seed",c.seed);c.placebo_repetitions=j.value("placebo_repetitions",c.placebo_repetitions);
    validate_config(c);return c;
}
void write_json(const std::filesystem::path& path,const Json& j){
    if(std::filesystem::exists(path))throw std::runtime_error("refusing overwrite: "+path.string());
    std::ofstream f(path,std::ios::binary);f<<j.dump(2)<<'\n';f.close();
    if(!f)throw std::runtime_error("cannot write "+path.string());
}
} // namespace eval_core
