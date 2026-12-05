#include "w7_auction.hpp"
#include "w7_dates.hpp"
#include "io.hpp"
#include "doris_stream.hpp"
#include <arrow/util/thread_pool.h>
#include <deque>
#include <iomanip>

namespace ds=sirui::doris_stream;
namespace {
using namespace stage1c;
using namespace w7;
constexpr std::array<const char*,3> tables{"order","trade","cancel"};

std::int64_t midnight(const std::string& date) {
    using namespace std::chrono;
    const auto d=year(std::stoi(date.substr(0,4)))/std::stoi(date.substr(5,2))/std::stoi(date.substr(8,2));
    require(d.ok(),"Invalid date");
    return duration_cast<nanoseconds>(sys_days(d).time_since_epoch()).count();
}

template<class T> const T& col(const arrow::RecordBatch& b,const char* name) {
    const auto a=std::dynamic_pointer_cast<T>(b.GetColumnByName(name));
    require(a!=nullptr,std::string("Missing/wrong source field ")+name);return *a;
}
template<class T> auto nonnull(const T& a,Row i) { require(!a.IsNull(i),"Null source event identity");return a.Value(i); }
struct Result {
    std::string code;
    AuctionResult feature;
    std::array<std::array<std::uint64_t,3>,3> counts{}; // table x admitted/late/invalid
};

Result consume(ds::Stock stock,const std::int64_t day) {
    Result r;r.code=stock.code;
    bool complete=true;
    std::vector<Event> events;
    for(std::size_t t=0;t<tables.size();++t) {
        const auto& table=stock.tables.at(tables[t]).table;
        arrow::TableBatchReader reader(*table);
        while(auto b=check(reader.Next())) {
            const auto& ts=col<arrow::TimestampArray>(*b,"data_time");
            const auto& recv=col<arrow::TimestampArray>(*b,"received_time");
            const auto& sequence=col<arrow::Int64Array>(*b,"seq");
            const auto& channel=col<arrow::Int32Array>(*b,"channel_no");
            const auto& qty=col<arrow::Int64Array>(*b,"qty");
            const auto& codes=col<arrow::StringArray>(*b,"code");
            for(Row i=0;i<b->num_rows();++i) {
                const auto event=nonnull(ts,i);
                require(event>=day+auction_start&&event<day+decision&&codes.GetView(i)==stock.code,"Query returned event outside authorized stock/time");
                const auto arrival=recv.Value(i);
                const bool valid=!recv.IsNull(i)&&arrival>event&&arrival<day+86400*sec;
                const bool visible=valid&&arrival<=day+decision;
                ++r.counts[t][visible?0:(valid?1:2)];
                if(!visible) {if(event<day+continuous_open) complete=false;continue;}
                Event e{static_cast<Kind>(t),nonnull(sequence,i),nonnull(channel,i),event,nonnull(qty,i),0,0,0,0,{},{} };
                if(t!=2) {
                    const auto price=nonnull(col<arrow::DoubleArray>(*b,"price"),i);
                    require(std::isfinite(price)&&std::abs(price)<1e12,"Bad price");e.price=static_cast<std::int64_t>(std::nearbyint(price*10000.0));
                }
                if(t==1) {e.bid=nonnull(col<arrow::Int64Array>(*b,"bid_id"),i);e.ask=nonnull(col<arrow::Int64Array>(*b,"ask_id"),i);}
                else e.id=nonnull(col<arrow::Int64Array>(*b,"order_id"),i);
                if(t==0) {
                    // Copy only the normalized finite vocabulary as stable string literals.
                    const auto side=col<arrow::StringArray>(*b,"side").GetView(i);
                    const auto type=col<arrow::StringArray>(*b,"ord_type").GetView(i);
                    e.side=side=="B"?"B":side=="S"?"S":"";
                    e.order_type=type=="L"?"L":type=="M"?"M":type=="U"?"U":"";
                }
                events.push_back(e);
            }
        }
    }
    r.feature=auction_withdrawal(events,day,complete);
    return r;
}

std::uint64_t memory(const ds::Stock& stock) {
    std::uint64_t n=0;for(const auto& [_,frame]:stock.tables)n+=frame.table->num_rows();
    return (1ULL<<20)+n*512;
}
std::string file_sha(const fs::path& p) {
    std::ifstream in(p,std::ios::binary);require(in.good()&&fs::file_size(p)<16ULL<<20,"Invalid derived file");
    std::string data((std::istreambuf_iterator<char>(in)),{});return ds::sha256(data);
}

void one_day(const std::string& date,const ds::Codes& universe,const ds::Fetch& fetch,
             arrow::internal::ThreadPool& workers,const fs::path& out) {
    require(std::binary_search(dates.begin(),dates.end(),date),"Date outside frozen Dev selection");
    const auto path=out/(date+".tsv"),receipt=out/(date+".json");
    if(fs::exists(receipt)) {
        auto r=local_json(receipt);require(r.at("date")==date&&r.at("stock_count")==universe.size()&&r.at("feature_sha256")==file_sha(path),"Invalid daily checkpoint");return;
    }
    std::ofstream output(path.string()+".partial",std::ios::binary);output<<std::setprecision(17);
    Json intervals;for(auto table:tables) intervals[table]=Json::array({{{"start_inclusive",date+" 09:15:00"},{"end_exclusive",date+" 09:35:00"}}});
    const auto plan=ds::Plan::from_json({{"date",date},{"codes",universe},{"tables",tables},
        {"data_time_intervals_by_table",intervals},{"code_range_page_size",80}});
    ds::Options options;options.query_workers=2;
    std::deque<std::pair<arrow::Future<Result>,std::uint64_t>> active;
    std::size_t count=0,finite=0,nonzero=0;std::uint64_t reserved=0;
    std::map<std::string,std::size_t> statuses;
    std::array<std::array<std::uint64_t,3>,3> counts{};
    const auto day=midnight(date);
    const auto started=std::chrono::steady_clock::now();
    const auto drain=[&] {
        const auto r=check(active.front().first.MoveResult());reserved-=active.front().second;active.pop_front();
        ++count;++statuses[r.feature.status];
        const auto v=r.feature.value;finite+=std::isfinite(v);nonzero+=std::isfinite(v)&&v!=0;
        for(std::size_t i=0;i<3;++i)for(std::size_t j=0;j<3;++j)counts[i][j]+=r.counts[i][j];
        output<<r.code<<'\t'<<v<<'\n';
    };
    const auto metrics=ds::stream(plan,fetch,[&](ds::Stock stock) {
        auto bytes=memory(stock);
        while(!active.empty()&&(active.size()>=24||reserved+bytes>(1536ULL<<20)))drain();
        active.emplace_back(check(workers.Submit([stock=std::move(stock),day]() mutable {return consume(std::move(stock),day);})),bytes);
        reserved+=bytes;
    },options);
    while(!active.empty())drain();output.close();require(output.good()&&count==universe.size(),"Incomplete stock scope");
    fs::rename(path.string()+".partial",path);
    Json clock=Json::object();for(std::size_t i=0;i<3;++i)
        clock[tables[i]]={{"observed",counts[i][0]},{"late",counts[i][1]},{"unverified_clock",counts[i][2]}};
    const Json r={{"date",date},{"clock",clock},{"stock_count",count},{"finite",finite},{"nonzero",nonzero},
        {"stock_coverage",double(finite)/count},{"statuses",statuses},{"gateway",metrics.json()},
        {"feature_sha256",file_sha(path)},{"wall_seconds",std::chrono::duration<double>(std::chrono::steady_clock::now()-started).count()}};
    write_json(receipt,r);std::cout<<r.dump()<<std::endl;
}

void test() {
    std::vector<Event> events{
        {Kind::order,1,1,auction_start,100,10000,101,0,0,"B","L"},
        {Kind::order,2,1,auction_start+sec,50,10000,102,0,0,"S","L"},
        {Kind::trade,3,1,auction_match,50,10000,0,101,102,{},{}},
        {Kind::cancel,4,1,continuous_open,20,0,101,0,0,{},{}},
        {Kind::order,5,1,continuous_open+sec,10,10000,103,0,0,"S","L"},
        {Kind::trade,6,1,continuous_open+sec,10,10000,0,101,103,{},{}}};
    auto a=auction_withdrawal(events,0,true);
    require(a.denominator==50&&a.cancellation_buy==20&&a.cancellation_sell==0&&a.value==-.4,"Auction synthetic cancellation/execute separation");
    require(!std::isfinite(auction_withdrawal(events,0,false).value),"Missing arrival permitted");
    events.erase(events.begin()+3,events.end());require(!std::isfinite(auction_withdrawal(events,0,true).value),"No phase transition permitted");
    std::cout<<"auction fixture passed\n";
}
}
int main(int argc,char** argv) try {
    test();if(argc==1)return 0;
    require(argc==4||argc==5,"work calendar worker_count [first-day-only]");
    std::ifstream cgroup("/proc/self/cgroup");std::string scope;std::getline(cgroup,scope);
    require(scope.find("/guard-w7-micro-")!=scope.npos&&scope.ends_with(".scope"),"W7 micro guard required");
    const fs::path work(argv[1]), out=work/"auction";fs::create_directories(out);
    const int count=std::stoi(argv[3]);require(count>=1&&count<=12,"Invalid worker count");
    const Reader source;
    auto labels=source.control(std::string(label_root)+"collection.json","75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5");
    auto features=source.control(labels.at("feature_source").at("path"),labels.at("feature_source").at("sha256"));
    auto feature_days=daily_records(features.at("days"));
    auto workers=check(arrow::internal::ThreadPool::Make(count));
    const auto fetch=ds::doris_source(argv[2],2,{},ds::DorisTransport::text_fast);
    const bool probe=argc==5;
    if(probe)require(std::string(argv[4])=="first-day-only","Invalid probe mode");
    for(const auto& date:dates) {
        require(date>=oof_start&&date<=dev_end,"Date outside Development");
        auto f=source.parquet(feature_days.at(date).at("artifacts").at("features"));
        auto keys=project(*f,{"date","code"});
        std::set<std::string> codes;
        for(Row i=0;i<keys->num_rows();++i) {
            require(date_at(column(*keys,"date"),i)==date,"Universe date differs");
            require(codes.insert(stock_name(stock_code(string_at(column(*keys,"code"),i)))).second,"Duplicate stock");
        }
        require(codes.size()>=2500,"Incomplete signed universe");
        one_day(date,ds::Codes(codes.begin(),codes.end()),fetch,*workers,out);
        if(probe)break;
    }
    return 0;
} catch(const std::exception& e) {std::cerr<<e.what()<<std::endl;return 1;}
