#!/usr/bin/env python3
"""Score the validation-selected model with fixed 09:35 budgets."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time
import traceback
from typing import Any, Mapping

import lightgbm as lgb
import numpy as np
import pandas as pd


TEST_START = "2025-10-09"
TEST_END = "2026-06-30"
EXPECTED_TEST_DAYS = 176
EXPECTED_FEATURES = 328
SOURCE_MODEL_ITERATION = 1000
SELECTION_METRIC = "long_short_sharpe"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def finite_or_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): finite_or_none(item) for key, item in value.items()}
    if isinstance(value, list):
        return [finite_or_none(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    return value


def load_benchmark_module(path: Path):
    spec = importlib.util.spec_from_file_location("single_fit_benchmark", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load benchmark helpers from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def enumerate_test_inputs(bench: Any) -> tuple[list[str], dict[str, dict[str, Path]]]:
    roots = {
        "old": bench.OLD_ROOT,
        "cancel_buy": bench.CANCEL_ROOT / "buy/panel/days",
        "cancel_sell": bench.CANCEL_ROOT / "sell/panel/days",
        "depth": bench.DEPTH_ROOT / "panel/days",
    }
    paths: dict[str, dict[str, Path]] = {}
    for name, root in roots.items():
        found: dict[str, Path] = {}
        for item in root.iterdir():
            if name == "old":
                match = re.fullmatch(r"date=(\d{4}-\d{2}-\d{2})\.parquet", item.name)
                if match:
                    found[match.group(1)] = item
            elif item.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", item.name):
                candidate = item / "factors.parquet"
                if candidate.is_file():
                    found[item.name] = candidate
        paths[name] = found
    common = set.intersection(*(set(values) for values in paths.values()))
    dates = sorted(day for day in common if TEST_START <= day <= TEST_END)
    if len(dates) != EXPECTED_TEST_DAYS or dates[0] != TEST_START or dates[-1] != TEST_END:
        raise RuntimeError(
            f"test calendar differs: count={len(dates)} first={dates[:1]} last={dates[-1:]}"
        )
    for source, values in paths.items():
        missing = sorted(set(dates).difference(values))
        if missing:
            raise RuntimeError(f"{source} missing test dates: {missing[:5]}")
    return dates, paths


def fetch_daily_bars(l1_io: Any) -> pd.DataFrame:
    sql = (
        "SELECT order_book_id, `date`, volume, limit_up, limit_down "
        "FROM daily_bar WHERE exchange = 'XSHE' "
        f"AND `date` BETWEEN '{TEST_START}' AND '{TEST_END}' "
        "ORDER BY `date`, order_book_id"
    )
    frame = l1_io.run_l1_query(sql, timeout_s=600)
    required = {"order_book_id", "date", "volume", "limit_up", "limit_down"}
    if set(frame.columns) != required:
        raise RuntimeError(f"daily_bar columns differ: {list(frame.columns)}")
    frame = frame.rename(columns={"order_book_id": "code"})
    frame["code"] = (
        frame["code"].astype(str).str.replace(r"\.(XSHE|XSHG)$", "", regex=True).str.zfill(6)
    )
    frame["date"] = frame["date"].astype(str)
    for column in ("volume", "limit_up", "limit_down"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame.duplicated(["date", "code"]).any():
        raise RuntimeError("daily_bar has duplicate date/code keys")
    return frame.set_index(["date", "code"]).sort_index()


def summarize_daily(frame: pd.DataFrame, bench: Any) -> dict[str, Any]:
    rank_ic = frame["rank_ic"].to_numpy(dtype=np.float64)
    valid_rank = np.isfinite(rank_ic)
    return {
        "date_count": int(len(frame)),
        "daily_equal_mse": float(frame["mse"].mean()),
        "mean_daily_rank_ic": float(np.mean(rank_ic[valid_rank])) if valid_rank.any() else float("nan"),
        "rank_ic_valid_days": int(valid_rank.sum()),
        "pure_long_sharpe": bench.sharpe(frame["pure_long_return"]),
        "pure_short_sharpe": bench.sharpe(frame["pure_short_return"]),
        "long_short_sharpe": bench.sharpe(frame["long_short_return"]),
        "pure_long_mean_daily_return": float(frame["pure_long_return"].mean()),
        "pure_short_mean_daily_return": float(frame["pure_short_return"].mean()),
        "long_short_mean_daily_return": float(frame["long_short_return"].mean()),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    repo = Path(config["repo_root"]).resolve()
    control_root = Path(config["control_root"]).resolve()
    output_root = Path(config["output_root"]).resolve()
    benchmark_script = Path(config["benchmark_script"]).resolve()
    source_result_root = Path(config["source_result_root"]).resolve()
    model_path = source_result_root / "lightgbm_booster.txt"
    mapping_path = source_result_root / "feature_mapping_328.json"
    progress_path = control_root / "progress.json"
    control_root.mkdir(parents=True, exist_ok=True)
    if output_root.exists() and any(output_root.iterdir()):
        raise RuntimeError(f"immutable output directory is not empty: {output_root}")
    output_root.mkdir(parents=True, exist_ok=True)

    package_src = repo / "因子/algobench/src"
    sys.path.insert(0, str(package_src))
    from algobench.anchors import l1_io
    from algobench.intraday_labels import aggregate_trade_vwap

    bench = load_benchmark_module(benchmark_script)
    task_cgroup, parent_cgroup = bench.cgroup_paths()
    budget = bench.validate_cgroup_budget(task_cgroup, parent_cgroup)
    write_json(output_root / "cgroup_start.json", budget)
    sampler = bench.ResourceSampler(
        control_root / "resource_samples.parquet",
        task_cgroup=task_cgroup,
        parent_cgroup=parent_cgroup,
    )
    timings = bench.Timings()
    sampler.start()
    started = time.perf_counter()
    cpu_started = bench.read_kv(task_cgroup / "cpu.stat").get("usage_usec", 0)
    start_snapshot = bench.cgroup_snapshot(task_cgroup)
    status = "failed"
    try:
        write_json(progress_path, {
            "status": "preparing_test",
            "updated_at": datetime.now().astimezone().isoformat(),
        })
        environment = {
            "hostname": platform.node(),
            "user": os.environ.get("USER"),
            "python_executable": sys.executable,
            "python_version": platform.python_version(),
            "packages": {
                name: importlib.metadata.version(name)
                for name in ("lightgbm", "numpy", "pandas", "pyarrow", "psutil", "scipy")
            },
            "thread_environment": {
                name: os.environ.get(name)
                for name in (
                    "OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "OPENBLAS_NUM_THREADS",
                    "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS",
                )
            },
        }
        write_json(output_root / "environment.json", environment)
        code_files = [
            Path(__file__).resolve(), benchmark_script,
            repo / "scripts/run_guarded.py",
            repo / "因子/algobench/src/algobench/anchors/l1_io.py",
            repo / "因子/algobench/src/algobench/intraday_labels.py",
        ]
        write_json(output_root / "code_identity.json", {
            "repo_revision": subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip(),
            "repo_status": subprocess.check_output(
                ["git", "-C", str(repo), "status", "--short", "--branch"], text=True
            ).strip(),
            "files": [
                {"path": str(path), "logical_bytes": path.stat().st_size, "sha256": sha256_file(path)}
                for path in code_files
            ],
        })

        sampler.set_stage("inventory_and_model_load")
        with timings.add("inventory_seconds"):
            dates, input_paths = enumerate_test_inputs(bench)
            mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
            feature_rows = [row for row in mapping if "source" in row]
            feature_columns = [str(row["model_column"]) for row in feature_rows]
            if len(feature_rows) != EXPECTED_FEATURES:
                raise RuntimeError(f"feature mapping count differs: {len(feature_rows)}")
            if any(re.match(r"^old__f97(?:_|$)", name) for name in feature_columns):
                raise RuntimeError("f97 remains in the selected model features")
            model = lgb.Booster(model_file=str(model_path))
            if (
                model.current_iteration() != SOURCE_MODEL_ITERATION
                or model.num_trees() != SOURCE_MODEL_ITERATION
            ):
                raise RuntimeError(
                    f"frozen model tree count differs: iteration={model.current_iteration()} trees={model.num_trees()}"
                )
            if model.feature_name() != feature_columns:
                raise RuntimeError("frozen model feature order differs from mapping")
            curve_path = source_result_root / "per_round_metrics.parquet"
            curve = pd.read_parquet(curve_path)
            best_index = curve[SELECTION_METRIC].idxmax()
            best_row = curve.loc[best_index].to_dict()
            selected_iteration = int(best_row["iteration"])
            if selected_iteration < 1 or selected_iteration > SOURCE_MODEL_ITERATION:
                raise RuntimeError(f"invalid validation-selected iteration: {selected_iteration}")
            selected_model_path = output_root / f"selected_lightgbm_booster_i{selected_iteration:04d}.txt"
            model.save_model(str(selected_model_path), num_iteration=selected_iteration)
            selected_model = lgb.Booster(model_file=str(selected_model_path))
            if selected_model.num_trees() != selected_iteration:
                raise RuntimeError(
                    f"selected booster tree count differs: {selected_model.num_trees()}"
                )
        write_json(output_root / "frozen_model_identity.json", {
            "source_result_root": str(source_result_root),
            "model_path": str(model_path),
            "model_sha256": sha256_file(model_path),
            "model_logical_bytes": model_path.stat().st_size,
            "source_model_iteration": model.current_iteration(),
            "source_model_num_trees": model.num_trees(),
            "selected_iteration": selected_iteration,
            "selected_model_path": str(selected_model_path),
            "selected_model_sha256": sha256_file(selected_model_path),
            "selected_model_num_trees": selected_model.num_trees(),
            "mapping_path": str(mapping_path),
            "mapping_sha256": sha256_file(mapping_path),
            "feature_count": len(feature_rows),
            "no_training_call": True,
        })
        write_json(output_root / "validation_selection_receipt.json", {
            "selection_metric": SELECTION_METRIC,
            "selection_direction": "max",
            "selected_iteration": selected_iteration,
            "selected_validation_row": finite_or_none(best_row),
            "curve_path": str(curve_path),
            "curve_sha256": sha256_file(curve_path),
            "curve_row_count": int(len(curve)),
            "selection_was_computed_before_test_read": True,
        })
        inventory = bench.source_identity(input_paths, dates)
        inventory["test_start"] = TEST_START
        inventory["test_end"] = TEST_END
        inventory["test_date_count"] = len(dates)
        write_json(output_root / "input_inventory.json", inventory)

        sampler.set_stage("daily_bar_read")
        with timings.add("daily_bar_read_seconds"):
            daily_bars = fetch_daily_bars(l1_io)

        audit_rows: list[dict[str, Any]] = []
        transform_rows: list[dict[str, Any]] = []
        prediction_parts: list[pd.DataFrame] = []
        position_parts: list[pd.DataFrame] = []
        daily_rows: list[dict[str, Any]] = []
        trade_check: dict[str, Any] | None = None
        for position, day in enumerate(dates, start=1):
            sampler.set_stage("factor_read")
            with timings.add("factor_parquet_read_seconds"):
                merged, source_rows = bench.read_factor_day(
                    day,
                    {name: values[day] for name, values in input_paths.items()},
                    mapping,
                )
            codes = merged["code"].astype(str).tolist()
            n_intersection = len(merged)
            sampler.set_stage("label_query")
            with timings.add("label_trade_query_seconds"):
                trades = bench.fetch_trades(day, codes, l1_io=l1_io)
                if trade_check is None:
                    candidates = trades[
                        np.isfinite(trades["entry_vwap"]) & np.isfinite(trades["exit_vwap"])
                    ]
                    if not candidates.empty:
                        trade_check = bench.verify_trade_aggregate(
                            day,
                            candidates.iloc[0].to_dict(),
                            l1_io=l1_io,
                            aggregate_trade_vwap=aggregate_trade_vwap,
                        )

            sampler.set_stage("transform_predict_evaluate")
            with timings.add("alignment_standardization_seconds"):
                labels = pd.DataFrame({"code": codes}).merge(
                    trades, on="code", how="left", validate="one_to_one"
                )
                day_bars = daily_bars.loc[day].reindex(codes).reset_index()
                labels = labels.merge(
                    day_bars[["code", "volume", "limit_up", "limit_down"]],
                    on="code", how="left", validate="one_to_one",
                )
                entry = labels["entry_vwap"].to_numpy(dtype=np.float64)
                exit_ = labels["exit_vwap"].to_numpy(dtype=np.float64)
                volume = labels["volume"].to_numpy(dtype=np.float64)
                suspended = ~(np.isfinite(volume) & (volume > 0))
                entry_valid = np.isfinite(entry) & (entry > 0)
                exit_valid = np.isfinite(exit_) & (exit_ > 0)
                label_valid = ~suspended & entry_valid & exit_valid
                raw_return = np.full(n_intersection, np.nan, dtype=np.float64)
                raw_return[label_valid] = exit_[label_valid] / entry[label_valid] - 1.0
                mark_return = np.full(n_intersection, np.nan, dtype=np.float64)
                mark_time = np.full(n_intersection, "", dtype="U26")
                missing_exit = entry_valid & ~exit_valid
                missing_codes = np.asarray(codes)[missing_exit].tolist()
                if missing_codes:
                    last_marks = bench.fetch_last_marks(day, missing_codes, l1_io=l1_io)
                    indexed_marks = last_marks.set_index("code").reindex(codes)
                    mark_price = indexed_marks["mark_price"].to_numpy(dtype=float)
                    mark_return[missing_exit] = mark_price[missing_exit] / entry[missing_exit] - 1.0
                    mark_time[missing_exit] = indexed_marks["mark_time"].fillna("").astype(str).to_numpy()[missing_exit]
                minimum_valid = max(1000, int(math.ceil(0.5 * n_intersection)))
                if int(label_valid.sum()) < minimum_valid:
                    raise RuntimeError(
                        f"label completeness failed on {day}: valid={label_valid.sum()} "
                        f"required={minimum_valid} intersection={n_intersection}"
                    )
                target, target_info = bench.robust_soft(raw_return, constant_is_error=True)

                raw_x = merged.loc[:, feature_columns].to_numpy(dtype=np.float64, copy=True)
                transformed_columns: list[np.ndarray] = []
                methods: Counter[str] = Counter()
                constants = 0
                for column_index in range(raw_x.shape[1]):
                    transformed, info = bench.robust_soft(
                        raw_x[:, column_index], constant_is_error=False
                    )
                    transformed_columns.append(transformed.astype(np.float32, copy=False))
                    methods[str(info["method"])] += 1
                    constants += int(bool(info["constant"]))
                x_day = np.column_stack(transformed_columns).astype(np.float32, copy=False)

                entry_min = labels["entry_min_price"].to_numpy(dtype=np.float64)
                entry_max = labels["entry_max_price"].to_numpy(dtype=np.float64)
                limit_up = labels["limit_up"].to_numpy(dtype=np.float64)
                limit_down = labels["limit_down"].to_numpy(dtype=np.float64)
                no_long = (
                    entry_valid & np.isfinite(limit_up)
                    & (entry_min >= limit_up - 0.005) & (entry_max <= limit_up + 0.005)
                )
                no_short = (
                    entry_valid & np.isfinite(limit_down)
                    & (entry_min >= limit_down - 0.005) & (entry_max <= limit_down + 0.005)
                )
                rank_base = np.ones(n_intersection, dtype=bool)

            with timings.add("frozen_model_predict_seconds"):
                scores = np.asarray(
                    model.predict(x_day, num_iteration=selected_iteration, num_threads=8),
                    dtype=np.float64,
                )
            with timings.add("evaluation_seconds"):
                valid_label = np.isfinite(target)
                mse = float(np.mean((scores[valid_label] - target[valid_label]) ** 2))
                rank_ic = bench.daily_rank_ic(scores, target)
                eligible = rank_base & np.isfinite(scores)
                eligible_scores = scores[eligible]
                eligible_returns = raw_return[eligible]
                eligible_entry = entry_valid[eligible]
                eligible_marks = mark_return[eligible]
                long_ret, long_selected, long_after, long_missing = bench.portfolio_leg(
                    eligible_scores, eligible_returns, eligible_entry, no_long[eligible], eligible_marks, 0.20, highest=True
                )
                short_underlying, short_selected, short_after, short_missing = bench.portfolio_leg(
                    eligible_scores, eligible_returns, eligible_entry, no_short[eligible], eligible_marks, 0.20, highest=False
                )
                ls_long, ls_long_selected, ls_long_after, ls_long_missing = bench.portfolio_leg(
                    eligible_scores, eligible_returns, eligible_entry, no_long[eligible], eligible_marks, 0.10, highest=True
                )
                ls_short, ls_short_selected, ls_short_after, ls_short_missing = bench.portfolio_leg(
                    eligible_scores, eligible_returns, eligible_entry, no_short[eligible], eligible_marks, 0.10, highest=False
                )
                pure_short = -short_underlying
                long_short = ls_long - ls_short

                for portfolio, highest, fraction, gate in (
                    ("pure_long", True, 0.20, no_long[eligible]),
                    ("pure_short", False, 0.20, no_short[eligible]),
                    ("long_short_long", True, 0.10, no_long[eligible]),
                    ("long_short_short", False, 0.10, no_short[eligible]),
                ):
                    picked = bench.selected_mask(eligible_scores, fraction, highest=highest)
                    if not picked.any():
                        continue
                    filled = picked & eligible_entry & ~gate
                    selected = np.flatnonzero(eligible)[picked]
                    signed_return = np.where(
                        filled[picked],
                        np.where(np.isfinite(raw_return[selected]), raw_return[selected], mark_return[selected]),
                        0.0,
                    )
                    direction = -1 if portfolio.endswith("short") else 1
                    position_parts.append(pd.DataFrame({
                        "date": day,
                        "code": np.asarray(codes)[selected],
                        "portfolio": portfolio,
                        "direction": direction,
                        "budget_weight": 1.0 / int(picked.sum()),
                        "score": scores[selected],
                        "entry_vwap": entry[selected],
                        "exit_vwap": exit_[selected],
                        "mark_time": mark_time[selected],
                        "entry_failure_reason": np.where(
                            ~eligible_entry[picked], "no_entry_trade",
                            np.where(gate[picked], "limit_block", ""),
                        ),
                        "status": np.where(
                            filled[picked],
                            np.where(np.isfinite(raw_return[selected]), "exited", "open_marked"),
                            "entry_unfilled",
                        ),
                        "underlying_return": signed_return,
                        "portfolio_contribution": direction * signed_return / int(picked.sum()),
                    }))

            audit_rows.append({
                "date": day,
                "source_rows": source_rows,
                "factor_intersection_rows": n_intersection,
                "suspended_or_missing_daily_bar": int(suspended.sum()),
                "entry_valid": int(entry_valid.sum()),
                "exit_valid": int(exit_valid.sum()),
                "valid_labels": int(label_valid.sum()),
                "minimum_required_valid_labels": minimum_valid,
                "rank_base_count": int(rank_base.sum()),
                "no_long_count": int(no_long.sum()),
                "no_short_count": int(no_short.sum()),
            })
            transform_rows.append({
                "date": day,
                "feature_methods": dict(methods),
                "constant_feature_count": constants,
                "target_method": target_info["method"],
                "target_scale": target_info["scale"],
            })
            daily_rows.append({
                "date": day,
                "mse": mse,
                "rank_ic": rank_ic,
                "rank_base_count": int(eligible.sum()),
                "pure_long_return": long_ret,
                "pure_short_return": pure_short,
                "long_short_return": long_short,
                "long_selected_before_gate": long_selected,
                "long_selected_after_gate": long_after,
                "long_missing_label_count": long_missing,
                "short_selected_before_gate": short_selected,
                "short_selected_after_gate": short_after,
                "short_missing_label_count": short_missing,
                "ls_long_selected_before_gate": ls_long_selected,
                "ls_long_selected_after_gate": ls_long_after,
                "ls_long_missing_label_count": ls_long_missing,
                "ls_short_selected_before_gate": ls_short_selected,
                "ls_short_selected_after_gate": ls_short_after,
                "ls_short_missing_label_count": ls_short_missing,
            })
            prediction_parts.append(pd.DataFrame({
                "date": day,
                "code": codes,
                "score": scores,
                "standardized_target": target,
                "raw_return": raw_return,
                "rank_base": rank_base,
                "no_long": no_long,
                "no_short": no_short,
                "entry_valid": entry_valid,
                "mark_return": mark_return,
                "mark_time": mark_time,
            }))
            if position == 1 or position % 10 == 0 or position == len(dates):
                write_json(progress_path, {
                    "status": "scoring_test",
                    "completed_dates": position,
                    "total_dates": len(dates),
                    "last_completed_date": day,
                    "updated_at": datetime.now().astimezone().isoformat(),
                })
                print(f"scored_date={day} completed={position}/{len(dates)}", flush=True)

        if trade_check is None:
            raise RuntimeError("no stock-day available for VWAP consistency check")
        sampler.set_stage("save_results")
        with timings.add("save_seconds"):
            daily_frame = pd.DataFrame(daily_rows)
            daily_frame["month"] = daily_frame["date"].str.slice(0, 7)
            monthly_rows = []
            for month, group in daily_frame.groupby("month", sort=True):
                row = {"month": month, **summarize_daily(group, bench)}
                monthly_rows.append(row)
            overall = summarize_daily(daily_frame, bench)
            audit_frame = pd.DataFrame(audit_rows)
            transform_frame = pd.DataFrame(transform_rows)
            predictions = pd.concat(prediction_parts, ignore_index=True)
            positions = pd.concat(position_parts, ignore_index=True)
            by_leg = positions.groupby(["date", "portfolio"])["portfolio_contribution"].sum().unstack(fill_value=0)
            for column, expected in (
                ("pure_long", daily_frame.set_index("date")["pure_long_return"]),
                ("pure_short", daily_frame.set_index("date")["pure_short_return"]),
            ):
                if not np.allclose(by_leg[column].reindex(expected.index, fill_value=0), expected, atol=1e-12, rtol=0):
                    raise RuntimeError(f"position ledger disagrees with {column} daily results")
            ls_actual = by_leg["long_short_long"] + by_leg["long_short_short"]
            ls_expected = daily_frame.set_index("date")["long_short_return"]
            if not np.allclose(ls_actual.reindex(ls_expected.index, fill_value=0), ls_expected, atol=1e-12, rtol=0):
                raise RuntimeError("position ledger disagrees with long-short daily results")
            open_counts = positions.loc[positions["status"].eq("open_marked")].groupby(
                ["date", "portfolio"]
            ).size().unstack(fill_value=0)
            for portfolio, column in (
                ("pure_long", "long_missing_label_count"),
                ("pure_short", "short_missing_label_count"),
                ("long_short_long", "ls_long_missing_label_count"),
                ("long_short_short", "ls_short_missing_label_count"),
            ):
                expected = daily_frame.set_index("date")[column]
                actual = (open_counts[portfolio].reindex(expected.index, fill_value=0)
                          if portfolio in open_counts else np.zeros(len(expected), dtype=int))
                if not np.array_equal(actual, expected):
                    raise RuntimeError(f"open-position count disagrees with {portfolio} daily audit")
            daily_frame.to_parquet(output_root / "test_daily_metrics.parquet", index=False)
            pd.DataFrame(monthly_rows).to_parquet(
                output_root / "test_monthly_metrics.parquet", index=False
            )
            audit_frame.to_parquet(output_root / "test_daily_input_audit.parquet", index=False)
            transform_frame.to_parquet(
                output_root / "test_daily_transform_telemetry.parquet", index=False
            )
            predictions.to_parquet(output_root / "test_predictions.parquet", index=False)
            positions.to_parquet(output_root / "test_positions.parquet", index=False)
            write_json(output_root / "trade_vwap_consistency.json", trade_check)

        status = "complete"
        whole_wall = time.perf_counter() - started
        end_snapshot = bench.cgroup_snapshot(task_cgroup)
        cpu_end = end_snapshot["cpu_stat"].get("usage_usec", cpu_started)
        memory_delta = {
            key: int(end_snapshot["memory_events"].get(key, 0))
            - int(start_snapshot["memory_events"].get(key, 0))
            for key in set(start_snapshot["memory_events"]) | set(end_snapshot["memory_events"])
        }
        summary = {
            "status": status,
            "test_start": TEST_START,
            "test_end": TEST_END,
            "test_date_count": len(dates),
            "feature_count": EXPECTED_FEATURES,
            "factor_intersection_rows": int(sum(row["factor_intersection_rows"] for row in audit_rows)),
            "valid_label_rows": int(sum(row["valid_labels"] for row in audit_rows)),
            "rank_base_rows": int(sum(row["rank_base_count"] for row in audit_rows)),
            "position_status_counts": positions["status"].value_counts().to_dict(),
            "accounting": "09:35 ranked fixed budget; entry failures hold cash; missing exit marked and retained open",
            "source_model_iteration": SOURCE_MODEL_ITERATION,
            "selected_model_iteration": selected_iteration,
            "selection_metric": SELECTION_METRIC,
            "no_training_call": True,
            "overall_metrics": finite_or_none(overall),
            "monthly_metrics": finite_or_none(monthly_rows),
            "timings_seconds": {**dict(timings.values), "whole_business_flow": whole_wall},
            "resources": {
                "cpu_seconds": (cpu_end - cpu_started) / 1e6,
                "average_equivalent_cores": ((cpu_end - cpu_started) / 1e6) / whole_wall,
                "task_memory_peak_bytes": end_snapshot["memory_peak"],
                "memory_event_delta": memory_delta,
                "final_task_cgroup": end_snapshot,
            },
            "label_completeness": {
                "all_dates_passed": bool(
                    (audit_frame["valid_labels"] >= audit_frame["minimum_required_valid_labels"]).all()
                ),
                "minimum_valid_ratio": float(
                    (audit_frame["valid_labels"] / audit_frame["factor_intersection_rows"]).min()
                ),
            },
        }
        write_json(output_root / "test_summary.json", summary)
        report = f"""# 2026-09-21 固定预算 LightGBM 模型 test 窗口估值

在新训练的 1000 轮 CPU LightGBM Booster 中，按 validation 固定预算的 Long-Short 窗口估值收益 Sharpe 选中第 {selected_iteration} 轮，再对 `{TEST_START}` 至 `{TEST_END}` 的 {len(dates)} 个 test 交易日打分。test 阶段没有重新训练。

- 按日等权 MSE：{overall['daily_equal_mse']:.8f}
- 日均 RankIC：{overall['mean_daily_rank_ic']:.8f}（{overall['rank_ic_valid_days']}/{overall['date_count']} 日）
- Pure Long 毛收益 Sharpe：{overall['pure_long_sharpe']:.4f}
- Pure Short 毛收益 Sharpe：{overall['pure_short_sharpe']:.4f}
- Long-Short 毛收益 Sharpe：{overall['long_short_sharpe']:.4f}
- 处理 {summary['factor_intersection_rows']:,} 个因子交集行，其中 {summary['valid_label_rows']:,} 行标签有效。
- 业务流程墙钟：{whole_wall:.3f} 秒。

结果在 09:46 对仍未退出的持仓估值；未退出持仓保留在 test_positions.parquet。该固定窗口估值序列不是已平仓的连续资金净值，且未计成本。
"""
        (output_root / "2026-09-21-causal-model-test-report.md").write_text(
            report, encoding="utf-8"
        )
        sampler.stop()
        (output_root / "resource_samples.parquet").write_bytes(
            (control_root / "resource_samples.parquet").read_bytes()
        )
        artifacts = []
        for path in sorted(output_root.iterdir()):
            if path.is_file() and path.name != "artifact_manifest.json":
                artifacts.append({
                    "name": path.name,
                    "logical_bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                })
        write_json(output_root / "artifact_manifest.json", {
            "status": status,
            "artifacts": artifacts,
            "logical_bytes_excluding_manifest": sum(row["logical_bytes"] for row in artifacts),
        })
        write_json(progress_path, {
            "status": status,
            "completed_dates": len(dates),
            "total_dates": len(dates),
            "updated_at": datetime.now().astimezone().isoformat(),
        })
        print(json.dumps({
            "status": status,
            "test_days": len(dates),
            "overall_metrics": finite_or_none(overall),
            "business_wall_seconds": whole_wall,
            "output_root": str(output_root),
        }, ensure_ascii=False), flush=True)
        return 0
    except BaseException:
        try:
            sampler.stop()
        except BaseException:
            pass
        write_json(progress_path, {
            "status": "failed",
            "updated_at": datetime.now().astimezone().isoformat(),
            "traceback": traceback.format_exc(),
        })
        raise


if __name__ == "__main__":
    raise SystemExit(main())
