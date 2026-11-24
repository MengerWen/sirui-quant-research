#include "pair_frozen_loop.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <exception>
#include <limits>
#include <map>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <utility>
#include <vector>

namespace {
thread_local std::string error;
template<class Function> int checked(Function&& function) noexcept {
    try { function(); error.clear(); return 0; }
    catch (const std::exception& value) { error=value.what(); return 1; }
    catch (...) { error="assignment failure"; return 2; }
}
/* Rectangular LAPJVsp follows formal_sparse_assignment.py and SciPy 1.18.0.
Copyright (c) 2001-2002 Enthought, Inc. 2003, SciPy Developers.
Copyright A. Volgenant/Amsterdam School of Economics, University of Amsterdam.
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:
1. Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its contributors
   may be used to endorse or promote products derived from this software
   without specific prior written permission.
THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
*/
template<bool padded = false, class Index>
int assignment(std::int64_t nr, std::int64_t nc, std::int64_t edges,
                           const Index* first, const Index* columns,
                           const double* costs, std::int64_t* x,
                           std::int64_t column_offset = 0, double penalty = 0.) noexcept {
    return checked([&] {
        if (nr < 0 || nc <= nr || edges < 0 || first[0] != 0 || first[nr] != edges)
            throw std::invalid_argument("invalid rectangular assignment axes");
        const auto real_columns = padded ? nc - nr : nc;
        for (std::int64_t row = 0; row < nr; ++row) {
            if (first[row] < 0 || first[row] > first[row+1] || first[row+1] > edges)
                throw std::invalid_argument("invalid assignment row offsets");
            std::int64_t previous = -1;
            for (std::int64_t t = first[row]; t < first[row+1]; ++t) {
                if (columns[t] < column_offset)
                    throw std::invalid_argument("assignment column precedes its component");
                const auto j = columns[t] - column_offset;
                const auto value = padded ? costs[t] - penalty : costs[t];
                if (j <= previous || j >= real_columns || !std::isfinite(value) || value == 0.)
                    throw std::invalid_argument("assignment needs sorted unique finite nonzero edges");
                previous = j;
            }
        }
        const auto column_at = [&](std::int64_t t, std::int64_t end, std::int64_t row) {
            if constexpr (padded) {
                if (t == end) return real_columns + row;
            } else { (void)end; (void)row; }
            return std::int64_t(columns[t]) - column_offset;
        };
        const auto cost_at = [&](std::int64_t t, std::int64_t end) {
            if constexpr (padded)
                return t == end ? -std::numeric_limits<double>::denorm_min() : -(costs[t] - penalty);
            (void)end;
            return costs[t];
        };
        std::vector<double> v(nc, 0), distance(nc), label_cost(nc), assigned_cost(nr);
        std::vector<std::int64_t> y(nc, -1), seen(nc, 0), settled(nc, 0), todo(nc), lab(nc), reached(nc);
        std::fill(x, x + nr, -1);
        const auto assign = [&](std::int64_t j, std::int64_t i0) {
            while (true) {
                const auto i = lab[j];
                y[j] = i;
                assigned_cost[i] = label_cost[j];
                const auto k = j;
                j = x[i];
                x[i] = k;
                if (i == i0) return;
            }
        };
        for (std::int64_t i0 = 0; i0 < nr; ++i0) {
            const auto epoch = i0 + 1;
            std::int64_t reached_count = 0, head = -1;
            double minimum = std::numeric_limits<double>::infinity();
            const std::int64_t end = first[i0+1];
            for (std::int64_t t = first[i0]; t < end + padded; ++t) {
                const auto j = column_at(t, end, i0);
                const auto cost = cost_at(t, end);
                const auto value = cost - v[j];
                distance[j] = value; seen[j] = epoch; lab[j] = i0;
                label_cost[j] = cost;
                reached[reached_count++] = j;
                if (value <= minimum) {
                    if (value < minimum) { head = -1; minimum = value; }
                    todo[++head] = j;
                }
            }
            bool finished = false;
            for (std::int64_t position = 0; position <= head; ++position) {
                const auto j = todo[position];
                if (y[j] == -1) { assign(j, i0); finished = true; break; }
                settled[j] = epoch;
            }
            if (finished) continue;
            auto tail = nc-1, last = nc;
            while (true) {
                if (head < 0) throw std::invalid_argument("no full matching exists");
                const auto j0 = todo[head--], i = y[j0];
                todo[tail--] = j0;
                const auto offset = assigned_cost[i] - v[j0] - minimum;
                const std::int64_t row_end = first[i+1];
                for (std::int64_t t = first[i]; t < row_end + padded; ++t) {
                    const auto j = column_at(t, row_end, i);
                    if (settled[j] == epoch) continue;
                    const auto cost = cost_at(t, row_end);
                    const auto value = cost - v[j] - offset;
                    const auto old = seen[j] == epoch ? distance[j] : std::numeric_limits<double>::infinity();
                    if (value < old) {
                        if (seen[j] != epoch) reached[reached_count++] = j;
                        distance[j] = value; seen[j] = epoch; lab[j] = i;
                        label_cost[j] = cost;
                        if (value == minimum) {
                            if (y[j] == -1) {
                                for (auto k = last; k < nc; ++k) {
                                    const auto column = todo[k];
                                    v[column] += distance[column] - minimum;
                                }
                                assign(j, i0); finished = true; break;
                            }
                            todo[++head] = j;
                            settled[j] = epoch;
                        }
                    }
                }
                if (finished) break;
                if (head == -1) {
                    minimum = std::numeric_limits<double>::infinity(); last = tail + 1;
                    auto first_minimum_column = nc;
                    for (std::int64_t r = 0; r < reached_count; ++r) {
                        const auto j = reached[r];
                        if (distance[j] != std::numeric_limits<double>::infinity() && distance[j] <= minimum
                            && settled[j] != epoch) {
                            if (distance[j] < minimum) {
                                head = -1; minimum = distance[j]; first_minimum_column = j;
                            } else if (j < first_minimum_column) {
                                // 相等的有符号零沿用原升序扫描的最低列。
                                minimum = distance[j]; first_minimum_column = j;
                            }
                            todo[++head] = j;
                        }
                    }
                    if (head > 0) std::sort(todo.begin(), todo.begin()+head+1);
                    for (std::int64_t position = 0; position <= head; ++position) {
                        const auto j = todo[position];
                        if (y[j] == -1) {
                            for (auto k = last; k < nc; ++k) {
                                const auto column = todo[k];
                                v[column] += distance[column] - minimum;
                            }
                            assign(j, i0); finished = true; break;
                        }
                        settled[j] = epoch;
                    }
                    if (finished) break;
                }
            }
        }
    });
}

}
namespace {
std::int64_t component_root(std::int64_t node, std::int64_t* parent);

double frozen_f40_unary(const NumpyLoop& loop, double value) {
    double result;
    char* data[] = {reinterpret_cast<char*>(&value), reinterpret_cast<char*>(&result)};
    const std::intptr_t dimensions[] = {1}, strides[] = {8, 8};
    if (loop.loop(loop.context, data, dimensions, strides, loop.auxdata))
        throw std::runtime_error("F40 threshold requires the frozen NumPy weight");
    return result;
}

class F40CostGroups {
    using Index = std::int64_t;

public:
    F40CostGroups(Index orders, const double* price, const double* quantity) : groups_(orders), ranks_(orders) {
        std::map<std::pair<double, double>, Index> ids;
        for (Index order = 0; order < orders; ++order) {
            if (!std::isfinite(price[order]) || !std::isfinite(quantity[order]) || price[order] <= 0 || quantity[order] <= 0)
                throw std::invalid_argument("F40 cost grouping requires positive finite order price and quantity");
            const auto [position, first] = ids.try_emplace({price[order], quantity[order]}, positions_.size());
            const auto group = position->second;
            if (first) {
                positions_.emplace_back();
                first_.insert(order);
            }
            groups_[order] = group;
            ranks_[order] = positions_[group].size();
            positions_[group].push_back(order);
        }
    }

    Index size() const { return static_cast<Index>(positions_.size()); }

    void collect(Index episodes, Index capacity, const Index* const* integers, const double* const* values,
                 const double* scales, Index* episode, Index* order, double* base, double* ratios,
                 Index& written, Index& full) {
        const auto queries = integers[0], low = integers[1], high = integers[2];
        const auto order_time = integers[3], end_time = integers[4], end_sequence = integers[5];
        const auto seq = values[0], price = values[1], quantity = values[2];
        const auto end_price = values[3], consumed = values[4];
        written = full = 0;
        for (Index query = 0; query < episodes; ++query) {
            const auto ep = queries[query];
            visit(low[ep], high[ep], [&](Index, Index head, const auto& positions, Index rank) {
                const auto distance = std::abs(price[head] - end_price[ep]) / scales[0];
                if (distance > scales[1]) return;
                const auto begin = positions.begin() + rank;
                full += std::lower_bound(begin, positions.end(), high[ep]) - begin;
                if (written == capacity) throw std::invalid_argument("F40 cost group buffer is full");
                const auto wall = (order_time[head] - end_time[ep]) / 1e9;
                const auto gap = seq[head] - static_cast<double>(end_sequence[ep]);
                episode[written] = ep;
                order[written] = head;
                base[written] = -0.5 * (wall / scales[2]) - 0.5 * (gap / scales[3]) - distance / scales[4];
                ratios[written++] = quantity[head] / consumed[ep];
            });
        }
    }

    void observe(Index episodes, Index left_count, Index right_count,
                 const Index* const* integers, const double* const* values, const double* scales,
                 double cutoff, const NumpyLoop* const* math, const Index* left_axis, const Index* right_axis,
                 Index* counts, Index* degrees, Index* parent, Index* stats) {
        const auto queries = integers[0], low = integers[1], high = integers[2];
        const auto order_time = integers[3], end_time = integers[4], end_sequence = integers[5];
        const auto seq = values[0], price = values[1], quantity = values[2];
        const auto end_price = values[3], consumed = values[4];
        for (std::size_t order = 0; order < groups_.size(); ++order) {
            if (right_axis[order] < 0 || right_axis[order] >= right_count)
                throw std::invalid_argument("F40 grouped order outside its axis");
        }
        std::vector<std::vector<Index>> degree_delta, connected_delta;
        degree_delta.reserve(positions_.size());
        connected_delta.reserve(positions_.size());
        for (const auto& positions : positions_) {
            degree_delta.emplace_back(positions.size()+1);
            connected_delta.emplace_back(positions.size()+1);
        }
        std::fill_n(stats, 4, Index{0});
        const auto log_cutoff = std::log(cutoff);
        const auto tolerance = 1e-10 * std::max(1., std::abs(log_cutoff));
        const auto link = [&](Index a, Index b) {
            a = component_root(a, parent);
            b = component_root(b, parent);
            if (a != b) parent[std::max(a, b)] = std::min(a, b);
        };
        for (Index query = 0; query < episodes; ++query) {
            const auto ep = queries[query];
            if (ep < 0 || ep >= episodes || left_axis[ep] < 0 || left_axis[ep] >= left_count)
                throw std::invalid_argument("F40 grouped episode outside its axis");
            const auto row = left_axis[ep];
            visit(low[ep], high[ep], [&](Index group, Index head, const auto& positions, Index rank) {
                const auto distance = std::abs(price[head] - end_price[ep]) / scales[0];
                if (distance > scales[1]) return;
                const auto first = positions.begin() + rank;
                const auto stop = std::lower_bound(first, positions.end(), high[ep]);
                stats[0] += stop-first;
                const auto ratio = quantity[head] / consumed[ep];
                const auto quantity_cost = std::abs(std::log(ratio)) / scales[5];
                const auto positive = [&](Index position) {
                    const auto wall = (order_time[position] - end_time[ep]) / 1e9;
                    const auto gap = seq[position] - static_cast<double>(end_sequence[ep]);
                    const auto base = -0.5 * (wall / scales[2]) - 0.5 * (gap / scales[3]) - distance / scales[4];
                    const auto score = (base - quantity_cost) / 3.;
                    if (std::abs(score-log_cutoff) > tolerance) return score > log_cutoff;
                    ++stats[3];
                    const auto exact_quantity = std::abs(frozen_f40_unary(*math[1], ratio)) / scales[5];
                    return frozen_f40_unary(*math[0], (base - exact_quantity) / 3.) > cutoff;
                };
                if (!positive(head)) return;
                const auto end = std::partition_point(first+1, stop, positive) - positions.begin();
                const auto count = end-rank;
                counts[row] += count;
                ++degree_delta[group][rank];
                --degree_delta[group][end];
                if (count > 1) {
                    ++connected_delta[group][rank];
                    --connected_delta[group][end-1];
                }
                link(row, left_count + right_axis[head]);
                stats[1] += count;
                ++stats[2];
            });
        }
        // Every covered interval connects its adjacent orders. This recovers
        // the same components without visiting the individual candidate edges.
        for (std::size_t group = 0; group < positions_.size(); ++group) {
            const auto& positions = positions_[group];
            Index degree = 0, adjacent = 0;
            for (std::size_t rank = 0; rank < positions.size(); ++rank) {
                degree += degree_delta[group][rank];
                adjacent += connected_delta[group][rank];
                const auto column = right_axis[positions[rank]];
                degrees[column] = degree;
                if (adjacent > 0) link(left_count+column, left_count+right_axis[positions[rank+1]]);
            }
        }
    }

private:
    template<class Visitor>
    void visit(Index left, Index right, Visitor&& visitor) {
        if (left < position_ || right < left || right > static_cast<Index>(groups_.size()))
            throw std::invalid_argument("F40 group windows must advance within the order axis");
        while (position_ < left) {
            const auto previous = position_++;
            const auto& positions = positions_[groups_[previous]];
            const auto rank = ranks_[previous] + 1;
            first_.erase(previous);
            if (rank < static_cast<Index>(positions.size())) first_.insert(positions[rank]);
        }
        for (const auto head : first_) {
            if (head >= right) break;
            const auto group = groups_[head];
            visitor(group, head, positions_[group], ranks_[head]);
        }
    }
    std::vector<std::vector<Index>> positions_;
    std::vector<Index> groups_, ranks_;
    std::set<Index> first_;
    Index position_ = 0;
};

struct EdgeScatter {
    std::int64_t edges, left, right, active_rows, capacity;
    const std::int64_t *row_map, *column_map;
    const double* values;
    double* weights;

    template<class Index, class Offset, class Column>
    void fill(const Index* rows, const Index* columns, Offset* cursors, const Offset* ends, Column* indices) const {
        for (std::int64_t begin = 0; begin < edges;) {
            const auto source = rows[begin];
            if (source < 0 || source >= left) throw std::invalid_argument("F40 episode index outside its axis");
            const auto row = row_map[source];
            if (row < 0 || row >= active_rows) throw std::invalid_argument("F40 replay introduced a new episode");
            auto stop = begin + 1;
            while (stop < edges && rows[stop] == source) ++stop;
            const std::int64_t pos = cursors[row], end = ends[row], count = stop - begin;
            if (pos < 0 || end > capacity || end < pos || count > end - pos)
                throw std::invalid_argument("F40 replay exceeds counted row capacity");
            for (std::int64_t k = 0; k < count; ++k) {
                const auto source_column = columns[begin + k];
                if (source_column < 0 || source_column >= right)
                    throw std::invalid_argument("F40 replacement index outside its axis");
                const auto column = column_map[source_column];
                if (column < 0 || column >= right || column > std::numeric_limits<Column>::max())
                    throw std::invalid_argument("F40 replay introduced a new replacement");
                indices[pos + k] = static_cast<Column>(column);
            }
            if (count == 1) weights[pos] = values[begin];
            else std::copy_n(values + begin, count, weights + pos);
            cursors[row] = static_cast<Offset>(pos + count);
            begin = stop;
        }
    }
};

std::int64_t component_root(std::int64_t node, std::int64_t* parent) {
    while (parent[node] != node) {
        parent[node] = parent[parent[node]];
        node = parent[node];
    }
    return node;
}

void update_margin(double value, double& best, double& second) {
    if (value > best) {
        second = best;
        best = value;
    } else if (value > second) {
        second = value;
    }
}

template<class Index>
void observe_candidate_edges(std::int64_t edges, std::int64_t left, std::int64_t right,
        const Index* rows, const Index* columns, const double* weights,
        std::int64_t* counts, std::int64_t* degrees, std::int64_t* parent,
        double* left_best, double* left_second, double* right_best, double* right_second) {
    for (std::int64_t pos = 0; pos < edges;) {
        const auto row = static_cast<std::int64_t>(rows[pos]);
        if (row < 0 || row >= left) throw std::invalid_argument("F40 episode index outside its axis");
        auto root = component_root(row, parent);
        auto best = left_best[row], second = left_second[row];
        const auto begin = pos;
        do {
            const auto column = static_cast<std::int64_t>(columns[pos]);
            if (column < 0 || column >= right) throw std::invalid_argument("F40 replacement index outside its axis");
            const auto node = left + column;
            if (parent[node] != root) {
                const auto other = component_root(node, parent);
                if (root != other) {
                    parent[std::max(root, other)] = std::min(root, other);
                    root = std::min(root, other);
                }
            }
            ++degrees[column];
            update_margin(weights[pos], best, second);
            update_margin(weights[pos], right_best[column], right_second[column]);
            ++pos;
        } while (pos < edges && rows[pos] == row);
        counts[row] += pos - begin;
        left_best[row] = best;
        left_second[row] = second;
    }
}
}  // namespace

extern "C" {
int calibration_f40_cost_group_open(std::int64_t orders, const double* price, const double* quantity,
        void** handle, std::int64_t* groups) noexcept {
    return checked([&] {
        if (orders <= 0) throw std::invalid_argument("F40 cost grouping requires an order axis");
        auto index = std::make_unique<F40CostGroups>(orders, price, quantity);
        *groups = index->size();
        *handle = *groups <= orders / 16 ? index.release() : nullptr;
    });
}

int calibration_f40_cost_group_collect(void* handle, std::int64_t episodes, std::int64_t capacity,
        const std::int64_t* const* integers, const double* const* values, const double* scales,
        std::int64_t* left, std::int64_t* right, double* base, double* ratios,
        std::int64_t* written, std::int64_t* full) noexcept {
    return checked([&] {
        if (!handle || episodes < 0 || capacity < 0)
            throw std::invalid_argument("invalid F40 cost group batch");
        static_cast<F40CostGroups*>(handle)->collect(episodes, capacity, integers, values, scales,
                                                    left, right, base, ratios, *written, *full);
    });
}

void calibration_f40_cost_group_close(void* handle) noexcept {
    delete static_cast<F40CostGroups*>(handle);
}

int calibration_f40_group_observe(void* handle, std::int64_t episodes, std::int64_t left, std::int64_t right,
        double cutoff, const std::int64_t* const* integers, const double* const* values, const double* scales,
        const NumpyLoop* const* math, const std::int64_t* left_axis, const std::int64_t* right_axis,
        std::int64_t* counts, std::int64_t* degrees, std::int64_t* parent, std::int64_t* stats) noexcept {
    return checked([&] {
        if (!handle || episodes < 0 || left < episodes || right <= 0 || left > INT64_MAX-right ||
                !(cutoff > 0. && cutoff < 1.) || !math || !math[0] || !math[1])
            throw std::invalid_argument("invalid F40 grouped observation inputs");
        static_cast<F40CostGroups*>(handle)->observe(episodes,left,right,integers,values,scales,cutoff,math,
            left_axis,right_axis,counts,degrees,parent,stats);
    });
}

int calibration_fill_edges(std::int64_t edges, std::int64_t left, std::int64_t right,
        std::int64_t active_rows, std::int64_t capacity, int input_width, int offset_width, int column_width,
        const void* rows, const void* columns, const double* values, const std::int64_t* row_map,
        const std::int64_t* column_map, void* cursors, const void* ends, void* indices, double* weights) noexcept {
    return checked([&] {
        if (edges < 0 || left < 0 || right < 0 || active_rows < 0 || capacity < 0)
            throw std::invalid_argument("invalid F40 replay dimensions");
        const EdgeScatter scatter{edges, left, right, active_rows, capacity, row_map, column_map, values, weights};
        const auto dispatch = [&](const auto* in_rows) {
            using Index = std::remove_cv_t<std::remove_pointer_t<decltype(in_rows)>>;
            const auto* in_columns = static_cast<const Index*>(columns);
            const auto write = [&](auto* offsets, auto* out_columns) {
                using Offset = std::remove_pointer_t<decltype(offsets)>;
                scatter.fill(in_rows, in_columns, offsets, static_cast<const Offset*>(ends), out_columns);
            };
            if (offset_width == 4 && column_width == 4)
                write(static_cast<std::int32_t*>(cursors), static_cast<std::int32_t*>(indices));
            else if (offset_width == 8 && column_width == 4)
                write(static_cast<std::int64_t*>(cursors), static_cast<std::int32_t*>(indices));
            else if (offset_width == 8 && column_width == 8)
                write(static_cast<std::int64_t*>(cursors), static_cast<std::int64_t*>(indices));
            else throw std::invalid_argument("invalid CSR offset or column width");
        };
        if (input_width == 4) dispatch(static_cast<const std::int32_t*>(rows));
        else if (input_width == 8) dispatch(static_cast<const std::int64_t*>(rows));
        else throw std::invalid_argument("F40 candidate indices require int32 or int64");
    });
}
int calibration_observe_edges(std::int64_t edges, std::int64_t left, std::int64_t right, int width,
        const void* rows, const void* columns, const double* weights,
        std::int64_t* counts, std::int64_t* degrees, std::int64_t* parent,
        double* left_best, double* left_second, double* right_best, double* right_second) noexcept {
    return checked([&] {
        if (edges < 0 || left < 0 || right < 0 || left > std::numeric_limits<std::int64_t>::max() - right)
            throw std::invalid_argument("invalid F40 degree dimensions");
        if (width == 4)
            observe_candidate_edges(edges, left, right, static_cast<const std::int32_t*>(rows),
                static_cast<const std::int32_t*>(columns), weights, counts, degrees, parent,
                left_best, left_second, right_best, right_second);
        else if (width == 8)
            observe_candidate_edges(edges, left, right, static_cast<const std::int64_t*>(rows),
                static_cast<const std::int64_t*>(columns), weights, counts, degrees, parent,
                left_best, left_second, right_best, right_second);
        else throw std::invalid_argument("F40 candidate indices require int32 or int64");
    });
}
const char* calibration_assignment_error() noexcept { return error.c_str(); }
int calibration_assignment_abi() noexcept { return 1; }
int calibration_assignment32(std::int64_t nr, std::int64_t nc, std::int64_t edges,
    const std::int32_t* first, const std::int32_t* columns, const double* costs,
    std::int64_t* result) noexcept { return assignment(nr,nc,edges,first,columns,costs,result); }
int calibration_assignment64(std::int64_t nr, std::int64_t nc, std::int64_t edges,
    const std::int64_t* first, const std::int64_t* columns, const double* costs,
    std::int64_t* result) noexcept { return assignment(nr,nc,edges,first,columns,costs,result); }
int calibration_f40_assignment32(std::int64_t nr, std::int64_t nc, std::int64_t edges,
    const std::int32_t* first, const std::int32_t* columns, const double* weights,
    std::int64_t* result, std::int64_t column_offset, double penalty) noexcept {
    return assignment<true>(nr,nc,edges,first,columns,weights,result,column_offset,penalty);
}
int calibration_f40_assignment64(std::int64_t nr, std::int64_t nc, std::int64_t edges,
    const std::int64_t* first, const std::int64_t* columns, const double* weights,
    std::int64_t* result, std::int64_t column_offset, double penalty) noexcept {
    return assignment<true>(nr,nc,edges,first,columns,weights,result,column_offset,penalty);
}
}
