"""同折切分与训练。输入必须已在源端按开发期裁剪。"""

from hashlib import sha256

import lightgbm as lgb
import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DEV_MIN_DATE,
    validate_iso_date,
)
from research.t0_modular.contracts import (
    MINUTE_NS,
    OOF_START_DATE,
    OPENING_ANCHOR_SLOT_V5_NS,
    BoardId,
    Side,
)
from research.t0_modular.m2_pure_prediction import fit_group_weighted_ridge_multi
from research.t0_wave3_synth.split_regime_lgbm import _make_lgb_params
from research.t0_wave4_joint_oof.decay_curve_engine import (
    _compute_core_med_sd_f32,
    _standardize_matrix_inplace_f32,
)

KEY = ["date", "exchange", "code", "decision_ns", "event_id", "side"]
CLOCK = ["source_received_ns", "feature_available_ns"]
TARGETS = ["absolute_bp", "relative_bp"]
OPEN_NS = (9 * 60 + 35) * MINUTE_NS


def folds(days):
    """返回左闭右开的训练、校准、预测边界。日历独立于有无订单。"""
    calendar = [validate_iso_date(d) for d in days]
    if (
        calendar != sorted(set(calendar))
        or not 117 < len(calendar) <= 425
        or calendar[0] < DEV_MIN_DATE
        or calendar[-1] > DEV_MAX_DATE
        or calendar[117] != OOF_START_DATE
    ):
        raise ValueError("开发期日历或首个折外日不符")
    for t in range(117, len(calendar), 22):
        yield t - 117, t - 30, t, min(t + 22, len(calendar))


def _feature_rows(columns, positions):
    """按窄表中的原始位置取行，列连续布局保持训练统计与预测的归约顺序。"""
    selected = np.empty((len(positions), len(columns)), dtype=np.float32, order="F")
    for j, column in enumerate(columns):
        selected[:, j] = column[positions]
    return selected


def _predict(core, val, test, columns, threads, meter, board):
    """共享特征、分箱与归一化目标。校准仅估计标准化预测的加性偏差。"""
    if meter:
        meter.mark("prepare", board=board)
    xc, xv, xt = (_feature_rows(columns, part.index.to_numpy()) for part in (core, val, test))
    med, sd = _compute_core_med_sd_f32(xc)
    for x in (xc, xv, xt):
        _standardize_matrix_inplace_f32(x, med, sd)

    def normalized(part):
        return part[TARGETS].to_numpy(dtype=float) / part.sigma_bp.to_numpy(dtype=float)[:, None]

    yc, yv = normalized(core), normalized(val)
    if meter:
        meter.mark("ridge_fit", board=board)
    ridge = fit_group_weighted_ridge_multi(xc, yc, alpha_base=40.0)
    params = _make_lgb_params(num_threads=threads, n_samples=len(core), max_bin_override=63)
    if meter:
        meter.mark("bin", board=board, lightgbm_threads=params["num_threads"])
    data = lgb.Dataset(xc, label=yc[:, 0], params=params, free_raw_data=False).construct()
    result, offsets = {}, {}

    def calibrated(j, arm, pv, pt):
        name = f"{arm}_{TARGETS[j]}"
        offsets[name] = float(np.mean(yv[:, j] - pv))
        result[name] = (pt + offsets[name]) * test.sigma_bp.to_numpy(dtype=float)
        if not np.isfinite(result[name]).all():
            raise ValueError("预测出现非有限值")

    for j in range(len(TARGETS)):
        if meter:
            meter.mark("ridge_predict", board=board, target=TARGETS[j])
        rc, rv, rt = (ridge[j].predict(x) for x in (xc, xv, xt))
        calibrated(j, "R", rv, rt)
        for arm, label in (("T", yc[:, j]), ("TR", yc[:, j] - rc)):
            if meter:
                meter.mark(
                    "tree_fit",
                    board=board,
                    target=TARGETS[j],
                    arm=arm,
                    lightgbm_threads=params["num_threads"],
                )
            data.set_label(np.ascontiguousarray(label))
            tree = lgb.train(params, data, num_boost_round=60)
            if meter:
                meter.mark(
                    "tree_predict", board=board, target=TARGETS[j], arm=arm, lightgbm_threads=threads
                )
            pv, pt = (tree.predict(x, num_threads=threads) for x in (xv, xt))
            if arm == "TR":
                pv, pt = rv + 0.5 * pv, rt + 0.5 * pt
            calibrated(j, arm, pv, pt)
    return result, {"params": params, "offsets": offsets, "rounds": 60, "alpha": 40, "tree_weight": 0.5}


def clock_proven(frame):
    received, available = frame.source_received_ns, frame.feature_available_ns
    return (received.gt(0) & received.le(available) & available.le(frame.decision_ns)).fillna(False)


def _check_panel(frame, days, features, diagnostic):
    if (
        not features
        or len(set(features)) != len(features)
        or any(not c.startswith("x_") for c in features)
        or not frame.columns.is_unique
    ):
        raise ValueError("仅接收显式事前特征清单")
    if (
        frame[KEY + ["board"]].isna().any().any()
        or frame.duplicated(KEY).any()
        or not frame.date.isin(days).all()
        or not frame.side.isin(list(Side)).all()
        or not frame.event_id.astype(str).str.strip().ne("").all()
    ):
        raise ValueError("事件键重复或越界")
    for c in CLOCK + ["decision_ns", "board"]:
        if not pd.api.types.is_integer_dtype(frame[c]):
            raise ValueError("时钟与板块需整数")
    prefixes = ("60", "688", ("000", "001", "002", "003"), ("300", "301", "302"))
    for b, part in frame[["board", "exchange", "code"]].groupby("board"):
        if (
            not part.exchange.eq(BoardId(b).exchange).all()
            or not part.code.str.fullmatch("[0-9]{6}").all()
            or not part.code.str.startswith(prefixes[b]).all()
        ):
            raise ValueError("交易所或板块错配")
    t = frame.decision_ns
    in_session = t.between(570 * MINUTE_NS, 690 * MINUTE_NS) | t.between(780 * MINUTE_NS, 897 * MINUTE_NS)
    if (
        not in_session.all()
        or (frame.event_id.eq("open") & t.ne(OPEN_NS)).any()
        or (frame.event_id.eq("open_093505") & t.ne(OPENING_ANCHOR_SLOT_V5_NS)).any()
        or (frame.source_received_ns > t).any()
        or (
            frame.feature_available_ns.gt(0) & (frame.source_received_ns > frame.feature_available_ns)
        ).any()
        or (frame.feature_available_ns > t).any()
    ):
        raise ValueError("时钟越界或未来特征")
    columns = []
    finite = np.zeros(len(frame), dtype=bool)
    infinite = np.zeros(len(frame), dtype=bool)
    for name in features:
        series = frame[name]
        column = (
            series.to_numpy(dtype=np.float64, na_value=np.nan)
            if isinstance(series.dtype, pd.api.extensions.ExtensionDtype)
            else series.to_numpy(copy=False)
        )
        columns.append(column)
        finite |= np.isfinite(column)
        infinite |= np.isinf(column)
    valid = (
        (frame[CLOCK].isna().all(axis=1) if diagnostic else clock_proven(frame))
        & np.isfinite(frame.sigma_bp)
        & frame.sigma_bp.gt(0)
        & finite
        & ~infinite
    ).fillna(False)
    return valid.to_numpy(dtype=bool), columns


def _history(part, start, end, calendar):
    hist = part.loc[part.date.ge(start) & part.date.lt(end) & part.valid]
    mature = hist.mature_date.astype("string")
    if (mature.notna() & ~mature.isin(calendar)).any() or (mature < hist.date).any():
        raise ValueError("标签成熟日越界")
    eligible = hist.loc[mature.lt(end)]
    eligible = eligible.loc[np.isfinite(eligible[TARGETS]).fillna(False).all(axis=1)]
    info = {"n": len(eligible), "purged": len(hist) - len(eligible)}
    used = eligible[KEY + ["mature_date", "sigma_bp"] + TARGETS]
    info["sample_sha256"] = sha256(
        pd.util.hash_pandas_object(used, index=False).values.tobytes()
    ).hexdigest()
    if len(eligible):
        info.update(
            first=eligible.date.min(), last=eligible.date.max(), mature_max=eligible.mature_date.max()
        )
        if "mature_ns" in eligible:
            latest = eligible.loc[eligible.mature_date.eq(info["mature_max"]), "mature_ns"].max()
            info["mature_ns"] = int(latest) if pd.notna(latest) else None
            info["label_start_ns"] = int(eligible.label_start_ns.min())
            info["label_end_ns"] = int(eligible.label_end_ns.max())
    return eligible, info


def compare_fold(days, fold_id, frame, features, *, source_sha256, threads=1, diagnostic=False, meter=None):
    """接收一折的事前行及历史已实现双目标，返回长表与分层审计。"""
    calendar = list(days)
    windows = list(folds(calendar))
    if (
        type(fold_id) is not int
        or not 0 <= fold_id < len(windows)
        or type(threads) is not int
        or not 1 <= threads <= 16
    ):
        raise ValueError("折号或线程预算无效")
    if len(source_sha256) != 64 or any(c not in "0123456789abcdef" for c in source_sha256):
        raise ValueError("缺少来源摘要")
    a, b, c, d = windows[fold_id]
    features = list(features)
    valid, columns = _check_panel(frame, calendar[a:d], features, diagnostic)
    fields = KEY + CLOCK + ["board", "sigma_bp", "mature_date"] + TARGETS
    if "mature_ns" in frame:
        fields += ["mature_ns", "label_start_ns", "label_end_ns"]
    # 保留原始行号，排序、分组和标签成熟筛选均不搬移特征矩阵。
    panel = frame[fields].reset_index(drop=True)
    panel["valid"] = valid
    panel["morning"] = panel.event_id.where(panel.event_id.isin(["open", "open_093505"]), "intraday")
    panel = panel.sort_values(KEY)
    signature = sha256("\0".join(features).encode()).hexdigest()
    outputs, audits = [], []
    with threadpool_limits(limits=threads):
        for (morning, exchange, board, side), part in panel.groupby(
            ["morning", "exchange", "board", "side"], sort=False
        ):
            test = part.loc[part.date.ge(calendar[c])]
            if test.empty:
                continue
            if meter:
                meter.mark("history", board=int(board))
            core, train_meta = _history(part, calendar[a], calendar[b], calendar)
            val, val_meta = _history(part, calendar[b], calendar[c], calendar)
            live = test.loc[test.valid]
            meta = {
                "fold": fold_id,
                "dates": [calendar[i] for i in (a, b, c, d - 1)],
                "exchange": exchange,
                "board": int(board),
                "side": side,
                "morning": morning != "intraday",
                "anchor": morning,
                "diagnostic": diagnostic,
                "feature_sha256": signature,
                "source_sha256": source_sha256,
                "core": train_meta,
                "val": val_meta,
                "intents": len(test),
                "valid": len(live),
            }
            scores = {}
            if len(core) >= 5 and len(val) and len(live):
                scores, model_meta = _predict(core, val, live, columns, threads, meter, int(board))
                meta.update(model_meta)
            if meter:
                meter.mark("predictions", board=int(board))
            audits.append(meta)
            base = test[KEY + CLOCK + ["board"]].assign(
                test_start=calendar[c], fold=fold_id, feature_sha256=signature, source_sha256=source_sha256
            )
            for target in TARGETS:
                for arm in ("R", "T", "TR"):
                    name = f"{arm}_{target}"
                    pred = base.assign(model_id=name, score_bp=np.nan, status="missing_evidence")
                    if scores:
                        pred.loc[live.index, "score_bp"] = scores[name]
                        pred.loc[live.index, "status"] = "diagnostic" if diagnostic else "ok"
                    else:
                        pred.loc[live.index, "status"] = "insufficient_history"
                    outputs.append(pred)
    if not outputs:
        raise ValueError("本折无预测事件")
    return pd.concat(outputs, ignore_index=True), audits


LEGACY = {"B": "ref_d4b_b0_frozen", "D": "ref_d4b_d_aware_frozen"}


def align_frozen(predictions, *, legacy=None, verified=None):
    """历史分数保留原单位。完整证据按事件匹配，简键只作早盘诊断。"""
    if legacy is not None and verified is not None:
        raise ValueError("逐事件凭证和诊断映射应分开比较")
    join = KEY + ["fold", "test_start", "model_id"]
    expected = {f"{arm}_{target}" for target in TARGETS for arm in ("R", "T", "TR")}
    if (
        set(predictions.model_id) != expected
        or predictions.duplicated(KEY + ["model_id"]).any()
        or len(predictions) != len(expected) * len(predictions.drop_duplicates(KEY))
    ):
        raise ValueError("新模型事件覆盖不一致")
    events = predictions.loc[
        predictions.model_id.eq("R_absolute_bp"), KEY + ["fold", "test_start", "board", "status"]
    ]
    refs = pd.concat([events.assign(model_id=a) for a in LEGACY], ignore_index=True)
    refs = refs.rename(columns={"status": "new_status"}).assign(score_bp=np.nan)
    if verified is not None:
        proof = verified[join + CLOCK + ["score", "source_sha256", "mature_max"]]
        if (
            proof.duplicated(join).any()
            or proof[join].isna().any().any()
            or any(not pd.api.types.is_integer_dtype(proof[k]) for k in CLOCK + ["decision_ns", "fold"])
        ):
            raise ValueError("冻结分数证据键或时钟不合法")
        proof = proof.astype({c: "Int64" for c in CLOCK})
        refs = refs.merge(proof, on=join, how="outer", validate="1:1", indicator=True)
        if refs["_merge"].eq("right_only").any():
            raise ValueError("冻结分数错折或错槽")
        for day in proof.mature_max.dropna().unique():
            validate_iso_date(day)
        ok = (
            np.isfinite(refs.score)
            & refs.source_sha256.astype("string").str.fullmatch("[a-f0-9]{64}")
            & clock_proven(refs)
            & refs.mature_max.astype("string").lt(refs.test_start)
        )
        refs["status"] = np.where(ok.fillna(False), "ok", "missing_evidence")
        refs = refs.drop(columns="_merge")
    else:
        refs["score"] = np.nan
        morning = (
            refs.exchange.eq("XSHE")
            & refs.side.eq("buy")
            & refs.event_id.eq("open")
            & refs.decision_ns.eq(OPEN_NS)
        )
        for arm, key in LEGACY.items():
            mapping = (legacy or {}).get(key, {})
            mask = morning & refs.model_id.eq(arm)
            refs.loc[mask, "score"] = [
                mapping.get(k, np.nan)
                for k in refs.loc[mask, ["date", "code"]].itertuples(index=False, name=None)
            ]
        refs["status"] = np.where(np.isfinite(refs.score), "diagnostic", "missing_evidence")
    available = refs.status.eq("ok")
    common = available & refs.new_status.eq("ok")
    counts = {a: int((available & refs.model_id.eq(a)).sum()) for a in LEGACY}
    counts.update(intents=len(events), paired=int(refs.loc[common].duplicated(KEY).sum()))
    return refs, counts
