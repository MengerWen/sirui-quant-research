"""用 601 天日级中心检验按 t-1 市场变量分档的效果。

输入只有本目录的深市日线汇总和 2026-08-31 归档的日级中心，不联网、不读收益。
日级中心是全市场股票日中位数的中位数，只能回答市场层问题，不能回答股票层档数。
"""

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MARKET = HERE / "szse_market_daily.tsv"
CENTERS = ROOT / "reports/2026-08/2026-08-31-旧因子时间尺度定标证据.json"
KS = (1, 2, 3, 4, 5, 6, 8, 10)
KERNELS = {"wall": "theta_wall_seconds__median", "seq": "theta_events__median"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bucket_error(x, y, blocks, k, cross_validated):
    """等频分档后用档内中位数预测 log 中心；交叉验证时按季度留一估计边界和中心。"""

    x, y, blocks = np.asarray(x), np.asarray(y), np.asarray(blocks)
    keep = ~np.isnan(x)
    x, y, blocks = x[keep], y[keep], blocks[keep]

    def fit_predict(x_fit, y_fit, x_eval):
        if k == 1:
            return np.full(len(x_eval), np.median(y_fit))
        edges = np.quantile(x_fit, np.linspace(0, 1, k + 1)[1:-1])
        fit_bucket = np.searchsorted(edges, x_fit, side="right")
        eval_bucket = np.searchsorted(edges, x_eval, side="right")
        centers = np.array([
            np.median(y_fit[fit_bucket == b]) if np.any(fit_bucket == b) else np.median(y_fit)
            for b in range(k)
        ])
        return centers[eval_bucket]

    if not cross_validated:
        return float(np.mean(np.abs(y - fit_predict(x, y, x))))
    errors = []
    for block in np.unique(blocks):
        held = blocks == block
        errors.append(np.abs(y[held] - fit_predict(x[~held], y[~held], x[held])))
    return float(np.mean(np.concatenate(errors)))


def main():
    market = pd.read_csv(MARKET, sep="\t", parse_dates=["date"]).sort_values("date")
    market = market.reset_index(drop=True)
    market["log_trades"] = np.log(market["trades"])
    market["log_amount"] = np.log(market["amount"])
    market["log_range"] = np.log(market["med_range"])
    market["log_gap"] = np.log(market["med_abs_gap"])
    features = ("log_trades", "log_amount", "log_range", "log_gap")
    lagged = market[["date"]].copy()
    for name in features:
        lagged[f"{name}_t1"] = market[name].shift(1)
        lagged[f"{name}_mean5_t1"] = market[name].rolling(5).mean().shift(1)

    archive = json.loads(CENTERS.read_text(encoding="utf-8"))
    centers = pd.DataFrame(archive["daily_values"])
    centers["date"] = pd.to_datetime(centers["date"])
    frame = centers.merge(lagged, on="date", how="left", validate="one_to_one")
    if len(frame) != 601 or frame.filter(like="_t1").isna().any().any():
        raise ValueError("t-1 市场变量未覆盖全部 601 个定标日")
    frame["quarter"] = frame["date"].dt.to_period("Q").astype(str)

    result = {
        "analysis_kind": "day_level_market_layer_precheck_not_stock_level",
        "inputs": {
            str(MARKET.relative_to(ROOT)): sha256(MARKET),
            str(CENTERS.relative_to(ROOT)): sha256(CENTERS),
        },
        "date_count": len(frame),
        "error_metric": "mean absolute log error of day-level center",
        "cross_validation": "leave-one-calendar-quarter-out; boundaries and bucket centers refit without the held-out quarter",
        "bucket_counts": list(KS),
        "kernels": {},
    }
    for label, column in KERNELS.items():
        y = np.log(frame[column].to_numpy(dtype=float))
        frame[f"proxy_{label}_t1"] = pd.Series(y).shift(1)
        candidates = [f"{name}_t1" for name in features]
        candidates += ["log_trades_mean5_t1", "log_amount_mean5_t1", f"proxy_{label}_t1"]
        kernel = {"correlation_with_log_center": {}, "bucket_error": {}}
        for name in candidates:
            x = frame[name].to_numpy(dtype=float)
            keep = ~np.isnan(x)
            kernel["correlation_with_log_center"][name] = round(
                float(np.corrcoef(x[keep], y[keep])[0, 1]), 4
            )
            kernel["bucket_error"][name] = {
                "in_sample": [round(bucket_error(x, y, frame["quarter"], k, False), 4) for k in KS],
                "leave_quarter_out": [round(bucket_error(x, y, frame["quarter"], k, True), 4) for k in KS],
            }
        result["kernels"][label] = kernel

    out = HERE / "market_layer_precheck.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"saved": out.name, "date_count": len(frame)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
