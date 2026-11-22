#include <algorithm>
#include <cmath>
#include <cstdint>
#include <exception>
#include <limits>
#include <stdexcept>
#include <string>
#include <type_traits>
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
