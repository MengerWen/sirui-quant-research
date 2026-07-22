"""Cache-locked, resumable construction of the D1-10:30 formal label shards."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

import pandas as pd
import pyarrow.parquet as pq
import yaml

from .formal_labels import (
    FORMAL_PRICE_COLUMNS,
    FORMAL_RETURN_COLUMNS,
    PriceBatch,
    aggregate_full_day_vwap_raw,
    assemble_formal9_labels,
    audit_rqdata_vwap_units,
    extract_d1_1030_close_raw,
    prepare_rqdata_price_frame,
)
from .formal_evaluation_specs import FormalLabelSpec
from .paths import (
    DEFAULT_FORMAL_LABEL_CONFIG,
    DEFAULT_OUTPUT_ROOT,
    ensure_reuse_paths,
    formal_label_audit_path,
    formal_label_root,
    formal_label_shard_manifest_path,
    formal_label_shard_path,
)


LABEL_SCHEMA_VERSION = "formal9-d1-1030-v1"
CONSUMER_NAME = "formal_labels_d1_1030"


@dataclass(frozen=True)
class FormalLabelConfig:
    output_root: Path
    adjusted_daily_relative: str
    raw_daily_relative: str
    trading_calendar_relative: str
    vwap_source: str
    audit_sample_size: int
    audit_min_coverage: float
    config_hash: str

    def __post_init__(self) -> None:
        if self.vwap_source not in {"rqdata", "doris"}:
            raise ValueError("vwap.source must be explicitly 'rqdata' or 'doris'")
        for name in (
            "adjusted_daily_relative",
            "raw_daily_relative",
            "trading_calendar_relative",
        ):
            value = Path(getattr(self, name))
            if value.is_absolute() or ".." in value.parts:
                raise ValueError(f"{name} must stay relative to the output root")
        if self.audit_sample_size <= 0:
            raise ValueError("vwap.audit_sample_size must be positive")
        if not 0 <= self.audit_min_coverage <= 1:
            raise ValueError("vwap.audit_min_coverage must be within [0, 1]")

    def cache_path(self, relative: str) -> Path:
        return (self.output_root / relative).resolve()


@dataclass(frozen=True)
class FormalLabelRun:
    dates: tuple[str, ...]
    processed_dates: tuple[str, ...]
    skipped_dates: tuple[str, ...]
    shard_paths: tuple[Path, ...]
    manifests: tuple[dict[str, object], ...]
    scheduler_dates: tuple[str, ...]


@dataclass(frozen=True)
class FormalLabelPriceConsumer:
    """One in-memory consumer of the scheduler's unique whole-day extraction."""

    emit_progress: bool = False
    include_full_day_vwap: bool = True

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput

        payload = {
            "price_d1_1030_close_raw": extract_d1_1030_close_raw(
                item.trade, item.date
            ),
            "trade_rows": int(len(item.trade)),
        }
        if self.include_full_day_vwap:
            payload["price_vwap_raw"] = aggregate_full_day_vwap_raw(item.trade)
        output = ConsumerOutput(payload=payload)
        if self.emit_progress:
            print(
                f"[formal][stock-day-label] date={item.date} code={item.code} "
                "status=complete",
                flush=True,
            )
        return output


def finalize_formal_label_day(
    *,
    output_root: str | Path,
    date: str,
    expected_codes: Sequence[str],
    payloads: Mapping[str, Mapping[str, object]],
    price_batch: PriceBatch,
    vwap_source: str,
    config_hash: str,
    doris_vwap: pd.DataFrame | None = None,
    fingerprint: Mapping[str, object] | None = None,
    label_spec: FormalLabelSpec | None = None,
    write: bool = True,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Assemble and optionally publish one formal9 label day from task payloads."""

    day = _normalise_date(date)
    if not day:
        raise ValueError(f"invalid formal label date: {date!r}")
    codes = tuple(sorted(dict.fromkeys(str(value) for value in expected_codes)))
    if not codes:
        raise ValueError("expected_codes must not be empty")
    unexpected = sorted(set(payloads).difference(codes))
    if unexpected:
        raise ValueError(f"formal label payload contains unexpected codes: {unexpected}")
    if vwap_source not in {"rqdata", "doris"}:
        raise ValueError("vwap_source must be explicitly 'rqdata' or 'doris'")
    if label_spec is not None:
        if not isinstance(label_spec, FormalLabelSpec):
            raise TypeError("label_spec must be a FormalLabelSpec")
        if tuple(label_spec.return_columns) != FORMAL_RETURN_COLUMNS:
            raise ValueError("formal label spec return columns differ from formal9")

    d1 = pd.DataFrame(
        [
            {
                "code": code,
                "date": day,
                "price_d1_1030_close_raw": payloads.get(code, {}).get(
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
        vwap_source=vwap_source,
        doris_vwap=doris_vwap if vwap_source == "doris" else None,
    )
    if len(labels) != len(codes) or labels.duplicated(["date", "code"]).any():
        raise ValueError("formal label finalizer violated one-row-per-stock-day")
    created_at = pd.Timestamp.now(tz="Asia/Shanghai").isoformat()
    labels["label_schema_version"] = (
        label_spec.schema_version if label_spec is not None else LABEL_SCHEMA_VERSION
    )
    labels["vwap_source"] = vwap_source
    labels["config_hash"] = config_hash
    labels["price_batch_fingerprint"] = price_batch.fingerprint
    labels["price_anchor_date"] = price_batch.anchor_date.date().isoformat()
    if label_spec is not None:
        labels["label_family_id"] = label_spec.family_id
        labels["label_spec_hash"] = label_spec.spec_hash
    labels["created_at"] = created_at
    manifest = {
        **dict(fingerprint or {}),
        "schema_version": (
            label_spec.schema_version
            if label_spec is not None
            else LABEL_SCHEMA_VERSION
        ),
        "status": "success",
        "date": day,
        "output_rows": int(len(labels)),
        "valid_label_counts": {
            column: int(labels[column].notna().sum())
            for column in FORMAL_RETURN_COLUMNS
        },
        "price_anchor_date": price_batch.anchor_date.date().isoformat(),
        "price_batch_fingerprint": price_batch.fingerprint,
        "vwap_source": vwap_source,
        "created_at": created_at,
    }
    if label_spec is not None:
        manifest.update(
            {
                "label_family_id": label_spec.family_id,
                "factor_window_id": label_spec.factor_window_id,
                "label_spec_hash": label_spec.spec_hash,
            }
        )
    if write:
        root = Path(output_root).resolve()
        shard = formal_label_shard_path(root, day)
        manifest_path = formal_label_shard_manifest_path(root, day)
        _atomic_write_parquet(labels, shard)
        _atomic_write_json(manifest, manifest_path)
    return labels, manifest


def load_formal_label_config(
    path: str | Path = DEFAULT_FORMAL_LABEL_CONFIG,
    *,
    output_root: str | Path | None = None,
) -> FormalLabelConfig:
    config_path = Path(path)
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("formal label config must be a YAML mapping")
    cache = raw.get("rqdata_cache", {})
    vwap = raw.get("vwap", {})
    if not isinstance(cache, dict) or not isinstance(vwap, dict):
        raise ValueError("rqdata_cache and vwap config sections must be mappings")
    encoded = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return FormalLabelConfig(
        output_root=Path(output_root or DEFAULT_OUTPUT_ROOT).resolve(),
        adjusted_daily_relative=str(
            cache.get("adjusted_daily", "attention/prices/adjusted_daily")
        ),
        raw_daily_relative=str(
            cache.get("raw_daily", "anchors/raw/reference/daily_price")
        ),
        trading_calendar_relative=str(
            cache.get("trading_calendar", "anchors/raw/reference/trading_calendar")
        ),
        vwap_source=str(vwap.get("source", "")),
        audit_sample_size=int(vwap.get("audit_sample_size", 20)),
        audit_min_coverage=float(vwap.get("audit_min_coverage", 0.95)),
        config_hash=hashlib.sha256(encoded).hexdigest(),
    )


def load_rqdata_price_batch(cfg: FormalLabelConfig) -> PriceBatch:
    """Load raw, pre-adjusted and calendar shards once and lock their bytes."""

    adjusted_root = cfg.cache_path(cfg.adjusted_daily_relative)
    raw_root = cfg.cache_path(cfg.raw_daily_relative)
    calendar_root = cfg.cache_path(cfg.trading_calendar_relative)
    adjusted_paths = sorted(adjusted_root.rglob("*.parquet"))
    raw_paths = sorted(raw_root.rglob("*.parquet"))
    calendar_paths = sorted(calendar_root.rglob("*.parquet"))
    for label, paths in (
        ("pre-adjusted daily", adjusted_paths),
        ("raw daily", raw_paths),
        ("SZSE trading calendar", calendar_paths),
    ):
        if not paths:
            raise FileNotFoundError(f"{label} RQData cache is empty")

    adjusted = _read_parquet_files(
        adjusted_paths,
        columns=("code", "date", "open_adj", "close_adj", "is_suspended", "fetched_at"),
    )
    raw = _read_parquet_files(
        raw_paths,
        columns=("code", "date", "close", "low", "high", "total_turnover", "volume"),
    )
    calendar_frame = _read_parquet_files(calendar_paths, columns=("date",))
    fetched_at = pd.to_datetime(adjusted["fetched_at"], errors="coerce", utc=True)
    if fetched_at.isna().any():
        raise ValueError("pre-adjusted cache is missing its batch generation timestamp")
    generation_timestamps = sorted(
        value.isoformat() for value in fetched_at.dropna().unique()
    )
    if len(generation_timestamps) != 1:
        raise ValueError(
            "pre-adjusted cache mixes multiple exact generations; "
            "refresh the whole cache batch"
        )
    calendar_values = pd.to_datetime(calendar_frame["date"], errors="coerce").dropna()
    calendar = tuple(sorted(calendar_values.dt.normalize().unique()))
    if not calendar:
        raise ValueError("cached SZSE trading calendar contains no valid dates")
    frame = prepare_rqdata_price_frame(adjusted, raw)
    if frame.empty:
        raise ValueError("locked RQData price batch contains no rows")
    anchor_date = pd.to_datetime(adjusted["date"], errors="coerce").max()
    if pd.isna(anchor_date):
        raise ValueError("pre-adjusted cache cannot determine its anchor date")

    entries: list[dict[str, object]] = []
    resolved_output_root = cfg.output_root.resolve()
    for role, paths in (
        ("adjusted", adjusted_paths),
        ("raw", raw_paths),
        ("calendar", calendar_paths),
    ):
        for path in paths:
            entries.append(
                {
                    "role": role,
                    "path": path.relative_to(resolved_output_root).as_posix(),
                    "sha256": _sha256_file(path),
                }
            )
    encoded = json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return PriceBatch(
        frame=frame,
        calendar=calendar,
        fingerprint=hashlib.sha256(encoded).hexdigest(),
        anchor_date=pd.Timestamp(anchor_date),
    )


def write_rqdata_vwap_audit(
    cfg: FormalLabelConfig,
    price_batch: PriceBatch,
) -> tuple[Path, dict[str, object]]:
    report = audit_rqdata_vwap_units(
        price_batch.frame,
        sample_size=cfg.audit_sample_size,
        min_coverage=cfg.audit_min_coverage,
    )
    report.update(
        {
            "config_hash": cfg.config_hash,
            "price_batch_fingerprint": price_batch.fingerprint,
            "price_anchor_date": price_batch.anchor_date.date().isoformat(),
            "created_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        }
    )
    path = formal_label_audit_path(cfg.output_root)
    _atomic_write_json(report, path)
    return path, report


def read_rqdata_vwap_audit(output_root: str | Path) -> dict[str, object]:
    path = formal_label_audit_path(output_root)
    if not path.exists():
        raise FileNotFoundError(f"RQData VWAP audit is missing: {path}")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("RQData VWAP audit must contain a JSON object")
    return value


def run_formal_label_build(
    *,
    price_batch: PriceBatch,
    output_root: str | Path,
    start: str,
    end: str,
    vwap_source: str,
    config_hash: str,
    audit_report: Mapping[str, object] | None,
    force: bool = False,
    loader: Callable[..., object] | None = None,
    extract_workers: int | None = 4,
    compute_workers: int | None = 8,
    parser_threads_per_stream: int | None = 8,
    emit_stock_day_progress: bool = False,
    extraction_executor_factory=None,
    compute_executor_factory=None,
) -> FormalLabelRun:
    """Run missing D1 shards with at most one existing-gateway plan per date."""

    if vwap_source not in {"rqdata", "doris"}:
        raise ValueError("vwap_source must be explicitly 'rqdata' or 'doris'")
    if vwap_source == "rqdata":
        _validate_audit(audit_report, price_batch.fingerprint)
    start_day = _normalise_date(start)
    end_day = _normalise_date(end)
    if not start_day or not end_day or start_day > end_day:
        raise ValueError(f"invalid build range: {start!r} to {end!r}")

    root = Path(output_root).resolve()
    calendar = [pd.Timestamp(day) for day in price_batch.calendar]
    requested_days = tuple(
        day.date().isoformat()
        for day in calendar
        if start_day <= day.date().isoformat() <= end_day
    )
    if not requested_days:
        raise ValueError("build range contains no dates in the cached SZSE calendar")

    code_hash = _implementation_hash()
    audit_hash = _mapping_hash(audit_report or {})
    contexts: dict[str, dict[str, object]] = {}
    processed: list[str] = []
    skipped: list[str] = []
    shard_paths: list[Path] = []
    manifests: list[dict[str, object]] = []
    frame = price_batch.frame.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.normalize()
    for day in requested_days:
        expected_codes = sorted(
            frame.loc[frame["date"].eq(pd.Timestamp(day)), "code"].astype(str).unique()
        )
        if not expected_codes:
            raise FileNotFoundError(f"pre-adjusted cache has no D1 universe for {day}")
        fingerprint = _day_fingerprint(
            date=day,
            codes=expected_codes,
            config_hash=config_hash,
            price_batch_fingerprint=price_batch.fingerprint,
            vwap_source=vwap_source,
            implementation_hash=code_hash,
            audit_hash=audit_hash,
        )
        shard = formal_label_shard_path(root, day)
        manifest_path = formal_label_shard_manifest_path(root, day)
        if not force and _completed_shard_matches(shard, manifest_path, fingerprint, len(expected_codes)):
            skipped.append(day)
            shard_paths.append(shard)
            manifests.append(_read_json(manifest_path))
        else:
            contexts[day] = {
                "expected_codes": expected_codes,
                "fingerprint": fingerprint,
                "shard": shard,
                "manifest": manifest_path,
            }

    plan_codes: dict[str, set[str]] = {}
    positions = {day.date().isoformat(): index for index, day in enumerate(calendar)}
    for day, context in contexts.items():
        codes = set(context["expected_codes"])
        plan_codes.setdefault(day, set()).update(codes)
        if vwap_source == "doris":
            position = positions[day]
            for offset in (1, 2, 3):
                if position + offset < len(calendar):
                    target = calendar[position + offset].date().isoformat()
                    plan_codes.setdefault(target, set()).update(codes)

    scheduler_run = None
    if plan_codes:
        ensure_reuse_paths()
        from snapshot.query_plan import QueryPlan, append_query_telemetry
        from snapshot.scheduler import DailyScheduler, SchedulerSettings

        plans = [
            QueryPlan.create(day, sorted(codes), tables=("trade",))
            for day, codes in sorted(plan_codes.items())
        ]
        settings = SchedulerSettings.from_env(
            extract_workers=extract_workers,
            compute_workers=compute_workers,
            parser_threads_per_stream=parser_threads_per_stream,
        )
        kwargs: dict[str, object] = {}
        if loader is not None:
            kwargs["loader"] = loader
        if extraction_executor_factory is not None:
            kwargs["extraction_executor_factory"] = extraction_executor_factory
        if compute_executor_factory is not None:
            kwargs["compute_executor_factory"] = compute_executor_factory
        elif loader is not None:
            kwargs["compute_executor_factory"] = ThreadPoolExecutor
        scheduler = DailyScheduler(
            settings,
            telemetry_sink=lambda row: append_query_telemetry(
                row,
                output_root=root,
            ),
            **kwargs,
        )
        scheduler.register(
            CONSUMER_NAME,
            FormalLabelPriceConsumer(
                emit_progress=bool(emit_stock_day_progress)
            ),
        )
        scheduler_manifest = (
            formal_label_root(root)
            / "scheduler"
            / f"scheduler_manifest_{min(plan_codes)}_{max(plan_codes)}_{config_hash[:12]}.jsonl"
        )
        scheduler_run = scheduler.run(plans, manifest_path=scheduler_manifest)

    payloads: dict[tuple[str, str], Mapping[str, object]] = {}
    if scheduler_run is not None:
        failed_dates = [record for record in scheduler_run.dates if record.status == "failed"]
        if failed_dates:
            details = "; ".join(f"{item.date}: {item.error}" for item in failed_dates)
            raise RuntimeError(f"Doris daily extraction failed; no shards written: {details}")
        failed_tasks = [task for task in scheduler_run.tasks if task.status == "failed"]
        if failed_tasks:
            sample = failed_tasks[0]
            raise RuntimeError(
                f"formal-label consumer failed; no shards written: {sample.date} {sample.code} {sample.error}"
            )
        for task in scheduler_run.tasks:
            if task.consumer == CONSUMER_NAME and task.status == "done":
                payloads[(task.date, task.code)] = task.payload

    doris_vwap_rows = [
        {
            "date": day,
            "code": code,
            "price_vwap_raw": values.get("price_vwap_raw"),
        }
        for (day, code), values in payloads.items()
    ]
    doris_vwap = pd.DataFrame(
        doris_vwap_rows, columns=["date", "code", "price_vwap_raw"]
    )
    for day in requested_days:
        context = contexts.get(day)
        if context is None:
            continue
        expected_codes = list(context["expected_codes"])
        labels, manifest = finalize_formal_label_day(
            output_root=root,
            date=day,
            expected_codes=expected_codes,
            payloads={
                code: payloads[(day, code)]
                for code in expected_codes
                if (day, code) in payloads
            },
            price_batch=price_batch,
            vwap_source=vwap_source,
            doris_vwap=doris_vwap if vwap_source == "doris" else None,
            config_hash=config_hash,
            fingerprint=context["fingerprint"],
            write=False,
        )
        shard = context["shard"]
        _atomic_write_parquet(labels, shard)
        _atomic_write_json(manifest, context["manifest"])
        processed.append(day)
        shard_paths.append(shard)
        manifests.append(manifest)

    ordered = {day: index for index, day in enumerate(requested_days)}
    paired = sorted(zip(shard_paths, manifests), key=lambda pair: ordered[pair[1]["date"]])
    return FormalLabelRun(
        dates=requested_days,
        processed_dates=tuple(processed),
        skipped_dates=tuple(skipped),
        shard_paths=tuple(pair[0] for pair in paired),
        manifests=tuple(pair[1] for pair in paired),
        scheduler_dates=tuple(sorted(plan_codes)),
    )


def _validate_audit(
    audit_report: Mapping[str, object] | None,
    price_batch_fingerprint: str,
) -> None:
    if not audit_report or audit_report.get("passed") is not True:
        raise RuntimeError("a passing RQData VWAP unit audit is required")
    if audit_report.get("price_batch_fingerprint") != price_batch_fingerprint:
        raise RuntimeError("RQData VWAP audit fingerprint does not match the locked price batch")


def _day_fingerprint(
    *,
    date: str,
    codes: Sequence[str],
    config_hash: str,
    price_batch_fingerprint: str,
    vwap_source: str,
    implementation_hash: str,
    audit_hash: str,
) -> dict[str, object]:
    codes_hash = hashlib.sha256("\n".join(codes).encode("utf-8")).hexdigest()
    payload = {
        "config_hash": config_hash,
        "price_batch_fingerprint": price_batch_fingerprint,
        "vwap_source": vwap_source,
        "implementation_hash": implementation_hash,
        "audit_hash": audit_hash,
        "expected_codes_hash": codes_hash,
        "expected_code_count": len(codes),
        "date": date,
    }
    payload["fingerprint"] = _mapping_hash(payload)
    return payload


def _completed_shard_matches(
    shard: Path,
    manifest_path: Path,
    expected: Mapping[str, object],
    expected_rows: int,
) -> bool:
    if not shard.exists() or not manifest_path.exists():
        return False
    try:
        manifest = _read_json(manifest_path)
        parquet = pq.ParquetFile(shard)
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    required = {"code", "date", *FORMAL_PRICE_COLUMNS, *FORMAL_RETURN_COLUMNS}
    return (
        manifest.get("fingerprint") == expected.get("fingerprint")
        and manifest.get("output_rows") == expected_rows
        and parquet.metadata.num_rows == expected_rows
        and required.issubset(parquet.schema_arrow.names)
    )


def _implementation_hash() -> str:
    digest = hashlib.sha256()
    for value in (assemble_formal9_labels, run_formal_label_build):
        source = Path(inspect.getsourcefile(value) or "")
        digest.update(source.read_bytes())
    return digest.hexdigest()


def _read_parquet_files(paths: Sequence[Path], *, columns: Sequence[str]) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    required = set(columns).difference({"fetched_at"})
    for path in paths:
        available = set(pq.ParquetFile(path).schema_arrow.names)
        missing = sorted(required.difference(available))
        if missing:
            raise ValueError(f"cache shard {path.name} missing columns: {missing}")
        selected = [column for column in columns if column in available]
        frame = pd.read_parquet(path, columns=selected)
        for column in columns:
            if column not in frame:
                frame[column] = pd.NA
        frames.append(frame.loc[:, list(columns)])
    return pd.concat(frames, ignore_index=True)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mapping_hash(value: Mapping[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _normalise_date(value: object) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(parsed) else parsed.date().isoformat()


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


def _read_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value
