"""Prepare and assess the bounded Wave 14 Shanghai depth ablation."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile

import _bootstrap
import numpy as np
import pandas as pd

from algobench.depth_match_registry import depth_match_columns
from algobench.durable_control import durable_bytes, durable_json


ROOT = _bootstrap.CHECKOUT_ROOT
DAYS = ("2024-10-25", "2024-10-28", "2024-10-29", "2024-10-30", "2024-10-31")
MODES = ("strict", "public_qv")
DEPTH = tuple(c for c in depth_match_columns() if not c.startswith(("dm03_", "dm04_")))
FOCUS = ("dm01_", "dm02_", "dm07_", "dm08_", "dm11_", "dm12_")
WAVE = ROOT / "reports/2026-11/2026-11-27-wave14-wenjie-sse-verify-evidence.json"
LABEL_ROOT = Path("/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/labels")
LABEL_SHA = "3233be64d5542a4e4e72617aff6fafa771269aa0907055834e927d9f182552c1"
HORIZONS = ("m10", "morning", "close")
PREFIX = "scratch/sirui/ephemeral/sse-public-qv-"


def read_json(path):
    return json.loads(path.read_bytes())


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def binding(path):
    path = path.resolve(strict=True)
    return {"path": str(path), "sha256": sha(path.read_bytes())}


def prepare(archive, build, work, tag):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", tag):
        raise ValueError("invalid ablation tag")
    wave = read_json(WAVE)
    if sha(archive.read_bytes()) != wave["cleanup"]["main_archive"]["sha256"]:
        raise ValueError("Wave 14 evidence archive SHA-256 differs")
    expected = wave["factor_trials"]["factor-steady"]["days"]
    scope = binding(ROOT / "因子/algobench/configs/sse_public_340_scope_v3.json")
    runtime = binding(ROOT / "reports/2026-10/2026-10-29-sse-17e9a303-formal-calibration-evidence/runtime_parameters.json")
    core = binding(build / "libsse340_page_core.so")
    mysql = binding(build / "doris/doris_stream_mysql")
    calendar = binding(ROOT / "lv2_snapshot_workspace/src/trading_holidays.json")
    work.mkdir(parents=True)
    with tarfile.open(archive) as source:
        def member(day, name):
            item = source.getmember(f"run/factor-steady/{day}/{name}")
            if not item.isfile() or item.size > 8 << 20:
                raise ValueError(f"invalid signed Wave 14 member {item.name}")
            with source.extractfile(item) as stream:
                return stream.read()

        for mode in MODES:
            target = work / mode
            paths = []
            for day in DAYS:
                raw = member(day, "input.json")
                if sha(raw) != expected[day]["input_configuration_sha256"]:
                    raise ValueError(f"{day}: Wave 14 input SHA-256 differs")
                inputs = json.loads(raw)
                if inputs["plan"]["date"] != day or not inputs.get("online_clock"):
                    raise ValueError(f"{day}: invalid Wave 14 plan")
                config = json.loads(member(day, "day.json"))
                if any(config[k]["sha256"] != b["sha256"] for k, b in
                       (("scope", scope), ("runtime", runtime))):
                    raise ValueError(f"{day}: runtime or scope differs from Wave 14")
                inputs.update(prepared_mysql=mysql, trading_calendar=calendar)
                inputs["resource_ledger"]["path"] = str(target / "ledger")
                local = target / day
                durable_json(local / "input.json", inputs)
                reference = None
                if mode == "strict" and config["reference"] is not None:
                    data = member(day, "reference.json")
                    if sha(data) != config["reference"]["sha256"]:
                        raise ValueError(f"{day}: strict reference SHA-256 differs")
                    durable_bytes(local / "reference.json", data)
                    reference = binding(local / "reference.json")
                config.update(page_core=core, scope=scope, runtime=runtime, reference=reference,
                              input=binding(local / "input.json"), scratch_root=str(local / "scratch"),
                              artifact_root=str(local / "artifacts"))
                config["store"]["prefix"] = f"{PREFIX}{tag}/{mode}"
                if mode == "public_qv":
                    config["depth_mode"] = mode
                durable_json(local / "day.json", config)
                paths.append(str(local / "day.json"))
            durable_json(target / "campaign.json", {
                "schema_version": "sse340-driver-campaign-v1", "attempt": f"sse-public-qv-{tag}-{mode}",
                "days": paths,
            })


def indexed(frame, day):
    if (frame.empty or not frame.date.astype(str).eq(day).all() or frame.code.isna().any()
            or not frame.code.astype(str).str.fullmatch(r"60\d{4}|688\d{3}").all()
            or frame.code.duplicated().any()):
        raise ValueError(f"{day}: invalid or duplicate Shanghai stock-day keys")
    return frame.drop(columns="date").set_index("code").sort_index()


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def distribution(values):
    values = values.to_numpy(dtype="float64", na_value=np.nan)
    finite = values[np.isfinite(values)]
    n, count = len(values), len(finite)
    nonzero = int(np.count_nonzero(finite))
    quantiles = np.quantile(finite, [.05, .25, .5, .75, .95]).tolist() if count else [None] * 5
    return {
        "stock_days": n, "finite": count, "nonzero": nonzero,
        "finite_rate": ratio(count, n), "nonzero_rate_of_finite": ratio(nonzero, count),
        "nonzero_rate_of_pool": ratio(nonzero, n),
        **dict(zip(("p05", "p25", "p50", "p75", "p95"), quantiles, strict=True)),
        "mean": float(finite.mean()) if count else None,
        "std": float(finite.std(ddof=0)) if count else None,
    }


def coverage(panels):
    result = {}
    for mode, panel in panels.items():
        columns = {c: distribution(panel[c]) for c in DEPTH}
        total = len(panel) * len(DEPTH)
        finite = sum(row["finite"] for row in columns.values())
        result[mode] = {"cells": total, "finite": finite, "finite_rate": ratio(finite, total),
                        "columns": columns}
    return result


def public_metrics(panel):
    def total(name):
        values = panel[name].to_numpy(dtype="float64", na_value=np.nan)
        if not (np.isfinite(values) & (values >= 0)).all():
            raise ValueError(f"invalid public diagnostic {name}")
        return math.fsum(values)

    orders = int(total("pure_t_orders"))
    exhausted = int(total("pure_t_exhausted_orders"))
    output = {"pure_t_counts": {"orders": orders, "exhausted": exhausted},
              "pure_t_exhausted_rate": ratio(exhausted, orders), "public_aggressiveness": {}}
    for side in ("buy", "sell"):
        def sum_side(key):
            return total(f"public_aggressiveness_{key}_{side}")

        n = int(sum_side("orders"))
        l1 = int(sum_side("depth_consumption_l1_orders"))
        l2 = int(sum_side("depth_consumption_l1_l2_orders"))
        s = {"orders": n, "unclosed_orders": int(sum_side("unclosed_orders")),
             "depth_consumption_l1_orders": l1, "depth_consumption_l1_l2_orders": l2,
             "sweep_levels_max": int(panel[f"public_aggressiveness_sweep_levels_max_{side}"].max()) if n else None}
        for key, count in {
            "sweep_levels": n, "trade_legs": n, "leg_price_dispersion_ticks": n,
            "leg_price_dispersion_bps": n, "depth_consumption_l1": l1, "depth_consumption_l1_l2": l2,
        }.items():
            s[f"{key}_mean"] = ratio(sum_side(f"{key}_sum"), count)
        s["trade_legs_high_share"] = ratio(sum_side("trade_legs_ge3_orders"), n)
        s["sweep_levels_ge2_share"] = ratio(sum_side("sweep_levels_ge2_orders"), n)
        if not (0 <= l2 <= l1 <= n and 0 <= s["unclosed_orders"] <= n):
            raise ValueError(f"invalid aggressiveness denominators for {side}")
        output["public_aggressiveness"][side] = s
    if exhausted > orders or sum(s["orders"] for s in output["public_aggressiveness"].values()) != orders:
        raise ValueError("pure T depth and aggressiveness populations differ")
    return output


def correlations(x, y):
    x, y = x.align(y, join="inner")
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if len(x) < 3 or x.nunique() < 2 or y.nunique() < 2:
        return {"stocks": len(x), "ic": None, "rank_ic": None}
    return {"stocks": len(x), "ic": float(x.corr(y)), "rank_ic": float(x.rank().corr(y.rank()))}


def daily_correlations(panels, labels):
    result = {}
    for horizon, returns in labels.items():
        result[horizon] = {}
        for c in DEPTH:
            strict, public = (panels[m][c] for m in MODES)
            common = np.isfinite(strict) & np.isfinite(public)
            result[horizon][c] = {m: correlations(panels[m][c], returns) for m in MODES}
            result[horizon][c]["paired"] = {
                "strict": correlations(strict[common], returns),
                "public_qv": correlations(public[common], returns),
            }
    return result


def mean_correlations(daily):
    def mean_stats(rows):
        summary = {"stock_days": sum(row["stocks"] for row in rows)}
        for key in ("ic", "rank_ic"):
            valid = [r[key] for r in rows if r[key] is not None]
            summary[key] = ratio(math.fsum(valid), len(valid))
            summary[f"{key}_days"] = len(valid)
        return summary

    return {h: {c: {
        **{m: mean_stats([d[h][c][m] for d in daily]) for m in MODES},
        "paired": {m: mean_stats([d[h][c]["paired"][m] for d in daily]) for m in MODES},
    } for c in DEPTH} for h in daily[0]}


def other_factor_parity(panels):
    a, b = (panels[m] for m in MODES)
    if not a.index.equals(b.index) or len(a.columns) != 340 or not a.columns.equals(b.columns[:340]):
        raise ValueError("stock pool or native factor axis differs")
    columns = a.columns.difference(DEPTH)
    x, y = (panel[columns].to_numpy(dtype="float64", na_value=np.nan) for panel in (a, b))
    missing = np.isnan(x) & np.isnan(y)
    if np.isinf(x).any() or np.isinf(y).any() or not (missing | (x.view("uint64") == y.view("uint64"))).all():
        raise ValueError("non-depth factors or their missing masks differ")
    return int((~missing).sum())


def measure(work, mode):
    campaign = read_json(work / mode / "campaign-result.json")
    pointer = (work / mode / "guard.pointer").read_text(encoding="utf-8").strip()
    guard = read_json(Path(pointer))
    if (not campaign["complete"] or tuple(d["date"] for d in campaign["days"]) != DAYS
            or any(d["resumed"] or d["scored_stocks"] != d["rows"] for d in campaign["days"])
            or guard["exit_code"] != 0):
        raise ValueError(f"{mode}: require a complete fresh guarded campaign")
    usage = guard["resource_usage"]
    time = guard["business_command_timing"]
    result = {"wall_seconds": time["active_wall_seconds"], "raw_wall_seconds": time["raw_wall_seconds"],
              "cpu_seconds": usage["cpu_usage_seconds"], "memory_peak_bytes": usage["memory_peak_bytes"]}
    if any(value is None or not math.isfinite(value) or value <= 0 for value in result.values()):
        raise ValueError(f"{mode}: missing campaign resource evidence")
    return campaign["days"], result


def verify_wave_inputs(receipt, expected):
    def clock_signatures(day):
        return {ch: row["clock_source_sha256"] for ch, row in day["clock_receipts"].items()}

    if (receipt["rows"] != expected["rows"]
            or receipt["input_identities_sha256"] != expected["input_identities_sha256"]
            or clock_signatures(receipt) != clock_signatures(expected)):
        raise ValueError(f"{receipt['date']}: stock or channel clock fingerprint differs from Wave 14")


def label_bindings():
    import sse340_sources as source

    collection = source.read_json(LABEL_ROOT / "collection.json", LABEL_SHA)
    days = {r["date"]: r["artifacts"] for r in collection["days"] if r["date"] in DAYS}
    if (not collection["complete"] or set(days) != set(DAYS)
            or any(not set(HORIZONS) <= artifacts.keys() for artifacts in days.values())):
        raise ValueError("signed label collection lacks full Wave 14 date and horizon coverage")
    return days


def run(work, build, *, with_labels):
    from snapshot.account_sql import account_sql_limit

    for mode in MODES:
        target = work / mode
        campaign = read_json(target / "campaign.json")
        expected_paths = [str(target / d / "day.json") for d in DAYS]
        if campaign["days"] != expected_paths:
            raise ValueError(f"{mode}: campaign must contain exactly the five prepared Wave 14 dates")
        for day, path in zip(DAYS, expected_paths, strict=True):
            config = read_json(Path(path))
            store = config["store"]
            if (config["date"] != day or config.get("depth_mode", "strict") != mode
                    or store["backend"] != "s3" or store["bucket"] != "wenjie"
                    or store["endpoint"] != "http://127.0.0.1:9000"
                    or not re.fullmatch(rf"{PREFIX}[a-z0-9][a-z0-9-]{{0,31}}/{mode}", store["prefix"])):
                raise ValueError(f"{day}/{mode}: unsafe or mismatched ablation configuration")
    if account_sql_limit() != 2:
        raise ValueError("Wave 14 comparison requires the existing account SQL limit of 2")
    if with_labels:
        label_bindings()
    alias = read_json(Path.home() / ".mc/config.json")["aliases"]["usage"]
    if alias["url"].rstrip("/") != "http://127.0.0.1:9000":
        raise ValueError("unexpected Wenjie object store endpoint")
    env = {
        **os.environ, "AWS_ACCESS_KEY_ID": alias["accessKey"], "AWS_SECRET_ACCESS_KEY": alias["secretKey"],
        "AWS_REGION": "us-east-1", "SIRUI_OUTPUT_ROOT": str(work / "guard-output"),
        "SIRUI_SCRATCH_ROOT": str(work / "guard-scratch"), "SIRUI_GUARD_RUNTIME_ROOT": str(work / "guard-runtime"),
        "OPENBLAS_NUM_THREADS": "1",
    }
    env.pop("AWS_SESSION_TOKEN", None)
    driver = (build / "sse340_driver").resolve(strict=True)
    wave = read_json(WAVE)["factor_trials"]["factor-steady"]["days"]
    for mode in MODES:
        target = work / mode
        campaign = target / "campaign.json"
        guard = [
            sys.executable, str(ROOT / "scripts/run_guarded.py"), "--name", f"sse-public-qv-{mode}",
            "--cpu-quota", "1600%", "--memory-max", "100G", "--memory-high", "90G",
            "--memory-swap-max", "0", "--watchdog-timeout", "120", "--watchdog-cpu-progress",
            "--manifest-out", str(target / "guard.pointer"), "--log", str(target / "guard.log"),
            "--", str(driver), "campaign", str(campaign),
        ]
        with (target / "campaign-result.json").open("xb") as output:
            subprocess.run(guard, cwd=ROOT, env=env, stdout=output, check=True)
        receipts, _ = measure(work, mode)
        for receipt in receipts:
            verify_wave_inputs(receipt, wave[receipt["date"]])


def assess(work, with_labels):
    import sse340_sources as source

    wave = read_json(WAVE)["factor_trials"]["factor-steady"]["days"]
    receipts, timing = {}, {}
    for mode in MODES:
        receipts[mode], timing[mode] = measure(work, mode)
    labels_by_day = label_bindings() if with_labels else {}
    daily, all_panels = {}, {m: [] for m in MODES}
    for i, day in enumerate(DAYS):
        panels, details = {}, {}
        for mode in MODES:
            receipt = receipts[mode][i]
            verify_wave_inputs(receipt, wave[day])
            config = read_json(work / mode / day / "day.json")
            path = source.MOUNT / config["store"]["prefix"] / f"model328/shards/date={day}.parquet"
            panels[mode] = indexed(source.read_frame({"path": str(path), "sha256": receipt["panel_sha256"]}), day)
            if len(panels[mode]) != receipt["rows"]:
                raise ValueError(f"{day}/{mode}: panel row count differs from receipt")
            all_panels[mode].append(panels[mode])
            details[mode] = {k: receipt[k] for k in ("business_wall_seconds", "panel_sha256", "input_identities_sha256")}
        signed_labels = {}
        if with_labels:
            for h in HORIZONS:
                frame = indexed(source.read_frame(labels_by_day[day][h], columns=[
                    "date", "code", "horizon", "raw_return", "label_valid"]), day)
                if not frame.horizon.eq(h).all() or not frame.label_valid.isin([True, False]).all():
                    raise ValueError(f"{day}/{h}: invalid signed label horizon or validity mask")
                signed_labels[h] = frame.raw_return.astype(float).where(frame.label_valid)
        daily[day] = {
            "coverage": coverage(panels), **public_metrics(panels["public_qv"]),
            "correlations": daily_correlations(panels, signed_labels), "performance": details,
            "non_depth_finite_values_at_0_ulp": other_factor_parity(panels),
            "strict_wave14_panel_sha_match": details["strict"]["panel_sha256"] == wave[day]["panel_sha256"],
        }
    all_panels = {m: pd.concat(items, keys=DAYS, names=["date"]) for m, items in all_panels.items()}
    summary_coverage = coverage(all_panels)
    affected = [c for c in DEPTH if summary_coverage["strict"]["columns"][c]["nonzero"] == 0]
    return {
        "schema_version": "sse-public-qv-five-day-ablation-v1", "dates": DAYS, "depth_columns": DEPTH,
        "labels": {"sha256": LABEL_SHA, "column": "raw_return", "horizons": HORIZONS} if with_labels else None,
        "days": daily,
        "summary": {
            "coverage": summary_coverage, "strict_all_zero_or_missing_columns": affected,
            "expected_affected_columns": 14, "affected_count_matches_expected": len(affected) == 14,
            "public_finite_above_95_percent": summary_coverage["public_qv"]["finite_rate"] > .95,
            **public_metrics(all_panels["public_qv"]),
            "correlations": mean_correlations([d["correlations"] for d in daily.values()]),
            "performance": {**timing, "public_qv_minus_strict": {
                k: timing["public_qv"][k] - timing["strict"][k] for k in timing["strict"]}},
            "strict_matches_all_wave14_panel_shas": all(d["strict_wave14_panel_sha_match"] for d in daily.values()),
        },
    }


def markdown(report):
    summary = report["summary"]
    rows = ["# 沪市五连日深度对照", "",
            "| 日期 | strict 有限率 | public_qv 有限率 | 纯 T 订单数 | 耗尽率 |",
            "| --- | ---: | ---: | ---: | ---: |"]
    for day, row in (*report["days"].items(), ("五日合计", summary)):
        a, b = (row["coverage"][m]["finite_rate"] for m in MODES)
        rate = row["pure_t_exhausted_rate"]
        rate_text = "—" if rate is None else f"{rate:.2%}"
        rows.append(f"| {day} | {a:.2%} | {b:.2%} | {row['pure_t_counts']['orders']:,} | {rate_text} |")
    rows.extend(["", "## 五日汇总", "",
                 f"strict 无非零观测的列共 {len(summary['strict_all_zero_or_missing_columns'])} 列。",
                 "、".join(summary["strict_all_zero_or_missing_columns"]),
                 f"strict 的五个面板与 Wave 14 字节签名全部相同为 {summary['strict_matches_all_wave14_panel_shas']}。",
                 "", "| 模式 | 活跃墙钟（秒） | 核秒 | 峰值内存（GiB） |", "| --- | ---: | ---: | ---: |"])
    for mode, entry in summary["performance"].items():
        rows.append(f"| {mode} | {entry['wall_seconds']:.3f} | {entry['cpu_seconds']:.3f} | {entry['memory_peak_bytes']/2**30:.3f} |")
    rows.extend(["", "逐日墙钟含跨日重叠和发布等待。核秒与峰值内存由各模式的五日 guard 计量。",
                 "耗时差包含公开数量及纯 T 诊断的开销。", "",
                 "| 方向 | 订单 | 未闭合 | 扫两档及以上占比 | 一档消耗均值 | 两档消耗均值 | 腿数均值 | 价差均值（tick） |",
                 "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
    for side, entry in summary["public_aggressiveness"].items():
        metrics = [entry[k] for k in ("sweep_levels_ge2_share", "depth_consumption_l1_mean",
                   "depth_consumption_l1_l2_mean", "trade_legs_mean", "leg_price_dispersion_ticks_mean")]
        rendered = " | ".join("—" if value is None else f"{value:.4f}" for value in metrics)
        rows.append(f"| {side} | {entry['orders']:,} | {entry['unclosed_orders']:,} | {rendered} |")
    for horizon, columns in summary["correlations"].items():
        rows.extend(["", f"## {horizon} 收益标签", "",
                     "| 因子列 | strict 五日平均 RankIC | public_qv 五日平均 RankIC |",
                     "| --- | ---: | ---: |"])
        for c in DEPTH:
            if c.startswith(FOCUS):
                a, b = (columns[c][m]["rank_ic"] for m in MODES)
                cells = " | ".join("—" if value is None else f"{value:.5f}" for value in (a, b))
                rows.append(f"| {c} | {cells} |")
    if report["labels"] is None:
        rows.extend(["", "本轮未读取签收收益标签。"])
    rows.extend(["", "逐列非零率、分位数、均值、标准差及共同覆盖股票的 IC 见 JSON。"])
    return "\n".join(rows) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare", help="bind the archived Wave 14 plans to an isolated build and output prefix")
    prep.add_argument("--archive", required=True, type=Path)
    prep.add_argument("--build", required=True, type=Path)
    prep.add_argument("--work", required=True, type=Path)
    prep.add_argument("--tag", required=True)
    launch = commands.add_parser("run", help="execute both prepared campaigns serially under run_guarded.py")
    launch.add_argument("--work", required=True, type=Path)
    launch.add_argument("--build", required=True, type=Path)
    launch.add_argument("--labels", action="store_true", help="check the signed label collection before launch")
    assess_command = commands.add_parser("assess", help="independently read two completed campaigns and summarize their results")
    assess_command.add_argument("--work", required=True, type=Path)
    assess_command.add_argument("--labels", action="store_true", help="verify and join the signed same-day SSE returns")
    args = parser.parse_args(argv)
    work = args.work.resolve()
    if args.command == "prepare":
        prepare(args.archive, args.build, work, args.tag)
    elif args.command == "run":
        run(work, args.build, with_labels=args.labels)
    else:
        report = assess(work, args.labels)
        durable_json(work / "summary.json", report)
        durable_bytes(work / "summary.md", markdown(report).encode("utf-8"))


if __name__ == "__main__":
    main()
