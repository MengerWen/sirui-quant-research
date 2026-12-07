#include "research_os.hpp"

#include <algorithm>
#include <fstream>
#include <iomanip>
#include <map>
#include <set>
#include <sstream>
#include <stdexcept>

namespace research_os {
namespace {
constexpr auto registry_name="experiment_registry.jsonl";
constexpr auto ledger_name="hypothesis_ledger.jsonl";
struct Lock {
    fs::path path;
    explicit Lock(const fs::path& root):path(root/".research_os.lock") {
        if(!fs::create_directory(path)) throw std::runtime_error("state busy or interrupted: "+path.string());
    }
    ~Lock(){std::error_code ec; fs::remove(path,ec);}
    Lock(const Lock&)=delete;
    Lock& operator=(const Lock&)=delete;
};
std::vector<Json> read_lines(const fs::path& path) {
    std::ifstream in(path,std::ios::binary);
    if(!in) throw std::runtime_error("cannot read "+path.string());
    std::vector<Json> rows;
    std::string line;
    while(std::getline(in,line)) {
        if(line.empty()) throw std::runtime_error("blank JSONL row: "+path.string());
        rows.push_back(parse_json(line));
    }
    if(in.bad()) throw std::runtime_error("JSONL read failed: "+path.string());
    return rows;
}
std::string jsonl(const std::vector<Json>& rows) {
    std::string result;
    for(const auto& row:rows) result+=row.dump()+"\n";
    return result;
}
void write_file(const fs::path& path,const std::string& text) {
    std::ofstream file(path,std::ios::binary|std::ios::trunc);
    if(!file) throw std::runtime_error("cannot write "+path.string());
    file.write(text.data(),static_cast<std::streamsize>(text.size()));
    file.close();
    if(!file) throw std::runtime_error("write failed "+path.string());
}
Json registry_row(const Json& c) {
    return {{"schema_version","experiment_registry.v1"},{"experiment_id",c.at("experiment_id")},{"card_id",c.at("card_id")},{"hypothesis_id",c.at("hypothesis_id")},{"coordinates",c.at("coordinates")},{"valid_when",c.at("regime_decay").at("valid_when")},{"rule_regime",c.at("regime_decay").at("rule_regime")},{"death_reason",c.at("verdict").at("death_reason")},{"verdict",c.at("verdict").at("status")},{"evidence_card",c}};
}
bool fixture(const Json& c) {
    return c.contains("extra") && c.at("extra").contains("synthetic_fixture") && c.at("extra").at("synthetic_fixture")==true;
}
std::vector<Json> project_ledger(const std::vector<Json>& cards) {
    std::map<std::string,Json> rows;
    for(const auto& c:cards) {
        const auto h=c.at("hypothesis_id").get<std::string>();
        auto& row=rows[h];
        auto ids=row.is_null()?Json::array():row.at("card_ids");
        ids.push_back(c.at("card_id"));
        row={{"schema_version","hypothesis_ledger.v1"},{"hypothesis_id",h},{"coordinates",c.at("coordinates")},{"status",c.at("verdict").at("status")=="reject"?"eliminated":"active"},{"verdict",c.at("verdict").at("status")},{"valid_when",c.at("regime_decay").at("valid_when")},{"rule_regime",c.at("regime_decay").at("rule_regime")},{"death_reason",c.at("verdict").at("death_reason")},{"latest_card_id",c.at("card_id")},{"card_ids",ids}};
    }
    std::vector<Json> result;
    for(auto& [_,r]:rows) result.push_back(std::move(r));
    return result;
}
State read_state_unlocked(const fs::path& root) {
    State s;
    if(fs::exists(root/".ingest.pending")) throw std::runtime_error("interrupted state transaction; preserve and reconcile files before continuing");
    bool reg=fs::exists(root/registry_name), led=fs::exists(root/ledger_name);
    if(reg!=led) throw std::runtime_error("incomplete state: both JSONL files required");
    if(!reg) return s;
    std::set<std::string> card_ids, exp_ids;
    for(const auto& r:read_lines(root/registry_name)) {
        const auto& c=r.at("evidence_card"); validate_card(c);
        if(r!=registry_row(c)) throw std::runtime_error("registry row inconsistent with evidence_card");
        if(!card_ids.insert(c.at("card_id").get<std::string>()).second || !exp_ids.insert(c.at("experiment_id").get<std::string>()).second) throw std::runtime_error("duplicate registry identity");
        if(!s.cards.empty() && fixture(s.cards.front())!=fixture(c)) throw std::runtime_error("mixed fixture and real state");
        s.cards.push_back(c);
    }
    s.hypotheses=read_lines(root/ledger_name);
    if(s.hypotheses!=project_ledger(s.cards)) throw std::runtime_error("hypothesis ledger inconsistent with registry");
    return s;
}
std::string md(const Json& value) {
    if(value.is_null()) return "—";
    const auto s=value.is_string()?value.get<std::string>():value.dump();
    std::string out;
    for(char c:s) {
        switch(c) {
            case '\r': break;
            case '\n': out+="<br>"; break;
            case '&': out+="&amp;"; break;
            case '<': out+="&lt;"; break;
            case '>': out+="&gt;"; break;
            case '|': out+="&#124;"; break;
            case '\\': out+="&#92;"; break;
            case '`': out+="&#96;"; break;
            case '[': out+="&#91;"; break;
            case ']': out+="&#93;"; break;
            default: out+=c;
        }
    }
    return out;
}
std::string coord_text(const Json& c) {
    return md(c.at("information_source"))+" / "+md(c.at("horizon_bucket"))+" / "+md(c.at("execution_channel"))+" / "+md(c.at("role"))+" / "+md(c.at("explore_exploit"));
}
std::string decimal(const Json& j) {
    if(j.is_null()) return "—";
    std::ostringstream s; s<<std::fixed<<std::setprecision(4)<<j.get<double>(); return s.str();
}
}

State load_state(const fs::path& root) {
    if(!fs::exists(root)) return {};
    Lock lock(root);
    return read_state_unlocked(root);
}
bool ingest(const fs::path& root,const Json& card) {
    validate_card(card); // No state mutation before full validation.
    fs::create_directories(root);
    Lock lock(root);
    auto state=read_state_unlocked(root);
    if(!state.cards.empty() && fixture(state.cards.front())!=fixture(card)) throw std::runtime_error("fixture and real cards must have separate state directories");
    for(const auto& c:state.cards) {
        if(c.at("card_id")==card.at("card_id") || c.at("experiment_id")==card.at("experiment_id")) {
            if(c==card) return false; // idempotent identical retry
            throw std::runtime_error("conflicting card_id or experiment_id");
        }
    }
    state.cards.push_back(card);
    std::vector<Json> rows;
    for(const auto& c:state.cards) rows.push_back(registry_row(c));
    const auto reg=jsonl(rows), led=jsonl(project_ledger(state.cards));
    const auto marker=root/".ingest.pending", reg_tmp=root/"experiment_registry.jsonl.tmp", led_tmp=root/"hypothesis_ledger.jsonl.tmp";
    // Commit marker guards both replacements; readers reject interrupted publication.
    write_file(marker,card.at("card_id").get<std::string>()+"\n");
    write_file(reg_tmp,reg); write_file(led_tmp,led);
    fs::rename(reg_tmp,root/registry_name); fs::rename(led_tmp,root/ledger_name);
    if(!fs::remove(marker)) throw std::runtime_error("failed to finalize ingest marker");
    return true;
}

Json coverage(const std::vector<Json>& cards) {
    Json rows=Json::array(), quadr=Json::object();
    for(auto q:quadrants) quadr[std::string(q)]={{"experiments",0},{"covered_axis_slots",0},{"total_axis_slots",75}};
    for(auto source:sources) {
        Json row={{"information_source",source},{"axes",Json::object()}};
        for(auto axis:axes) {
            std::set<std::string> all;
            std::array<std::set<std::string>,2> buckets;
            std::array<int,2> counts{};
            for(const auto& c:cards) {
                const auto& co=c.at("coordinates");
                if(co.at("information_source")!=source) continue;
                auto idx=co.at("explore_exploit")=="explore"?0:1;
                auto bucket=co.at(axis).get<std::string>();
                all.insert(bucket); buckets[idx].insert(bucket); ++counts[idx];
            }
            auto& cell=row["axes"][std::string(axis)];
            cell={{"covered",all.size()},{"total",5},{"buckets",all}};
            for(std::size_t i=0;i<quadrants.size();++i) {
                auto q=std::string(quadrants[i]);
                cell[q]={{"covered",buckets[i].size()},{"experiments",counts[i]},{"buckets",buckets[i]}};
                quadr[q]["covered_axis_slots"]=quadr[q]["covered_axis_slots"].get<std::size_t>()+buckets[i].size();
            }
        }
        rows.push_back(std::move(row));
    }
    for(const auto& c:cards) {auto& q=quadr[c.at("coordinates").at("explore_exploit").get<std::string>()]; q["experiments"]=q["experiments"].get<std::size_t>()+1;}
    for(auto q:quadrants) quadr[std::string(q)]["coverage_rate"]=quadr[std::string(q)]["covered_axis_slots"].get<double>()/75.0;
    return {{"matrix",rows},{"quadrants",quadr}};
}

std::string dashboard(const State& state,const fs::path& state_dir) {
    const auto stats=statistics(state.cards), cov=coverage(state.cards);
    std::ostringstream s;
    s<<"# Research OS — Phase 1\n\n";
    if(!state.cards.empty() && fixture(state.cards.front())) s<<"> **Phase 1 synthetic fixture acceptance example — not real research results; actual trial_count = 0.**\n\n";
    s<<"Registered experiments: **"<<state.cards.size()<<"** · Hypotheses: **"<<state.hypotheses.size()<<"** · Reported trials: **"<<stats.at("reported_trials")<<"** · Candidate experiments: **"<<stats.at("candidate_experiments")<<"** · Zero-trial diagnostics: **"<<stats.at("zero_trial_diagnostics")<<"** · N_eff: **"<<decimal(stats.at("n_eff"))<<"**\n\n";
    s<<"## 5 × 3 physical coverage\n\nEach cell: distinct buckets / 5 (Explore / Exploit distinct buckets). Includes rejected and diagnostic experiments.\n\n| Information source | Horizon | Execution channel | Role |\n|---|---|---|---|\n";
    for(const auto& row:cov.at("matrix")) {
        s<<"| "<<md(row.at("information_source"));
        for(auto axis:axes) {const auto& c=row.at("axes").at(axis);s<<" | "<<c.at("covered")<<"/5 (E "<<c.at("explore").at("covered")<<", X "<<c.at("exploit").at("covered")<<")";}
        s<<" |\n";
    }
    s<<"\n| Quadrant | Experiments | Covered axis slots / 75 | Coverage |\n|---|---:|---:|---:|\n";
    for(auto q:quadrants) {const auto& r=cov.at("quadrants").at(q);s<<"| "<<q<<" | "<<r.at("experiments")<<" | "<<r.at("covered_axis_slots")<<"/75 | "<<std::fixed<<std::setprecision(1)<<100*r.at("coverage_rate").get<double>()<<"% |\n";}
    for(auto status:{"active","eliminated"}) {
        s<<"\n## "<<(std::string_view(status)=="active"?"Active hypotheses":"Eliminated hypotheses")<<"\n\n| Hypothesis | Coordinates | Verdict | Valid when | Rule regime | Death reason | Cards |\n|---|---|---|---|---|---|---:|\n";
        for(const auto& h:state.hypotheses) if(h.at("status")==status) s<<"| "<<md(h.at("hypothesis_id"))<<" | "<<coord_text(h.at("coordinates"))<<" | "<<md(h.at("verdict"))<<" | "<<md(h.at("valid_when"))<<" | "<<md(h.at("rule_regime"))<<" | "<<md(h.at("death_reason"))<<" | "<<h.at("card_ids").size()<<" |\n";
    }
    s<<"\n## Dynamic DSR leaderboard\n\nCommon observed dates: "<<stats.at("common_dates").size()<<"; status: "<<md(stats.at("dsr_status"));
    if(stats.at("dsr_status")!="available") s<<" — "<<md(stats.at("reason"));
    s<<".\n\n";
    if(stats.at("dsr_status")=="available") s<<"Daily Sharpe benchmark: "<<decimal(stats.at("benchmark_daily_sharpe"))<<". N_eff uses the participation ratio of the return-correlation eigenvalues.\n\n| Card | Experiment | Verdict | Annualized SR (252) | Skewness | Kurtosis | DSR |\n|---|---|---|---:|---:|---:|---:|\n";
    for(const auto& r:stats.at("leaderboard")) s<<"| "<<md(r.at("card_id"))<<" | "<<md(r.at("experiment_id"))<<" | "<<md(r.at("verdict"))<<" | "<<decimal(r.at("annualized_sharpe_252"))<<" | "<<decimal(r.at("skewness"))<<" | "<<decimal(r.at("kurtosis"))<<" | "<<decimal(r.at("dsr"))<<" |\n";
    s<<"\n## Latest evidence card index (last ingested first)\n\nFull JSON cards are embedded in "<<md((state_dir.empty()?fs::path(registry_name):fs::absolute(state_dir)/registry_name).generic_string())<<" at the indicated line.\n\n| Card | Created (Beijing) | Hypothesis | Dev max | Git SHA | Registry line |\n|---|---|---|---|---|---:|\n";
    for(std::size_t i=state.cards.size();i>0;--i) {const auto& c=state.cards[i-1];s<<"| "<<md(c.at("card_id"))<<" | "<<md(c.at("created_at"))<<" | "<<md(c.at("hypothesis_id"))<<" | "<<md(c.at("data_scope").at("date_max"))<<" | "<<md(c.at("git_sha"))<<" | "<<i<<" |\n";}
    return s.str();
}
void write_dashboard(const fs::path& output,const State& state,const fs::path& state_dir) {
    if(output.filename()==registry_name || output.filename()==ledger_name || output.filename()==".ingest.pending" || output.filename()==".research_os.lock") throw std::runtime_error("dashboard cannot overwrite state files");
    if(!output.parent_path().empty()) fs::create_directories(output.parent_path());
    auto tmp=output; tmp+=".tmp";
    const auto rendered=dashboard(state,state_dir);
    write_file(tmp,rendered); fs::rename(tmp,output);
}
}
