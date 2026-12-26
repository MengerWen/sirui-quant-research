// The page cap comes from the pinned exec relay_page object via --wrap.
#include "doris_research_page.hpp"
#include <iostream>
#include <set>
#include <unistd.h>

extern "C" const char* doris_select(const char*, std::size_t, int*) noexcept;

static void check(bool ok) {
    if (!ok) throw std::runtime_error("scope");
}

static std::string render(const doris::Json& spec) {
    const auto in = spec.dump();
    int status = 0;
    auto value = doris_select(in.data(), in.size(), &status);
    return status || !value ? "" : value;
}

int main(int argc, char** argv) try {
    check(argc == 5 && !isatty(STDOUT_FILENO));
    const std::string day(argv[1]), code(argv[2]), leg(argv[3]), mode(argv[4]);
    check(std::set<std::string>{"2024-12-16","2024-12-17","2024-12-20","2024-12-25"}.contains(day));
    check(code.size() == 6 && code.find_first_not_of("0123456789") == std::string::npos &&
          (code.starts_with("00") || code.starts_with("30")));
    check(leg == "entry" || leg == "exit");
    std::vector<std::string> cols{"code","data_time","source_receive_time","source_time_basis"};
    for (auto s : {"ask","bid"}) for (auto k : {"price","qty"}) for (int i=1;i<=10;++i)
        cols.push_back(std::string(s)+"_"+k+"_"+std::to_string(i));
    using doris::Json;
    Json iv = {{"start_inclusive",day+(leg=="entry"?" 09:34:59":" 11:19:54")},
               {"end_exclusive",day+(leg=="entry"?" 09:35:05":" 11:20:00")}};
    Json spec = {{"date",day},{"table","snapshot"},{"columns",cols},
                 {"codes",{code}},{"code_range",{code,code}},
                 {"data_time_intervals",Json::array({iv})}};
    if (mode=="capability") {
        spec["codes"]={"000001","000003"};
        spec.erase("code_range");
        check(render(spec).empty());
        spec["code_range"]={"000001","000003"};
        const auto test=render(spec);
        check(!test.empty() && test.find("000002")==std::string::npos);
        std::cout << test;
        return 0;
    }
    const auto plan=render(spec);
    check(!plan.empty());
    if (mode=="plan") { std::cout << plan; return 0; }
    check(mode=="page" && !isatty(STDIN_FILENO));
    std::string approved(std::istreambuf_iterator<char>(std::cin), {});
    check(approved==plan);
    doris::ResearchGateway gateway("lv2_snapshot_workspace/src/trading_holidays.json",1);
    doris::QueryMetrics stats;
    auto page=gateway.read(spec,stats);
    check(!page.exceeded && stats.query_count==1 && stats.read_rows<=50000 &&
          page.size==stats.bytes_read && page.size<4194304);
    std::cout << Json{{"bytes",page.size},{"rows",stats.read_rows},{"queries",stats.query_count},
                      {"wait_s",stats.sql_lock_wait_seconds},{"drain_s",stats.drain_seconds}}.dump()
              << '\n' << page.view();
    return 0;
} catch (...) { return 1; }
