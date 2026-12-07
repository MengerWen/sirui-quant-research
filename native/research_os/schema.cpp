#include "research_os.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <fstream>
#include <regex>
#include <set>
#include <stdexcept>

namespace research_os {
namespace {
[[noreturn]] void bad(const std::string& path, const std::string& reason) {
    throw std::runtime_error(path + ": " + reason);
}
using SV = std::string_view;
void object(const Json& j, const std::string& path, std::initializer_list<SV> keys) {
    if (!j.is_object()) bad(path, "expected object");
    for (auto key : keys) if (!j.contains(key)) bad(path + "." + std::string(key), "missing field");
    for (auto it = j.begin(); it != j.end(); ++it) {
        if (it.key() == "extra") {
            if (!it->is_object()) bad(path + ".extra", "expected object");
        } else if (std::find(keys.begin(), keys.end(), it.key()) == keys.end()) {
            bad(path + "." + it.key(), "undeclared field (use extra)");
        }
    }
}
void all_finite(const Json& j, const std::string& path) {
    if (j.is_number() && !std::isfinite(j.get<double>())) bad(path, "non-finite number");
    if (j.is_object() || j.is_array())
        for (auto it = j.begin(); it != j.end(); ++it) all_finite(*it, path + "." + (j.is_object() ? it.key() : "[]"));
}
const std::string& str(const Json& j, const std::string& path, bool nonempty = true) {
    if (!j.is_string()) bad(path, "expected string");
    auto& s = j.get_ref<const std::string&>();
    if (nonempty && s.find_first_not_of(" \t\r\n") == std::string::npos) bad(path, "empty string");
    return s;
}
void fields_string(const Json& j, const std::string& path, std::initializer_list<SV> keys) {
    for (auto k : keys) str(j.at(k), path + "." + std::string(k));
}
void num(const Json& j, const std::string& path) {
    if (!j.is_number() || !std::isfinite(j.get<double>())) bad(path, "expected finite number");
}
void fields_num(const Json& j, const std::string& path, std::initializer_list<SV> keys) {
    for (auto k : keys) num(j.at(k), path + "." + std::string(k));
}
std::uint64_t count(const Json& j, const std::string& path, std::uint64_t minimum = 0) {
    if (!j.is_number_integer() || (!j.is_number_unsigned() && j.get<std::int64_t>() < 0)) bad(path, "expected nonnegative integer");
    auto value = j.get<std::uint64_t>();
    if (value < minimum) bad(path, "below minimum");
    return value;
}
void boolean(const Json& j, const std::string& path, bool must_pass = false) {
    if (!j.is_boolean()) bad(path, "expected boolean");
    if (must_pass && !j.get<bool>()) bad(path, "mandatory gate failed");
}
template <class Range> void one_of(const Json& j, const std::string& path, const Range& options) {
    const auto& value = str(j, path);
    if (std::find(std::begin(options), std::end(options), value) == std::end(options)) bad(path, "invalid enum");
}
void literal(const Json& j, const std::string& path, SV expected) {
    if (str(j, path) != expected) bad(path, "expected " + std::string(expected));
}
void array(const Json& j, const std::string& path) {
    if (!j.is_array()) bad(path, "expected array");
}
std::string date(const Json& j, const std::string& path) {
    auto value = str(j, path);
    static const std::regex pattern(R"([0-9]{4}-[0-9]{2}-[0-9]{2})");
    if (!std::regex_match(value, pattern)) bad(path, "expected YYYY-MM-DD");
    const std::chrono::year_month_day ymd{std::chrono::year(std::stoi(value.substr(0,4))),
        std::chrono::month(std::stoi(value.substr(5,2))), std::chrono::day(std::stoi(value.substr(8,2)))};
    if (!ymd.ok() || value.substr(0,4) == "0000") bad(path, "invalid Gregorian date");
    return value;
}
void date_range(const Json& j, const std::string& path, SV min, SV max) {
    auto a = date(j.at("date_min"), path + ".date_min");
    auto b = date(j.at("date_max"), path + ".date_max");
    if (a > b || a < min || b > max) bad(path, "date range outside permitted scope or inverted");
}
}

Json parse_json(std::string_view text) {
    std::vector<std::set<std::string>> keys;
    auto cb = [&](int, Json::parse_event_t event, Json& value) {
        if (event == Json::parse_event_t::object_start) keys.emplace_back();
        if (event == Json::parse_event_t::key && !keys.back().insert(value.get<std::string>()).second)
            bad(value.get<std::string>(), "duplicate JSON key");
        if (event == Json::parse_event_t::object_end) keys.pop_back();
        return true;
    };
    return Json::parse(text.begin(), text.end(), cb);
}
Json read_json(const fs::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) bad(path.string(), "cannot open");
    std::string text((std::istreambuf_iterator<char>(in)), {});
    if (in.bad()) bad(path.string(), "read failed");
    return parse_json(text);
}

void validate_card(const Json& c) {
    object(c,"card",{"schema_version","card_id","experiment_id","hypothesis_id","created_at","git_sha","engine_version","coordinates","data_scope","ci_gates","attribution","conditional_slices","regime_decay","capacity_surface","daily_returns_series","verdict"});
    all_finite(c,"card");
    literal(c.at("schema_version"),"schema_version","evidence_card.v1");
    fields_string(c,"card",{"card_id","experiment_id","hypothesis_id","created_at","git_sha","engine_version"});
    static const std::regex hex(R"([0-9a-fA-F]{40})");
    if (!std::regex_match(str(c.at("git_sha"),"git_sha"),hex)) bad("git_sha","expected 40 hex digits");
    const auto& t = str(c.at("created_at"),"created_at");
    static const std::regex ts(R"([0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]+)?\+08:00)");
    if (!std::regex_match(t,ts)) bad("created_at","expected ISO-8601 Beijing timestamp with +08:00");
    date(t.substr(0,10),"created_at");
    const auto& co = c.at("coordinates");
    object(co,"coordinates",{"information_source","horizon_bucket","execution_channel","role","explore_exploit"});
    one_of(co.at("information_source"),"coordinates.information_source",sources);
    one_of(co.at("horizon_bucket"),"coordinates.horizon_bucket",horizons);
    one_of(co.at("execution_channel"),"coordinates.execution_channel",channels);
    one_of(co.at("role"),"coordinates.role",roles);
    one_of(co.at("explore_exploit"),"coordinates.explore_exploit",quadrants);
    const auto& d = c.at("data_scope");
    object(d,"data_scope",{"split","date_min","date_max","trading_days","universe","mixed_container_io_filtered","trial_count"});
    literal(d.at("split"),"data_scope.split","dev_only");
    date_range(d,"data_scope","0001-01-01","2025-09-30");
    const auto min = d.at("date_min").get<std::string>(), max = d.at("date_max").get<std::string>();
    const auto days = count(d.at("trading_days"),"data_scope.trading_days",1);
    const auto trials = count(d.at("trial_count"),"data_scope.trial_count");
    str(d.at("universe"),"data_scope.universe");
    boolean(d.at("mixed_container_io_filtered"),"data_scope.mixed_container_io_filtered");
    const auto& g = c.at("ci_gates");
    object(g,"ci_gates",{"causal_truncation_bit_exact","causal_truncation_max_abs_diff","placebo_time_shift_passed","placebo_time_shift_ic","placebo_cross_section_passed","placebo_cross_section_ic","halt_known_fail_closed_verified","industry_t_minus_1_verified","missing_return_no_zero_fill_verified","tail_window_1428_1457_verified"});
    for (auto k : {"causal_truncation_bit_exact","placebo_time_shift_passed","placebo_cross_section_passed","halt_known_fail_closed_verified","industry_t_minus_1_verified","missing_return_no_zero_fill_verified","tail_window_1428_1457_verified"}) boolean(g.at(k),std::string("ci_gates.")+k,true);
    fields_num(g,"ci_gates",{"causal_truncation_max_abs_diff","placebo_time_shift_ic","placebo_cross_section_ic"});
    if (g.at("causal_truncation_max_abs_diff") != 0.0) bad("ci_gates.causal_truncation_max_abs_diff","inconsistent with bit-exact gate");
    const auto& a = c.at("attribution");
    object(a,"attribution",{"raw","industry_neutral","full_risk_idio"});
    for (auto k : {"raw","industry_neutral","full_risk_idio"}) {
        const auto& row = a.at(k); const auto p = std::string("attribution.") + k;
        if (std::string_view(k) == "full_risk_idio") {
            object(row,p,{"ann_return","sharpe","ic_mean","ic_ir","max_drawdown","turnover_daily","incremental_residual_tstat"});
            num(row.at("incremental_residual_tstat"),p+".incremental_residual_tstat");
        } else object(row,p,{"ann_return","sharpe","ic_mean","ic_ir","max_drawdown","turnover_daily"});
        fields_num(row,p,{"ann_return","sharpe","ic_mean","ic_ir","max_drawdown","turnover_daily"});
    }
    const auto& slices = c.at("conditional_slices"); array(slices,"conditional_slices");
    for (const auto& s : slices) {
        object(s,"conditional_slices[]",{"dimension","bucket","n_obs","ic_mean","sharpe","ann_return"});
        one_of(s.at("dimension"),"conditional_slices[].dimension",std::array<SV,4>{"volatility","liquidity","market_cap","regime"});
        str(s.at("bucket"),"conditional_slices[].bucket"); count(s.at("n_obs"),"conditional_slices[].n_obs");
        fields_num(s,"conditional_slices[]",{"ic_mean","sharpe","ann_return"});
    }
    const auto& r = c.at("regime_decay");
    object(r,"regime_decay",{"rule_regime","valid_when","slope_per_year","subperiods"});
    fields_string(r,"regime_decay",{"rule_regime","valid_when"}); num(r.at("slope_per_year"),"regime_decay.slope_per_year");
    array(r.at("subperiods"),"regime_decay.subperiods");
    for (const auto& s : r.at("subperiods")) {
        object(s,"regime_decay.subperiods[]",{"label","date_min","date_max","sharpe","ic_mean"});
        str(s.at("label"),"regime_decay.subperiods[].label"); date_range(s,"regime_decay.subperiods[]",min,max);
        fields_num(s,"regime_decay.subperiods[]",{"sharpe","ic_mean"});
    }
    const auto& cap = c.at("capacity_surface");
    object(cap,"capacity_surface",{"points","inflection_marginal_return_q_cny","inflection_marginal_sharpe_q_cny"});
    fields_num(cap,"capacity_surface",{"inflection_marginal_return_q_cny","inflection_marginal_sharpe_q_cny"});
    array(cap.at("points"),"capacity_surface.points");
    for (const auto& p : cap.at("points")) {
        object(p,"capacity_surface.points[]",{"q_notional_cny","tau_exec_sec","net_ann_return","net_sharpe","marginal_return","marginal_sharpe","fill_rate"});
        fields_num(p,"capacity_surface.points[]",{"q_notional_cny","tau_exec_sec","net_ann_return","net_sharpe","marginal_return","marginal_sharpe","fill_rate"});
    }
    const auto& dr = c.at("daily_returns_series");
    object(dr,"daily_returns_series",{"dates","net_returns"});
    const auto& dates = dr.at("dates"); const auto& returns = dr.at("net_returns");
    array(dates,"daily_returns_series.dates"); array(returns,"daily_returns_series.net_returns");
    if (dates.empty() || dates.size() != returns.size() || dates.size() > days) bad("daily_returns_series","invalid lengths or exceeds trading_days");
    std::string previous;
    for (std::size_t i=0;i<dates.size();++i) {
        auto current = date(dates[i],"daily_returns_series.dates[]");
        if (current < min || current > max || current <= previous) bad("daily_returns_series.dates[]","out of scope, duplicate or unordered");
        previous = current; num(returns[i],"daily_returns_series.net_returns[]");
    }
    const auto& v = c.at("verdict");
    object(v,"verdict",{"status","death_reason","notes"});
    one_of(v.at("status"),"verdict.status",std::array<SV,3>{"accept","reject","diagnostic_only"});
    if (trials == 0 && (v.at("status") != "diagnostic_only" || co.at("role") != "structural_diagnostic"))
        bad("data_scope.trial_count", "zero allowed only for structural_diagnostic / diagnostic_only");
    if (!v.at("death_reason").is_null()) str(v.at("death_reason"),"verdict.death_reason");
    str(v.at("notes"),"verdict.notes",false);
}
}
