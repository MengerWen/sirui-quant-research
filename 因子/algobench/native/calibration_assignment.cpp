#include "pair_frozen_loop.hpp"

#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstdint>
#include <exception>
#include <future>
#include <limits>
#include <map>
#include <memory>
#include <numeric>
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
void update_margin(double value, double& best, double& second);

void frozen_f40_unary(const NumpyLoop& loop, const double* values, double* results, std::int64_t count) {
    if (!count) return;
    char* data[] = {reinterpret_cast<char*>(const_cast<double*>(values)), reinterpret_cast<char*>(results)};
    const std::intptr_t dimensions[] = {static_cast<std::intptr_t>(count)}, strides[] = {8, 8};
    if (loop.loop(loop.context, data, dimensions, strides, loop.auxdata))
        throw std::runtime_error("F40 grouped scoring requires the frozen NumPy weight");
}

double frozen_f40_unary(const NumpyLoop& loop, double value) {
    double result;
    frozen_f40_unary(loop, &value, &result, 1);
    return result;
}

struct F40GroupBatch {
    using Index = std::int64_t;
    const Index* const* integers;
    const double* const* values;
    const double* scales;
    const NumpyLoop* const* math;
    double cutoff, log_cutoff, tolerance;

    double base(Index ep, Index order, double distance) const {
        const auto wall = (integers[3][order] - integers[4][ep]) / 1e9;
        const auto gap = values[0][order] - static_cast<double>(integers[5][ep]);
        return -0.5 * (wall / scales[2]) - 0.5 * (gap / scales[3]) - distance / scales[4];
    }
};

class F40CostGroups {
    using Index = std::int64_t;

public:
    F40CostGroups(Index orders, const double* price, const double* quantity) : groups_(orders), ranks_(orders),
        head_words_((orders + 63) / 64), occupied_words_((head_words_.size() + 63) / 64) {
        std::map<std::pair<double, double>, Index> ids;
        for (Index order = 0; order < orders; ++order) {
            if (!std::isfinite(price[order]) || !std::isfinite(quantity[order]) || price[order] <= 0 || quantity[order] <= 0)
                throw std::invalid_argument("F40 cost grouping requires positive finite order price and quantity");
            const auto [position, first] = ids.try_emplace({price[order], quantity[order]}, positions_.size());
            const auto group = position->second;
            if (first) {
                positions_.emplace_back();
                insert_head(order);
            }
            groups_[order] = group;
            ranks_[order] = positions_[group].size();
            positions_[group].push_back(order);
        }
    }

    Index size() const { return static_cast<Index>(positions_.size()); }

    template<bool BoundWeights = false>
    void collect(Index episodes, Index capacity, const Index* const* integers, const double* const* values,
                 const double* scales, Index* episode, Index* order, double* base, double* ratios,
                 Index& written, Index& full, double theta_quantity = 1., const NumpyLoop* log = nullptr) {
        const auto queries = integers[0], low = integers[1], high = integers[2];
        const auto order_time = integers[3], end_time = integers[4], end_sequence = integers[5];
        const auto seq = values[0], price = values[1], quantity = values[2];
        const auto end_price = values[3], consumed = values[4];
        written = full = 0;
        for (Index query = 0; query < episodes; ++query) {
            const auto ep = queries[query];
            double lower_bound = -std::numeric_limits<double>::infinity();
            visit(low[ep], high[ep], [&](Index, Index head, const auto& positions, Index rank) {
                const auto distance = std::abs(price[head] - end_price[ep]) / scales[0];
                if (distance > scales[1]) return;
                const auto begin = positions.begin() + rank;
                full += std::lower_bound(begin, positions.end(), high[ep]) - begin;
                const auto wall = (order_time[head] - end_time[ep]) / 1e9;
                const auto gap = seq[head] - static_cast<double>(end_sequence[ep]);
                const auto score = -0.5 * (wall / scales[2]) - 0.5 * (gap / scales[3]) - distance / scales[4];
                if constexpr (BoundWeights) {
                    if (score < lower_bound) return;
                }
                const auto ratio = quantity[head] / consumed[ep];
                if constexpr (BoundWeights) {
                    const auto adjusted = score - std::abs(frozen_f40_unary(*log, ratio)) / theta_quantity;
                    if (adjusted < lower_bound) return;
                    // Keep near ties for the final frozen exponential and stable winner selection.
                    lower_bound = std::max(lower_bound, adjusted - 1e-10 * std::max(1., std::abs(adjusted)));
                }
                if (written == capacity) throw std::invalid_argument("F40 cost group buffer is full");
                episode[written] = ep;
                order[written] = head;
                base[written] = score;
                ratios[written++] = ratio;
            });
        }
    }

    void observe(Index episodes, Index left_count, Index right_count,
                 const Index* const* integers, const double* const* values, const double* scales,
                 double cutoff, const NumpyLoop* const* math, const Index* left_axis, const Index* right_axis,
                 Index* counts, Index* degrees, Index* parent, Index* stats,
                 Index query_start = 0, Index query_stop = -1) {
        if (query_stop < 0) query_stop = episodes;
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
        const F40GroupBatch batch{integers, values, scales, math, cutoff, log_cutoff,
                                  1e-10 * std::max(1., std::abs(log_cutoff))};
        const auto link = [&](Index a, Index b) {
            a = component_root(a, parent);
            b = component_root(b, parent);
            if (a != b) parent[std::max(a, b)] = std::min(a, b);
        };
        for (Index query = query_start; query < query_stop; ++query) {
            const auto ep = integers[0][query];
            if (ep < 0 || ep >= episodes || left_axis[ep] < 0 || left_axis[ep] >= left_count)
                throw std::invalid_argument("F40 grouped episode outside its axis");
            const auto row = left_axis[ep];
            visit_positive(ep,batch,stats,[&](Index group, const auto& positions, Index rank, Index end, double, double) {
                const auto count = end-rank;
                counts[row] += count;
                ++degree_delta[group][rank];
                --degree_delta[group][end];
                if (count > 1) {
                    ++connected_delta[group][rank];
                    --connected_delta[group][end-1];
                }
                link(row, left_count + right_axis[positions[rank]]);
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

    void observe_tiled(Index episodes, Index left_count, Index right_count,
                 const Index* const* integers, const double* const* values, const double* scales,
                 double cutoff, const NumpyLoop* const* math, const Index* left_axis, const Index* right_axis,
                 Index* counts, Index* degrees, Index* parent, Index* stats, Index workers) {
        const auto queries = integers[0], low = integers[1], high = integers[2];
        std::vector<Index> work(episodes + 1);
        Index previous_low = position_;
        for (Index query = 0; query < episodes; ++query) {
            const auto ep = queries[query];
            if (ep < 0 || ep >= episodes || low[ep] < previous_low || high[ep] < low[ep]
                    || high[ep] > static_cast<Index>(groups_.size()))
                throw std::invalid_argument("F40 grouped observation windows must advance within the order axis");
            const auto weight = std::max<Index>(1, high[ep] - low[ep]);
            if (work[query] > INT64_MAX - weight)
                throw std::invalid_argument("F40 grouped observation workload exceeds its axis");
            work[query + 1] = work[query] + weight;
            previous_low = low[ep];
        }
        std::vector<Index> cuts{0};
        for (Index worker = 1; worker < workers; ++worker) {
            const auto target = (work.back() / workers) * worker;
            cuts.push_back(std::lower_bound(work.begin(), work.end(), target) - work.begin());
        }
        cuts.push_back(episodes);
        struct Tile {
            std::vector<Index> counts, degrees, parent;
            std::array<Index, 4> stats{};
            Tile() = default;
            Tile(Index left, Index right) : counts(left), degrees(right), parent(left + right) {
                std::iota(parent.begin(), parent.end(), Index{0});
            }
        };
        std::vector<std::future<Tile>> jobs;
        for (Index worker = 0; worker < workers; ++worker) {
            const auto begin = cuts[worker], end = cuts[worker + 1];
            if (begin == end) continue;
            jobs.push_back(std::async(std::launch::async, [&, begin, end] {
                F40CostGroups local = *this;
                local.seek(low[queries[begin]]);
                Tile tile(left_count, right_count);
                local.observe(episodes, left_count, right_count, integers, values, scales, cutoff, math,
                    left_axis, right_axis, tile.counts.data(), tile.degrees.data(), tile.parent.data(),
                    tile.stats.data(), begin, end);
                return tile;
            }));
        }
        std::fill_n(stats, 4, Index{0});
        std::vector<Index> degree_sum(right_count);
        for (auto& job : jobs) {
            const auto tile = job.get();
            for (std::size_t i = 0; i < tile.stats.size(); ++i) stats[i] += tile.stats[i];
            for (Index row = 0; row < left_count; ++row) counts[row] += tile.counts[row];
            for (Index column = 0; column < right_count; ++column) degree_sum[column] += tile.degrees[column];
            for (Index index = 0; index < left_count + right_count; ++index) {
                if (tile.parent[index] == index) continue;
                const auto a = component_root(index, parent);
                const auto b = component_root(tile.parent[index], parent);
                if (a != b) parent[std::max(a, b)] = std::min(a, b);
            }
        }
        for (std::size_t order = 0; order < groups_.size(); ++order) {
            degrees[right_axis[order]] = degree_sum[right_axis[order]];
        }
        if (episodes) seek(previous_low);
    }

    template<class Offset, class Column>
    void fill(Index episodes, Index left_count, Index right_count, Index active_rows, Index capacity,
            const F40GroupBatch& batch, const Index* left_axis, const Index* right_axis,
            const Index* row_map, const Index* column_map, const Offset* offsets, Column* indices, double* weights,
            double* left_best, double* left_second, double* right_best, double* right_second, Index* stats,
            Index query_start = 0, Index query_stop = -1) {
        if (query_stop < 0) query_stop = episodes;
        for (std::size_t order = 0; order < groups_.size(); ++order) {
            if (right_axis[order] < 0 || right_axis[order] >= right_count)
                throw std::invalid_argument("F40 grouped fill order outside its axis");
        }
        std::fill_n(stats, 4, Index{0});
        std::vector<std::uint64_t> selected;
        std::vector<double> distances(positions_.size()), quantity_costs(positions_.size()), ratios, logs;
        std::vector<Index> active_groups, right_nodes;
        std::vector<bool> filled(active_rows);
        for (Index query = query_start; query < query_stop; ++query) {
            const auto ep = batch.integers[0][query];
            if (ep < 0 || ep >= episodes || left_axis[ep] < 0 || left_axis[ep] >= left_count)
                throw std::invalid_argument("F40 grouped fill episode outside its axis");
            const auto low = batch.integers[1][ep], high = batch.integers[2][ep];
            if (low < 0 || high < low || high > static_cast<Index>(groups_.size()))
                throw std::invalid_argument("invalid F40 grouped fill window");
            selected.assign((high-low+63)/64, 0);
            active_groups.clear();
            ratios.clear();
            visit_positive(ep,batch,stats,[&](Index group, const auto& positions, Index first, Index end,
                                              double distance, double ratio) {
                active_groups.push_back(group);
                distances[group] = distance;
                ratios.push_back(ratio);
                for (auto i = first; i < end; ++i) {
                    const auto position = positions[i]-low;
                    selected[position>>6] |= std::uint64_t{1} << (position&63);
                }
            });
            const auto left = left_axis[ep], row = row_map[left];
            if (active_groups.empty()) {
                if (row >= 0) throw std::invalid_argument("F40 grouped fill omitted a counted episode");
                continue;
            }
            if (row < 0 || row >= active_rows || filled[row])
                throw std::invalid_argument("F40 grouped fill introduced a new or duplicate episode");
            const Index begin = offsets[row], end = offsets[row+1];
            if (begin < 0 || end > capacity || end <= begin)
                throw std::invalid_argument("F40 grouped fill exceeds counted row capacity");
            logs.resize(ratios.size());
            frozen_f40_unary(*batch.math[1], ratios.data(), logs.data(), ratios.size());
            for (std::size_t i = 0; i < logs.size(); ++i)
                quantity_costs[active_groups[i]] = std::abs(logs[i])/batch.scales[5];
            right_nodes.clear();
            right_nodes.reserve(end-begin);
            auto cursor = begin;
            Index previous = -1;
            // Walking the bitmap emits each order once in the canonical column order.
            for (std::size_t word = 0; word < selected.size(); ++word) {
                for (auto mask = selected[word]; mask; mask &= mask-1) {
                    const auto position = low+static_cast<Index>(word*64+std::countr_zero(mask));
                    const auto right = right_axis[position], column = column_map[right];
                    if (cursor >= end || column <= previous || column >= right_count
                            || column > std::numeric_limits<Column>::max())
                        throw std::invalid_argument("F40 grouped fill columns differ from counted CSR");
                    const auto group = groups_[position];
                    indices[cursor] = static_cast<Column>(column);
                    weights[cursor++] = (batch.base(ep,position,distances[group])-quantity_costs[group])/3.;
                    right_nodes.push_back(right);
                    previous = column;
                }
            }
            if (cursor != end) throw std::invalid_argument("F40 grouped fill changed the counted row size");
            frozen_f40_unary(*batch.math[0], weights+begin, weights+begin, end-begin);
            auto best = left_best[left], second = left_second[left];
            for (Index i = begin; i < end; ++i) {
                const auto weight = weights[i];
                if (!(weight > batch.cutoff) || !std::isfinite(weight))
                    throw std::invalid_argument("F40 grouped fill changed the strict positive cutoff");
                const auto right = right_nodes[i-begin];
                update_margin(weight,best,second);
                update_margin(weight,right_best[right],right_second[right]);
            }
            left_best[left] = best;
            left_second[left] = second;
            filled[row] = true;
        }
        if (query_start == 0 && query_stop == episodes
                && (std::find(filled.begin(), filled.end(), false) != filled.end() || stats[1] != capacity))
            throw std::invalid_argument("F40 grouped fill differs from its counted graph");
    }

    template<class Offset, class Column>
    void fill_tiled(Index episodes, Index left_count, Index right_count, Index active_rows, Index capacity,
            const F40GroupBatch& batch, const Index* left_axis, const Index* right_axis,
            const Index* row_map, const Index* column_map, const Offset* offsets, Column* indices, double* weights,
            double* left_best, double* left_second, double* right_best, double* right_second, Index* stats,
            Index workers) const {
        std::vector<Index> edge_prefix(episodes + 1);
        std::vector<unsigned char> seen_episodes(episodes), seen_rows(active_rows);
        for (Index query = 0; query < episodes; ++query) {
            const auto ep = batch.integers[0][query];
            if (ep < 0 || ep >= episodes || seen_episodes[ep]++)
                throw std::invalid_argument("F40 tiled fill requires unique episodes");
            const auto left = left_axis[ep];
            if (left < 0 || left >= left_count)
                throw std::invalid_argument("F40 tiled episode outside its axis");
            const auto row = row_map[left];
            if (row < -1 || row >= active_rows || (row >= 0 && seen_rows[row]++))
                throw std::invalid_argument("F40 tiled fill requires disjoint CSR rows");
            edge_prefix[query + 1] = edge_prefix[query];
            if (row >= 0) {
                const Index begin = offsets[row], end = offsets[row + 1];
                if (begin < 0 || end <= begin || end > capacity || edge_prefix[query] > capacity - (end - begin))
                    throw std::invalid_argument("F40 tiled fill row exceeds its capacity");
                edge_prefix[query + 1] += end - begin;
            }
        }
        if (edge_prefix.back() != capacity || std::find(seen_rows.begin(), seen_rows.end(), 0) != seen_rows.end())
            throw std::invalid_argument("F40 tiled fill does not cover the counted graph");

        std::vector<Index> cuts{0};
        for (Index worker = 1; worker < workers; ++worker) {
            const auto target = (capacity / workers) * worker;
            cuts.push_back(std::lower_bound(edge_prefix.begin(), edge_prefix.end(), target) - edge_prefix.begin());
        }
        cuts.push_back(episodes);

        struct Tile {
            std::array<Index, 4> stats{};
            std::vector<double> best, second;
            Tile() = default;
            explicit Tile(Index size) : best(size, -std::numeric_limits<double>::infinity()),
                second(size, -std::numeric_limits<double>::infinity()) {}
        };
        std::vector<std::future<Tile>> jobs;
        for (Index worker = 0; worker < workers; ++worker) {
            const auto begin = cuts[worker], end = cuts[worker + 1];
            if (begin == end) continue;
            jobs.push_back(std::async(std::launch::async, [&, begin, end] {
                F40CostGroups local = *this;
                local.seek(batch.integers[1][batch.integers[0][begin]]);
                Tile result(right_count);
                local.fill(episodes, left_count, right_count, active_rows, capacity, batch,
                    left_axis, right_axis, row_map, column_map, offsets, indices, weights,
                    left_best, left_second, result.best.data(), result.second.data(), result.stats.data(), begin, end);
                if (result.stats[1] != edge_prefix[end] - edge_prefix[begin])
                    throw std::invalid_argument("F40 tiled fill changed the counted row sizes");
                return result;
            }));
        }
        std::fill_n(stats, 4, Index{0});
        for (auto& job : jobs) {
            const auto tile = job.get();
            for (std::size_t i = 0; i < tile.stats.size(); ++i) stats[i] += tile.stats[i];
            for (Index right = 0; right < right_count; ++right) {
                update_margin(tile.best[right], right_best[right], right_second[right]);
                update_margin(tile.second[right], right_best[right], right_second[right]);
            }
        }
    }

private:
    void insert_head(Index order) {
        const auto word = order / 64;
        head_words_[word] |= std::uint64_t{1} << (order % 64);
        occupied_words_[word / 64] |= std::uint64_t{1} << (word % 64);
    }

    void remove_head(Index order) {
        const auto word = order / 64;
        head_words_[word] &= ~(std::uint64_t{1} << (order % 64));
        if (!head_words_[word]) occupied_words_[word / 64] &= ~(std::uint64_t{1} << (word % 64));
    }

    void seek(Index lower) {
        if (lower < 0 || lower > static_cast<Index>(groups_.size()))
            throw std::invalid_argument("F40 tiled fill starts outside the order axis");
        position_ = lower;
        std::fill(head_words_.begin(), head_words_.end(), 0);
        std::fill(occupied_words_.begin(), occupied_words_.end(), 0);
        for (const auto& orders : positions_) {
            const auto head = std::lower_bound(orders.begin(), orders.end(), lower);
            if (head != orders.end()) insert_head(*head);
        }
    }

    template<class Visitor>
    void visit_positive(Index ep, const F40GroupBatch& batch, Index* stats, Visitor&& emit) {
        const auto low = batch.integers[1][ep], high = batch.integers[2][ep];
        visit(low, high, [&](Index group, Index head, const auto& positions, Index rank) {
            const auto distance = std::abs(batch.values[1][head]-batch.values[3][ep]) / batch.scales[0];
            if (distance > batch.scales[1]) return;
            const auto first = positions.begin() + rank;
            const auto stop = std::lower_bound(first, positions.end(), high);
            stats[0] += stop-first;
            const auto ratio = batch.values[2][head] / batch.values[4][ep];
            const auto quantity_cost = std::abs(std::log(ratio)) / batch.scales[5];
            const auto positive = [&](Index position) {
                const auto base = batch.base(ep, position, distance);
                const auto score = (base - quantity_cost) / 3.;
                if (std::abs(score-batch.log_cutoff) > batch.tolerance) return score > batch.log_cutoff;
                ++stats[3];
                const auto exact_quantity = std::abs(frozen_f40_unary(*batch.math[1], ratio)) / batch.scales[5];
                return frozen_f40_unary(*batch.math[0], (base - exact_quantity) / 3.) > batch.cutoff;
            };
            if (!positive(head)) return;
            const auto end = std::partition_point(first+1, stop, positive) - positions.begin();
            stats[1] += end-rank;
            ++stats[2];
            emit(group, positions, rank, end, distance, ratio);
        });
    }

    template<class Visitor>
    void visit(Index left, Index right, Visitor&& visitor) {
        if (left < position_ || right < left || right > static_cast<Index>(groups_.size()))
            throw std::invalid_argument("F40 group windows must advance within the order axis");
        while (position_ < left) {
            const auto previous = position_++;
            const auto& positions = positions_[groups_[previous]];
            const auto rank = ranks_[previous] + 1;
            remove_head(previous);
            if (rank < static_cast<Index>(positions.size())) insert_head(positions[rank]);
        }
        if (left == right) return;
        const auto first_word = left / 64, last_word = (right - 1) / 64;
        for (auto block = first_word / 64; block <= last_word / 64; ++block) {
            auto words = occupied_words_[block];
            if (block == first_word / 64) words &= ~std::uint64_t{0} << (first_word % 64);
            for (; words; words &= words - 1) {
                const auto word = block * 64 + std::countr_zero(words);
                if (word > last_word) return;
                for (auto heads = head_words_[word]; heads; heads &= heads - 1) {
                    const auto head = word * 64 + std::countr_zero(heads);
                    if (head >= right) return;
                    const auto group = groups_[head];
                    visitor(group, head, positions_[group], ranks_[head]);
                }
            }
        }
    }
    std::vector<std::vector<Index>> positions_;
    std::vector<Index> groups_, ranks_;
    // One active head per group. The outer bitmap skips empty stretches of the order axis.
    std::vector<std::uint64_t> head_words_, occupied_words_;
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

int calibration_f40_cost_group_best_collect(void* handle, std::int64_t episodes, std::int64_t capacity,
        const std::int64_t* const* integers, const double* const* values, const double* scales,
        std::int64_t* left, std::int64_t* right, double* base, double* ratios,
        std::int64_t* written, std::int64_t* full, double theta_quantity, const NumpyLoop* log) noexcept {
    return checked([&] {
        if (!handle || episodes < 0 || capacity < 0 || !log || !log->loop
                || !std::isfinite(theta_quantity) || theta_quantity <= 0.)
            throw std::invalid_argument("invalid F40 best-head batch");
        static_cast<F40CostGroups*>(handle)->collect<true>(episodes, capacity, integers, values, scales,
            left, right, base, ratios, *written, *full, theta_quantity, log);
    });
}

void calibration_f40_cost_group_close(void* handle) noexcept {
    delete static_cast<F40CostGroups*>(handle);
}

int calibration_f40_group_observe_tiled(void* handle, std::int64_t episodes, std::int64_t left, std::int64_t right,
        double cutoff, const std::int64_t* const* integers, const double* const* values, const double* scales,
        const NumpyLoop* const* math, const std::int64_t* left_axis, const std::int64_t* right_axis,
        std::int64_t* counts, std::int64_t* degrees, std::int64_t* parent, std::int64_t* stats, int workers) noexcept {
    return checked([&] {
        if (!handle || episodes < 0 || left < episodes || right <= 0 || left > INT64_MAX-right || workers < 1 || workers > 8 ||
                !(cutoff > 0. && cutoff < 1.) || !math || !math[0] || !math[1])
            throw std::invalid_argument("invalid F40 grouped observation inputs");
        auto& groups = *static_cast<F40CostGroups*>(handle);
        if (workers == 1 || episodes < workers) {
            groups.observe(episodes,left,right,integers,values,scales,cutoff,math,
                left_axis,right_axis,counts,degrees,parent,stats);
        } else {
            groups.observe_tiled(episodes,left,right,integers,values,scales,cutoff,math,
                left_axis,right_axis,counts,degrees,parent,stats,workers);
        }
    });
}

int calibration_f40_group_observe(void* handle, std::int64_t episodes, std::int64_t left, std::int64_t right,
        double cutoff, const std::int64_t* const* integers, const double* const* values, const double* scales,
        const NumpyLoop* const* math, const std::int64_t* left_axis, const std::int64_t* right_axis,
        std::int64_t* counts, std::int64_t* degrees, std::int64_t* parent, std::int64_t* stats) noexcept {
    return calibration_f40_group_observe_tiled(handle,episodes,left,right,cutoff,integers,values,scales,math,
        left_axis,right_axis,counts,degrees,parent,stats,1);
}

int calibration_f40_group_fill_tiled(void* handle, std::int64_t episodes, std::int64_t left, std::int64_t right,
        std::int64_t active_rows, std::int64_t capacity, int offset_width, int column_width, double cutoff,
        const std::int64_t* const* integers, const double* const* values, const double* scales,
        const NumpyLoop* const* math, const std::int64_t* left_axis, const std::int64_t* right_axis,
        const std::int64_t* row_map, const std::int64_t* column_map, const void* offsets, void* indices,
        double* weights, double* left_best, double* left_second, double* right_best, double* right_second,
        std::int64_t* stats, int workers) noexcept {
    return checked([&] {
        if (!handle || episodes < 0 || left < episodes || right <= 0 || active_rows <= 0 || capacity <= 0
                || workers < 1 || workers > 8
                || !(cutoff > 0. && cutoff < 1.) || !math || !math[0] || !math[1])
            throw std::invalid_argument("invalid F40 grouped fill inputs");
        const auto log_cutoff = std::log(cutoff);
        const F40GroupBatch batch{integers,values,scales,math,cutoff,log_cutoff,
                                  1e-10 * std::max(1., std::abs(log_cutoff))};
        const auto emit = [&](const auto* in_offsets, auto* out_indices) {
            auto& groups = *static_cast<F40CostGroups*>(handle);
            if (workers == 1) {
                groups.fill(episodes, left, right, active_rows, capacity, batch,
                    left_axis, right_axis, row_map, column_map, in_offsets, out_indices, weights,
                    left_best, left_second, right_best, right_second, stats);
            } else {
                groups.fill_tiled(episodes, left, right, active_rows, capacity, batch,
                    left_axis, right_axis, row_map, column_map, in_offsets, out_indices, weights,
                    left_best, left_second, right_best, right_second, stats, workers);
            }
        };
        if (offset_width == 4 && column_width == 4)
            emit(static_cast<const std::int32_t*>(offsets),static_cast<std::int32_t*>(indices));
        else if (offset_width == 8 && column_width == 4)
            emit(static_cast<const std::int64_t*>(offsets),static_cast<std::int32_t*>(indices));
        else if (offset_width == 8 && column_width == 8)
            emit(static_cast<const std::int64_t*>(offsets),static_cast<std::int64_t*>(indices));
        else throw std::invalid_argument("invalid grouped CSR offset or column width");
    });
}

int calibration_f40_group_fill(void* handle, std::int64_t episodes, std::int64_t left, std::int64_t right,
        std::int64_t active_rows, std::int64_t capacity, int offset_width, int column_width, double cutoff,
        const std::int64_t* const* integers, const double* const* values, const double* scales,
        const NumpyLoop* const* math, const std::int64_t* left_axis, const std::int64_t* right_axis,
        const std::int64_t* row_map, const std::int64_t* column_map, const void* offsets, void* indices,
        double* weights, double* left_best, double* left_second, double* right_best, double* right_second,
        std::int64_t* stats) noexcept {
    return calibration_f40_group_fill_tiled(handle, episodes, left, right, active_rows, capacity, offset_width,
        column_width, cutoff, integers, values, scales, math, left_axis, right_axis, row_map, column_map,
        offsets, indices, weights, left_best, left_second, right_best, right_second, stats, 1);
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
