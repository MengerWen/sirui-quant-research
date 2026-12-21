"""全开发期扩窗模型评估、120日独立复跑校验及全可用日状态截面相关性检验。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from dev_window_inputs import STATE_NAMES, TRADE_STATE_IDX, axes, require, signed, write
from verify import hac

LEGACY_NAMES = ("D4b", "A", "B", "C")
NAMES = ("D4b", "A", "B", "T", "C")
ARM_COLS = {
    "A": tuple(range(25)),
    "B": tuple(range(36)),
    "T": tuple(range(36)) + tuple(36 + idx for idx in TRADE_STATE_IDX),
    "C": tuple(range(47)),
}
FITTED_ARMS = ("A", "B", "T", "C")
TRADE_STATE_NAMES = tuple(STATE_NAMES[idx] for idx in TRADE_STATE_IDX)
LEGACY_PAIRS = (("C", "B"), ("B", "A"), ("C", "A"), ("A", "D4b"), ("B", "D4b"), ("C", "D4b"))
EXTRA_PAIRS = (("T", "B"), ("C", "T"), ("T", "A"), ("T", "D4b"))
PAIRS = LEGACY_PAIRS + EXTRA_PAIRS


def load_day(folder, day, kind):
    path = folder / "days" / (day + "." + kind + ".npz")
    manifest = json.loads((folder / "days" / (day + ".receipt.json")).read_bytes())
    require(manifest["day"] == day and signed(path) == manifest[kind], "independent day")
    with np.load(path, allow_pickle=False) as a:
        return dict(a)


def decisions(x, prior):
    score = x["score"]
    pool = np.flatnonzero(prior["member"] & x["eligible"] & np.isfinite(score))
    require(len(pool) > 100 and x["known"][pool].all(), "prior constituent alignment")
    ranked = pool[np.argsort(-score[pool], kind="stable")]
    top, width = (len(pool) * 2 + 99) // 100, (len(pool) * 5 + 99) // 100
    head, other = ranked[:top], ranked[top:]
    r = x["raw"][other]
    state = r[:, 24:]
    known = np.isfinite(state).sum(axis=1)
    strength = np.fmax(r[:, 0], r[:, 1])
    active = strength > 0
    low = active & (strength <= np.quantile(strength[active], .10)) if active.any() else active
    turnover = prior["turnover"][other]
    valid = np.isfinite(turnover) & (turnover >= 0)
    require(valid.any(), "prior activity")
    groups = dict(
        partial=(known > 0) & (known < 11),
        complete_state=known == 11,
        no_state=known == 0,
        low_activity=valid & (turnover <= np.quantile(turnover[valid], .25)),
        unknown_activity=~valid,
        low_strength=low,
    )
    features = np.column_stack([score[other], r[:, :24], ~np.isfinite(state), state])
    require(features.shape == (len(other), 47) and not np.isinf(features).any(), "feature design")
    member = prior["member"]
    alignment = dict(
        prior=int(member.sum()),
        unqualified=int((member & ~x["eligible"]).sum()),
        missing_score=int((member & x["eligible"] & ~np.isfinite(score)).sum()),
        scored=int(len(pool)),
        without_panel=int((member & ~x["known"]).sum()),
    )
    require(alignment["prior"] == alignment["unqualified"] + alignment["missing_score"] + len(pool),
            "previous member denominator")
    return dict(head=head, other=other, width=width - top, x=features, groups=groups, alignment=alignment)


def outcomes(entry, exit_price, mark, *, final):
    # A pending exit cannot become a training label via a terminal mark.
    require(entry.shape == exit_price.shape == mark.shape, "label axes")
    n, k = entry.shape
    bought = np.isfinite(entry)
    carried = bought & ~np.isfinite(exit_price)
    matured = np.broadcast_to(np.arange(n)[:, None], (n, k)).copy()
    net = np.zeros_like(entry)
    next_exit, next_t = np.full(k, np.nan), np.full(k, n, int)
    last = np.full(k, np.nan)
    if final:
        for close in mark:
            last = np.where(np.isfinite(close) & (close > 0), close, last)
    for t in reversed(range(n)):
        good = np.isfinite(exit_price[t])
        next_exit = np.where(good, exit_price[t], next_exit)
        next_t = np.where(good, t, next_t)
        used = bought[t]
        matured[t, used] = next_t[used]
        value = np.where(next_t < n, next_exit, last)
        net[t, used] = 1e4 * (value[used] / entry[t, used] - 1.) - 6.8
    pending = matured == n
    require(np.array_equal(np.isfinite(net), np.ones_like(pending) if final else ~pending),
            "mature or individually marked")
    return dict(net=net, bought=bought, carried=carried, marked=pending, matured=matured)


def labels(folder, days, *, final):
    data = [load_day(folder, d, "outcomes") for d in days]
    a = {key: np.stack([d[key] for d in data]) for key in ("entry", "exit", "mark", "complete")}
    r = outcomes(a["entry"], a["exit"], a["mark"], final=final)
    r.update(incomplete=~a["complete"])
    return r


def fit(x, y):
    require(len(x) == len(y) and np.isfinite(y).all(), "training targets")
    seen = np.isfinite(x)
    means = np.nansum(x, axis=0) / np.maximum(seen.sum(axis=0), 1)
    z = np.where(seen, x - means, 0.)
    scale = np.sqrt(np.mean(z * z, axis=0))
    scale[scale < 1.e-12] = 1.
    z /= scale
    gram = z.T @ z / len(y)
    rhs = z.T @ (y - y.mean()) / len(y)
    models = {}
    for arm in FITTED_ARMS:
        cols = np.asarray(ARM_COLS[arm], dtype=int)
        system = gram[np.ix_(cols, cols)] + .1 * np.eye(len(cols))
        weight = np.linalg.solve(system, rhs[cols])
        require(np.linalg.norm(system @ weight - rhs[cols]) < 1.e-8, "ridge residual")
        models[arm] = weight
    return means, scale, models


def select(x, models):
    mean, scale, weights = models
    z = np.where(np.isfinite(x["x"]), (x["x"] - mean) / scale, 0.)
    w = x["width"]
    picks = {"D4b": np.arange(w)}
    for arm in FITTED_ARMS:
        cols = ARM_COLS[arm]
        values = z[:, cols] @ weights[arm]
        require(np.isfinite(values).all(), "finite ranking")
        picks[arm] = np.argsort(-values, kind="stable")[:w]
    for idx in picks.values():
        require(len(set(idx)) == w and not np.intersect1d(x["head"], x["other"][idx]).size, "fixed slots")
    return picks


def train(frame, land, start):
    xx, yy = [], []
    for i in range(1, start):
        ids = frame[i]["other"]
        ok = land["matured"][i, ids] < start
        realized = land["net"][i, ids[ok]]
        require(len(realized) > 0, "mature risk set")
        xx.append(frame[i]["x"][ok])
        yy.append(realized - realized.mean())
    n = sum(map(len, yy))
    return fit(np.vstack(xx), np.concatenate(yy)), n


def prior_info(folder, day):
    path = folder / "days" / (day + ".outcomes.npz")
    manifest = json.loads((folder / "days" / (day + ".receipt.json")).read_bytes())
    require(manifest["day"] == day and signed(path) == manifest["outcomes"], "lagged member file")
    with np.load(path, allow_pickle=False) as x:
        return {k: x[k] for k in ("member", "turnover")}


def forecast(folder, days, *, initial=60, step=20):
    require(len(days) > initial >= 2 and step >= 1, "expanding schedule")
    cuts = tuple(range(initial, len(days), step))
    frame, chosen, folds = {}, {}, []
    for start in cuts:
        stop = min(start + step, len(days))
        for i in range(1, start):
            if i not in frame:
                frame[i] = decisions(load_day(folder, days[i], "features"), prior_info(folder, days[i - 1]))
        land = labels(folder, days[:start], final=False)
        models, n = train(frame, land, start)
        sig_all = sha256()
        sig_legacy = sha256()
        for t in range(start, stop):
            row = decisions(load_day(folder, days[t], "features"), prior_info(folder, days[t - 1]))
            frame[t] = row
            chosen[t] = select(row, models)
            for idx in (row["head"], *(row["other"][chosen[t][key]] for key in NAMES)):
                sig_all.update(np.asarray(idx, dtype="<i4").tobytes())
            for idx in (row["head"], *(row["other"][chosen[t][key]] for key in LEGACY_NAMES)):
                sig_legacy.update(np.asarray(idx, dtype="<i4").tobytes())
        means, scale, weights = models
        legacy_fit = sha256(np.concatenate([means, scale, weights["A"], weights["B"], weights["C"]]).tobytes()).hexdigest()
        full_fit = sha256(np.concatenate([means, scale, *(weights[a] for a in FITTED_ARMS)]).tobytes()).hexdigest()
        folds.append(dict(
            start=days[start], end=days[stop - 1], eval_days=stop - start,
            training_through=days[start - 1], training_days=start - 1, mature_rows=n,
            pending_excluded=sum(len(frame[j]["other"]) for j in range(1, start)) - n,
            prediction_sha256=sig_all.hexdigest(),
            legacy_prediction_sha256=sig_legacy.hexdigest(),
            fit_sha256=full_fit,
            legacy_fit_sha256=legacy_fit,
        ))
    require(len(chosen) == len(days) - initial, "held dates")
    return frame, chosen, folds


def summarize(values, block_ranges=None):
    z = np.asarray(values, dtype=float)
    require(len(z) >= 1 and np.isfinite(z).all(), "complete date denominator")
    ci = [x / 242 for x in hac(z.tolist())["hac95"]] if len(z) >= 2 else [None, None]
    out = dict(days=int(len(z)), mean_bp=float(z.mean()), hac95_bp=ci, positive_days=int((z > 0).sum()))
    if block_ranges is not None:
        out["blocks_bp"] = [float(z[a:b].mean()) for a, b in block_ranges]
    return out


def population(net, flags, mask):
    n = int(mask.sum())
    per_day = mask.sum(axis=1)
    total = np.where(mask, net, 0.).sum(axis=1)
    return dict(
        slots=n, days=int((per_day > 0).sum()), distinct=int(mask.any(axis=0).sum()),
        positive=int((mask & (net > 0)).sum()), sum_net_bp=float(total.sum()),
        mean_bp=float(total.sum() / n) if n else None,
        **{key: int((mask & val).sum()) for key, val in flags.items()},
    )


def _month_stats(delta, slice_days):
    months = np.array([d[:7] for d in slice_days])
    uniq = sorted(set(months))
    months_bp = {m: float(delta[months == m].mean()) for m in uniq}
    months_days = {m: int((months == m).sum()) for m in uniq}
    omit_month_bp = {m: float(delta[months != m].mean()) for m in uniq} if len(uniq) > 1 else {}
    return months_bp, months_days, omit_month_bp


def describe_slice(frame, chosen, land, days, start_idx, end_idx, *, block_ranges=None):
    require(1 <= start_idx < end_idx <= len(days), "slice bounds")
    n_days = end_idx - start_idx
    slice_days = days[start_idx:end_idx]
    net = land["net"][start_idx:end_idx]
    other = np.zeros_like(net, bool)
    head = other.copy()
    selected = {arm: other.copy() for arm in NAMES}
    group_keys = list(frame[start_idx]["groups"].keys())
    groups = {k: other.copy() for k in group_keys}
    for i in range(n_days):
        x = frame[start_idx + i]
        other[i, x["other"]] = True
        head[i, x["head"]] = True
        for arm, idx in chosen[start_idx + i].items():
            selected[arm][i, x["other"][idx]] = True
        for k, v in x["groups"].items():
            groups[k][i, x["other"]] = v
    width = selected["D4b"].sum(axis=1)
    flags = dict(
        no_buy=~land["bought"][start_idx:end_idx],
        carried=land["carried"][start_idx:end_idx],
        terminal_mark=land["marked"][start_idx:end_idx],
        quote_incomplete=land["incomplete"][start_idx:end_idx],
    )
    groups.update(flags)
    groups["normal_exit"] = ~(flags["no_buy"] | flags["carried"])

    def stats(mask):
        return population(net, flags, mask)

    def grouped(mask):
        return dict(total=stats(mask), groups={k: stats(mask & group) for k, group in groups.items()})

    def contribution(mask, denom=width):
        return np.where(mask, net, 0.).sum(axis=1) / denom

    def slots(mask):
        daily_vals = contribution(mask, mask.sum(axis=1))
        m_bp, m_days, om_bp = _month_stats(daily_vals, slice_days)
        return dict(**grouped(mask), daily=dict(**summarize(daily_vals, block_ranges),
                                               months_bp=m_bp, months_days=m_days, omit_month_bp=om_bp))

    cards = {}
    for arm, m in selected.items():
        require(np.array_equal(m.sum(axis=1), width) and not (m & head).any(), "head and width")
        old = selected["D4b"]
        comb_daily = contribution(m | head, (m | head).sum(axis=1))
        cm_bp, cm_days, com_bp = _month_stats(comb_daily, slice_days)
        cards[arm] = dict(
            tail=slots(m),
            combined=dict(**stats(m | head), daily=dict(**summarize(comb_daily, block_ranges),
                                                        months_bp=cm_bp, months_days=cm_days,
                                                        omit_month_bp=com_bp)),
            new_to_5=grouped(m & ~old),
            removed_from_5=grouped(old & ~m),
            retained=stats(m & old),
        )

    comparisons = {}
    counterfactual_zero = {}
    for left, right in PAIRS:
        a, b = selected[left], selected[right]
        add, remove = a & ~b, b & ~a
        require(np.array_equal(add.sum(axis=1), remove.sum(axis=1)), "matched changes")
        diff = add.astype(float) - remove
        contrib = net * diff / width[:, None]
        delta = contrib.sum(axis=1)
        require(np.max(np.abs(delta - contribution(a) + contribution(b))) < 1e-9, "paired decomposition")
        omit = delta.mean() - contrib.mean(axis=0)
        m_bp, m_days, om_bp = _month_stats(delta, slice_days)
        breakdown = {}
        for k, mask in groups.items():
            breakdown[k] = dict(
                incoming=stats(add & mask),
                outgoing=stats(remove & mask),
                delta_per_slot_bp=float(np.where(mask, contrib, 0.).sum(axis=1).mean()),
            )
        combined = np.sum(diff * net, axis=1) / (head.sum(axis=1) + width)
        cm_bp, _, com_bp = _month_stats(combined, slice_days)
        cf_delta = np.where(~flags["quote_incomplete"], contrib, 0.).sum(axis=1)
        counterfactual_zero[left + "-" + right] = float(cf_delta.mean())
        comparisons[left + "-" + right] = dict(
            **summarize(delta, block_ranges),
            changed=stats(add),
            replaced=stats(remove),
            share_changed=float(add.sum() / width.sum()),
            combined=dict(**summarize(combined, block_ranges), months_bp=cm_bp, omit_month_bp=com_bp),
            omit_one_as_cash_bp=[float(omit.min()), float(omit.max())],
            omit_month_bp=om_bp,
            months_bp=m_bp,
            months_days=m_days,
            group_effects=breakdown,
        )

    aligned = {k: sum(frame[i]["alignment"][k] for i in range(start_idx, end_idx))
               for k in frame[start_idx]["alignment"]}
    require(aligned["scored"] == int((head | other).sum()), "common denominators")
    head_daily = contribution(head, head.sum(axis=1))
    hm_bp, hm_days, hom_bp = _month_stats(head_daily, slice_days)
    return dict(
        first=slice_days[0], last=slice_days[-1], sessions=n_days,
        alignment=aligned,
        head=dict(**stats(head), daily=dict(**summarize(head_daily, block_ranges),
                                            months_bp=hm_bp, months_days=hm_days, omit_month_bp=hom_bp)),
        eligible=stats(head | other),
        nonhead=grouped(other),
        arms=cards,
        paired=comparisons,
        counterfactual_incomplete_zero_same_denominator=counterfactual_zero,
    )


def describe_d4b_slice(frame, land, days, start_idx, end_idx):
    require(1 <= start_idx < end_idx <= len(days), "d4b slice bounds")
    n_days = end_idx - start_idx
    slice_days = days[start_idx:end_idx]
    net = land["net"][start_idx:end_idx]
    other = np.zeros_like(net, bool)
    head = other.copy()
    tail = other.copy()
    group_keys = list(frame[start_idx]["groups"].keys())
    groups = {k: other.copy() for k in group_keys}
    for i in range(n_days):
        x = frame[start_idx + i]
        other[i, x["other"]] = True
        head[i, x["head"]] = True
        tail[i, x["other"][:x["width"]]] = True
        for k, v in x["groups"].items():
            groups[k][i, x["other"]] = v
    flags = dict(
        no_buy=~land["bought"][start_idx:end_idx],
        carried=land["carried"][start_idx:end_idx],
        terminal_mark=land["marked"][start_idx:end_idx],
        quote_incomplete=land["incomplete"][start_idx:end_idx],
    )
    groups.update(flags)
    groups["normal_exit"] = ~(flags["no_buy"] | flags["carried"])

    def stats(mask):
        return population(net, flags, mask)

    def daily_card(mask):
        vals = np.where(mask, net, 0.).sum(axis=1) / mask.sum(axis=1)
        m_bp, m_days, om_bp = _month_stats(vals, slice_days)
        return dict(**summarize(vals), months_bp=m_bp, months_days=m_days, omit_month_bp=om_bp)

    aligned = {k: sum(frame[i]["alignment"][k] for i in range(start_idx, end_idx))
               for k in frame[start_idx]["alignment"]}
    require(aligned["scored"] == int((head | other).sum()), "d4b common denominators")
    top5 = head | tail
    return dict(
        first=slice_days[0], last=slice_days[-1], sessions=n_days,
        alignment=aligned,
        eligible=dict(**stats(head | other), daily=daily_card(head | other)),
        nonhead=dict(total=stats(other), daily=daily_card(other)),
        head=dict(**stats(head), daily=daily_card(head)),
        tail=dict(total=stats(tail), groups={k: stats(tail & g) for k, g in groups.items()}, daily=daily_card(tail)),
        top5=dict(**stats(top5), daily=daily_card(top5)),
    )


def _average_ranks(x):
    n = len(x)
    order = np.argsort(x, kind="mergesort")
    sorted_x = x[order]
    ranks = np.empty(n, dtype=float)
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_x[j] == sorted_x[i]:
            j += 1
        ranks[order[i:j]] = 0.5 * (i + j - 1) + 1.0
        i = j
    return ranks


def _pearson(x, y):
    xc = x - x.mean()
    yc = y - y.mean()
    denom = float(np.sqrt(np.dot(xc, xc) * np.dot(yc, yc)))
    if not np.isfinite(denom) or denom <= 1e-12:
        return np.nan
    return float(np.clip(np.dot(xc, yc) / denom, -1.0, 1.0))


def _spearman(x, y):
    return _pearson(_average_ranks(x), _average_ranks(y))


def _partial_pearson(x, y, ctrl):
    # Residualize x and y linearly on ctrl (with intercept) within the same cross-section.
    cc = ctrl - ctrl.mean()
    c_var = float(np.dot(cc, cc))
    if not np.isfinite(c_var) or c_var <= 1e-12:
        return _pearson(x, y)
    xc = x - x.mean()
    yc = y - y.mean()
    rx = xc - (float(np.dot(xc, cc)) / c_var) * cc
    ry = yc - (float(np.dot(yc, cc)) / c_var) * cc
    return _pearson(rx, ry)


def _ic_summary(series, slice_days, valid_n, section_n, *, with_months=False):
    arr = np.asarray(series, dtype=float)
    ok = np.isfinite(arr)
    vals = arr[ok]
    n_tot = len(arr)
    n_val = int(ok.sum())
    n_counts = np.asarray(valid_n, dtype=float)
    s_counts = np.asarray(section_n, dtype=float)
    cov = n_counts / np.maximum(s_counts, 1.0)
    out = dict(
        total_days=n_tot,
        valid_days=n_val,
        skipped_days=n_tot - n_val,
        mean_n=float(n_counts.mean()) if n_tot else 0.0,
        min_n=int(n_counts.min()) if n_tot else 0,
        max_n=int(n_counts.max()) if n_tot else 0,
        mean_coverage=float(cov.mean()) if n_tot else 0.0,
    )
    if n_val == 0:
        out.update(mean=None, std=None, ir=None, hac95=[None, None], positive_days=0, positive_share=None)
        if with_months:
            out["months_mean"] = {}
        return out
    mean = float(vals.mean())
    std = float(vals.std(ddof=1)) if n_val >= 2 else None
    ci = [x / 242 for x in hac(vals.tolist())["hac95"]] if n_val >= 2 else [None, None]
    out.update(
        mean=mean,
        std=std,
        ir=float(mean / std) if (std is not None and std > 1e-12) else None,
        hac95=ci,
        positive_days=int((vals > 0).sum()),
        positive_share=float((vals > 0).mean()),
    )
    if with_months:
        months = np.array([d[:7] for d in slice_days])
        out["months_mean"] = {
            m: (float(arr[(months == m) & ok].mean()) if ((months == m) & ok).any() else None)
            for m in sorted(set(months))
        }
    return out


def state_correlations(frame, land, days, periods):
    """直接按日检验各状态在同日非头部、低活跃及低强度截面内的相关性（无模型外推）。"""
    eval_indices = list(range(1, len(days)))
    eval_days = [days[i] for i in eval_indices]
    n_days = len(eval_indices)
    sections = ("nonhead", "low_activity", "low_strength")
    signal_defs = [
        *((name, "state", 36 + j) for j, name in enumerate(STATE_NAMES)),
        ("D4b_score", "anchor", 0),
        ("F54_max", "anchor", None),
        ("known_state_count", "anchor", None),
    ]
    raw_store = {
        sec: {
            sig: {
                "spearman": np.full(n_days, np.nan),
                "spearman_bought_only": np.full(n_days, np.nan),
                "pearson": np.full(n_days, np.nan),
                "pearson_resid_d4b": np.full(n_days, np.nan),
                "n_valid": np.zeros(n_days, int),
                "n_section": np.zeros(n_days, int),
            }
            for sig, _, _ in signal_defs
        }
        for sec in sections
    }
    missing_spread = {
        sec: {
            name: {
                "finite_minus_missing_bp": np.full(n_days, np.nan),
                "n_finite": np.zeros(n_days, int),
                "n_missing": np.zeros(n_days, int),
            }
            for name in STATE_NAMES
        }
        for sec in sections
    }

    for pos, day_idx in enumerate(eval_indices):
        row = frame[day_idx]
        other = row["other"]
        feats = row["x"]
        y_all = land["net"][day_idx, other]
        bought_all = land["bought"][day_idx, other] & ~land["marked"][day_idx, other]
        d4b_all = feats[:, 0]
        f54_max_all = np.fmax(feats[:, 1], feats[:, 2])
        known_cnt_all = np.isfinite(feats[:, 36:47]).sum(axis=1).astype(float)
        sec_masks = {
            "nonhead": np.ones(len(other), bool),
            "low_activity": row["groups"]["low_activity"],
            "low_strength": row["groups"]["low_strength"],
        }
        for sec, smask in sec_masks.items():
            n_sec = int(smask.sum())
            y_sec = y_all[smask]
            b_sec = bought_all[smask]
            d4b_sec = d4b_all[smask]
            for sig, kind, col_idx in signal_defs:
                if kind == "state":
                    x_sec = feats[smask, col_idx]
                elif sig == "D4b_score":
                    x_sec = d4b_sec
                elif sig == "F54_max":
                    x_sec = f54_max_all[smask]
                else:
                    x_sec = known_cnt_all[smask]
                valid = np.isfinite(x_sec) & np.isfinite(y_sec)
                n_v = int(valid.sum())
                rec = raw_store[sec][sig]
                rec["n_valid"][pos] = n_v
                rec["n_section"][pos] = n_sec
                if n_v >= 5:
                    xv, yv = x_sec[valid], y_sec[valid]
                    rec["spearman"][pos] = _spearman(xv, yv)
                    rec["pearson"][pos] = _pearson(xv, yv)
                    if sig != "D4b_score":
                        rec["pearson_resid_d4b"][pos] = _partial_pearson(xv, yv, d4b_sec[valid])
                vb = valid & b_sec
                if int(vb.sum()) >= 5:
                    rec["spearman_bought_only"][pos] = _spearman(x_sec[vb], y_sec[vb])
            for j, name in enumerate(STATE_NAMES):
                x_sec = feats[smask, 36 + j]
                fin = np.isfinite(x_sec) & np.isfinite(y_sec)
                mis = (~np.isfinite(x_sec)) & np.isfinite(y_sec)
                nf, nm = int(fin.sum()), int(mis.sum())
                mrec = missing_spread[sec][name]
                mrec["n_finite"][pos] = nf
                mrec["n_missing"][pos] = nm
                if nf >= 1 and nm >= 1:
                    mrec["finite_minus_missing_bp"][pos] = float(y_sec[fin].mean() - y_sec[mis].mean())

    report = {
        "note": "全部可用日模型外直接截面相关检验；训练初段与模型评估段显式分列，训练日不计入模型外推。",
        "trade_states": list(TRADE_STATE_NAMES),
        "periods": {},
    }
    for pname, (p_start, p_end) in periods.items():
        # Convert calendar indices [p_start, p_end) to eval_indices offset (subtract 1)
        a, b = p_start - 1, p_end - 1
        p_days = eval_days[a:b]
        with_months = pname in ("all_307", "eval_248")
        sec_out = {}
        for sec in sections:
            sig_out = {}
            for sig, _, _ in signal_defs:
                rec = raw_store[sec][sig]
                nv = rec["n_valid"][a:b]
                ns = rec["n_section"][a:b]
                sig_out[sig] = dict(
                    spearman=_ic_summary(rec["spearman"][a:b], p_days, nv, ns, with_months=with_months),
                    spearman_bought_only=_ic_summary(rec["spearman_bought_only"][a:b], p_days, nv, ns, with_months=False),
                    pearson=_ic_summary(rec["pearson"][a:b], p_days, nv, ns, with_months=with_months),
                    pearson_resid_d4b=(
                        _ic_summary(rec["pearson_resid_d4b"][a:b], p_days, nv, ns, with_months=with_months)
                        if sig != "D4b_score" else None
                    ),
                )
            miss_out = {}
            for name in STATE_NAMES:
                mrec = missing_spread[sec][name]
                spread = mrec["finite_minus_missing_bp"][a:b]
                ok = np.isfinite(spread)
                vals = spread[ok]
                ci = [x / 242 for x in hac(vals.tolist())["hac95"]] if len(vals) >= 2 else [None, None]
                miss_out[name] = dict(
                    valid_days=int(ok.sum()),
                    total_days=len(spread),
                    mean_finite_n=float(mrec["n_finite"][a:b].mean()) if len(spread) else 0.0,
                    mean_missing_n=float(mrec["n_missing"][a:b].mean()) if len(spread) else 0.0,
                    mean_bp=float(vals.mean()) if len(vals) else None,
                    hac95_bp=ci,
                    positive_days=int((vals > 0).sum()) if len(vals) else 0,
                )
            sec_out[sec] = dict(signals=sig_out, finite_minus_missing=miss_out)
        report["periods"][pname] = dict(
            first=days[p_start], last=days[p_end - 1], sessions=p_end - p_start,
            sections=sec_out,
        )
    return report


def verify_legacy120_parity(comp120, ref_result, tol=1e-11):
    """核对独立120日复跑与原冻结 windowvalue/result.json 的6差、4覆盖及折签名一致性。"""
    checks = {"matched": True, "max_abs_diff": 0.0, "fold_sha_exact": True,
              "paired_diffs": {}, "coverages": {}, "mismatches": []}

    def cmp_float(label, got, exp):
        diff = abs(float(got) - float(exp))
        checks["max_abs_diff"] = max(checks["max_abs_diff"], diff)
        if diff > tol:
            checks["matched"] = False
            checks["mismatches"].append(dict(field=label, got=got, expected=exp, diff=diff))
        return diff

    def cmp_exact(label, got, exp):
        if got != exp:
            checks["matched"] = False
            checks["mismatches"].append(dict(field=label, got=got, expected=exp))

    for k, (got_f, ref_f) in enumerate(zip(comp120["folds"], ref_result["folds"], strict=True)):
        for fld, got_key, ref_key in (
            ("start", "start", "start"), ("end", "end", "end"),
            ("training_days", "training_days", "training_days"),
            ("mature_rows", "mature_rows", "mature_rows"),
            ("pending_excluded", "pending_excluded", "pending_excluded"),
            ("prediction_sha256", "legacy_prediction_sha256", "prediction_sha256"),
            ("fit_sha256", "legacy_fit_sha256", "fit_sha256"),
        ):
            if got_f[got_key] != ref_f[ref_key]:
                checks["fold_sha_exact"] = False
            cmp_exact(f"fold[{k}].{fld}", got_f[got_key], ref_f[ref_key])

    for pair in ("C-B", "B-A", "C-A", "A-D4b", "B-D4b", "C-D4b"):
        gp = comp120["paired"][pair]
        rp = ref_result["paired"][pair]
        d_mean = cmp_float(f"paired.{pair}.mean_bp", gp["mean_bp"], rp["mean_bp"])
        d_lo = cmp_float(f"paired.{pair}.hac95[0]", gp["hac95_bp"][0], rp["hac95_bp"][0])
        d_hi = cmp_float(f"paired.{pair}.hac95[1]", gp["hac95_bp"][1], rp["hac95_bp"][1])
        d_comb = cmp_float(f"paired.{pair}.combined.mean_bp", gp["combined"]["mean_bp"], rp["combined"]["mean_bp"])
        d_cf = cmp_float(
            f"counterfactual.{pair}",
            comp120["counterfactual_incomplete_zero_same_denominator"][pair],
            ref_result["counterfactual_incomplete_zero_same_denominator"][pair],
        )
        cmp_exact(f"paired.{pair}.positive_days", gp["positive_days"], rp["positive_days"])
        cmp_exact(f"paired.{pair}.changed.slots", gp["changed"]["slots"], rp["changed"]["slots"])
        cmp_exact(f"paired.{pair}.replaced.slots", gp["replaced"]["slots"], rp["replaced"]["slots"])
        for b_idx, (gb, rb) in enumerate(zip(gp["blocks_bp"], rp["blocks_bp"], strict=True)):
            cmp_float(f"paired.{pair}.blocks[{b_idx}]", gb, rb)
        for m, rm in rp["months_bp"].items():
            cmp_float(f"paired.{pair}.months[{m}]", gp["months_bp"][m], rm)
        for m, rom in rp["omit_month_bp"].items():
            cmp_float(f"paired.{pair}.omit_month[{m}]", gp["omit_month_bp"][m], rom)
        cmp_float(f"paired.{pair}.omit_one[0]", gp["omit_one_as_cash_bp"][0], rp["omit_one_as_cash_bp"][0])
        cmp_float(f"paired.{pair}.omit_one[1]", gp["omit_one_as_cash_bp"][1], rp["omit_one_as_cash_bp"][1])
        checks["paired_diffs"][pair] = dict(
            got_mean_bp=gp["mean_bp"], ref_mean_bp=rp["mean_bp"],
            max_diff=max(d_mean, d_lo, d_hi, d_comb, d_cf),
        )

    for arm in LEGACY_NAMES:
        gt = comp120["arms"][arm]["tail"]["total"]
        rt = ref_result["tail"][arm]["total"]
        g5 = comp120["arms"][arm]["combined"]
        r5 = ref_result["top5"][arm]
        cmp_exact(f"coverage.{arm}.tail.slots", gt["slots"], rt["slots"])
        cmp_exact(f"coverage.{arm}.tail.distinct", gt["distinct"], rt["distinct"])
        cmp_exact(f"coverage.{arm}.top5.slots", g5["slots"], r5["slots"])
        cmp_exact(f"coverage.{arm}.top5.distinct", g5["distinct"], r5["distinct"])
        cmp_float(f"coverage.{arm}.tail.mean_bp", gt["mean_bp"], rt["mean_bp"])
        cmp_float(f"coverage.{arm}.top5.mean_bp", g5["mean_bp"], r5["mean_bp"])
        checks["coverages"][arm] = dict(
            tail_slots=gt["slots"], tail_distinct=gt["distinct"],
            top5_slots=g5["slots"], top5_distinct=g5["distinct"],
        )

    cmp_exact("head.slots", comp120["head"]["slots"], ref_result["head"]["slots"])
    cmp_exact("head.distinct", comp120["head"]["distinct"], ref_result["head"]["distinct"])
    cmp_exact("eligible.slots", comp120["eligible"]["slots"], ref_result["eligible"]["slots"])
    cmp_exact("eligible.distinct", comp120["eligible"]["distinct"], ref_result["eligible"]["distinct"])
    return checks


def selftest():
    # 1. Delayed exit, pending exclusion, terminal mark
    x = np.array([[10., np.nan, 10.], [10., 10., 10.], [10., 10., 10.]])
    b = np.array([[np.nan, 10., 11.], [9., np.nan, 10.], [11., 12., 10.]])
    m = np.full_like(x, 9.)
    a = outcomes(x[:2], b[:2], m[:2], final=False)
    require(a["net"][0, 1] == 0 and np.isnan(a["net"][1, 1]) and a["matured"][0, 0] == 1 and
            a["matured"][1, 1] == 2 and abs(a["net"][0, 0] + 1006.8) < 1.e-7, "delayed exit")
    marked = outcomes(x[:2], b[:2], m[:2], final=True)
    require(marked["marked"][1, 1] and abs(marked["net"][1, 1] + 1006.8) < 1.e-7, "terminal mark")

    # 2. Missing handling, valid zero, and exact arm T column isolation
    rng = np.random.default_rng(20261221)
    z = rng.normal(size=(120, 47))
    z[:, 0], z[:, 1], z[:, 2] = np.arange(120, dtype=float), np.nan, 1.
    z[0, 2] = 0.
    y = z[:, 0] * 0.5 + z[:, 40] * 1.2 + rng.normal(scale=0.1, size=120)
    models = fit(z[:60], y[:60])
    require(models[0][1] == 0 and 0 < models[0][2] < 1, "missing and valid zero")
    require(len(models[2]["A"]) == 25 and len(models[2]["B"]) == 36 and
            len(models[2]["T"]) == 39 and len(models[2]["C"]) == 47, "arm widths")

    # Perturbing non-trade recovered states (e.g., F87 at col 36, F94 at col 43) must NOT alter T or B
    z_pert = z.copy()
    z_pert[:, 36] += rng.normal(scale=10.0, size=120)
    z_pert[:, 43] += rng.normal(scale=10.0, size=120)
    models_pert = fit(z_pert[:60], y[:60])
    require(np.allclose(models[2]["T"], models_pert[2]["T"], atol=0, rtol=0) and
            np.allclose(models[2]["B"], models_pert[2]["B"], atol=0, rtol=0) and
            not np.allclose(models[2]["C"], models_pert[2]["C"]), "arm T isolation")

    # 3. Future feature isolation
    row = dict(width=3, x=z[60:70].copy(), other=np.arange(5, 15), head=np.arange(5))
    before = select(row, models)
    z[70:] = 1e6
    after = select(row, models)
    require(all(np.array_equal(before[k], after[k]) for k in NAMES), "future feature isolation")

    # 4. Exact midrank Spearman & partial Pearson
    u = np.array([1.0, 2.0, 2.0, 4.0, 5.0])
    v = np.array([10.0, 20.0, 30.0, 40.0, 50.0])
    require(np.allclose(_average_ranks(u), [1.0, 2.5, 2.5, 4.0, 5.0]), "midrank ties")
    require(abs(_spearman(u, v) - 0.9746794344808963) < 1e-12, "spearman exact")
    require(np.isnan(_partial_pearson(v + 3.0 * u, 2.0 * u, u)), "collinear partial pearson nan")
    a_orth = np.array([1.0, -1.0, 1.0, -1.0, 0.0])
    b_orth = np.array([1.0, 1.0, -1.0, -1.0, 0.0])
    c_ctrl = np.array([0.0, 0.0, 0.0, 0.0, 5.0])
    require(abs(_partial_pearson(a_orth + 3.0 * c_ctrl, b_orth + 2.0 * c_ctrl, c_ctrl)) < 1e-12,
            "partial pearson zero")


def evaluate_slice(work, folder, *, tail=None, source_file=None, out_prefix="comparison", initial=60, step=20):
    days, _ = axes(work, tail=tail)
    selftest()
    frame, picks, folds = forecast(folder, days, initial=initial, step=step)
    write(folder / f"fits-{out_prefix}.json", dict(folds=folds))
    land = labels(folder, days, final=True)
    block_ranges = []
    pos = 0
    for f in folds:
        block_ranges.append((pos, pos + f["eval_days"]))
        pos += f["eval_days"]
    full = describe_slice(frame, picks, land, days, initial, len(days), block_ranges=block_ranges)
    full.update(
        folds=folds,
        arm_columns={k: list(v) for k, v in ARM_COLS.items()},
        trade_states=list(TRADE_STATE_NAMES),
        state_names=list(STATE_NAMES),
        source_sha256=signed(folder / source_file) if source_file else None,
    )
    if tail is None:
        # Full 308-day run: add explicit splits for old last 60 days (2025-07-09..2025-09-30) and remaining 188 days
        old_start = len(days) - 60
        require(days[old_start] == "2025-07-09" and days[-1] == "2025-09-30", "old last 60 alignment")
        other_blocks = [(a, b) for a, b in block_ranges if b <= old_start - initial]
        # Note: fold cut boundaries relative to eval_start=60 may not align with old_start=248 (188 = 9*20 + 8).
        # Compute clean daily slices without forcing misaligned block boundaries.
        full["subperiods"] = {
            "other_188": describe_slice(frame, picks, land, days, initial, old_start),
            "old_last60": describe_slice(frame, picks, land, days, old_start, len(days)),
        }
        # Ensure all days 1..307 have decisions populated (day 1..59 already populated during fold 0!)
        for i in range(1, len(days)):
            if i not in frame:
                frame[i] = decisions(load_day(folder, days[i], "features"), prior_info(folder, days[i - 1]))
        periods = {
            "all_307": (1, len(days)),
            "train_init_59": (1, initial),
            "eval_248": (initial, len(days)),
            "other_188": (initial, old_start),
            "old_last60": (old_start, len(days)),
        }
        d4b_all = {
            pname: describe_d4b_slice(frame, land, days, p_start, p_end)
            for pname, (p_start, p_end) in periods.items()
        }
        full["d4b_all_evaluable"] = d4b_all
        corr = state_correlations(frame, land, days, periods)
        write(folder / f"correlations-{out_prefix}.json", corr)
        full["correlations_file"] = f"correlations-{out_prefix}.json"
        full["correlations_sha256"] = signed(folder / f"correlations-{out_prefix}.json")
    write(folder / f"{out_prefix}.json", full)
    return full


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--mode", choices=("whole", "legacy120", "both"), default="both")
    parser.add_argument("--source-308", type=str, default="source-308.json")
    parser.add_argument("--source-120", type=str, default="source-308.json")
    parser.add_argument("--ref-120", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.mode in ("whole", "both"):
        evaluate_slice(args.work, args.folder, tail=None, source_file=args.source_308, out_prefix="comparison-308")
    if args.mode in ("legacy120", "both"):
        comp120 = evaluate_slice(args.work, args.folder, tail=120, source_file=args.source_120, out_prefix="comparison-120")
        if args.ref_120 is not None:
            ref = json.loads(args.ref_120.read_bytes())
            parity = verify_legacy120_parity(comp120, ref)
            write(args.folder / "parity-120.json", parity)
            require(parity["matched"], f"120-day parity mismatch: {parity['mismatches'][:3]}")


if __name__ == "__main__":
    main()
