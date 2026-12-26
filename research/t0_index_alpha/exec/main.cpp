#include "receipts.hpp"
#include "t0_stage0/reader.hpp"
#include <ext/stdio_filebuf.h>
#include <fcntl.h>
#include <iostream>
#include <openssl/evp.h>

namespace execution {
// Hash accepted pages inline. Each stream has one caller, even when SQL runs concurrently.
struct Source {
    const doris::ResearchGateway& gateway;
    std::unique_ptr<EVP_MD_CTX,decltype(&EVP_MD_CTX_free)> ctx{EVP_MD_CTX_new(),EVP_MD_CTX_free};
    explicit Source(const doris::ResearchGateway& g) : gateway(g) {
        require(ctx && EVP_DigestInit_ex(ctx.get(),EVP_sha256(),nullptr)==1,"digest init");
    }
    auto read(const Json& spec, doris::QueryMetrics& metrics) const {
        auto page = gateway.read(spec,metrics);
        if (!page.exceeded) {
            auto key = spec.dump();
            require(EVP_DigestUpdate(ctx.get(),key.data(),key.size())==1 &&
                    EVP_DigestUpdate(ctx.get(),page.bytes.get(),page.size)==1,"page hash");
        }
        return page;
    }
    std::string digest() const {
        unsigned char data[32];
        unsigned length{};
        require(EVP_DigestFinal_ex(ctx.get(),data,&length)==1 && length==32,"digest final");
        std::ostringstream out;
        for (auto x : data) out << std::hex << std::setw(2) << std::setfill('0') << unsigned(x);
        return out.str();
    }
};

void run(const std::string& day, const std::string& market, const std::string& path, bool fixture) {
    std::vector<Stock> stocks;
    std::vector<Inputs> requests;
    read_requests(std::cin,day,market,fixture,stocks,requests);
    const bool sh = market == "XSHG";
    const int fd = ::open(path.c_str(),O_WRONLY|O_CREAT|O_EXCL,0600);
    require(fd >= 0,"output must be a new file");
    __gnu_cxx::stdio_filebuf<char> file(fd,std::ios::out);
    std::ostream os(&file);
    os.exceptions(std::ios::badbit | std::ios::failbit);
    write_header(os);
    const doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",2);
    Source snapshots(gateway), prints(gateway);
    Metrics snap, tick;
    auto started = Time::now();
    std::map<std::string,Counts> audit;
    double compute = 0;
    for (size_t base = 0; base < stocks.size();) {
        auto pool = Pool(stocks).subspan(base);
        const auto n = std::min(width(pool,"snapshot"),width(pool,"trade"));
        pool = pool.first(n);
        std::vector<std::vector<Snapshot>> books(n);
        std::vector<std::vector<Event>> trades(n);
        auto f = std::async(std::launch::async,[&] {
            load<Snapshot>(snapshots,day,"snapshot",pool,books,snap,4,am_open_ns/sec,pm_auction_ns/sec);
        });
        load<Event>(prints,day,"trade",pool,trades,tick,4,am_open_ns/sec,pm_auction_ns/sec);
        f.get();
        auto t = Time::now();
        for (size_t j = 0; j < n; ++j) {
            Tape tape(std::move(books[j]),std::move(trades[j]),sh);
            process(os,pool[j],requests[base+j],tape,audit[pool[j].group],day,market,fixture);
        }
        compute += elapsed(t);
        base += n;
        if (base == n || base % 250 < n)
            std::cerr << day << ' ' << market << ' ' << base << '/' << stocks.size()
                      << " elapsed=" << elapsed(started) << '\n';
    }
    os.flush();
    require(file.close()!=nullptr,"close failed");
    Json report = {{"date",day},{"market",market},{"boards",audit},
                   {"wall_s",elapsed(started)},{"compute_s",compute}};
    auto metrics = [](const Metrics& m) {
        return Json{{"queries",m.sql.query_count},{"bytes",m.sql.bytes_read},{"rows",m.retained},
                    {"parse_s",m.parse_s},{"splits",m.splits},{"max_bytes",m.sql.max_completed_query_bytes},
                    {"max_rows",m.sql.max_completed_query_rows},{"sql_wait_s",m.sql.sql_lock_wait_seconds}};
    };
    report["snapshot"] = metrics(snap);
    report["trade"] = metrics(tick);
    report["snapshot"]["sha256"] = snapshots.digest();
    report["trade"]["sha256"] = prints.digest();
    report["mode"] = fixture ? "fixture" : "frozen";
    std::cout << report.dump() << '\n';
}
}

int main(int argc, char** argv) try {
    t0::require(argc == 5 && (t0::View(argv[1]) == "--fixture" || t0::View(argv[1]) == "--frozen"),
                "usage: replay --fixture|--frozen DAY MARKET OUTPUT");
    execution::run(argv[2],argv[3],argv[4],t0::View(argv[1]) == "--fixture");
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
