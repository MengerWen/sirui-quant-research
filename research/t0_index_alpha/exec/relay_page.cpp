// One bounded page. Render and offline validation have no database dependency.
#include "doris_research_page.hpp"
#include "replay.hpp"
#include <iostream>
#include <unistd.h>

struct PageRead;
extern "C" int __real_bounded_page_read(std::intptr_t, char*, std::size_t, std::size_t, PageRead*) noexcept;
extern "C" int __wrap_bounded_page_read(std::intptr_t fd, char* buf, std::size_t nb,
                                         std::size_t nr, PageRead* out) noexcept {
    return __real_bounded_page_read(fd, buf, std::min<std::size_t>(nb, 4194303),
                                    std::min<std::size_t>(nr, 50000), out);
}
extern "C" const char* doris_select(const char*, std::size_t, int*) noexcept;

namespace {
using namespace execution;
using doris::Json;
const std::string day = "2024-09-27";

Json project(View raw, I d, bool shanghai) {
    std::vector<Snapshot> rows;
    I reverse = 0, unknown = 0, late = 0, unofficial = 0;
    require(raw.size() < 4194304, "bytes");
    while (!raw.empty()) {
        auto end = raw.find('\n');
        require(end != View::npos && rows.size() < 50000, "incomplete page");
        auto line = raw.substr(0, end);
        raw.remove_prefix(end+1);
        std::array<View,43> cells;
        for (size_t i = 0; i < cells.size(); ++i) {
            auto j = line.find('\t');
            require((j == View::npos) == (i == 42), "projection");
            cells[i] = line.substr(0,j);
            if (i < 42) line.remove_prefix(j+1);
        }
        Snapshot b;
        b.e = timestamp(cells[0], day);
        b.r = timestamp(cells[1], day, true);
        b.official = cells[2] == "OFFICIAL_MDDATE_MDTIME";
        require(d <= b.e && b.e < d+6*sec, "event outside page");
        unofficial += !b.official;
        unknown += b.r == missing || b.r == 0;
        reverse += b.r > 0 && b.r <= b.e;
        late += b.r > d+6*sec;
        for (int s : {0,1}) for (int k=0; k<10; ++k) {
            int i = 3+20*s+k;
            b.levels[s][k] = {decimal(cells[i]), decimal(cells[i+10])};
        }
        rows.push_back(b);
    }
    Json result = {{"rows",rows.size()}, {"missing_r",unknown}, {"reverse",reverse},
                   {"unofficial",unofficial}, {"late",late}, {"reason","no_frame"}};
    Tape tape(std::move(rows), {}, shanghai);
    auto hit = tape.arrival(d);
    if (unknown) result["reason"] = "unknown_clock";
    else if (!hit && reverse) result["reason"] = "clock_invalid";
    else if (hit) {
        result["reason"] = hit->status(d);
        result["e"] = hit->e;
        result["r"] = hit->r;
        if (hit->status(d) != "ok") return result;
        auto& book = tape.books.at(hit->index);
        for (int s : {0,1}) {
            Json levels = Json::array();
            I last = 0;
            for (auto l : book.levels[s]) {
                if (l.price || l.qty) {
                    if (!valid(l) || l.price/10000 > 10000000 ||
                        (last && (s ? last <= l.price : last >= l.price))) {
                        result["reason"] = "invalid_depth";
                        return result;
                    }
                    last = l.price;
                }
                levels.push_back({l.price/10000,l.qty/scale});
            }
            result[s ? "bid" : "ask"] = levels;
        }
    }
    return result;
}
}

int main(int argc, char** argv) try {
    require(argc == 4 && !isatty(STDOUT_FILENO), "args");
    std::string code(argv[1]), mode(argv[3]);
    I d = integer(argv[2]);
    require(code.size()==6 && (code.starts_with("60") || code.starts_with("68") ||
            code.starts_with("00") || code.starts_with("30")), "A share");
    require(d >= 46800*sec && d < 53814*sec && d%sec == 0, "session");
    std::vector<std::string> cols{"data_time","source_receive_time","source_time_basis"};
    for (auto s : {"ask","bid"}) for (auto k : {"price","qty"}) for (int n=1;n<=10;n++)
        cols.push_back(std::string(s)+"_"+k+"_"+std::to_string(n));
    // D<E<R<=D+6 implies E<D+6. R at the upper endpoint remains eligible.
    Json iv = {{"start_inclusive",day+" "+clock_text(d/sec)},
               {"end_exclusive",day+" "+clock_text(d/sec+6)}};
    Json spec = {{"date",day},{"table","snapshot"},{"columns",cols},{"codes",{code}},
                 {"code_range",{code,code}},{"data_time_intervals",Json::array({iv})}};
    auto input = spec.dump();
    int status = 0;
    auto rendered = doris_select(input.data(), input.size(), &status);
    require(!status && rendered, "spec");
    if (mode=="plan") { std::cout<<rendered; return 0; }
    if (mode=="offline") {
        std::string raw(std::istreambuf_iterator<char>(std::cin), {});
        std::cout<<project(raw,d,code.front()=='6').dump();
        return 0;
    }
    require(mode=="page" && !isatty(STDIN_FILENO), "mode");
    std::string approved(std::istreambuf_iterator<char>(std::cin), {});
    require(approved==rendered, "plan changed");
    doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",1);
    doris::QueryMetrics m;
    auto page = gateway.read(spec,m);
    require(!page.exceeded && m.query_count==1 && m.read_rows<=50000 &&
            page.size==m.bytes_read && page.size<4194304, "page");
    std::cout << Json{{"bytes",page.size},{"rows",m.read_rows},{"queries",m.query_count},
                      {"wait_s",m.sql_lock_wait_seconds},{"drain_s",m.drain_seconds}}.dump()
              << '\n' << page.view();
    return 0;
} catch (const std::exception&) { std::cerr<<"page validation failed\n"; return 1; }
