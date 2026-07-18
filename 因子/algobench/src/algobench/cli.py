from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import pandas as pd
import yaml

from .bars import sample_bars
from .anchors.build import build_anchors
from .anchors.diagnostics import write_anchor_diagnostics
from .anchors.fetch import fetch_anchor_sources, fetch_wide_market_daily
from .anchors.rqdata_fetch import fetch_attention_prices, fetch_rqdata, run_attention_price_live_smoke
from .attention_panel import expected_attention_dates, merge_attention_period, period_dates
from .attention_parallel import run_attention_panel_parallel
from .config import BenchConfig, load_config
from .data import build_lifecycle, cache_valid, load_events, normalize_code, write_with_metadata
from .evalx.scorecard import build_scorecard
from .evalv2.events import run_events
from .evalv2.reliability import run_reliability
from .evalv2.registry import Registry
from .evalv2.report import assemble_scorecard_v2, empty_scorecard, merge_scorecard_rows, write_factor_reports
from .evalv2.selectivity import run_selectivity
from .evalv2.timescale import run_timescale
from .fuse import pca_fuse
from .litepanel import build_litepanel
from .methods import build_methods
from .methods.m6_gb import train_global_gb
from .paths import evalv2_config_path, evalv2_path, factor_registry_path, flags_path, lifecycle_path, panel_bucket_path, panel_day_path, eval_path, scorecard_v2_path
from .report import concat_existing, write_parquet
from .universe import build_wide_manifests


def main(argv: list[str] | None = None) -> int:
    _configure_console_encoding()
    parser = argparse.ArgumentParser(prog="python -m algobench.cli")
    parser.add_argument("command", choices=["run", "gb-train", "panel", "eval", "fuse", "all", "evalv2", "evalv2-report", "evalv2-registry", "evalv2-selectivity", "evalv2-events", "evalv2-timescale", "anchors-fetch", "market-fetch", "l1-fetch", "rqdata-fetch", "attention-price-fetch", "attention-panel", "attention-merge", "anchors-build", "anchor-diagnostics", "wide-manifest", "litepanel"])
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[2] / "configs" / "default.yaml"))
    parser.add_argument("--code", default="")
    parser.add_argument("--date", default="")
    parser.add_argument("--start-date", default="")
    parser.add_argument("--end-date", default="")
    parser.add_argument("--period", default="")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--compute-workers", type=int, default=8)
    parser.add_argument("--parser-threads", type=int, default=8)
    parser.add_argument(
        "--benchmark-sresp",
        action="store_true",
        help="measure optional SRESP L1 reconstruction without registering SRESP factors",
    )
    parser.add_argument("--codes", default="", help="comma-separated explicit code subset for bounded smoke runs")
    parser.add_argument("--factor", default="")
    parser.add_argument("--all", dest="evalv2_all", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--live-smoke", action="store_true", help="run the explicit 2-code x 3-day RQData API contract smoke")
    parser.add_argument(
        "--skip-availability",
        action="store_true",
        help="l1-fetch only: explicitly keep the default of no pilot L2 scan",
    )
    parser.add_argument(
        "--include-pilot-availability",
        action="store_true",
        help=(
            "l1-fetch only: opt in to the legacy explicit pilot availability "
            "scan; never required by the formal runner"
        ),
    )
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    if args.command in {"run", "all"}:
        run(cfg, code=args.code or None, date=args.date or None, force=args.force)
    if args.command in {"gb-train", "all"}:
        run_gb_train(cfg)
    if args.command in {"panel", "all"}:
        build_panels(cfg)
    if args.command in {"eval", "all"}:
        run_eval(cfg)
    if args.command in {"fuse", "all"}:
        run_fuse(cfg)
    if args.command == "evalv2":
        run_evalv2(cfg, factor=args.factor or None, all_factors=args.evalv2_all)
    if args.command == "evalv2-report":
        run_evalv2_report(cfg, factor=args.factor or None)
    if args.command == "evalv2-registry":
        run_evalv2_registry(cfg)
    if args.command == "evalv2-selectivity":
        run_evalv2_selectivity(cfg)
    if args.command == "evalv2-events":
        run_evalv2_events(cfg)
    if args.command == "evalv2-timescale":
        run_evalv2_timescale(cfg)
    if args.command == "anchors-fetch":
        run_anchors_fetch(cfg, force=args.force)
    if args.command == "market-fetch":
        run_market_fetch(cfg, force=args.force)
    if args.command == "l1-fetch":
        if args.skip_availability and args.include_pilot_availability:
            raise ValueError(
                "--skip-availability and --include-pilot-availability conflict"
            )
        return run_l1_fetch(
            cfg,
            force=args.force,
            include_pilot_availability=args.include_pilot_availability,
        )
    if args.command == "rqdata-fetch":
        return run_rqdata_fetch(cfg, force=args.force, live_smoke=args.live_smoke)
    if args.command == "attention-price-fetch":
        return run_attention_price_fetch(cfg, force=args.force, live_smoke=args.live_smoke)
    if args.command == "attention-panel":
        dates = _attention_cli_dates(
            cfg,
            date=args.date,
            start_date=args.start_date,
            end_date=args.end_date,
            period=args.period,
        )
        if args.code and args.codes:
            raise ValueError("attention-panel accepts --code or --codes, not both")
        codes = [args.code] if args.code else [item.strip() for item in args.codes.split(",") if item.strip()]
        result = run_attention_panel_parallel(
            cfg,
            dates=dates,
            codes=codes or None,
            workers=args.workers,
            compute_workers=args.compute_workers,
            parser_threads_per_stream=args.parser_threads,
            force=args.force,
            benchmark_sresp=args.benchmark_sresp,
        )
        print(
            f"attention-panel dates={len(result.dates)} processed={len(result.processed_dates)} "
            f"skipped={len(result.skipped_dates)} failed={len(result.failed_dates)}"
        )
        if result.failed_dates:
            return 1
    if args.command == "attention-merge":
        if not args.period:
            raise ValueError("attention-merge requires --period development|validation|holdout")
        snapshot, manifest = merge_attention_period(cfg, period=args.period)
        print(f"attention-merge snapshot={snapshot} manifest={manifest}")
    if args.command == "anchors-build":
        run_anchors_build(cfg)
    if args.command == "anchor-diagnostics":
        run_anchor_diagnostics(cfg)
    if args.command == "wide-manifest":
        run_wide_manifest(cfg)
    if args.command == "litepanel":
        run_litepanel(cfg, code=args.code or None, date=args.date or None, force=args.force)
    return 0


def _attention_cli_dates(
    cfg: BenchConfig,
    *,
    date: str,
    start_date: str,
    end_date: str,
    period: str,
) -> list[str]:
    modes = int(bool(date)) + int(bool(period)) + int(bool(start_date or end_date))
    if modes != 1:
        raise ValueError(
            "attention-panel requires exactly one of --date, --start-date/--end-date, or --period"
        )
    if date:
        return [str(date)]
    if period:
        return period_dates(cfg, period)
    if not start_date or not end_date:
        raise ValueError("attention-panel date range requires both --start-date and --end-date")
    return expected_attention_dates(cfg, start_date=start_date, end_date=end_date)


def iter_tasks(cfg: BenchConfig, *, code: str | None = None, date: str | None = None) -> list[tuple[str, str]]:
    codes = [normalize_code(code)] if code else [normalize_code(str(s["code"])) for s in cfg.stocks]
    dates = [date] if date else cfg.dates
    return [(c, d) for c in codes for d in dates]


def run(cfg: BenchConfig, *, code: str | None = None, date: str | None = None, force: bool = False) -> None:
    notes = []
    for code_i, date_i in iter_tasks(cfg, code=code, date=date):
        t0 = time.perf_counter()
        status = "ok"
        error = ""
        try:
            _run_one(cfg, code_i, date_i, force=force)
        except Exception as exc:  # batch mode should keep going and record failures
            status = "error"
            error = repr(exc)
        elapsed = time.perf_counter() - t0
        if status == "ok" and elapsed > float(cfg.raw["runtime"].get("max_stock_day_seconds", 0) or 0):
            status = "slow"
        notes.append({"code": code_i, "date": date_i, "status": status, "elapsed_seconds": elapsed, "error": error})
        print(f"{code_i} {date_i} {status} {elapsed:.2f}s {error}")
    _append_run_notes(cfg, notes)
    _write_timings(cfg, notes)


def _run_one(cfg: BenchConfig, code: str, date: str, *, force: bool) -> None:
    life_file = lifecycle_path(cfg.output_root, code, date)
    flags_file = flags_path(cfg.output_root, code, date)
    if (
        not force
        and bool(cfg.raw["runtime"].get("skip_existing", True))
        and cache_valid(flags_file, config_hash=cfg.config_hash)
        and cache_valid(life_file, config_hash=cfg.config_hash)
    ):
        return
    ev = load_events(code, date, cfg)
    if cache_valid(life_file, config_hash=cfg.config_hash) and not force:
        life = pd.read_parquet(life_file)
    else:
        life = build_lifecycle(ev, cfg)
        write_with_metadata(life, life_file, config_hash=cfg.config_hash)
    bars = sample_bars(ev, cfg)
    methods = build_methods(cfg.enabled_methods, {name: cfg.method_params(name) for name in cfg.enabled_methods})
    flags = life[["order_id"]].copy()
    day_rows = []
    bucket_rows = []
    work_life = life.copy()
    for method in methods:
        method_flags = method.order_flags(ev, work_life, None)
        if method_flags is not None and not method_flags.empty:
            new_cols = [c for c in method_flags.columns if c != "order_id" and c not in flags.columns]
            flags = flags.merge(method_flags[["order_id", *new_cols]], on="order_id", how="left")
            work_life = work_life.merge(method_flags[["order_id", *new_cols]], on="order_id", how="left")
        metrics = method.stock_metrics(ev, work_life, None, bars)
        if metrics is not None and not metrics.empty:
            day_rows.append(metrics)
        if hasattr(method, "bucket_metrics"):
            try:
                if method.name == "m3_ccp":
                    bucket = method.bucket_metrics(ev, work_life, bars)
                else:
                    bucket = method.bucket_metrics(ev)
                if bucket is not None and not bucket.empty:
                    bucket_rows.append(bucket)
            except TypeError:
                pass
    clean_flags = flags.copy()
    for col in [c for c in clean_flags.columns if c != "order_id"]:
        missing = clean_flags[col].isna()
        if missing.any():
            clean_flags.loc[missing, col] = False
    write_with_metadata(clean_flags, flags_file, config_hash=cfg.config_hash)
    if day_rows:
        day = _wide_merge(day_rows)
        write_parquet(day, cfg.output_root / "panel" / "days" / f"code={code}" / f"date={date}" / "metrics.parquet")
    if bucket_rows:
        bucket = _wide_merge(bucket_rows, keys=["code", "date", "bucket_ts"])
        write_parquet(bucket, cfg.output_root / "panel" / "buckets" / f"code={code}" / f"date={date}" / "metrics.parquet")


def build_panels(cfg: BenchConfig) -> None:
    day_paths = (cfg.output_root / "panel" / "days").glob("code=*/date=*/metrics.parquet")
    bucket_paths = (cfg.output_root / "panel" / "buckets").glob("code=*/date=*/metrics.parquet")
    day = concat_existing(day_paths)
    bucket = concat_existing(bucket_paths)
    if not day.empty:
        write_parquet(day, panel_day_path(cfg.output_root))
    if not bucket.empty:
        write_parquet(bucket, panel_bucket_path(cfg.output_root))


def run_gb_train(cfg: BenchConfig) -> None:
    frames = []
    locators = []
    for code, date in iter_tasks(cfg):
        life_file = lifecycle_path(cfg.output_root, code, date)
        flags_file = flags_path(cfg.output_root, code, date)
        if not life_file.exists() or not flags_file.exists():
            continue
        life = pd.read_parquet(life_file)
        flags = pd.read_parquet(flags_file)
        if "gb_seed_label" not in flags.columns:
            continue
        merged = life.merge(flags[[c for c in flags.columns if c in {"order_id", "gb_seed_label", "flag_ee_step1", "flag_ccp_sruns"}]], on="order_id", how="left")
        merged["code"] = code
        merged["date"] = date
        frames.append(merged)
        locators.append((code, date, life_file, flags_file))
    if not frames:
        return
    all_life = pd.concat(frames, ignore_index=True)
    scored, oos, rules, grayzone = train_global_gb(all_life, cfg.method_params("m6_gb"))
    write_parquet(oos, eval_path(cfg.output_root, "gb_oos.parquet"))
    write_parquet(rules, eval_path(cfg.output_root, "gb_rules.parquet"))
    write_parquet(grayzone, eval_path(cfg.output_root, "gb_grayzone.parquet"))
    for code, date, _life_file, flags_file in locators:
        part = scored[(scored["code"] == code) & (scored["date"] == date)][["order_id", "score_gb"]]
        if part.empty:
            continue
        flags = pd.read_parquet(flags_file)
        flags = flags.drop(columns=["score_gb"], errors="ignore").merge(part, on="order_id", how="left")
        write_with_metadata(flags, flags_file, config_hash=cfg.config_hash)
        life = pd.read_parquet(lifecycle_path(cfg.output_root, code, date))
        merged = life.merge(flags[["order_id", "score_gb", "gb_seed_label"]], on="order_id", how="left")
        amount = merged["submit_qty"].astype(float) * merged["submit_price_tick"].astype(float) / float(cfg.raw["runtime"].get("price_scale", 10000))
        gb_cols = {
            "gb__sum_p": float(merged["score_gb"].fillna(0).sum()),
            "gb__sum_p_amount": float((merged["score_gb"].fillna(0) * amount).sum()),
            "gb__seed_pos": int((merged["gb_seed_label"] == 1).sum()),
            "gb__seed_neg": int((merged["gb_seed_label"] == 0).sum()),
        }
        day_file = cfg.output_root / "panel" / "days" / f"code={code}" / f"date={date}" / "metrics.parquet"
        if day_file.exists():
            day = pd.read_parquet(day_file)
        else:
            day = pd.DataFrame([{"code": code, "date": date}])
        day = day.drop(columns=[c for c in gb_cols if c in day.columns], errors="ignore")
        for key, value in gb_cols.items():
            day[key] = value
        write_parquet(day, day_file)


def run_eval(cfg: BenchConfig) -> None:
    panel = pd.read_parquet(panel_day_path(cfg.output_root)) if panel_day_path(cfg.output_root).exists() else pd.DataFrame()
    scorecard = build_scorecard(panel, cfg.stocks, lags_days=[int(x) for x in cfg.raw["eval"]["stability"]["lags_days"]])
    threshold = _threshold_sensitivity(cfg)
    if not threshold.empty:
        write_parquet(threshold, eval_path(cfg.output_root, "threshold_sensitivity.parquet"))
        threshold_mean = threshold.groupby("method", as_index=False)["threshold_sensitivity_spearman"].mean()
        scorecard = scorecard.merge(threshold_mean, on="method", how="left")
    else:
        scorecard["threshold_sensitivity_spearman"] = 0.0
    scorecard["single_stock_day_seconds"] = _mean_stock_day_seconds(cfg)
    scorecard["threshold_sensitivity_spearman"] = scorecard["threshold_sensitivity_spearman"].fillna(0.0)
    write_parquet(scorecard, eval_path(cfg.output_root, "scorecard.parquet"))


def run_fuse(cfg: BenchConfig) -> None:
    panel_file = panel_day_path(cfg.output_root)
    if not panel_file.exists():
        return
    panel = pd.read_parquet(panel_file)
    fused, loadings = pca_fuse(panel)
    write_parquet(fused, eval_path(cfg.output_root, "fuse_scores.parquet"))
    write_parquet(loadings, eval_path(cfg.output_root, "fuse_loadings.parquet"))


def run_evalv2_registry(cfg: BenchConfig) -> None:
    registry = Registry.load(factor_registry_path())
    panel_file = panel_day_path(cfg.output_root)
    panel_columns: list[str] = []
    if panel_file.exists():
        panel_columns = list(pd.read_parquet(panel_file).columns)
    validation = registry.validate(panel_columns=panel_columns)
    scorecard = empty_scorecard(registry)
    out_path = write_parquet(scorecard, scorecard_v2_path(cfg.output_root))

    print(f"evalv2 registry: {len(registry.entries)} registered factors")
    print(f"consequence vars: {', '.join(registry.consequence_vars) if registry.consequence_vars else '(none)'}")
    if validation.missing_columns:
        print(f"missing panel columns: {', '.join(validation.missing_columns)}")
    else:
        print("missing panel columns: (none)")
    print(f"wrote {_display_path(out_path)}")


def run_evalv2_selectivity(cfg: BenchConfig) -> None:
    result = run_selectivity(cfg)
    print(f"selectivity rows: {len(result.matrix)}")
    print(f"scorecard rows: {len(result.scorecard)}")
    print(f"wrote {_display_path(result.output_path)}")
    print(f"heatmap {_display_path(result.figure_path)}")
    print(f"scorecard {_display_path(result.scorecard_path)}")


def run_evalv2_events(cfg: BenchConfig) -> None:
    result = run_events(cfg)
    print(f"event sign rows: {len(result.sign_table)}")
    print(f"event curve rows: {len(result.curves)}")
    print(f"wrote {_display_path(result.sign_table_path)}")
    print(f"curves {_display_path(result.curves_path)}")
    print(f"scorecard {_display_path(result.scorecard_path)}")
    print(f"calendar {_display_path(result.calendar_path)}")


def run_evalv2_timescale(cfg: BenchConfig) -> None:
    result = run_timescale(cfg)
    print(f"timescale profile rows: {len(result.profile)}")
    print("L3 mode: distribution fingerprint (KS/Wasserstein + permutation p)")
    print(f"profile {_display_path(result.profile_path)}")
    print(f"scorecard {_display_path(result.scorecard_path)}")


def run_evalv2(cfg: BenchConfig, *, factor: str | None = None, all_factors: bool = False) -> None:
    registry = Registry.load(factor_registry_path())
    factor_names = _selected_factors(registry, factor=factor, all_factors=all_factors)
    params = _load_evalv2_params()
    reliability = run_reliability(cfg, factor_names=factor_names if factor else None).table
    selectivity = _read_evalv2_table(cfg.output_root, "selectivity_matrix.parquet")
    contamination = _read_evalv2_table(cfg.output_root, "contamination_0924.parquet")
    events = _read_evalv2_table(cfg.output_root, "event_sign_table.parquet")
    timescale = _read_evalv2_table(cfg.output_root, "timescale_profile.parquet")
    updates = assemble_scorecard_v2(
        registry,
        selectivity_matrix=selectivity,
        contamination=contamination,
        event_sign_table=events,
        timescale_profile=timescale,
        reliability=reliability,
        params=params,
        factor_names=factor_names if factor else None,
    )
    if factor:
        existing = pd.read_parquet(scorecard_v2_path(cfg.output_root)) if scorecard_v2_path(cfg.output_root).exists() else pd.DataFrame()
        scorecard = merge_scorecard_rows(existing, updates, registry)
    else:
        scorecard = updates
    scorecard_path = write_parquet(scorecard, scorecard_v2_path(cfg.output_root))
    report_paths = write_factor_reports(
        scorecard,
        cfg.output_root,
        factor_names=factor_names if factor else None,
        selectivity_matrix=selectivity,
        event_sign_table=events,
        timescale_profile=timescale,
    )
    print(f"evalv2 factors: {len(factor_names) if factor else len(scorecard)}")
    print(f"scorecard {_display_path(scorecard_path)}")
    print(f"reports: {len(report_paths)}")
    for path in report_paths[:5]:
        print(f"- {_display_path(path)}")


def run_evalv2_report(cfg: BenchConfig, *, factor: str | None = None) -> None:
    registry = Registry.load(factor_registry_path())
    factor_names = _selected_factors(registry, factor=factor, all_factors=True) if factor else None
    scorecard_path = scorecard_v2_path(cfg.output_root)
    if scorecard_path.exists():
        scorecard = pd.read_parquet(scorecard_path)
    else:
        scorecard = assemble_scorecard_v2(registry, params=_load_evalv2_params(), factor_names=factor_names)
        write_parquet(scorecard, scorecard_path)
    selectivity = _read_evalv2_table(cfg.output_root, "selectivity_matrix.parquet")
    events = _read_evalv2_table(cfg.output_root, "event_sign_table.parquet")
    timescale = _read_evalv2_table(cfg.output_root, "timescale_profile.parquet")
    paths = write_factor_reports(
        scorecard,
        cfg.output_root,
        factor_names=factor_names,
        selectivity_matrix=selectivity,
        event_sign_table=events,
        timescale_profile=timescale,
    )
    print(f"reports: {len(paths)}")
    for path in paths[:8]:
        print(f"- {_display_path(path)}")


def run_anchors_fetch(cfg: BenchConfig, *, force: bool = False) -> None:
    manifest = fetch_anchor_sources(cfg, force=force)
    print(f"anchors fetch manifest: {_display_path(manifest)}")


def run_market_fetch(cfg: BenchConfig, *, force: bool = False) -> None:
    result = fetch_wide_market_daily(cfg, force=force)
    print(f"market rows: {result.rows}")
    print(f"cached files: {result.cached}")
    print(f"fetched files: {result.fetched}")
    print(f"failed codes: {result.failed}")
    print(f"manifest {_display_path(result.manifest_path)}")
    if result.warnings:
        print("market fetch warnings:")
        for warning in result.warnings[:20]:
            print(f"- {warning}")


def run_l1_fetch(
    cfg: BenchConfig,
    *,
    force: bool = False,
    include_pilot_availability: bool = False,
) -> int:
    from .anchors.l1_fetch import fetch_l1_reference

    result = fetch_l1_reference(
        cfg,
        force=force,
        include_availability=include_pilot_availability,
    )
    total = [*result.records, *result.adjusted_records]
    failed = [item for item in total if item.status == "failed"]
    print(f"l1 batches: {len(total)}")
    print(f"l1 rows: {sum(item.rows for item in total if item.status != 'failed')}")
    print(f"l1 preflight: {'passed' if result.passed else 'FAILED'}")
    print(f"manifest {_display_path(result.manifest_path)}")
    print(f"adjusted manifest {_display_path(result.adjusted_manifest_path)}")
    for item in failed:
        print(f"- failed {item.dataset}/{item.batch_key}: {item.error}")
    for warning in result.warnings:
        print(f"- {warning}")
    return 0 if result.passed else 2


def run_rqdata_fetch(cfg: BenchConfig, *, force: bool = False, live_smoke: bool = False) -> int:
    result = fetch_rqdata(cfg, force=force, live_smoke=live_smoke)
    print(f"rqdata batches: {len(result.records)}")
    print(f"rqdata preflight: {'passed' if result.passed else 'FAILED'}")
    print(f"manifest {_display_path(result.manifest_path)}")
    if result.warnings:
        print("rqdata warnings:")
        for warning in result.warnings:
            print(f"- {warning}")
    return 0 if result.passed else 2


def run_attention_price_fetch(cfg: BenchConfig, *, force: bool = False, live_smoke: bool = False) -> int:
    if live_smoke:
        result = run_attention_price_live_smoke(cfg, force=force)
        print(f"attention price smoke: {'passed' if result.passed else 'FAILED'}")
        print(f"codes: {', '.join(result.codes)}")
        print(f"dates: {result.dates[0]} to {result.dates[-1]}")
        print(f"suspended stock-day: {result.suspended_code} {result.suspended_date}")
        print(f"rows: {result.rows}")
        print(f"parquet {_display_path(result.parquet_path)}")
        print(f"manifest {_display_path(result.manifest_path)}")
        for warning in result.warnings:
            print(f"- {warning}")
        return 0 if result.passed else 2
    result = fetch_attention_prices(cfg, force=force)
    print(f"attention adjusted prices: {'passed' if result.passed else 'INCOMPLETE'}")
    print(f"range: {result.start} to {result.end}")
    print(f"codes: {result.codes}")
    print(f"rows: {result.rows}")
    print(f"batches: {len(result.records)}")
    print(f"manifest {_display_path(result.manifest_path)}")
    for warning in result.warnings:
        print(f"- {warning}")
    return 0 if result.passed else 2


def run_anchors_build(cfg: BenchConfig) -> None:
    result = build_anchors(cfg)
    print(f"anchor_stock_day rows: {len(result.stock_day)}")
    print(f"anchor_stock_static rows: {len(result.stock_static)}")
    print(f"quant default seats: {len(result.quant_seats.default_names)}")
    if result.warnings:
        print("anchor build warnings:")
        for warning in result.warnings:
            print(f"- {warning}")


def run_anchor_diagnostics(cfg: BenchConfig) -> None:
    result = write_anchor_diagnostics(cfg.output_root)
    print(f"anchor_active rows: {result.active_rows}")
    print(f"anchor_passive rows: {result.passive_rows}")
    print(f"anchor_noise rows: {result.noise_rows}")
    print(f"diagnostics {_display_path(result.path)}")


def run_wide_manifest(cfg: BenchConfig) -> None:
    params = cfg.raw.get("wide_manifest", {})
    result = build_wide_manifests(
        output_root=cfg.output_root,
        universe_file=cfg.raw.get("universe", {}).get("universe_file"),
        calendar_file=cfg.raw.get("universe", {}).get("calendar_file"),
        min_listing_age_days=int(params.get("min_listing_age_days", 60)),
        event_window_days=int(params.get("event_window_days", 10)),
        baseline_days_per_month=int(params.get("baseline_days_per_month", 5)),
    )
    print(f"universe rows: {len(result.universe)}")
    print(f"calendar rows: {len(result.calendar)}")
    print(f"universe {_display_path(result.universe_path)}")
    print(f"calendar {_display_path(result.calendar_path)}")
    print(f"manifest {_display_path(result.manifest_path)}")
    if result.warnings:
        print("wide manifest warnings:")
        for warning in result.warnings:
            print(f"- {warning}")


def run_litepanel(cfg: BenchConfig, *, code: str | None = None, date: str | None = None, force: bool = False) -> None:
    result = build_litepanel(cfg, code=code, date=date, force=force)
    for row in result.run_notes:
        print(f"{row['code']} {row['date']} {row['status']} {float(row['elapsed_seconds']):.2f}s {row['error']}")
    print(f"litepanel rows: {len(result.panel)}")
    print(f"wrote {_display_path(result.output_path)}")
    print(f"manifest {_display_path(result.manifest_path)}")
    if result.warnings:
        print("litepanel warnings:")
        for warning in result.warnings:
            print(f"- {warning}")


def _selected_factors(registry: Registry, *, factor: str | None, all_factors: bool) -> list[str]:
    if factor:
        registry.get(factor)
        return [factor]
    return registry.factor_names()


def _read_evalv2_table(output_root: Path, name: str) -> pd.DataFrame:
    path = evalv2_path(output_root, name)
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def _load_evalv2_params() -> dict:
    path = evalv2_config_path()
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


def _configure_console_encoding() -> None:
    for stream_name in ("stdout", "stderr"):
        reconfigure = getattr(getattr(sys, stream_name), "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def _wide_merge(frames: list[pd.DataFrame], keys: list[str] | None = None) -> pd.DataFrame:
    keys = keys or ["code", "date"]
    out = frames[0].copy()
    for frame in frames[1:]:
        overlap = [c for c in frame.columns if c in out.columns and c not in keys]
        out = out.merge(frame.drop(columns=overlap), on=keys, how="outer")
    return out


def _append_run_notes(cfg: BenchConfig, rows: list[dict]) -> None:
    path = cfg.output_root.parent / "RUN_NOTES.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "",
        f"## Run {pd.Timestamp.now().isoformat(timespec='seconds')}",
        f"- config: {cfg.path}",
        f"- config_hash: {cfg.config_hash}",
    ]
    for row in rows:
        lines.append(f"- {row['code']} {row['date']}: {row['status']} {row['elapsed_seconds']:.2f}s {row['error']}")
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def _write_timings(cfg: BenchConfig, rows: list[dict]) -> None:
    if not rows:
        return
    path = eval_path(cfg.output_root, "timings.parquet")
    new = pd.DataFrame(rows)
    if path.exists():
        old = pd.read_parquet(path)
        new = pd.concat([old, new], ignore_index=True)
    new = new.drop_duplicates(["code", "date"], keep="last")
    write_parquet(new, path)


def _mean_stock_day_seconds(cfg: BenchConfig) -> float:
    path = eval_path(cfg.output_root, "timings.parquet")
    if not path.exists():
        return 0.0
    timings = pd.read_parquet(path)
    if timings.empty or "elapsed_seconds" not in timings:
        return 0.0
    ok = timings[timings["status"].astype(str).isin(["ok", "slow"])] if "status" in timings else timings
    if ok.empty:
        ok = timings
    return float(pd.to_numeric(ok["elapsed_seconds"], errors="coerce").dropna().mean() or 0.0)


def _threshold_sensitivity(cfg: BenchConfig) -> pd.DataFrame:
    thresholds = [float(x) for x in cfg.raw.get("eval", {}).get("stability", {}).get("threshold_fast_window_s", [])]
    if len(thresholds) < 2:
        return pd.DataFrame()
    metric_rows = []
    for code, date in iter_tasks(cfg):
        life_file = lifecycle_path(cfg.output_root, code, date)
        if not life_file.exists():
            continue
        life = pd.read_parquet(life_file)
        if life.empty:
            continue
        cancel_ts = pd.to_datetime(life["cancel_ts"], errors="coerce")
        submit_ts = pd.to_datetime(life["submit_ts"], errors="coerce")
        lag_s = (cancel_ts - submit_ts).dt.total_seconds()
        cancelled = life["end_state"].astype(str).isin(["cancelled", "partial_cancelled"])
        for threshold in thresholds:
            metric_rows.append(
                {
                    "code": code,
                    "date": date,
                    "threshold_s": threshold,
                    "ee__step1_share": float((cancel_ts.notna() & lag_s.ge(0) & lag_s.lt(threshold)).mean()),
                    "ccp__fleet": float((cancelled & life["life_s"].astype(float).lt(threshold)).sum()),
                }
            )
    metrics = pd.DataFrame(metric_rows)
    if metrics.empty:
        return pd.DataFrame()
    rows = []
    methods = ["ee__step1_share", "ccp__fleet"]
    for method in methods:
        for date, part in metrics.groupby("date"):
            pivot = part.pivot_table(index="code", columns="threshold_s", values=method, aggfunc="mean")
            cols = list(pivot.columns)
            for i, left in enumerate(cols):
                for right in cols[i + 1 :]:
                    corr = pivot[left].corr(pivot[right], method="spearman")
                    rows.append(
                        {
                            "method": method,
                            "date": date,
                            "threshold_left_s": float(left),
                            "threshold_right_s": float(right),
                            "threshold_sensitivity_spearman": float(corr) if pd.notna(corr) else 0.0,
                        }
                    )
    return pd.DataFrame(rows)


if __name__ == "__main__":
    raise SystemExit(main())
