"""C2 的点过程合成检查；不使用市场数据，不评价收益。"""

import json
from pathlib import Path

import numpy as np


SEED = 20260908
REPEATS = 200
DURATION = 300.0
GRID = 0.01
rng = np.random.default_rng(SEED)


def renewal(shape, rate):
    # 先运行一段时间，减少观察窗起点的初始化效应。
    warmup = 300.0
    horizon = warmup + DURATION
    intervals = rng.gamma(shape, 1 / (rate * shape), int(horizon * rate * 2 + 2000))
    times = intervals.cumsum()
    assert times[-1] > horizon
    return times[(times >= warmup) & (times < horizon)] - warmup


def metrics(times):
    times = np.sort(np.floor(times / GRID) * GRID)
    gaps = np.diff(times)
    result = {"count": len(times), "gap_cv2": float(gaps.var(ddof=1) / gaps.mean() ** 2)}
    for delta in (0.05, 0.5, 2.0, 10.0):
        counts = np.histogram(times, bins=np.linspace(0, DURATION, round(DURATION / delta) + 1))[0]
        result[f"fano_{delta}s"] = float(counts.var(ddof=1) / counts.mean())
    return result


def generate(kind):
    if kind == "poisson_rate2":
        return rng.uniform(0, DURATION, rng.poisson(2 * DURATION))
    if kind == "gamma_shape4_rate2":
        return renewal(4, 2)
    if kind == "twenty_independent_gamma_streams":
        return np.concatenate([renewal(4, 2) for _ in range(20)])
    if kind == "gamma_thinned_p01":
        times = renewal(4, 2)
        return times[rng.random(len(times)) < 0.1]
    if kind == "periodic_batches_of5_every1s":
        return np.repeat(np.arange(0, DURATION, 1.0) + rng.uniform(0, 1), 5)
    raise ValueError(kind)


scenarios = {}
for kind in (
    "poisson_rate2",
    "gamma_shape4_rate2",
    "twenty_independent_gamma_streams",
    "gamma_thinned_p01",
    "periodic_batches_of5_every1s",
):
    values = [metrics(generate(kind)) for _ in range(REPEATS)]
    scenarios[kind] = {key: float(np.mean([x[key] for x in values])) for key in values[0]}

regular_sparse = np.arange(5, DURATION, 10.0)
sparse_metrics = metrics(regular_sparse)
null_sparse = [metrics(rng.uniform(0, DURATION, 30)) for _ in range(1999)]
sparse_check = {}
for delta in (0.05, 0.5, 2.0, 10.0):
    key = f"fano_{delta}s"
    observed = sparse_metrics[key]
    values = np.array([x[key] for x in null_sparse])
    sparse_check[key] = {
        "observed": observed,
        "null_mean": float(values.mean()),
        "lower_tail_p_including_ties": float((1 + (values <= observed + 1e-12).sum()) / 2000),
    }

result = {
    "description": "合成点过程；数值均非 L2 实测或收益回测。",
    "seed": SEED,
    "repeats": REPEATS,
    "duration_seconds": DURATION,
    "timestamp_grid_seconds": GRID,
    "numpy_version": np.__version__,
    "scenario_metric_means": scenarios,
    "thirty_regular_orders_conditional_uniform_null": sparse_check,
}
destination = Path(__file__).with_name("synthetic_results.json")
destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(result, ensure_ascii=False, indent=2))
