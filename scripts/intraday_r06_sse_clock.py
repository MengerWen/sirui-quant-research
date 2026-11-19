"""Build R06 Shanghai E channel clocks from a single bounded scan per date."""
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from functools import partial
from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.formal_model328_manifest import content_hash
from algobench.formal_sse_clock_stream import StreamingEquityClock, clock_columns, clock_source_identity, stock_clock_part
from algobench.formal_sse_inputs import TABLES, context_plan
from algobench.sse_channel_sequence import EQUITY_CLOCK, ChannelSequenceIndex, build_channel_index
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code


AXES = ("observed", "births", "residuals")


def raw_at(item, cutoff):
    return replace(item, **{
        name: frame.loc[pd.to_datetime(frame.data_time).lt(cutoff)]
        for name in TABLES if (frame := getattr(item, name)) is not None
    })


def stock_projection(item, *, cutoffs, expected_channels):
    opening_item = raw_at(item, cutoffs[0])
    opening = stock_clock_part(opening_item)
    channels = {int(v) for name in TABLES for v in getattr(item, name).channel_no.unique()}
    if not channels or not channels <= expected_channels:
        if not channels:
            return opening, None
        raise ValueError(f"{item.date}/{item.code}: unexpected channels {channels}")
    channel, = channels
    if len(cutoffs) == 1:
        return opening, None
    source = clock_source_identity(item)

    def exact(cutoff):
        return build_channel_index(item.trade, item.order, item.cancel, day=item.date,
            channel_no=channel, cutoff=str(cutoff.time()), clock=EQUITY_CLOCK, input_sha256=source)

    maximum = exact(cutoffs[-1])
    axis = pd.concat([getattr(item, name)[["seq", "data_time"]] for name in TABLES],
                     ignore_index=True).drop_duplicates().sort_values("seq", kind="stable")
    np.testing.assert_array_equal(axis.seq.to_numpy(dtype=np.int64), maximum.observed)
    times = pd.to_datetime(axis.data_time).to_numpy(dtype="datetime64[ns]")
    bounds = np.asarray(cutoffs, dtype="datetime64[ns]")
    arrivals = np.searchsorted(bounds, times, side="right").astype(np.uint8)
    if np.any(arrivals == len(bounds)):
        raise ValueError(f"{item.date}/{item.code}: rows outside requested clock prefix")
    # Birth and residual use the first active trade and the add, ordered by seq within
    # each stock. Truncating a native sequence prefix preserves both classifications.
    start = np.datetime64(f"{item.date}T09:30:00", "ns")
    buckets = {}
    for name in AXES:
        values = getattr(maximum, name)
        offsets = np.searchsorted(maximum.observed, values) if name != "observed" else slice(None)
        buckets[name] = (values, arrivals[offsets], times[offsets] >= start)

    overrides = defaultdict(dict)
    for point in range(1, len(bounds) - 1):
        size = int(np.count_nonzero(arrivals <= point))
        if size == 0 or not np.any(arrivals[:size] > point):
            continue
        reference = exact(cutoffs[point])
        for name, (values, when, _) in buckets.items():
            if name == "observed":
                continue
            guessed = values[when <= point]
            exact_values = getattr(reference, name)
            removed = np.setdiff1d(guessed, exact_values, assume_unique=True)
            added = np.setdiff1d(exact_values, guessed, assume_unique=True)
            overrides[point][name] = (removed, added, times[np.searchsorted(maximum.observed, added)] >= start)

    return opening, (channel, source, buckets, dict(overrides))


def _anchor(opening, expected):
    clocks, proof = opening.finish()
    if (proof["content_sha256"] != expected["content_sha256"] or
            set(map(str, clocks)) != set(expected["indices"])):
        first = next((code for code in sorted(proof["stock_sources"].keys() | expected["stock_sources"].keys())
            if proof["stock_sources"].get(code) != expected["stock_sources"].get(code)), None)
        raise ValueError(f"{proof['date']}: opening stock identity differs; first code={first}")
    for channel, clock in clocks.items():
        signed = expected["indices"][str(channel)]["identity"]
        for field in ("arrays", "completeness", "input_sha256"):
            if clock.identity[field] != signed[field]:
                raise ValueError(f"{proof['date']}: opening clock differs: channel={channel}, field={field}")
    return clocks


class RollingClocks:
    def __init__(self, day, cutoffs, selected_channels, expected_opening, *, workers):
        self.day = day
        self.cutoffs = tuple(cutoffs)
        if (not self.cutoffs or str(self.cutoffs[0]) != day + " 09:35:00"
                or len(self.cutoffs) >= 256 or self.cutoffs != tuple(sorted(set(self.cutoffs)))
                or any(str(t.date()) != day for t in self.cutoffs)):
            raise ValueError("invalid Shanghai clock cutoff list")
        expected_channels = set(map(int, expected_opening["indices"]))
        if expected_channels != set(range(1, 7)) or not set(selected_channels) <= expected_channels:
            raise ValueError("fixed R06 dates require all six production equity channels")
        base = context_plan(day)
        plan = QueryPlan.for_research(day, base.codes, tables=TABLES, columns_by_table=clock_columns(),
                                     data_time_upper_bound=str(self.cutoffs[-1]))
        self.queries = []
        items = iter_raw_day_by_code(plan, arrow_threads=4,
            telemetry_sink=lambda row: self.queries.append(asdict(row)))
        opening = StreamingEquityClock(day)
        parts = defaultdict(list)
        sources = {}
        def consume(code, item, projection):
            opening.merge(item)
            if projection is not None:
                channel, source, buckets, overrides = projection
                sources[code] = source
                if channel in selected_channels:
                    parts[channel].append((buckets, overrides))
        project = partial(stock_projection, cutoffs=self.cutoffs, expected_channels=expected_channels)
        if workers == 1:
            for item in items:
                code = item.code
                consume(code, *project(item))
        else:
            from collections import deque
            with ProcessPoolExecutor(max_workers=workers) as pool:
                pending = deque()
                for item in items:
                    pending.append((item.code, pool.submit(project, item)))
                    if len(pending) >= workers * 2:
                        code, future = pending.popleft()
                        consume(code, *future.result())
                for code, future in pending:
                    consume(code, *future.result())
        self.opening = _anchor(opening, expected_opening)
        self.source_by_stock = sources
        self.source_sha256 = content_hash(dict(date=day, final_cutoff=str(cutoffs[-1]), stocks=sources,
                                               opening=expected_opening["content_sha256"]))
        self.parts = {}
        self.version = sha256(Path(__file__).read_bytes()).hexdigest()
        for channel, entries in parts.items():
            joined = {}
            for name in AXES:
                arrays = [np.concatenate(field) for field in zip(*(buckets[name] for buckets, _ in entries))]
                order = np.argsort(arrays[0], kind="stable")
                joined[name] = tuple(a[order] for a in arrays)
            if np.any(np.diff(joined["observed"][0]) <= 0):
                raise ValueError(f"duplicate native positions in {day}/{channel}")
            self.parts[channel] = (joined, entries)

    def verify_stock(self, item, expected_opening):
        opening = raw_at(item, self.cutoffs[0])
        if clock_source_identity(opening) != expected_opening["stock_sources"][item.code]:
            raise ValueError(f"{item.date}/{item.code}: target differs from signed opening clock")
        if len(self.cutoffs) > 1 and clock_source_identity(item) != self.source_by_stock[item.code]:
            raise ValueError(f"{item.date}/{item.code}: target differs from rolling background")

    def at(self, cutoff, channel):
        point = self.cutoffs.index(cutoff)
        if not point:
            return self.opening[channel]
        axes, parts = self.parts[channel]
        result, window = {}, {}
        for name, (positions, arrivals, continuous) in axes.items():
            visible = arrivals <= point
            result[name] = positions[visible]
            window[name] = np.count_nonzero(continuous[visible])
            if name == "observed":
                continue
            changed = [overrides[point][name] for _, overrides in parts if point in overrides]
            if changed:
                removed, added, added_window = (np.concatenate(arrays) for arrays in zip(*changed))
                removed_pos = np.searchsorted(positions, removed)
                result[name] = np.union1d(np.setdiff1d(result[name], removed, assume_unique=True), added)
                window[name] += np.count_nonzero(added_window) - np.count_nonzero(continuous[removed_pos])
        observed = result["observed"]
        span = int(observed[-1] - observed[0] + 1)
        counts = dict(cutoff_exclusive=str(cutoff), native_min=int(observed[0]), native_max=int(observed[-1]),
            native_span=span, missing_positions=span-len(observed), observed_messages=len(observed),
            stock_messages=len(observed), completeness_applicable=False, cancel_window_known=True,
            securities_basis="all observed equity prefixes", births=len(result["births"]),
            residuals=len(result["residuals"]), birth_ratio=len(result["births"])/len(observed),
            native_window_messages=int(window["observed"]), births_window=int(window["births"]),
            residuals_window=int(window["residuals"]),
            securities=sum(int(np.min(p["observed"][1])) <= point for p, _ in parts),
            reconstructed_window_messages=int(window["observed"]+window["births"]-window["residuals"]))
        return ChannelSequenceIndex(self.day, channel, **result, completeness=counts,
            input_sha256=content_hash([self.source_sha256, str(cutoff)]), code_version=self.version, clock=EQUITY_CLOCK)
