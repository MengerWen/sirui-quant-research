// 在同一翻译单元核验原始导出路径，避免复制盘口筛选逻辑。
#define ACCOUNT_FIXTURE
#define main account_fixture_main
#include "account_feed.cpp"
#undef main

// 将同一组投影送入原签收协议，四个板块分别覆盖早段和末段异常。
void signed_fixture(const std::string& day) {
    using namespace assumed;
    I r=0, available=0, comparisons=0, count=0;
    auto stocks=read_roster(day,true,r,available);
    Json report={{"day",day},{"mode","synthetic"},{"source","synthetic"},
                 {"start_ns",am_open_ns},{"end_exclusive_ns",stop},
                 {"queries",0},{"max_rows",0},{"max_bytes",0}};
    I peak=0;
    for (bool post:{false,true}) {
        Output out;
        for (I d:decisions) for (const auto& stock:stocks) {
            auto a=sample(anchor-16*sec,1), b=sample(anchor-9*sec,2), last=sample(anchor-sec,3);
            last.levels[1][0].qty=100*scale;
            auto other=stock.code[0]=='6' ? last : b;
            if (stock.code.starts_with("30") || stock.code.starts_with("68"))
                other.levels[0][0].qty+=scale;
            std::vector<Snapshot> frames{a,b,last,other,sample(anchor+latency,4),
                                        sample(exit_decision-sec,5),sample(stop,6)};
            Tape tape(frames,{},stock.code[0]=='6');
            auto row=project(tape,day,stock.code,d,post);
            if (!post && d==anchor) {
                ClockStats stats;
                stats.observe(frames);
                stats.accepted(tape);
                report["clock_by_board"][stock.code.substr(0,2)]=stats.json();
                count+=stats.rows;
                peak=std::max(peak,stats.rows);
            }
            frames.push_back(sample(stop+sec,7));
            require(row==project(Tape(frames,{},stock.code[0]=='6'),day,stock.code,d,post),
                    "prefix mismatch");
            ++comparisons;
            out.send(row.dump()+"\n");
        }
        auto sha=out.digest();
        std::cout<<"END "<<sha<<std::endl;
        std::string ack;
        require(bool(std::cin>>ack) && ack==sha,"signature");
    }
    report["rows"]=count;
    report["max_stock_rows"]=peak;
    report["prefix_comparisons"]=comparisons;
    std::cout<<report.dump()<<std::endl;
}

int main(int argc,char** argv) {
    if (argc==3 && std::string_view(argv[2])=="synthetic") {
        signed_fixture(argv[1]);
        return 0;
    }
    using namespace assumed;
    Json cases;
    auto a=sample(anchor-16*sec,1), b=sample(anchor-9*sec,2), last=sample(anchor-sec,3);
    last.levels[1][0].qty=100*scale;
    auto early=b, late=last;
    early.levels[0][0].qty+=scale;
    late.levels[1][0].qty+=scale;
    auto capture=[&](View name,std::vector<Snapshot> rows) {
        Tape tape(std::move(rows),{},false);
        cases[name]=project(tape,"2024-09-25","000001",anchor,false);
    };
    capture("clean",{a,b,last});
    capture("early_same",{a,b,b,last});
    capture("early_conflict",{a,b,early,last});
    capture("last_same",{a,b,last,last});
    capture("last_conflict",{a,b,last,late});
    capture("reverse_conflict",{a,b,late,last});
    capture("future",{a,b,b,last,sample(anchor-sec+1,4)});
    auto stale=last;
    stale.e=b.e;
    capture("stale_event",{a,b,stale});
    auto one=last;
    one.levels[0][0]={0,0};
    capture("bid_only",{a,b,one});
    one=last;
    one.levels[1][0]={0,0};
    capture("ask_only",{a,b,one});
    std::cout<<cases.dump()<<'\n';
}
