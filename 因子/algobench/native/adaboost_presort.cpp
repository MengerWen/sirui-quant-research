#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <limits>
#include <vector>

namespace {

constexpr double kFeatureThreshold = 1.0e-7;
constexpr int kMaxNodes = 7;

struct Output {
  int32_t* feature;
  double* threshold;
  double* value;
  double* sse;
  int32_t* left;
  int32_t* right;
};

struct Context {
  const float* x;
  const double* y;
  const double* counts;
  const int64_t* order;
  int64_t rows;
  int32_t columns;
  int32_t max_depth;
  double minimum_leaf_weight;
  Output output;
  int32_t node_count = 0;
};

struct Stats {
  double weight = 0.0;
  double weighted_y = 0.0;
  double weighted_y2 = 0.0;
};

struct Split {
  bool found = false;
  double loss = std::numeric_limits<double>::infinity();
  int32_t feature = -1;
  int64_t position = -1;
  double threshold = 0.0;
};

Stats node_stats(const Context& context, const std::vector<uint8_t>& member) {
  Stats stats;
  for (int64_t row = 0; row < context.rows; ++row) {
    if (!member.empty() && member[static_cast<size_t>(row)] == 0) continue;
    const double weight = context.counts[row];
    const double target = context.y[row];
    stats.weight += weight;
    stats.weighted_y += weight * target;
    stats.weighted_y2 += weight * target * target;
  }
  return stats;
}

Split best_split(
    const Context& context, const std::vector<uint8_t>& member,
    const Stats& total) {
  Split best;
  if (total.weight < 2.0 * context.minimum_leaf_weight) return best;
  const double parent_sse =
      total.weighted_y2 - total.weighted_y * total.weighted_y / total.weight;
  for (int32_t feature = 0; feature < context.columns; ++feature) {
    double left_weight = 0.0;
    double left_y = 0.0;
    double left_y2 = 0.0;
    const int64_t* sorted = context.order + static_cast<int64_t>(feature) * context.rows;
    for (int64_t position = 0; position < context.rows - 1; ++position) {
      const int64_t row = sorted[position];
      if ((!member.empty() && member[static_cast<size_t>(row)] == 0) ||
          !(context.counts[row] > 0.0)) {
        continue;
      }
      const double weight = context.counts[row];
      const double target = context.y[row];
      left_weight += weight;
      left_y += weight * target;
      left_y2 += weight * target * target;
      int64_t next_position = position + 1;
      while (next_position < context.rows) {
        const int64_t candidate = sorted[next_position];
        if ((member.empty() || member[static_cast<size_t>(candidate)] != 0) &&
            context.counts[candidate] > 0.0) {
          break;
        }
        ++next_position;
      }
      if (next_position >= context.rows) break;
      const float left_value = context.x[row * context.columns + feature];
      const int64_t next_row = sorted[next_position];
      const float right_value = context.x[next_row * context.columns + feature];
      if (!(static_cast<double>(left_value) + kFeatureThreshold <
            static_cast<double>(right_value))) {
        continue;
      }
      const double right_weight = total.weight - left_weight;
      if (left_weight < context.minimum_leaf_weight ||
          right_weight < context.minimum_leaf_weight) {
        continue;
      }
      const double right_y = total.weighted_y - left_y;
      const double loss =
          left_y2 - left_y * left_y / left_weight +
          (total.weighted_y2 - left_y2) - right_y * right_y / right_weight;
      if (!std::isfinite(loss)) continue;
      if (!best.found || loss < best.loss ||
          (loss == best.loss &&
           (feature < best.feature ||
            (feature == best.feature && position < best.position)))) {
        best.found = true;
        best.loss = loss;
        best.feature = feature;
        best.position = position;
        double threshold = static_cast<double>(left_value) / 2.0 +
                           static_cast<double>(right_value) / 2.0;
        if (!std::isfinite(threshold) ||
            threshold == static_cast<double>(right_value)) {
          threshold = static_cast<double>(left_value);
        }
        best.threshold = threshold;
      }
    }
  }
  if (!best.found || !(best.loss < parent_sse)) return Split{};
  return best;
}

int32_t build_node(
    Context& context, const std::vector<uint8_t>& member, int32_t depth) {
  if (context.node_count >= kMaxNodes) return -1;
  const Stats stats = node_stats(context, member);
  if (!(stats.weight > 0.0)) return -1;
  const int32_t node = context.node_count++;
  context.output.feature[node] = -1;
  context.output.threshold[node] = -2.0;
  context.output.value[node] = stats.weighted_y / stats.weight;
  context.output.sse[node] =
      stats.weighted_y2 - stats.weighted_y * stats.weighted_y / stats.weight;
  context.output.left[node] = -1;
  context.output.right[node] = -1;
  if (depth >= context.max_depth) return node;
  const Split split = best_split(context, member, stats);
  if (!split.found) return node;
  std::vector<uint8_t> left(static_cast<size_t>(context.rows), 0);
  std::vector<uint8_t> right(static_cast<size_t>(context.rows), 0);
  for (int64_t row = 0; row < context.rows; ++row) {
    if (!member.empty() && member[static_cast<size_t>(row)] == 0) continue;
    const bool goes_left =
        static_cast<double>(context.x[row * context.columns + split.feature]) <=
        split.threshold;
    left[static_cast<size_t>(row)] = static_cast<uint8_t>(goes_left);
    right[static_cast<size_t>(row)] = static_cast<uint8_t>(!goes_left);
  }
  const int32_t left_node = build_node(context, left, depth + 1);
  const int32_t right_node = build_node(context, right, depth + 1);
  if (left_node < 0 || right_node < 0) return -1;
  context.output.feature[node] = split.feature;
  context.output.threshold[node] = split.threshold;
  context.output.left[node] = left_node;
  context.output.right[node] = right_node;
  return node;
}

}  // namespace

extern "C" int algobench_fit_adaboost_tree(
    const float* x, const double* y, const double* counts,
    const int64_t* order_column_major, int64_t rows, int32_t columns,
    int32_t max_depth, double min_weight_fraction_leaf,
    int32_t* node_count, int32_t* feature, double* threshold,
    double* value, double* sse, int32_t* left, int32_t* right,
    char* error, int32_t error_capacity) {
  if (x == nullptr || y == nullptr || counts == nullptr ||
      order_column_major == nullptr || node_count == nullptr ||
      feature == nullptr || threshold == nullptr || value == nullptr ||
      sse == nullptr || left == nullptr || right == nullptr ||
      rows <= 1 || columns <= 0 || (max_depth != 1 && max_depth != 2) ||
      !(min_weight_fraction_leaf > 0.0)) {
    if (error != nullptr && error_capacity > 0) {
      std::snprintf(error, static_cast<size_t>(error_capacity),
                    "invalid native Ada tree arguments");
    }
    return 2;
  }
  Context context{
      x, y, counts, order_column_major, rows, columns, max_depth,
      0.0,
      Output{feature, threshold, value, sse, left, right}};
  double total_weight = 0.0;
  for (int64_t row = 0; row < rows; ++row) {
    if (!std::isfinite(counts[row]) || counts[row] < 0.0) {
      if (error != nullptr && error_capacity > 0) {
        std::snprintf(error, static_cast<size_t>(error_capacity),
                      "native Ada tree counts are invalid");
      }
      return 2;
    }
    total_weight += counts[row];
  }
  if (!(total_weight > 0.0) || !std::isfinite(total_weight)) {
    if (error != nullptr && error_capacity > 0) {
      std::snprintf(error, static_cast<size_t>(error_capacity),
                    "native Ada tree total weight is invalid");
    }
    return 2;
  }
  context.minimum_leaf_weight = min_weight_fraction_leaf * total_weight;
  std::vector<uint8_t> root;
  const int32_t root_node = build_node(context, root, 0);
  if (root_node != 0 || context.node_count <= 0 || context.node_count > kMaxNodes) {
    if (error != nullptr && error_capacity > 0) {
      std::snprintf(error, static_cast<size_t>(error_capacity),
                    "native Ada tree construction failed");
    }
    return 3;
  }
  *node_count = context.node_count;
  return 0;
}

extern "C" int algobench_predict_adaboost_tree(
    const float* x, int64_t rows, int32_t columns, int32_t node_count,
    const int32_t* feature, const float* threshold, const double* value,
    const int32_t* left, const int32_t* right, double* output) {
  if (rows < 0 || columns <= 0 || node_count <= 0 || node_count > kMaxNodes ||
      feature == nullptr || threshold == nullptr || value == nullptr ||
      left == nullptr || right == nullptr ||
      (rows > 0 && (x == nullptr || output == nullptr ||
                    rows > std::numeric_limits<int64_t>::max() / columns))) {
    return 2;
  }
  for (int32_t node = 0; node < node_count; ++node) {
    if (feature[node] >= columns ||
        (feature[node] >= 0 && (left[node] <= node || left[node] >= node_count ||
                                right[node] <= node || right[node] >= node_count))) {
      return 2;
    }
  }
  if (rows == 0) return 0;
  if (feature[0] < 0) {
    std::fill_n(output, rows, value[0]);
    return 0;
  }
  for (int64_t row = 0; row < rows; ++row) {
    const float* input = x + row * columns;
    int32_t node = input[feature[0]] <= threshold[0] ? left[0] : right[0];
    while (feature[node] >= 0) {
      node = input[feature[node]] <= threshold[node] ? left[node] : right[node];
    }
    output[row] = value[node];
  }
  return 0;
}
