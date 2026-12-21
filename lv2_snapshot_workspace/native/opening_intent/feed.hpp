#pragma once
#include "selection.hpp"
#include "../doris_research_page.hpp"
#include "../t0_intent_probe/execution.hpp"
#include <charconv>
#include <future>

namespace opening {
using doris::Json;
using intent::Book;
using intent::Trade;
using intent::Fill;
struct Feed {
    std::vector<Book> books;
    std::vector<Trade> trades;
    std::map<int,int64_t> arrival;
};
using Tapes=std::map<string,Feed>;
struct Audit {
    doris::QueryMetrics sql;
    string hashes;
    int eligible{}, same_day{}, explicit_zone{}, naive{}, capture{}, timely{}, official{}, splits{};
    int64_t max_lag_us{};
    Json result() const {
        return {{"queries",sql.query_count},{"rows",sql.read_rows},{"bytes",sql.bytes_read},
            {"max_rows",sql.max_completed_query_rows},{"max_bytes",sql.max_completed_query_bytes},
            {"splits",splits},{"input_sha256",digest(hashes)},{"query_seconds",sql.drain_seconds},
            {"candidate_rows",eligible},{"verified_basis",official},{"valid_receipt",same_day},
            {"explicit_zone",explicit_zone},{"naive",naive},{"same_day_capture",capture},
            {"within_5s",timely},{"max_lag_us",max_lag_us}};
    }
};

template<class T> T number(string_view v) {
    T x{};
    auto end=v.data()+v.size();
    auto r=std::from_chars(v.data(),end,x);
    check(r.ec==std::errc{} && r.ptr==end && std::isfinite(x),"numeric format");
    return x;
}
inline double value(string_view v) {
    return v.empty() || v=="NULL" || v=="\\N" ? -1 : number<double>(v);
}
inline int64_t clock_us(string_view v,const string& d) {
    if (v.size()<19 || v.substr(0,10)!=d || v[13]!=':' || v[16]!=':') return -1;
    const int sec=number<int>(v.substr(11,2))*3600 + number<int>(v.substr(14,2))*60 + number<int>(v.substr(17,2));
    int64_t us=sec*1000000LL;
    if (v.size()>19 && v[19]=='.') {
        int weight=100000;
        for (char c:v.substr(20)) {
            if (c<'0'||c>'9') break;
            us+=(c-'0')*weight;
            weight/=10;
        }
    }
    return us;
}

// Capture epochs from a different day are backfills. Treat unzoned source
// stamps as a separate Beijing-time sensitivity and report their prevalence.
inline int64_t received(string_view src,string_view cap,const string& d,int64_t base,
                        int64_t event,Audit& audit) {
    auto acceptable=[&](int64_t t){return t>event && t<86400000000LL;};
    int64_t t=-1;
    if (cap!="NULL" && cap!="\\N" && !cap.empty()) {
        auto raw=number<int64_t>(cap);
        if (raw>0 && raw>=base-28800000000LL && raw<base+57600000000LL) t=raw-base+28800000000LL;
    }
    if (acceptable(t)) ++audit.capture;
    else {
        t=clock_us(src,d);
        if (t<0) return -1;
        bool zoned=false;
        if (src.ends_with("Z")) { t+=28800000000LL; zoned=true; }
        else if (auto k=src.find_first_of("+-",19); k!=string_view::npos) {
            const auto z=src.substr(k+1);
            check(z.size()==5 || z.size()==4,"source zone");
            int offset=number<int>(z.substr(0,2))*60+number<int>(z.substr(z.size()-2));
            t+=(480-(src[k]=='+' ? offset : -offset))*60000000LL;
            zoned=true;
        }
        if (!acceptable(t)) return -1;
        if (zoned) ++audit.explicit_zone; else ++audit.naive;
    }
    ++audit.same_day;
    audit.timely+=t-event<=5000000;
    audit.max_lag_us=std::max(audit.max_lag_us,t-event);
    return t;
}

inline Json request(const string& d,const std::vector<string>& codes,bool book,bool split=false) {
    check(!split || book,"clock split needs only snapshots");
    std::vector<string> cols{"code","data_time","price","qty","side"};
    Json windows=Json::array();
    auto add=[&](string a,string b){
        windows.push_back({{"start_inclusive",d+" "+a},{"end_exclusive",d+" "+b}});
    };
    if (book) {
        cols={"code","source_event_time","source_receive_time","capture_received_utc_us","source_time_basis","last_price"};
        for (string s:{"bid","ask"}) for (string k:{"price","qty"}) for (int i=1;i<=5;++i)
            cols.push_back(s+"_"+k+"_"+std::to_string(i));
        for (string minute:{"32","33","35","36","38","39","47","48","50","51"}) {
            if (split && (minute=="38" || minute=="39")) continue;
            auto prev=std::to_string(std::stoi(minute)-1);
            add("09:"+prev+":50","09:"+minute+(split ? ":06" : ":15"));
        }
    } else add("09:32:00","09:39:09");
    return {{"table",book?"snapshot":"trade"},{"date",d},{"columns",cols},{"codes",codes},
            {"code_range",{codes.front(),codes.back()}},{"data_time_intervals",windows}};
}

inline void fetch(const doris::ResearchGateway& db,const string& d,const std::vector<string>& codes,
                  bool book,Tapes& tapes,Audit& a,bool split) {
    auto spec=request(d,codes,book,split);
    auto page=db.read(spec,a.sql);
    if (page.exceeded) {
        check(codes.size()>1,"single-security query cap");
        ++a.splits;
        auto mid=codes.begin()+codes.size()/2;
        fetch(db,d,{codes.begin(),mid},book,tapes,a,split);
        fetch(db,d,{mid,codes.end()},book,tapes,a,split);
        return;
    }
    a.hashes+=digest(spec.dump())+digest(page.view());
    auto input=page.view();
    const auto base=midnight(d)/1000;
    while (!input.empty()) {
        auto end=input.find('\n');
        auto row=input.substr(0,end);
        input.remove_prefix(end==string_view::npos?input.size():end+1);
        auto next=[&](){
            check(row.data()!=nullptr,"short feed row");
            auto j=row.find('\t');
            auto x=row.substr(0,j);
            row=j==string_view::npos ? string_view{} : row.substr(j+1);
            return x;
        };
        auto id=string(next());
        if (!std::binary_search(codes.begin(),codes.end(),id)) continue;
        ++a.eligible;
        auto& f=tapes[id];
        int64_t event=clock_us(next(),d);
        check(event>=0 && event%1000==0,"event precision");
        int ms=int(event/1000);
        if (!book) {
            double p=value(next()),q=value(next());
            bool sell=next()=="S";
            if (p>0 && q>0) f.trades.push_back({ms,p,q,sell});
        } else {
            auto src=next(),capture=next(),basis=next();
            a.official+=basis=="OFFICIAL_MDDATE_MDTIME";
            auto r=received(src,capture,d,base,event,a);
            auto [it,added]=f.arrival.emplace(ms,r);
            if (!added && r>0 && (it->second<0 || r<it->second)) it->second=r;
            Book b{ms,value(next())};
            for (auto* side:{&b.bids,&b.asks}) {
                for (auto& x:*side) x.price=value(next());
                for (auto& x:*side) x.shares=value(next());
            }
            f.books.push_back(b);
        }
        check(!row.data(),"unexpected feed column");
    }
}

// Keep the public ranges narrow even if the selected symbols are sparse.
inline Tapes load(const doris::ResearchGateway& db,const string& day,std::vector<string> ids,bool book,Audit& a,
                  bool split=false) {
    std::sort(ids.begin(),ids.end());
    Tapes tapes;
    for (size_t i=0;i<ids.size();) {
        size_t j=i+1;
        while (j<ids.size() && ids[j].substr(0,2)==ids[i].substr(0,2)
               && std::stoi(ids[j])-std::stoi(ids[i])<80) ++j;
        fetch(db,day,{ids.begin()+i,ids.begin()+j},book,tapes,a,split);
        i=j;
    }
    return tapes;
}

inline Json request_whole(const string& d, const std::vector<string>& codes, bool book) {
    if (book) return request(d, codes, true, true);
    std::vector<string> cols{"code", "data_time", "price", "qty", "side"};
    Json windows = Json::array();
    windows.push_back({{"start_inclusive", d + " 09:35:00"}, {"end_exclusive", d + " 09:38:06"}});
    return {{"table", "trade"}, {"date", d}, {"columns", cols}, {"codes", codes},
            {"code_range", {codes.front(), codes.back()}}, {"data_time_intervals", windows}};
}

inline void fetch_whole(const doris::ResearchGateway& db, const string& d, const std::vector<string>& codes,
                        bool book, Tapes& tapes, Audit& a) {
    auto spec = request_whole(d, codes, book);
    auto page = db.read(spec, a.sql);
    if (page.exceeded) {
        check(codes.size() > 1, "single-security query cap");
        ++a.splits;
        auto mid = codes.begin() + codes.size() / 2;
        fetch_whole(db, d, {codes.begin(), mid}, book, tapes, a);
        fetch_whole(db, d, {mid, codes.end()}, book, tapes, a);
        return;
    }
    a.hashes += digest(spec.dump()) + digest(page.view());
    auto input = page.view();
    const auto base = midnight(d) / 1000;
    while (!input.empty()) {
        auto end = input.find('\n');
        auto row = input.substr(0, end);
        input.remove_prefix(end == string_view::npos ? input.size() : end + 1);
        auto next = [&]() {
            check(row.data() != nullptr, "short feed row");
            auto j = row.find('\t');
            auto x = row.substr(0, j);
            row = j == string_view::npos ? string_view{} : row.substr(j + 1);
            return x;
        };
        auto id = string(next());
        if (!std::binary_search(codes.begin(), codes.end(), id)) continue;
        ++a.eligible;
        auto& f = tapes[id];
        int64_t event = clock_us(next(), d);
        check(event >= 0 && event % 1000 == 0, "event precision");
        int ms = int(event / 1000);
        if (!book) {
            double p = value(next()), q = value(next());
            bool sell = next() == "S";
            if (p > 0 && q > 0) f.trades.push_back({ms, p, q, sell});
        } else {
            auto src = next(), capture = next(), basis = next();
            a.official += basis == "OFFICIAL_MDDATE_MDTIME";
            auto r = received(src, capture, d, base, event, a);
            auto [it, added] = f.arrival.emplace(ms, r);
            if (!added && r > 0 && (it->second < 0 || r < it->second)) it->second = r;
            Book b{ms, value(next())};
            for (auto* side : {&b.bids, &b.asks}) {
                for (auto& x : *side) x.price = value(next());
                for (auto& x : *side) x.shares = value(next());
            }
            f.books.push_back(b);
        }
        check(!row.data(), "unexpected feed column");
    }
}

// Bounded code-range spans (<=512 codes per range, auto-split on 1M rows / 64 MiB).
inline Tapes load_whole(const doris::ResearchGateway& db, const string& day, std::vector<string> ids,
                        bool book, Audit& a) {
    std::sort(ids.begin(), ids.end());
    ids.erase(std::unique(ids.begin(), ids.end()), ids.end());
    const int max_span = book ? 512 : 200;
    Tapes tapes;
    for (size_t i = 0; i < ids.size();) {
        size_t j = i + 1;
        while (j < ids.size() && ids[j].substr(0, 2) == ids[i].substr(0, 2)
               && std::stoi(ids[j]) - std::stoi(ids[i]) < max_span) ++j;
        fetch_whole(db, day, {ids.begin() + i, ids.begin() + j}, book, tapes, a);
        i = j;
    }
    return tapes;
}
} // namespace opening
