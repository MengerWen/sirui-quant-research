"""Rectangular LAPJVsp with generation-tagged search workspaces.

Adapted from SciPy 1.18.0 scipy/sparse/csgraph/_matching.pyx.
The augmenting-path order and floating-point operations follow that implementation.
Generation tags and reached-column scans avoid visiting untouched workspace entries.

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
"""

import numpy as np
from .formal_structural_calibration import njit


def _assign(lab, y, x, j, i0):
    while True:
        i = lab[j]
        y[j] = i
        k = j
        j = x[i]
        x[i] = k
        if i == i0:
            return


if njit is not None:
    _assign = njit(cache=True)(_assign)


def _rectangular_assignment(first, columns, costs, nr, nc):
    v = np.zeros(nc)
    x, y = np.full(nr,-1,np.int64), np.full(nc,-1,np.int64)
    distance = np.empty(nc)
    seen, settled = np.zeros(nc,np.int64), np.zeros(nc,np.int64)
    todo, lab = np.empty(nc,np.int64), np.empty(nc,np.int64)
    reached = np.empty(nc, np.int64)
    for i0 in range(nr):
        epoch = i0+1
        reached_count = 0
        minimum = np.inf
        head = -1
        for t in range(first[i0], first[i0+1]):
            j = columns[t]
            value = costs[t]-v[j]
            distance[j], seen[j], lab[j] = value, epoch, i0
            reached[reached_count] = j
            reached_count += 1
            if value <= minimum:
                if value < minimum:
                    head, minimum = -1, value
                head += 1
                todo[head] = j
        finished = False
        for position in range(head+1):
            j = todo[position]
            if y[j] == -1:
                _assign(lab,y,x,j,i0)
                finished = True
                break
            settled[j] = epoch
        if finished:
            continue
        tail, last = nc-1, nc
        while True:
            if head < 0:
                raise ValueError("no full matching exists")
            j0 = todo[head]
            head -= 1
            i = y[j0]
            todo[tail] = j0
            tail -= 1
            t0 = first[i]
            while columns[t0] != j0:
                t0 += 1
            offset = costs[t0]-v[j0]-minimum
            for t in range(first[i], first[i+1]):
                j = columns[t]
                if settled[j] != epoch:
                    value = costs[t]-v[j]-offset
                    old = distance[j] if seen[j] == epoch else np.inf
                    if value < old:
                        if seen[j] != epoch:
                            reached[reached_count] = j
                            reached_count += 1
                        distance[j], seen[j], lab[j] = value, epoch, i
                        if value == minimum:
                            if y[j] == -1:
                                for k in range(last,nc):
                                    column = todo[k]
                                    v[column] += distance[column]-minimum
                                _assign(lab,y,x,j,i0)
                                finished = True
                                break
                            head += 1
                            todo[head] = j
                            settled[j] = epoch
            if finished:
                break
            if head == -1:
                minimum, last = np.inf, tail+1
                first_minimum_column = nc
                for reached_position in range(reached_count):
                    j = reached[reached_position]
                    if distance[j] != np.inf and distance[j] <= minimum and settled[j] != epoch:
                        if distance[j] < minimum:
                            head, minimum = -1, distance[j]
                            first_minimum_column = j
                        elif j < first_minimum_column:
                            # Equal signed zeros retain the lowest-column value,
                            # exactly as the ascending full-column scan does.
                            minimum, first_minimum_column = distance[j], j
                        head += 1
                        todo[head] = j
                if head > 0:
                    todo[:head+1].sort()
                for position in range(head+1):
                    j = todo[position]
                    if y[j] == -1:
                        for k in range(last,nc):
                            column = todo[k]
                            v[column] += distance[column]-minimum
                        _assign(lab,y,x,j,i0)
                        finished = True
                        break
                    settled[j] = epoch
                if finished:
                    break
    return x


if njit is not None:
    _rectangular_assignment = njit(cache=True,nogil=True)(_rectangular_assignment)


def rectangular_sparse_assignment(graph, *, maximize=False):
    """Solve sorted unique finite rectangular CSR inputs in SciPy's node order."""
    if graph.format != "csr" or not graph.has_canonical_format or graph.shape[0] >= graph.shape[1]:
        raise ValueError("assignment requires canonical CSR with more columns than rows")
    if not np.isfinite(graph.data).all() or np.any(graph.data == 0):
        raise ValueError("assignment requires finite nonzero edge costs")
    costs = -graph.data if maximize else graph.data
    from .formal_pair_native import current_pair_native_execution, sparse_assignment
    from .formal_calibration_assignment_native import current_calibration_assignment
    calibration=current_calibration_assignment()
    solver = (calibration.solve if calibration is not None else
              sparse_assignment if current_pair_native_execution().enabled else _rectangular_assignment)
    result = solver(graph.indptr,graph.indices,costs,*graph.shape)
    return np.arange(graph.shape[0]),result
