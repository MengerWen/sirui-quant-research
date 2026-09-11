"""完整 BBO 候选资格和线性响应准备的对照诊断。"""
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
from algobench.formal_bbo_matching import _eligible_response_pairs
from algobench.formal_bbo_response_features import _linear_features, prepare_bbo_response_kernel


def inputs(count=2000000, n=20000):
    rng = np.random.default_rng(271)
    edge = np.repeat(np.arange(n, dtype=np.int64), count // n)
    event = rng.integers(0, n, count, dtype=np.int64)
    boolean = rng.choice([True, False], n)
    ts = np.arange(n, dtype=np.int64) * 10000 + 1770000000000000000
    seq = np.arange(n, dtype=np.int64) + 100
    return (edge, event, boolean, np.full(n, 99.), np.full(n, 101.), ts, seq, True,
        boolean.copy(), np.full(n, 100.), np.zeros(n), ts - 1000000000, ts + 1000000000,
        np.full(n, np.nan), seq + n, ts + 1000000000, rng.choice([-1., 1.], n), .071, 731.5)


def reference(*args):
    edge, event, _, _, _, ts, seq, _, buy, _, _, _, _, _, action_seq, action_ts, delta, theta_wall, theta_events = args
    mask = _eligible_response_pairs(*args[:15])
    edge, event = edge[mask], event[mask]
    chase = np.where(buy[edge], 1, -1) * delta[event] > 0
    wall = (action_ts[edge] - ts[event]) / 1e9
    gap = np.maximum(action_seq[edge] - seq[event] - 1, 0)
    return edge, event, chase, np.exp(-.5 * (wall / theta_wall) ** 1. - .5 * (gap / theta_events) ** 1.)


def native(*args):
    edge, event, chase, exponent = _linear_features(*args)
    return edge, event, chase, np.exp(exponent)


if __name__ == "__main__":
    args = inputs()
    prepare_bbo_response_kernel()
    result = dict(scope="complete synthetic BBO response preparation", candidates=len(args[0]))
    for name, fn in (("reference", reference), ("native", native)):
        samples = []
        for i in range(5):
            started = time.perf_counter()
            values = fn(*args)
            if i:
                samples.append(time.perf_counter() - started)
        result[name] = dict(median_seconds=statistics.median(samples), seconds=samples,
            eligible=len(values[0]), identities=[hashlib.sha256(v.tobytes()).hexdigest() for v in values])
    assert result["reference"]["identities"] == result["native"]["identities"]
    Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
