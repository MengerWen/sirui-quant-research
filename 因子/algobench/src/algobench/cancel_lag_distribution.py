"""Leakage-safe Open5m submit-to-cancel lag distribution primitives.

This module deliberately delegates order/cancel association to
``FormalLifecycleReplay``.  Its outputs are fixed-size histograms and compact
quality counters; raw L2 events and per-order lifecycle rows are never
persisted by this study.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time
import hashlib
import json
import os
from pathlib import Path
import shutil
from types import MappingProxyType
from typing import Any, Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd
import yaml

from .event_windows import canonicalize_event_block, split_event_windows
from .formal_evaluation_specs import FactorWindowSpec
from .formal_lifecycle import begin_formal_lifecycle_replay


CANCEL_LAG_SCHEMA_VERSION = "open5m-cancel-lag-study-v1"
CANCEL_LAG_STUDY_ID = "open5m_cancel_lag_sse_szse_2026h1_v1"
SZSE_HISTORY_STUDY_ID = "open5m_cancel_lag_szse_2024_2026q2_v1"
EXPECTED_START = date(2026, 1, 5)
EXPECTED_END = date(2026, 6, 30)
EXPECTED_MARKETS = ("szse", "sse", "combined")
STUDY_CONTRACTS = {
    CANCEL_LAG_STUDY_ID: {
        "start": EXPECTED_START,
        "end": EXPECTED_END,
        "markets": EXPECTED_MARKETS,
    },
    SZSE_HISTORY_STUDY_ID: {
        "start": date(2024, 1, 2),
        "end": EXPECTED_END,
        "markets": ("szse",),
    },
}
QUALITY_FIELDS = (
    "stock_count",
    "channel_count",
    "order_messages_in_window",
    "cancel_messages_in_window",
    "target_orders_in_window",
    "matched_cancel_messages",
    "zero_lag_count",
    "negative_lag_count",
    "off_10ms_grid_count",
    "lag_ge_300s_count",
    "duplicate_order_id_count",
    "orphan_cancel_count",
    "multi_cancel_order_count",
    "trade_missing_ref_count",
    "cancel_histogram_sum",
)
DAILY_COMMIT_SCHEMA_VERSION = "open5m-cancel-lag-day-commit-v1"


@dataclass(frozen=True)
class CancelLagStudyConfig:
    schema_version: str
    study_id: str
    start: date
    end: date
    factor_window_id: str
    window_token: str
    evidence_start: time
    evidence_end_exclusive: time
    bin_width_ms: int
    lag_end_exclusive_ms: int
    markets: tuple[str, ...]
    include_calibration_dates: bool
    predefined_peak_times: tuple[object, ...]
    config_hash: str
    source_path: Path

    @property
    def bin_count(self) -> int:
        return self.lag_end_exclusive_ms // self.bin_width_ms

    @property
    def window_spec(self) -> FactorWindowSpec:
        payload = {
            "window_id": self.factor_window_id,
            "output_token": self.window_token,
            "evidence_start": self.evidence_start.isoformat(),
            "evidence_end_exclusive": self.evidence_end_exclusive.isoformat(),
        }
        return FactorWindowSpec(
            window_id=self.factor_window_id,
            market="mkt_szse" if self.markets == ("szse",) else "mkt_sse_szse",
            output_token=self.window_token,
            evidence_start=self.evidence_start,
            evidence_end_exclusive=self.evidence_end_exclusive,
            preopen_context="book_initialization_only",
            spec_hash=hashlib.sha256(
                json.dumps(payload, sort_keys=True).encode("utf-8")
            ).hexdigest(),
        )


@dataclass(frozen=True)
class CancelLagReduction:
    histogram: np.ndarray
    quality: Mapping[str, int | str]

    def __post_init__(self) -> None:
        if self.histogram.dtype != np.dtype("int64"):
            raise TypeError("cancel-lag histogram must have dtype int64")
        if self.histogram.ndim != 1:
            raise ValueError("cancel-lag histogram must be one-dimensional")
        if np.any(self.histogram < 0):
            raise ValueError("cancel-lag histogram must be non-negative")
        self.histogram.setflags(write=False)


def load_cancel_lag_study_config(path: str | Path) -> CancelLagStudyConfig:
    source = Path(path).expanduser().resolve()
    raw_bytes = source.read_bytes()
    raw = yaml.safe_load(raw_bytes)
    if not isinstance(raw, dict):
        raise ValueError("cancel-lag study config must be a mapping")
    required = {
        "schema_version",
        "study_id",
        "start",
        "end",
        "factor_window_id",
        "window_token",
        "evidence_start",
        "evidence_end_exclusive",
        "bin_width_ms",
        "lag_end_exclusive_ms",
        "markets",
        "include_calibration_dates",
        "predefined_peak_times",
    }
    missing = sorted(required - set(raw))
    if missing:
        raise ValueError(f"cancel-lag study config missing keys: {missing}")

    start = _parse_date(raw["start"], "start")
    end = _parse_date(raw["end"], "end")
    evidence_start = _parse_time(raw["evidence_start"], "evidence_start")
    evidence_end = _parse_time(
        raw["evidence_end_exclusive"], "evidence_end_exclusive"
    )
    markets = tuple(str(value) for value in raw["markets"])
    peaks = tuple(raw["predefined_peak_times"])

    errors: list[str] = []
    if raw["schema_version"] != CANCEL_LAG_SCHEMA_VERSION:
        errors.append("schema_version is not the frozen study schema")
    contract = STUDY_CONTRACTS.get(str(raw["study_id"]))
    if contract is None:
        errors.append("study_id is not a frozen cancel-lag study id")
    elif start != contract["start"] or end != contract["end"]:
        errors.append(
            f"date range must be {contract['start']} through {contract['end']}"
        )
    if str(raw["factor_window_id"]) != "open5m_v1":
        errors.append("factor_window_id must be open5m_v1")
    if str(raw["window_token"]) != "win_0930_0935":
        errors.append("window_token must be win_0930_0935")
    if evidence_start != time(9, 30) or evidence_end != time(9, 35):
        errors.append("evidence window must be [09:30:00,09:35:00)")
    if int(raw["bin_width_ms"]) != 10:
        errors.append("bin_width_ms must preserve the native 10ms grid")
    if int(raw["lag_end_exclusive_ms"]) != 300_000:
        errors.append("lag_end_exclusive_ms must be 300000")
    if contract is not None and markets != contract["markets"]:
        errors.append(f"markets must be {list(contract['markets'])}")
    if raw["include_calibration_dates"] is not True:
        errors.append("the five calibration dates must be included")
    if peaks:
        errors.append("predefined_peak_times must be empty")
    if errors:
        raise ValueError("; ".join(errors))

    return CancelLagStudyConfig(
        schema_version=str(raw["schema_version"]),
        study_id=str(raw["study_id"]),
        start=start,
        end=end,
        factor_window_id=str(raw["factor_window_id"]),
        window_token=str(raw["window_token"]),
        evidence_start=evidence_start,
        evidence_end_exclusive=evidence_end,
        bin_width_ms=int(raw["bin_width_ms"]),
        lag_end_exclusive_ms=int(raw["lag_end_exclusive_ms"]),
        markets=markets,
        include_calibration_dates=True,
        predefined_peak_times=peaks,
        config_hash=hashlib.sha256(raw_bytes).hexdigest(),
        source_path=source,
    )


def reduce_cancel_lags_from_lifecycle(
    lifecycle: pd.DataFrame,
    *,
    date: str,
    market: str,
    bin_width_ms: int = 10,
    lag_end_exclusive_ms: int = 300_000,
) -> CancelLagReduction:
    """Reduce every lifecycle ``cancel_events`` message to the native grid."""

    if market not in {"szse", "sse", "combined"}:
        raise ValueError(f"unsupported market: {market!r}")
    if bin_width_ms != 10:
        raise ValueError("cancel-lag reduction requires the native 10ms grid")
    if lag_end_exclusive_ms != 300_000:
        raise ValueError("cancel-lag reduction requires [0,300000ms)")
    required = {"submit_ts", "cancel_events"}
    missing = sorted(required - set(lifecycle.columns))
    if missing:
        raise ValueError(f"lifecycle missing required columns: {missing}")

    valid_bins: list[int] = []
    negative = 0
    off_grid = 0
    out_of_range = 0
    matched = 0
    multi_cancel_orders = 0
    for row in lifecycle.loc[:, ["submit_ts", "cancel_events"]].itertuples(
        index=False
    ):
        submit_ts = pd.Timestamp(row.submit_ts)
        cancel_events = list(row.cancel_events or ())
        multi_cancel_orders += int(len(cancel_events) > 1)
        for event in cancel_events:
            matched += 1
            delta_ns = int((pd.Timestamp(event["ts"]) - submit_ts).value)
            if delta_ns < 0:
                negative += 1
                continue
            # 10ms = 10,000,000ns.  Check nanoseconds directly so no rounding
            # can turn an off-grid observation into an accepted one.
            quantum_ns = bin_width_ms * 1_000_000
            if delta_ns % quantum_ns:
                off_grid += 1
                continue
            lag_ms = delta_ns // 1_000_000
            if lag_ms >= lag_end_exclusive_ms:
                out_of_range += 1
                continue
            valid_bins.append(int(lag_ms // bin_width_ms))

    histogram = np.bincount(
        np.asarray(valid_bins, dtype=np.int64),
        minlength=lag_end_exclusive_ms // bin_width_ms,
    ).astype(np.int64, copy=False)
    histogram = histogram[: lag_end_exclusive_ms // bin_width_ms]
    quality: dict[str, int | str] = {
        "date": str(date),
        "market": str(market),
        "target_orders_in_window": int(len(lifecycle)),
        "matched_cancel_messages": matched,
        "zero_lag_count": int(histogram[0]),
        "negative_lag_count": negative,
        "off_10ms_grid_count": off_grid,
        "lag_ge_300s_count": out_of_range,
        "multi_cancel_order_count": multi_cancel_orders,
        "cancel_histogram_sum": int(histogram.sum()),
        "status": "complete",
    }
    if negative or off_grid or out_of_range:
        quality["status"] = "failed_invalid_lag"
        raise ValueError(
            "invalid cancel lag(s): "
            f"negative={negative}, off_grid={off_grid}, out_of_range={out_of_range}"
        )
    if int(histogram.sum()) != matched:
        raise RuntimeError("cancel histogram does not conserve matched messages")
    return CancelLagReduction(histogram, MappingProxyType(quality))


@dataclass(frozen=True)
class CancelLagConsumer:
    config_path: str
    output_root: str

    def __call__(self, item: Any) -> Any:
        # Imports remain local so the pure reducer can be used without the
        # snapshot scheduler on a developer workstation.
        from snapshot.events import build_event_stream
        from snapshot.scheduler import ConsumerOutput

        config = load_cancel_lag_study_config(self.config_path)
        market = _market_for_code(str(item.code))
        events = build_event_stream(item.order, item.trade, item.cancel)
        histogram = np.zeros(config.bin_count, dtype=np.int64)
        quality: dict[str, int | str] = {
            "date": str(item.date),
            "market": market,
            "stock_count": 1,
            "channel_count": 0,
            "order_messages_in_window": 0,
            "cancel_messages_in_window": 0,
            "target_orders_in_window": 0,
            "matched_cancel_messages": 0,
            "zero_lag_count": 0,
            "negative_lag_count": 0,
            "off_10ms_grid_count": 0,
            "lag_ge_300s_count": 0,
            "duplicate_order_id_count": 0,
            "orphan_cancel_count": 0,
            "multi_cancel_order_count": 0,
            "trade_missing_ref_count": 0,
            "cancel_histogram_sum": 0,
            "status": "complete",
        }

        for _, channel_events in events.groupby("channel_no", sort=True):
            block = canonicalize_event_block(
                channel_events.reset_index(drop=True),
                window_spec=config.window_spec,
            )
            windows = split_event_windows(block)
            if windows.context_events.empty and windows.evidence_events.empty:
                continue
            quality["channel_count"] = int(quality["channel_count"]) + 1
            evidence = windows.evidence_events
            quality["order_messages_in_window"] = int(
                quality["order_messages_in_window"]
            ) + int(evidence["etype"].eq("order").sum())
            quality["cancel_messages_in_window"] = int(
                quality["cancel_messages_in_window"]
            ) + int(evidence["etype"].eq("cancel").sum())

            replay_events = block.frame.iloc[block.replay_positions]
            replay_orders = replay_events.loc[
                replay_events["etype"].eq("order"), "order_id"
            ]
            quality["duplicate_order_id_count"] = int(
                quality["duplicate_order_id_count"]
            ) + int(replay_orders.duplicated(keep=False).sum())

            replay = begin_formal_lifecycle_replay(windows)
            for row in replay_events.itertuples(index=False):
                replay.consume(row)
            lifecycle = replay.finish()
            reduced = reduce_cancel_lags_from_lifecycle(
                lifecycle,
                date=str(item.date),
                market=market,
                bin_width_ms=config.bin_width_ms,
                lag_end_exclusive_ms=config.lag_end_exclusive_ms,
            )
            histogram += reduced.histogram
            for field in (
                "target_orders_in_window",
                "matched_cancel_messages",
                "zero_lag_count",
                "negative_lag_count",
                "off_10ms_grid_count",
                "lag_ge_300s_count",
                "multi_cancel_order_count",
            ):
                quality[field] = int(quality[field]) + int(reduced.quality[field])

            anomalies = [
                str(value)
                for values in lifecycle.get(
                    "anomaly_reasons", pd.Series(dtype=object)
                )
                for value in (values or ())
            ]
            anomalies.extend(
                str(value)
                for value in lifecycle.attrs.get("orphan_event_anomalies", ())
            )
            quality["orphan_cancel_count"] = int(
                quality["orphan_cancel_count"]
            ) + sum("missing_order_ref:cancel:" in value for value in anomalies)
            quality["trade_missing_ref_count"] = int(
                quality["trade_missing_ref_count"]
            ) + sum("missing_order_ref:trade:" in value for value in anomalies)
            del lifecycle, replay

        quality["cancel_histogram_sum"] = int(histogram.sum())
        if int(quality["cancel_histogram_sum"]) != int(
            quality["matched_cancel_messages"]
        ):
            raise RuntimeError("stock-day histogram does not conserve cancel messages")
        if int(quality["orphan_cancel_count"]):
            quality["status"] = "failed_orphan_cancel"
            raise ValueError(
                f"orphan cancel references: {quality['orphan_cancel_count']}"
            )
        if int(quality["duplicate_order_id_count"]):
            quality["status"] = "failed_duplicate_order_id"
            raise ValueError(
                "duplicate order ids require lifecycle attribution review: "
                f"{quality['duplicate_order_id_count']}"
            )

        payload = {
            "schema_version": CANCEL_LAG_SCHEMA_VERSION,
            "config_hash": config.config_hash,
            "date": str(item.date),
            "code": str(item.code),
            "market": market,
            # A dense stock histogram is 240 KiB.  Sparse IPC preserves every
            # count while avoiding roughly 1.2 GiB of full-market process-pool
            # traffic; the day reducer reconstructs the frozen dense grid.
            "histogram_nonzero_bins": np.flatnonzero(histogram).astype(
                np.int32, copy=False
            ),
            "histogram_nonzero_counts": histogram[histogram != 0].astype(
                np.int64, copy=False
            ),
            "quality": dict(quality),
        }
        return ConsumerOutput(payload=payload)


def finalize_cancel_lag_day(
    date: str,
    task_records: Sequence[Any],
    *,
    output_root: str | Path,
    config_hash: str,
    markets: Sequence[str] = EXPECTED_MARKETS,
    provenance: Mapping[str, object] | None = None,
) -> tuple[Path, ...]:
    """Atomically publish the requested market views for one completed day.

    The canonical manifest is the visibility boundary.  Parquet files without
    a valid manifest are never considered resumable.  A retry may safely
    replace uncommitted files and publishes the manifest only after every
    checksum and conservation check passes.
    """

    day = _parse_date(date, "date").isoformat()
    requested_markets = _normalize_output_markets(markets)
    base_markets = tuple(
        market for market in requested_markets if market != "combined"
    )
    root = Path(output_root).expanduser().resolve()
    manifest_path = _daily_manifest_path(root, day)
    if manifest_path.is_file():
        return _validate_daily_manifest(
            manifest_path,
            expected_config_hash=config_hash,
            expected_markets=requested_markets,
        )

    failed = [
        record
        for record in task_records
        if str(getattr(record, "status", ""))
        not in {"done", "skipped_no_data"}
    ]
    if failed:
        identities = [
            f"{getattr(record, 'code', '?')}:{getattr(record, 'status', '?')}"
            for record in failed[:10]
        ]
        raise ValueError("day contains failed stock tasks: " + ", ".join(identities))

    histograms = {
        market: np.zeros(30_000, dtype=np.int64)
        for market in base_markets
    }
    qualities = {
        market: _empty_quality(day, market) for market in base_markets
    }
    seen_codes: set[str] = set()
    for record in task_records:
        code = str(getattr(record, "code", ""))
        if code in seen_codes:
            raise ValueError(f"duplicate stock task record for {day}/{code}")
        seen_codes.add(code)
        market = _market_for_code(code)
        if market not in base_markets:
            raise ValueError(f"{day}/{code} is outside requested markets")
        status = str(getattr(record, "status", ""))
        if status == "skipped_no_data":
            qualities[market]["stock_count"] += 1
            continue
        payload = getattr(record, "payload", None)
        if not isinstance(payload, Mapping):
            raise TypeError(f"stock task payload is not a mapping: {day}/{code}")
        if payload.get("schema_version") != CANCEL_LAG_SCHEMA_VERSION:
            raise ValueError(f"stock task payload schema mismatch: {day}/{code}")
        if str(payload.get("config_hash")) != str(config_hash):
            raise ValueError(f"stock task config hash mismatch: {day}/{code}")
        if str(payload.get("date")) != day or str(payload.get("market")) != market:
            raise ValueError(f"stock task identity mismatch: {day}/{code}")
        histogram = _payload_histogram(payload, day=day, code=code)
        if np.any(histogram < 0):
            raise ValueError(f"negative stock histogram count: {day}/{code}")
        quality = payload.get("quality")
        if not isinstance(quality, Mapping) or quality.get("status") != "complete":
            raise ValueError(f"stock quality is not complete: {day}/{code}")
        histograms[market] += histogram
        for field in QUALITY_FIELDS:
            qualities[market][field] += int(quality.get(field, 0))

    if "combined" in requested_markets:
        histograms["combined"] = histograms["szse"] + histograms["sse"]
        qualities["combined"] = _empty_quality(day, "combined")
        for field in QUALITY_FIELDS:
            qualities["combined"][field] = sum(
                int(qualities[market][field]) for market in ("szse", "sse")
            )
    for market in requested_markets:
        quality = qualities[market]
        quality["cancel_histogram_sum"] = int(histograms[market].sum())
        if quality["cancel_histogram_sum"] != quality["matched_cancel_messages"]:
            raise RuntimeError(f"{day}/{market} histogram conservation failed")
        if any(
            quality[field]
            for field in (
                "negative_lag_count",
                "off_10ms_grid_count",
                "lag_ge_300s_count",
                "orphan_cancel_count",
                "duplicate_order_id_count",
            )
        ):
            raise ValueError(f"{day}/{market} failed quality gates")

    staging = root / ".staging" / f"date={day}.{uuid4().hex}"
    staging.mkdir(parents=True, exist_ok=False)
    try:
        staged_files: dict[str, Path] = {}
        for market in requested_markets:
            frame = _sparse_histogram_frame(day, market, histograms[market])
            path = staging / f"market={market}.parquet"
            frame.to_parquet(path, index=False)
            staged_files[f"daily_{market}"] = path
        quality_path = staging / "quality.parquet"
        pd.DataFrame([qualities[market] for market in requested_markets]).to_parquet(
            quality_path, index=False
        )
        staged_files["quality"] = quality_path

        canonical: dict[str, Path] = {
            f"daily_{market}": root
            / "daily"
            / f"market={market}"
            / f"date={day}.parquet"
            for market in requested_markets
        }
        canonical["quality"] = (
            root / "quality" / "daily" / f"date={day}.parquet"
        )
        components: list[dict[str, object]] = []
        for name, target in canonical.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            source = staged_files[name]
            os.replace(source, target)
            components.append(
                {
                    "name": name,
                    "path": str(target.relative_to(root)).replace("\\", "/"),
                    "byte_size": int(target.stat().st_size),
                    "sha256": _sha256_file(target),
                }
            )
        manifest = {
            "schema_version": DAILY_COMMIT_SCHEMA_VERSION,
            "date": day,
            "config_hash": str(config_hash),
            "markets": list(requested_markets),
            "components": components,
            "stock_task_count": len(task_records),
            "market_histogram_sums": {
                market: int(histograms[market].sum()) for market in requested_markets
            },
        }
        if provenance is not None:
            manifest["provenance"] = dict(provenance)
        _atomic_write_json(manifest_path, manifest)
        return _validate_daily_manifest(
            manifest_path,
            expected_config_hash=config_hash,
            expected_markets=requested_markets,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _payload_histogram(
    payload: Mapping[str, object], *, day: str, code: str
) -> np.ndarray:
    """Decode current sparse payloads and legacy dense resume/test payloads."""

    if "histogram" in payload:
        histogram = np.asarray(payload.get("histogram"))
        if histogram.dtype != np.dtype("int64") or histogram.shape != (30_000,):
            raise ValueError(
                f"invalid stock histogram shape/dtype: {day}/{code}"
            )
        return histogram

    bins = np.asarray(payload.get("histogram_nonzero_bins"))
    counts = np.asarray(payload.get("histogram_nonzero_counts"))
    if bins.dtype != np.dtype("int32") or counts.dtype != np.dtype("int64"):
        raise ValueError(f"invalid sparse histogram dtype: {day}/{code}")
    if bins.ndim != 1 or counts.ndim != 1 or bins.shape != counts.shape:
        raise ValueError(f"invalid sparse histogram shape: {day}/{code}")
    if len(bins) and (
        int(bins[0]) < 0
        or int(bins[-1]) >= 30_000
        or np.any(bins[1:] <= bins[:-1])
    ):
        raise ValueError(f"invalid sparse histogram bins: {day}/{code}")
    if np.any(counts <= 0):
        raise ValueError(f"invalid sparse histogram counts: {day}/{code}")
    histogram = np.zeros(30_000, dtype=np.int64)
    histogram[bins] = counts
    return histogram


def completed_cancel_lag_dates(
    output_root: str | Path, *, config_hash: str
) -> tuple[str, ...]:
    root = Path(output_root).expanduser().resolve()
    manifest_dir = root / "daily" / "manifests"
    if not manifest_dir.is_dir():
        return ()
    completed: list[str] = []
    for path in sorted(manifest_dir.glob("date=*.json")):
        _validate_daily_manifest(path, expected_config_hash=config_hash)
        completed.append(path.stem.removeprefix("date="))
    return tuple(completed)


def aggregate_cancel_lag_days(
    output_root: str | Path,
    *,
    expected_dates: Sequence[str] | None = None,
    markets: Sequence[str] = EXPECTED_MARKETS,
) -> tuple[Path, ...]:
    """Build dense all-period aggregates and the canonical quality table."""

    root = Path(output_root).expanduser().resolve()
    dates = (
        tuple(str(value) for value in expected_dates)
        if expected_dates is not None
        else tuple(
            path.stem.removeprefix("date=")
            for path in sorted((root / "daily" / "manifests").glob("date=*.json"))
        )
    )
    if not dates:
        raise ValueError("no committed cancel-lag dates to aggregate")
    requested_markets = _normalize_output_markets(markets)
    aggregate_dir = root / "aggregate"
    aggregate_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    dense_by_market: dict[str, np.ndarray] = {}
    quality_parts: list[pd.DataFrame] = []
    for day in dates:
        manifest_path = _daily_manifest_path(root, day)
        if not manifest_path.is_file():
            raise FileNotFoundError(f"missing committed day: {day}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        config_hash = str(manifest.get("config_hash", ""))
        paths = _validate_daily_manifest(
            manifest_path,
            expected_config_hash=config_hash,
            expected_markets=requested_markets,
        )
        quality_parts.append(
            pd.read_parquet(next(path for path in paths if "quality" in path.parts))
        )
    for market in requested_markets:
        dense = np.zeros(30_000, dtype=np.int64)
        for day in dates:
            frame = pd.read_parquet(
                root / "daily" / f"market={market}" / f"date={day}.parquet"
            )
            if not frame.empty:
                bins = frame["lag_bin_ms"].to_numpy(dtype=np.int64) // 10
                counts = frame["cancel_message_count"].to_numpy(dtype=np.int64)
                dense[bins] += counts
        dense_by_market[market] = dense
        total = int(dense.sum())
        frame = pd.DataFrame(
            {
                "market": market,
                "lag_bin_ms": np.arange(30_000, dtype=np.int64) * 10,
                "cancel_message_count": dense,
            }
        )
        frame["share"] = (
            frame["cancel_message_count"].astype(float) / total if total else 0.0
        )
        frame["cumulative_share"] = frame["share"].cumsum()
        parquet = aggregate_dir / f"delta_t_{market}_10ms.parquet"
        csv = aggregate_dir / f"delta_t_{market}_10ms.csv"
        _atomic_write_parquet(frame, parquet)
        _atomic_write_csv(frame, csv)
        outputs.extend((parquet, csv))
    if "combined" in requested_markets and not np.array_equal(
        dense_by_market["combined"], dense_by_market["szse"] + dense_by_market["sse"]
    ):
        raise RuntimeError("all-period combined histogram is not additive")
    quality = pd.concat(quality_parts, ignore_index=True)
    quality_path = root / "quality" / "daily_quality_by_market.parquet"
    _atomic_write_parquet(quality, quality_path)
    outputs.append(quality_path)
    return tuple(outputs)


def load_cancel_lag_universe(
    reference_algobench_root: str | Path,
    dates: Sequence[str],
    *,
    extra_instruments_path: str | Path | None = None,
) -> pd.DataFrame:
    """Load the accepted offline L1 cache and build point-in-time A shares."""

    from .formal_reference import _read_l1_dataset, load_formal_dates

    requested = tuple(sorted(dict.fromkeys(str(value) for value in dates)))
    if not requested:
        return pd.DataFrame(columns=["date", "code", "market", "exchange"])
    cfg = _offline_reference_config(reference_algobench_root)
    calendar = load_formal_dates(
        cfg, start_date=requested[0], end_date=requested[-1]
    )
    missing_dates = sorted(set(requested) - set(calendar))
    if missing_dates:
        raise ValueError(
            f"accepted L1 calendar is missing study dates: {missing_dates[:10]}"
        )
    instruments = _read_l1_dataset(
        cfg,
        "instruments",
        required_columns=(
            "code",
            "exchange",
            "security_type",
            "listed_date",
            "de_listed_date",
        ),
    ).copy()
    if extra_instruments_path is not None:
        extra_path = Path(extra_instruments_path).expanduser().resolve()
        if not extra_path.is_file():
            raise ValueError(f"XSHG instrument cache does not exist: {extra_path}")
        extra = pd.read_parquet(extra_path)
        required = {
            "code", "exchange", "security_type", "listed_date", "de_listed_date"
        }
        missing = sorted(required - set(extra.columns))
        if missing:
            raise ValueError(f"XSHG instrument cache is missing columns: {missing}")
        if extra.empty or not extra["exchange"].astype(str).eq("XSHG").all():
            raise ValueError("extra instrument cache must contain only XSHG rows")
        instruments = pd.concat([instruments, extra], ignore_index=True)
    instruments["code"] = instruments["code"].astype("string").str.strip()
    exchange = instruments["exchange"].astype("string").str.strip()
    ordinary = instruments["security_type"].astype("string").eq("CS")
    code = instruments["code"]
    scoped = ordinary & (
        (exchange.eq("XSHE") & code.str.fullmatch(r"[03]\d{5}", na=False))
        | (exchange.eq("XSHG") & code.str.fullmatch(r"6\d{5}", na=False))
    )
    instruments = instruments.loc[scoped].copy()
    if instruments.empty:
        raise ValueError("accepted L1 cache contains no XSHE/XSHG ordinary A shares")
    if instruments["code"].duplicated().any():
        duplicates = instruments.loc[
            instruments["code"].duplicated(False), "code"
        ].astype(str).unique()
        raise ValueError(f"accepted L1 instruments contain duplicate codes: {duplicates[:10]}")
    listed = pd.to_datetime(instruments["listed_date"], errors="coerce")
    delisted_text = instruments["de_listed_date"].fillna("").astype(str).str.strip()
    delisted = pd.to_datetime(delisted_text, errors="coerce")
    if listed.isna().any() or (delisted_text.ne("") & delisted.isna()).any():
        raise ValueError("accepted L1 instruments contain invalid listing dates")
    parts: list[pd.DataFrame] = []
    for day in requested:
        stamp = pd.Timestamp(day)
        active = listed.le(stamp) & (delisted.isna() | delisted.ge(stamp))
        selected = instruments.loc[active, ["code", "exchange"]].copy()
        selected["date"] = day
        selected["market"] = selected["exchange"].map(
            {"XSHE": "szse", "XSHG": "sse"}
        )
        parts.append(selected[["date", "code", "market", "exchange"]])
    universe = pd.concat(parts, ignore_index=True)
    universe = universe.sort_values(["date", "market", "code"], kind="mergesort")
    universe = universe.reset_index(drop=True)
    if universe.duplicated(["date", "code"]).any():
        raise ValueError("point-in-time cancel-lag universe contains duplicates")
    return universe


def load_cancel_lag_calendar(
    reference_algobench_root: str | Path,
    *,
    start: str,
    end: str,
) -> tuple[str, ...]:
    """Read the accepted offline L1 trading calendar for the frozen interval."""

    from .formal_reference import load_formal_dates

    cfg = _offline_reference_config(reference_algobench_root)
    return tuple(load_formal_dates(cfg, start_date=start, end_date=end))


def _offline_reference_config(reference_algobench_root: str | Path):
    from .config import BenchConfig
    from .paths import DEFAULT_LOWLAT_SRC, DEFAULT_SNAPSHOT_SRC

    root = Path(reference_algobench_root).expanduser().resolve()
    return BenchConfig(
        raw={},
        path=root / "offline-reference",
        output_root=root,
        lowlat_src=DEFAULT_LOWLAT_SRC,
        snapshot_src=DEFAULT_SNAPSHOT_SRC,
        config_hash="offline-reference",
    )


def _sparse_histogram_frame(
    day: str, market: str, histogram: np.ndarray
) -> pd.DataFrame:
    indices = np.flatnonzero(histogram)
    return pd.DataFrame(
        {
            "date": day,
            "market": market,
            "lag_bin_ms": indices.astype(np.int64) * 10,
            "cancel_message_count": histogram[indices].astype(np.int64),
        }
    )


def _empty_quality(day: str, market: str) -> dict[str, Any]:
    return {
        "date": day,
        "market": market,
        **{field: 0 for field in QUALITY_FIELDS},
        "status": "complete",
    }


def _daily_manifest_path(root: Path, day: str) -> Path:
    return root / "daily" / "manifests" / f"date={day}.json"


def _validate_daily_manifest(
    path: Path,
    *,
    expected_config_hash: str,
    expected_markets: Sequence[str] | None = None,
) -> tuple[Path, ...]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid daily commit manifest: {path}") from exc
    if payload.get("schema_version") != DAILY_COMMIT_SCHEMA_VERSION:
        raise ValueError(f"daily commit schema mismatch: {path}")
    if str(payload.get("config_hash")) != str(expected_config_hash):
        raise ValueError(f"daily commit config hash mismatch: {path}")
    root = path.parents[2]
    outputs: list[Path] = []
    manifest_markets = tuple(payload.get("markets", EXPECTED_MARKETS))
    manifest_markets = _normalize_output_markets(manifest_markets)
    if expected_markets is not None and manifest_markets != _normalize_output_markets(
        expected_markets
    ):
        raise ValueError(f"daily commit market scope mismatch: {path}")
    components = payload.get("components")
    if not isinstance(components, list) or len(components) != len(manifest_markets) + 1:
        raise ValueError(f"daily commit component inventory is incomplete: {path}")
    expected_names = {"quality", *(f"daily_{market}" for market in manifest_markets)}
    component_names = {
        str(component.get("name")) for component in components if isinstance(component, dict)
    }
    if component_names != expected_names:
        raise ValueError(f"daily commit component identities are incomplete: {path}")
    for component in components:
        if not isinstance(component, dict):
            raise ValueError(f"invalid daily commit component: {path}")
        target = (root / str(component.get("path", ""))).resolve()
        if root not in target.parents or not target.is_file():
            raise ValueError(f"daily commit component is missing: {target}")
        if int(component.get("byte_size", -1)) != target.stat().st_size:
            raise ValueError(f"daily commit component size mismatch: {target}")
        if str(component.get("sha256")) != _sha256_file(target):
            raise ValueError(f"daily commit component hash mismatch: {target}")
        outputs.append(target)
    return tuple(outputs) + (path,)


def _normalize_output_markets(markets: Sequence[str]) -> tuple[str, ...]:
    normalized = tuple(str(market) for market in markets)
    if normalized not in {("szse",), ("sse",), EXPECTED_MARKETS}:
        raise ValueError(
            "market outputs must be [szse], [sse], or [szse, sse, combined]"
        )
    return normalized


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _atomic_write_csv(frame: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        frame.to_csv(temporary, index=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _market_for_code(code: str) -> str:
    normalized = code.strip().split(".", 1)[0].zfill(6)
    if normalized.startswith(("0", "3")):
        return "szse"
    if normalized.startswith("6"):
        return "sse"
    raise ValueError(f"code is outside the frozen A-share market scope: {code!r}")


def _parse_date(value: object, label: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"{label} must be YYYY-MM-DD") from exc


def _parse_time(value: object, label: str) -> time:
    try:
        return time.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"{label} must be HH:MM:SS") from exc


__all__ = [
    "CANCEL_LAG_SCHEMA_VERSION",
    "SZSE_HISTORY_STUDY_ID",
    "CancelLagConsumer",
    "CancelLagReduction",
    "CancelLagStudyConfig",
    "aggregate_cancel_lag_days",
    "completed_cancel_lag_dates",
    "finalize_cancel_lag_day",
    "load_cancel_lag_study_config",
    "load_cancel_lag_calendar",
    "load_cancel_lag_universe",
    "reduce_cancel_lags_from_lifecycle",
]
