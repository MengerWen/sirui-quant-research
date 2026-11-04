"""将完整BBO网格直接转为原节点顺序的稀疏目标，不展开全图DataFrame。"""
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
from scipy import sparse, optimize

from algobench import formal_structural_calibration as structural
from algobench.formal_f40_streaming import _roots
from algobench.formal_sparse_assignment import rectangular_sparse_assignment


def _inspect(offsets, starts, events, scores, times, sequences, cancels, event_count, order_count):
    counts, degrees = np.zeros(event_count, np.int64), np.zeros(order_count, np.int64)
    first = np.full((3, order_count), np.iinfo(np.int64).max, np.int64)
    parent = np.arange(event_count + order_count, dtype=np.int64)
    for r in range(order_count):
        for cell in range(offsets[r], offsets[r + 1]):
            if scores[cell] <= 0.:
                continue
            event = events[starts[r] + cell - offsets[r]]
            counts[event] += 1;degrees[r] += 1
            if (times[cell], sequences[cell], cancels[cell]) < (first[0,r], first[1,r], first[2,r]):
                first[0,r], first[1,r], first[2,r] = times[cell], sequences[cell], cancels[cell]
            a, b = event, event_count + r
            while parent[a] != a:
                parent[a] = parent[parent[a]];a = parent[a]
            while parent[b] != b:
                parent[b] = parent[parent[b]];b = parent[b]
            if a != b:
                parent[max(a,b)] = min(a,b)
    return counts, degrees, first, parent


def _fill(offsets, starts, events, scores, row_map, column_map, cursors, indices, values, penalty):
    for r in range(len(offsets) - 1):
        for cell in range(offsets[r], offsets[r + 1]):
            if scores[cell] <= 0.:
                continue
            event = events[starts[r] + cell - offsets[r]]
            row = row_map[event];position = cursors[row]
            indices[position] = column_map[r]
            values[position] = -(scores[cell] - penalty)
            cursors[row] += 1


if structural.njit is not None:
    _inspect = structural.njit(cache=True, nogil=True)(_inspect)
    _fill = structural.njit(cache=True, nogil=True)(_fill)


def match_grid(grid, ts, seq, penalty, *, workers=16, index_dtype=None):
    if hasattr(grid,'flush'):
        grid.flush()
    if len(np.unique(seq)) != len(seq):
        raise ValueError('BBO网格匹配要求唯一事件seq以保持原加速节点轴')
    counts, degrees, first, parent = _inspect(grid.offsets, grid.starts, grid.events,
        grid.scores, grid.times, grid.sequences, grid.cancels, len(ts), len(grid.order_ids))
    if int(counts.sum()) != grid.count:
        raise ValueError('完整BBO网格边数不符')
    left, right = np.flatnonzero(counts), np.flatnonzero(degrees)
    if not len(left):
        return pd.DataFrame({name:pd.Series(dtype='object' if name == 'side' else
            'float64' if name == 'edge_score' else 'int64') for name in
            ('event_id','side','episode_end_ts','episode_end_seq','action_ts','action_seq',
             'cancel_order_id','replacement_order_id','replacement_submit_ts','replacement_submit_seq','edge_score')})
    left = left[np.lexsort((seq[left], ts[left]))]
    right = right[np.lexsort((grid.order_ids[right], first[2,right], first[1,right], first[0,right]))]
    right_rank = np.full(len(grid.order_ids), -1, np.int64)
    right_rank[right] = np.arange(len(right))
    parent = _roots(parent)
    if max(len(left), len(right)) <= structural._DENSE_MATCHING_MAX_NODES:
        left_roots, right_roots = np.zeros(len(left), np.int64), np.zeros(len(right), np.int64)
        components = np.array([0], np.int64)
    else:
        left_roots, right_roots = parent[left], parent[len(ts) + right]
        components = np.unique(left_roots)
    left_order, right_order = np.argsort(left_roots, kind='stable'), np.argsort(right_roots, kind='stable')
    left, right = left[left_order], right[right_order]
    left_roots, right_roots = left_roots[left_order], right_roots[right_order]
    left_edges = np.r_[0, np.searchsorted(left_roots, components[1:], side='left'), len(left)]
    right_edges = np.r_[0, np.searchsorted(right_roots, components[1:], side='left'), len(right)]
    row_map = np.full(len(ts), -1, np.int64)
    row_map[left] = np.arange(len(left))
    column_map = np.full(len(grid.order_ids), -1, np.int64)
    for begin, end in zip(right_edges[:-1], right_edges[1:]):
        column_map[right[begin:end]] = np.arange(end - begin)
    size = grid.count + len(left)
    dtype = np.int32 if max(size, len(left) + len(right)) <= np.iinfo(np.int32).max else np.int64
    if index_dtype is not None:
        if np.dtype(index_dtype) not in (np.dtype(np.int32), np.dtype(np.int64)) or np.iinfo(index_dtype).max < max(size, len(left) + len(right)):
            raise ValueError('BBO目标索引宽度不能表示完整图')
        dtype = index_dtype
    indptr = np.r_[0, np.cumsum(counts[left] + 1)].astype(dtype)
    indices, values = np.empty(size, dtype=dtype), np.empty(size, np.float64)
    cursors = indptr[:-1].copy()
    _fill(grid.offsets, grid.starts, grid.events, grid.scores, row_map, column_map,
        cursors, indices, values, float(penalty))
    if not np.array_equal(cursors, indptr[1:] - 1):
        raise ValueError('完整BBO目标填充与计数不同')
    for number, (begin, end) in enumerate(zip(left_edges[:-1], left_edges[1:])):
        positions = indptr[begin + 1:end + 1] - 1
        indices[positions] = right_edges[number + 1] - right_edges[number] + np.arange(end - begin)
        values[positions] = -np.nextafter(0., 1.)

    def sort_rows(bounds):
        for row in range(*bounds):
            start, end = indptr[row], indptr[row + 1] - 1
            order = np.argsort(indices[start:end], kind='quicksort')
            indices[start:end], values[start:end] = indices[start:end][order], values[start:end][order]
    row_batches = [(begin, min(begin + 128, len(left))) for begin in range(0, len(left), 128)]
    with ThreadPoolExecutor(max_workers=min(workers, max(1,len(row_batches)))) as pool:
        list(pool.map(sort_rows, row_batches))

    def solve(number):
        begin, end = left_edges[number:number + 2]
        rbegin, rend = right_edges[number:number + 2]
        start, stop = indptr[begin], indptr[end]
        local_ptr = indptr[begin:end + 1] - start
        rows, columns = end - begin, rend - rbegin
        dense_limit = (structural._DENSE_MATCHING_MAX_NODES if len(components) == 1
                       else structural._DENSE_COMPONENT_MATCHING_MAX_NODES)
        if max(rows, columns) <= dense_limit:
            objective = np.full((rows, columns + rows), -np.inf)
            for row in range(rows):
                a, b = local_ptr[row], local_ptr[row + 1] - 1
                objective[row, indices[start + a:start + b]] = -values[start + a:start + b]
            objective[np.arange(rows), columns + np.arange(rows)] = 0.
            selected_rows, selected_columns = optimize.linear_sum_assignment(objective, maximize=True)
        else:
            objective = sparse.csr_matrix((rows, columns + rows), dtype=np.float64)
            objective.data, objective.indices, objective.indptr = values[start:stop], indices[start:stop], local_ptr
            objective.has_sorted_indices = objective.has_canonical_format = True
            if not np.shares_memory(objective.data, values) or not np.shares_memory(objective.indices, indices):
                raise MemoryError('BBO稀疏目标发生非预留的完整复制')
            selected_rows, selected_columns = rectangular_sparse_assignment(objective, maximize=False)
        actual = selected_columns < columns
        return left[begin + selected_rows[actual]], right[rbegin + selected_columns[actual]]
    with ThreadPoolExecutor(max_workers=min(workers, max(1,len(components)))) as pool:
        results = list(pool.map(solve, range(len(components))))
    events = np.concatenate([row[0] for row in results])
    replacements = np.concatenate([row[1] for row in results])
    event_lookup = grid.event_codes[events]
    cells = grid.offsets[replacements] + event_lookup - grid.starts[replacements]
    if np.any(grid.scores[cells] <= penalty):
        raise ValueError('BBO匹配返回非正调整权重')
    order = np.lexsort((right_rank[replacements], grid.order_seq[replacements], grid.order_ts[replacements],
        seq[events], ts[events]))
    events, replacements, cells = events[order], replacements[order], cells[order]
    return pd.DataFrame(dict(event_id=events, side=np.full(len(events), 'B' if grid.side == 0 else 'S'),
        episode_end_ts=ts[events], episode_end_seq=seq[events], action_ts=grid.time_axis[grid.times[cells]],
        action_seq=grid.sequence_axis[grid.sequences[cells]], cancel_order_id=grid.order_ids[grid.cancels[cells]],
        replacement_order_id=grid.order_ids[replacements], replacement_submit_ts=grid.order_ts[replacements],
        replacement_submit_seq=grid.order_seq[replacements], edge_score=grid.scores[cells]))
