#include "n2_selection.hpp"
#include "w7_quotes.hpp"

// W7: only Development day keys and labels. The primary 344-column comparison
// refits both arms; the optional exact 378-column comparison reuses a physically
// Dev-only projection of the signed old G2 scores after first-fold refit parity.
namespace {
using namespace stage1c;
using namespace stage1c::n2;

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
          const std::vector<std::size_t>& chosen,const std::vector<FeatureSpec>& cols,
          const std::vector<const Json*>& members,int workers,const Scores* signed_old=nullptr) {
    Scores buy;Json buyfit;
    if(signed_old) {
        buy.assign(signed_old->begin()+f.first-117,signed_old->begin()+f.last-117);
        buyfit={{"reused_signed_oof",true},{"wall_s",0.0},{"fit_rows",nullptr},{"last_training_day",matrix[f.first-1].day.date}};
    } else std::tie(buy,buyfit)=fit_arm(matrix,h,f.first,f.last,chosen,cols,members,workers);
    const auto [sell,sellfit]=fit_arm(matrix,h,f.first,f.last,chosen,cols,members,workers,{},nullptr,nullptr,true);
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

void run(const fs::path& work,int workers,const std::string& identity,bool exact378=false) {
    InputData input(work,false,exact378?"in/auction-contract.json":"in/dev-contract.json");
    const auto freeze=input.source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
    const auto cols=exact378?signed_columns(input,input.spec.at("n2").at("groups").at("G2").get<std::vector<std::string>>()):std::vector<FeatureSpec>{};
    const std::size_t feature_count=344+cols.size();
    require(feature_count==(exact378?378:344),"Wrong model feature width");
    auto matrix=load_matrix(input,cols,start,dev_end,workers);
    require(matrix.size()==425 && matrix[117].day.date==oof_start && matrix.back().day.date==dev_end,"Dev calendar mismatch");
    require(input.base_cols.size()==344,"Wrong feature width");
    t2::parallel_work(matrix.size(),workers,[&](std::size_t i){w7::load_real_labels(input,matrix[i]);});
    std::vector<Day> days;
    for(const auto& m:matrix) days.push_back(m.day);
    const auto folds=months(days,117,days.size());
    std::vector<std::size_t> chosen(feature_count); std::iota(chosen.begin(),chosen.end(),0);
    Json result={{"schema","w7-sell-dev-only-v1"},{"identity",identity},{"base_width",feature_count},
        {"initialization_days",117},{"dev_oof_days",308},{"old_label","signed buy-side raw_return"},
        {"new_label","1 - real exit ask / real entry bid"},
        {"evaluation","same-day paired means, fixed 6.8 bp, strictly real entry bid and exit ask, signed windows"},
        {"industry_cutoff","previous signed trading day"},{"industry_dates",input.industry_dates},
        {"w7_seen_stress_touched",false},{"data_blind_months_opened",0},{"signed_old_g2_reused",exact378},{"runs",Json::object()}};
    const auto output=work/"out"/(exact378?"sell-378-results.json":"sell-results.json");
    if(exact378)t2::smoke_parameters(freeze,static_cast<int>(feature_count),1.,categories_for(chosen,cols));
    for(int h=0;h<2;++h) {
        const auto members=t2::members_for(freeze,h);
        const auto path=work/"out"/(exact378?std::string("sell-378-")+horizons[h]:horizons[h]);fs::create_directories(path);
        Scores signed_old;
        if(exact378) {
            const auto rec=local_json(work/"in"/"dev-g2-receipt.json").at(horizons[h]);
            require(rec.at("days")==308&&rec.at("first")==oof_start&&rec.at("last")==dev_end,"Wrong signed G2 subset");
            auto reader=Reader::parquet(work/"in"/rec.at("file").get<std::string>(),rec);
            auto table=project(*reader,{"date","code","score"});
            ScoreLookup lookup(days,117,days.size(),false);lookup.add(*table,"old","score");signed_old=lookup.scores("old");
            for(std::size_t t=117;t<days.size();++t)for(std::size_t i=0;i<days[t].stocks.size();++i)
                require(std::isfinite(signed_old[t-117][i])==days[t].stocks[i].labels[h].eligible,"Signed G2 support differs");
            const auto parity_path=path/"first-fold-parity.json";
            if(!fs::exists(parity_path)) {
                auto [refit,fit]=fit_arm(matrix,h,folds.front().first,folds.front().last,chosen,cols,members,workers);
                std::size_t compared=0;double max=0;
                for(std::size_t t=0;t<refit.size();++t)for(std::size_t i=0;i<refit[t].size();++i) {
                    const auto a=refit[t][i],b=signed_old[t][i];require(std::isfinite(a)==std::isfinite(b),"Refit support differs");
                    if(std::isfinite(a)){++compared;max=std::max(max,std::abs(a-b));}
                }
                require(compared>0&&max==0.,"Exact signed 378 first-fold parity failed");
                write_json(parity_path,{{"identity",identity},{"compared",compared},{"max_abs_delta",max},{"fit",fit},{"source",rec}});
            }
            const auto parity=local_json(parity_path);require(parity.at("identity")==identity&&parity.at("max_abs_delta")==0.,"Wrong parity receipt");
            result["signed_old_parity"][horizons[h]]=parity;
        }
        Json daily=Json::array(), receipts=Json::array();
        for(std::size_t k=0;k<folds.size();) {
            const auto n=std::min<std::size_t>(workers>=15?(exact378?3:2):1,folds.size()-k);
            t2::parallel_work(n,static_cast<int>(n),[&](std::size_t j){
                const auto& f=folds[k+j]; const auto p=path/(f.name+".json");
                if(!fs::exists(p)) {
                    auto r=fold(matrix,f,h,chosen,cols,members,workers/static_cast<int>(n),exact378?&signed_old:nullptr);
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
        write_json(output,result);
    }
    // Predeclared primary contrast: close 1%, the branch that triggered W7.
    result["sell_side_label_model_beats_buy_bottom"]=result.at("runs").at("close").at("metrics").at(0).at("paired_delta_net_bp").at("mean").get<double>()>0;
    write_json(output,result);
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
            require(std::string(argv[1])=="dev"||std::string(argv[1])=="dev378","Only Dev model allowed");
            run(path,workers,argv[4],std::string(argv[1])=="dev378");
        }
        return 0;
    } catch(const std::exception& e) {std::cerr<<e.what()<<std::endl;return 1;}
}
