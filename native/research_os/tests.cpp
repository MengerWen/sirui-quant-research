#include "research_os.hpp"
#include <cmath>
#include <fstream>
#include <iostream>
#include <limits>
#include <stdexcept>

using namespace research_os;
namespace {
void check(bool condition,const std::string& message) { if(!condition) throw std::runtime_error(message); }
void near(double x,double y,double eps=1e-10) {check(std::abs(x-y)<=eps,"numeric mismatch: "+std::to_string(x)+" vs "+std::to_string(y));}
template<class F> void rejects(F f) {try {f();} catch(const std::exception&) {return;} throw std::runtime_error("expected rejection");}
Json fixture(int i) {
    const auto id=std::to_string(i);
    const Json row={{"ann_return",0.1},{"sharpe",0.5},{"ic_mean",0.01},{"ic_ir",0.2},{"max_drawdown",-0.03},{"turnover_daily",0.2}};
    auto full=row;full["incremental_residual_tstat"]=0.2;
    const std::vector<std::vector<double>> x={{0.012,-0.008,0.012,-0.008,0.012,-0.008,0.012,-0.008},{0.011,0.011,-0.009,-0.009,0.011,0.011,-0.009,-0.009},{0.013,0.013,0.013,0.013,-0.007,-0.007,-0.007,-0.007}};
    return {{"schema_version","evidence_card.v1"},{"card_id","fixture-card-"+id},{"experiment_id","fixture-experiment-"+id},{"hypothesis_id","fixture-hypothesis-"+id},{"created_at","2026-12-07T15:00:00+08:00"},{"git_sha",std::string(40,'a')},{"engine_version","eval_core.v1"},
        {"coordinates",{{"information_source",sources[i%5]},{"horizon_bucket",horizons[i%5]},{"execution_channel",channels[i%5]},{"role",roles[i%5]},{"explore_exploit",i==1?"exploit":"explore"}}},
        {"data_scope",{{"split","dev_only"},{"date_min","2025-09-19"},{"date_max","2025-09-30"},{"trading_days",8},{"universe","synthetic fixture only"},{"mixed_container_io_filtered",false},{"trial_count",1}}},
        {"ci_gates",{{"causal_truncation_bit_exact",true},{"causal_truncation_max_abs_diff",0.0},{"placebo_time_shift_passed",true},{"placebo_time_shift_ic",0.0},{"placebo_cross_section_passed",true},{"placebo_cross_section_ic",0.0},{"halt_known_fail_closed_verified",true},{"industry_t_minus_1_verified",true},{"missing_return_no_zero_fill_verified",true},{"tail_window_1428_1457_verified",true}}},
        {"attribution",{{"raw",row},{"industry_neutral",row},{"full_risk_idio",full}}},
        {"conditional_slices",Json::array({{{"dimension","volatility"},{"bucket","high"},{"n_obs",4},{"ic_mean",0.01},{"sharpe",0.2},{"ann_return",0.1}}})},
        {"regime_decay",{{"rule_regime","synthetic regime"},{"valid_when","fixture only"},{"slope_per_year",0.0},{"subperiods",Json::array({{{"label","demo"},{"date_min","2025-09-19"},{"date_max","2025-09-30"},{"sharpe",0.2},{"ic_mean",0.01}}})}}},
        {"capacity_surface",{{"points",Json::array({{{"q_notional_cny",10000000.0},{"tau_exec_sec",60.0},{"net_ann_return",0.1},{"net_sharpe",0.5},{"marginal_return",0.02},{"marginal_sharpe",0.1},{"fill_rate",0.9}}})},{"inflection_marginal_return_q_cny",0.0},{"inflection_marginal_sharpe_q_cny",0.0}}},
        {"daily_returns_series",{{"dates",Json::array({"2025-09-19","2025-09-22","2025-09-23","2025-09-24","2025-09-25","2025-09-26","2025-09-29","2025-09-30"})},{"net_returns",x[i%3]}}},
        {"verdict",{{"status",i==1?"reject":(i==2?"diagnostic_only":"accept")},{"death_reason",i==1?Json("fixture rejection"):Json(nullptr)},{"notes","synthetic example; no research run"}}},{"extra",{{"synthetic_fixture",true}}}};
}
Json zero_trial_fixture() {
    auto c=fixture(4);
    c["data_scope"]["trial_count"]=0;
    c["verdict"]["status"]="diagnostic_only";
    for(auto& x:c["daily_returns_series"]["net_returns"]) x=0.0;
    return c;
}
void write(const fs::path& path,const std::string& contents) {std::ofstream f(path,std::ios::binary);f<<contents;f.close();check(bool(f),"write fixture");}
void schema() {
    auto c=fixture(0);validate_card(c);validate_card(parse_json(c.dump()));
    for(auto it=c.begin();it!=c.end();++it) if(it.key()!="extra") {auto x=c;x.erase(it.key());rejects([&]{validate_card(x);});}
    auto x=c;x["schema_version"]="evidence_card.v2";rejects([&]{validate_card(x);});
    x=c;x["unknown"]=true;rejects([&]{validate_card(x);});
    x=c;x["extra"]["new_metadata"]=Json::array({1,"alpha"});validate_card(x);
    x=c;x["coordinates"]["role"]="unknown";rejects([&]{validate_card(x);});
    x=c;x["attribution"]["full_risk_idio"].erase("incremental_residual_tstat");rejects([&]{validate_card(x);});
    x=c;x["conditional_slices"][0]["n_obs"]=2.5;rejects([&]{validate_card(x);});
    x=c;x["capacity_surface"]["points"][0]["fill_rate"]=nullptr;rejects([&]{validate_card(x);});
    x=c;x["attribution"]["raw"]["sharpe"]=std::numeric_limits<double>::infinity();rejects([&]{validate_card(x);});
    x=c;x["daily_returns_series"]["net_returns"][0]=std::numeric_limits<double>::quiet_NaN();rejects([&]{validate_card(x);});
    x=c;x["verdict"]["death_reason"]=5;rejects([&]{validate_card(x);});
    x=c;x["data_scope"]["trial_count"]=0;rejects([&]{validate_card(x);});
    x["verdict"]["status"]="diagnostic_only";rejects([&]{validate_card(x);});
    x["coordinates"]["role"]="structural_diagnostic";validate_card(x);
    x["verdict"]["status"]="accept";rejects([&]{validate_card(x);});
    x["data_scope"]["trial_count"]=-1;rejects([&]{validate_card(x);});
}
void gates() {
    auto c=fixture(0);
    for(auto it=c["ci_gates"].begin();it!=c["ci_gates"].end();++it) if(it->is_boolean()) {
        auto x=c;x["ci_gates"][it.key()]=false;rejects([&]{validate_card(x);});
        x=c;x["ci_gates"][it.key()]=1;rejects([&]{validate_card(x);});
        x=c;x["ci_gates"].erase(it.key());rejects([&]{validate_card(x);});
    }
    auto x=c;x["ci_gates"]["causal_truncation_max_abs_diff"]=1e-15;rejects([&]{validate_card(x);});
    x=c;x["git_sha"]=std::string(40,'g');rejects([&]{validate_card(x);});
    x=c;x["git_sha"]=std::string(39,'a');rejects([&]{validate_card(x);});
    x=c;x["data_scope"]["split"]="seen";rejects([&]{validate_card(x);});
}
void dates() {
    auto c=fixture(0);auto x=c;
    for(auto d:{"2025-10-01","2025-09-31","2025-9-30","2025-02-29","2025-09-18"}) {x=c;x["data_scope"]["date_max"]=d;rejects([&]{validate_card(x);});}
    x=c;x["created_at"]="2026-12-07T25:00:00+08:00";rejects([&]{validate_card(x);});
    x=c;x["created_at"]="2026-12-07T15:00:00Z";rejects([&]{validate_card(x);});
    x=c;x["daily_returns_series"]["dates"][1]="2025-09-19";rejects([&]{validate_card(x);});
    x=c;x["daily_returns_series"]["dates"][7]="2025-10-01";rejects([&]{validate_card(x);});
    x=c;x["daily_returns_series"]["net_returns"].erase(0);rejects([&]{validate_card(x);});
    x=c;x["regime_decay"]["subperiods"][0]["date_max"]="2025-10-01";rejects([&]{validate_card(x);});
}
void duplicate_keys() {
    rejects([]{parse_json(R"({"a":1,"a":2})");});
    rejects([]{parse_json(R"({"a":{"b":1,"b":2}})");});
    rejects([]{parse_json(R"({"a":NaN})");});
    rejects([]{parse_json(R"({"a":1e999})");});
    check(parse_json(R"({"a":{"b":1},"b":{"b":2}})").is_object(),"valid nested key reuse");
}
void spectrum() {
    auto v=eigenvalues({{1,1,1},{1,1,1},{1,1,1}});near(v[0],3);near(v[1],0);near(v[2],0);near(effective_tests(v),1);
    v=eigenvalues({{1,0,0},{0,1,0},{0,0,1}});near(effective_tests(v),3);
    v=eigenvalues({{1,.5},{.5,1}});near(v[0],1.5);near(v[1],.5);near(effective_tests(v),1.6);
    v=eigenvalues({{1,-1},{-1,1}});near(effective_tests(v),1);
    rejects([]{eigenvalues({{1,.5},{0,1}});});rejects([]{effective_tests({2,-1});});
    auto a=fixture(0),b=fixture(1),c=fixture(2);near(statistics({a,b,c}).at("n_eff"),3);
    b["daily_returns_series"]=a["daily_returns_series"];c["daily_returns_series"]=a["daily_returns_series"];near(statistics({a,b,c}).at("n_eff"),1);
}
void dsr() {
    near(expected_max_sharpe(1,2),0);near(expected_max_sharpe(2,1),0.5197553442805939,1e-9);
    near(expected_max_sharpe(100,1),2.530602893201682,1e-8);
    near(deflated_sharpe(0,0,100,0,3),.5);
    // Independent hand calculation: z=(.1-.03)*sqrt(99)/sqrt(1-.5*.1+(4-1)*.01/4).
    near(deflated_sharpe(.1,.03,100,.5,4),.761699726427197,1e-12);
    // Bailey & Lopez de Prado (2014), numerical example, pp. 9–10; 250 days/year.
    const double paper_benchmark=expected_max_sharpe(100,std::sqrt(.5/250));
    near(paper_benchmark,.1132,5e-5);
    near(deflated_sharpe(2.5/std::sqrt(250.0),paper_benchmark,1250,-3,10),.9004,5e-4);
    auto s=statistics({fixture(0),fixture(1),fixture(2)});check(s.at("dsr_status")=="available","DSR available");
    check(s.at("leaderboard").size()==3,"includes rejected and diagnostics");
    check(s.at("leaderboard")[0].at("dsr")>s.at("leaderboard")[2].at("dsr"),"sorted DSR");
}
void alignment() {
    auto a=fixture(0),b=fixture(1);b["daily_returns_series"]["dates"].erase(0);b["daily_returns_series"]["net_returns"].erase(0);
    auto s=statistics({a,b});check(s.at("common_dates").size()==7,"date intersection");
    b["data_scope"]["trial_count"]=2;s=statistics({a,b});check(s.at("dsr_status")=="unavailable"&&!s.at("n_eff").is_null(),"unrepresented trials block DSR");
    b=fixture(1);for(auto& x:b["daily_returns_series"]["net_returns"]) x=0.0;s=statistics({a,b});check(s.at("n_eff").is_null(),"constant series cannot invent correlation");
    b=fixture(1);while(b["daily_returns_series"]["dates"].size()>3){b["daily_returns_series"]["dates"].erase(0);b["daily_returns_series"]["net_returns"].erase(0);}s=statistics({a,b});check(s.at("dsr_status")=="unavailable","insufficient dates");
    auto diagnostic=zero_trial_fixture();
    auto base=statistics({a,fixture(1)});s=statistics({a,fixture(1),diagnostic});
    check(s.at("n_eff")==base.at("n_eff")&&s.at("leaderboard")==base.at("leaderboard")&&s.at("zero_trial_diagnostics")==1,"zero-trial diagnostic excluded from statistics");
    s=statistics({diagnostic});check(s.at("n_eff").is_null()&&s.at("candidate_experiments")==0,"only zero-trial diagnostics");
}
void ledger() {
    auto root=fs::current_path()/"ledger_test";check(!fs::exists(root),"test directory already exists");
    auto a=fixture(0),b=fixture(1);b["hypothesis_id"]=a["hypothesis_id"];
    auto invalid=a;invalid["ci_gates"]["causal_truncation_bit_exact"]=false;
    rejects([&]{ingest(root,invalid);});check(!fs::exists(root),"invalid card made no state");
    check(ingest(root,a),"first ingest");check(!ingest(root,a),"identical retry");
    auto conflict=a;conflict["verdict"]["notes"]="changed";rejects([&]{ingest(root,conflict);});
    check(ingest(root,b),"second ingest");auto s=load_state(root);check(s.cards.size()==2&&s.hypotheses.size()==1,"registry and ledger counts");
    check(s.hypotheses[0]["status"]=="eliminated"&&s.hypotheses[0]["card_ids"].size()==2,"hypothesis updated with history");
    auto real=fixture(2);real.erase("extra");rejects([&]{ingest(root,real);});
    write(root/".ingest.pending","interrupted\n");rejects([&]{load_state(root);});fs::remove(root/".ingest.pending");
    write(root/"hypothesis_ledger.jsonl","{}\n");rejects([&]{load_state(root);});
    fs::remove_all(root);
}
void cover() {
    auto a=fixture(0),b=fixture(1),c=fixture(2);auto r=coverage({a,b,c});
    check(r["matrix"].size()==5 && r["matrix"][0]["axes"].size()==3,"5 x 3 matrix");
    check(r["quadrants"]["explore"]["covered_axis_slots"]==6,"explore slots");
    check(r["quadrants"]["exploit"]["covered_axis_slots"]==3,"exploit slots");
    near(r["quadrants"]["explore"]["coverage_rate"],6.0/75);
    r=coverage({a,a,b});check(r["quadrants"]["explore"]["covered_axis_slots"]==3,"deduplicates buckets");
}
}
int main(int argc,char** argv) {
    try {
        check(argc>=2,"test case required");const std::string name=argv[1];
        if(name=="fixtures") {check(argc==3,"fixture directory required");fs::path root=argv[2];fs::create_directories(root);for(int i=0;i<3;++i) write(root/("card"+std::to_string(i)+".json"),fixture(i).dump(2)+"\n");write(root/"card3.json",zero_trial_fixture().dump(2)+"\n");auto x=fixture(0);x["data_scope"]["date_max"]="2025-10-01";write(root/"invalid.json",x.dump(2));}
        else if(name=="schema") schema();else if(name=="gates") gates();else if(name=="dates") dates();else if(name=="duplicate_keys") duplicate_keys();else if(name=="spectrum") spectrum();else if(name=="dsr") dsr();else if(name=="alignment") alignment();else if(name=="ledger") ledger();else if(name=="coverage") cover();else throw std::runtime_error("unknown case");
        std::cout<<"PASS "<<name<<'\n';return 0;
    }catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
}
