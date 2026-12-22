#include "columns.hpp"
#include "reader.hpp"
#include <openssl/evp.h>
#include <atomic>
#include <filesystem>
#include <iostream>
#include <map>

namespace t0 {
namespace {
std::string digest(const void* data,std::size_t size) {
    unsigned char raw[32];
    unsigned length = 0;
    require(EVP_Digest(data,size,raw,&length,EVP_sha256(),nullptr) == 1 && length == sizeof(raw),
            "digest failure");
    static constexpr char hex[] = "0123456789abcdef";
    std::string result;
    for (auto c : raw) {
        result.push_back(hex[c >> 4]);
        result.push_back(hex[c & 15]);
    }
    return result;
}

std::vector<Stock> universe(const Json& payload,bool both) {
    std::vector<Stock> pool;
    for (const auto& item : payload.at("stocks")) {
        const auto code = item.at("code").get<std::string>();
        require(code.size()==6 && code.find_first_not_of("0123456789") == std::string::npos,
                "bad L1 key");
        std::string group;
        if (code.starts_with("60")) group = "XSHG.main";
        else if (code.starts_with("688")) group = "XSHG.star";
        else if (both && code.starts_with("00")) group = "XSHE.main";
        else if (both && code.starts_with("300")) group = "XSHE.chinext";
        else throw std::runtime_error("outside requested stock pool");
        const auto index = item.at("pool").get<std::string>();
        require(index=="csi300" || index=="csi500" || index=="csi1000" ||
                index=="csi2000" || index=="other", "unknown membership");
        require(item.at("trades").is_number_unsigned() && item.at("trades") <= UINT32_MAX,
                "invalid L1 trade count");
        pool.push_back({code,group+"."+index,item.at("trades").get<U>(),
                        decimal(item.at("up").get<std::string>()),decimal(item.at("down").get<std::string>()),
                        item.at("st").get<bool>()});
        require(pool.size()==1 || pool[pool.size()-2].code < code, "unsorted or duplicate stock");
    }
    require(!pool.empty(), "empty L1 pool");
    return pool;
}

struct Group {
    U stocks{}, observed{}, st{}, st_observed{}, l1_trades{};
    std::vector<U> sums;
    // R-time occupancy across stocks. A bit set at R belongs to only one
    // interval. The other clock metrics retain their original E-time bins.
    std::vector<bool> seconds, ten_ms;
    template<class SnapRow>
    void pulse(const std::vector<SnapRow>& rows) {
        constexpr U seconds_per_session = (close-start)/sec+1;
        if (seconds.empty()) {
            seconds.resize(seconds_per_session);
            ten_ms.resize(seconds_per_session*100);
        }
        static const auto schema = names<SnapshotStats>();
        static const auto offset = std::find(schema.begin(),schema.end(),"clock.pulse_rows")-schema.begin();
        for (const auto& x : rows) {
            if (x.r < x.e || x.r > close) continue;
            const auto i = (x.r-start)/sec;
            const auto j = (x.r-start)/(10*ms);
            auto* counters = sums.data()+bin(x.r)*schema.size()+offset;
            ++counters[0];
            counters[1] += !seconds[i];
            counters[2] += !ten_ms[j];
            seconds[i] = ten_ms[j] = true;
        }
    }
    void merge(const Stock& stock,bool present,const std::vector<U>& values) {
        if (sums.empty()) sums.resize(values.size());
        ++stocks;
        observed += present;
        st += stock.st;
        st_observed += stock.st && present;
        l1_trades += stock.trades;
        for (std::size_t i=0; i<sums.size(); ++i) {
            require(UINT64_MAX-sums[i] >= values[i], "group sum overflow");
            sums[i] += values[i];
        }
    }
};

Json telemetry(const Metrics& m) {
    const auto& q = m.sql;
    return {{"queries",q.query_count},{"raw_rows",q.read_rows},{"raw_bytes",q.bytes_read},
        {"max_rows",q.max_completed_query_rows},{"max_bytes",q.max_completed_query_bytes},
        {"first_byte_s",q.sql_first_byte_seconds},{"transfer_s",q.transfer_after_first_byte_seconds},
        {"lock_wait_s",q.sql_lock_wait_seconds},{"freeze_wait_s",q.trading_window_wait_seconds},
        {"dispatch_wait_s",q.dispatch_wait_seconds},{"drain_s",q.drain_seconds},
        {"retained",m.retained},{"discarded",q.read_rows-m.retained},{"max_stock_rows",m.max_stock_rows},
        {"splits",m.splits},{"parse_s",m.parse_s},{"reduce_s",m.reduce_s}};
}

template<class Row>
Json collect(const doris::ResearchGateway& gateway, const std::string& day, Pool pool, int threads, int sql_workers) {
    constexpr bool dual = std::is_same_v<Row,Snapshot>;
    const auto started = Time::now();
    std::vector<Pool> batches;
    for (auto todo=pool; !todo.empty();) {
        const auto n = width(todo, dual ? "snapshot_clock" : "trade");
        batches.push_back(todo.first(n));
        todo = todo.subspan(n);
    }
    std::vector<std::string> digests(pool.size());
    std::map<std::string,Group> groups;
    std::atomic_size_t next{};
    std::atomic_bool stopped{};
    std::mutex mutex;
    const auto lanes = std::max(1, std::min(sql_workers, threads));
    const auto workers = std::max(1, std::min(4, threads / lanes));
    auto run = [&] {
        Metrics m;
        try {
            while (!stopped.load()) {
                const auto k = next.fetch_add(1);
                if (k >= batches.size()) break;
                const auto stocks = batches[k];
                Buffers<SnapshotClock> clock_data(dual ? stocks.size() : 0);
                Buffers<SnapshotBook> book_data(dual ? stocks.size() : 0);
                Buffers<Event> event_data(dual ? 0 : stocks.size());
                auto fetch_generic = [&](auto& target, View table) {
                    using Elem = typename std::decay_t<decltype(target)>::value_type::value_type;
                    for (std::size_t offset=0; offset<stocks.size();) {
                        const auto n = width(stocks.subspan(offset),table);
                        load<Elem>(gateway,day,table,stocks.subspan(offset,n),
                                   std::span(target).subspan(offset,n),m,workers);
                        offset += n;
                    }
                };
                if constexpr (dual) {
                    fetch_generic(clock_data, "snapshot_clock");
                    fetch_generic(book_data, "snapshot_book_am");
                    fetch_generic(book_data, "snapshot_book_pm");
                } else {
                    fetch_generic(event_data, "order");
                    fetch_generic(event_data, "trade");
                    fetch_generic(event_data, "cancel");
                }
                const auto start_reduce = Time::now();
                std::atomic_size_t index{};
                auto reduce = [&] {
                    for (;;) {
                        const auto i = index.fetch_add(1);
                        if (i >= stocks.size()) return;
                        const auto& stock = stocks[i];
                        const bool present = dual ? !clock_data[i].empty() : !event_data[i].empty();
                        require(present || !stock.trades, "missing stock with L1 trades");
                        std::vector<U> flat;
                        if constexpr (dual) flat = flatten(snapshots_split(stock,clock_data[i],book_data[i]));
                        else flat = flatten(events(event_data[i]));
                        const auto pos = &stock - pool.data();
                        digests[pos] = digest(flat.data(),flat.size()*sizeof(U));
                        const std::lock_guard lock(mutex);
                        auto& group = groups[stock.group];
                        group.merge(stock,present,flat);
                        if constexpr (dual) group.pulse(clock_data[i]);
                    }
                };
                std::vector<std::future<void>> active;
                for (int j=1; j<workers; ++j) active.push_back(std::async(std::launch::async,reduce));
                reduce();
                for (auto& f : active) f.get();
                m.reduce_s += elapsed(start_reduce);
            }
        } catch (...) {
            stopped.store(true);
            throw;
        }
        return telemetry(m);
    };
    auto telemetry_rows = Json::array();
    std::vector<std::future<Json>> extra_lanes;
    for (int l=1; l<lanes; ++l) extra_lanes.push_back(std::async(std::launch::async, run));
    telemetry_rows.push_back(run());
    for (auto& f : extra_lanes) telemetry_rows.push_back(f.get());
    Json result;
    std::string joined;
    for (const auto& d : digests) {
        require(d.size()==64, "incomplete day");
        joined += d;
    }
    result["stock_vector_sha256"] = digest(joined.data(),joined.size());
    result["date"] = day;
    result["columns"] = dual ? names<SnapshotStats>() : names<EventStats>();
    result["latency_upper_ns"] = limits;
    result["q_yuan"] = tickets;
    for (I cutoff : cutoffs) result["cutoffs"].push_back(clock_text(cutoff/sec).substr(0,5));
    for (auto& [group,s] : groups)
        result["groups"][group] = {{"stocks",s.stocks},{"observed",s.observed},{"st",s.st},
            {"st_observed",s.st_observed},{"l1_trades",s.l1_trades},{"sums",std::move(s.sums)}};
    return {{"science",std::move(result)},{"telemetry",telemetry_rows},{"wall_s",elapsed(started)}};
}
} // namespace
} // namespace t0

int main(int argc,char** argv) {
    using namespace t0;
    try {
        require(argc == 2 || argc == 3, "usage: collector THREADS [PREPARED_MYSQL] < request.json");
        const auto threads = integer(argv[1]);
        require(threads==1 || threads==4 || threads==6 || threads==8 || threads==16, "invalid worker budget");
        const auto family = std::filesystem::path(argv[0]).filename();
        const bool dual = family == "collect_dual_snapshot_physics";
        require(dual || family == "collect_sse_intraday_workload", "unknown collector");
        const auto request = Json::parse(std::cin);
        const auto day = request.at("date").get<std::string>();
        validate_day(day);
        const auto stocks = universe(request,dual);
        const auto prepared = argc==3 ? std::filesystem::canonical(argv[2]).string() : std::string{};
        int sql_workers = threads==1 ? 1 : 2;
        if (const char* env_q = std::getenv("SIRUI_STAGE0_SQL_WORKERS"); env_q && *env_q && threads > 1) {
            sql_workers = static_cast<int>(integer(env_q));
            require(sql_workers >= 1 && sql_workers <= 3, "invalid SQL worker budget");
        }
        const doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",
                                            sql_workers,prepared);
        auto result = dual ? collect<Snapshot>(gateway,day,stocks,threads,sql_workers)
                           : collect<Event>(gateway,day,stocks,threads,sql_workers);
        std::cout << result.dump() << '\n';
        require(bool(std::cout), "failed writing aggregated receipt");
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "stage0: " << e.what() << '\n';
        return 1;
    }
}
