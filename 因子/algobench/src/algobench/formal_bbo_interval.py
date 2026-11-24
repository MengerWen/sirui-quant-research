"""用有界事件区间定位 BBO 图边；区间外的完整候选继续使用原哈希图。"""
from contextlib import nullcontext

import numpy as np
import pandas as pd

from .formal_bbo_matching import BboEdgeAccumulator, _put_edge, _graph_function, njit


def _accumulate_intervals(slots, row_starts, row_stops, row_offsets, row_origins, event_codes, event_sides,
        data, scores, count, fallback_slots, fallback_data, fallback_scores, fallback_count,
        starts, stops, events, kernels, values, sources, row_codes, sides,
        positions, new_id, action_ts, action_seq, old_id, new_ts, new_seq,
        candidate, amplitude, limit, source_offset, multiply, tiles):
    consumed = direct_count = outside_directory = before_interval = after_interval = wrong_side = 0
    while candidate < len(starts) and consumed < limit:
        if amplitude >= stops[candidate]:
            candidate += 1
            if candidate < len(starts):
                amplitude = starts[candidate]
            continue
        event, kernel = events[candidate], kernels[candidate]
        stop = min(stops[candidate], amplitude + limit - consumed)
        ordinal_offset = source_offset + consumed - amplitude
        consumed += stop - amplitude
        while amplitude < stop:
            code, side = row_codes[amplitude], sides[amplitude]
            score = kernel * values[amplitude] if multiply else values[amplitude]
            direct = (code >= 0 and row_starts[code] <= event < row_stops[code]
                and side == event_sides[event])
            if direct:
                direct_count += 1
                cell = row_offsets[code] + event_codes[event] - row_origins[code]
                row = slots[cell]
                if row >= 0 and score < scores[row]:
                    amplitude += 1
                    continue
                original = sources[amplitude]
                source = positions[original]
                if row >= 0 and score == scores[row] and (
                        action_ts[original], action_seq[original], old_id[source]) >= (
                        data[3, row], data[4, row], data[5, row]):
                    amplitude += 1
                    continue
                if row < 0:
                    row = count
                    count += 1
                    slots[cell] = row
                    data[0, row], data[1, row], data[2, row] = event, side, new_id[source]
                scores[row] = score
                data[3, row], data[4, row], data[5, row] = action_ts[original], action_seq[original], old_id[source]
                data[6, row], data[7, row] = new_ts[original], new_seq[original]
                data[8, row] = ordinal_offset + amplitude
            else:
                if code < 0:
                    outside_directory += 1
                elif event < row_starts[code]:
                    before_interval += 1
                elif event >= row_stops[code]:
                    after_interval += 1
                else:
                    wrong_side += 1
                original = sources[amplitude]
                source = positions[original]
                fallback_count = _put_edge(fallback_slots, fallback_data, fallback_scores,
                    fallback_count, event, side, new_id[source], score,
                    action_ts[original], action_seq[original], old_id[source],
                    new_ts[original], new_seq[original], ordinal_offset + amplitude)
            amplitude += 1
    return (count, fallback_count, candidate, amplitude, consumed, direct_count,
        outside_directory, before_interval, after_interval, wrong_side, 0, 0)


_accumulate_intervals = njit(cache=True, nogil=True)(_accumulate_intervals) if njit else _accumulate_intervals


class _DirectEdgeStorage(BboEdgeAccumulator):
    def _reserve(self, incoming):
        needed = self.count + incoming
        if needed > len(self.scores):
            capacity = max(16, len(self.scores) * 2, needed)
            data = np.empty((9, capacity), dtype=np.int64)
            scores = np.empty(capacity, dtype=np.float64)
            data[:, :self.count], scores[:self.count] = self.data[:, :self.count], self.scores[:self.count]
            self.data, self.scores = data, scores


def side_interval_geometry(starts, stops, event_sides, order_sides):
    buy_prefix = np.r_[0, np.cumsum(event_sides == 0, dtype=np.int64)]
    sell_prefix = np.arange(len(buy_prefix), dtype=np.int64) - buy_prefix
    origins = np.where(order_sides == 0, buy_prefix[starts], sell_prefix[starts])
    ends = np.where(order_sides == 0, buy_prefix[stops], sell_prefix[stops])
    event_codes = np.where(event_sides == 0, buy_prefix[:-1], sell_prefix[:-1])
    return origins, np.where(order_sides >= 0, ends - origins, 0), event_codes


class BboIntervalAccumulator:
    supports_range_index = True
    prefer_direct_ranges = True
    indexed_candidates_evaluated = 0
    indexed_nodes_visited = 0
    sparse_solver = None
    single_side_node_codes = None
    component_finder = None
    positive_axes = None
    linear_windows = None
    unique_csr_builder = None
    graph_execution = staticmethod(nullcontext)

    def __init__(self, order_ids, starts, stops, event_sides, *, order_sides=None, geometry=None,
                 prune_incumbents=False, striped=False):
        self.order_axis = pd.Index(order_ids)
        self.starts, self.stops = starts, stops
        self.order_sides = order_sides
        if geometry is None:
            geometry = (starts, stops - starts, np.arange(len(event_sides), dtype=np.int64))
        self.origins, lengths, self.event_codes = geometry
        self.offsets = np.r_[0, np.cumsum(lengths)].astype(np.int64)
        if self.offsets[-1] > np.iinfo(np.int32).max:
            raise ValueError("BBO interval grid exceeds its row index width")
        self.slots = np.full(int(self.offsets[-1]), -1, dtype=np.int32)
        self.event_sides = event_sides
        self.tiles = None
        self.striped = striped
        self.pruned_products = self.grouped_tile_windows = 0
        self.striped_products = self.striped_windows = 0
        if striped and (prune_incumbents or order_sides is None):
            raise ValueError('BBO 连续区间需要按方向压缩的独立区间图')
        if prune_incumbents:
            if order_sides is None:
                raise ValueError('BBO incumbent pruning requires the side-specific event grid')
            width = 16
            tile_counts = np.where(lengths > 0,
                (self.origins + lengths + width - 1) // width - self.origins // width, 0)
            tile_offsets = np.r_[0, np.cumsum(tile_counts, dtype=np.int64)]
            tile_count = int(tile_offsets[-1])
            self.tiles = (tile_offsets, np.zeros(tile_count), np.zeros(tile_count, dtype=np.uint8))
        self.direct, self.fallback = _DirectEdgeStorage(), BboEdgeAccumulator()
        self.source_count = self.direct_candidates = self.fallback_candidates = 0
        self.fallback_reasons = dict(outside_directory=0, before_interval=0, after_interval=0, wrong_side=0)
        self._indexed = False
        self.clear_batch()

    @property
    def count(self):
        if self._indexed and self.direct.count and self.fallback.count:
            return self._complete_graph().count
        return self.direct.count + self.fallback.count

    def clear_batch(self):
        self._merged_graph = None
        self._prepared = None
        self._encodings = {}
        self._order_codes = None

    def _encoding(self, prepared, sources):
        if prepared is not self._prepared:
            self.clear_batch()
            self._prepared = prepared
            self._order_codes = self.order_axis.get_indexer(prepared["new_id"])
        key = id(sources)
        if key not in self._encodings:
            codes = self._order_codes[prepared["positions"][sources]]
            sides = (~prepared["buy"][sources]).astype(np.int8)
            if self.order_sides is not None and len(self.order_sides):
                mismatched = (codes >= 0) & (self.order_sides[codes] != sides)
                codes[mismatched] = -1
            self._encodings[key] = sources, codes, sides
        _, codes, sides = self._encodings[key]
        return codes, sides

    def append_ranges(self, starts, stops, events, kernels, values, sources, prepared, *, block_size=250000, _multiply=True):
        if block_size <= 0 or np.any(stops < starts):
            raise ValueError("invalid BBO candidate ranges or block size")
        remaining = int(np.sum(stops - starts, dtype=np.int64))
        if not remaining:
            return
        self._merged_graph = None
        codes, sides = self._encoding(prepared, sources)
        arrays = tuple(prepared[name] for name in (
            "positions", "new_id", "action_ts", "action_seq", "old_id", "new_ts", "new_seq"))
        candidate, amplitude = 0, int(starts[0])
        with self.graph_execution():
            accumulate = _graph_function('accumulate_intervals', _accumulate_intervals)
            if self.striped and accumulate is _accumulate_intervals:
                raise ValueError('BBO 连续区间需要已绑定的原生构图实现')
            options = {'striped': True} if self.striped else {}
            while remaining:
                limit = min(block_size, remaining)
                self.direct._reserve(limit)
                self.fallback._reserve(limit)
                (self.direct.count, self.fallback.count, candidate, amplitude, consumed,
                    direct_count, *fallback_reasons, measured_products, grouped) = accumulate(self.slots, self.starts, self.stops,
                        self.offsets, self.origins, self.event_codes, self.event_sides,
                        self.direct.data, self.direct.scores, self.direct.count,
                        self.fallback.slots, self.fallback.data, self.fallback.scores, self.fallback.count,
                        starts, stops, events, kernels, values, sources, codes, sides, *arrays,
                        candidate, amplitude, limit, self.source_count, _multiply, self.tiles, **options)
                if consumed != limit:
                    raise RuntimeError("BBO interval traversal did not cover its declared candidates")
                self.source_count += consumed
                self.direct_candidates += direct_count
                self.fallback_candidates += consumed - direct_count
                if self.striped:
                    self.striped_products += measured_products
                    self.striped_windows += grouped
                else:
                    self.pruned_products += measured_products
                    self.grouped_tile_windows += grouped
                for reason, count in zip(self.fallback_reasons, fallback_reasons, strict=True):
                    self.fallback_reasons[reason] += count
                remaining -= consumed

    def append_event_ranges(self, starts, stops, events, kernels, values, sources, prepared, **kwargs):
        self.append_ranges(starts, stops, events, kernels, values, sources, prepared,
            block_size=kwargs.get("block_size", 250000))

    def append_indexed_event_ranges(self, starts, stops, events, kernels, groups, index, prepared, penalty):
        self._merged_graph = None
        self._indexed = True
        initial = self.source_count
        self.fallback.source_count = initial
        with self.graph_execution():
            self.fallback.append_indexed_event_ranges(starts, stops, events, kernels, groups, index, prepared, penalty)
        self.source_count = self.fallback.source_count
        self.fallback_candidates += self.source_count - initial
        self.indexed_candidates_evaluated = self.fallback.indexed_candidates_evaluated
        self.indexed_nodes_visited = self.fallback.indexed_nodes_visited

    def append(self, event, side, replacement, score, action_ts, action_seq, cancel, new_ts, new_seq):
        index = np.arange(len(event), dtype=np.int64)
        prepared = dict(positions=index, new_id=replacement, old_id=cancel,
            buy=np.asarray(side) == 0, action_ts=action_ts, action_seq=action_seq,
            new_ts=new_ts, new_seq=new_seq)
        self.append_ranges(index, index + 1, event, np.ones(len(event)), score, index, prepared, _multiply=False)

    def _complete_graph(self):
        if not self.fallback.count:
            return self.direct
        if not self.direct.count:
            return self.fallback
        if self._indexed:
            if self._merged_graph is None:
                # 索引与区间批次可以共享图键；按原来源顺序复用同一精确哈希归并。
                data = np.concatenate([source.data[:, :source.count]
                    for source in (self.direct, self.fallback)], axis=1)
                scores = np.concatenate([source.scores[:source.count]
                    for source in (self.direct, self.fallback)])
                order = np.argsort(data[8], kind="stable")
                data, scores = data[:, order], scores[order]
                merged = BboEdgeAccumulator()
                merged.append(data[0], data[1], data[2], scores, data[3], data[4], data[5], data[6], data[7])
                self._merged_graph = merged
            return self._merged_graph
        # 区间、订单 ID 和方向决定分区，同一图键始终进入同一个存储。
        result = _DirectEdgeStorage()
        result._reserve(self.count)
        for source in (self.direct, self.fallback):
            stop = result.count + source.count
            result.data[:, result.count:stop] = source.data[:, :source.count]
            result.scores[result.count:stop] = source.scores[:source.count]
            result.count = stop
        return result

    def frame(self, ts, seq):
        return self._complete_graph().frame(ts, seq)

    def match(self, ts, seq, penalty):
        graph = self._complete_graph()
        graph.sparse_solver = self.sparse_solver
        graph.single_side_node_codes = self.single_side_node_codes
        graph.component_finder = self.component_finder
        graph.positive_axes = self.positive_axes
        graph.unique_csr_builder = self.unique_csr_builder
        return graph.match(ts, seq, penalty)

    def retained_bytes(self):
        return (self.direct.retained_bytes() + self.fallback.retained_bytes() + self.slots.nbytes
            + self.starts.nbytes + self.stops.nbytes + self.offsets.nbytes + self.event_sides.nbytes
            + self.event_codes.nbytes + (0 if self.origins is self.starts else self.origins.nbytes)
            + (0 if self.order_sides is None else self.order_sides.nbytes)
            + sum(array.nbytes for array in self.tiles or ())
            + (0 if self._order_codes is None else self._order_codes.nbytes)
            + (0 if self._merged_graph is None else self._merged_graph.retained_bytes())
            + sum(codes.nbytes + sides.nbytes for _, codes, sides in self._encodings.values()))

    def telemetry(self):
        evidence = dict(mode="bounded_event_intervals", potential_cells=len(self.slots),
            direct_candidates=self.direct_candidates, fallback_candidates=self.fallback_candidates,
            direct_edges=self.direct.count, fallback_edges=self.fallback.count)
        if self.order_sides is not None:
            evidence['fallback_reasons'] = dict(self.fallback_reasons)
        if self.tiles is not None:
            evidence.update(pruned_products=self.pruned_products, grouped_tile_windows=self.grouped_tile_windows,
                tile_cache_bytes=sum(array.nbytes for array in self.tiles))
        if self.striped:
            evidence.update(striped_products=self.striped_products, striped_windows=self.striped_windows)
        return evidence


def interval_order_bounds(orders, event_ts, *, side=None):
    if njit is None or not len(event_ts) or np.any(event_ts[1:] < event_ts[:-1]):
        return None
    submitted = pd.to_datetime(orders["submit_ts"], errors="coerce").to_numpy(dtype="datetime64[ns]").astype(np.int64)
    valid = submitted != np.iinfo(np.int64).min
    if side is not None:
        valid &= orders['side'].eq(side).fillna(False).to_numpy(dtype=bool)
    starts, stops = np.zeros(len(orders), dtype=np.int64), np.zeros(len(orders), dtype=np.int64)
    # 6.22 秒仅决定直接寻址区间；任何区间外候选仍完整进入哈希分区。
    lower = np.maximum(submitted[valid], np.iinfo(np.int64).min + 6220000000) - 6220000000
    starts[valid] = np.searchsorted(event_ts, lower, side="left")
    stops[valid] = np.searchsorted(event_ts, submitted[valid], side="right")
    return starts, stops


def build_interval_accumulator(orders, event_ts, bid_changed, *, own, max_cells=128000000):
    bounds = interval_order_bounds(orders, event_ts)
    if bounds is None:
        return None
    starts, stops = bounds
    cells = int((stops - starts).sum())
    if not cells or cells > max_cells:
        return None
    return BboIntervalAccumulator(orders.index.to_numpy(dtype=np.int64), starts, stops,
        (~(bid_changed if own else ~bid_changed)).astype(np.int8))
