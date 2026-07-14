"""GB weak-supervision order-level probability model.

Paper source: Goudarzi & Bazzana (2023), Sections 2.2, 2.3, 4 and Table 8.
A-share adaptation: AMF labels are unavailable, so the model uses explicit
positive seeds from EE/SRuns and conservative human-like negative seeds.
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

from ..data import DEFAULT_PRICE_SCALE


FEATURES = [
    "life_s",
    "bbo_diff_ticks",
    "depth_rank",
    "qty_scaled",
    "fill_ratio",
    "is_taker",
    "is_round_price",
    "side",
    "ord_type",
    "end_state",
    "tod_bucket",
]


class GBMethod:
    name = "m6_gb"

    def __init__(self, params: dict) -> None:
        self.enabled = bool(params.get("enabled", True))
        self.random_state = int(params["random_state"])
        self.max_leaf_nodes = int(params["max_leaf_nodes"])
        self.positive_run_min_len = int(params["positive_run_min_len"])
        self.negative_life_s = float(params["negative_life_s"])
        self.winsor_quantile = float(params["winsor_quantile"])
        self.probability_shrinkage = float(params.get("probability_shrinkage", 0.65))
        self.last_rules_: pd.DataFrame = pd.DataFrame()
        self.last_eval_: pd.DataFrame = pd.DataFrame()

    def order_flags(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None = None) -> pd.DataFrame:
        if life.empty or not self.enabled:
            return pd.DataFrame(columns=["order_id", "score_gb", "gb_seed_label"])
        seeds = make_seed_labels(life, self.negative_life_s)
        out = life[["order_id"]].copy()
        out["gb_seed_label"] = seeds["gb_seed_label"].to_numpy()
        out["score_gb"] = np.nan
        return out

    def stock_metrics(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None, bars: pd.DataFrame | None) -> pd.DataFrame:
        if life.empty:
            return pd.DataFrame()
        if {"score_gb", "gb_seed_label"}.issubset(life.columns):
            merged = life.copy()
        else:
            flags = self.order_flags(ev, life, book)
            merged = life.merge(flags, on="order_id", how="left")
        amount = merged["submit_qty"].astype(float) * merged["submit_price_tick"].astype(float) / float(DEFAULT_PRICE_SCALE)
        row = {
            "code": str(merged["code"].iloc[0]),
            "date": str(pd.to_datetime(merged["submit_ts"]).dt.date.iloc[0]),
            "gb__sum_p": float(merged.get("score_gb", pd.Series(0, index=merged.index)).fillna(0).sum()),
            "gb__sum_p_amount": float((merged.get("score_gb", pd.Series(0, index=merged.index)).fillna(0) * amount).sum()),
            "gb__seed_pos": int((merged["gb_seed_label"] == 1).sum()),
            "gb__seed_neg": int((merged["gb_seed_label"] == 0).sum()),
        }
        if not self.last_eval_.empty:
            row.update(self.last_eval_.iloc[0].to_dict())
        return pd.DataFrame([row])


def make_seed_labels(life: pd.DataFrame, negative_life_s: float) -> pd.DataFrame:
    seeds = pd.DataFrame({"order_id": life["order_id"], "gb_seed_label": -1}, index=life.index)
    pos_cols = [c for c in ["flag_ee_step1", "flag_ccp_sruns"] if c in life.columns]
    if pos_cols:
        pos = life[pos_cols].fillna(False).any(axis=1)
    else:
        pos = pd.Series(False, index=life.index)
    neg = (
        life["life_s"].astype(float).ge(float(negative_life_s))
        & life["end_state"].astype(str).isin(["filled", "expired_eod"])
        & life["qty_scaled"].astype(float).le(1.0)
        & ~pos
    )
    seeds.loc[pos, "gb_seed_label"] = 1
    seeds.loc[neg, "gb_seed_label"] = 0
    return seeds


def _feature_frame(life: pd.DataFrame, winsor_quantile: float) -> pd.DataFrame:
    out = life[FEATURES].copy()
    numeric = ["life_s", "bbo_diff_ticks", "depth_rank", "qty_scaled", "fill_ratio"]
    for col in numeric:
        out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0.0).astype(float)
        cap = out[col].quantile(winsor_quantile)
        out[col] = out[col].clip(upper=cap)
    for col in ["is_taker", "is_round_price"]:
        out[col] = out[col].fillna(False).astype(bool).astype(str)
    for col in ["side", "ord_type", "end_state", "tod_bucket"]:
        out[col] = out[col].fillna("").astype(str)
    return out


def train_global_gb(life: pd.DataFrame, params: dict) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if life.empty:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    random_state = int(params["random_state"])
    max_leaf_nodes = int(params["max_leaf_nodes"])
    winsor_quantile = float(params["winsor_quantile"])
    probability_shrinkage = float(params.get("probability_shrinkage", 0.65))
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder
    from sklearn.tree import DecisionTreeRegressor, export_text

    model_df = _feature_frame(life, winsor_quantile)
    numeric = ["life_s", "bbo_diff_ticks", "depth_rank", "qty_scaled", "fill_ratio"]
    categorical = ["is_taker", "is_round_price", "side", "ord_type", "end_state", "tod_bucket"]
    trainable = life["gb_seed_label"].isin([0, 1])
    dates = sorted(str(x) for x in life.loc[trainable, "date"].dropna().unique())
    if len(dates) >= 2:
        valid_dates = set(dates[-max(1, len(dates) // 5):])
        train_mask = trainable & ~life["date"].astype(str).isin(valid_dates)
        valid_mask = trainable & life["date"].astype(str).isin(valid_dates)
    else:
        train_mask = trainable
        valid_mask = pd.Series(False, index=life.index)
    if life.loc[train_mask, "gb_seed_label"].nunique() < 2:
        train_mask = trainable
        valid_mask = pd.Series(False, index=life.index)
    pre = ColumnTransformer([("num", "passthrough", numeric), ("cat", OneHotEncoder(handle_unknown="ignore"), categorical)])
    min_samples_leaf = max(5, min(20, int(train_mask.sum()) // 10))
    clf = HistGradientBoostingClassifier(random_state=random_state, max_leaf_nodes=31, min_samples_leaf=min_samples_leaf)
    pipe = Pipeline([("pre", pre), ("clf", clf)])
    pipe.fit(model_df.loc[train_mask, numeric + categorical], life.loc[train_mask, "gb_seed_label"].astype(int))
    raw_scores = pipe.predict_proba(model_df[numeric + categorical])[:, 1]
    seed_prior = float(life.loc[train_mask, "gb_seed_label"].astype(int).mean())
    scores = seed_prior + probability_shrinkage * (raw_scores - seed_prior)
    scores = np.clip(scores, 0.0, 1.0)
    scored = life[["code", "date", "order_id"]].copy()
    scored["score_gb"] = scores
    eval_rows = []
    for label, mask in [("train", train_mask), ("oos", valid_mask)]:
        if not mask.any():
            continue
        pred = pd.Series(scores, index=life.index).loc[mask].ge(0.5).astype(int)
        y = life.loc[mask, "gb_seed_label"].astype(int)
        tp = int(((pred == 1) & (y == 1)).sum())
        tn = int(((pred == 0) & (y == 0)).sum())
        pp = int((pred == 1).sum())
        nn = int((pred == 0).sum())
        eval_rows.append(
            {
                "split": label,
                "gb__seed_ppv": tp / max(pp, 1),
                "gb__seed_npv": tn / max(nn, 1),
                "gb__seed_rows": int(mask.sum()),
                "gb__seed_pos": int((y == 1).sum()),
                "gb__seed_neg": int((y == 0).sum()),
                "gb__mean_score": float(pd.Series(scores, index=life.index).loc[mask].mean()),
            }
        )
    encoded = pre.fit_transform(model_df[numeric + categorical])
    tree = DecisionTreeRegressor(max_leaf_nodes=max_leaf_nodes, random_state=random_state)
    tree.fit(encoded, scores)
    feature_names = numeric + list(pre.named_transformers_["cat"].get_feature_names_out(categorical))
    safe_names = [name.replace(" ", "_").replace("<", "lt").replace(">", "gt") for name in feature_names]
    name_map = dict(zip(safe_names, feature_names, strict=False))
    rules = pd.DataFrame(
        [{"rule": line, "feature_hint": _rule_feature_hint(line, safe_names, name_map), "mean_score": float(np.mean(scores))} for line in export_text(tree, feature_names=safe_names).splitlines() if line.strip()]
    )
    grayzone = build_grayzone_diagnostics(life, scores)
    return scored, pd.DataFrame(eval_rows), rules, grayzone


def build_grayzone_diagnostics(life: pd.DataFrame, scores: np.ndarray) -> pd.DataFrame:
    if life.empty:
        return pd.DataFrame()
    df = life.copy()
    df["score_gb"] = pd.Series(scores, index=life.index).astype(float)
    gray = df[df["gb_seed_label"].fillna(-1).astype(int).eq(-1)].copy()
    if gray.empty:
        gray = df.copy()
    rows: list[dict[str, object]] = []
    for q, value in gray["score_gb"].quantile([0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99]).items():
        rows.append({"diagnostic": "gray_quantile", "bucket": f"q{q:.2f}", "score_gb": float(value), "n_orders": int(len(gray))})
    binned = gray.copy()
    try:
        binned["score_bin"] = pd.qcut(binned["score_gb"], q=10, duplicates="drop")
    except ValueError:
        binned["score_bin"] = pd.cut(binned["score_gb"], bins=1)
    cancel_state = binned["end_state"].astype(str).isin(["cancelled", "partial_cancelled"])
    binned["_is_cancel"] = cancel_state.astype(float)
    binned["_abs_bbo_diff_ticks"] = binned["bbo_diff_ticks"].astype(float).abs()
    for interval, part in binned.groupby("score_bin", observed=True):
        rows.append(
            {
                "diagnostic": "gray_calibration_bin",
                "bucket": str(interval),
                "score_gb": float(part["score_gb"].mean()),
                "n_orders": int(len(part)),
                "cancel_rate": float(part["_is_cancel"].mean()),
                "life_s_median": float(part["life_s"].astype(float).median()),
                "abs_bbo_diff_ticks_mean": float(part["_abs_bbo_diff_ticks"].mean()),
            }
        )
    return pd.DataFrame(rows)


def _rule_feature_hint(line: str, safe_names: list[str], name_map: dict[str, str]) -> str:
    hits = [name_map[name] for name in safe_names if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", line)]
    return ", ".join(dict.fromkeys(hits))
