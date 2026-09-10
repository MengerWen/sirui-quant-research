"""只使用合成数组检查计算结构；不连接数据源、不运行单日或历史任务。"""
from pathlib import Path
import cProfile
import hashlib
import json
import os
import platform
import pstats
import sys
import time

for name in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[name] = '1'
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / '因子/algobench/src')]
import numpy as np
import pandas as pd
import scipy
import pyarrow as pa
from algobench.cancel_phase_prescreen import Orders, measure_orders, descriptor_names, anchor_counts, draw_weights
from evaluate_cancel_phase_prescreen import summarize_uncertainty


def timed(function, repeats=3):
    durations = []
    result = None
    for _ in range(repeats):
        started = time.perf_counter()
        result = function()
        durations.append(time.perf_counter() - started)
    return result, {'samples_seconds': durations, 'median_seconds': float(np.median(durations))}


def profile(function):
    profiler = cProfile.Profile()
    result = profiler.runcall(function)
    rows = []
    for (path, line, name), (primitive, total, own, cumulative, _) in pstats.Stats(profiler).stats.items():
        rows.append(dict(file=path, line=line, function=name, calls=total, primitive_calls=primitive,
                         own_seconds=own, cumulative_seconds=cumulative))
    return result, sorted(rows, key=lambda row: row['cumulative_seconds'], reverse=True)[:35]


rng = np.random.default_rng(20260910)
submit = rng.integers(0, 290000, size=10000, dtype=np.int64)
side = rng.integers(0, 2, size=10000, dtype=np.int64)
event_order = rng.integers(0, 10000, size=3000, dtype=np.int64)
lag = rng.integers(100, 1000, size=3000, dtype=np.int64) * 10
orders = Orders(submit, side, lag, event_order)
measurement, measure_times = timed(lambda: measure_orders(orders, code='synthetic'))
_, measure_profile = profile(lambda: [measure_orders(orders, code='synthetic') for _ in range(10)])

draws = np.round(rng.normal(size=(16, 2894, 128)), 2)
draws[:, ::23, :] = np.nan
draws[:, ::31, 0] = np.nan
point = rng.normal(size=(2894, 16))
estimable = np.arange(2894) % 29 != 0
input_view = draws.transpose(1, 2, 0)
table, uncertainty_times = timed(lambda: summarize_uncertainty(
    point, input_view, estimable=estimable, names=descriptor_names()[:16], as_arrow=True))
_, uncertainty_profile = profile(lambda: summarize_uncertainty(
    point, input_view, estimable=estimable, names=descriptor_names()[:16], as_arrow=True))

# 合成日期仅模拟分组规模，不代表交易日历或真实模型输入。
unique_dates = pd.date_range('2020-01-01', periods=601).strftime('%Y-%m-%d').to_numpy()
dates = np.repeat(unique_dates, 250)
test_dates = dates >= unique_dates[-243]
common = rng.random(len(dates)) > .2
selected = test_dates & common
td = dates[selected]
prediction = rng.normal(size=len(td))
evaluation_dates = np.unique(dates[test_dates])


def date_masks():
    rows = []
    for date in evaluation_dates:
        mask = td == date
        rows.append((int(mask.sum()), int(np.count_nonzero((dates == date) & test_dates)),
                     float(prediction[mask].sum())))
    return rows


def date_slices():
    # 每个共同样本一次建立边界；各模型复用这些边界。
    starts = np.searchsorted(td, evaluation_dates, side='left')
    ends = np.searchsorted(td, evaluation_dates, side='right')
    available = np.searchsorted(dates, evaluation_dates, side='right') - np.searchsorted(dates, evaluation_dates, side='left')
    return [(int(hi - lo), int(n), float(prediction[lo:hi].sum()))
            for lo, hi, n in zip(starts, ends, available)]


mask_values, mask_times = timed(date_masks)
slice_values, slice_times = timed(date_slices)
assert mask_values == slice_values

block_hist = measurement['blocks'][5]['hist'].sum(axis=0)
weights = draw_weights('synthetic', 5)[0].astype(float)
bootstrap_hist = weights @ block_hist.astype(float)
block_centers, block_backgrounds = anchor_counts(block_hist)
histogram_counts, histogram_times = timed(lambda: [anchor_counts(bootstrap_hist) for _ in range(100)])
weighted_counts, weighted_times = timed(lambda: [(weights @ block_centers, weights @ block_backgrounds) for _ in range(100)])
for current, projected in zip(histogram_counts[0], weighted_counts[0]):
    np.testing.assert_array_equal(current, projected)

files = ['scripts/run_cancel_phase_prescreen.py', 'scripts/evaluate_cancel_phase_prescreen.py',
         'scripts/cancel_phase_prescreen_history.py',
         '因子/algobench/src/algobench/cancel_phase_prescreen.py',
         '因子/algobench/src/algobench/cancel_phase_prescreen_market.py',
         '因子/algobench/src/algobench/cancel_phase_prescreen_output.py']
report = dict(
    scope='local synthetic structural probes; excludes source queries, real day runs and history execution',
    environment=dict(python=sys.version, platform=platform.platform(), numpy=np.__version__,
                     pandas=pd.__version__, scipy=scipy.__version__, pyarrow=pa.__version__),
    source_sha256={name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files},
    measurement=dict(orders=10000, cancellations=3000, repeats=128, timing=measure_times,
                     profile_ten_calls=measure_profile,
                     reference_array_bytes=sum(getattr(orders, field).nbytes for field in ('submit_ms', 'side', 'lag_ms', 'event_order')),
                     sample_bytes=sum(value.nbytes for value in measurement['samples'].values())),
    uncertainty=dict(stocks=2894, features=16, repeats=128, timing=uncertainty_times,
                     profile_one_call=uncertainty_profile, arrow_rows=table.num_rows, arrow_bytes=table.nbytes,
                     current_feature_layout_shares_memory=bool(np.shares_memory(draws, np.ascontiguousarray(input_view.transpose(2, 0, 1))))),
    history_date_grouping=dict(synthetic_dates=601, stocks_per_date=250, evaluation_dates=243,
                              mask_timing=mask_times, slice_timing=slice_times, rows_exactly_equal=True,
                              note='compares grouping and sums only, not model fitting or end-to-end history performance'),
    anchor_count_projection=dict(block_seconds=5, repeats=128, calls_per_sample=100,
                                 histogram_prefix_timing=histogram_times, block_projection_timing=weighted_times,
                                 counts_exactly_equal=True,
                                 note='block anchor counts are already needed by current time_descriptors; this comparison excludes their shared preparation'),
)
path = Path(__file__).with_name('probe_results.json')
path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps({key: value for key, value in report.items() if key not in ('source_sha256', 'measurement', 'uncertainty')}, ensure_ascii=False))
print('measurement', measure_times)
print('uncertainty', uncertainty_times)
print('saved', path)
