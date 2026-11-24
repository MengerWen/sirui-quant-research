#include "engine.hpp"

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <exception>
#include <fstream>
#include <iomanip>
#include <mutex>
#include <numeric>
#include <random>
#include <sstream>
#include <stdexcept>
#include <thread>

extern "C" int algobench_fit_adaboost_tree(
    const float*, const double*, const double*, const int64_t*, int64_t, int32_t, int32_t,
    double, int32_t*, int32_t*, double*, double*, double*, int32_t*, int32_t*, char*, int32_t);
extern "C" int algobench_predict_adaboost_tree(
    const float*, int64_t, int32_t, int32_t, const int32_t*, const float*, const double*,
    const int32_t*, const int32_t*, double*);

namespace c1 {
namespace {

constexpr int max_nodes = 7;
constexpr int checkpoint_every = 10;

struct Tree {
    int32_t nodes = 0;
    double weight = 0;
    double error = 1;
    std::array<int32_t, max_nodes> feature{}, left{}, right{};
    std::array<float, max_nodes> threshold{};
    std::array<double, max_nodes> value{};
};

struct State {
    std::vector<Tree> trees;
    std::mt19937 rng;
    std::vector<double> weights;
    std::string reason = "in_progress";
};

class Fingerprint {
public:
    void add(const void* data, std::size_t length) {
        const auto* bytes = static_cast<const unsigned char*>(data);
        for (std::size_t i = 0; i < length; ++i) {
            value_ ^= bytes[i];
            value_ *= UINT64_C(1099511628211);
        }
    }

    template <class T>
    void add(const T& value) { add(&value, sizeof(value)); }

    uint64_t value() const { return value_; }

private:
    uint64_t value_ = UINT64_C(14695981039346656037);
};

uint64_t identity(const Training& training, const std::vector<float>& features, const AdaConfig& config) {
    Fingerprint hash;
    hash.add(training.features.columns);
    hash.add(config.seed);
    hash.add(config.depth);
    hash.add(config.rounds);
    hash.add(config.learning_rate);
    hash.add(features.data(), features.size() * sizeof(float));
    hash.add(training.target.data(), training.target.size() * sizeof(double));
    hash.add(training.weights.data(), training.weights.size() * sizeof(double));
    return hash.value();
}

std::vector<float> ada_matrix(const Matrix& matrix) {
    std::vector<float> values;
    values.reserve(matrix.values.size());
    for (double value : matrix.values) {
        const float converted = std::isnan(value) ? 0.f : static_cast<float>(value);
        if (!std::isfinite(converted)) throw std::runtime_error("Ada feature outside float32 range");
        values.push_back(converted);
    }
    return values;
}

std::vector<int64_t> presort(const std::vector<float>& x, int columns, int rows, int threads) {
    std::vector<int64_t> order(x.size());
    std::atomic<int> next{0};
    std::mutex mutex;
    std::exception_ptr error;
    const auto work = [&] {
        try {
            for (int column = next++; column < columns; column = next++) {
                const auto first = order.begin() + static_cast<std::size_t>(column) * rows;
                std::iota(first, first + rows, int64_t{0});
                std::stable_sort(first, first + rows, [&](int64_t a, int64_t b) {
                    return x[a * columns + column] < x[b * columns + column];
                });
            }
        } catch (...) {
            std::lock_guard<std::mutex> lock(mutex);
            if (!error) error = std::current_exception();
        }
    };
    std::vector<std::thread> workers;
    try {
        for (int i = 1; i < threads; ++i) workers.emplace_back(work);
        work();
    } catch (...) {
        for (auto& worker : workers) worker.join();
        throw;
    }
    for (auto& worker : workers) worker.join();
    if (error) std::rethrow_exception(error);
    return order;
}

// NumPy RandomState consumes a bounded int32 draw for the tree seed, then
// uses MT19937's 53-bit double stream and searchsorted(..., side="right").
void bootstrap(State& state, std::vector<double>& cdf, std::vector<double>& counts) {
    while ((state.rng() & UINT32_C(0x7fffffff)) == UINT32_C(0x7fffffff)) {}
    std::partial_sum(state.weights.begin(), state.weights.end(), cdf.begin());
    const double total = cdf.back();
    for (double& value : cdf) value /= total;
    std::fill(counts.begin(), counts.end(), 0);
    for (std::size_t i = 0; i < counts.size(); ++i) {
        const auto high = state.rng() >> 5;
        const auto low = state.rng() >> 6;
        const double uniform = (high * 67108864.0 + low) / 9007199254740992.0;
        const auto index = std::upper_bound(cdf.begin(), cdf.end(), uniform) - cdf.begin();
        ++counts.at(static_cast<std::size_t>(index));
    }
}

Tree weak_tree(const std::vector<float>& x, const Training& training,
               const std::vector<int64_t>& order, const std::vector<double>& counts, int depth) {
    Tree tree;
    std::array<double, max_nodes> threshold{}, sse{};
    char error[256]{};
    if (algobench_fit_adaboost_tree(
        x.data(), training.target.data(), counts.data(), order.data(), counts.size(),
        training.features.columns, depth, 0.001, &tree.nodes, tree.feature.data(),
        threshold.data(), tree.value.data(), sse.data(), tree.left.data(),
        tree.right.data(), error, sizeof(error)) != 0)
        throw std::runtime_error(std::string("Ada weak tree: ") + error);
    std::transform(threshold.begin(), threshold.end(), tree.threshold.begin(),
                   [](double value) { return static_cast<float>(value); });
    return tree;
}

void tree_predict(const Tree& tree, const float* values, int columns,
                  std::size_t rows, double* result) {
    if (algobench_predict_adaboost_tree(
        values, rows, columns, tree.nodes, tree.feature.data(), tree.threshold.data(),
        tree.value.data(), tree.left.data(), tree.right.data(), result) != 0)
        throw std::runtime_error("invalid Ada tree prediction");
}

double numpy_sum(const double* values, std::size_t size) {
    if (size < 8) return std::accumulate(values, values + size, -0.0);
    if (size > 128) {
        const std::size_t mid = (size / 2) & ~std::size_t{7};
        return numpy_sum(values, mid) + numpy_sum(values + mid, size - mid);
    }
    std::array<double, 8> partial{};
    std::copy_n(values, partial.size(), partial.begin());
    std::size_t i = partial.size();
    for (; i + partial.size() <= size; i += partial.size()) {
        for (std::size_t j = 0; j < partial.size(); ++j) partial[j] += values[i + j];
    }
    const double sum = ((partial[0] + partial[1]) + (partial[2] + partial[3])) +
                       ((partial[4] + partial[5]) + (partial[6] + partial[7]));
    return std::accumulate(values + i, values + size, sum);
}

void normalize(std::vector<double>& weights, double sum) {
    for (double& weight : weights) weight /= sum;
}

void save(const fs::path& path, uint64_t input_id, const State& state) {
    std::ostringstream data;
    data << std::setprecision(std::numeric_limits<double>::max_digits10)
         << state.reason << '\n' << state.rng << '\n'
         << state.trees.size() << ' ' << state.weights.size() << '\n';
    for (double weight : state.weights) data << weight << '\n';
    for (const auto& tree : state.trees) {
        data << tree.nodes << ' ' << tree.weight << ' ' << tree.error << '\n';
        for (int i = 0; i < tree.nodes; ++i) {
            data << tree.feature[i] << ' ' << tree.threshold[i] << ' ' << tree.value[i]
                 << ' ' << tree.left[i] << ' ' << tree.right[i] << '\n';
        }
    }
    const auto body = data.str();
    Fingerprint checksum;
    checksum.add(body.data(), body.size());
    auto temporary = path;
    temporary += ".tmp";
    std::ofstream out(temporary, std::ios::binary | std::ios::trunc);
    out << "sirui-ada-r2-v1 " << input_id << ' ' << checksum.value() << '\n' << body;
    out.close();
    if (!out) throw std::runtime_error("Ada checkpoint write failed");
    replace_file(temporary, path);
}

bool valid_reason(const std::string& reason) {
    return reason == "in_progress" || reason == "requested_maximum_reached" ||
           reason == "perfect_fit_zero_weighted_error" ||
           reason == "next_weak_learner_weighted_error_at_least_half" ||
           reason == "nonfinite_or_nonpositive_sample_weight_sum";
}

State load(const fs::path& path, uint64_t expected_id, std::size_t rows, int columns, int limit) {
    std::ifstream in(path, std::ios::binary);
    std::string version;
    uint64_t id = 0;
    uint64_t expected_checksum = 0;
    if (!(in >> version >> id >> expected_checksum) || in.get() != '\n' ||
        version != "sirui-ada-r2-v1" || id != expected_id)
        throw std::runtime_error("Ada checkpoint version or training identity differs");
    const auto max_body = UINT64_C(10000) + UINT64_C(32) * rows + UINT64_C(600) * limit;
    if (fs::file_size(path) > max_body) throw std::runtime_error("Ada checkpoint is too large");
    const std::string body{std::istreambuf_iterator<char>(in), {}};
    Fingerprint checksum;
    checksum.add(body.data(), body.size());
    if (checksum.value() != expected_checksum) throw std::runtime_error("Ada checkpoint checksum differs");
    std::istringstream data(body);
    State state;
    std::size_t trees = 0, weights = 0;
    if (!(data >> state.reason >> state.rng >> trees >> weights) || !valid_reason(state.reason) ||
        trees == 0 || trees > static_cast<std::size_t>(limit) || weights != rows ||
        (state.reason == "in_progress" && trees == static_cast<std::size_t>(limit)))
        throw std::runtime_error("Ada checkpoint state is invalid");
    state.weights.resize(weights);
    for (double& weight : state.weights) {
        if (!(data >> weight) || !std::isfinite(weight) || weight < 0)
            throw std::runtime_error("Ada checkpoint sample weight is invalid");
    }
    if (state.reason == "in_progress" && numpy_sum(state.weights.data(), weights) <= 0)
        throw std::runtime_error("Ada checkpoint has no positive sample weights");
    state.trees.resize(trees);
    for (auto& tree : state.trees) {
        if (!(data >> tree.nodes >> tree.weight >> tree.error) || tree.nodes < 1 || tree.nodes > max_nodes ||
            !std::isfinite(tree.weight) || tree.weight < 0 ||
            !std::isfinite(tree.error) || tree.error < 0 || tree.error > 1)
            throw std::runtime_error("Ada checkpoint tree is invalid");
        for (int i = 0; i < tree.nodes; ++i) {
            auto& feature = tree.feature[i];
            auto& left = tree.left[i];
            auto& right = tree.right[i];
            if (!(data >> feature >> tree.threshold[i] >> tree.value[i] >> left >> right) ||
                !std::isfinite(tree.threshold[i]) || !std::isfinite(tree.value[i]) ||
                feature < -1 || feature >= columns ||
                (feature >= 0 && (left <= i || left >= tree.nodes || right <= i || right >= tree.nodes)))
                throw std::runtime_error("Ada checkpoint node is invalid");
        }
    }
    data >> std::ws;
    if (!data.eof()) throw std::runtime_error("Ada checkpoint has trailing data");
    return state;
}

void train(State& state, const std::vector<float>& x, const Training& training,
           const AdaConfig& config, const fs::path& checkpoint, uint64_t input_id) {
    if (state.reason != "in_progress") return;
    const auto rows = training.target.size();
    if (rows > static_cast<std::size_t>(std::numeric_limits<int>::max()))
        throw std::runtime_error("Ada training rows exceed int32");
    const auto order = presort(x, training.features.columns, static_cast<int>(rows), config.threads);
    std::vector<double> counts(rows), cdf(rows), error(rows), loss;
    loss.reserve(rows);
    const int first = static_cast<int>(state.trees.size());
    const int limit = config.max_new_rounds > 0
        ? first + std::min(config.max_new_rounds, config.rounds - first) : config.rounds;
    for (int iteration = first; iteration < limit; ++iteration) {
        for (std::size_t row = 0; row < rows; ++row)
            state.weights[row] = training.weights[row] == 0 ? 0 :
                std::max(state.weights[row], std::numeric_limits<double>::epsilon());
        bootstrap(state, cdf, counts);
        auto tree = weak_tree(x, training, order, counts, config.depth);
        tree_predict(tree, x.data(), training.features.columns, rows, error.data());
        double maximum = 0;
        for (std::size_t row = 0; row < rows; ++row) {
            if (state.weights[row] == 0) continue;
            error[row] = std::abs(error[row] - training.target[row]);
            maximum = std::max(maximum, error[row]);
        }
        double weighted_error = 0;
        if (maximum > 0) {
            loss.clear();
            for (std::size_t row = 0; row < rows; ++row) {
                if (state.weights[row] == 0) continue;
                error[row] /= maximum;
                loss.push_back(state.weights[row] * error[row]);
            }
            weighted_error = numpy_sum(loss.data(), loss.size());
        }
        if (weighted_error <= 0) {
            tree.weight = 1;
            tree.error = 0;
            state.trees.push_back(tree);
            state.reason = "perfect_fit_zero_weighted_error";
            break;
        }
        if (weighted_error >= 0.5) {
            if (state.trees.empty()) state.trees.push_back(tree);
            state.reason = "next_weak_learner_weighted_error_at_least_half";
            break;
        }
        const double beta = weighted_error / (1 - weighted_error);
        tree.weight = config.learning_rate * std::log(1 / beta);
        tree.error = weighted_error;
        state.trees.push_back(tree);
        if (iteration + 1 < config.rounds) {
            for (std::size_t row = 0; row < rows; ++row) {
                if (state.weights[row] > 0)
                    state.weights[row] *= std::pow(beta, (1 - error[row]) * config.learning_rate);
            }
            const double sum = numpy_sum(state.weights.data(), rows);
            if (!std::isfinite(sum) || sum <= 0) {
                state.reason = "nonfinite_or_nonpositive_sample_weight_sum";
                break;
            }
            normalize(state.weights, sum);
        }
        if ((iteration + 1) % checkpoint_every == 0 && iteration + 1 < limit)
            save(checkpoint, input_id, state);
    }
    if (state.trees.size() == static_cast<std::size_t>(config.rounds))
        state.reason = "requested_maximum_reached";
    save(checkpoint, input_id, state);
}

std::vector<double> median_predict(const State& state, const Matrix& matrix) {
    const auto x = ada_matrix(matrix);
    constexpr std::size_t batch = 1024;
    const auto trees = state.trees.size();
    std::vector<double> prediction(matrix.rows());
    std::vector<double> values(batch * trees);
    std::vector<std::pair<double, double>> pairs(trees);
    for (std::size_t offset = 0; offset < matrix.rows(); offset += batch) {
        const auto size = std::min(batch, matrix.rows() - offset);
        for (std::size_t t = 0; t < trees; ++t)
            tree_predict(state.trees[t], x.data() + offset * matrix.columns,
                         matrix.columns, size, values.data() + t * batch);
        for (std::size_t row = 0; row < size; ++row) {
            for (std::size_t t = 0; t < trees; ++t)
                pairs[t] = {values[t * batch + row], state.trees[t].weight};
            std::stable_sort(pairs.begin(), pairs.end(), [](const auto& a, const auto& b) {
                return a.first < b.first;
            });
            double total = 0;
            for (const auto& item : pairs) total += item.second;
            double cumulative = 0;
            for (const auto& item : pairs) {
                cumulative += item.second;
                if (cumulative >= total * 0.5) {
                    prediction[offset + row] = item.first;
                    break;
                }
            }
        }
    }
    return prediction;
}

}  // namespace

FitResult fit_ada(const Training& training, const Matrix& predict, const AdaConfig& config,
                  const fs::path& checkpoint, bool resume) {
    auto x = ada_matrix(training.features);
    const auto input_id = identity(training, x, config);
    State state;
    if (resume && fs::exists(checkpoint)) {
        state = load(checkpoint, input_id, training.target.size(), training.features.columns, config.rounds);
    } else {
        state.weights = training.weights;
        normalize(state.weights, numpy_sum(state.weights.data(), state.weights.size()));
        state.rng.seed(config.seed);
    }
    train(state, x, training, config, checkpoint, input_id);
    const int reached = static_cast<int>(state.trees.size());
    if (state.reason == "in_progress") return {reached, 0, state.reason, {}};
    return {reached, reached, state.reason, median_predict(state, predict)};
}

}  // namespace c1
