import json
from pathlib import Path
import os

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_eval_fixture.inputs import (
    daily_bytes, minute_arrays, membership, group_day, bars_for, universe, verify,
)
from research.t0_eval_fixture.terrain import (
    validate_bars, surface, spread, labels, decode_l2, intraday, survival, pairs, Summary,
    CLOCK, CHANNELS, CUTOFF,
)
from research.t0_eval_fixture.native import load_kernel

D = "2024-06-03"


def matrices(n):
    rng = np.random.default_rng(66)
    close = rng.uniform(10, 12, (n, 240))
    low = close-.1
    high = close+.1
    vol = np.ones_like(close)*100
    amount = close*vol
    amount[:, 3] = high[:, 3]*vol[:, 3]+.01
    return close, low, high, vol, amount


def test_filter_before_read():
    called = []
    with pytest.raises(ValueError):
        daily_bytes("2025-10-01", {"path": "2025-10-01.parquet"}, read=called.append)
    with pytest.raises(ValueError):
        daily_bytes(D, {"path": "2025-10-01.parquet"}, read=called.append)
    assert not called
    with pytest.raises(ValueError):
        verify(b"bad", "0"*64)
    with pytest.raises(ValueError, match="成分"):
        membership([], {"500": [], "1000": []})
    pools = {
        "300": [f"{i:06d}" for i in range(300)],
        "500": [f"{i:06d}" for i in range(300, 800)],
        "1000": [f"{i:06d}" for i in range(800, 1800)],
        "2000": [f"{i:06d}" for i in range(1800, 3779)],
    }
    assert list(membership(["000001", "001800", "999999"], pools)) == ["300", "2000", "other"]
    with pytest.raises(ValueError, match="数量"):
        membership([], {**pools, "2000": pools["2000"][:1949]})


def test_time_pairs():
    assert len(CLOCK) == 240 and len(CUTOFF) == 88
    assert CLOCK[pairs(1)[1][119]] == 781
    assert len(pairs("11:30")[0]) == 119 and len(pairs("14:57")[0]) == 236
    assert CLOCK[pairs("14:57")[1][0]] == 897


def as_bytes(frame):
    sink = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pandas(frame), sink)
    return sink.getvalue().to_pybytes()


def test_minute_join():
    class Source:
        def __init__(self, name):
            self.root = Path(name)
        def record(self, path):
            return {"path":(self.root/path).as_posix()}

    ids = ["a", "b", "c"]
    cov = pd.DataFrame(dict(date=[D]*3, rq_code=ids, path=[f"stocks/{D}.parquet"]*2+[None],
                            run_id=["full", "prior", "full"], rows=[240, None, 0],
                            status=["returned", "prior", "missing"]))
    data = {"full/coverage/"+D+".parquet": as_bytes(cov)}
    for k, code in enumerate(("full", "prior")):
        bars = matrices(1)
        x = pd.DataFrame(dict(rq_code=[ids[k]]*240, timestamp=pd.Timestamp(D)+pd.to_timedelta(CLOCK, unit="m"),
                              close=bars[0][0], low=bars[1][0], high=bars[2][0], volume=bars[3][0],
                              total_turnover=bars[4][0]))
        data[code+"/stocks/"+D+".parquet"] = as_bytes(x)
    actual = bars_for(D, ids, {name:Source(name) for name in ("full","prior")},
                      read=lambda rec:data[rec["path"]])
    assert np.isfinite(actual[0][:2]).all() and np.isnan(actual[0][2]).all()
    x.loc[0, "timestamp"] += pd.Timedelta(days=1)
    with pytest.raises(ValueError):
        minute_arrays(D, pa.Table.from_pandas(x))


def test_spread():
    x = np.array([[0, 1, 2, 3, 4, np.nan], [np.nan]*6])
    n, values = spread(x)
    assert list(n) == [5, 0]
    np.testing.assert_allclose(values[0], [2, 4, 4, np.sqrt(2)])
    assert np.isnan(values[1]).all()


def test_coverage_and_surface():
    bars = matrices(24)
    valid, diag = validate_bars(D, *bars)
    assert diag["outside"] == 24 and valid.all() and diag["valid_days"] == 24
    df = pd.DataFrame(dict(date=D, code=[f"00{i:04d}" for i in range(12)]+[f"60{i:04d}" for i in range(12)],
                           market=["szse"]*12+["sse"]*12, volume=1., is_st=[1, 0]*12,
                           limit_down=9., limit_up=13.))
    x = universe(df)
    groups, stats = group_day(D, x, bars, ["500"]*24)
    assert len(groups) == 2 and stats["szse"]["st"] == 6
    summary = Summary()
    curves = {"500/1":(12, np.ones((88,4), dtype=int))}
    summary.add(D, groups, curves, stats)
    result = summary.result()
    json.dumps(result, allow_nan=False)
    assert result["coverage"] == 1
    assert len(result["groups"]["sse/main/500"]["values"][0]) == 240
    stats["szse"]["valid_days"] = 11
    bad = Summary()
    bad.add(D, groups, curves, stats)
    with pytest.raises(ValueError):
        bad.result()


def test_counts():
    header = dict(cutoffs=labels(CUTOFF), metrics=CHANNELS)
    stocks = [dict(code="a", status="observed", counts=np.arange(352).reshape(88,4).tolist()),
              dict(code="b", status="missing_all_tables")]
    def raw():
        return (json.dumps(header)+"\n"+json.dumps(dict(date=D, stocks=stocks))).encode()
    ids, delta, missing = decode_l2(raw(), D)
    assert len(ids) == missing == 1
    assert (delta[0, 1:] == 4).all()
    groups = intraday(delta, np.array(["500"]), np.array([1.]))
    n, counts = next(iter(groups.values()))
    curve = survival(counts, n)
    assert curve["per_minute"][0][0] is None and curve["remaining_share"][-1] == [0.]*4
    assert curve["per_minute"][31][0] == .8
    stocks[0]["counts"][4][0] = 0
    with pytest.raises(ValueError):
        decode_l2(raw(), D)


@pytest.mark.skipif(not os.getenv("T0_KERNEL"), reason="仅在已编译 Linux 原生库上运行")
@pytest.mark.parametrize("n", [1, 17, 120])
def test_native_against_numpy(n):
    kernel = load_kernel(os.environ["T0_KERNEL"])
    close, low, high, volume, amount = matrices(n)
    volume[:, 6] = 0
    volume[0, 13] = 0
    close[0, 5] = low[0, 5] = high[0, 5] = 9
    close[0, 7] = low[0, 7] = high[0, 7] = 13
    valid, _ = validate_bars(D, close, low, high, volume, amount)
    args = (close, low, high, amount, valid, np.full(n, 9.), np.full(n, 13.))
    a, b = surface(*args), surface(*args, kernel=kernel)
    np.testing.assert_allclose(a, b, rtol=2e-12, atol=1e-10, equal_nan=True)
    assert b[0,4,5] == 1/n and b[0,5,0] == 0
