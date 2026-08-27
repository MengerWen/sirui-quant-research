#!/usr/bin/env python3
"""运行 2024—2026Q2 深市撤单后三秒候选门真实 L2 审计。"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
for source in (
    REPO_ROOT / "因子" / "algobench" / "src",
    REPO_ROOT / "因子" / "lowlat" / "src",
    REPO_ROOT / "lv2_snapshot_workspace" / "src",
):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from algobench.cancel_lag_distribution import (  # noqa: E402
    load_cancel_lag_calendar,
    load_cancel_lag_universe,
)
from algobench.three_second_gate_audit import (  # noqa: E402
    EXPECTED_DATE_COUNT,
    HISTOGRAM_BIN_MS,
    HISTOGRAM_END_EXCLUSIVE_MS,
    NULL_SHIFT_MILLISECONDS,
    STUDY_END,
    STUDY_START,
    SUMMARY_BANDS_MS,
    SUMMARY_THRESHOLDS_MS,
    build_three_second_gate_audit_sql,
    parse_three_second_gate_audit_rows,
)


DEFAULT_REFERENCE_ROOT = Path("/home/wenjie/hdd-store/outputs/sirui/algobench")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument(
        "--reference-root",
        type=Path,
        default=Path(os.environ.get("SIRUI_REFERENCE_ALGOBENCH_ROOT", DEFAULT_REFERENCE_ROOT)),
    )
    return parser


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    config = _load_and_validate_config(args.config)
    if args.start != STUDY_START or args.end != STUDY_END:
        raise ValueError("CLI bounds must match 2024-01-02 through 2026-06-30")
    dates = tuple(
        load_cancel_lag_calendar(args.reference_root, start=STUDY_START, end=STUDY_END)
    )
    if (
        len(dates) != EXPECTED_DATE_COUNT
        or dates[0] != STUDY_START
        or dates[-1] != STUDY_END
    ):
        raise ValueError("accepted L1 calendar must contain the frozen 601 dates")
    universe = load_cancel_lag_universe(args.reference_root, dates)
    universe = universe.loc[universe["market"].eq("szse")].reset_index(drop=True)
    if universe.empty or not universe["code"].astype(str).str.match(r"[03]\d{5}").all():
        raise ValueError("audit universe must contain only SZSE ordinary A shares")

    root = args.output_root.expanduser().resolve()
    scratch = args.scratch_root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    config_hash = _sha256_file(args.config.resolve())
    manifest = {
        "schema_version": "l2-three-second-gate-audit-run-v1",
        "study_id": config["study_id"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": "execute" if args.execute else "manifest_only",
        "start": STUDY_START,
        "end": STUDY_END,
        "accepted_dates": list(dates),
        "accepted_dates_sha256": _sequence_hash(dates),
        "config_path": str(args.config.resolve()),
        "config_sha256": config_hash,
        "universe_sha256": _sequence_hash(
            f"{row.date}|{row.code}" for row in universe.itertuples(index=False)
        ),
        "stock_day_count": int(len(universe)),
        "method": {
            "relation": "nearest_next_exact_cancel_quantity_order",
            "sequence": "cancel_first",
            "null_shift_milliseconds": list(NULL_SHIFT_MILLISECONDS),
            "activity_groups": "daily_order_count_quintiles",
            "labels_or_returns_read": False,
            "raw_l2_persisted": False,
        },
    }
    _publish_or_validate_manifest(root / "RESEARCH_MANIFEST.json", manifest)
    if not args.execute:
        print(json.dumps({"status": "manifest_only", "manifest": manifest}, ensure_ascii=False))
        return 0

    completed = set(_completed_dates(root, config_hash=config_hash))
    _write_progress(args.progress_path, completed, dates)
    performance_path = root / "performance/daily.jsonl"
    for day in dates:
        if day in completed:
            continue
        codes = tuple(universe.loc[universe["date"].eq(day), "code"].astype(str))
        sql = build_three_second_gate_audit_sql(day, codes)
        stdout, elapsed = _run_mysql_sql(sql)
        result = parse_three_second_gate_audit_rows(day, stdout)
        _commit_day(root, result.summary, result.histogram, day=day, config_hash=config_hash)
        completed.add(day)
        _append_jsonl(
            performance_path,
            {
                "date": day,
                "code_count": len(codes),
                "elapsed_seconds": elapsed,
                "stdout_bytes": len(stdout.encode("utf-8")),
                "summary_rows": len(result.summary),
                "histogram_rows": len(result.histogram),
            },
        )
        _write_progress(args.progress_path, completed, dates)
    if completed != set(dates):
        raise RuntimeError("audit ended without all 601 committed dates")

    aggregate = _aggregate(root, dates)
    business_revision = _git_revision(REPO_ROOT)
    result_payload = {
        "schema_version": "l2-three-second-gate-audit-result-v1",
        "status": "complete",
        "study_id": config["study_id"],
        "business_revision": business_revision,
        "start": STUDY_START,
        "end": STUDY_END,
        "completed_date_count": len(dates),
        "stock_day_count": int(len(universe)),
        "config_sha256": config_hash,
        "date_sha256": manifest["accepted_dates_sha256"],
        "universe_sha256": manifest["universe_sha256"],
        "wall_seconds": time.perf_counter() - started,
        **aggregate,
        "completed_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_json(root / "THREE_SECOND_GATE_AUDIT_RESULT.json", result_payload)
    _render_report(root, result_payload)
    _atomic_write_json(
        root / "BUSINESS_RUN_COMPLETE.json",
        {
            "schema_version": "l2-three-second-gate-audit-business-v1",
            "status": "complete",
            "completed_date_count": len(dates),
            "wall_seconds": result_payload["wall_seconds"],
        },
    )
    return 0


def _load_and_validate_config(path: Path) -> dict[str, object]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("audit config must be a mapping")
    expected = {
        "schema_version": "l2-three-second-gate-audit-v1",
        "study_id": "l2_three_second_gate_audit_szse_2024_2026q2_v1",
        "start": STUDY_START,
        "end": STUDY_END,
        "market": "szse",
        "evidence_start": "09:30:00",
        "evidence_end_exclusive": "09:35:00",
        "pair_direction": "cancel_first",
        "quantity_relation": "exact_cancel_quantity",
        "null_shift_milliseconds": list(NULL_SHIFT_MILLISECONDS),
        "histogram_bin_ms": HISTOGRAM_BIN_MS,
        "histogram_end_exclusive_ms": HISTOGRAM_END_EXCLUSIVE_MS,
        "return_labels_read": False,
        "model_outputs_read": False,
        "raw_l2_persisted": False,
    }
    if payload != expected:
        raise ValueError("audit config differs from the frozen contract")
    return payload


def _run_mysql_sql(sql: str) -> tuple[str, float]:
    command = [
        "mysql", "--login-path=l2", "--database=l2", "--batch", "--raw",
        "--quick", "--skip-column-names", "--default-character-set=utf8mb4",
    ]
    started = time.perf_counter()
    process = subprocess.run(
        command,
        input=sql.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
        check=False,
    )
    if process.returncode:
        detail = process.stderr.decode("utf-8", errors="replace")[:2000]
        raise RuntimeError(f"Doris gate audit failed: {detail}")
    return process.stdout.decode("utf-8", errors="strict"), time.perf_counter() - started


def _commit_day(
    root: Path,
    summary: pd.DataFrame,
    histogram: pd.DataFrame,
    *,
    day: str,
    config_hash: str,
) -> None:
    summary_path = root / "daily/summary" / f"date={day}.parquet"
    hist_path = root / "daily/histogram" / f"date={day}.parquet"
    manifest_path = root / "daily/manifests" / f"date={day}.json"
    _atomic_write_parquet(summary, summary_path)
    _atomic_write_parquet(histogram, hist_path)
    components = []
    for name, path in (("summary", summary_path), ("histogram", hist_path)):
        components.append(
            {
                "name": name,
                "path": str(path.relative_to(root)),
                "byte_size": path.stat().st_size,
                "sha256": _sha256_file(path),
            }
        )
    _atomic_write_json(
        manifest_path,
        {
            "schema_version": "l2-three-second-gate-audit-day-v1",
            "date": day,
            "config_hash": config_hash,
            "components": components,
        },
    )


def _completed_dates(root: Path, *, config_hash: str) -> tuple[str, ...]:
    completed = []
    for path in sorted((root / "daily/manifests").glob("date=*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("config_hash") != config_hash:
            raise ValueError(f"daily config hash mismatch: {path}")
        for component in payload.get("components", []):
            target = root / str(component["path"])
            if (
                not target.is_file()
                or target.stat().st_size != int(component["byte_size"])
                or _sha256_file(target) != str(component["sha256"])
            ):
                raise ValueError(f"invalid daily component: {target}")
        completed.append(path.stem.removeprefix("date="))
    return tuple(completed)


def _aggregate(root: Path, dates: Sequence[str]) -> dict[str, object]:
    bins = np.arange(0, HISTOGRAM_END_EXCLUSIVE_MS, HISTOGRAM_BIN_MS, dtype=np.int64)
    hist_counts: dict[tuple[int, int], np.ndarray] = defaultdict(
        lambda: np.zeros(len(bins), dtype=np.int64)
    )
    summary_totals: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    balanced_sums: dict[tuple[int, str], float] = defaultdict(float)
    balanced_counts: dict[tuple[int, str], int] = defaultdict(int)
    summary_columns = [
        "observed_count",
        *(f"le_{value}ms" for value in SUMMARY_THRESHOLDS_MS),
        *(f"band_{left}_{right}ms" for left, right in SUMMARY_BANDS_MS),
        "event_le_10_within_3s",
        "event_11_100_within_3s",
        "event_101_1000_within_3s",
        "event_gt_1000_within_3s",
    ]
    for day in dates:
        hist = pd.read_parquet(root / "daily/histogram" / f"date={day}.parquet")
        for (kind, quintile), part in hist.groupby(["kind", "activity_quintile"]):
            positions = part["lag_bin_ms"].to_numpy(dtype=np.int64) // HISTOGRAM_BIN_MS
            hist_counts[(int(kind), int(quintile))][positions] += part["count"].to_numpy(dtype=np.int64)
        summary = pd.read_parquet(root / "daily/summary" / f"date={day}.parquet")
        for kind, part in summary.groupby("kind"):
            kind_int = int(kind)
            summary_totals[kind_int]["anchor_count"] += int(part["anchor_count"].sum())
            for column in summary_columns:
                summary_totals[kind_int][column] += int(part[column].sum())
            for threshold in SUMMARY_THRESHOLDS_MS:
                name = f"le_{threshold}ms"
                shares = part[name].to_numpy(dtype=float) / part["anchor_count"].to_numpy(dtype=float)
                valid = np.isfinite(shares)
                balanced_sums[(kind_int, name)] += float(shares[valid].sum())
                balanced_counts[(kind_int, name)] += int(valid.sum())

    anchors = {kind: values["anchor_count"] for kind, values in summary_totals.items()}
    if len(anchors) != 4 or len(set(anchors.values())) != 1:
        raise RuntimeError("aggregate actual/null anchor conservation failed")
    aggregate_rows = []
    for quintile in range(0, 6):
        actual = hist_counts[(1, quintile)].astype(float)
        null = np.mean(
            np.vstack([hist_counts[(kind, quintile)] for kind in (2, 3, 4)]), axis=0
        )
        for index, lag in enumerate(bins):
            aggregate_rows.append(
                {
                    "activity_quintile": quintile,
                    "lag_bin_ms": int(lag),
                    "actual_count": int(actual[index]),
                    "null_mean_count": float(null[index]),
                    "actual_to_null_ratio": (
                        float(actual[index] / null[index]) if null[index] > 0 else None
                    ),
                }
            )
    aggregate_frame = pd.DataFrame(aggregate_rows)
    _atomic_write_parquet(aggregate_frame, root / "aggregate/nearest_exact_qty_histogram.parquet")
    _atomic_write_csv(aggregate_frame, root / "aggregate/nearest_exact_qty_histogram.csv")

    event_weighted = {}
    stock_day_balanced = {}
    for threshold in SUMMARY_THRESHOLDS_MS:
        name = f"le_{threshold}ms"
        actual_share = summary_totals[1][name] / anchors[1]
        null_share = float(np.mean([summary_totals[k][name] / anchors[k] for k in (2, 3, 4)]))
        event_weighted[name] = {
            "actual_share": actual_share,
            "null_mean_share": null_share,
            "actual_minus_null": actual_share - null_share,
        }
        actual_balanced = balanced_sums[(1, name)] / balanced_counts[(1, name)]
        null_balanced = float(
            np.mean(
                [balanced_sums[(k, name)] / balanced_counts[(k, name)] for k in (2, 3, 4)]
            )
        )
        stock_day_balanced[name] = {
            "actual_share": actual_balanced,
            "null_mean_share": null_balanced,
            "actual_minus_null": actual_balanced - null_balanced,
        }

    block_metrics = {}
    overall = aggregate_frame.loc[aggregate_frame["activity_quintile"].eq(0)]
    for left, right in (
        (0, 250), (250, 500), (500, 1_000), (1_000, 2_000),
        (2_000, 2_500), (2_500, 3_000), (3_000, 3_500),
        (3_500, 5_000), (5_000, 10_000), (10_000, 15_000),
    ):
        part = overall.loc[overall["lag_bin_ms"].between(left, right - HISTOGRAM_BIN_MS)]
        actual_count = float(part["actual_count"].sum())
        null_count = float(part["null_mean_count"].sum())
        block_metrics[f"{left}_{right}ms"] = {
            "actual_count": int(actual_count),
            "null_mean_count": null_count,
            "actual_to_null_ratio": actual_count / null_count if null_count else None,
        }

    within_3s = sum(
        summary_totals[1][name]
        for name in (
            "event_le_10_within_3s",
            "event_11_100_within_3s",
            "event_101_1000_within_3s",
            "event_gt_1000_within_3s",
        )
    )
    event_time = {
        name: {
            "count": summary_totals[1][name],
            "share_within_3s": summary_totals[1][name] / within_3s if within_3s else None,
        }
        for name in (
            "event_le_10_within_3s",
            "event_11_100_within_3s",
            "event_101_1000_within_3s",
            "event_gt_1000_within_3s",
        )
    }
    return {
        "anchor_count_per_kind": anchors,
        "event_weighted_cumulative": event_weighted,
        "stock_day_balanced_cumulative": stock_day_balanced,
        "actual_to_null_blocks": block_metrics,
        "actual_event_distance_within_3s": event_time,
        "aggregate_histogram_path": str(root / "aggregate/nearest_exact_qty_histogram.parquet"),
    }


def _render_report(root: Path, payload: Mapping[str, object]) -> None:
    event_weighted = payload["event_weighted_cumulative"]
    balanced = payload["stock_day_balanced_cumulative"]
    blocks = payload["actual_to_null_blocks"]
    event_time = payload["actual_event_distance_within_3s"]
    report = f"""# 深市撤单后三秒候选门真实 L2 审计

## 数据与方法

- 日期：{payload['start']} 至 {payload['end']}，共 {payload['completed_date_count']} 个交易日。
- 股票日：{payload['stock_day_count']}。
- 窗口：`[09:30:00,09:35:00)`。
- 关系：每次撤单后，同股票、同通道、同方向、与撤单数量完全相同的最近新单。
- 机会背景：同一撤单锚点在分钟内分别循环错位 17、29、43 秒后的平均结果。
- 不读取收益、IC、模型输出；不落盘原始 L2。

完全同量关系是现行 ±10% 数量门内最强、最保守的子集。本审计直接检验 `cancel_first`；不把经济含义不同的 `replace_first` 混入同一统计。

## 累计关系

| 上界 | 事件加权实际 | 事件加权背景 | 股票日平衡实际 | 股票日平衡背景 |
| --- | ---: | ---: | ---: | ---: |
"""
    for threshold in SUMMARY_THRESHOLDS_MS:
        name = f"le_{threshold}ms"
        report += (
            f"| {threshold}ms | {event_weighted[name]['actual_share']:.4%} | "
            f"{event_weighted[name]['null_mean_share']:.4%} | "
            f"{balanced[name]['actual_share']:.4%} | "
            f"{balanced[name]['null_mean_share']:.4%} |\n"
        )
    report += """

## 实际/背景局部比率

| 时间带 | 实际/背景 |
| --- | ---: |
"""
    for name, values in blocks.items():
        ratio = values["actual_to_null_ratio"]
        report += f"| {name} | {ratio:.4f} |\n"
    report += """

## 三秒内的事件距离

| 事件距离组 | 占三秒内实际关系 |
| --- | ---: |
"""
    for name, values in event_time.items():
        report += f"| {name} | {values['share_within_3s']:.4%} |\n"
    report += f"""

## 证据边界

该结果只识别匿名订单流中的结构关联，不证明账户身份或因果关系。完整数量相等是保守子集：若该子集在三秒外仍显著高于机会背景，足以否定三秒门；若其额外关联早于三秒消失，只能说明三秒对这一强关系子集不太短，不能证明 `replace_first` 或 ±10% 数量范围也共享同一边界。

业务 revision：`{payload['business_revision']}`。
结果 JSON：`{root / 'THREE_SECOND_GATE_AUDIT_RESULT.json'}`。
聚合直方图：`{payload['aggregate_histogram_path']}`。
"""
    path = root / "report/l2_three_second_gate_audit.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(report, encoding="utf-8")
    os.replace(temporary, path)


def _publish_or_validate_manifest(path: Path, payload: Mapping[str, object]) -> None:
    if path.is_file():
        existing = json.loads(path.read_text(encoding="utf-8"))
        mutable = {"created_at", "mode"}
        if (
            {k: v for k, v in existing.items() if k not in mutable}
            != {k: v for k, v in payload.items() if k not in mutable}
        ):
            raise ValueError("existing research manifest differs from frozen contract")
        return
    _atomic_write_json(path, payload)


def _write_progress(path: Path, completed: set[str], expected: Sequence[str]) -> None:
    _atomic_write_json(
        path,
        {
            "schema_version": "l2-three-second-gate-audit-progress-v1",
            "completed_date_count": len(completed),
            "expected_date_count": len(expected),
            "completed_dates": sorted(completed),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )


def _append_jsonl(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(dict(payload), ensure_ascii=False, sort_keys=True) + "\n")


def _sequence_hash(values: Sequence[str]) -> str:
    return hashlib.sha256(("\n".join(values) + "\n").encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_revision(root: Path) -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        frame.to_csv(temporary, index=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
