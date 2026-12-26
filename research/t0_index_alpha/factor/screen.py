"""按内层时间切分检验原始候选和目标相对同一基座的增量。"""
from datetime import date

import numpy as np
import pandas as pd

from research.t0_eval_fixture.execution import dev
from research.t0_eval_fixture.factor_factory import (
    _daily_hac_stats_ex_ante, fit_ridge_orthogonal_projector, benjamini_hochberg_fdr,
)

from .sources import FACTORS, KEY, identity

BASE = ["B0", "D4b", "T"]
STRATUM = ["exchange", "board", "side", "decision_ns", "model_id"]
TARGETS = ("direction", "cost", "lock")


def _visible(h, name):
    r, a = h[f"{name}_received_ns"], h[f"{name}_available_ns"]
    used = h[BASE].notna().all(axis=1) if name == "base" else h[name].notna()
    if not all(pd.api.types.is_integer_dtype(x) for x in (r, a)):
        raise ValueError("可见性时钟须为整数")
    if (used & ~((0 < r) & (r <= a) & (a <= h.decision_ns)).fillna(False)).any():
        raise ValueError("分数或因子在决策时不可见")


def _one(g, name, label, split, first_day):
    cols = BASE + [name, label]
    usable = np.isfinite(g[cols].to_numpy(float, na_value=np.nan)).all(axis=1)
    maturity = g[label+"_maturity"] if label+"_maturity" in g else g.maturity
    train = g.loc[usable & (g.date < split) & (maturity < split)]
    cal = g.loc[usable & (g.date >= split) & (maturity < first_day)]
    row = dict(factor=name, target=label, n_train=len(train), n_cal=len(cal), n_days=0,
               gamma=None, beta=None, mean_ic=0., t=0., p=1.)
    if len(train) <= len(BASE)+1 or cal.empty:
        return row
    x = np.column_stack([np.ones(len(train)), train[BASE].to_numpy(float)])
    y = train[[name, label]].to_numpy(float)
    if np.linalg.matrix_rank(x) < x.shape[1]:
        coeff = np.linalg.lstsq(x, y, rcond=None)[0]
    else:
        coeff = fit_ridge_orthogonal_projector(x, y, ridge_scale=0.)
    row.update(gamma=coeff[:, 0].tolist(), beta=coeff[:, 1].tolist())
    z = np.column_stack([np.ones(len(cal)), cal[BASE].to_numpy(float)])
    resid = cal[[name, label]].to_numpy(float) - z @ coeff
    block = pd.DataFrame(resid, columns=["x", "y"])
    block["date"] = cal.date.to_numpy()
    daily = []
    for _, section in block.groupby("date", sort=True):
        pair = section[["x", "y"]].to_numpy()
        if len(pair) < 10 or np.std(pair, axis=0).min() <= 1e-12:
            continue
        daily.append(section.x.corr(section.y, method="spearman"))
    row["n_days"] = len(daily)
    if len(daily) > 16:
        row["mean_ic"], row["t"], row["p"] = _daily_hac_stats_ex_ante(np.asarray(daily), lag=5)
    return row


def screen(history, days, first_day):
    """days 为本折之前连续 117 个交易日。仅产出内层筛选诊断。"""
    dev(first_day)
    days = list(days)
    if len(days) != 117 or sorted(set(days)) != days or days[-1] >= first_day:
        raise ValueError("须提供折前 117 日")
    for d in days:
        dev(d)
    h = history
    identity(h, KEY + ["model_id"])
    if set(h.date) != set(days) or h.board.isna().any():
        raise ValueError("历史覆盖或板块身份缺失")
    fields = {k+"_maturity" if k+"_maturity" in h else "maturity" for k in TARGETS}
    for field in fields | {"fit_through"}:
        for d in h[field].dropna().unique():
            if date.fromisoformat(d).isoformat() != d or d > first_day:
                raise ValueError("日期越界")
    if h.fit_through.isna().any() or (h.fit_through >= h.date).any():
        raise ValueError("基座缺少内层折外证明")
    if any((h[k] < h.date).any() for k in fields) or not h.lock.dropna().isin([0, 1]).all():
        raise ValueError("标签成熟日或锁板标签非法")
    for name in ("base", *FACTORS):
        _visible(h, name)
    rows = []
    for idx, g in h.groupby(STRATUM, sort=True, observed=True):
        for name in FACTORS:
            for label in TARGETS:
                row = _one(g, name, label, days[87], first_day)
                row.update(zip(STRATUM, idx))
                row["decision_ns"] = int(row["decision_ns"])
                row["side"] = int(row["side"])
                row.update(first_day=first_day, train_start=days[0], calibration_start=days[87])
                rows.append(row)
    for row, q in zip(rows, benjamini_hochberg_fdr([r["p"] for r in rows])):
        row["q"] = float(q)
        row["inner_pass"] = bool(q <= .05 and abs(row["t"]) >= 1.96)
    return rows


def project(panel, rows, forecast_days, target):
    """只使用同折同槽的冻结系数，保留诊断残差和内层筛选状态。"""
    days = [dev(d) for d in forecast_days]
    if (not 1 <= len(days) <= 22 or days != sorted(set(days))
            or not panel.date.isin(days).all() or target not in TARGETS):
        raise ValueError("预测窗口或目标不匹配")
    identity(panel, KEY + ["model_id"])
    for name in ("base", *FACTORS):
        _visible(panel, name)
    result = panel[KEY + ["model_id", "board"]].copy().reset_index(drop=True)
    groups = result.groupby(STRATUM, sort=False, observed=True).indices
    basis = np.column_stack([np.ones(len(panel)), panel[BASE].to_numpy(float, na_value=np.nan)])
    for name in FACTORS:
        result[name+"_residual"] = np.nan
        result[name+"_inner_pass"] = False
    seen = set()
    for row in rows:
        if row["first_day"] != days[0]:
            raise ValueError("预测折不匹配")
        if row["target"] != target:
            continue
        key = tuple(row[k] for k in STRATUM)
        name = row["factor"]
        if name not in FACTORS or (key, name) in seen:
            raise ValueError("投影身份冲突")
        seen.add((key, name))
        if key not in groups or row["gamma"] is None:
            continue
        idx = groups[key]
        diff = panel[name].to_numpy(float, na_value=np.nan)[idx] - basis[idx] @ row["gamma"]
        valid = np.isfinite(diff)
        result.loc[idx[valid], name+"_residual"] = diff[valid]
        result.loc[idx[valid], name+"_inner_pass"] = row["inner_pass"]
    for name in FACTORS:
        for clock in ("received_ns", "available_ns"):
            cols = [k+"_"+clock for k in ("base", name)]
            stamp = panel[cols].max(axis=1, skipna=False).reset_index(drop=True)
            result[name+"_"+clock] = stamp.where(result[name+"_residual"].notna()).astype("Int64")
    return result
