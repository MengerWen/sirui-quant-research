"""完整样本的逐日分数中性化及已验收分组序列的分半汇总。"""
from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.linalg import lstsq

from .anchors.rqdata_fetch import _atomic_write_parquet, _sha256_file
from .durable_control import durable_json
from .formal_sse_calibration_records import cleaned
from .ml.open5m_330_evaluation import average_rank
from .signal_horizon import (EXIT_TIMES, GROUP_TIMES, eligible_panel, evaluate_day,
                             opening_stock_features, stock_daily_features, summarize_daily)
from .signal_horizon_study import _checked_identity

CONTROLS = ("previous_cap", "previous_return", "opening_gap", "opening_fraction")
HALVES = ("2025-10..2026-02", "2026-03..2026-06")
Q = (.05, .1, .2)


def percentile_rank(values) -> np.ndarray:
    array = np.asarray(values, dtype=float)
    if not len(array) or not np.isfinite(array).all():
        raise ValueError("nonempty finite values required for percentile ranks")
    return average_rank(array) / len(array) - .5


def neutralize_day(priced: pd.DataFrame, features: pd.DataFrame, *,
                   industries: pd.DataFrame | None = None,
                   categories: tuple[str, ...] = ()) -> tuple[pd.DataFrame, pd.DataFrame, np.ndarray, dict]:
    if priced["date"].nunique() != 1:
        raise ValueError("neutralize_day requires one trading date")
    work = priced.merge(features, on=["date", "code"], how="left", validate="one_to_one")
    work["opening_fraction"] = work["opening_turnover"] / work["adv20"]
    valid = np.isfinite(work[list(CONTROLS)].to_numpy(dtype=float)).all(axis=1)
    if not work["code"].str.match(r"^(00|30)\d{4}$").all():
        raise ValueError("unknown SZSE board")
    if industries is not None:
        work = work.merge(industries[["date", "code", "industry"]], on=["date", "code"],
                          how="left", validate="one_to_one")
        valid &= work["industry"].notna() & work["industry"].astype(str).ne("")
    diagnostic = dict(date=str(priced["date"].iloc[0]), priced_rows=len(work),
                      missing_features=int((~valid).sum()))
    work = work.loc[valid].sort_values("code").reset_index(drop=True)
    if len(work) < 2:
        raise ValueError("insufficient complete-case stocks")
    design = pd.DataFrame({"intercept": np.ones(len(work))})
    for name in CONTROLS:
        design[name] = percentile_rank(work[name])
    design["growth_board"] = work["code"].str.startswith("30").astype(float)
    if industries is not None:
        if not categories or not set(work["industry"]).issubset(categories):
            raise ValueError("fixed industry categories must cover the N1b universe")
        for name in categories[1:]:
            design["industry_" + name] = work["industry"].eq(name).astype(float)
    y = percentile_rank(work["score"])
    matrix = design.to_numpy(dtype=float)
    beta, _, rank, _ = np.linalg.lstsq(matrix, y, rcond=None)
    fitted = matrix @ beta
    residual = y - fitted
    total = float(np.sum((y - y.mean()) ** 2))
    diagnostic.update(N=len(work), design_columns=len(beta), design_rank=int(rank),
        r2=1 - float(residual @ residual) / total if total > 0 else math.nan,
        residual_original_rank_correlation=float(np.corrcoef(residual, y)[0, 1])
            if np.ptp(residual) > 0 and np.ptp(y) > 0 else math.nan)
    work["original"], work["residual"], work["fitted"] = work["score"], residual, fitted
    return work, design, beta, diagnostic


def score_variants(scored: pd.DataFrame, *, exits=EXIT_TIMES, quantiles=Q) -> pd.DataFrame:
    price_columns = ["date", "code", "entry_price"] + [c for h in exits for c in (f"price_{h}", f"fallback_{h}")]
    prices = scored[price_columns]
    rows = []
    for label in ("original", "residual", "fitted"):
        panel = scored[["date", "code", "rank_base", "entry_valid", "no_long", "no_short"]].copy()
        panel["score"] = scored[label]
        daily, _, _ = evaluate_day(panel, prices, exits=exits, quantiles=quantiles)
        rows.append(daily.assign(scoring=label))
    return pd.concat(rows, ignore_index=True)


def summarize_variants(daily: pd.DataFrame) -> pd.DataFrame:
    result = summarize_daily(daily, keys=("scoring", "exit", "minutes", "q"))
    return result.loc[result["metric"].isin(("L", "S", "A", "IC"))].reset_index(drop=True)


def n2_tables(stock_daily: pd.DataFrame, daily: pd.DataFrame,
              states: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    state = states[["date", "M1_group"]].copy()
    if state["date"].duplicated().any():
        raise ValueError("duplicate state dates")
    market = daily.loc[daily["exit"].isin(GROUP_TIMES) & daily["q"].isin((.1, .2))].merge(
        state, on="date", validate="many_to_one")
    market = market.loc[market["M1_group"].notna()].copy()
    market["grouping"], market["group"] = "M1", market["M1_group"].astype(int).astype(str)
    stocks = stock_daily.loc[stock_daily["grouping"].isin(("C1", "C2", "C3", "C4", "C5"))].copy()
    stocks["group"] = stocks["group"].astype(str)
    full = pd.concat([stocks, market], ignore_index=True)
    full["half"] = np.where(full["date"].lt("2026-03-01"), HALVES[0], HALVES[1])
    full_table = summarize_daily(full, keys=("grouping", "group", "exit", "minutes", "q")).assign(period="full")
    half_table = summarize_daily(full, keys=("half", "grouping", "group", "exit", "minutes", "q")).rename(columns={"half": "period"})
    summary = pd.concat([full_table, half_table], ignore_index=True)
    differences = []
    a = half_table.loc[half_table["metric"].eq("A")]
    for keys, part in a.groupby(["grouping", "exit", "minutes", "q"], sort=True):
        label, clock, minutes, q = keys
        high, low = ("main", "growth") if label == "C2" else ("3", "1")
        row = dict(grouping=label, exit=clock, minutes=minutes, q=q)
        for i, half in enumerate(HALVES, start=1):
            values = part.loc[part["period"].eq(half)].set_index("group")["mean"]
            row[f"half{i}_difference_bp"] = float(values.get(high, math.nan) - values.get(low, math.nan))
        one, two = row["half1_difference_bp"], row["half2_difference_bp"]
        row["sign_relation"] = ("missing" if not np.isfinite([one, two]).all() else
                                "zero" if one == 0 or two == 0 else
                                "same" if np.sign(one) == np.sign(two) else "different")
        differences.append(row)
    return summary, pd.DataFrame(differences)


def check_k6(summary: pd.DataFrame, stock_summary: pd.DataFrame, market_summary: pd.DataFrame) -> dict:
    reference = pd.concat([stock_summary.assign(grouping=stock_summary["grouping"]),
        market_summary.loc[market_summary["state"].eq("M1")].rename(columns={"state": "grouping"})])
    for frame in (reference, summary):
        frame["group"] = frame["group"].astype(str)
    keys = ["grouping", "group", "exit", "minutes", "q", "metric"]
    actual = summary.loc[summary["period"].eq("full")].set_index(keys).sort_index()
    expected = reference.set_index(keys).sort_index()
    if not actual.index.equals(expected.index):
        return dict(passed=False, reason="full-period cell identity mismatch")
    numeric = ["mean", "std", "t", "positive_fraction", "days", "long_trades", "short_trades"]
    x, y = actual[numeric].to_numpy(float), expected[numeric].to_numpy(float)
    errors = np.abs(x - y)
    return dict(passed=bool(np.allclose(x, y, rtol=1e-12, atol=1e-12, equal_nan=True)),
                cells=len(actual), max_absolute_difference=float(np.nanmax(errors)),
                compared_columns=numeric)


def independent_k5(scored: pd.DataFrame, design: pd.DataFrame, beta: np.ndarray) -> dict:
    """独立平均秩、带列主元 QR 求解及逐股尾部均值。"""
    n = len(scored)
    columns = [np.ones(n)]
    for name in CONTROLS:
        columns.append(scored[name].rank(method="average").to_numpy() / n - .5)
    columns.append(scored["code"].str.startswith("30").astype(float).to_numpy())
    for name in design.columns[6:]:
        columns.append(scored["industry"].eq(name.removeprefix("industry_")).astype(float).to_numpy())
    x = np.column_stack(columns)
    y = scored["original"].rank(method="average").to_numpy() / n - .5
    independent_beta, _, _, _ = lstsq(x, y, lapack_driver="gelsy")
    fitted, residual = x @ independent_beta, y - x @ independent_beta
    comparisons = {}
    # 截面向量按最大绝对元素定义相对误差；避免接近零的单股残差支配尺度。
    for name, left, right in (("fitted", fitted, scored["fitted"].to_numpy()),
                              ("residual", residual, scored["residual"].to_numpy())):
        comparisons[name] = float(np.max(np.abs(left - right)) / max(np.max(np.abs(left)), 1e-300))
    reference_a, vector_a = {}, {}
    measured = score_variants(scored, exits=("10:05",), quantiles=(.2,)).set_index("scoring")
    returns = scored["price_10:05"].to_numpy() / scored["entry_price"].to_numpy() - 1
    for name, scores in (("original", scored["original"].to_numpy()), ("residual", residual), ("fitted", fitted)):
        records = list(zip(scores, scored["code"], scored["no_long"], scored["no_short"], returns))
        records.sort(key=lambda r: (-r[0], r[1]))
        k = math.ceil(.2 * len(records))
        long = [r[4] for r in records[:k] if not r[2]]
        short = [r[4] for r in records[-k:] if not r[3]]
        a = (sum(long) / len(long) - sum(short) / len(short)) / 2 if long and short else math.nan
        b = float(measured.loc[name, "A"])
        reference_a[name], vector_a[name] = a, b
        comparisons[name + "_A"] = abs(a - b) / max(abs(a), 1e-300) if np.isfinite(a) else math.inf
    return cleaned(dict(date=str(scored["date"].iloc[0]), N=n, vector_relative_error_definition="max_abs_difference / max_abs_reference",
        solver="scipy.linalg.lstsq(gelsy), independent pandas average ranks", relative_errors=comparisons,
        independent_A=reference_a, vector_A=vector_a,
        passed=all(value <= 1e-10 for value in comparisons.values())))


def _write_frame(frame: pd.DataFrame, path: Path) -> dict:
    _atomic_write_parquet(frame, path, compression="zstd")
    reread = pd.read_parquet(path)
    pd.testing.assert_frame_equal(frame.reset_index(drop=True), reread.reset_index(drop=True))
    return dict(path=path.name, bytes=path.stat().st_size, sha256=_sha256_file(path), rows=len(frame))


def _csv(frame: pd.DataFrame, path: Path) -> None:
    frame.to_csv(path, index=False)
    pd.read_csv(path)


def run_n2(*, source: Path, output: Path, revision: str) -> dict:
    start, cpu = time.perf_counter(), time.process_time()
    output.mkdir(parents=True, exist_ok=True)
    inputs = {name: _sha256_file(source / name) for name in
              ("stock_group_daily.parquet", "daily_metrics.parquet", "state_values.csv", "stock_groups.csv", "market_states.csv")}
    summary, differences = n2_tables(pd.read_parquet(source / "stock_group_daily.parquet"),
        pd.read_parquet(source / "daily_metrics.parquet"), pd.read_csv(source / "state_values.csv"))
    _csv(summary, output / "n2-summary.csv")
    _csv(differences, output / "n2-signs.csv")
    # 主报告的全期表已有 t 值，直接复用其余市场状态。
    _csv(pd.read_csv(source / "market_states.csv"), output / "full-market-states.csv")
    result = dict(revision=revision, input_sha256=inputs, wall_seconds=time.perf_counter() - start,
                  cpu_seconds=time.process_time() - cpu, sign_counts=differences["sign_relation"].value_counts().to_dict())
    durable_json(output / "n2.json", cleaned(result))
    return result


def run_n1(*, signal: Path, root: Path, source: Path, output: Path, revision: str,
           variant: str, industry_root: Path | None = None) -> dict:
    start, cpu = time.perf_counter(), time.process_time()
    started_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    panel, identity = _checked_identity(signal=signal, root=root, output=source)
    analysis = json.loads((source / "analysis.json").read_text(encoding="utf-8"))
    if analysis["dataset_manifest_sha256"] != identity["dataset_manifest_sha256"]:
        raise ValueError("source price-table dataset identity mismatch")
    if variant not in {"n1a", "n1b"}:
        raise ValueError("unknown neutralization variant")
    industry = None
    categories = ()
    if variant == "n1b":
        manifest = json.loads((industry_root / "manifest.json").read_text(encoding="utf-8"))
        if not manifest["complete"] or manifest["signal_sha256"] != identity["signal_sha256"]:
            raise ValueError("industry dataset incomplete or signal identity mismatch")
        pieces = []
        for item in manifest["files"]:
            shard = industry_root / item["path"]
            if _sha256_file(shard) != item["sha256"]:
                raise ValueError("industry checksum mismatch")
            pieces.append(pd.read_parquet(shard))
        industry = pd.concat(pieces, ignore_index=True)
        if industry.duplicated(["date", "code"]).any():
            raise ValueError("duplicate industry keys")
        categories = tuple(sorted(industry["industry"].dropna().unique()))
        identity["industry_manifest_sha256"] = _sha256_file(industry_root / "manifest.json")
    reference = pd.concat([pd.read_parquet(p) for p in sorted((root / "reference/price_reference").glob("*.parquet"))])
    caps = pd.concat([pd.read_parquet(p) for p in sorted((root / "reference/circulating_market_cap").glob("*.parquet"))])
    calendar = json.loads((root / "reference_calendar.json").read_text(encoding="utf-8"))
    features = stock_daily_features(reference, caps, calendar)
    feature_days = {day: part for day, part in features.groupby("date", sort=False)}
    daily, diagnostics, coefficients, checks, price_inventory = [], [], [], [], []
    days = sorted(panel["date"].unique())
    check_days = {days[0], days[len(days) // 2], days[-1]}
    phases = dict(reference=time.perf_counter() - start, price_read=0., opening_read=0., regression=0., evaluation=0.)
    phase_cpu = dict(reference=time.process_time() - cpu, price_read=0., opening_read=0., regression=0., evaluation=0.)
    output.mkdir(parents=True, exist_ok=True)
    for day, scores in panel.groupby("date", sort=True):
        day_started = time.perf_counter()
        tick, tick_cpu = time.perf_counter(), time.process_time()
        price_path = source / "exit_prices" / f"{day}.parquet"
        prices = pd.read_parquet(price_path)
        price_inventory.append(dict(date=day, sha256=_sha256_file(price_path), bytes=price_path.stat().st_size))
        _, _, priced = evaluate_day(scores, prices, exits=("10:05",), quantiles=(.2,))
        phases["price_read"] += time.perf_counter() - tick
        phase_cpu["price_read"] += time.process_time() - tick_cpu
        tick, tick_cpu = time.perf_counter(), time.process_time()
        bars = pd.read_parquet(root / "stocks" / f"{day}.parquet",
            columns=["rq_code", "timestamp", "volume", "total_turnover", "open", "close"],
            filters=[("timestamp", "<=", pd.Timestamp(day + " 09:35"))])
        opening = opening_stock_features(bars, alignment="end")
        feature = feature_days[day].merge(opening, on="code", how="left", validate="one_to_one")
        phases["opening_read"] += time.perf_counter() - tick
        phase_cpu["opening_read"] += time.process_time() - tick_cpu
        tick, tick_cpu = time.perf_counter(), time.process_time()
        inds = industry.loc[industry["date"].eq(day)] if industry is not None else None
        scored, design, beta, diagnostic = neutralize_day(priced, feature, industries=inds, categories=categories)
        diagnostics.append(diagnostic)
        coefficients.extend(dict(date=day, feature=name, coefficient=value) for name, value in zip(design.columns, beta))
        phases["regression"] += time.perf_counter() - tick
        phase_cpu["regression"] += time.process_time() - tick_cpu
        tick, tick_cpu = time.perf_counter(), time.process_time()
        daily.append(score_variants(scored))
        if day in check_days:
            checks.append(independent_k5(scored, design, beta))
        phases["evaluation"] += time.perf_counter() - tick
        phase_cpu["evaluation"] += time.process_time() - tick_cpu
        print(json.dumps(dict(variant=variant, date=day, N=len(scored), r2=diagnostic["r2"],
                              wall_seconds=time.perf_counter() - day_started)), flush=True)
    tick, tick_cpu = time.perf_counter(), time.process_time()
    full = pd.concat(daily, ignore_index=True)
    inventory = [_write_frame(full, output / f"{variant}-daily.parquet")]
    summary = summarize_variants(full)
    _csv(summary, output / f"{variant}-summary.csv")
    diag = pd.DataFrame(diagnostics)
    _csv(diag, output / f"{variant}-regression-daily.csv")
    coef = pd.DataFrame(coefficients)
    _csv(coef, output / f"{variant}-coefficients-daily.csv")
    aggregate = coef.groupby("feature")["coefficient"].agg(["mean", "std", "count"]).reset_index()
    aggregate["t"] = aggregate["mean"] / aggregate["std"].replace(0, np.nan) * np.sqrt(aggregate["count"])
    _csv(aggregate, output / f"{variant}-coefficients.csv")
    durable_json(output / f"{variant}-k5.json", dict(passed=all(c["passed"] for c in checks), checks=checks))
    durable_json(output / f"{variant}-price-inputs.json", price_inventory)
    r2 = diag["r2"]
    phases["summarize_write"] = time.perf_counter() - tick
    phase_cpu["summarize_write"] = time.process_time() - tick_cpu
    result = cleaned(dict(variant=variant, revision=revision, **identity, days=len(days),
        source_analysis_sha256=_sha256_file(source / "analysis.json"), files=inventory,
        started_at=started_at, ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        wall_seconds=time.perf_counter() - start, cpu_seconds=time.process_time() - cpu,
        phase_seconds=phases, phase_cpu_seconds=phase_cpu, r2_mean=float(r2.mean()),
        r2_quantiles={str(q): float(v) for q, v in r2.quantile([0, .1, .25, .5, .75, .9, 1]).items()},
        residual_original_rank_correlation_mean=float(diag["residual_original_rank_correlation"].mean()),
        missing_feature_stock_days=int(diag["missing_features"].sum()), N1_stock_days=int(diag["N"].sum()),
        rank_deficient_days=int(diag["design_rank"].lt(diag["design_columns"]).sum()),
        industry_reference=categories[0] if categories else None, K5_passed=all(c["passed"] for c in checks)))
    durable_json(output / f"{variant}.json", result)
    return result
