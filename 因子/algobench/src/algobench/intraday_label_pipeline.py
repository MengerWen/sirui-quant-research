"""Resumable scheduler consumer and shards for parameterized intraday labels."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
from typing import Callable, Mapping, Sequence

import pandas as pd
import pyarrow.parquet as pq

from .formal_evaluation_specs import (
    IntradayLabelSpec,
    load_formal_evaluation_specs,
)
from .intraday_labels import (
    assemble_intraday_labels,
    build_intraday_price_primitives,
)
from .paths import (
    DEFAULT_FORMAL_EVALUATION_CONFIG,
    intraday_label_root,
    intraday_label_shard_manifest_path,
    intraday_label_shard_path,
)


INTRADAY_LABEL_PIPELINE_SCHEMA_VERSION = "intraday-label-pipeline-v1"
DEFAULT_INTRADAY_LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"


@dataclass(frozen=True)
class IntradayLabelRun:
    dates: tuple[str, ...]
    processed_dates: tuple[str, ...]
    skipped_dates: tuple[str, ...]
    failed_dates: tuple[str, ...]
    shard_paths: tuple[Path, ...]
    manifests: tuple[dict[str, object], ...]
    scheduler_run: object | None


@dataclass(frozen=True)
class IntradayLabelPriceConsumer:
    """Read only the scheduler-provided trade frame for one stock-day."""

    spec: IntradayLabelSpec
    emit_progress: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.spec, IntradayLabelSpec):
            raise TypeError("spec must be an IntradayLabelSpec")
        # Loaded evaluation specs keep nw_lags immutable via MappingProxyType.
        # This consumer crosses a ProcessPoolExecutor boundary, where a
        # mappingproxy cannot be pickled, so snapshot only the worker copy.
        object.__setattr__(
            self,
            "spec",
            replace(self.spec, nw_lags=dict(self.spec.nw_lags)),
        )

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput

        payload = build_intraday_price_primitives(
            item.trade,
            item.date,
            self.spec,
        )
        output = ConsumerOutput(
            payload={
                **payload,
                "trade_rows": int(len(item.trade)),
                "label_family_id": self.spec.family_id,
                "label_spec_hash": self.spec.spec_hash,
            }
        )
        if self.emit_progress:
            print(
                f"[formal][stock-day-intraday-label] date={item.date} "
                f"code={item.code} status=complete",
                flush=True,
            )
        return output


def intraday_label_consumer_name(spec: IntradayLabelSpec) -> str:
    if not isinstance(spec, IntradayLabelSpec):
        raise TypeError("spec must be an IntradayLabelSpec")
    return f"intraday_label_{spec.family_id}"


def load_default_intraday_label_spec(
    evaluation_config: str | Path = DEFAULT_FORMAL_EVALUATION_CONFIG,
    *,
    family_id: str | None = None,
) -> IntradayLabelSpec:
    specs = load_formal_evaluation_specs(evaluation_config)
    selected_family_id = family_id
    if selected_family_id is None:
        intraday_family_ids = tuple(
            key
            for key, value in specs.label_families.items()
            if isinstance(value, IntradayLabelSpec)
        )
        if len(intraday_family_ids) != 1:
            raise ValueError(
                "evaluation config must contain exactly one intraday label "
                "family when family_id is omitted"
            )
        selected_family_id = intraday_family_ids[0]
    value = specs.label_families[selected_family_id]
    if not isinstance(value, IntradayLabelSpec):
        raise TypeError(f"label family is not intraday: {selected_family_id!r}")
    return value


def finalize_intraday_label_day(
    *,
    output_root: str | Path,
    date: str,
    expected_codes: Sequence[str],
    payloads: Mapping[str, Mapping[str, object]],
    spec: IntradayLabelSpec,
    code_revision: str | None = None,
    query_data_time_upper_bound: str | None = None,
    write: bool = True,
) -> tuple[pd.DataFrame, dict[str, object]]:
    """Assemble and optionally publish one stock-day intraday label shard."""

    day = _normalise_date(date)
    if not day:
        raise ValueError(f"invalid intraday label date: {date!r}")
    codes = tuple(sorted(dict.fromkeys(str(value) for value in expected_codes)))
    if not codes:
        raise ValueError("expected_codes must not be empty")
    unexpected = sorted(set(payloads).difference(codes))
    if unexpected:
        raise ValueError(f"intraday payload contains unexpected codes: {unexpected}")
    price_rows: list[dict[str, object]] = []
    audit_totals: Counter[str] = Counter()
    for code in codes:
        payload = payloads.get(code, {})
        if payload and (
            payload.get("label_family_id") not in {None, spec.family_id}
            or payload.get("label_spec_hash") not in {None, spec.spec_hash}
        ):
            raise ValueError(f"intraday payload spec mismatch for {day} {code}")
        price_rows.append(
            {
                "code": code,
                "date": day,
                spec.price_columns[0]: payload.get(spec.price_columns[0]),
                spec.price_columns[1]: payload.get(spec.price_columns[1]),
            }
        )
        audit = payload.get("boundary_audit", {})
        if isinstance(audit, Mapping):
            for section, values in audit.items():
                if not isinstance(values, Mapping):
                    continue
                for name, value in values.items():
                    if isinstance(value, (int, float)):
                        audit_totals[f"{section}.{name}"] += value
        for name in (
            "anchor_valid_trade_count",
            "target_valid_trade_count",
            "target_valid_qty",
            "trade_rows",
        ):
            value = payload.get(name, 0)
            if isinstance(value, (int, float)):
                audit_totals[name] += value

    labels = assemble_intraday_labels(pd.DataFrame(price_rows), spec)
    if len(labels) != len(codes) or labels.duplicated(["date", "code"]).any():
        raise ValueError("intraday label finalizer violated one-row-per-stock-day")
    revision = code_revision or intraday_label_code_revision()
    created_at = pd.Timestamp.now(tz="Asia/Shanghai").isoformat()
    labels["label_schema_version"] = spec.schema_version
    labels["label_family_id"] = spec.family_id
    labels["factor_window_id"] = spec.factor_window_id
    labels["label_spec_hash"] = spec.spec_hash
    labels["code_revision"] = revision
    labels["created_at"] = created_at
    manifest = {
        "pipeline_schema_version": INTRADAY_LABEL_PIPELINE_SCHEMA_VERSION,
        "schema_version": spec.schema_version,
        "status": "success",
        "date": day,
        "label_family_id": spec.family_id,
        "factor_window_id": spec.factor_window_id,
        "label_spec_hash": spec.spec_hash,
        "code_revision": revision,
        "query_data_time_upper_bound": query_data_time_upper_bound,
        "expected_codes": list(codes),
        "expected_codes_hash": _codes_hash(codes),
        "output_rows": int(len(labels)),
        "price_columns": list(spec.price_columns),
        "return_columns": list(spec.return_columns),
        "valid_price_counts": {
            column: int(labels[column].notna().sum())
            for column in spec.price_columns
        },
        "valid_label_counts": {
            column: int(labels[column].notna().sum())
            for column in spec.return_columns
        },
        "trade_audit_totals": dict(sorted(audit_totals.items())),
        "created_at": created_at,
    }
    if write:
        root = Path(output_root).resolve()
        shard = intraday_label_shard_path(root, spec.family_id, day)
        manifest_path = intraday_label_shard_manifest_path(
            root, spec.family_id, day
        )
        _atomic_write_parquet(labels, shard)
        manifest["parquet_sha256"] = _sha256_file(shard)
        _atomic_write_json(manifest, manifest_path)
    return labels, manifest


def run_intraday_label_build(
    *,
    output_root: str | Path,
    start: str,
    end: str,
    dates: Sequence[str],
    codes: Sequence[str] | None = None,
    codes_by_date: Mapping[str, Sequence[str]] | None = None,
    spec: IntradayLabelSpec | None = None,
    evaluation_config: str | Path = DEFAULT_FORMAL_EVALUATION_CONFIG,
    resume: bool = True,
    loader: Callable[..., object] | None = None,
    scheduler_factory=None,
    settings_factory=None,
    extract_workers: int | None = 2,
    compute_workers: int | None = 8,
    parser_threads_per_stream: int | None = 4,
    emit_stock_day_progress: bool = False,
    extraction_executor_factory=None,
    compute_executor_factory=None,
) -> IntradayLabelRun:
    """Standalone test/build entrypoint using one trade-only plan per date."""

    label_spec = spec or load_default_intraday_label_spec(evaluation_config)
    if not isinstance(label_spec, IntradayLabelSpec):
        raise TypeError("spec must be an IntradayLabelSpec")
    start_day = _normalise_date(start)
    end_day = _normalise_date(end)
    if not start_day or not end_day or start_day > end_day:
        raise ValueError(f"invalid intraday label range: {start!r} to {end!r}")
    requested_dates = tuple(
        sorted(
            dict.fromkeys(
                day
                for day in (_normalise_date(value) for value in dates)
                if day and start_day <= day <= end_day
            )
        )
    )
    if not requested_dates:
        raise ValueError("intraday label range contains no requested dates")
    if codes_by_date is None:
        if not codes:
            raise ValueError("codes or codes_by_date is required")
        code_scope = {
            day: tuple(sorted(dict.fromkeys(str(value) for value in codes)))
            for day in requested_dates
        }
    else:
        code_scope = {
            day: tuple(
                sorted(dict.fromkeys(str(value) for value in codes_by_date.get(day, ())))
            )
            for day in requested_dates
        }
    empty_days = [day for day, values in code_scope.items() if not values]
    if empty_days:
        raise ValueError(f"intraday label code scope is empty: {empty_days}")

    root = Path(output_root).resolve()
    revision = intraday_label_code_revision()
    contexts: dict[str, dict[str, object]] = {}
    processed: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    shard_paths: list[Path] = []
    manifests: list[dict[str, object]] = []
    for day in requested_dates:
        fingerprint = _day_fingerprint(
            date=day,
            codes=code_scope[day],
            spec=label_spec,
            code_revision=revision,
        )
        shard = intraday_label_shard_path(root, label_spec.family_id, day)
        manifest_path = intraday_label_shard_manifest_path(
            root, label_spec.family_id, day
        )
        if resume and _completed_shard_matches(
            shard,
            manifest_path,
            expected=fingerprint,
            expected_rows=len(code_scope[day]),
            spec=label_spec,
        ):
            skipped.append(day)
            shard_paths.append(shard)
            manifests.append(_read_json(manifest_path))
        else:
            contexts[day] = {
                "codes": code_scope[day],
                "fingerprint": fingerprint,
                "shard": shard,
                "manifest": manifest_path,
            }

    scheduler_run = None
    payloads: dict[tuple[str, str], Mapping[str, object]] = {}
    if contexts:
        if scheduler_factory is None or settings_factory is None:
            from .paths import ensure_reuse_paths

            ensure_reuse_paths()
            from snapshot.scheduler import DailyScheduler, SchedulerSettings

            scheduler_factory = scheduler_factory or DailyScheduler
            settings_factory = settings_factory or SchedulerSettings.from_env
        from snapshot.io import DataTimeInterval
        from snapshot.query_plan import QueryPlan, append_query_telemetry

        cutoff = label_spec.target_end_exclusive.isoformat()
        plans = [
            QueryPlan.create(
                day,
                context["codes"],
                tables=("trade",),
                data_time_intervals_by_table={
                    "trade": (
                        DataTimeInterval(
                            None,
                            f"{day} {label_spec.anchor_time.isoformat()}",
                        ),
                        DataTimeInterval(
                            f"{day} {label_spec.target_start_inclusive.isoformat()}",
                            f"{day} {cutoff}",
                        ),
                    )
                },
            )
            for day, context in contexts.items()
        ]
        settings = settings_factory(
            extract_workers=extract_workers,
            compute_workers=compute_workers,
            parser_threads_per_stream=parser_threads_per_stream,
        )
        scheduler_kwargs: dict[str, object] = {}
        if loader is not None:
            scheduler_kwargs["loader"] = loader
        if extraction_executor_factory is not None:
            scheduler_kwargs["extraction_executor_factory"] = (
                extraction_executor_factory
            )
        if compute_executor_factory is not None:
            scheduler_kwargs["compute_executor_factory"] = compute_executor_factory
        elif loader is not None:
            scheduler_kwargs["compute_executor_factory"] = ThreadPoolExecutor
        scheduler = scheduler_factory(
            settings,
            telemetry_sink=lambda row: append_query_telemetry(
                row, output_root=root
            ),
            **scheduler_kwargs,
        )
        consumer_name = intraday_label_consumer_name(label_spec)
        scheduler.register(
            consumer_name,
            IntradayLabelPriceConsumer(
                spec=label_spec,
                emit_progress=bool(emit_stock_day_progress),
            ),
        )
        scheduler_manifest = (
            intraday_label_root(root, label_spec.family_id)
            / "scheduler"
            / f"scheduler_{min(contexts)}_{max(contexts)}_{label_spec.spec_hash[:12]}.jsonl"
        )
        scheduler_run = scheduler.run(plans, manifest_path=scheduler_manifest)
        failed_date_records = [
            record
            for record in scheduler_run.dates
            if str(getattr(record, "status", "")) == "failed"
        ]
        failed.extend(str(record.date) for record in failed_date_records)
        for task in scheduler_run.tasks:
            if task.consumer != consumer_name:
                continue
            if task.status == "failed":
                failed.append(str(task.date))
            elif task.status == "done":
                payloads[(str(task.date), str(task.code))] = task.payload

    failed_set = set(failed)
    cutoff = label_spec.target_end_exclusive.isoformat()
    for day, context in contexts.items():
        if day in failed_set:
            continue
        day_payloads = {
            code: payloads[(day, code)]
            for code in context["codes"]
            if (day, code) in payloads
        }
        labels, manifest = finalize_intraday_label_day(
            output_root=root,
            date=day,
            expected_codes=context["codes"],
            payloads=day_payloads,
            spec=label_spec,
            code_revision=revision,
            query_data_time_upper_bound=f"{day} {cutoff}",
            write=False,
        )
        manifest = {**context["fingerprint"], **manifest}
        manifest["query_data_time_intervals"] = {
            "trade": [
                {
                    "start_inclusive": None,
                    "end_exclusive": (
                        f"{day} {label_spec.anchor_time.isoformat()}"
                    ),
                },
                {
                    "start_inclusive": (
                        f"{day} "
                        f"{label_spec.target_start_inclusive.isoformat()}"
                    ),
                    "end_exclusive": f"{day} {cutoff}",
                },
            ]
        }
        _atomic_write_parquet(labels, context["shard"])
        manifest["parquet_sha256"] = _sha256_file(context["shard"])
        _atomic_write_json(manifest, context["manifest"])
        processed.append(day)
        shard_paths.append(context["shard"])
        manifests.append(manifest)

    order = {day: index for index, day in enumerate(requested_dates)}
    paired = sorted(
        zip(shard_paths, manifests), key=lambda value: order[str(value[1]["date"])]
    )
    return IntradayLabelRun(
        dates=requested_dates,
        processed_dates=tuple(processed),
        skipped_dates=tuple(skipped),
        failed_dates=tuple(sorted(failed_set)),
        shard_paths=tuple(value[0] for value in paired),
        manifests=tuple(value[1] for value in paired),
        scheduler_run=scheduler_run,
    )


def intraday_label_code_revision() -> str:
    digest = hashlib.sha256()
    digest.update(Path(__file__).read_bytes())
    digest.update(Path(build_intraday_price_primitives.__code__.co_filename).read_bytes())
    return digest.hexdigest()


def _day_fingerprint(
    *,
    date: str,
    codes: Sequence[str],
    spec: IntradayLabelSpec,
    code_revision: str,
) -> dict[str, object]:
    payload = {
        "date": date,
        "label_family_id": spec.family_id,
        "factor_window_id": spec.factor_window_id,
        "schema_version": spec.schema_version,
        "label_spec_hash": spec.spec_hash,
        "code_revision": code_revision,
        "expected_codes_hash": _codes_hash(codes),
        "expected_code_count": len(codes),
        "query_data_time_upper_bound": (
            f"{date} {spec.target_end_exclusive.isoformat()}"
        ),
    }
    payload["fingerprint"] = _mapping_hash(payload)
    return payload


def _completed_shard_matches(
    shard: Path,
    manifest_path: Path,
    *,
    expected: Mapping[str, object],
    expected_rows: int,
    spec: IntradayLabelSpec,
) -> bool:
    if not shard.is_file() or not manifest_path.is_file():
        return False
    try:
        manifest = _read_json(manifest_path)
        parquet = pq.ParquetFile(shard)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False
    required = {
        "code",
        "date",
        *spec.price_columns,
        *spec.return_columns,
        "label_schema_version",
        "label_spec_hash",
        "code_revision",
    }
    return (
        manifest.get("fingerprint") == expected.get("fingerprint")
        and manifest.get("output_rows") == expected_rows
        and manifest.get("parquet_sha256") == _sha256_file(shard)
        and parquet.metadata.num_rows == expected_rows
        and required.issubset(parquet.schema_arrow.names)
    )


def _normalise_date(value: object) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(parsed) else parsed.date().isoformat()


def _codes_hash(codes: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(codes).encode("utf-8")).hexdigest()


def _mapping_hash(value: Mapping[str, object]) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


__all__ = [
    "DEFAULT_INTRADAY_LABEL_FAMILY_ID",
    "INTRADAY_LABEL_PIPELINE_SCHEMA_VERSION",
    "IntradayLabelPriceConsumer",
    "IntradayLabelRun",
    "finalize_intraday_label_day",
    "intraday_label_code_revision",
    "intraday_label_consumer_name",
    "load_default_intraday_label_spec",
    "run_intraday_label_build",
]
