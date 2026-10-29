#include <algorithm>
#include <cmath>
#include <cstdint>
#include <exception>
#include <limits>
#include <stdexcept>
#include <string>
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
template<class Index>
int assignment(std::int64_t nr, std::int64_t nc, std::int64_t edges,
                           const Index* first, const Index* columns,
                           const double* costs, std::int64_t* x) noexcept {
    return checked([&] {
        if (nr < 0 || nc <= nr || edges < 0 || first[0] != 0 || first[nr] != edges)
            throw std::invalid_argument("invalid rectangular assignment axes");
        std::vector<double> v(nc, 0), distance(nc);
        std::vector<std::int64_t> y(nc, -1), seen(nc, 0), settled(nc, 0), todo(nc), lab(nc), reached(nc);
        std::fill(x, x + nr, -1);
        const auto assign = [&](std::int64_t j, std::int64_t i0) {
            while (true) {
                const auto i = lab[j];
                y[j] = i;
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
            for (auto t = first[i0]; t < first[i0+1]; ++t) {
                const auto j = columns[t];
                const auto value = costs[t] - v[j];
                distance[j] = value; seen[j] = epoch; lab[j] = i0;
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
                auto t0 = first[i];
                while (columns[t0] != j0) ++t0;
                const auto offset = costs[t0] - v[j0] - minimum;
                for (auto t = first[i]; t < first[i+1]; ++t) {
                    const auto j = columns[t];
                    if (settled[j] == epoch) continue;
                    const auto value = costs[t] - v[j] - offset;
                    const auto old = seen[j] == epoch ? distance[j] : std::numeric_limits<double>::infinity();
                    if (value < old) {
                        if (seen[j] != epoch) reached[reached_count++] = j;
                        distance[j] = value; seen[j] = epoch; lab[j] = i;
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
extern "C" {
const char* calibration_assignment_error() noexcept { return error.c_str(); }
int calibration_assignment_abi() noexcept { return 1; }
int calibration_assignment32(std::int64_t nr, std::int64_t nc, std::int64_t edges,
    const std::int32_t* first, const std::int32_t* columns, const double* costs,
    std::int64_t* result) noexcept { return assignment(nr,nc,edges,first,columns,costs,result); }
int calibration_assignment64(std::int64_t nr, std::int64_t nc, std::int64_t edges,
    const std::int64_t* first, const std::int64_t* columns, const double* costs,
    std::int64_t* result) noexcept { return assignment(nr,nc,edges,first,columns,costs,result); }
}
