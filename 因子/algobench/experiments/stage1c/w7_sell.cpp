#include "n2_selection.hpp"

// W7: only the signed Development calendar; no reference prediction bundle or
// annual added-factor shards are opened. The 344-column fallback is identical
// in both arms. Daily quote windows are checked independently of the legacy
// label's synthetic limit-price substitution.
namespace {
using namespace stage1c;
using namespace stage1c::n2;

struct Quote {
    double bid = missing, ask = missing;
    bool bid_real = false, ask_real = false;
};

void load_reverse(const InputData& input, MatrixDay& item) {
    auto& day = item.day;
    require(day.date >= start && day.date <= dev_end, "Window read beyond Dev");
    auto file = input.source.parquet(input.label_days.at(day.date).at("artifacts").at("windows"));
    auto table = project(*file, {"date", "code", "window", "bid_mean", "ask_mean",
        "bid_qty_mean", "ask_qty_mean", "no_bid_seconds", "no_ask_seconds", "uncovered_seconds",
        "crossed_count", "missing_quote", "start_search_complete"});
    auto col = [&](const char* name) -> const arrow::Array& {return column(*table, name);};
    std::map<int, std::map<std::string, Quote>> quotes;
    for (Row i=0; i<table->num_rows(); ++i) {
        require(date_at(col("date"),i)==day.date, "Window date differs");
        const auto code=stock_code(string_at(col("code"),i));
        const auto name=string_at(col("window"),i);
        const auto bid=number(col("bid_mean"),i), ask=number(col("ask_mean"),i);
        const bool complete=!flag(col("missing_quote"),i) && flag(col("start_search_complete"),i) &&
            number(col("uncovered_seconds"),i)==0 && number(col("crossed_count"),i)==0;
        const bool real_bid=complete && std::isfinite(bid) && bid>0 &&
            number(col("bid_qty_mean"),i)>0 && number(col("no_bid_seconds"),i)==0;
        const bool real_ask=complete && std::isfinite(ask) && ask>0 &&
            number(col("ask_qty_mean"),i)>0 && number(col("no_ask_seconds"),i)==0;
        require(quotes[code].emplace(name, Quote{bid,ask,real_bid,real_ask}).second,"Duplicate quote key");
    }
    for (auto& stock: day.stocks) {
        for (int h=0;h<2;++h) {
            auto& sell=stock.reverse_labels[h];
            const auto& buy=stock.labels[h];
            sell.eligible=buy.eligible; // Same inference population; do not use future fills to rank.
            if (!sell.eligible) continue;
            const auto it=quotes.find(stock.code);
            require(it!=quotes.end(),"Eligible stock has no window rows");
            const auto& entry=it->second.at("entry");
            const auto& exit=it->second.at(horizons[h]);
            sell.no_long=!entry.bid_real;
            // Training maximizes reverse return on entry-sale proceeds. No
            // vacant-side limit-price marks and no requirement for the unused side.
            if (entry.bid_real && exit.ask_real) sell.raw=1.-exit.ask/entry.bid;
        }
    }
}

constexpr std::array<int,3> buckets{10,20,50};
Json reverse_picks(const Day& day,int h,const std::vector<double>& score,bool old) {
    std::vector<std::size_t> order;
    for(std::size_t i=0;i<day.stocks.size();++i)
        if(day.stocks[i].labels[h].eligible && std::isfinite(score[i])) order.push_back(i);
    std::sort(order.begin(), order.end(), [&](auto a, auto b) {
        if(score[a]==score[b]) return day.stocks[a].code<day.stocks[b].code;
        return old ? score[a]<score[b] : score[a]>score[b];
    });
    Json out=Json::array();
    for(const int width:buckets) {
        const auto n=(width*order.size()+999)/1000;
        std::vector<double> net;
        std::size_t entered=0;
        for(std::size_t j=0;j<n;++j) {
            const auto& label=day.stocks[order[j]].reverse_labels[h];
            if(!label.no_long) ++entered;
            if(std::isfinite(label.raw)) net.push_back(label.raw*10000-fee_bp);
        }
        out.push_back({{"permille",width},{"ranked",order.size()},{"selected",n},
            {"entered",entered},{"paired",net.size()},{"net_bp",mean(net)}});
    }
    return out;
}

Json fold(const std::vector<MatrixDay>& matrix,const Window& f,int h,
          const std::vector<std::size_t>& chosen,const std::vector<const Json*>& members,int workers) {
    const auto [buy,buyfit]=fit_arm(matrix,h,f.first,f.last,chosen,{},members,workers);
    const auto [sell,sellfit]=fit_arm(matrix,h,f.first,f.last,chosen,{},members,workers,{},nullptr,nullptr,true);
    Json daily=Json::array();
    for(std::size_t i=f.first;i<f.last;++i) {
        const auto& day=matrix[i].day;
        auto a=orthogonalize(day,buy[i-f.first],1), b=orthogonalize(day,sell[i-f.first],1);
        for(std::size_t j=0;j<a.size();++j)
            require(std::isfinite(a[j])==std::isfinite(b[j]),"Ranking population differs");
        daily.push_back({{"date",day.date},{"old_buy_bottom",reverse_picks(day,h,a,true)},
                         {"new_sell_top",reverse_picks(day,h,b,false)}});
    }
    return {{"month",f.name},{"first",matrix[f.first].day.date},{"last",matrix[f.last-1].day.date},
        {"old_fit",buyfit},{"new_fit",sellfit},{"daily",daily}};
}

Json aggregate(const Json& daily) {
    require(daily.size()==308,"Incomplete Development OOF");
    Json out=Json::array();
    for(std::size_t k=0;k<buckets.size();++k) {
        std::vector<double> a,b,d;
        std::array<std::int64_t,2> selected{},paired{},entered{};
        for(const auto& day:daily) {
            const auto& old=day.at("old_buy_bottom").at(k);
            const auto& sell=day.at("new_sell_top").at(k);
            require(old.at("selected")==sell.at("selected") && old.at("ranked")==sell.at("ranked"),"Selection denominators differ");
            const auto val=[](const Json& row) {return row.at("net_bp").is_null()?missing:row.at("net_bp").get<double>();};
            const double av=val(old),bv=val(sell);
            a.push_back(av); b.push_back(bv);
            d.push_back(std::isfinite(av)&&std::isfinite(bv)?bv-av:missing);
            for(int j=0;j<2;++j) {
                const auto& row=j?sell:old;
                selected[j]+=row.at("selected").get<int>(); paired[j]+=row.at("paired").get<int>();
                entered[j]+=row.at("entered").get<int>();
            }
        }
        std::vector<double> common_a,common_b;
        for(std::size_t i=0;i<d.size();++i) {
            common_a.push_back(std::isfinite(d[i])?a[i]:missing);
            common_b.push_back(std::isfinite(d[i])?b[i]:missing);
        }
        out.push_back({{"permille",buckets[k]}, {"old_buy_bottom_net_bp",estimate(hac(a))},
            {"new_sell_top_net_bp",estimate(hac(b))},{"common_days_old",estimate(hac(common_a))},
            {"common_days_new",estimate(hac(common_b))},{"paired_delta_net_bp",estimate(hac(d))},
            {"old_selected",selected[0]},{"new_selected",selected[1]},
            {"old_entered",entered[0]},{"new_entered",entered[1]},
            {"old_paired",paired[0]},{"new_paired",paired[1]},
            {"old_pair_coverage",double(paired[0])/selected[0]}, {"new_pair_coverage",double(paired[1])/selected[1]}});
    }
    return out;
}

void run(const fs::path& work,int workers,const std::string& identity) {
    InputData input(work,false,"in/dev-contract.json");
    const auto freeze=input.source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
    auto matrix=load_matrix(input,{},start,dev_end,workers);
    require(matrix.size()==425 && matrix[117].day.date==oof_start && matrix.back().day.date==dev_end,"Dev calendar mismatch");
    require(input.base_cols.size()==344,"Wrong feature width");
    t2::parallel_work(matrix.size(),workers,[&](std::size_t i){load_reverse(input,matrix[i]);});
    std::vector<Day> days;
    for(const auto& m:matrix) days.push_back(m.day);
    const auto folds=months(days,117,days.size());
    std::vector<std::size_t> chosen(344); std::iota(chosen.begin(),chosen.end(),0);
    Json result={{"schema","w7-sell-dev-only-v1"},{"identity",identity},{"base_width",344},
        {"initialization_days",117},{"dev_oof_days",308},{"old_label","signed buy-side raw_return"},
        {"new_label","1 - real exit ask / real entry bid"},
        {"evaluation","same-day paired means, fixed 6.8 bp, strictly real entry bid and exit ask, signed windows"},
        {"industry_cutoff","previous signed trading day"},{"industry_dates",input.industry_dates},
        {"w7_seen_stress_touched",false},{"data_blind_months_opened",0},{"runs",Json::object()}};
    for(int h=0;h<2;++h) {
        const auto members=t2::members_for(freeze,h);
        const auto path=work/"out"/horizons[h];fs::create_directories(path);
        Json daily=Json::array(), receipts=Json::array();
        for(std::size_t k=0;k<folds.size();) {
            const auto n=std::min<std::size_t>(workers>=16?2:1,folds.size()-k);
            t2::parallel_work(n,static_cast<int>(n),[&](std::size_t j){
                const auto& f=folds[k+j]; const auto p=path/(f.name+".json");
                if(!fs::exists(p)) {
                    auto r=fold(matrix,f,h,chosen,members,workers/static_cast<int>(n));
                    r["identity"]=identity; write_json(p,r);
                }
            });
            for(std::size_t j=0;j<n;++j) {
                const auto& f=folds[k+j];auto r=local_json(path/(f.name+".json"));
                require(r.at("identity")==identity&&r.at("first")==days[f.first].date&&r.at("last")==days[f.last-1].date,"Checkpoint differs");
                for(const auto& day:r.at("daily")) daily.push_back(day);
                r.erase("daily"); receipts.push_back(r);
                std::cout<<Json({{"stage","fold_done"},{"horizon",horizons[h]},{"month",f.name},
                  {"buy_s",r.at("old_fit").at("wall_s")},{"sell_s",r.at("new_fit").at("wall_s")},
                  {"fit_rows_old",r.at("old_fit").at("fit_rows")},{"fit_rows_new",r.at("new_fit").at("fit_rows")}}).dump()<<std::endl;
            }
            k+=n;
        }
        result["runs"][horizons[h]]={{"metrics",aggregate(daily)},{"folds",receipts},{"daily",daily}};
        write_json(work/"out"/"sell-results.json",result);
    }
    // Predeclared primary contrast: close 1%, the branch that triggered W7.
    result["sell_side_label_model_beats_buy_bottom"]=result.at("runs").at("close").at("metrics").at(0).at("paired_delta_net_bp").at("mean").get<double>()>0;
    write_json(work/"out"/"sell-results.json",result);
}
}

int main(int argc,char** argv) {
    try {
        require(argc==5,"mode work workers identity");
        const fs::path path(argv[2]); const int workers=std::stoi(argv[3]);
        require(workers>=1&&workers<=16,"Invalid workers");
        lgb_check(LGBM_SetMaxThreads(1));
        if(std::string(argv[1])=="smoke") {
            Reader source;auto f=source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
            t2::smoke_parameters(f,344,1.);
        } else {
            require(std::string(argv[1])=="dev","Only Dev model allowed");
            run(path,workers,argv[4]);
        }
        return 0;
    } catch(const std::exception& e) {std::cerr<<e.what()<<std::endl;return 1;}
}
