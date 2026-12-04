"""Build frozen directions, daily results and segment summaries for Stage 1B."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
import time

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子" / "algobench" / "src"))
from algobench.interday_count_comparison import newey_west_standard_error

SIGNALS = (
    "pairs_spike_vs_pre_noon",
    "pairs_count",
    "pairs_per_trade",
    "pairs_turnover_intensity_shift_vs_early",
    "spike_x_morning_return",
    "spike_x_reopen_return",
    "morning_return",
    "reopen_return",
)
MODES = ("raw", "raw_on_style_sample", "residual", "residual_including_reopen_return")
POOLS = ("all", "high_liquidity_top_third")
ENTRIES = ("1305", "1306")
HORIZONS = ("1330", "1400", "1457", "close")
BUCKETS = ("top1", "top5")
BASKET_FIELDS = ("strict_gross_bp", "covered_gross_bp", "covered_absolute_bp",
                 "strict_residual_gross_bp", "covered_residual_gross_bp",
                 "valued_weight", "target_weight", "selected_names")
SPREAD_BP = 10.93
FIXED_BP = 6.8
COSTS = {str(m): FIXED_BP + m * SPREAD_BP for m in (0.5, 1.0, 1.5)}
BASE_COLUMNS = ("eligible_names", "paired_names", "rank_ic", "same_pool_absolute_bp")
PRIMARY = ("high_liquidity_top_third", "residual", "pairs_spike_vs_pre_noon", "1305", "1400")


def finite(value):
    return None if not np.isfinite(value) else float(value)


def log_positive(column):
    return np.log(column.where(column > 0))


def matrix(f):
    noon = f.noon_cancel_submit_1s
    early = f.early_cancel_submit_1s
    spike = np.log1p(noon) - np.log1p(f.prem_cancel_submit_1s)
    prices = [
        f.entry.where(~((f.limit_up > 0) & (f.entry_low >= f.limit_up - 1e-6))),
        f.entry_delay.where(~((f.limit_up > 0) & (f.entry_delay_low >= f.limit_up - 1e-6))),
    ]
    for horizon in HORIZONS:
        value = f["exit_" + horizon]
        high = f["exit_" + horizon + "_high"]
        prices.append(value.where(~((f.limit_down > 0) & (high <= f.limit_down + 1e-6))))
    turnover_intensity = (np.log1p(noon / (1.0 + f.noon_amount / 1e6))
                          - np.log1p(early / (1.0 + f.early_amount / 1e6)))
    controls = [f.industry, log_positive(f.cap), log_positive(f.adv), f.vol, f.morning]
    features = [spike, np.log1p(noon), np.log1p(noon) - np.log1p(f.noon_trade), turnover_intensity,
                spike * f.morning, spike * f.noon_return, f.morning, f.noon_return]
    return np.array([col.to_numpy(dtype=float) for col in controls + prices + features], dtype="<f8")


def atomic(path, data):
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def serialize(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def process_day(day, data, receipt, binary, stats):
    path = data / (day + ".parquet")
    cache = stats / (day + ".tsv")
    blob = path.read_bytes()
    if sha256(blob).hexdigest() != receipt["projection_sha256"]:
        raise ValueError(f"{day} projection SHA mismatch")
    if not cache.is_file():
        f = pd.read_parquet(path)
        if not f.index.is_unique:
            raise ValueError(f"{day} duplicate stock in projected inputs")
        cols = matrix(f)
        raw = subprocess.check_output([binary], input=struct.pack("<I", len(f)) + cols.tobytes(), timeout=75)
        atomic(cache, raw)
    raw = cache.read_text(encoding="utf-8")
    rows = {}
    for line in raw.splitlines():
        line = line.split("\t")
        i, j, k, m, n = map(int, line[:5])
        key = (POOLS[i], MODES[j], SIGNALS[k], ENTRIES[m], HORIZONS[n])
        if key in rows or len(line[5:]) != len(BASE_COLUMNS) + 4 * len(BASKET_FIELDS):
            raise ValueError(f"{day} invalid C++ metric line")
        rows[key] = np.array(line[5:], dtype=float)
    expected = len(POOLS) * len(ENTRIES) * len(HORIZONS) * (8 + 8 + 7 + 6)
    if len(rows) != expected:
        raise ValueError(f"{day} C++ metrics incomplete: {len(rows)}/{expected}")
    return rows


def estimate(values):
    values = np.asarray(values)
    values = values[np.isfinite(values)]
    n = len(values)
    if not n:
        return {"days": 0, "mean": None, "std": None, "icir": None,
                "hac_t": None, "ci95": None, "positive_day_fraction": None}
    average = float(values.mean())
    std = float(values.std(ddof=1)) if n > 1 else np.nan
    se = newey_west_standard_error(values, lag=5)
    result = {"days": n, "mean": average, "std": finite(std),
              "icir": finite(average / std) if std > 0 else None,
              "hac_t": finite(average / se) if se > 0 else None,
              "ci95": [average - 1.96 * se, average + 1.96 * se] if se > 0 else None,
              "positive_day_fraction": float(np.mean(values > 0))}
    return result


def summarize(cube, parts):
    stats = {
        "eligible_names_mean": float(cube[:, 0].mean()),
        "paired_names_mean": float(cube[:, 1].mean()),
        "rank_ic": estimate(cube[:, 2]),
        "pool_absolute_bp": estimate(cube[:, 3]),
        "baskets": {},
    }
    for j, bucket in enumerate(BUCKETS):
        base = len(BASE_COLUMNS) + j * len(BASKET_FIELDS)
        b = cube[:, base:base + len(BASKET_FIELDS)]
        stat = {k: estimate(b[:, n]) for n, k in enumerate(BASKET_FIELDS[:5])}
        for name, n in (("strict", 0), ("covered", 1), ("strict_residual", 3), ("covered_residual", 4)):
            stat[name + "_net_bp"] = {cost: estimate(b[:, n] - amount) for cost, amount in COSTS.items()}
        stat.update(
            eligible_days=int(np.sum(b[:, 6] > 0)),
            valued_weight_sum=float(b[:, 5].sum()),
            target_weight_sum=float(b[:, 6].sum()),
            selected_names_sum=int(b[:, 7].sum()),
            overall_valued_fraction=float(b[:, 5].sum() / b[:, 6].sum()) if b[:, 6].sum() else None,
        )
        if parts is not None:
            first_mask, second_mask = parts
            stat["day_pair_identity"] = {"oof_days": int(first_mask.sum()), "seen_days": int(second_mask.sum())}
        stats["baskets"][bucket] = stat
    return stats


def compute_gate(metrics):
    path = "|".join(PRIMARY)
    row = metrics[path]
    seen = row["seen"]["baskets"]["top5"]["strict_net_bp"]["1.0"]
    stress = row["stress"]["baskets"]["top5"]["strict_net_bp"]["1.0"]
    seen_resid = row["seen"]["baskets"]["top5"]["strict_residual_net_bp"]["1.0"]
    stress_resid = row["stress"]["baskets"]["top5"]["strict_residual_net_bp"]["1.0"]
    sm, tm = seen["mean"], stress["mean"]
    enough = (seen["days"] >= 0.8 * 176 and stress["days"] >= 0.8 * 82)
    passed = bool(enough and sm is not None and tm is not None and sm > 0 and tm > 0
                  and (seen["hac_t"] or 0) >= 1.96
                  and (seen_resid["mean"] or 0) > 0 and (stress_resid["mean"] or 0) > 0)
    return {"decision": "Go" if passed else "No-Go", "primary": path,
            "bucket": "top5", "base_cost_bp": COSTS["1.0"], "coverage_pass": enough,
            "criterion": "Predeclared primary Top 5%; >=80% fully valued days in Seen and stress, "
                         "strict actual and residual excess both positive after base cost in both, "
                         "Seen actual net HAC t >= 1.96. OOF selects directions only.",
            "seen_strict_net": seen, "stress_strict_net": stress,
            "seen_strict_residual_net": seen_resid, "stress_strict_residual_net": stress_resid}


def summarize_results(all_days, labels):
    days = list(all_days)
    keys = list(all_days[days[0]])
    indices = {name: np.flatnonzero(labels == name) for name in ("oof", "seen", "stress")}
    indices["normal"] = np.flatnonzero(np.isin(labels, ["oof", "seen"]))
    folds = np.array_split(indices["oof"], 5)
    full_signs = {}
    fold_sign = {}
    signs_audit = {}
    for feature in SIGNALS:
        mode = "raw" if feature in ("morning_return", "reopen_return") else "residual"
        anchor = ("all", mode, feature, "1305", "1400")
        anchor_ic = np.array([all_days[day][anchor][2] for day in days])
        v = anchor_ic[indices["oof"]]
        direction = lambda x: -1 if np.isfinite(x).any() and np.nanmean(x) < 0 else 1
        full_signs[feature] = direction(v)
        fold_sign[feature] = {i: direction(anchor_ic[np.setdiff1d(indices["oof"], fold)])
                              for fold in folds for i in fold}
        signs_audit[feature] = {"anchor": "|".join(anchor), "frozen": full_signs[feature],
                                "training_ic": estimate(v),
                                "folds": [{"first": days[fold[0]], "last": days[fold[-1]],
                                           "direction": fold_sign[feature][fold[0]]} for fold in folds]}
    result = {}
    daily = {}
    for key in keys:
        feature = key[2]
        x = np.array([all_days[day][key] for day in days])
        signs = np.array([fold_sign[feature].get(i, full_signs[feature]) for i in range(len(days))])
        x[:, 2] *= signs
        width = len(BUCKETS) * len(BASKET_FIELDS)
        start = len(BASE_COLUMNS)
        side = np.where(signs[:, None] > 0, x[:, start:start + width], x[:, start + width:])
        oriented = np.column_stack([x[:, :start], side])
        name = "|".join(key)
        daily[name] = oriented
        result[name] = {}
        for split, ix in indices.items():
            parts = (labels[ix] == "oof", labels[ix] == "seen") if split == "normal" else None
            result[name][split] = summarize(oriented[ix], parts)
    comparisons = {}
    for pool in POOLS:
        for entry in ENTRIES:
            for horizon in HORIZONS:
                left = daily["|".join((pool, "raw", "spike_x_morning_return", entry, horizon))]
                right = daily["|".join((pool, "raw", "morning_return", entry, horizon))]
                comparisons["|".join((pool, entry, horizon))] = {
                    split: {
                        "rank_ic_delta": estimate(left[ix, 2] - right[ix, 2]),
                        "top1_strict_gross_delta_bp": estimate(left[ix, 4] - right[ix, 4]),
                        "top5_strict_gross_delta_bp": estimate(left[ix, 12] - right[ix, 12]),
                    } for split, ix in indices.items()}
    return result, daily, signs_audit, comparisons


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--input", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--binary", required=True, type=Path)
    p.add_argument("--workers", type=int, choices=(1, 2, 3, 4), default=3)
    args = p.parse_args()
    started = time.monotonic()
    receipt = json.loads((args.input / "complete.json").read_bytes())
    metadata = json.loads((args.input / "source.json").read_bytes())
    days = sorted(receipt["days"])
    labels = np.array([receipt["split_by_day"][day] for day in days])
    if len(days) != 566 or (labels == "oof").sum() != 308 or days[-1] != "2026-10-30":
        raise ValueError("full three-way frozen calendar is required")
    args.output.mkdir(parents=True, exist_ok=True)
    cache = args.output / ("daily-" + sha256(args.binary.read_bytes()).hexdigest()[:16])
    cache.mkdir(exist_ok=True)

    results = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for start in range(0, len(days), args.workers * 2):
            chunk = days[start:start + args.workers * 2]
            futures = {day: pool.submit(process_day, day, args.input, receipt["days"][day],
                                         args.binary, cache) for day in chunk}
            for day, future in futures.items():
                results[day] = future.result()
            if start % 24 == 0 or chunk[-1] == days[-1]:
                print(f"statistics: {len(results)}/{len(days)} {chunk[-1]} {time.monotonic()-started:.1f}s", flush=True)
    stats, daily, directions, comparisons = summarize_results(results, labels)
    daily_columns = list(BASE_COLUMNS) + [f"{b}.{k}" for b in BUCKETS for k in BASKET_FIELDS]
    tmp = args.output / "daily_metrics.json.gz.part"
    with gzip.open(tmp, "wb", compresslevel=4) as gz:
        payload = {"days": days, "segments": labels.tolist(), "columns": daily_columns,
                   "daily": {key: [[finite(x) for x in row] for row in values]
                             for key, values in daily.items()}}
        gz.write(serialize(payload))
    tmp.replace(args.output / "daily_metrics.json.gz")
    out = {
        "schema": "sirui-stage1b-noon-probe-v1",
        "metadata": metadata,
        "gate": compute_gate(stats),
        "spread_bp": SPREAD_BP,
        "fees_bp": FIXED_BP,
        "cost_sensitivity_bp": COSTS,
        "directions": directions,
        "paired_morning_comparisons": comparisons,
        "metrics": stats,
        "stats_elapsed_seconds": time.monotonic() - started,
        "data_receipt_sha256": sha256((args.input / "complete.json").read_bytes()).hexdigest(),
        "native_binary_sha256": sha256(args.binary.read_bytes()).hexdigest(),
    }
    atomic(args.output / "metrics.json", serialize(out))


if __name__ == "__main__":
    main()
