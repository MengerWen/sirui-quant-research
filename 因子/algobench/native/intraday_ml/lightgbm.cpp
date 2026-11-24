#include "engine.hpp"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <iterator>
#include <memory>
#include <set>
#include <sstream>
#include <stdexcept>
#include <type_traits>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#else
#include <dlfcn.h>
#endif

#ifdef C1_LIGHTGBM_HEADER
#include <LightGBM/c_api.h>
#endif

namespace c1 {
namespace {

class Library {
public:
    explicit Library(const fs::path& path) {
#ifdef _WIN32
        handle_ = LoadLibraryExW(fs::absolute(path).c_str(), nullptr,
                                LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
        if (!handle_) throw std::runtime_error("LoadLibraryExW failed: " + std::to_string(GetLastError()));
#else
        handle_ = dlopen(fs::absolute(path).c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!handle_) throw std::runtime_error(std::string("dlopen: ") + dlerror());
#endif
    }

    ~Library() {
#ifdef _WIN32
        FreeLibrary(handle_);
#else
        dlclose(handle_);
#endif
    }

    Library(const Library&) = delete;
    Library& operator=(const Library&) = delete;

    template <class Function>
    Function require(const char* name) const {
#ifdef _WIN32
        auto symbol = GetProcAddress(handle_, name);
#else
        auto symbol = dlsym(handle_, name);
#endif
        if (!symbol) throw std::runtime_error(std::string("LightGBM C API is missing ") + name);
        return reinterpret_cast<Function>(symbol);
    }

private:
#ifdef _WIN32
    HMODULE handle_ = nullptr;
#else
    void* handle_ = nullptr;
#endif
};

// ABI from LightGBM 4.6.0 include/LightGBM/c_api.h. If its headers are
// available, C1_LIGHTGBM_HEADER also checks the signatures at compile time.
using Handle = void*;
constexpr int float32 = 0, float64 = 1, int32 = 2, raw_score = 1;
#define C1_API(field, name, ...) \
    using field##_ptr = __VA_ARGS__; \
    C1_CHECK_API(field##_ptr, name) \
    const field##_ptr field = library.require<field##_ptr>(#name)
#ifdef C1_LIGHTGBM_HEADER
#define C1_CHECK_API(type, name) static_assert(std::is_same_v<type, decltype(&::name)>);
#else
#define C1_CHECK_API(type, name)
#endif

struct Api {
    explicit Api(const fs::path& path) : library(path) {}

    void check(int status, const char* operation) const {
        if (status != 0) throw std::runtime_error(std::string(operation) + ": " + last_error());
    }

    const Library library;
    C1_API(last_error, LGBM_GetLastError, const char* (*)());
    C1_API(dataset_create, LGBM_DatasetCreateFromMat,
           int (*)(const void*, int, int32_t, int32_t, int, const char*, Handle, Handle*));
    C1_API(dataset_set, LGBM_DatasetSetField, int (*)(Handle, const char*, const void*, int, int));
    C1_API(dataset_free, LGBM_DatasetFree, int (*)(Handle));
    C1_API(booster_create, LGBM_BoosterCreate, int (*)(Handle, const char*, Handle*));
    C1_API(booster_free, LGBM_BoosterFree, int (*)(Handle));
    C1_API(booster_update, LGBM_BoosterUpdateOneIter, int (*)(Handle, int*));
    C1_API(booster_iteration, LGBM_BoosterGetCurrentIteration, int (*)(Handle, int*));
    C1_API(booster_classes, LGBM_BoosterGetNumClasses, int (*)(Handle, int*));
    C1_API(booster_save, LGBM_BoosterSaveModelToString,
           int (*)(Handle, int, int, int, int64_t, int64_t*, char*));
    C1_API(booster_load, LGBM_BoosterLoadModelFromString, int (*)(const char*, int*, Handle*));
    C1_API(booster_predict, LGBM_BoosterPredictForMat,
           int (*)(Handle, const void*, int, int32_t, int32_t, int, int, int, int,
                   const char*, int64_t*, double*));
};
#undef C1_API
#undef C1_CHECK_API

using Parameters = std::map<std::string, std::string>;

std::string render(const Parameters& parameters) {
    std::string result;
    for (const auto& item : parameters) {
        if (!result.empty()) result += ' ';
        result += item.first + "=" + item.second;
    }
    return result;
}

Parameters parameters_for(const Training& training, const LightGbmConfig& config) {
    Parameters parameters{
        {"boosting", "gbdt"}, {"device_type", "cpu"}, {"objective", "regression_l2"},
        {"metric", "None"}, {"deterministic", "true"}, {"force_col_wise", "true"},
        {"force_row_wise", "false"}, {"use_quantized_grad", "false"}, {"feature_pre_filter", "false"},
        {"boost_from_average", "true"}, {"verbosity", "-1"}, {"max_bin", "255"},
        {"num_iterations", std::to_string(config.rounds)}, {"num_threads", std::to_string(config.threads)}
    };
    static const std::set<std::string> overrides{
        "objective", "alpha", "learning_rate", "num_leaves", "max_depth", "min_data_in_leaf",
        "max_bin", "feature_fraction", "bagging_fraction", "bagging_freq", "lambda_l1", "lambda_l2",
        "seed", "data_random_seed", "feature_fraction_seed", "bagging_seed", "drop_seed",
        "bagging_by_query", "bin_construct_sample_cnt", "min_data_in_bin"
    };
    for (const auto& item : config.parameters) {
        if (!overrides.count(item.first) || item.second.empty() ||
            item.second.find_first_not_of("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-+_.") != std::string::npos)
            throw std::runtime_error("unsupported LightGBM parameter: " + item.first);
        parameters[item.first] = item.second;
    }
    if (training.groups.empty()) {
        if (parameters.at("objective") != "regression_l2" && parameters.at("objective") != "huber")
            throw std::runtime_error("regression requires objective=regression_l2 or huber");
        if (parameters.at("objective") == "huber" && !parameters.count("alpha"))
            throw std::runtime_error("Huber requires the frozen alpha parameter");
        return parameters;
    }
    if (config.parameters.count("objective") && parameters.at("objective") != "lambdarank")
        throw std::runtime_error("relevance target requires objective=lambdarank");
    if (parameters.count("bagging_fraction") && std::stod(parameters.at("bagging_fraction")) < 1 &&
        (!parameters.count("bagging_by_query") || parameters.at("bagging_by_query") != "true"))
        throw std::runtime_error("a subsampled ranker must use bagging_by_query=true");

    const auto max_group = *std::max_element(training.groups.begin(), training.groups.end());
    parameters["objective"] = "lambdarank";
    parameters["lambdarank_norm"] = "true";
    parameters["lambdarank_truncation_level"] =
        std::to_string(static_cast<int>(std::ceil(max_group * config.quantile)) + 3);
    std::ostringstream gain_text;
    const auto gain = ranking_gain();
    gain_text << std::setprecision(std::numeric_limits<double>::max_digits10);
    for (std::size_t i = 0; i < gain.size(); ++i) {
        if (i != 0) gain_text << ',';
        gain_text << gain[i];
    }
    parameters["label_gain"] = gain_text.str();
    return parameters;
}

bool scalar_equal(const std::string& expected, const std::string& actual) {
    if (expected == actual || (expected == "true" && actual == "1") ||
        (expected == "false" && actual == "0") || (expected == "regression_l2" && actual == "regression"))
        return true;
    try {
        std::size_t left = 0, right = 0;
        const double a = std::stod(expected, &left), b = std::stod(actual, &right);
        return left == expected.size() && right == actual.size() && std::abs(a - b) <= 1e-9;
    } catch (const std::exception&) {
        return false;
    }
}

void verify_effective(const std::string& model, const Parameters& parameters) {
    const auto begin = model.find("\nparameters:\n");
    const auto end = model.find("\nend of parameters", begin);
    if (begin == std::string::npos || end == std::string::npos)
        throw std::runtime_error("LightGBM effective parameter block missing");
    std::istringstream lines(model.substr(begin, end - begin));
    std::map<std::string, std::string> actual;
    std::string line;
    while (std::getline(lines, line)) {
        const auto separator = line.find(": ");
        if (line.size() > 3 && line.front() == '[' && line.back() == ']' && separator != std::string::npos)
            actual.emplace(line.substr(1, separator - 1),
                           line.substr(separator + 2, line.size() - separator - 3));
    }
    for (const auto& expected : parameters) {
        // LightGBM prints disabled metrics and gain arrays with its own format.
        if (expected.first == "metric" || expected.first == "label_gain") continue;
        const auto found = actual.find(expected.first);
        if (found == actual.end() || !scalar_equal(expected.second, found->second))
            throw std::runtime_error("LightGBM effective " + expected.first + " differs: expected " +
                expected.second + ", observed " + (found == actual.end() ? "<absent>" : found->second));
    }
}

int32_t rows(const Matrix& matrix) {
    if (matrix.rows() > static_cast<std::size_t>(std::numeric_limits<int32_t>::max()))
        throw std::runtime_error("LightGBM row count exceeds the C API integer size");
    return static_cast<int32_t>(matrix.rows());
}

std::string save_and_read_model(const fs::path& path, const Api& api, Handle booster,
                                const Parameters& parameters) {
    std::vector<char> buffer(131072);
    int64_t length = 0;
    api.check(api.booster_save(booster, 0, -1, 0, buffer.size(), &length, buffer.data()), "serialize booster");
    if (length > static_cast<int64_t>(buffer.size())) {
        buffer.resize(static_cast<std::size_t>(length));
        api.check(api.booster_save(booster, 0, -1, 0, buffer.size(), &length, buffer.data()), "serialize booster");
    }
    if (length <= 1 || length > static_cast<int64_t>(buffer.size()) || buffer[length - 1] != '\0')
        throw std::runtime_error("invalid LightGBM serialized model length");
    const std::string model(buffer.data(), static_cast<std::size_t>(length - 1));
    verify_effective(model, parameters);
    auto temporary = path;
    temporary += ".tmp";
    std::ofstream out(temporary, std::ios::binary | std::ios::trunc);
    out.write(model.data(), static_cast<std::streamsize>(model.size()));
    out.close();
    if (!out) throw std::runtime_error("LightGBM model write failed");
    std::ifstream in(temporary, std::ios::binary);
    const std::string readback{std::istreambuf_iterator<char>(in), {}};
    if (!in || readback != model) throw std::runtime_error("LightGBM model readback differs");
    in.close();
    replace_file(temporary, path);
    return readback;
}

}  // namespace

FitResult fit_lightgbm(const Training& training, const Matrix& predict,
                       const LightGbmConfig& config, const fs::path& model) {
    const Api api(config.library);
    const auto parameters = parameters_for(training, config);
    const auto parameter_text = render(parameters);
    const int row_count = rows(training.features);

    Handle dataset_out = nullptr;
    api.check(api.dataset_create(training.features.values.data(), float64, row_count,
                                training.features.columns, 1, parameter_text.c_str(),
                                nullptr, &dataset_out), "create LightGBM dataset");
    const std::unique_ptr<void, Api::dataset_free_ptr> dataset(dataset_out, api.dataset_free);
    std::vector<float> target(training.target.size()), weights(training.weights.size());
    const auto narrow = [](double value) {
        const float converted = static_cast<float>(value);
        if (!std::isfinite(converted)) throw std::runtime_error("LightGBM label or weight outside float32 range");
        return converted;
    };
    std::transform(training.target.begin(), training.target.end(), target.begin(), narrow);
    std::transform(training.weights.begin(), training.weights.end(), weights.begin(), narrow);
    api.check(api.dataset_set(dataset.get(), "label", target.data(), row_count, float32), "set LightGBM label");
    api.check(api.dataset_set(dataset.get(), "weight", weights.data(), row_count, float32), "set LightGBM weight");
    if (!training.groups.empty()) {
        api.check(api.dataset_set(dataset.get(), "group", training.groups.data(),
                                 static_cast<int>(training.groups.size()), int32), "set LightGBM group");
    }

    Handle booster_out = nullptr;
    api.check(api.booster_create(dataset.get(), parameter_text.c_str(), &booster_out), "create LightGBM booster");
    const std::unique_ptr<void, Api::booster_free_ptr> booster(booster_out, api.booster_free);
    int finished = 0, reached = 0;
    for (int i = 0; i < config.rounds && !finished; ++i)
        api.check(api.booster_update(booster.get(), &finished), "update LightGBM iteration");
    api.check(api.booster_iteration(booster.get(), &reached), "read LightGBM iteration");
    if (reached != config.rounds)
        throw std::runtime_error("LightGBM reached " + std::to_string(reached) + " of " +
                                 std::to_string(config.rounds) + " required iterations");

    const auto serialized = save_and_read_model(model, api, booster.get(), parameters);
    Handle restored_out = nullptr;
    int restored_rounds = 0, classes = 0;
    api.check(api.booster_load(serialized.c_str(), &restored_rounds, &restored_out), "reload LightGBM model");
    const std::unique_ptr<void, Api::booster_free_ptr> restored(restored_out, api.booster_free);
    api.check(api.booster_classes(restored.get(), &classes), "read LightGBM model classes");
    if (restored_rounds != reached || classes != 1) throw std::runtime_error("LightGBM model readback shape differs");

    std::vector<double> scores(predict.rows());
    int64_t length = 0;
    const std::string predict_parameters = "num_threads=" + std::to_string(config.threads);
    api.check(api.booster_predict(restored.get(), predict.values.data(), float64, rows(predict),
                                 predict.columns, 1, raw_score, 0, reached, predict_parameters.c_str(),
                                 &length, scores.data()), "predict LightGBM raw scores");
    if (length != static_cast<int64_t>(scores.size()))
        throw std::runtime_error("LightGBM prediction count differs");
    return {reached, reached, "requested_maximum_reached", std::move(scores)};
}

}  // namespace c1
