from __future__ import annotations

import argparse
from dataclasses import dataclass
import sys
import time
from pathlib import Path

import pandas as pd

from .aggregate import collect_evidence_matrix, summarize_evidence_matrix, write_aggregate_report
from .batch import CORE_OUTPUTS, DEFAULT_EXPAND_UNIVERSE, build_expand_universe, make_batch_manifest, update_manifest_status, write_batch_manifest
from .book_replay import replay_best_quotes
from .cases import case_event_tables, select_run_cases
from .events import events_from_tables, load_day_events, normalize_code, write_parquet
from .lifecycle import build_lifecycle, conservation_report
from .paths import DEFAULT_OUTPUT_ROOT, ensure_snapshot_on_path, output_dir
from .hazard import response_hazard
from .periodicity import clock_periodicity, timestamp_resolution_diagnostics
from .plots import (
    plot_case_timeline,
    plot_clock_periodicity,
    plot_cross_section,
    plot_response_hazard,
    plot_runs_in_process,
    plot_runs_sensitivity,
)
from .report import write_evidence_report
from .runs import build_runs
from .runs_metric import run_stats_table, runs_in_process, sweep_runs
from .validate import cross_method_consistency, stability_report, synthetic_recovery_experiment


@dataclass(frozen=True)
class LowlatEvidenceConsumer:
    """Picklable scheduler consumer for one preloaded stock-day."""

    task_options: dict[tuple[str, str], dict[str, object]]
    output_root: str
    no_slim: bool
    with_hazard: bool
    skip_cases: bool

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput

        options = self.task_options[(item.date, item.code)]
        tier = str(options.get("tier", "B") or "B")
        task_args = argparse.Namespace(
            code=item.code,
            date=item.date,
            output_root=self.output_root,
            save=True,
            tier=tier,
            stratum=str(options.get("stratum", "")),
            slim=bool(options.get("slim", False)),
            no_slim=self.no_slim,
            skip_hazard=(not self.with_hazard) if tier == "A" else True,
            skip_sweep_runs=tier == "B",
            skip_cases=self.skip_cases,
            link_window_ms=100,
            qty_tol=0.0,
        )
        full_events = events_from_tables(
            item.order,
            item.trade,
            item.cancel,
            continuous_only=False,
        )
        run_evidence_from_events(task_args, full_events)
        out = output_dir(item.code, item.date, output_root=self.output_root)
        artifacts = tuple(
            str(out / name) for name in CORE_OUTPUTS if (out / name).exists()
        )
        return ConsumerOutput(artifact_paths=artifacts)


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="H&S low-latency trace detection for A-share Level-2 events.")
    sub = parser.add_subparsers(dest="command")
    diagnose = sub.add_parser("diagnose")
    diagnose.add_argument("--code", required=True)
    diagnose.add_argument("--date", required=True)
    diagnose.add_argument("--output-root", default=None)
    diagnose.add_argument("--save", action="store_true")

    evidence = sub.add_parser("evidence")
    evidence.add_argument("--code", required=True)
    evidence.add_argument("--date", required=True)
    evidence.add_argument("--output-root", default=None)
    evidence.add_argument("--save", action="store_true")
    evidence.add_argument("--tier", choices=["A", "B"], default=None, help="A runs full modules except cross-clusterlob; B runs core modules only.")
    evidence.add_argument("--stratum", default="", help="Optional liquidity stratum label persisted to sample_metadata.parquet.")
    evidence.add_argument("--slim", action="store_true", help="Drop bulky lifecycle list columns; raw event rows are never persisted.")
    evidence.add_argument("--skip-hazard", action="store_true", help="Skip HS2 hazard for faster multi-day stability runs.")
    evidence.add_argument("--skip-sweep-runs", action="store_true", help="Skip HS3 sensitivity grid.")
    evidence.add_argument("--skip-cases", action="store_true", help="Skip case-event tables and case plots.")
    evidence.add_argument("--link-window-ms", type=int, default=100)
    evidence.add_argument("--qty-tol", type=float, default=0.0)

    stability = sub.add_parser("stability")
    stability.add_argument("--code", required=True)
    stability.add_argument("--dates", required=True, help="Comma-separated YYYY-MM-DD dates with saved evidence outputs.")
    stability.add_argument("--output-root", default=None)
    stability.add_argument("--save", action="store_true")

    cross = sub.add_parser("cross-clusterlob")
    cross.add_argument("--code", required=True)
    cross.add_argument("--date", required=True)
    cross.add_argument("--output-root", default=None, help="lowlat output root")
    cross.add_argument(
        "--clusterlob-root",
        default=str(DEFAULT_OUTPUT_ROOT.parent / "clusterlob"),
        help="ClusterLOB outputs root containing <code>/<date>/clustered_orders.parquet",
    )
    cross.add_argument("--save", action="store_true")

    synth = sub.add_parser("synthetic-recovery")
    synth.add_argument("--code", required=True)
    synth.add_argument("--date", required=True)
    synth.add_argument("--output-root", default=None)
    synth.add_argument("--n-runs", type=int, default=3)
    synth.add_argument("--n-orders-per-run", type=int, default=5)
    synth.add_argument("--side", default="B", choices=["B", "S"])
    synth.add_argument("--qty", type=int, default=100)
    synth.add_argument("--link-lag-ms", type=int, default=10)
    synth.add_argument("--run-spacing-ms", type=int, default=1000)
    synth.add_argument("--save", action="store_true")

    report = sub.add_parser("report")
    report.add_argument("--code", required=True)
    report.add_argument("--date", required=True)
    report.add_argument("--output-root", default=None)

    aggregate = sub.add_parser("aggregate")
    aggregate.add_argument("--codes", default=None, help="Optional comma-separated codes. Defaults to all saved code=* outputs.")
    aggregate.add_argument("--dates", default=None, help="Optional comma-separated YYYY-MM-DD dates. Defaults to all saved date=* outputs.")
    aggregate.add_argument("--output-root", default=None)
    aggregate.add_argument("--save", action="store_true")
    aggregate.add_argument("--universe-config", default=str(DEFAULT_EXPAND_UNIVERSE), help="Optional expand_universe.yaml for tier/stratum metadata.")

    batch = sub.add_parser("batch-evidence")
    batch.add_argument("--dates", default=None, help="Comma-separated exact dates; required unless universe-config supplies dates.")
    batch.add_argument("--codes", default=None, help="Comma-separated exact codes; required unless universe-config supplies stocks.")
    batch.add_argument("--output-root", default=None)
    batch.add_argument("--no-skip-existing", action="store_true")
    batch.add_argument("--with-hazard", action="store_true", help="Compute HS2 hazard in batch runs. Default skips it for speed.")
    batch.add_argument("--universe-config", default=None, help="expand_universe.yaml; when omitted, both --codes and --dates are required.")
    batch.add_argument("--slim", action="store_true", help="Force slim output for all batch samples.")
    batch.add_argument("--no-slim", action="store_true", help="Disable Tier-B default slim output.")
    batch.add_argument("--skip-cases", action="store_true", help="Skip case rendering in batch runs.")
    batch.add_argument("--execute", action="store_true", help="Actually run evidence tasks. Without this, only writes the manifest.")
    batch.add_argument("--no-refresh-aggregate", action="store_true")
    batch.add_argument("--extract-workers", type=int, default=None)
    batch.add_argument("--compute-workers", type=int, default=None)

    universe = sub.add_parser("expand-universe")
    universe.add_argument("--anchor-date", default="2024-01-02")
    universe.add_argument("--codes", required=True, help="Comma-separated candidate codes; counted by one streamed order-table query.")
    universe.add_argument("--dates", required=True, help="Comma-separated exact dates to store in the universe config.")
    universe.add_argument("--path", default=str(DEFAULT_EXPAND_UNIVERSE))
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 1
    if args.command == "diagnose":
        return run_diagnose(args)
    if args.command == "evidence":
        return run_evidence(args)
    if args.command == "stability":
        return run_stability(args)
    if args.command == "cross-clusterlob":
        return run_cross_clusterlob(args)
    if args.command == "synthetic-recovery":
        return run_synthetic_recovery(args)
    if args.command == "report":
        return run_report(args)
    if args.command == "aggregate":
        return run_aggregate(args)
    if args.command == "batch-evidence":
        return run_batch_evidence(args)
    if args.command == "expand-universe":
        return run_expand_universe(args)
    parser.print_help()
    return 1


def run_diagnose(args: argparse.Namespace) -> int:
    events = load_day_events(args.code, args.date, continuous_only=True)
    subsecond, delta_hist = timestamp_resolution_diagnostics(events)
    summary = subsecond.attrs["summary"]
    print(summary.to_string(index=False))
    if args.save:
        out = _out(args)
        write_parquet(summary, out / "timestamp_resolution_summary.parquet")
        write_parquet(subsecond, out / "timestamp_subsecond_hist.parquet")
        write_parquet(delta_hist, out / "timestamp_delta_hist.parquet")
        print(f"saved: {out}")
    return 0


def run_evidence(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    full_events = load_day_events(args.code, args.date, continuous_only=False)
    return run_evidence_from_events(
        args,
        full_events,
        load_seconds=time.perf_counter() - started,
    )


def run_evidence_from_events(
    args: argparse.Namespace,
    full_events: pd.DataFrame,
    *,
    load_seconds: float = 0.0,
) -> int:
    """Run evidence computation without performing any database access."""
    tier = getattr(args, "tier", None)
    if tier == "B":
        args.skip_hazard = True
        args.skip_sweep_runs = True
        if not getattr(args, "no_slim", False):
            args.slim = True
    timings: list[dict[str, object]] = []
    evidence_started = time.perf_counter()
    timings.append(
        {
            "module": "load_day_events",
            "elapsed_seconds": float(load_seconds),
            "skipped": load_seconds == 0.0,
        }
    )
    events = full_events[full_events["phase"] == "cont"].reset_index(drop=True)
    events["event_pos"] = range(len(events))
    step_started = time.perf_counter()
    subsecond, delta_hist = timestamp_resolution_diagnostics(events)
    summary = subsecond.attrs["summary"]
    timings.append(_timing_row("timestamp_diagnostics", step_started))
    step_started = time.perf_counter()
    lifecycle = build_lifecycle(full_events)
    timings.append(_timing_row("build_lifecycle", step_started))
    step_started = time.perf_counter()
    cons = conservation_report(lifecycle, full_events)
    timings.append(_timing_row("conservation_report", step_started))
    step_started = time.perf_counter()
    periodicity = clock_periodicity(events, resolution_ms=int(summary["inferred_resolution_ms"].iloc[0]))
    timings.append(_timing_row("clock_periodicity", step_started))
    if getattr(args, "skip_hazard", False):
        hazard = None
        timings.append(_timing_row("response_hazard", time.perf_counter(), skipped=True))
    else:
        step_started = time.perf_counter()
        hazard = response_hazard(
            full_events,
            lifecycle,
            bin_ms=max(1, int(summary["inferred_resolution_ms"].iloc[0])),
            analysis_phase="cont",
        )
        timings.append(_timing_row("response_hazard", step_started))
    step_started = time.perf_counter()
    runs, links = build_runs(
        full_events,
        lifecycle,
        link_window_ms=int(getattr(args, "link_window_ms", 100)),
        qty_tol=float(getattr(args, "qty_tol", 0.0)),
        seed_phase="cont",
    )
    timings.append(_timing_row("build_runs", step_started))
    step_started = time.perf_counter()
    rip = runs_in_process(runs)
    stats = run_stats_table(runs)
    timings.append(_timing_row("runs_metrics", step_started))
    if getattr(args, "skip_sweep_runs", False):
        sensitivity = _empty_sensitivity()
        timings.append(_timing_row("sweep_runs", time.perf_counter(), skipped=True))
    else:
        step_started = time.perf_counter()
        sensitivity = sweep_runs(full_events, lifecycle, seed_phase="cont")
        timings.append(_timing_row("sweep_runs", step_started))
    cases = _empty_cases()
    case_events = _empty_case_events()
    if not getattr(args, "skip_cases", False):
        step_started = time.perf_counter()
        cases = select_run_cases(runs)
        timings.append(_timing_row("select_cases", step_started))
    else:
        timings.append(_timing_row("select_cases", time.perf_counter(), skipped=True))
    print(summary.to_string(index=False))
    print(cons.to_string(index=False))
    print(stats.to_string(index=False))
    if args.save:
        out = _out(args)
        figs = out / "figs"
        metadata = _sample_metadata(
            full_events,
            links,
            tier=tier or ("B" if getattr(args, "skip_hazard", False) else "A"),
            stratum=getattr(args, "stratum", ""),
        )
        if not getattr(args, "skip_cases", False):
            step_started = time.perf_counter()
            quotes = replay_best_quotes(full_events, strict=False)
            case_events = case_event_tables(full_events, cases, quotes=quotes)
            timings.append(_timing_row("case_event_tables", step_started))
        else:
            timings.append(_timing_row("case_event_tables", time.perf_counter(), skipped=True))
        lifecycle_to_save = _slim_lifecycle(lifecycle) if getattr(args, "slim", False) else lifecycle
        timings.append({"module": "total_before_write", "elapsed_seconds": time.perf_counter() - evidence_started, "skipped": False})
        timing_df = pd.DataFrame(timings)
        tables = [
            ("timestamp_resolution_summary.parquet", summary),
            ("timestamp_subsecond_hist.parquet", subsecond),
            ("timestamp_delta_hist.parquet", delta_hist),
            ("lifecycle.parquet", lifecycle_to_save),
            ("lifecycle_conservation.parquet", cons),
            ("sample_metadata.parquet", metadata),
            ("module_timings.parquet", timing_df),
            ("periodicity.parquet", periodicity),
            ("runs.parquet", runs),
            ("run_links.parquet", links),
            ("runs_in_process.parquet", rip),
            ("run_stats_table.parquet", stats),
            ("runs_sensitivity.parquet", sensitivity),
            ("case_candidates.parquet", cases),
            ("case_events.parquet", case_events),
        ]
        for name, df in [
            *tables,
        ]:
            write_parquet(df, out / name)
        if hazard is not None:
            write_parquet(hazard, out / "hazard.parquet")
        plot_clock_periodicity(periodicity, path=figs / "clock_periodicity_ms.png")
        if hazard is not None:
            plot_response_hazard(hazard, path=figs / "response_hazard.png")
        plot_runs_in_process(rip, path=figs / "runs_in_process.png")
        if not sensitivity.empty:
            plot_runs_sensitivity(sensitivity, path=figs / "runs_sensitivity.png")
        if not case_events.empty:
            case_dir = figs / "cases"
            for case_rank, part in case_events.groupby("case_rank"):
                run_id = int(part["run_id"].iloc[0])
                plot_case_timeline(part, path=case_dir / f"case_{int(case_rank):02d}_run_{run_id}.png")
        write_evidence_report(out, code=normalize_code(args.code), date=args.date)
        print(f"saved: {out}")
    return 0


def run_stability(args: argparse.Namespace) -> int:
    dates = [x.strip() for x in str(args.dates).split(",") if x.strip()]
    root = Path(args.output_root) if args.output_root else DEFAULT_OUTPUT_ROOT
    daily, summary = stability_report(output_root=root, code=normalize_code(args.code), dates=dates)
    print(daily.to_string(index=False))
    print(summary.to_string(index=False))
    if args.save:
        out = Path(root) / f"code={normalize_code(args.code)}" / "stability"
        write_parquet(daily, out / "stability_daily.parquet")
        write_parquet(summary, out / "stability_summary.parquet")
        print(f"saved: {out}")
    return 0


def run_cross_clusterlob(args: argparse.Namespace) -> int:
    code = normalize_code(args.code)
    lowlat_root = Path(args.output_root) if args.output_root else DEFAULT_OUTPUT_ROOT
    day = lowlat_root / f"code={code}" / f"date={args.date}"
    runs_path = day / "runs.parquet"
    clustered_path = Path(args.clusterlob_root) / code / args.date / "clustered_orders.parquet"
    if not runs_path.exists():
        raise FileNotFoundError(runs_path)
    if not clustered_path.exists():
        raise FileNotFoundError(clustered_path)
    runs = pd.read_parquet(runs_path)
    clustered = pd.read_parquet(clustered_path)
    detail, summary = cross_method_consistency(runs, clustered)
    print(summary.to_string(index=False))
    if args.save:
        out = day / "cross_method"
        write_parquet(detail, out / "clusterlob_run_consistency_detail.parquet")
        write_parquet(summary, out / "clusterlob_run_consistency_summary.parquet")
        print(f"saved: {out}")
    return 0


def run_synthetic_recovery(args: argparse.Namespace) -> int:
    code = normalize_code(args.code)
    events = load_day_events(code, args.date, continuous_only=True)
    result = synthetic_recovery_experiment(
        events,
        n_runs=int(args.n_runs),
        n_orders_per_run=int(args.n_orders_per_run),
        side=args.side,
        qty=int(args.qty),
        link_lag_ms=int(args.link_lag_ms),
        run_spacing_ms=int(args.run_spacing_ms),
    )
    print(result["summary"].to_string(index=False))
    if args.save:
        out = _out(args) / "synthetic_recovery"
        write_parquet(result["truth"], out / "synthetic_truth.parquet")
        write_parquet(result["detail"], out / "synthetic_recovery_detail.parquet")
        write_parquet(result["summary"], out / "synthetic_recovery_summary.parquet")
        print(f"saved: {out}")
    return 0


def run_report(args: argparse.Namespace) -> int:
    code = normalize_code(args.code)
    root = Path(args.output_root) if args.output_root else DEFAULT_OUTPUT_ROOT
    day = root / f"code={code}" / f"date={args.date}"
    path = write_evidence_report(day, code=code, date=args.date)
    print(f"saved: {path}")
    return 0


def run_aggregate(args: argparse.Namespace) -> int:
    root = Path(args.output_root) if args.output_root else DEFAULT_OUTPUT_ROOT
    codes = _split_csv(args.codes)
    dates = _split_csv(args.dates)
    universe_config = Path(args.universe_config) if getattr(args, "universe_config", None) else None
    matrix = collect_evidence_matrix(root, codes=codes, dates=dates, universe_config=universe_config if universe_config and universe_config.exists() else None)
    summary = summarize_evidence_matrix(matrix)
    print(summary.to_string(index=False))
    if len(matrix):
        preview_cols = [
            "code",
            "date",
            "events",
            "all_peak_ms",
            "runs",
            "long_message_share",
            "mean_runs_in_process",
            "core_artifacts_complete",
        ]
        have = [c for c in preview_cols if c in matrix.columns]
        print(matrix[have].to_string(index=False))
    if args.save:
        out = root / "aggregate"
        write_parquet(matrix, out / "evidence_matrix.parquet")
        write_parquet(matrix, out / "cross_section_evidence_matrix.parquet")
        write_parquet(summary, out / "aggregate_summary.parquet")
        plot_cross_section(matrix, output_dir=out)
        report_path = write_aggregate_report(root, matrix, summary)
        print(f"saved: {out}")
        print(f"report: {report_path}")
    return 0


def run_batch_evidence(
    args: argparse.Namespace,
    *,
    extraction_executor_factory=None,
    compute_executor_factory=None,
) -> int:
    root = Path(args.output_root) if args.output_root else DEFAULT_OUTPUT_ROOT
    dates = _split_csv(args.dates)
    codes = _split_csv(args.codes)
    manifest = make_batch_manifest(
        dates=dates,
        codes=codes,
        output_root=root,
        skip_existing=not bool(args.no_skip_existing),
        universe_config=args.universe_config,
    )
    manifest_path = write_batch_manifest(manifest, root)
    preview = [c for c in ["code", "date", "tier", "stratum", "already_complete", "run", "status"] if c in manifest.columns]
    print(manifest[preview].to_string(index=False))
    print(f"manifest: {manifest_path}")
    if not args.execute:
        print("dry-run only; add --execute to run evidence tasks")
        return 0

    ensure_snapshot_on_path()
    from snapshot.query_plan import QueryPlan, append_query_telemetry
    from snapshot.scheduler import DailyScheduler, SchedulerSettings

    runnable = manifest[manifest["run"]]
    task_options: dict[tuple[str, str], dict[str, object]] = {}
    plans: list[QueryPlan] = []
    for date, day_tasks in runnable.groupby("date", sort=False):
        date_text = str(date)
        day_codes = [str(value) for value in day_tasks["code"].tolist()]
        plans.append(QueryPlan.create(date_text, day_codes))
        for task in day_tasks.itertuples(index=False):
            tier = str(getattr(task, "tier", "B") or "B")
            task_options[(date_text, str(task.code))] = {
                "tier": tier,
                "stratum": str(getattr(task, "stratum", "")),
                "slim": bool(args.slim) or (
                    tier == "B" and not bool(args.no_slim)
                ),
            }

    settings = SchedulerSettings.from_env(
        extract_workers=getattr(args, "extract_workers", None),
        compute_workers=getattr(args, "compute_workers", None),
    )
    scheduler_kwargs = {
        "telemetry_sink": lambda row: append_query_telemetry(row, output_root=root)
    }
    if extraction_executor_factory is not None:
        scheduler_kwargs["extraction_executor_factory"] = extraction_executor_factory
    if compute_executor_factory is not None:
        scheduler_kwargs["compute_executor_factory"] = compute_executor_factory
    scheduler = DailyScheduler(settings, **scheduler_kwargs)
    scheduler.register(
        "lowlat",
        LowlatEvidenceConsumer(
            task_options=task_options,
            output_root=str(root),
            no_slim=bool(args.no_slim),
            with_hazard=bool(args.with_hazard),
            skip_cases=bool(args.skip_cases),
        ),
    )
    scheduler_run = scheduler.run(
        plans,
        manifest_path=root / "batch" / "scheduler_manifest.jsonl",
    )
    task_records = {
        (task.date, task.code): task
        for task in scheduler_run.tasks
        if task.consumer == "lowlat"
    }
    date_records = {record.date: record for record in scheduler_run.dates}
    for task in runnable.itertuples(index=False):
        code = str(task.code)
        date_text = str(task.date)
        record = task_records.get((date_text, code))
        if record is not None:
            manifest = update_manifest_status(
                manifest,
                code=code,
                date=date_text,
                status=record.status,
                error=record.error,
                elapsed_seconds=record.elapsed_seconds,
            )
            continue
        date_record = date_records[date_text]
        manifest = update_manifest_status(
            manifest,
            code=code,
            date=date_text,
            status="failed",
            error=date_record.error or "date extraction produced no task record",
            elapsed_seconds=date_record.elapsed_seconds,
        )
    done_path = write_batch_manifest(manifest, root, name="batch_manifest_last_run.parquet")
    print(f"updated_manifest: {done_path}")
    if not args.no_refresh_aggregate:
        agg_args = argparse.Namespace(codes=args.codes, dates=args.dates, output_root=str(root), save=True)
        run_aggregate(agg_args)
    return 0


def run_expand_universe(args: argparse.Namespace) -> int:
    candidate_codes = _split_csv(args.codes) or []
    ensure_snapshot_on_path()
    from snapshot.io import iter_table_by_code, make_query_spec

    order_frames = dict(
        iter_table_by_code(make_query_spec(args.anchor_date, "order", candidate_codes))
    )
    path, payload = build_expand_universe(
        anchor_date=args.anchor_date,
        candidate_codes=candidate_codes,
        order_frames=order_frames,
        dates=_split_csv(args.dates) or [],
        path=args.path,
    )
    print(f"saved: {path}")
    print(pd.DataFrame(payload["stocks"])[["code", "tier", "stratum", "board", "rank", "anchor_order_events"]].to_string(index=False))
    print("dates:", ",".join(str(d) for d in payload["dates"]))
    return 0


def _out(args: argparse.Namespace) -> Path:
    return output_dir(normalize_code(args.code), args.date, output_root=args.output_root) if args.output_root else output_dir(normalize_code(args.code), args.date)


def _split_csv(text: str | None) -> list[str] | None:
    if text is None:
        return None
    values = [x.strip() for x in str(text).split(",") if x.strip()]
    return values or None


def _slim_lifecycle(lifecycle: pd.DataFrame) -> pd.DataFrame:
    out = lifecycle.copy()
    if "trades" in out.columns:
        out["trade_count"] = out["trades"].map(lambda x: len(x) if isinstance(x, list) else 0)
        out = out.drop(columns=["trades"])
    return out


def _sample_metadata(events: pd.DataFrame, links: pd.DataFrame, *, tier: str, stratum: str) -> pd.DataFrame:
    ev = events.copy()
    code = normalize_code(str(ev["code"].iloc[0])) if len(ev) and "code" in ev.columns else ""
    cont = ev[ev["phase"] == "cont"] if "phase" in ev.columns else ev
    trades = cont[cont["etype"] == "trade"] if "etype" in cont.columns else pd.DataFrame()
    board = code[:2]
    limit_pct = 0.20 if code.startswith("30") else 0.10
    limit_hit = False
    ref_price = 0.0
    min_trade = 0.0
    max_trade = 0.0
    if len(trades) and "price_tick" in trades.columns:
        prices = pd.to_numeric(trades["price_tick"], errors="coerce")
        prices = prices[prices > 0]
        if len(prices):
            ref_price = float(prices.iloc[0])
            min_trade = float(prices.min())
            max_trade = float(prices.max())
            limit_hit = bool(max_trade >= ref_price * (1 + limit_pct) or min_trade <= ref_price * (1 - limit_pct))
    cancels = cont[cont["etype"] == "cancel"] if "etype" in cont.columns else pd.DataFrame()
    total_cancels = int(len(cancels))
    linked_cancels = int(len(links)) if links is not None else 0
    return pd.DataFrame(
        [
            {
                "code": code,
                "tier": tier,
                "stratum": stratum,
                "board": board,
                "limit_hit_flag": limit_hit,
                "limit_ref_price_tick": ref_price,
                "limit_min_trade_price_tick": min_trade,
                "limit_max_trade_price_tick": max_trade,
                "limit_pct": limit_pct,
                "total_cancels": total_cancels,
                "linked_cancels": linked_cancels,
                "cancel_link_rate": linked_cancels / total_cancels if total_cancels else 0.0,
            }
        ]
    )


def _empty_sensitivity() -> pd.DataFrame:
    return pd.DataFrame(columns=["qty_tol", "link_window_ms", "n_runs", "linked_cancels", "total_cancels", "cancel_link_rate", "long_run_share", "long_message_share", "mean_runs_in_process", "mean_runs_in_process_all"])


def _empty_cases() -> pd.DataFrame:
    return pd.DataFrame(columns=["run_id", "case_score"])


def _empty_case_events() -> pd.DataFrame:
    return pd.DataFrame(columns=["case_rank", "run_id", "rel_ms", "event_idx", "ts", "message", "etype", "channel_no", "seq", "order_id", "bid_id", "ask_id", "side", "qty", "price", "best_bid", "best_ask", "ord_type", "run_side", "terminal_type", "price_trend"])


def _timing_row(module: str, started: float, *, skipped: bool = False) -> dict[str, object]:
    return {"module": module, "elapsed_seconds": 0.0 if skipped else time.perf_counter() - started, "skipped": skipped}


if __name__ == "__main__":
    raise SystemExit(main())
