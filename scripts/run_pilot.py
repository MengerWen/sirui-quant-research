#!/usr/bin/env python3
"""Run the isolated formal factor-to-label smoke or full pilot."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence

import nbformat as nbf
from nbclient import NotebookClient
import pandas as pd
import yaml


PILOT_YEARS = (2020, 2023, 2026)
PILOT_DAYS_PER_YEAR = 5
PILOT_STOCKS = 10
SMOKE_DAYS_PER_YEAR = 1
SMOKE_STOCKS = 2
PILOT_OUTPUT_VERSION = "pilot_win0930_1030_v2"


@dataclass(frozen=True)
class PilotOptions:
    run_kind: str
    years: tuple[int, ...]
    days_per_year: int
    stocks: int
    execute_notebook: bool

    @property
    def expected_stock_days(self) -> int:
        return len(self.years) * self.days_per_year * self.stocks

    def __post_init__(self) -> None:
        if self.run_kind not in {"smoke", "full"}:
            raise ValueError("run_kind must be smoke or full")
        if not self.years or any(year < 2000 for year in self.years):
            raise ValueError("years must contain supported four-digit years")
        if self.days_per_year <= 0 or self.stocks <= 0:
            raise ValueError("days_per_year and stocks must be positive")


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return (
        Path(configured).expanduser().resolve()
        if configured
        else Path(__file__).resolve().parents[1]
    )


REPO_ROOT = _repo_root()
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
for path in (SRC, REPO_ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from algobench.attention_panel import (  # noqa: E402
    expected_attention_dates,
    load_attention_universe,
)
from algobench.config import load_config  # noqa: E402
from algobench.formal_engine import EngineConfig, FormalFactorEngine  # noqa: E402
from algobench.formal_label_pipeline import (  # noqa: E402
    CONSUMER_NAME as LABEL_CONSUMER_NAME,
    LABEL_SCHEMA_VERSION,
    FormalLabelPriceConsumer,
    load_formal_label_config,
    load_rqdata_price_batch,
)
from algobench.formal_labels import (  # noqa: E402
    FORMAL_RETURN_COLUMNS,
    assemble_formal9_labels,
    audit_rqdata_vwap_units,
)
from algobench.formal import (  # noqa: E402
    FormalExecution, FormalPanelSpec, FormalResources, FormalScope, run_panel,
)
from algobench.paths import (  # noqa: E402
    formal_label_shard_manifest_path,
    formal_label_shard_path,
    formal_panel_shard_path,
)
from build_formal_notebooks import (  # noqa: E402
    ACTIVE_STATUSES,
    NotebookRecord,
    build_notebook,
)


def select_pilot_dates(
    available_dates: Sequence[str],
    *,
    years: Sequence[int] = PILOT_YEARS,
    days_per_year: int = PILOT_DAYS_PER_YEAR,
) -> tuple[str, ...]:
    """Pick one contiguous segment near July 1 for each requested year."""

    available = sorted(dict.fromkeys(str(value) for value in available_dates))
    selected: list[str] = []
    required_days = int(days_per_year)
    if required_days <= 0:
        raise ValueError("days_per_year must be positive")
    for year_value in years:
        year = int(year_value)
        year_dates = [day for day in available if day.startswith(f"{year}-")]
        if len(year_dates) < required_days:
            raise ValueError(
                f"pilot requires {required_days} cached trading dates in {year}"
            )
        target = pd.Timestamp(f"{year}-07-01")
        nearest = min(
            range(len(year_dates)),
            key=lambda index: abs((pd.Timestamp(year_dates[index]) - target).days),
        )
        start = min(
            max(nearest - required_days // 2, 0),
            len(year_dates) - required_days,
        )
        selected.extend(year_dates[start : start + required_days])
    return tuple(selected)


def select_pilot_codes(
    universe: pd.DataFrame,
    dates: Sequence[str],
    *,
    stocks: int = PILOT_STOCKS,
) -> tuple[str, ...]:
    """Select evenly spaced codes from the point-in-time common universe."""

    required = {"date", "code"}
    missing = sorted(required.difference(universe.columns))
    if missing:
        raise ValueError(f"pilot universe missing columns: {missing}")
    date_sets = [
        set(universe.loc[universe["date"].astype(str).eq(day), "code"].astype(str))
        for day in dates
    ]
    common = sorted(set.intersection(*date_sets)) if date_sets else []
    if not common:
        raise ValueError("pilot dates have no common eligible SZSE stocks")
    requested = int(stocks)
    if requested <= 0:
        raise ValueError("stocks must be positive")
    count = min(requested, len(common))
    if count == 1:
        return (common[0],)
    indices = [round(index * (len(common) - 1) / (count - 1)) for index in range(count)]
    return tuple(common[index] for index in dict.fromkeys(indices))


def pilot_output_roots(base_output_root: str | Path, run_kind: str) -> tuple[Path, Path]:
    """Return a versioned run root and its AlgoBench output root."""

    kind = str(run_kind)
    if kind not in {"smoke", "full"}:
        raise ValueError("run_kind must be smoke or full")
    pilot_root = Path(base_output_root).expanduser().resolve().parent / PILOT_OUTPUT_VERSION / kind
    return pilot_root, pilot_root / "algobench"


def progress_event(stage: str, message: str) -> None:
    print(f"[pilot][{stage}] {message}", flush=True)


def run_pilot(
    *,
    workers: int,
    execute_notebook: bool,
    kernel_name: str,
    compute_workers: int | None = 8,
    parser_threads_per_stream: int = 8,
    run_kind: str = "full",
    years: Sequence[int] = PILOT_YEARS,
    days_per_year: int = PILOT_DAYS_PER_YEAR,
    stocks: int = PILOT_STOCKS,
) -> int:
    cfg = load_config(ALGOBENCH_ROOT / "configs" / "attention_ic_1d3d.yaml")
    progress_event("reference-selection", "loading cached trading calendar and instrument universe")
    all_dates = expected_attention_dates(
        cfg, start_date="2020-01-02", end_date="2026-07-01"
    )
    pilot_dates = select_pilot_dates(
        all_dates, years=years, days_per_year=days_per_year
    )
    universe = load_attention_universe(cfg, pilot_dates)
    pilot_codes = select_pilot_codes(universe, pilot_dates, stocks=stocks)

    pilot_root, output_root = pilot_output_roots(cfg.output_root, run_kind)
    output_root.mkdir(parents=True, exist_ok=True)
    progress_event(
        "startup",
        f"run_kind={run_kind} years={list(map(int, years))} dates={list(pilot_dates)} "
        f"stocks={len(pilot_codes)} expected_stock_days={len(pilot_dates) * len(pilot_codes)} "
        f"workers={int(workers)} compute_workers={compute_workers} "
        f"parser_threads={int(parser_threads_per_stream)} output_root={pilot_root} "
        f"execute_notebook={bool(execute_notebook)}",
    )
    engine = FormalFactorEngine.from_defaults(
        config=EngineConfig(output_root=output_root)
    )

    label_cfg = load_formal_label_config(output_root=cfg.output_root)
    if label_cfg.vwap_source != "rqdata":
        raise ValueError(
            "pilot single-plan label assembly requires the frozen rqdata VWAP source"
        )
    progress_event("reference-price-batch", "loading provider-neutral cached L1 price batch")
    price_batch = load_rqdata_price_batch(label_cfg)
    progress_event("vwap-audit", "auditing cached turnover/volume units")
    audit = audit_rqdata_vwap_units(
        price_batch.frame,
        sample_size=label_cfg.audit_sample_size,
        min_coverage=label_cfg.audit_min_coverage,
    )
    if audit.get("passed") is not True:
        raise RuntimeError("pilot stopped because the RQData VWAP unit audit failed")

    progress_event(
        "l2-daily-extract",
        "starting one whole-day QueryPlan per date through the existing DailyScheduler",
    )
    progress_event("stock-day-factor", "starting formal stock-day factor consumers")
    result = run_panel(FormalPanelSpec(
        cfg=cfg,
        scope=FormalScope(
            start=min(pilot_dates), end=max(pilot_dates),
            phase="all", dates=pilot_dates, codes=pilot_codes,
        ),
        resources=FormalResources(
            workers=workers, compute_workers=compute_workers,
            parser_threads_per_stream=parser_threads_per_stream,
        ),
        execution=FormalExecution(emit_stock_day_progress=True),
        resume=False,
        output_root=output_root,
        engine=engine,
        extra_consumers=((LABEL_CONSUMER_NAME, FormalLabelPriceConsumer()),),
    ))
    if result.failed_dates:
        raise RuntimeError(f"pilot formal dates failed: {list(result.failed_dates)}")
    if result.scheduler_run is None:
        raise RuntimeError("pilot expected one shared scheduler run")

    label_payloads = {}
    for task in result.scheduler_run.tasks:
        if task.consumer != LABEL_CONSUMER_NAME:
            continue
        if task.status == "done":
            label_payloads[(task.date, task.code)] = task.payload
        elif task.status == "skipped_no_data":
            label_payloads[(task.date, task.code)] = {
                "price_d1_1030_close_raw": float("nan"),
                "price_vwap_raw": float("nan"),
                "trade_rows": 0,
            }
    failed_label_tasks = [
        task
        for task in result.scheduler_run.tasks
        if task.consumer == LABEL_CONSUMER_NAME and task.status == "failed"
    ]
    if failed_label_tasks:
        sample = failed_label_tasks[0]
        raise RuntimeError(
            f"pilot label consumer failed: {sample.date} {sample.code} {sample.error}"
        )
    progress_event(
        "panel-assembly",
        f"completed dates={list(result.processed_dates)} rows_expected={len(pilot_dates) * len(pilot_codes)}",
    )
    for manifest in result.manifests:
        progress_event(
            "date-complete",
            f"date={manifest['date']} stock_days={manifest['output_rows']}",
        )
    progress_event("labels", "assembling formal9 labels from D1 cache and D2/D3/D4 prices")
    _write_pilot_labels(
        output_root=output_root,
        dates=pilot_dates,
        codes=pilot_codes,
        payloads=label_payloads,
        price_batch=price_batch,
        config_hash=label_cfg.config_hash,
    )

    panel = pd.concat(
        [pd.read_parquet(formal_panel_shard_path(output_root, day)) for day in pilot_dates],
        ignore_index=True,
    ).sort_values(["date", "code"], kind="mergesort")
    coverage = panel.loc[:, list(engine.formal_columns)].notna().mean().sort_index()
    active_yaml = _active_yaml_columns(REPO_ROOT / "PLAN" / "factor_preregister.yaml")
    blocked_yaml = _blocked_yaml_columns()
    engine_columns = set(engine.formal_columns)
    engine_yaml_backed = engine_columns.issubset(active_yaml | blocked_yaml)
    missing_active_yaml = sorted(active_yaml.difference(engine_columns))
    panel_formal_columns = tuple(
        column for column in panel.columns if column in engine_columns
    )
    shard_columns_match_engine = panel_formal_columns == tuple(engine.formal_columns)
    if not shard_columns_match_engine:
        raise RuntimeError("pilot shard formal-column order differs from engine/YAML order")
    representative = next(
        (column for column in coverage.sort_values(ascending=False).index if coverage[column] > 0),
        engine.formal_columns[0],
    )
    progress_event(
        "notebook",
        f"building representative notebook execute={bool(execute_notebook and coverage[representative] > 0)}",
    )
    notebook_path, notebook_status = _build_pilot_notebook(
        pilot_root=pilot_root,
        formal_column=representative,
        execute=bool(execute_notebook and coverage[representative] > 0),
        kernel_name=kernel_name,
    )

    print("\n=== PILOT CHECKLIST ===", flush=True)
    print(f"run_kind={run_kind}", flush=True)
    print(f"dates={len(pilot_dates)} {list(pilot_dates)}", flush=True)
    print(f"codes={len(pilot_codes)} {list(pilot_codes)}", flush=True)
    print(f"output_root={pilot_root}", flush=True)
    print(f"engine_formal_columns={len(engine.formal_columns)}", flush=True)
    print(f"yaml_active_columns={len(active_yaml)}", flush=True)
    print(f"shard_formal_columns={len(panel_formal_columns)}", flush=True)
    print(f"shard_columns_match_engine_yaml_order={shard_columns_match_engine}", flush=True)
    print(f"engine_columns_are_yaml_backed={engine_yaml_backed}", flush=True)
    print(f"yaml_active_missing_from_current_engine={len(missing_active_yaml)}", flush=True)
    print(f"panel_rows={len(panel)} expected={len(pilot_dates) * len(pilot_codes)}", flush=True)
    print(f"notebook={notebook_path} status={notebook_status}", flush=True)
    print("factor_non_nan_coverage:", flush=True)
    for column, value in coverage.items():
        print(f"  {column}: {value:.6f}", flush=True)
    print("year_single_stock_day_factor_seconds:", flush=True)
    for year, stats in _year_timings(result.manifests).items():
        print(
            f"  {year}: mean={stats['mean']:.6f} "
            f"stock_days={int(stats['stock_days'])} factor_sum={stats['factor_sum']:.6f}",
            flush=True,
        )
    label_frames = [
        pd.read_parquet(formal_label_shard_path(output_root, day)) for day in pilot_dates
    ]
    labels = pd.concat(label_frames, ignore_index=True)
    print("formal9_non_nan_coverage:", flush=True)
    for column in FORMAL_RETURN_COLUMNS:
        print(f"  {column}: {labels[column].notna().mean():.6f}", flush=True)
    return 0


def _write_pilot_labels(
    *,
    output_root: Path,
    dates: Sequence[str],
    codes: Sequence[str],
    payloads: Mapping[tuple[str, str], Mapping[str, object]],
    price_batch,
    config_hash: str,
) -> None:
    created_at = pd.Timestamp.now(tz="Asia/Shanghai").isoformat()
    for day in dates:
        missing = [code for code in codes if (day, code) not in payloads]
        if missing:
            raise RuntimeError(f"pilot label payloads missing {day}: {missing}")
        d1 = pd.DataFrame(
            [
                {
                    "date": day,
                    "code": code,
                    "price_d1_1030_close_raw": payloads[(day, code)].get(
                        "price_d1_1030_close_raw"
                    ),
                }
                for code in codes
            ]
        )
        labels = assemble_formal9_labels(
            d1,
            price_batch,
            d1_dates=[day],
            vwap_source="rqdata",
        )
        labels["label_schema_version"] = LABEL_SCHEMA_VERSION
        labels["vwap_source"] = "rqdata"
        labels["config_hash"] = config_hash
        labels["price_batch_fingerprint"] = price_batch.fingerprint
        labels["price_anchor_date"] = price_batch.anchor_date.date().isoformat()
        labels["created_at"] = created_at
        shard = formal_label_shard_path(output_root, day)
        _atomic_write_parquet(labels, shard)
        manifest = {
            "schema_version": LABEL_SCHEMA_VERSION,
            "date": day,
            "expected_codes": list(codes),
            "output_rows": int(len(labels)),
            "valid_label_counts": {
                column: int(labels[column].notna().sum())
                for column in FORMAL_RETURN_COLUMNS
            },
            "config_hash": config_hash,
            "price_batch_fingerprint": price_batch.fingerprint,
            "price_anchor_date": price_batch.anchor_date.date().isoformat(),
            "created_at": created_at,
            "query_reuse": "same DailyScheduler stock-day slice as formal factors",
        }
        _atomic_write_json(manifest, formal_label_shard_manifest_path(output_root, day))


def _active_yaml_columns(path: Path) -> set[str]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {
        str(record["formal_column"])
        for record in document["records"]
        if str(record.get("status")) in ACTIVE_STATUSES
    }


def _blocked_yaml_columns() -> set[str]:
    document = yaml.safe_load(
        (REPO_ROOT / "PLAN" / "factor_preregister.yaml").read_text(encoding="utf-8")
    )
    return {
        str(record["formal_column"])
        for record in document["records"]
        if str(record.get("status")) == "blocked"
    }


def _record_for_column(column: str) -> NotebookRecord:
    document = yaml.safe_load(
        (REPO_ROOT / "PLAN" / "factor_preregister.yaml").read_text(encoding="utf-8")
    )
    record = next(
        value for value in document["records"] if value["formal_column"] == column
    )
    stage2_by_specification = {
        str(specification_id): str(processor_id)
        for processor_id, declaration in document.get("stage2_processor_registry", {}).items()
        for specification_id in declaration.get("specification_ids", ())
    }
    specification_id = str(record["specification_id"])
    return NotebookRecord(
        formal_column=column,
        short_alias=str(record["short_alias"]),
        plan_layer=str(record["plan_layer"]),
        formula_source=str(record["formula_source"]),
        base_factor_id=str(record["base_factor_id"]),
        decomposition=str(record["decomposition"]),
        decomposition_pair_id=str(record.get("decomposition_pair_id") or ""),
        paired_formal_column=str(record.get("paired_formal_column") or ""),
        record_id=str(record["record_id"]),
        record_version=str(record["record_version"]),
        specification_id=specification_id,
        base_logic=str(record["base_logic"]),
        params_set_id=str(record["params_set_id"]),
        aggregation=str(record["aggregation"]),
        train_period=f"{record['train_period']['start']}..{record['train_period']['end']}",
        validation_period=(
            f"{record['validation_period']['start']}..{record['validation_period']['end']}"
        ),
        holdout_period=f"{record['holdout_period']['start']}..{record['holdout_period']['end']}",
        execution_identity=(
            f"stage2_processor:{stage2_by_specification[specification_id]}"
            if specification_id in stage2_by_specification
            else "stock_day_scorer"
        ),
    )


def _build_pilot_notebook(
    *,
    pilot_root: Path,
    formal_column: str,
    execute: bool,
    kernel_name: str,
) -> tuple[Path, str]:
    record = _record_for_column(formal_column)
    notebook = build_notebook(record, kernel_name=kernel_name)
    path = pilot_root / "notebooks" / f"{record.short_alias}.ipynb"
    path.parent.mkdir(parents=True, exist_ok=True)
    status = "generated_not_executed"
    if execute:
        previous = os.environ.get("SIRUI_OUTPUT_ROOT")
        os.environ["SIRUI_OUTPUT_ROOT"] = str(pilot_root)
        try:
            NotebookClient(
                notebook,
                kernel_name=kernel_name,
                timeout=1800,
                resources={
                    "metadata": {"path": str(ALGOBENCH_ROOT / "research")}
                },
            ).execute()
            status = "executed"
        finally:
            if previous is None:
                os.environ.pop("SIRUI_OUTPUT_ROOT", None)
            else:
                os.environ["SIRUI_OUTPUT_ROOT"] = previous
    temporary = path.with_name(f"{path.name}.tmp")
    nbf.write(notebook, temporary)
    os.replace(temporary, path)
    return path, status


def _year_timings(manifests: Sequence[Mapping[str, object]]) -> dict[str, dict[str, float]]:
    grouped: dict[str, dict[str, float]] = {}
    for manifest in manifests:
        year = str(manifest["date"])[:4]
        timing = manifest["timing_seconds"]
        stats = grouped.setdefault(year, {"factor_sum": 0.0, "stock_days": 0.0})
        stats["factor_sum"] += float(timing["factor_sum"])
        stats["stock_days"] += float(manifest["output_rows"])
    for stats in grouped.values():
        stats["mean"] = stats["factor_sum"] / max(stats["stock_days"], 1.0)
    return grouped


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, path)


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--smoke",
        action="store_true",
        help=(
            "safe preset: representative years, one day/year, at most two stocks, "
            "and no notebook execution unless explicitly overridden"
        ),
    )
    parser.add_argument(
        "--years",
        type=_parse_years,
        help="comma-separated representative years; explicit value overrides the preset",
    )
    parser.add_argument(
        "--days-per-year",
        type=int,
        help="contiguous cached trading days per year; explicit value overrides the preset",
    )
    parser.add_argument(
        "--stocks",
        type=int,
        help="maximum common eligible stocks; explicit value overrides the preset",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="bounded concurrent whole-day extractions (scheduler maximum: 16)",
    )
    parser.add_argument(
        "--compute-workers",
        type=int,
        default=8,
        help="bounded concurrent compute tasks",
    )
    parser.add_argument(
        "--parser-threads",
        type=int,
        default=8,
        help="Arrow parser thread-pool size",
    )
    parser.add_argument(
        "--execute-notebook",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="full defaults to execute; smoke defaults not to execute; explicit flag wins",
    )
    parser.add_argument("--kernel", default=os.environ.get("SIRUI_NOTEBOOK_KERNEL", "rq"))
    return parser


def _parse_years(value: str) -> tuple[int, ...]:
    try:
        years = tuple(dict.fromkeys(int(item.strip()) for item in value.split(",") if item.strip()))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--years must be comma-separated integers") from exc
    if not years:
        raise argparse.ArgumentTypeError("--years cannot be empty")
    return years


def resolve_pilot_options(args: argparse.Namespace) -> PilotOptions:
    """Apply preset defaults first, then explicit CLI overrides."""

    smoke = bool(args.smoke)
    return PilotOptions(
        run_kind="smoke" if smoke else "full",
        years=tuple(args.years or PILOT_YEARS),
        days_per_year=int(
            args.days_per_year
            if args.days_per_year is not None
            else (SMOKE_DAYS_PER_YEAR if smoke else PILOT_DAYS_PER_YEAR)
        ),
        stocks=int(
            args.stocks if args.stocks is not None else (SMOKE_STOCKS if smoke else PILOT_STOCKS)
        ),
        execute_notebook=bool(
            args.execute_notebook
            if args.execute_notebook is not None
            else (not smoke)
        ),
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    options = resolve_pilot_options(args)
    return run_pilot(
        workers=args.workers,
        compute_workers=args.compute_workers,
        parser_threads_per_stream=args.parser_threads,
        execute_notebook=options.execute_notebook,
        kernel_name=args.kernel,
        run_kind=options.run_kind,
        years=options.years,
        days_per_year=options.days_per_year,
        stocks=options.stocks,
    )


if __name__ == "__main__":
    raise SystemExit(main())
