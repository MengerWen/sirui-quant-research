#include "train.hpp"
#include <arrow/util/thread_pool.h>

namespace stage1c {

using ArmScores = std::map<std::string, Scores>;
using TrialHistory = std::map<std::string, std::vector<double>>;
const std::set<std::string> groups{"G1","G2","G3","G4","G6","day_style"};
const std::array<std::string,4> arms{"raw","residual","focus","orthogonal"};

Json style_coverage(const std::vector<Day>& data) {
    std::array<std::int64_t,5> valid{};
    std::int64_t eligible=0, complete=0;
    for (const auto& day:data)
        for (const auto& stock:day.stocks) {
            if (!stock.labels[0].eligible && !stock.labels[1].eligible) continue;
            ++eligible;
            bool all=stock.style.industry>=0;
            valid[0]+=all;
            for (std::size_t i=0;i<stock.style.x.size();++i) {
                const bool present=std::isfinite(stock.style.x[i]);
                valid[i+1]+=present;
                all=all&&present;
            }
            complete+=all;
        }
    return {{"eligible_stock_days",eligible},{"industry",valid[0]},{"float_a_market_cap",valid[1]},
            {"prior_median_turnover",valid[2]},{"prior_volatility",valid[3]},{"prior_market_beta",valid[4]},
            {"complete_controls",complete}};
}

std::vector<std::size_t> offsets(const std::vector<Day>& data, std::size_t begin, std::size_t end) {
    std::vector<std::size_t> result{0};
    for (auto i=begin;i<end;++i) result.push_back(result.back()+data[i].stocks.size());
    return result;
}

void write_scores(const fs::path& path, const std::vector<Day>& data, std::size_t begin,
                  std::size_t end, const ArmScores& predictions) {
    const auto size=offsets(data,begin,end).back();
    arrow::StringBuilder dates, codes;
    check(dates.Reserve(size));
    check(codes.Reserve(size));
    for (auto t=begin;t<end;++t)
        for (const auto& stock:data[t].stocks) {
            check(dates.Append(data[t].date));
            check(codes.Append(stock_name(stock.code)));
        }
    std::vector<std::shared_ptr<arrow::Field>> fields{arrow::field("date",arrow::utf8()),
                                                    arrow::field("code",arrow::utf8())};
    std::vector<std::shared_ptr<arrow::Array>> arrays{finish(dates),finish(codes)};
    for (const auto& [name,scores]:predictions) {
        require(scores.size()==end-begin,"Score artifact calendar differs");
        arrow::DoubleBuilder values;
        check(values.Reserve(size));
        for (auto t=begin;t<end;++t) {
            const auto& v=scores[t-begin];
            require(v.size()==data[t].stocks.size(),"Score artifact stock population differs");
            for (auto score:v)
                if (std::isfinite(score)) values.UnsafeAppend(score);
                else values.UnsafeAppendNull();
        }
        fields.push_back(arrow::field(name,arrow::float64()));
        arrays.push_back(finish(values));
    }
    publish_table(path,*arrow::Table::Make(arrow::schema(fields),arrays));
}

class ScoreLookup {
public:
    ScoreLookup(const std::vector<Day>& data, std::size_t begin, std::size_t end,
                bool allow_later=false) : sizes_(offsets(data,begin,end)), allow_later_(allow_later) {
        for (auto i=begin;i<end;++i) {
            const auto& day=data[i];
            dates_.insert(day.date);
            for (std::size_t s=0;s<day.stocks.size();++s)
                key_to_row_.emplace(stock_day_key(day.date,day.stocks[s].code),sizes_[i-begin]+s);
        }
    }

    void add(const arrow::Table& table, const std::string& name, const std::string& source) {
        auto [it,inserted]=sums_.try_emplace(name);
        auto& counts=counts_[name];
        auto& output=it->second;
        if (inserted) {
            output.resize(sizes_.back(),0.);
            counts.resize(sizes_.back(),0);
        }
        auto& d=column(table,"date");
        auto& s=column(table,"code");
        auto& v=column(table,source);
        std::vector<bool> seen(output.size());
        for (Row row=0;row<table.num_rows();++row) {
            auto day=date_at(d,row);
            if (!dates_.contains(day)) {
                require(allow_later_,"Score loaded for unexpected date "+day);
                continue;
            }
            auto index=key_to_row_.at(stock_day_key(day,stock_code(string_at(s,row))));
            require(!seen[index],"Duplicate scoring key");
            seen[index]=true;
            auto value=number(v,row);
            if (!std::isfinite(value)) continue;
            output[index]+=value;
            ++counts[index];
        }
    }

    Scores scores(const std::string& name, int expected=1) const {
        const auto& values=sums_.at(name);
        const auto& count=counts_.at(name);
        Scores result;
        for (std::size_t t=1;t<sizes_.size();++t) {
            std::vector<double> day;
            for (auto i=sizes_[t-1];i<sizes_[t];++i) {
                require(count[i]==0 || count[i]==expected,"Incomplete equal-weight ensemble on a key");
                day.push_back(count[i] ? values[i]/count[i] : missing);
            }
            result.push_back(std::move(day));
        }
        return result;
    }

private:
    const std::vector<std::size_t> sizes_;
    const bool allow_later_;
    std::unordered_map<std::uint64_t,std::size_t> key_to_row_;
    std::unordered_set<std::string> dates_;
    std::map<std::string,std::vector<double>> sums_;
    std::map<std::string,std::vector<int>> counts_;
};

ArmScores checkpoint(const fs::path& file, const Json& receipt, const std::vector<Day>& data,
                     std::size_t begin,std::size_t end) {
    auto pq=Reader::parquet(file,receipt);
    ScoreLookup reader(data,begin,end);
    std::vector<std::string> keys{"date","code"};
    for (const auto& name:receipt.at("arms")) keys.push_back(name.get<std::string>());
    auto table=project(*pq,keys);
    ArmScores result;
    for (const auto& name:receipt.at("arms")) {
        const auto arm=name.get<std::string>();
        reader.add(*table,arm,arm);
        result.emplace(arm,reader.scores(arm));
    }
    return result;
}

void seal_checkpoint(const fs::path& file, const fs::path& receipt_path,
                     const std::vector<Day>& data, std::size_t begin,std::size_t end,
                     const ArmScores& scores,const std::string& identity) {
    write_scores(file,data,begin,end,scores);
    const auto digest=pub::hash_file(file);
    auto names=Json::array();
    for (const auto& [name,_]:scores) names.push_back(name);
    write_json(receipt_path,{{"identity",identity},{"sha256",digest.sha256},{"bytes",digest.bytes},
                            {"first",data[begin].date},{"last",data[end-1].date},{"arms",names}});
}

std::vector<int> add_columns(const std::vector<int>& extra) {
    auto result=base_features();
    result.insert(result.end(),extra.begin(),extra.end());
    return result;
}

int preferred_weight(const TrialHistory& history) {
    if (!history.contains("focus2") || history.at("focus2").size()<40) return 2;
    const auto a=hac(history.at("focus2")).m,b=hac(history.at("focus4")).m;
    return b>a?4:2;
}

std::string preferred_group(const TrialHistory& paired,int minimum,
                            const std::map<std::string,std::vector<int>>& columns,Json& stats) {
    stats=Json::object();
    std::string best;
    double best_mean=0.;
    for (const auto& [group,extra]:columns) {
        auto it=paired.find(group);
        if (it==paired.end()) continue;
        auto e=hac(it->second);
        // Bonferroni across two horizons and six predeclared groups.
        constexpr double z=2.865260238532134;
        const bool admissible=e.n>=minimum && e.m-z*e.se>0 && !extra.empty() && e.se>0;
        stats[group]={{"paired_top_1_2_5_net_bp",estimate(e)},{"adjusted_lower_bound_bp",e.m-z*e.se},
                      {"admitted",admissible},{"column_count",extra.size()}};
        if (admissible && e.m>best_mean) {
            best=group;
            best_mean=e.m;
        }
    }
    return best;
}

double head_value(const Day& day,int h,const std::vector<double>& score) {
    const auto stats=portfolios(day,h,score,0);
    return (stats[0].net+stats[1].net)/2;
}

void build_trials(const fs::path& root,const std::string& exe_sha,int threads,int workers,bool trial) {
    InputData input(root);
    const auto data=input.load(start,trial?"2024-07-05":dev_end,trial?std::set<std::string>{}:groups,true,workers);
    const auto totals=data.size();
    require(totals==(trial?122U:425U),"Development sample coverage differs");
    const auto control_coverage=style_coverage(data);
    std::cout << Json({{"stage","training_control_coverage"},{"coverage",control_coverage}}).dump() << std::endl;
    const auto identity=pub::hash_bytes(exe_sha+pub::hash_file(root/"in/input-contract.json").sha256
                                        +std::to_string(threads)+std::to_string(workers)).sha256;
    const auto first=std::lower_bound(data.begin(),data.end(),oof_start,
        [](const Day& d,const std::string& boundary){return d.date<boundary;})-data.begin();
    require(first==117,"Invalid initial training calendar");
    if (!trial) require(totals-first==308,"Expected 308 strictly forward OOF dates");
    ExpandingScreen screen(input.extra_names,input.extra_groups);
    std::array<TrialHistory,2> history,paired,main_perf;
    std::array<ArmScores,2> oof;
    const auto saved=root/(trial?"smoke":"dev");
    fs::create_directories(saved);
    Json trace=Json::array();
    for (std::size_t begin=first,end=first;begin<totals;begin=end) {
        const auto month=data[begin].date.substr(0,7);
        while (end<totals && data[end].date.starts_with(month)) ++end;
        Json evidence;
        const auto columns=screen.select(evidence);
        Json entry{{"month",month},{"fit_end",data[begin-2].date},{"purged_session",data[begin-1].date},
                   {"first_oof",data[begin].date},{"last_oof",data[end-1].date},{"orthogonality",evidence}};
        for (int h=0;h<2;++h) {
            const int focus=preferred_weight(history[h]);
            const auto key="focus"+std::to_string(focus);
            Json results;
            const auto choice=preferred_group(paired[h],60,columns,results);
            entry[horizons[h]]={{"head_weight",focus},{"prior_only_selected_group",choice},{"prior_ablations",results}};
            const auto stem=month+"-"+horizons[h];
            const auto file=saved/(stem+".parquet"), meta=saved/(stem+".json");
            ArmScores predicts;
            if (fs::exists(meta)) {
                const auto prior=local_json(meta);
                require(prior.at("identity")==identity && prior.at("first")==data[begin].date &&
                        prior.at("last")==data[end-1].date,"Incompatible fold checkpoint: "+stem);
                predicts=checkpoint(file,prior,data,begin,end);
            } else {
                const auto train=[&](const std::string& name,int weight,bool residual,const std::vector<int>& extra) {
                    predicts[name]=fit(data,h,{weight,add_columns(extra),residual},begin-1,begin,end,threads);
                };
                train("raw",1,false,{});
                train("residual",1,true,{});
                train("focus2",2,true,{});
                train("focus4",4,true,{});
                for (const auto& [group,selected]:columns)
                    if (!selected.empty()) train(group,focus,true,selected);
                seal_checkpoint(file,meta,data,begin,end,predicts,identity);
            }
            const auto& winning=predicts.at(key);
            const auto& augmented=choice.empty()?winning:predicts.at(choice);
            for (std::size_t t=begin;t<end;++t) {
                const auto pos=t-begin;
                const auto main=head_value(data[t],h,winning[pos]);
                for (const auto& variant:{"focus2","focus4"})
                    history[h][variant].push_back(head_value(data[t],h,predicts.at(variant)[pos]));
                for (const auto& group:groups)
                    paired[h][group].push_back(predicts.contains(group)?head_value(data[t],h,predicts.at(group)[pos])-main:missing);
                const std::array<const std::vector<double>*,4> values{
                    &predicts.at("raw")[pos],&predicts.at("residual")[pos],&winning[pos],&augmented[pos]};
                for (std::size_t i=0;i<arms.size();++i) {
                    oof[h][arms[i]].push_back(*values[i]);
                    main_perf[h][arms[i]].push_back(head_value(data[t],h,*values[i]));
                }
            }
        }
        for (auto t=begin;t<end;++t) screen.observe(data[t]);
        trace.push_back(std::move(entry));
        std::cout << Json({{"stage","fold_done"},{"month",month},{"oof_days",end-first}}).dump() << std::endl;
    }
    if (trial) {
        write_json(saved/"smoke.json",{{"identity",identity},{"folds",trace},{"read_days",totals},
                                      {"oof_days",totals-first},{"horizons",horizons},{"threads",threads},
                                      {"control_coverage",control_coverage}});
        return;
    }

    Json final_screen;
    const auto columns=screen.select(final_screen);
    Json freeze{{"schema","stage1c-freeze-v1"},{"validate_days",308},{"dataset_days",425},{"identity",identity},
                {"date_max",dev_end},{"exe_sha256",exe_sha},{"head_objective","mean of all-market top 1% and top 2.5% net bp"},
                {"purged_trading_sessions",1},{"threads",threads},{"base_columns",input.base_cols},
                {"extra_names",input.extra_names},{"extra_groups",input.extra_groups},{"scope_screen",final_screen},
                {"rolling",trace},{"selection_calibration","OOF 308 only"},
                {"training_control_coverage",control_coverage}};
    for (int h=0;h<2;++h) {
        Json selection;
        const auto group=preferred_group(paired[h],150,columns,selection);
        const int focus=preferred_weight(history[h]);
        const auto& extra=group.empty()?std::vector<int>{}:columns.at(group);
        std::array<Arm,4> variants{{{1,base_features(),false},{1,base_features(),true},
                                  {focus,base_features(),true},{focus,add_columns(extra),true}}};
        std::string best="residual";
        for (const auto& name:{"focus","orthogonal"})
            if (hac(main_perf[h].at(name)).m>hac(main_perf[h].at(best)).m &&
                (std::string(name)!="orthogonal" || !group.empty())) best=name;
        auto& receipt=freeze["channels"][horizons[h]];
        receipt={{"chosen_weight",focus},{"chosen_group",group},{"candidate_for_gate",best},
                 {"focus2_dev_bp",estimate(hac(history[h].at("focus2")))},
                 {"focus4_dev_bp",estimate(hac(history[h].at("focus4")))},{"ablations",selection}};
        for (const auto& name:arms) receipt["development_head_net_bp"][name]=estimate(hac(main_perf[h].at(name)));
        seal_checkpoint(saved/(std::string(horizons[h])+"-oof.parquet"),saved/(std::string(horizons[h])+"-oof.json"),
                        data,first,totals,oof[h],identity);

        for (std::size_t i=0;i<arms.size();++i) {
            auto file=std::string(horizons[h])+"-"+arms[i]+".lgb";
            if (i==3 && extra.empty()) {
                // The frozen rule carries focus forward when no group qualifies.
                file=std::string(horizons[h])+"-focus.lgb";
            } else {
                fit(data,h,variants[i],totals-1,totals,totals,threads,saved/file);
            }
            auto digest=pub::hash_file(saved/file);
            receipt["models"][arms[i]]={{"file",file},{"bytes",digest.bytes},{"sha256",digest.sha256},
                                         {"columns",variants[i].cols},{"focus",variants[i].focus}};
        }
    }
    write_json(root/"freeze.json",freeze);
    std::cout << Json({{"stage","frozen"},{"sha256",pub::hash_file(root/"freeze.json").sha256}}).dump() << std::endl;
}

std::array<Scores,2> historical_b0(const Reader& reader,const std::vector<Day>& all) {
    constexpr auto d19="outputs/sirui/szse344-selection-test-20261107/";
    const auto oof=reader.control(std::string(d19)+"oof.json",
        "cb990fcb9639f2ace67ec247dcb0f2e37c175a76412aba23762b7400970c97d1");
    const auto test=reader.control(std::string(d19)+"test.json",
        "defb6023df83044c9773158f66413ce335fd597b4f90bea0118bf5ca4853debb");
    require(oof.at("status")=="complete" && test.at("status")=="complete","Historical baseline incomplete");
    std::array<Scores,2> baseline;
    for (int h=0;h<2;++h) {
        ScoreLookup development(all,0,308);
        int runs=0;
        for (const auto& record:oof.at("receipts")) {
            if (record.at("horizon")!=horizons[h]) continue;
            auto file=reader.parquet(record.at("prediction"));
            development.add(*project(*file,{"date","code","score"}),"b0","score");
            ++runs;
        }
        require(runs==25,"Expected 25 frozen base members per horizon");
        baseline[h]=development.scores("b0",25);
        for (const auto& [partition,begin,end]:{std::tuple{"seen",308U,484U},std::tuple{"unseen",484U,566U}}) {
            for (const auto& record:test.at("rows")) {
                if (record.at("horizon")!=horizons[h] || record.at("segment")!=partition) continue;
                ScoreLookup heldout(all,begin,end);
                auto file=reader.parquet(record.at("prediction"));
                heldout.add(*project(*file,{"date","code","ensemble"}),"b0","ensemble");
                auto rows=heldout.scores("b0");
                baseline[h].insert(baseline[h].end(),rows.begin(),rows.end());
            }
        }
        require(baseline[h].size()==566,"Historical B0 has a calendar hole");
    }
    return baseline;
}

Json export_evaluation(const fs::path& work, const std::string& digest,const std::string& exe_sha,
                       int threads,int workers) {
    require(pub::hash_file(work/"freeze.json").sha256==digest,"Freeze hash differs");
    const auto freeze=local_json(work/"freeze.json");
    require(freeze.at("date_max")==dev_end && freeze.at("exe_sha256")==exe_sha,"Frozen run identity invalid");
    InputData input(work);
    auto test=input.load(seen_start,cutoff,groups,false,workers);
    require(test.size()==258 && test[176].date==stress_start,"Frozen evaluation calendar differs");
    require(input.extra_names==freeze.at("extra_names").get<std::vector<std::string>>(),
            "Frozen feature ordering differs");
    auto industries=input.industry_names;
    std::array<ArmScores,2> heldout;
    for (int h=0;h<2;++h) {
        const auto& model=freeze.at("channels").at(horizons[h]).at("models");
        for (const auto& arm:arms) {
            const auto& rec=model.at(arm);
            const auto path=work/"dev"/rec.at("file").get<std::string>();
            const auto hash=pub::hash_file(path);
            require(hash.sha256==rec.at("sha256").get<std::string>() && hash.bytes==rec.at("bytes"),
                    "Frozen fitted model differs");
            heldout[h][arm]=load_and_predict(test,h,rec.at("columns"),path,threads);
        }
    }
    for (auto& day:test) std::vector<float>().swap(day.x);
    auto all=input.load(oof_start,dev_end,{},false,workers,false);
    require(all.size()==308,"Fold-external score calendar differs");
    all.insert(all.end(),std::make_move_iterator(test.begin()),std::make_move_iterator(test.end()));
    for (const auto& [id,name]:input.industry_names)
        require(industries.try_emplace(id,name).first->second==name,"Industry mapping differs across segments");

    auto historical=historical_b0(input.source,all);
    const std::array<std::tuple<std::string,std::size_t,std::size_t>,4> periods{{
        {"dev_oof_308",0,308}, {"seen_176",308,484},{"normal_484",0,484},{"stress_82",484,566}}};
    Json result{{"scope","SZSE"},{"schema","stage1c-metrics-v1"},{"cost_bp",fee_bp},{"freeze_sha256",digest},
                {"nw_lags",5},{"pool_benchmark","same-pool equal weight eligible midpoint return"},
                {"forecast_selection","only chronological Development OOF or fixed before the historical test"},
                {"rows",Json::array()}};
    Json d20=Json::object(), daily=Json::array(), gates=Json::object();
    std::array<Scores,2> export_scores;
    bool any_pass=false;

    for (int h=0;h<2;++h) {
        const auto horizon=std::string(horizons[h]);
        const auto file=work/"dev"/(horizon+"-oof.parquet");
        const auto oof_receipt=local_json(work/"dev"/(horizon+"-oof.json"));
        require(oof_receipt.at("identity")==freeze.at("identity"),"Frozen OOF identity differs");
        ArmScores predictions=checkpoint(file,oof_receipt,all,0,308);
        for (auto& [name,v]:predictions)
            v.insert(v.end(),heldout[h].at(name).begin(),heldout[h].at(name).end());
        predictions["frozen_b0"]=std::move(historical[h]);
        const auto& g2_rec=input.spec.at("g2_references").at(horizon);
        auto g2_pq=Reader::parquet(work/"in"/g2_rec.at("path").get<std::string>(),g2_rec);
        ScoreLookup g2_lookup(all,0,566);
        g2_lookup.add(*project(*g2_pq,{"date","code","score"}),"g2","score");
        predictions["frozen_g2"]=g2_lookup.scores("g2");
        for (const auto& name:{"raw","residual","frozen_b0","frozen_g2"}) {
            auto& arm=predictions[std::string(name)+"_score_neutral"];
            for (std::size_t t=0;t<all.size();++t)
                arm.push_back(orthogonalize(all[t],predictions.at(name)[t],1));
        }
        std::map<std::string,std::vector<DayMetrics>> daily_metrics;
        for (const auto& [name,scores]:predictions) {
            require(scores.size()==566,"Prediction calendar incomplete");
            for (std::size_t t=0;t<all.size();++t)
                daily_metrics[name].push_back(evaluate(all[t],h,scores[t]));
        }

        // Historical D20 absolute full-SZSE Top 5% opposite price diagnostic.
        const std::array<double,3> old = h==0 ? std::array{38.25,17.18,-14.23} : std::array{34.02,21.87,-16.37};
        int k=0;
        for (const auto& [part,first,last]:periods) {
            if (part=="normal_484") continue;
            std::vector<double> v;
            for (auto i=first;i<last;++i) v.push_back(daily_metrics.at("frozen_b0")[i][0][2].gross);
            const auto replicated=hac(v);
            d20[horizon][part]={{"signed_report_gross_bp",old[k]},{"replayed_gross_bp",replicated.m},
                               {"replayed_days",replicated.n},{"within_report_rounding",
                               replicated.n==static_cast<int>(last-first)&&std::abs(replicated.m-old[k])<0.0051}};
            ++k;
        }

        const auto selected=freeze.at("channels").at(horizon).at("candidate_for_gate").get<std::string>();
        export_scores[h]=predictions.at(selected);
        for (const auto& [name,values]:daily_metrics) {
            for (std::size_t pool=0;pool<pool_names.size();++pool)
                for (std::size_t w=0;w<widths.size();++w) {
                    for (const auto& [period,first,last]:periods) {
                        std::vector<const Portfolio*> value,base,g2;
                        for (auto i=first;i<last;++i) {
                            value.push_back(&values[i][pool][w]);
                            base.push_back(&daily_metrics.at("raw")[i][pool][w]);
                            g2.push_back(&daily_metrics.at("frozen_g2")[i][pool][w]);
                        }
                        auto row=summarize(value,base,g2,industries);
                        row["arm"]=name;row["horizon"]=horizon;row["segment"]=period;
                        row["pool"]=pool_names[pool];row["top_percent"]=widths[w]/10.;
                        if (name==selected&&(period=="normal_484"||period=="stress_82")) {
                            auto& gate=gates[horizon][pool_names[pool]][std::to_string(widths[w])];
                            const auto positive=[&](const std::string& metric) {
                                const auto& e=row.at(metric);
                                return e.at("n")==last-first && e.at("ci95")[0].is_number() &&
                                       e.at("ci95")[0].get<double>()>0.;
                            };
                            gate[period]=positive("net_opposite_bp")&&positive("net_excess_vs_pool_mid_bp");
                            gate["arm"]=name;
                        }
                        result["rows"].push_back(std::move(row));
                    }
                    for (std::size_t i=0;i<values.size();++i) {
                        const auto& p=values[i][pool][w];
                        daily.push_back(Json::array({all[i].date,horizon,name,pool_names[pool],widths[w]/10.,
                            p.pool_n,p.ranked,p.selected,p.admitted,p.valued,p.missing_exit,p.ties,
                            p.gross,p.net,p.mid,p.benchmark,p.ic}));
                    }
                }
        }
    }
    bool go=false;
    Json pass=Json::array();
    for (const auto* pool:pool_names)
        for (const auto width:widths) {
            auto key=std::to_string(width);
            bool both=true;
            for (const auto* h:horizons) {
                auto& row=gates[h][pool][key];
                bool passed=row.at("normal_484").get<bool>()&&row.at("stress_82").get<bool>();
                row["both_segments"]=passed;
                any_pass|=passed;
                both&=passed;
            }
            if (both) pass.push_back({{"pool",pool},{"top_percent",width/10.}});
            // Predeclared main gate: both horizons at the same full-SZSE width.
            if (std::string_view(pool)=="all"&&both) go=true;
        }
    result["d20_baseline_replication"]=d20;
    bool b0_verified=true;
    for (const auto& horizon:d20)
        for (const auto& period:horizon) b0_verified&=period.at("within_report_rounding").get<bool>();
    result["gate"]={{"decision",go&&b0_verified?"GO":"NO_GO"},
        {"main_gate","both channels same width in full SZSE, HAC5 lower bounds for net and net excess above zero in both segments, signed D20 baseline reproduced"},
        {"diagnostic_joint_pass_cells",pass},{"candidate_by_horizon_and_pool",gates},
        {"n04_input_is_execution_ready",false}};
    if (any_pass && b0_verified) {
        for (int h=0;h<2;++h) {
            // Keep just the requested forward scores, with season and strategy fixed from the freeze.
            const auto horizon=std::string(horizons[h]);
            const auto p=work/("predictions-"+horizon+".parquet");
            write_scores(p,all,0,all.size(),{{"score",export_scores[h]}});
            auto identity=pub::hash_file(p);
            result["forecast_artifacts"][horizon]={{"file",p.filename().string()},{"sha256",identity.sha256},
                {"bytes",identity.bytes},{"decision_clock","09:35"},
                {"selected_arm",freeze.at("channels").at(horizon).at("candidate_for_gate")}};
        }
    }
    write_json(work/"daily.json",{{"columns",{"date","horizon","arm","pool","top_percent","pool_n","ranked",
        "selected","admitted","priced","missing_exit","ties","gross_opp_bp","net_opp_bp",
        "gross_mid_bp","benchmark_mid_bp","rank_ic"}},{"rows",std::move(daily)}});
    write_json(work/"metrics.json",result);
    return result["gate"];
}

}  // namespace stage1c

int main(int argc,char** argv) try {
    using namespace stage1c;
    require(argc>=5,"Usage: stage1c {trial|dev|eval} /tmp/wangly-stage1c-residual-retrain threads workers [freeze_sha]");
    const std::string mode=argv[1];
    const fs::path root=argv[2];
    const int threads=std::stoi(argv[3]), workers=std::stoi(argv[4]);
    require(root==fs::path("/tmp/wangly-stage1c-residual-retrain") && fs::canonical(root)==root,
            "Unexpected or aliased working directory");
    require(threads>=1&&threads<=8&&workers>=1&&workers<=8,"Task concurrency exceeds approved scope");
    check(arrow::SetCpuThreadPoolCapacity(1));
    lgb_check(LGBM_SetMaxThreads(threads));
    const auto exe=pub::hash_file("/proc/self/exe").sha256;
    if (mode=="eval") {
        require(argc==6,"A development freeze digest is required for evaluation");
        std::cout << export_evaluation(root,argv[5],exe,threads,workers).dump() << std::endl;
    } else {
        require(argc==5&&(mode=="trial"||mode=="dev"),"Unknown mode");
        build_trials(root,exe,threads,workers,mode=="trial");
    }
    return 0;
} catch (const std::exception& error) {
    std::cerr << "Stage 1C stopped: " << error.what() << '\n';
    return 1;
}
