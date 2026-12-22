"""按月扩展的折外检验。输入为同一事前可选池，价格和价差单位为 bp。"""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
from scipy.linalg import lstsq
from scipy.stats import rankdata
from algobench.ml.szse344_comparison_metrics import paired_hac
from .execution import FEE_BP, dev
from .transform import KS

OOF = "2024-07-01"


def hac(x, lag=5):
    x = np.asarray(x, float)
    if x.ndim != 1 or len(x) < 2 or not np.isfinite(x).all():
        raise ValueError("配对序列缺少完整观测")
    lag = min(lag, len(x)-1)
    out = paired_hac(np.zeros_like(x), x, lags=(lag,))
    row = out["lags"][str(lag)]
    # 全零差由恒等关系直接放行，其余零方差比较不可检验。
    stat = 0. if not np.any(x) else row["t"]
    return dict(n=len(x), mean=out["mean"], se=row["se"], lag=lag, t=stat)


def injected_signal(x, y, seed):
    """只用于人工灵敏度试验。截面中与 X 及常数项正交，与标签的 Pearson IC 精确为 0.015。"""
    y = np.asarray(y, float)
    x = np.asarray(x, float)
    if len(y) != len(x) or not np.isfinite(y).all() or np.isinf(x).any():
        raise ValueError("注入输入不完整")
    y = y-y.mean()
    if not np.linalg.norm(y):
        raise ValueError("标签无波动")
    x = np.nan_to_num(x, nan=0.)
    x -= x.mean(axis=0)
    x /= np.maximum(np.linalg.norm(x, axis=0), np.finfo(float).tiny)
    x = np.column_stack((np.ones(len(x))/np.sqrt(len(x)), x))
    rhs = np.column_stack((y, np.random.default_rng(seed).standard_normal(len(y))))
    coef, _, rank, _ = lstsq(x, rhs, cond=1e-11, lapack_driver="gelsy")
    if len(y) - rank < 2:
        raise ValueError("正交补维度不足")
    signal, noise = (rhs-x@coef).T
    length = np.linalg.norm(signal)
    if length <= .015*np.linalg.norm(y):
        raise ValueError("正交空间无法承载目标 IC")
    signal /= length
    noise -= signal*(signal@noise)
    noise /= np.linalg.norm(noise)
    weight = .015*np.linalg.norm(y)/length
    s = np.sqrt(len(y))*(weight*signal + np.sqrt(1-weight**2)*noise)
    err = float(np.max(np.abs(x.T@s))/np.sqrt(len(y)))
    ic = float(np.corrcoef(y, s)[0, 1])
    if not (err < 1e-8 and abs(ic-.015) < 1e-9):
        raise ValueError("注入正交性或 IC 未通过")
    return s, err, ic


@dataclass
class Panel:
    dates: np.ndarray
    maturity: np.ndarray
    raw: np.ndarray
    gross: np.ndarray
    spreads: np.ndarray
    liquidity: np.ndarray

    def __post_init__(self):
        n = len(self.dates)
        if not n or self.raw.ndim != 2 or len(self.raw) != n or any(
                a.shape != (n, 2) or not np.isfinite(a).all() for a in (self.gross, self.spreads)):
            raise ValueError("不允许删除锁死或缺失标签")
        if self.liquidity.shape != (n,) or self.maturity.shape != (n,) or not np.isfinite(self.liquidity).all():
            raise ValueError("流动性或成熟日缺失")
        if np.any(self.spreads <= 0) or np.any(self.liquidity < 0):
            raise ValueError("价差或流动性不可用")
        if np.any(self.dates[:-1] > self.dates[1:]) or np.any(self.maturity < self.dates):
            raise ValueError("日期倒置")
        for d in np.unique(np.r_[self.dates, self.maturity]):
            if d != "open":
                dev(str(d))
        if np.any(self.dates == "open"):
            raise ValueError("日期未知")
        self.y = (self.gross[:, 0]-self.gross[:, 1])/2

    def rows(self, first):
        return np.flatnonzero((self.dates < first) & (self.maturity < first))


def folds(dates):
    days, starts = np.unique(dates, return_index=True)
    blocks = {}
    for d, left, right in zip(days, starts, np.r_[starts[1:], len(dates)], strict=True):
        blocks.setdefault(d[:7], []).append((str(d), slice(int(left), int(right))))
    return list(blocks.values())


def rank_ic(signal, actual):
    a, b = rankdata(signal), rankdata(actual)
    if not np.ptp(b):
        raise ValueError("截面标签无波动")
    return float(np.corrcoef(a, b)[0, 1]) if np.ptp(a) else 0.


def performance(scores, gross, spreads):
    rows = []
    for i, s in enumerate((scores, -scores)):
        # 采用十分位端组，同分边界全收，不以证券键打破平分。
        n = math.ceil(len(s)/10)
        cut = np.partition(s, len(s)-n)[len(s)-n]
        selected = s >= cut
        ret = gross[selected, i].mean()
        spread = spreads[selected, i].mean()
        rows.append([rank_ic(s, gross[:, i]), ret, (ret-FEE_BP)/spread, ret-FEE_BP-spread])
    return np.asarray(rows)


def waist(x):
    p = (rankdata(x)-.5)/len(x)
    keep = (p >= .1) & (p < .9)
    if keep.sum() < 2:
        raise ValueError("腰部样本不足")
    return keep


def _gate(x):
    result = hac(x)
    result["pass"] = bool(result["t"] is not None and abs(result["t"]) < 1.5 and result["mean"] <= .5)
    return result


def gate(days, baseline, primary, corrected, waist_delta, residual_ic, *, sliced_ic=None):
    """三个月份按全集双侧组合净值最低的月度均值冻结。每个检验单独报告。"""
    if len(days) != len(set(days)) or any(np.shape(v) != (len(days), 2, 4)
                                          for v in (baseline, primary, corrected)):
        raise ValueError("折外日期不配对")
    if not all(np.isfinite(v).all() for v in (baseline, primary, corrected)):
        raise ValueError("缺失评价指标")
    retention = {}
    for j, side in enumerate(("buy", "sell")):
        for k, metric in enumerate(("rank_ic", "tail_bp", "besm", "net_bp", "sharpe")):
            def read(x):
                if k != 4:
                    return float(x[:, j, k].mean())
                net = x[:, j, 3]
                std = net.std(ddof=1)
                return float(net.mean()/std*np.sqrt(252)) if std else None
            base, new = read(baseline), read(primary)
            if base is None or new is None:
                ratio, ok = None, False
            elif base > 0:
                ratio = new/base
                ok = ratio >= .99
            else:
                ratio = None
                ok = new >= base - .01*abs(base)
            retention[side+"_"+metric] = dict(base=base, new=new, ratio=ratio, passed=bool(ok))
    delta = corrected[:, :, 3]-primary[:, :, 3]
    tests = dict(all=_gate(delta.mean(axis=1)), buy=_gate(delta[:, 0]),
                 sell=_gate(delta[:, 1]), middle80=_gate(waist_delta))
    months = np.array([d[:7] for d in days])
    if len(set(months)) < 3:
        raise ValueError("至少需要三个折外月份")
    worst = sorted(set(months), key=lambda m: (baseline[months == m, :, 3].mean(), m))[:3]
    for m in worst:
        tests["worst_"+m] = _gate(delta[months == m].mean(axis=1))
    ic = dict(all=hac(residual_ic))
    if sliced_ic is not None:
        for name in ("buy", "sell", "middle80"):
            ic[name] = hac(sliced_ic[name])
        for m in worst:
            ic["worst_"+m] = hac(np.asarray(residual_ic)[months == m])
    required = [v for key, v in retention.items() if not key.endswith(("_net_bp", "_sharpe"))]
    return dict(retention=retention, residual_net_bp=tests, residual_ic=ic,
                net_and_sharpe_retained=all(x["passed"] for x in retention.values()),
                passed=all(x["passed"] for x in required) and all(x["pass"] for x in tests.values())
                and all(x["t"] is not None and abs(x["t"]) < 1.5 for x in ic.values()))


def _fit(x, y, params, rounds):
    import lightgbm as lgb
    data = lgb.Dataset(x, label=y, free_raw_data=True)
    return lgb.train(params, data, num_boost_round=rounds)


def _predict(model, x):
    return model.predict(x, num_threads=model.params["num_threads"])


def _score_day(p, ix, scores):
    return performance(scores[ix], p.gross[ix], p.spreads[ix])


def _rank_features(panel, z, recipe, params, rounds):
    # 初始训练期锁定排序，后续折外收益不能反向决定列优先级。
    warm = panel.rows(OOF)
    if not len(warm):
        raise ValueError("无已成熟的前置训练样本")
    model = _fit(z[warm], panel.y[warm], params, rounds)
    order = np.argsort(-model.feature_importance("gain"), kind="stable").tolist()
    return recipe.fixed + [j for j in order if j not in recipe.fixed]


def _slice(x, rows, columns):
    return x[rows] if columns is None else x[np.ix_(rows, columns)]


def predict(p, x, cols, blocks, params, rounds, dropped=None, injected=None):
    """每次只在已成熟的历史折外误差上拟合第二棵树。首个 OOF 月之前也生成预热误差。"""
    scores = np.full(len(p.y), np.nan)
    correction = np.zeros(len(p.y))
    extra = total = 0
    for block in blocks[1:]:
        first = block[0][0]
        if dropped is None and first < OOF:
            continue
        train = p.rows(first)
        valid = np.arange(block[0][1].start, block[-1][1].stop)
        if not len(train):
            raise ValueError("预测折无历史成熟样本")
        def features(ids):
            a = _slice(x, ids, cols)
            return a if injected is None else np.column_stack((a, injected[ids]))
        model = _fit(features(train), p.y[train], params, rounds)
        scores[valid] = _predict(model, features(valid))
        if injected is not None:
            counts = model.feature_importance("split")
            extra += int(counts[-1])
            total += int(counts.sum())
        if dropped is not None and first >= OOF:
            prev = train[np.isfinite(scores[train])]
            if not len(prev):
                raise ValueError("缺少前置折外残差")
            residual = p.y[prev]-scores[prev]
            tree = _fit(_slice(p.raw, prev, dropped), residual, params, rounds)
            correction[valid] = _predict(tree, _slice(p.raw, valid, dropped))
    if not np.isfinite(scores[p.dates >= OOF]).all():
        raise ValueError("未覆盖所有预测日")
    return scores, correction, dict(signal_splits=extra, splits=total,
                                    share=extra/total if total else None)


def injection_test(p, z, cols, baseline, main, blocks, params, rounds):
    s = np.empty(len(p.y))
    errors, ics, validation = [], [], []
    for block in blocks:
        for d, ix in block:
            x = np.column_stack((p.raw[ix], z[ix, :]))
            s[ix], err, ic = injected_signal(x, p.y[ix], int(d.replace("-", "")))
            errors.append(err)
            ics.append(ic)
            if d >= OOF:
                validation.append(ix)
    arms = {}
    for label, x, columns, original in (("full", p.raw, None, baseline), ("compact", z, cols, main)):
        new, _, splits = predict(p, x, columns, blocks, params, rounds, injected=s)
        ratios = [float((new[ix]-original[ix])@s[ix]/(p.y[ix]@s[ix])) for ix in validation]
        arms[label] = dict(**splits, recovery=hac(ratios))
    a, b = arms["full"], arms["compact"]
    return dict(arms=arms, min_ic=min(ics), max_ic=max(ics), max_orth_error=max(errors),
                recovery_gain=b["recovery"]["mean"]-a["recovery"]["mean"],
                share_gain=None if None in (b["share"], a["share"]) else b["share"]-a["share"])


def run(p, recipe, *, params, rounds, grid=KS):
    if not 1 <= params["num_threads"] <= 16 or params["objective"] != "regression" or rounds < 1:
        raise ValueError("线程预算或训练合同错误")
    parts, audit = [], []
    for left in range(0, len(p.raw), 8192):
        raw = p.raw[left:left+8192]
        enc, counts = recipe.encode(raw)
        restored = recipe.decode(enc, np.isnan(raw))
        if not np.allclose(raw, restored, equal_nan=True, rtol=2e-12, atol=2e-14):
            raise ValueError("原始列回放不一致")
        parts.append(enc)
        audit.append(counts)
    z = np.vstack(parts)
    del parts
    blocks = folds(p.dates)
    valid = [(d, ix) for block in blocks for d, ix in block if d >= OOF]
    days = [d for d, _ in valid]
    order = _rank_features(p, z, recipe, params, rounds)
    base, _, _ = predict(p, p.raw, None, blocks, params, rounds)
    perf = np.stack([_score_day(p, ix, base) for _, ix in valid])
    rebasis_scores, _, _ = predict(p, z, None, blocks, params, rounds)
    rebasis_perf = np.stack([_score_day(p, ix, rebasis_scores) for _, ix in valid])
    rebasis_gate = gate(days, perf, rebasis_perf, rebasis_perf, np.zeros(len(days)), np.zeros(len(days)))
    paths = {}
    best, selected = None, None
    first_main = None
    for k in grid:
        cols = order[:k]
        main, residual, _ = predict(p, z, cols, blocks, params, rounds, dropped=recipe.discarded(cols))
        if first_main is None:
            first_main = (k, main)
        corrected = main + residual
        pri, alt, middle, ic = [], [], [], []
        sliced_ic = {key: [] for key in ("buy", "sell", "middle80")}
        for _, ix in valid:
            pri.append(_score_day(p, ix, main))
            alt.append(_score_day(p, ix, corrected))
            mid = np.arange(ix.start, ix.stop)[waist(p.liquidity[ix])]
            middle.append(float((_score_day(p, mid, corrected)-_score_day(p, mid, main))[:, 3].mean()))
            ic.append(rank_ic(residual[ix], p.y[ix]-main[ix]))
            sliced_ic["middle80"].append(rank_ic(residual[mid], p.y[mid]-main[mid]))
            for side, direction in (("buy", 1), ("sell", -1)):
                scores = main[ix]*direction
                tail = scores >= np.partition(scores, -math.ceil(len(scores)/10))[-math.ceil(len(scores)/10)]
                sliced_ic[side].append(rank_ic(residual[ix][tail], (p.y[ix]-main[ix])[tail]))
        result = gate(days, perf, np.stack(pri), np.stack(alt), middle, ic, sliced_ic=sliced_ic)
        paths[str(k)] = result
        if result["passed"] and (best is None or k < best):
            best, selected = k, main
    min_n = min(ix.stop - ix.start for block in blocks for _, ix in block)
    if best is not None:
        injection = injection_test(p, z, order[:best], base, selected, blocks, params, rounds)
        injection["evaluated_k"] = best
    elif min_n - z.shape[1] >= 100:
        injection = injection_test(p, z, order[:first_main[0]], base, first_main[1], blocks, params, rounds)
        injection["evaluated_k"] = first_main[0]
    else:
        injection = None
    report = dict(market=recipe.exchange, days=len(np.unique(p.dates)), oof_days=len(days), max_date=days[-1],
                  maturation_open=int(np.sum(p.maturity == "open")), parameters=params,
                  rounds=rounds, rebasis_full=dict(k=z.shape[1], gate=rebasis_gate),
                  grid=paths, k_star=best, injection=injection,
                  support=np.sum([a["by_state"] for a in audit], axis=0).tolist(),
                  max_abs_error=max(a["max_abs_error"] for a in audit),
                  unidentified=sum(a["unidentified"] for a in audit))
    return report, recipe.document(order)
