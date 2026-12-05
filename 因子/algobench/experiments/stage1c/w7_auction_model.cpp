#include "n2_selection.hpp"
#include "w7_dates.hpp"
#include "w7_quotes.hpp"
#include <sstream>

namespace {
using namespace stage1c;
using namespace stage1c::n2;
constexpr std::size_t base_width=378, width=379, warmup=6;
constexpr std::array<int,3> buckets{10,20,50};

std::vector<double> append_auction(MatrixDay& item,const fs::path& folder) {
    const auto date=item.day.date;
    require(std::binary_search(w7::dates.begin(),w7::dates.end(),date),"Unapproved feature date");
    const auto rec=local_json(folder/(date+".json"));
    const auto path=folder/(date+".tsv");
    std::ifstream in(path,std::ios::binary);require(in.good(),"Missing native derived feature");
    const std::string bytes((std::istreambuf_iterator<char>(in)),{});
    require(rec.at("date")==date&&pub::hash_bytes(bytes).sha256==rec.at("feature_sha256").get<std::string>(),"Feature readback mismatch");
    std::istringstream rows(bytes);std::string line;std::map<int,double> values;
    while(std::getline(rows,line)) {
        const auto tab=line.find('\t');require(tab==6,"Bad derived key");
        std::size_t used=0;const auto v=std::stod(line.substr(tab+1),&used);
        require(used==line.size()-tab-1&&!std::isinf(v)&&(!std::isfinite(v)||std::abs(v)<=1.),"Bad withdrawal feature");
        require(values.emplace(stock_code(line.substr(0,tab)),v).second,"Duplicated auction stock");
    }
    const auto n=item.day.stocks.size();require(n==values.size()&&n==rec.at("stock_count")&&item.values.size()==n*base_width,"Model/stream universe differs");
    std::vector<double> raw(n,missing), observed, joined(n*width,missing);std::vector<std::size_t> positions;
    for(std::size_t i=0;i<n;++i) {
        std::copy_n(item.values.data()+i*base_width,base_width,joined.data()+i*width);
        raw[i]=values.at(item.day.stocks[i].code);
        if(std::isfinite(raw[i])) {positions.push_back(i);observed.push_back(raw[i]);}
    }
    require(observed.size()==rec.at("finite"),"Native coverage differs on readback");
    if(!observed.empty()) t2::r1_scale(observed,true);
    for(std::size_t j=0;j<positions.size();++j)joined[positions[j]*width+base_width]=observed[j];
    item.values=std::move(joined);return raw;
}

Json correlation(const std::vector<MatrixDay>& matrix,const std::vector<std::vector<double>>& raw,
                 const std::vector<std::string>& names) {
    std::array<Moments,base_width> scaled{}, unscaled{};
    std::size_t eligible=0,finite=0,days_nonzero=0;
    for(std::size_t t=0;t<matrix.size();++t) {
        const auto& m=matrix[t];double lo=std::numeric_limits<double>::infinity(),hi=-lo;
        for(std::size_t i=0;i<m.day.stocks.size();++i) {
            const auto& stock=m.day.stocks[i];if(!stock.labels[0].eligible&&!stock.labels[1].eligible)continue;
            ++eligible;const auto* row=m.values.data()+i*width;
            const auto v=row[base_width];if(!std::isfinite(v))continue;++finite;
            lo=std::min(lo,v);hi=std::max(hi,v);
            for(std::size_t c=0;c<base_width;++c)if(std::isfinite(row[c])) {
                scaled[c].add(v,row[c]);unscaled[c].add(raw[t][i],row[c]);
            }
        }
        days_nonzero+=hi>lo;
    }
    const auto max_of=[&](const auto& moments) {
        double max=-1;std::size_t strongest=0,compared=0;
        for(std::size_t i=0;i<base_width;++i) {
            if(moments[i].n<1000)continue;
            const auto v=std::abs(moments[i].correlation());if(!std::isfinite(v))continue;
            ++compared;if(v>max){max=v;strongest=i;}
        }
        return Json{{"max_abs_corr",compared?Json(max):Json(nullptr)},{"comparable_columns",compared},
            {"strongest",compared?Json(names[strongest]):Json(nullptr)},
            {"pair_count",compared?Json(moments[strongest].n):Json(nullptr)}};
    };
    return {{"eligible_stock_days",eligible},{"observed_stock_days",finite},{"stock_coverage",double(finite)/eligible},
        {"days_with_variation",days_nonzero},{"primary_r1_scaled",max_of(scaled)},{"raw_sensitivity",max_of(unscaled)}};
}

Json long_picks(const Day& day,int h,const std::vector<double>& score) {
    std::vector<std::size_t> order;
    for(std::size_t i=0;i<day.stocks.size();++i)if(day.stocks[i].labels[h].eligible&&std::isfinite(score[i]))order.push_back(i);
    std::sort(order.begin(),order.end(),[&](auto a,auto b){return score[a]==score[b]? day.stocks[a].code<day.stocks[b].code:score[a]>score[b];});
    Json rows=Json::array();
    for(int w:buckets) {
        const auto n=(w*order.size()+999)/1000;std::vector<double> net;std::size_t entered=0;
        for(std::size_t j=0;j<n;++j) {
            const auto& l=day.stocks[order[j]].strict_buy_labels[h];if(!l.no_long)++entered;
            if(std::isfinite(l.raw))net.push_back(l.raw*10000-fee_bp);
        }
        rows.push_back({{"permille",w},{"ranked",order.size()},{"selected",n},{"paired",net.size()},{"entered",entered},{"net_bp",mean(net)}});
    }
    return rows;
}

Json fit_fold(const std::vector<MatrixDay>& matrix,const std::vector<FeatureSpec>& cols,
             const std::vector<const Json*>& members,const std::set<std::string>& excluded,
             std::size_t first,std::size_t last,int h,int workers) {
    std::vector<std::size_t> base(base_width),aug(width);std::iota(base.begin(),base.end(),0);std::iota(aug.begin(),aug.end(),0);
    auto [b,br]=fit_arm(matrix,h,first,last,base,cols,members,workers,{},nullptr,&excluded);
    auto [a,ar]=fit_arm(matrix,h,first,last,aug,cols,members,workers,{},nullptr,&excluded);
    Json daily=Json::array();
    for(std::size_t t=first;t<last;++t) {
        const auto& m=matrix[t];auto& bs=b[t-first];auto& as=a[t-first];std::size_t fallback=0;
        for(std::size_t i=0;i<as.size();++i)if(!std::isfinite(m.values[i*width+base_width])) {as[i]=bs[i];fallback+=std::isfinite(bs[i]);}
        auto bneutral=orthogonalize(m.day,bs,1),aneutral=orthogonalize(m.day,as,1);
        for(std::size_t i=0;i<bs.size();++i)require(std::isfinite(bneutral[i])==std::isfinite(aneutral[i]),"Different rankable universes");
        daily.push_back({{"date",m.day.date},{"fallback_stock_days",fallback},
            {"base_378",long_picks(m.day,h,bneutral)},{"auction_379",long_picks(m.day,h,aneutral)}});
    }
    return {{"first",matrix[first].day.date},{"last",matrix[last-1].day.date},{"base_fit",br},{"auction_fit",ar},{"daily",daily}};
}

Json stats(const Json& daily) {
    require(daily.size()==w7::dates.size()-warmup,"Incomplete 30-day experiment OOF");
    Json out=Json::array();
    for(std::size_t k=0;k<buckets.size();++k) {
        std::vector<double> b,a,delta;std::array<std::size_t,2> selected{},paired{};
        for(const auto& day:daily) {
            const auto& x=day.at("base_378").at(k);const auto& y=day.at("auction_379").at(k);
            require(x.at("ranked")==y.at("ranked")&&x.at("selected")==y.at("selected"),"Inconsistent pick scope");
            const auto read=[](const Json& v){return v.is_null()?missing:v.get<double>();};
            const auto old=read(x.at("net_bp")),newer=read(y.at("net_bp"));
            b.push_back(old);a.push_back(newer);delta.push_back(std::isfinite(old)&&std::isfinite(newer)?newer-old:missing);
            selected[0]+=x.at("selected").get<int>();selected[1]+=y.at("selected").get<int>();
            paired[0]+=x.at("paired").get<int>();paired[1]+=y.at("paired").get<int>();
        }
        out.push_back({{"permille",buckets[k]},{"base_net_bp",estimate(hac(b))},{"auction_net_bp",estimate(hac(a))},
            {"paired_gain_bp",estimate(hac(delta))},{"selected",selected},{"paired",paired},
            {"pair_coverage",{double(paired[0])/selected[0],double(paired[1])/selected[1]}}});
    }
    return out;
}
}

int main(int argc,char** argv) try {
    require(argc==4,"work workers identity");const fs::path work(argv[1]);const auto workers=std::stoi(argv[2]);
    const std::string identity(argv[3]);require(workers>=1&&workers<=16,"Invalid workers");
    lgb_check(LGBM_SetMaxThreads(1));
    InputData input(work,false,"in/auction-contract.json");
    const auto freeze=input.source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
    const auto ids=input.spec.at("n2").at("groups").at("G2").get<std::vector<std::string>>();
    auto cols=signed_columns(input,ids);
    auto matrix=load_matrix_days(input,cols,input.load_selected(w7::dates,{},false,workers,false,IndustryCutoff::PreviousSession),workers);
    require(matrix.size()==30&&cols.size()==34&&input.base_cols.size()==344,"Wrong Dev selection or G2 feature width");
    std::vector<std::vector<double>> raw(matrix.size());
    t2::parallel_work(matrix.size(),workers,[&](std::size_t i){raw[i]=append_auction(matrix[i],work/"auction");w7::load_real_labels(input,matrix[i]);});
    std::set<std::string> excluded;
    for(std::size_t i=0;i<raw.size();++i)if(std::ranges::none_of(raw[i],[](double v){return std::isfinite(v);}))excluded.insert(matrix[i].day.date);
    auto names=input.base_cols;names.insert(names.end(),ids.begin(),ids.end());
    Json result={{"schema","w7-auction-dev-only-v1"},{"identity",identity},{"dates",w7::dates},{"model_widths",{378,379}},
        {"initialization_days",warmup},{"oof_days",24},{"industry_dates",input.industry_dates},{"excluded_empty_training_dates",excluded},
        {"family","FAM-AUCTION-WITHDRAWAL-001"},{"correlation",correlation(matrix,raw,names)},
        {"w7_seen_stress_touched",false},{"data_blind_months_opened",0},{"runs",Json::object()}};
    cols.push_back({"w7_auction_withdrawal","FAM-AUCTION-WITHDRAWAL-001",{{"type","continuous"}},"",{}});
    std::vector<std::size_t> smoke_cols(width);std::iota(smoke_cols.begin(),smoke_cols.end(),0);
    t2::smoke_parameters(freeze,379,1.,categories_for(smoke_cols,cols));
    fs::create_directories(work/"out");write_json(work/"out"/"auction-results.json",result);
    const auto comparable=result.at("correlation").at("primary_r1_scaled").at("max_abs_corr");
    require(!comparable.is_null()&&result.at("correlation").at("days_with_variation").get<int>()>0,"Auction does not support a numeric correlation");
    for(int h=0;h<2;++h) {
        const auto members=t2::members_for(freeze,h);const auto root=work/"out"/(std::string("auction-")+horizons[h]);fs::create_directories(root);
        Json daily=Json::array(),receipts=Json::array();
        for(std::size_t f=0;f<4;) {
            const auto n=std::min<std::size_t>(workers>=15?3:1,4-f);
            t2::parallel_work(n,static_cast<int>(n),[&](std::size_t j){
                const auto fold=f+j;const auto path=root/(std::to_string(fold)+".json");
                if(!fs::exists(path)) {auto r=fit_fold(matrix,cols,members,excluded,warmup+6*fold,warmup+6*(fold+1),h,workers/static_cast<int>(n));r["identity"]=identity;write_json(path,r);}
            });
            for(std::size_t j=0;j<n;++j) {
                const auto fold=f+j;auto r=local_json(root/(std::to_string(fold)+".json"));
                require(r.at("identity")==identity&&r.at("first")==w7::dates[warmup+6*fold]&&r.at("last")==w7::dates[warmup+6*(fold+1)-1],"Auction fold receipt changed");
                for(const auto& day:r.at("daily"))daily.push_back(day);r.erase("daily");receipts.push_back(r);
                std::cout<<Json{{"stage","auction_fold"},{"horizon",horizons[h]},{"fold",fold},{"base_s",r.at("base_fit").at("wall_s")},{"auction_s",r.at("auction_fit").at("wall_s")}}.dump()<<std::endl;
            }
            f+=n;
        }
        result["runs"][horizons[h]]={{"metrics",stats(daily)},{"daily",daily},{"folds",receipts}};
        write_json(work/"out"/"auction-results.json",result);
    }
    const auto& p=result.at("runs").at("morning").at("metrics").at(0).at("paired_gain_bp");
    result["primary_gate"]={{"horizon","morning"},{"permille",10},{"max_abs_corr_below_point_70",comparable.get<double>()<.70},
        {"positive_mean_gain",p.at("mean").get<double>()>0},{"positive_hac_lower",p.at("ci95").at(0).get<double>()>0},
        {"promote",comparable.get<double>()<.70&&p.at("mean").get<double>()>0}};
    write_json(work/"out"/"auction-results.json",result);return 0;
} catch(const std::exception& e) {std::cerr<<e.what()<<std::endl;return 1;}
