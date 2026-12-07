#include "research_os.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <map>
#include <numeric>
#include <set>
#include <stdexcept>

namespace research_os {
namespace {
double normal_cdf(double x) { return 0.5 * std::erfc(-x / std::sqrt(2.0)); }
// Invert the survival function to avoid subtracting tiny tail probabilities from one.
double normal_inverse_survival(double p) {
    double lo=-40, hi=40;
    for (int iter=0;iter<120;++iter) {
        const double mid=(lo+hi)/2;
        if (0.5*std::erfc(mid/std::sqrt(2.0)) > p) lo=mid;
        else hi=mid;
    }
    return (lo+hi)/2;
}
struct Moments {
    double sharpe, skew, kurt;
    std::vector<long double> unit;
};
Moments moments(const std::vector<double>& x) {
    // Scale first, avoiding overflow in powers and sums for valid finite inputs.
    long double scale=0;
    for (auto v:x) scale=std::max(scale,std::abs(static_cast<long double>(v)));
    if (scale==0) throw std::runtime_error("constant return series");
    std::vector<long double> y;
    for(auto v:x) y.push_back(v/scale);
    const long double n=y.size();
    const long double mean=std::accumulate(y.begin(),y.end(),0.0L)/n;
    long double m2=0,m3=0,m4=0;
    for(auto& v:y) { v-=mean; const auto q=v*v; m2+=q; m3+=q*v; m4+=q*q; }
    if (m2<=0) throw std::runtime_error("constant return series");
    const auto norm=std::sqrt(m2), sd=std::sqrt(m2/n);
    Moments m{static_cast<double>(mean/std::sqrt(m2/(n-1))),static_cast<double>(m3/n/(sd*sd*sd)),static_cast<double>(m4/n/(sd*sd*sd*sd)),{}};
    for(auto v:y) m.unit.push_back(v/norm);
    if (!std::isfinite(m.sharpe) || !std::isfinite(m.skew) || !std::isfinite(m.kurt)) throw std::runtime_error("non-finite estimated moments");
    return m;
}
}

std::vector<double> eigenvalues(Matrix a) {
    const auto n=a.size();
    if (n==0) throw std::runtime_error("empty matrix");
    for (const auto& r:a) if(r.size()!=n) throw std::runtime_error("matrix not square");
    double scale=1;
    for(std::size_t i=0;i<n;++i) for(std::size_t j=0;j<n;++j) {
        if(!std::isfinite(a[i][j])) throw std::runtime_error("non-finite matrix");
        scale=std::max(scale,std::abs(a[i][j]));
        if(std::abs(a[i][j]-a[j][i])>1e-12*std::max({1.0,std::abs(a[i][j]),std::abs(a[j][i])})) throw std::runtime_error("matrix not symmetric");
    }
    const double tol=1e-12*scale;
    bool converged=false;
    // Cyclic Jacobi sweeps: orthogonal similarity rotations annihilate off-diagonals.
    for(int sweep=0;sweep<100;++sweep) {
        double largest=0;
        for(std::size_t p=0;p<n;++p) for(std::size_t q=p+1;q<n;++q) {
            const double apq=a[p][q]; largest=std::max(largest,std::abs(apq));
            if(std::abs(apq)<=tol) continue;
            const double tau=(a[q][q]-a[p][p])/(2*apq);
            const double t=std::copysign(1.0,tau)/(std::abs(tau)+std::hypot(1.0,tau));
            const double c=1/std::hypot(1.0,t), s=t*c;
            a[p][p]-=t*apq; a[q][q]+=t*apq; a[p][q]=a[q][p]=0;
            for(std::size_t k=0;k<n;++k) if(k!=p && k!=q) {
                const auto x=a[k][p], y=a[k][q];
                a[k][p]=a[p][k]=c*x-s*y; a[k][q]=a[q][k]=s*x+c*y;
            }
        }
        if(largest<=tol) { converged=true; break; }
    }
    if(!converged) throw std::runtime_error("Jacobi eigenvalue solver did not converge");
    std::vector<double> values;
    for(std::size_t i=0;i<n;++i) values.push_back(a[i][i]);
    std::sort(values.begin(),values.end(),std::greater<>());
    return values;
}
double effective_tests(const std::vector<double>& values) {
    if(values.empty()) throw std::runtime_error("empty spectrum");
    double total=0,squares=0;
    for(auto v:values) {
        if(!std::isfinite(v) || v < -1e-9*values.size()) throw std::runtime_error("not a PSD spectrum");
        v=std::max(0.0,v); total+=v; squares+=v*v;
    }
    if(!(squares>0) || !std::isfinite(squares)) throw std::runtime_error("degenerate spectrum");
    const double n=std::clamp(total*total/squares,1.0,static_cast<double>(values.size()));
    if(std::abs(n-1)<1e-10) return 1;
    if(std::abs(n-values.size())<1e-10) return static_cast<double>(values.size());
    return n;
}
double expected_max_sharpe(double n_eff,double sigma) {
    if(!std::isfinite(n_eff)||n_eff<1||!std::isfinite(sigma)||sigma<0) throw std::runtime_error("invalid expected-max inputs");
    if(n_eff==1 || sigma==0) return 0;
    constexpr double gamma=0.5772156649015328606;
    constexpr double e=2.7182818284590452354;
    // Paper's extreme-value approximation is negative close to the singleton
    // boundary for fractional effective N. Null maximum cannot be negative.
    return sigma*std::max(0.0,(1-gamma)*normal_inverse_survival(1/n_eff)+gamma*normal_inverse_survival(1/(n_eff*e)));
}
double deflated_sharpe(double sr,double benchmark,std::size_t observations,double skewness,double kurtosis) {
    if(observations<2 || !std::isfinite(sr) || !std::isfinite(benchmark) || !std::isfinite(skewness) || !std::isfinite(kurtosis)) throw std::runtime_error("invalid DSR moments");
    const long double s=sr;
    const long double variance=1-skewness*s+(kurtosis-1)*s*s/4;
    if(!(variance>0) || !std::isfinite(variance)) throw std::runtime_error("nonpositive Sharpe estimator variance");
    return normal_cdf(static_cast<double>((s-benchmark)*std::sqrt(static_cast<long double>(observations-1))/std::sqrt(variance)));
}

Json statistics(const std::vector<Json>& cards) {
    Json out={{"schema_version","research_statistics.v1"},{"registered_experiments",cards.size()},{"reported_trials",0},{"n_eff",nullptr},{"dsr_status","unavailable"},{"reason",""},{"common_dates",Json::array()},{"eigenvalues",Json::array()},{"leaderboard",Json::array()}};
    std::uint64_t trials=0;
    std::vector<Json> candidates;
    for(const auto& c:cards) {
        validate_card(c);
        const auto t=c.at("data_scope").at("trial_count").get<std::uint64_t>();
        if(t>std::numeric_limits<std::uint64_t>::max()-trials) throw std::runtime_error("trial_count overflow");
        trials+=t;
        if(t>0) candidates.push_back(c);
    }
    out["reported_trials"]=trials;
    out["candidate_experiments"]=candidates.size();
    out["zero_trial_diagnostics"]=cards.size()-candidates.size();
    out["all_trials_represented"]=trials==candidates.size();
    if(candidates.empty()) { out["reason"]="no positive-trial candidate experiments"; return out; }
    std::vector<std::map<std::string,double>> series;
    for(const auto& c:candidates) {
        const auto& s=c.at("daily_returns_series"); std::map<std::string,double> row;
        for(std::size_t i=0;i<s.at("dates").size();++i) row.emplace(s.at("dates")[i].get<std::string>(),s.at("net_returns")[i].get<double>());
        series.push_back(std::move(row));
    }
    std::vector<std::string> common;
    for(const auto& [d,_]:series.front()) if(std::all_of(series.begin(),series.end(),[&](const auto& s){return s.contains(d);})) common.push_back(d);
    out["common_dates"]=common;
    if(common.size()<4) { out["reason"]="fewer than four common observed dates; no missing return filling"; return out; }
    std::vector<Moments> ms;
    for(std::size_t i=0;i<series.size();++i) {
        std::vector<double> vals;
        for(const auto& d:common) vals.push_back(series[i].at(d));
        try { ms.push_back(moments(vals)); }
        catch(const std::runtime_error& err) { out["reason"]=candidates[i].at("card_id").get<std::string>()+": "+err.what(); return out; }
    }
    Matrix correlation(candidates.size(),std::vector<double>(candidates.size(),1));
    for(std::size_t i=0;i<ms.size();++i) for(std::size_t j=i+1;j<ms.size();++j) {
        const auto v=std::inner_product(ms[i].unit.begin(),ms[i].unit.end(),ms[j].unit.begin(),0.0L);
        correlation[i][j]=correlation[j][i]=std::clamp(static_cast<double>(v),-1.0,1.0);
    }
    const auto eig=eigenvalues(correlation); const auto neff=effective_tests(eig);
    out["eigenvalues"]=eig; out["n_eff"]=neff;
    // Missing trial return series mean the family-wide DSR is not identifiable.
    if(trials!=candidates.size()) { out["reason"]="reported trials exceed represented return series; cannot certify DSR"; return out; }
    long double mean=0,var=0;
    for(const auto& m:ms) mean+=m.sharpe;
    mean/=ms.size();
    for(const auto& m:ms) { const auto d=m.sharpe-mean; var+=d*d; }
    const double sigma=ms.size()>1?static_cast<double>(std::sqrt(var/(ms.size()-1))):0;
    const auto benchmark=expected_max_sharpe(neff,sigma);
    if(!std::isfinite(benchmark)) throw std::runtime_error("non-finite DSR benchmark");
    out["sharpe_cross_trial_sample_std"]=sigma; out["benchmark_daily_sharpe"]=benchmark;
    std::vector<Json> rows;
    for(std::size_t i=0;i<ms.size();++i) {
        const auto& m=ms[i]; const auto& card=candidates[i];
        rows.push_back({{"card_id",card.at("card_id")},{"experiment_id",card.at("experiment_id")},{"hypothesis_id",card.at("hypothesis_id")},{"verdict",card.at("verdict").at("status")},{"daily_sharpe",m.sharpe},{"annualized_sharpe_252",m.sharpe*std::sqrt(252.0)},{"skewness",m.skew},{"kurtosis",m.kurt},{"dsr",deflated_sharpe(m.sharpe,benchmark,common.size(),m.skew,m.kurt)}});
    }
    std::sort(rows.begin(),rows.end(),[](const Json& a,const Json& b){if(a.at("dsr")!=b.at("dsr")) return a.at("dsr")>b.at("dsr"); return a.at("card_id")<b.at("card_id");});
    out["leaderboard"]=rows; out["dsr_status"]="available"; out["reason"]="";
    return out;
}
}
