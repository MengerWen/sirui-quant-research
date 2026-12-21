"""单日原始 F54 及开盘窗口状态的可恢复性，只输出无证券维度的统计量。"""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"因子/algobench/native/d5_twoway_ledger/sz_native"))
from prepare_sz import doc, fetch, relative, require

DAY = "2024-12-30"
BASE = ("published/szse-model328-factor-bank/szse344-cpp-20261120-01a1f4b7/"
        "native-diagnostic-n02-extreme-a7-r01/")
PIN = "6d2102f74406de49b5697198d9279b7836c4954cc8157a1c1d6faf30fccf331b"
PANEL = "5ddeaa5bfa639929389f282e811f88bd9aa44999db6573f8308357ee17af06c3"
FACTORS = [54, *range(87, 97), 135]
SIDES = ("buy", "sell")


def columns():
    spec = ROOT/"因子/algobench/configs/open5m_corrected_344_scope_v3.json"
    data = spec.read_bytes()
    features = json.loads(data)["features"]
    names = [v["model_column"] for v in features]
    require(len(set(names)) == len(names) == 344, "scope")
    selected = []
    for number in FACTORS:
        for side in SIDES:
            col, = [c for c in names if c.startswith(f"old__f{number}_") and
                    c.endswith(f"__side_{side}__den_all_orders__win_0930_0935")]
            selected.append(col)
    return names, selected, sha256(data).hexdigest()


def read_day(raw, names, selected):
    pf = pq.ParquetFile(BytesIO(raw))
    require(pf.metadata.num_rows == 2848 and len(pf.schema.names) == 346 and
            set(pf.schema.names) == {"date", "code", *names}, "signed shape")
    idx = pf.schema.names.index("date")
    for i in range(pf.num_row_groups):
        s = pf.metadata.row_group(i).column(idx).statistics
        require(s and s.has_min_max and str(s.min) == str(s.max) == DAY, "physical day")
    panel = pf.read(columns=["date", "code", *selected], use_threads=False)
    require(all(str(d) == DAY for d in panel["date"].to_pylist()), "logical day")
    require(not panel["code"].null_count and len(set(panel["code"].to_pylist())) == 2848, "unique keys")
    return raw_array(panel, selected)


def raw_array(panel, selected):
    data = [panel[c].to_numpy() for c in selected]
    require(all(a.dtype in (np.float32, np.float64) for a in data), "raw float types")
    eps = max(float(np.finfo(a.dtype).eps) for a in data)
    tiny = max(float(np.finfo(a.dtype).tiny) for a in data)
    return np.column_stack(data).astype(float).reshape(len(panel), 12, 2), eps, tiny


def recover(values, eps, tiny):
    strength, projected = values[:, :1, :], values[:, 1:, :]
    require(not np.isinf(values).any(), "infinite input")
    require(not ((strength < 0) | (strength > 1+16*eps)).any(), "invalid F54")
    usable = (strength >= tiny) & np.isfinite(projected)
    ratio = np.full_like(projected, np.nan, dtype=float)
    with np.errstate(over="ignore", invalid="ignore"):
        np.divide(projected, strength, out=ratio, where=usable)
    usable &= np.isfinite(ratio)
    both = usable.all(axis=-1)
    residual = np.zeros_like(both, dtype=float)
    residual[both] = np.abs(ratio[:, :, 0][both]-ratio[:, :, 1][both])
    # 强度为零时投影只能为零或缺测。单侧缺测时仍可从另一侧复原。
    invalid = ((strength == 0) & np.isfinite(projected) & (projected != 0)).any(axis=-1)
    invalid |= ((strength >= tiny) & np.isfinite(projected) & ~np.isfinite(ratio)).any(axis=-1)
    tolerance = 16*eps*np.maximum(1., np.max(np.where(usable, np.abs(ratio), 0.), axis=-1))
    disagree = residual > tolerance
    side = np.argmax(np.where(usable, strength, -1.), axis=-1)
    recovered = np.take_along_axis(ratio, side[:, :, None], axis=-1)[:, :, 0]
    recovered[~usable.any(axis=-1) | disagree | invalid] = np.nan
    return recovered, usable, both, residual, disagree, invalid


def distribution(a):
    finite = a[np.isfinite(a)]
    q = [0, .01, .05, .10, .25, .5, .75, .9, .95, .99, 1]
    return dict(n=a.size, missing=int(a.size-finite.size), zero=int((finite == 0).sum()),
                positive=int((finite > 0).sum()), negative=int((finite < 0).sum()),
                quantile=dict(zip(map(str, q), np.quantile(finite, q).tolist())) if finite.size else {})


def describe(values, eps, tiny):
    state, use, both, error, conflict, invalid = recover(values, eps, tiny)
    strength = values[:, 0, :]
    maximum = np.fmax(strength[:, 0], strength[:, 1])
    positive = maximum > 0
    threshold = float(np.quantile(maximum[positive], .10)) if positive.any() else None
    low = positive & (maximum <= threshold) if threshold is not None else positive

    def group(mask):
        s = strength[mask]
        have = np.isfinite(state[mask])
        count = lambda x: int(np.count_nonzero(x))
        total = have.size
        known = count(have)
        cards = {}
        for j, num in enumerate(FACTORS[1:]):
            v = values[mask, j+1]
            ok = have[:, j]
            pair = both[mask, j]
            cards[f"F{num}"] = dict(
                raw={side:distribution(v[:, k]) for k, side in enumerate(SIDES)},
                observed_both=count(pair), consistent_both=count(pair & ok),
                conflict=count(conflict[mask, j]), invalid=count(invalid[mask, j]),
                both_missing=count(np.isnan(v).all(axis=1)), one_side=count(ok & ~pair),
                recovered=count(ok), unknown=len(ok)-count(ok),
                state=distribution(state[mask, j]))
        return dict(rows=len(s), strength={side:distribution(s[:, k]) for k, side in enumerate(SIDES)},
                    maximum=distribution(maximum[mask]), both_missing=count(np.isnan(s).all(axis=1)),
                    both_zero=count((s == 0).all(axis=1)), both_positive=count((s > 0).all(axis=1)),
                    one_positive=count((s > 0).sum(axis=1) == 1), total=total,
                    observed_both=count(both[mask]), consistent_both=count(both[mask] & have),
                    one_side=count(have & ~both[mask]), conflict=count(conflict[mask]),
                    invalid=count(invalid[mask]), unavailable=count(~use[mask].any(axis=2)),
                    max_abs_difference=float(np.max(error[mask], initial=0.)),
                    recovered=known, unknown=total-known, all_11=count(have.all(axis=1)),
                    any_state=count(have.any(axis=1)), recovery_rate=known/total if total else None,
                    states=cards)
    return dict(all_rows=group(np.ones(len(values), bool)), low=group(low),
                low_maximum_cutoff=threshold, other_positive=group(positive & ~low))


def selftest():
    rng = np.random.default_rng(1221)
    s = rng.random((1000, 1, 2))
    s[:10] = 0
    s[10:20, :, 0] = 0
    state = rng.random((1000, 11, 1))
    a = np.concatenate([s, s*state], axis=1)
    a[20, 1, :] = np.nan
    out = recover(a, np.finfo(float).eps, np.finfo(float).tiny)[0]
    require(np.isfinite(out).sum() == 10889, "zero denominator and missing state")
    err = float(np.nanmax(np.abs(out-state[:, :, 0])))
    require(err < 1.e-14, "precision")
    a[0, 1, 0] = .1
    a[21, 1, 1] += .1
    a[22, 1, 1] = np.nan
    bad = recover(a, np.finfo(float).eps, np.finfo(float).tiny)[0]
    require(np.isnan(bad[0, 0]) and np.isnan(bad[21, 0]) and np.isfinite(bad[22, 0]), "conflict")
    future = BytesIO()
    names = [f"x{i}" for i in range(344)]
    col = pa.array(np.zeros(2848))
    frame = pa.table({"date": [DAY]*2847+["2099-01-01"], "code": col, **dict.fromkeys(names, col)})
    pq.write_table(frame, future)
    try:
        read_day(future.getvalue(), names, names[:24])
    except ValueError as exc:
        require(str(exc) == "physical day", "physical day check")
    else:
        raise ValueError("date boundary")
    return dict(recovered=10889, unknown=111, error=err, conflict_rejected=True, future_rejected=True)


def main(target):
    pa.set_io_thread_count(1)
    pa.set_cpu_count(1)
    checks = selftest()
    receipt = doc(BASE+"diagnostic-receipt.json", PIN)
    require(receipt["date"] == DAY and receipt["coverage"] == "full_pool"
            and receipt["inputs_exact"] and receipt["panel_exact"], "diagnostic identity")
    ref = receipt["artifacts"]["model344.parquet"]
    require(relative(ref["path"]) == BASE+"model344.parquet" and ref["sha256"] == PANEL, "panel identity")
    raw = fetch(BASE+"model344.parquet", PANEL)
    require(len(raw) == ref["bytes"] == 9227722, "panel size")
    names, selected, spec = columns()
    a, eps, tiny = read_day(raw, names, selected)
    result = dict(date=DAY, receipt=PIN, panel=PANEL, scope_sha256=spec, input_columns=len(selected),
                  revision=receipt["candidate_revision"], eps=eps, tiny=tiny, synthetic=checks,
                  **describe(a, eps, tiny))
    with target.open("x", encoding="utf8") as f:
        json.dump(result, f, allow_nan=False)
    print("verified", result["all_rows"]["rows"], result["all_rows"]["recovered"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    main(parser.parse_args().output)
