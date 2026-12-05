#pragma once

// The included N2 routines implement the signed D24 ordering, R1 scaling,
// 25-member native ensemble, fold checkpointing, Portfolio/HAC and T-1 controls.
namespace stage1c::n2 {

inline std::map<std::string,std::vector<std::string>> w2_arms(const InputData& input, int h) {
    const auto& config = input.spec.at("w2");
    require(config.at("cutoff") == cutoff && config.at("dev_end") == dev_end,
            "W2 contract cutoff differs");
    const auto& lane = config.at("arms").at(horizons[h]);
    auto result = lane.get<std::map<std::string,std::vector<std::string>>>();
    require(result.size()==3 && result.contains("e1") && result.contains("e2") && result.contains("e3"),
            "Must register exactly three augmentation arms");
    for (const auto& arm : {"e1", "e2"}) {
        for (const auto& id : result.at(arm))
            require(id.starts_with("W2-EXT-"), "Pure external arm contains N2 additions");
    }
    for (const auto& id : result.at("e1"))
        require(std::ranges::find(result.at("e2"),id)!=result.at("e2").end() &&
                std::ranges::find(result.at("e3"),id)!=result.at("e3").end(),
                "Core additions must be a subset of both controls");
    require((h==1)==(std::ranges::find(result.at("e1"),"W2-EXT-SEAT")!=result.at("e1").end()),
            "Institution seat channel isolation differs");
    require((h==1)==(std::ranges::find(result.at("e2"),"W2-EXT-SEAT")!=result.at("e2").end()),
            "Institution seat E2 channel isolation differs");
    return result;
}

inline std::vector<FeatureSpec> w2_columns(const InputData& input,
    const std::map<std::string,std::vector<std::string>>& arms) {
    auto ids = input.spec.at("n2").at("groups").at("G2").get<std::vector<std::string>>();
    std::set<std::string> requested;
    for (const auto& [_, columns] : arms) requested.insert(columns.begin(),columns.end());
    // Preserve original N2 Arm4 matrix order, independent of order in a JSON object.
    for (const auto& id : column_ids(input,true)) if (requested.erase(id)) ids.push_back(id);
    for (const auto& x : input.spec.at("w2").at("external_order")) {
        auto id=x.get<std::string>();
        if (requested.erase(id)) ids.push_back(id);
    }
    require(requested.empty(), "Unknown W2 augmentation columns");
    return signed_columns(input,ids);
}

inline void w2_probe(InputData& input,int h,int workers,const std::string& identity) {
    auto arms=w2_arms(input,h);
    // E0/E1 only: the E3 cross-account shards need not hold up the parity fixture.
    auto columns=w2_columns(input,{{"e1",arms.at("e1")}});
    auto matrix=load_matrix(input,columns,start,"2024-07-31",workers);
    auto days=keys_and_labels(matrix);
    require(days.size()==140 && days[117].date==oof_start,"W2 first fold differs");
    const auto freeze=input.source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
    auto members=t2::members_for(freeze,h);
    auto historical=historical_subset(input,days,117,days.size(),h);
    auto [arm0,receipt0]=fit_arm(matrix,h,117,days.size(),arm_columns(columns,{}),columns,members,workers);
    verify_fitted_coverage(days,arm0,117,h);
    auto parity=compare_probe(arm0,historical);
    require(parity.at("rows")==parity.at("equal") && parity.at("maximum_abs_delta")==0.,
            "Old G2 first-fold pointwise parity failed");
    const auto lane=input.work_/"out"/horizons[h];
    // First E1 fold doubles as the real augmentation smoke and reusable checkpoint.
    const auto dir=lane/"e1";
    fs::create_directories(dir);
    const auto score_path=dir/"2024-07.parquet", receipt_path=dir/"2024-07.json";
    require(!fs::exists(receipt_path),"Refuse to overwrite signed E1 first fold");
    const auto& additions=arms.at("e1");
    auto [scores,receipt]=fit_arm(matrix,h,117,days.size(),arm_columns(columns,additions),columns,members,workers);
    verify_fitted_coverage(days,scores,117,h);
    write_scores(score_path,days,117,days.size(),{{"e1",std::move(scores)}});
    receipt["checkpoint"]=t2::file_identity(score_path);
    receipt["checkpoint"].update({{"identity",identity},{"additions",additions},{"arms",{"e1"}},
        {"first",days[117].date},{"last",days.back().date}});
    write_json(receipt_path,receipt);
    write_json(lane/"probe.json",{{"identity",identity},{"e0_signed_parity",parity},{"e0",receipt0},{"e1",receipt}});
    std::cout<<Json({{"stage","w2_probe_passed"},{"horizon",horizons[h]},{"parity",parity},
        {"e0_fit_s",receipt0.at("wall_s")},{"e1_fit_s",receipt.at("wall_s")}}).dump()<<std::endl;
}

inline void w2_dev(InputData& input,int h,int workers,const std::string& identity) {
    const auto arms=w2_arms(input,h);
    const auto columns=w2_columns(input,arms);
    const auto lane=input.work_/"out"/horizons[h];
    auto probe=local_json(lane/"probe.json");
    require(probe.at("identity")==identity && probe.at("e0_signed_parity").at("maximum_abs_delta")==0.,
            "No signed first-fold parity under this identity");
    auto matrix=load_matrix(input,columns,start,dev_end,workers);
    const auto days=keys_and_labels(matrix);
    require(days.size()==425 && days[117].date==oof_start,"W2 Dev calendar differs");
    const auto frozen=input.source.control(t2::g2_freeze_path,t2::g2_freeze_sha);
    auto members=t2::members_for(frozen,h);
    Json index=Json::object();
    Json dev_judgments=Json::object();
    std::vector<std::pair<double,std::string>> ordered_pure;
    const auto old=historical_subset(input,days,117,days.size(),h);
    // No Dev optimization choices: all three configurations were fixed before any evaluation.
    for (const auto& name : {"e1","e2","e3"}) {
        auto freeze=build_folds(lane,matrix,days,name,arms.at(name),columns,identity,members,h,workers);
        index[name]=t2::file_identity(lane/name/"freeze.json");
        const auto oof=load_oof(lane,name,days,117,freeze,h);
        std::array<std::vector<double>,2> delta;
        for (std::size_t t=0;t<oof.size();++t) {
            const auto& day=days[t+117];
            const auto improved=portfolios(day,h,orthogonalize(day,oof[t],1),0);
            const auto base=portfolios(day,h,orthogonalize(day,old[t],1),0);
            for (std::size_t k=0;k<2;++k) delta[k].push_back(improved[k].net-base[k].net);
        }
        const auto top1=hac(delta[0]),top25=hac(delta[1]);
        require(top1.n==308&&top25.n==308,"W2 Dev OOF confidence denominator differs");
        const auto dev_mean=(top1.m+top25.m)/2.;
        dev_judgments[name]={{"top_1pct",estimate(top1)},{"top_2p5pct",estimate(top25)},
            {"dev_selection_mean_bp",dev_mean}};
        if (std::string(name)!="e3") ordered_pure.emplace_back(dev_mean,name);
        write_json(lane/"dev-progress.json",{{"identity",identity},{"arms",index},{"trained_through",dev_end}});
    }
    std::sort(ordered_pure.begin(),ordered_pure.end(),std::greater<>());
    std::vector<std::string> dev_order;
    for (const auto& [_,arm] : ordered_pure) dev_order.push_back(arm);
    write_json(lane/"experiment-freeze.json",{{"identity",identity},{"arms",index},
        {"trained_through",dev_end},{"trial_count_excluding_reference_refit",index.size()},
        {"dev_order",dev_order},{"dev_judgments",dev_judgments},
        {"selection","fixed E1/E2/E3; pure-arm preference ranked on mean Dev OOF paired Top1/2.5 only; no parameter choice on Seen/stress"}});
}

inline Json w2_gate(const Json& result,const std::vector<std::string>& dev_order) {
    Json checks=Json::object();
    std::set<std::string> successes;
    for (const auto& arm : {"e1","e2","e3"}) {
        const auto treatment=std::string(arm)+"_neutral";
        for (int width : {10,25}) {
            const auto row=[&](const char* window)->const Json& {
                for (const auto& r : result.at("rows"))
                    if (r.at("arm")==treatment && r.at("segment")==window && r.at("top_permille")==width)
                        return r;
                throw std::runtime_error("W2 missing gate row");
            };
            const auto paired_net=[&](const char* window)->const Json& {
                return row(window).at("paired").at("arm0_neutral").at("net_opposite_bp");
            };
            const auto improve=[&](const char* window,int n) {
                const auto& s=paired_net(window);
                return lower_above(s,n,0.) && s.at("mean").get<double>()>=2.;
            };
            const bool normal=lower_above(paired_net("normal_484"),484,-2.,true);
            const bool seen=improve("seen_176",176),stress=improve("stress_82",82),
                july=improve("2026-07",row("2026-07").at("calendar_days").get<int>());
            const bool pure=std::string(arm)!="e3";
            const bool numeric_pass=normal&&(seen||stress||july);
            checks[arm].push_back({{"top_permille",width},{"normal_noninferior",normal},
              {"seen_improved",seen},{"stress_improved",stress},{"july_improved",july},
              {"numeric_pass",numeric_pass},{"eligible_to_promote",pure},{"passed",pure&&numeric_pass}});
            if (pure&&numeric_pass)
                successes.emplace(arm);
        }
    }
    Json winner=nullptr;
    for (const auto& arm : dev_order) if (successes.contains(arm)) { winner=arm; break; }
    return {{"decision",successes.empty()?"NO_GO":"DIAGNOSTIC_GO"},{"checks",checks},
            {"winner",winner},{"dev_preference",dev_order},{"passing_pure_arms",successes},
            {"formal_pit_qualified",false}};
}

inline void w2_eval(InputData& input,int h,int workers,const std::string& identity) {
    const auto arms=w2_arms(input,h);
    const auto columns=w2_columns(input,arms);
    const auto lane=input.work_/"out"/horizons[h];
    const auto index=local_json(lane/"experiment-freeze.json");
    require(index.at("identity")==identity && index.at("trained_through")==dev_end &&
            index.at("arms").size()==3,"Need all predeclared Dev freezes before Seen/stress opens");
    std::map<std::string,Json> frozen;
    for (const auto& [name,rec] : index.at("arms").items()) {
        const auto p=lane/name/"freeze.json";
        require(rec==t2::file_identity(p),"Frozen W2 arm identity differs");
        auto f=local_json(p);
        require(f.at("identity")==identity&&f.at("fit_last")==dev_end&&f.at("additions")==arms.at(name),
                "Frozen W2 contract mismatch");
        frozen.emplace(name,std::move(f));
    }
    auto days=input.load(oof_start,dev_end,{},false,workers,false,IndustryCutoff::PreviousSession);
    auto industries=input.industry_names;
    auto test=load_matrix(input,columns,seen_start,cutoff,workers);
    require(days.size()==308&&test.size()==258,"W2 held-out calendar differs");
    for (const auto& m : test) days.push_back(m.day);
    industries.insert(input.industry_names.begin(),input.industry_names.end());
    auto predictions=baseline_scores(input,days,h);
    for (const auto& [name,freeze] : frozen) {
        auto oof=load_oof(lane,name,days,0,freeze,h);
        const auto selected=arm_columns(columns,arms.at(name));
        require(selected.size()==freeze.at("features"),"W2 frozen width differs");
        auto hold=predict_arm(test,h,selected,lane/name/"models",freeze.at("refit").at("members"),workers);
        verify_fitted_coverage(days,hold,308,h);
        oof.insert(oof.end(),std::make_move_iterator(hold.begin()),std::make_move_iterator(hold.end()));
        predictions[name+"_neutral"]=neutralize(days,oof);
        predictions[name+"_raw"]=std::move(oof);
    }
    auto result=initial_metrics(h,identity);
    result["schema"]="sirui-w2-evaluation-v1";
    result["industry_cutoff"]="snapshot_date <= previous_signed_trading_session";
    result["fits"]=index.at("arms");
    result["freeze_identity"]=t2::file_identity(lane/"experiment-freeze.json");
    result["arm_columns"]=arms;
    add_arm(result,days,predictions,h,industries);
    result["gate"]=w2_gate(result,index.at("dev_order").get<std::vector<std::string>>());
    for (const auto& [name,scores] : predictions) {
        if (!name.ends_with("_neutral")) continue;
        const auto path=lane/(name+".parquet");
        write_forecast(path,days,scores,h);
        const auto rec=t2::file_identity(path);
        auto readback=Reader::parquet(path,rec);
        require(readback->parquet_reader()->metadata()->num_rows()==1'620'080,"W2 prediction row count differs");
        result["predictions"][name]=rec;
    }
    write_json(lane/"comparison.json",result);
    std::cout<<Json({{"stage","w2_eval_complete"},{"horizon",horizons[h]},{"gate",result.at("gate")}}).dump()<<std::endl;
}

} // namespace stage1c::n2
