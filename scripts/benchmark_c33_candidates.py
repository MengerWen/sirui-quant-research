"""测量规模索引，并逐数组核对时间窗口全扫描的结果。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / '因子/algobench/src'))
import numpy as np
from algobench.c33_continuous_stream import continuous_scale_layout, continuous_stock_stream, continuous_totals


def benchmark(n=12000):
    rng = np.random.default_rng(20260909)
    times = np.sort(rng.integers(0, 301, n)).astype(np.int32)
    stocks = rng.integers(0, 8, n)
    qty = rng.choice([100, 137, 200], n)
    sides = rng.choice([-1, 1], n)
    x = 10. ** rng.uniform(-5, 5, n)
    bins, amounts = np.zeros((n, 1), dtype=np.int16), np.ones((n, 2))
    order = np.argsort(stocks, kind='stable')
    starts = np.searchsorted(stocks[order], np.arange(9))
    args = (times, stocks, qty, sides, x, bins, amounts, False, order, starts, 0, 1)
    started = time.perf_counter()
    values, ranks = continuous_scale_layout(x, order, starts)
    preparation = time.perf_counter() - started
    # 编译只用于本工程探针预热，不计作业务验收。
    empty_args = tuple(a[:0] if isinstance(a, np.ndarray) else a for a in args)
    list(continuous_stock_stream(*empty_args, continuous_totals(0, 1, 1), values[:0], ranks[:0], 10000000, True))
    results, observations = [], []
    for indexed in (False, True):
        totals = continuous_totals(n, 1, 1)
        started = time.perf_counter()
        blocks = list(continuous_stock_stream(*args, totals, values, ranks, 10000000, indexed))
        elapsed = time.perf_counter() - started
        results.append((totals, blocks))
        observations.append(dict(indexed=indexed, native_seconds=elapsed,
            including_index_seconds=elapsed + (preparation if indexed else 0)))
    for left, right in zip(results[0][0], results[1][0]):
        np.testing.assert_array_equal(left, right)
    assert len(results[0][1]) == len(results[1][1])
    for left, right in zip(results[0][1], results[1][1]):
        for a, b in zip(left, right):
            np.testing.assert_array_equal(a, b)
    return dict(orders=n, index_preparation_seconds=preparation, observations=observations,
        bitwise_equal=True, cumulative_pairs=int(results[0][0][0][:, :, :, 0].sum()),
        participant_bitmap_bytes=results[0][0][2].nbytes)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--orders', type=int, default=12000)
    parser.add_argument('--output-json', type=Path)
    args = parser.parse_args()
    payload = json.dumps(benchmark(args.orders), indent=2)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(payload + '\n', encoding='utf-8')
    print(payload)
