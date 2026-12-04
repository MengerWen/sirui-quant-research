#pragma once

#include "metrics.hpp"
#include <chrono>

// Stable public LightGBM C ABI, using the pinned server wheel's native shared library.
extern "C" {
const char* LGBM_GetLastError();
int LGBM_SetMaxThreads(int);
int LGBM_DatasetCreateFromMat(const void*,int,std::int32_t,std::int32_t,int,const char*,void*,void**);
int LGBM_DatasetSetField(void*,const char*,const void*,int,int);
int LGBM_DatasetFree(void*);
int LGBM_BoosterCreate(void*,const char*,void**);
int LGBM_BoosterCreateFromModelfile(const char*,int*,void**);
int LGBM_BoosterUpdateOneIter(void*,int*);
int LGBM_BoosterPredictForMat(void*,const void*,int,std::int32_t,std::int32_t,int,int,int,int,
                              const char*,std::int64_t*,double*);
int LGBM_BoosterSaveModel(void*,int,int,int,const char*);
int LGBM_BoosterFree(void*);
}

namespace stage1c {
using Scores = std::vector<std::vector<double>>;
struct Arm {
    int focus;
    std::vector<int> cols;
    bool residual;
};
inline std::vector<int> base_features() {
    std::vector<int> result(344);
    std::iota(result.begin(), result.end(), 0);
    return result;
}

inline void lgb_check(int code) {
    if (code) throw std::runtime_error(LGBM_GetLastError());
}
constexpr int dtype_float32=0, normal_prediction=0;

inline std::string params(int threads) {
    // An a priori compact family shared by every arm, independent of all returns.
    return "objective=regression metric=none learning_rate=0.08 num_leaves=15 max_depth=5 "
           "min_data_in_leaf=200 max_bin=31 bin_construct_sample_cnt=50000 lambda_l2=10 "
           "verbosity=-1 deterministic=true force_col_wise=true seed=20261204 "
           "feature_pre_filter=false num_threads=" + std::to_string(threads);
}

inline std::pair<std::vector<float>, std::vector<std::size_t>>
prediction_matrix(const Day& day, int h, const std::vector<int>& cols) {
    std::vector<float> values;
    std::vector<std::size_t> positions;
    values.reserve(day.stocks.size()*cols.size());
    const auto width = day.x.size()/day.stocks.size();
    for (std::size_t i=0;i<day.stocks.size();++i) {
        if (!day.stocks[i].labels[h].eligible) continue;
        positions.push_back(i);
        for (const auto c:cols) values.push_back(day.x[i*width+c]);
    }
    return {std::move(values),std::move(positions)};
}
inline std::vector<double> predict(void* booster, const Day& day, int h, const std::vector<int>& cols,
                                   int threads) {
    const auto [matrix,where] = prediction_matrix(day,h,cols);
    std::vector<double> output(day.stocks.size(), missing), fitted(where.size());
    if (where.empty()) return output;
    std::int64_t written=0;
    const auto parameters="num_threads="+std::to_string(threads);
    lgb_check(LGBM_BoosterPredictForMat(booster,matrix.data(),dtype_float32,where.size(),cols.size(),
                                    1,normal_prediction,0,-1,parameters.c_str(),&written,fitted.data()));
    require(written==static_cast<std::int64_t>(where.size()),"Unexpected prediction row count");
    for (std::size_t i=0;i<where.size();++i) {
        require(std::isfinite(fitted[i]),"Nonfinite eligible prediction");
        output[where[i]]=fitted[i];
    }
    return output;
}

inline Scores fit(const std::vector<Day>& data, int h, const Arm& arm, std::size_t train_end,
                  std::size_t valid_start, std::size_t valid_end, int threads,
                  const fs::path& model_path={}) {
    require(train_end < valid_start && train_end > 0 && valid_end <= data.size(),
            "Training window must leave a full purged trading session");
    require(data[train_end-1].date <= dev_end, "Model cannot consume later segments");
    require(arm.cols.size() >= 344, "Arm omitted original contracted feature columns");
    const auto began=std::chrono::steady_clock::now();
    std::vector<float> matrix, label, weight;
    std::size_t reserve=0;
    for (std::size_t t=0;t<train_end;++t) reserve+=data[t].stocks.size();
    matrix.reserve(reserve*arm.cols.size());
    label.reserve(reserve);
    weight.reserve(reserve);
    for (std::size_t t=0;t<train_end;++t) {
        const auto& day=data[t];
        const auto width=day.x.size()/day.stocks.size();
        const auto& residual=day.residual[h];
        require(residual.size()==day.stocks.size(),"Training residual support missing");
        std::vector<double> top;
        double head=missing;
        if (arm.focus>1) {
            for (auto v:residual) if (std::isfinite(v)) top.push_back(v);
            if (!top.empty()) {
                auto index=top.size()-((top.size()*5+99)/100);
                std::nth_element(top.begin(),top.begin()+index,top.end());
                head=std::max(top[index],0.);
            }
        }
        for (std::size_t i=0;i<day.stocks.size();++i) {
            const auto& l=day.stocks[i].labels[h];
            if (!l.eligible || l.no_long || !std::isfinite(l.raw) || !std::isfinite(residual[i])) continue;
            label.push_back(arm.residual ? residual[i] : l.raw*10'000.);
            weight.push_back(arm.focus>1 && residual[i]>=head && residual[i]>0 ? arm.focus : 1);
            for (const auto c:arm.cols) matrix.push_back(day.x[i*width+c]);
        }
    }
    require(!label.empty() && label.size()<=std::numeric_limits<std::int32_t>::max(),
            "Invalid training row count");
    auto p=params(threads);
    void* handle=nullptr;
    lgb_check(LGBM_DatasetCreateFromMat(matrix.data(),dtype_float32,label.size(),arm.cols.size(),
                                      1,p.c_str(),nullptr,&handle));
    std::unique_ptr<void, decltype(&LGBM_DatasetFree)> dataset(handle,&LGBM_DatasetFree);
    const auto binned=std::chrono::steady_clock::now();
    std::vector<float>().swap(matrix);
    lgb_check(LGBM_DatasetSetField(dataset.get(),"label",label.data(),label.size(),dtype_float32));
    if (arm.focus>1)
        lgb_check(LGBM_DatasetSetField(dataset.get(),"weight",weight.data(),weight.size(),dtype_float32));
    void* raw=nullptr;
    lgb_check(LGBM_BoosterCreate(dataset.get(),p.c_str(),&raw));
    std::unique_ptr<void,decltype(&LGBM_BoosterFree)> booster(raw,&LGBM_BoosterFree);
    int rounds=0;
    for (;rounds<48;++rounds) {
        int stopped=0;
        lgb_check(LGBM_BoosterUpdateOneIter(booster.get(),&stopped));
        require(!stopped,"Compact model stopped before its fixed iteration count");
    }
    if (!model_path.empty()) {
        const auto scratch=model_path.string()+".partial";
        lgb_check(LGBM_BoosterSaveModel(booster.get(),0,-1,0,scratch.c_str()));
        fs::rename(scratch,model_path);
    }
    Scores output;
    for (auto t=valid_start;t<valid_end;++t) output.push_back(predict(booster.get(),data[t],h,arm.cols,threads));
    const auto ended=std::chrono::steady_clock::now();
    std::cout << Json({{"stage","fit"},{"horizon",horizons[h]},{"fit_through",data[train_end-1].date},
        {"purged",data[train_end].date},{"first_prediction",valid_start<data.size()?data[valid_start].date:"frozen"},
        {"weights",arm.focus},{"residual",arm.residual},{"features",arm.cols.size()},{"rows",label.size()},
        {"binning_seconds",std::chrono::duration<double>(binned-began).count()},
        {"total_seconds",std::chrono::duration<double>(ended-began).count()}}).dump() << std::endl;
    return output;
}

inline Scores load_and_predict(const std::vector<Day>& data, int h, const std::vector<int>& cols,
                               const fs::path& path, int threads) {
    void* model=nullptr;
    int rounds=0;
    lgb_check(LGBM_BoosterCreateFromModelfile(path.string().c_str(),&rounds,&model));
    std::unique_ptr<void,decltype(&LGBM_BoosterFree)> booster(model,&LGBM_BoosterFree);
    require(rounds==48,"Frozen model iterations differ");
    Scores scores;
    for (const auto& day:data) scores.push_back(predict(booster.get(),day,h,cols,threads));
    return scores;
}

struct Covariance {
    double sx=0,sy=0,sxx=0,syy=0,sxy=0;
    std::size_t n=0;
    void add(double x,double y) {
        if (!std::isfinite(x)||!std::isfinite(y)) return;
        ++n;sx+=x;sy+=y;sxx+=x*x;syy+=y*y;sxy+=x*y;
    }
    double r() const {
        if (n<24) return missing;
        const auto vx=sxx-sx*sx/n, vy=syy-sy*sy/n;
        return vx>0&&vy>0 ? (sxy-sx*sy/n)/std::sqrt(vx*vy) : missing;
    }
};

class ExpandingScreen {
public:
    ExpandingScreen(std::vector<std::string> names, std::vector<std::string> groups)
        : names_(std::move(names)), groups_(std::move(groups)),
          covariances_(names_.size()*(344+names_.size())), coverage_(names_.size()) {}
    void observe(const Day& day) {
        const auto width=344+names_.size();
        require(day.x.size()==width*day.stocks.size(),"Unexpected screening matrix width");
        ++days_;
        // Uniform positions rounded through the fixed ordered cross section.
        for (std::size_t j=0;j<32;++j) {
            const auto i=(j*day.stocks.size()+day.stocks.size()/2)/32;
            if (!day.stocks[i].labels[0].eligible && !day.stocks[i].labels[1].eligible) continue;
            ++samples_;
            auto const* values=day.x.data()+i*width;
            for (std::size_t a=0;a<names_.size();++a) {
                const auto v=values[344+a];
                if (!std::isfinite(v)) continue;
                ++coverage_[a];
                for (std::size_t b=0;b<width;++b) covariances_[a*width+b].add(v,values[b]);
            }
        }
    }
    std::map<std::string,std::vector<int>> select(Json& evidence) const {
        std::map<std::string,std::vector<int>> result;
        evidence=Json::array();
        const auto width=344+names_.size();
        for (std::size_t a=0;a<names_.size();++a) {
            const auto& group=groups_[a];
            auto& selected=result[group];
            double highest=0.;
            for (std::size_t b=0;b<344;++b) {
                const auto r=covariances_[a*width+b].r();
                if (std::isfinite(r)) highest=std::max(highest,std::abs(r));
            }
            for (const auto col:selected) {
                const auto r=covariances_[a*width+col].r();
                if (std::isfinite(r)) highest=std::max(highest,std::abs(r));
            }
            const double coverage=samples_?double(coverage_[a])/samples_:0.;
            const bool retain=days_>=10 && coverage>=0.25 && highest<0.9;
            if (retain) selected.push_back(344+a);
            evidence.push_back({{"name",names_[a]},{"group",group},{"shared_observations",coverage_[a]},
                                {"coverage",coverage},{"max_sample_abs_corr",highest},{"retained",retain}});
        }
        return result;
    }
private:
    std::vector<std::string> names_,groups_;
    std::vector<Covariance> covariances_;
    std::vector<std::size_t> coverage_;
    std::size_t days_=0,samples_=0;
};

}  // namespace stage1c
