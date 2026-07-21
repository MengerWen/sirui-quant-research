"""Deterministic conditional placebo artifacts for formal stage-2 factors.

The sufficient artifact is built during the only stock-day replay.  It keeps
only order/cancellation identities, causal state bins, aggregation weights,
and lifecycle endpoints needed to re-score null links.  It does not retain raw
L2 rows and the calibration functions never access labels, returns, or prices
after the formal evidence window.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import asdict, dataclass
from datetime import time
import hashlib
import json
import math
from pathlib import Path
import re
import time as time_module
from typing import Mapping, MutableMapping

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .formal_artifact_commit import (
    ARTIFACT_COMMIT_PHASE_FIELDS,
    SUPPORTED_COMMIT_SCHEMA_VERSIONS,
    ArtifactCommitTelemetry,
    ClosedArtifactComponent,
    begin_artifact_generation,
    close_artifact_component,
    resolve_artifact_components,
)


PLACEBO_SUFFICIENT_SCHEMA_VERSION = "placebo_sufficient_v1"
PLACEBO_RESULT_SCHEMA_VERSION = "conditional_placebo_v1"
PLACEBO_MECHANISMS = (
    "shift_cancel_time",
    "shuffle_replacement_quantity",
    "sample_non_cancel_order",
    "randomize_cancel_replacement_relation",
)
EVIDENCE_START = time(9, 30)
EVIDENCE_END = time(10, 30)
STATE_TIME_BUCKET_SECONDS = 300
STATE_INTENSITY_BUCKET_SECONDS = 60
_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|holdout|(^|_)ic($|_))", re.IGNORECASE
)

STATE_COLUMNS = (
    "time_bucket",
    "spread_bucket",
    "imbalance_bucket",
    "intensity_bucket",
    "price_bucket",
)
ANCHOR_COLUMNS = (
    "schema_version",
    "date",
    "code",
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "cancel_ts",
    "old_submit_seq",
    "old_submit_ts",
    "side",
    "cancel_event_qty",
    "cancel_remaining_before",
    "old_price_tick",
    "spread_ticks_pre",
    *STATE_COLUMNS,
    "state_key",
    "observable_state",
)
ORDER_COLUMNS = (
    "schema_version",
    "date",
    "code",
    "channel_no",
    "order_id",
    "submit_seq",
    "submit_ts",
    "terminal_seq",
    "terminal_ts",
    "first_trade_seq",
    "traded_qty",
    "side",
    "submit_qty",
    "submit_price_tick",
    "amount_reference_price_tick_pre",
    "count_eligible_pre",
    "qty_eligible_pre",
    "amount_eligible_pre",
    "observable_for_lifecycle",
    "is_observed_replacement",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    *STATE_COLUMNS,
    "state_key",
    "observable_state",
)
RESULT_COLUMNS = (
    "schema_version",
    "input_fingerprint",
    "config_hash",
    "date",
    "code",
    "channel_no",
    "cancel_order_id",
    "cancel_seq",
    "replacement_order_id",
    "side",
    "real_score",
    "nonrandom_score",
    "null_sample_count",
    "effective_permutations",
    "mechanism_valid_counts_json",
    "failure_reason",
)


@dataclass(frozen=True)
class PlaceboConfig:
    """All stochastic controls are explicit and fingerprinted."""

    seed: int
    permutations: int
    min_stratum_size: int
    min_effective_permutations: int
    permutation_batch_size: int

    def __post_init__(self) -> None:
        seed = int(self.seed)
        if seed < 0 or float(seed) != float(self.seed):
            raise ValueError("placebo seed must be a non-negative integer")
        object.__setattr__(self, "seed", seed)
        for name in (
            "permutations",
            "min_stratum_size",
            "min_effective_permutations",
            "permutation_batch_size",
        ):
            value = int(getattr(self, name))
            if value <= 0 or float(value) != float(getattr(self, name)):
                raise ValueError(f"{name} must be a positive integer")
            object.__setattr__(self, name, value)
        if self.min_stratum_size < 2:
            raise ValueError("min_stratum_size must be at least two")

    @property
    def config_hash(self) -> str:
        return _mapping_hash(
            {
                "schema_version": PLACEBO_RESULT_SCHEMA_VERSION,
                "mechanisms": PLACEBO_MECHANISMS,
                **asdict(self),
            }
        )


@dataclass(frozen=True)
class LinkScoringConfig:
    theta_wall_seconds: float
    theta_events: float
    theta_qty: float
    theta_price: float
    p: float
    w_t: float
    w_q: float
    w_p: float
    sequence: str
    include_price: bool = True

    def __post_init__(self) -> None:
        for name in (
            "theta_wall_seconds",
            "theta_events",
            "theta_qty",
            "theta_price",
            "p",
        ):
            object.__setattr__(self, name, _positive(getattr(self, name), name))
        for name in ("w_t", "w_q", "w_p"):
            object.__setattr__(self, name, _non_negative(getattr(self, name), name))
        sequence = str(self.sequence).removeprefix("seq_")
        if sequence not in {"cancel_first", "replace_first", "both"}:
            raise ValueError(f"unsupported placebo sequence: {self.sequence!r}")
        object.__setattr__(self, "sequence", sequence)


@dataclass(frozen=True)
class PlaceboSufficientArtifact:
    anchors: pd.DataFrame
    orders: pd.DataFrame
    fingerprint: str
    date: str = ""
    code: str = ""
    channel_nos: tuple[int, ...] = ()
    schema_version: str = PLACEBO_SUFFICIENT_SCHEMA_VERSION

    def retained_bytes(self) -> int:
        return int(
            self.anchors.memory_usage(index=True, deep=True).sum()
            + self.orders.memory_usage(index=True, deep=True).sum()
            + len(self.fingerprint.encode("utf-8"))
            + len(self.date.encode("utf-8"))
            + len(self.code.encode("utf-8"))
            + 8 * len(self.channel_nos)
        )

    def __post_init__(self) -> None:
        _validate_columns(self.anchors, ANCHOR_COLUMNS, "placebo anchors")
        _validate_columns(self.orders, ORDER_COLUMNS, "placebo orders")
        if self.anchors.duplicated(["channel_no", "cancel_seq", "cancel_order_id"]).any():
            raise ValueError("placebo anchors contain duplicate identities")
        if self.orders.duplicated(["channel_no", "order_id"]).any():
            raise ValueError("placebo orders contain duplicate identities")
        if not re.fullmatch(r"[0-9a-f]{64}", str(self.fingerprint)):
            raise ValueError("placebo sufficient fingerprint must be sha256")
        if (not self.date or not self.code) and (
            not self.anchors.empty or not self.orders.empty
        ):
            date, code, channel_nos = _identity_from_sufficient_frames(
                self.anchors,
                self.orders,
            )
            object.__setattr__(self, "date", date)
            object.__setattr__(self, "code", code)
            object.__setattr__(self, "channel_nos", channel_nos)
        if self.date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.date):
            raise ValueError("placebo sufficient date must be canonical")
        if self.code and not re.fullmatch(r"[03]\d{5}", self.code):
            raise ValueError("placebo sufficient code must be a six-digit SZSE code")
        channels = tuple(sorted(dict.fromkeys(int(value) for value in self.channel_nos)))
        object.__setattr__(self, "channel_nos", channels)


@dataclass(frozen=True)
class PlaceboCalibration:
    results: pd.DataFrame
    manifest: Mapping[str, object]

    def __post_init__(self) -> None:
        _validate_columns(self.results, RESULT_COLUMNS, "placebo results")


def build_placebo_sufficient(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    pair_candidates: pd.DataFrame | None = None,
    *,
    observed_replacement_ids: Collection[int] | np.ndarray | None = None,
    telemetry: MutableMapping[str, float] | None = None,
) -> PlaceboSufficientArtifact:
    """Create minimal irreversible state-binned inputs from shared artifacts."""

    if pair_candidates is not None and observed_replacement_ids is not None:
        raise ValueError(
            "pair_candidates and observed_replacement_ids are mutually exclusive"
        )

    _reject_forbidden_columns(lifecycle, "lifecycle")
    _reject_forbidden_columns(event_prestate, "event_prestate")
    required_lifecycle = {
        "date", "code", "channel_no", "order_id", "submit_seq", "submit_ts",
        "terminal_seq", "terminal_ts", "first_trade_seq", "traded_qty",
        "side", "submit_qty",
        "submit_price_tick", "amount_reference_price_tick_pre",
        "count_eligible_pre", "qty_eligible_pre", "amount_eligible_pre",
        "observable_for_lifecycle", "cancel_events",
    }
    required_prestate = {
        "date", "code", "channel_no", "seq", "ts", "event_pos", "event_leg",
        "action_order_id", "action_side", "price_tick", "spread_ticks_pre",
        "book_imbalance_pre", "best_bid_tick_pre", "best_ask_tick_pre",
        "pre_state_complete_pre",
    }
    _require_columns(lifecycle, required_lifecycle, "lifecycle")
    _require_columns(event_prestate, required_prestate, "event_prestate")
    if lifecycle.empty:
        return empty_placebo_sufficient()

    life = lifecycle.copy()
    life["order_id"] = pd.to_numeric(life["order_id"], errors="raise").astype("int64")
    if life["order_id"].duplicated().any():
        raise ValueError("placebo sufficient lifecycle requires unique order_id")
    state = _state_frame(event_prestate)
    order_state = state.loc[state["event_leg"].astype(str).eq("order")].copy()
    cancel_state = state.loc[state["event_leg"].astype(str).eq("cancel")].copy()
    if order_state["action_order_id"].duplicated().any():
        raise ValueError("placebo order state contains duplicate order_id")

    if observed_replacement_ids is not None:
        replacement_values = getattr(
            observed_replacement_ids,
            "replacement_order_ids",
            observed_replacement_ids,
        )
        observed_replacements = {
            int(value) for value in np.asarray(tuple(replacement_values)).ravel()
        }
    else:
        observed_replacements = (
            set(
                pd.to_numeric(
                    pair_candidates["replacement_order_id"], errors="raise"
                ).astype(int)
            )
            if pair_candidates is not None
            and not pair_candidates.empty
            and "replacement_order_id" in pair_candidates
            else set()
        )
    order_state_columns = [
        "action_order_id",
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        *STATE_COLUMNS,
        "state_key",
        "observable_state",
    ]
    matched_state = (
        order_state.loc[:, order_state_columns]
        .set_index("action_order_id")
        .reindex(life["order_id"].to_numpy())
        .reset_index(drop=True)
    )
    order_data: dict[str, object] = {
        "schema_version": np.full(
            len(life), PLACEBO_SUFFICIENT_SCHEMA_VERSION, dtype=object
        ),
        "date": life["date"].astype(str).to_numpy(),
        "code": life["code"].astype(str).str.zfill(6).to_numpy(),
        "channel_no": _integer_array(life["channel_no"], default=-1),
        "order_id": life["order_id"].to_numpy(dtype="int64"),
        "submit_seq": _integer_array(life["submit_seq"], default=-1),
        "submit_ts": pd.to_datetime(life["submit_ts"], errors="raise").to_numpy(),
        "terminal_seq": _integer_array(life["terminal_seq"], default=-1),
        "terminal_ts": pd.to_datetime(life["terminal_ts"], errors="coerce").to_numpy(),
        "first_trade_seq": _integer_array(life["first_trade_seq"], default=-1),
        "traded_qty": _number_array(life["traded_qty"]),
        "side": life["side"].astype(str).to_numpy(),
        "submit_qty": _number_array(life["submit_qty"]),
        "submit_price_tick": _number_array(life["submit_price_tick"]),
        "amount_reference_price_tick_pre": _number_array(
            life["amount_reference_price_tick_pre"]
        ),
        "count_eligible_pre": _boolean_array(life["count_eligible_pre"]),
        "qty_eligible_pre": _boolean_array(life["qty_eligible_pre"]),
        "amount_eligible_pre": _boolean_array(life["amount_eligible_pre"]),
        "observable_for_lifecycle": _boolean_array(
            life["observable_for_lifecycle"]
        ),
        "is_observed_replacement": np.isin(
            life["order_id"].to_numpy(dtype="int64"),
            np.fromiter(observed_replacements, dtype="int64"),
        ),
        "best_bid_tick_pre": _number_array(matched_state["best_bid_tick_pre"]),
        "best_ask_tick_pre": _number_array(matched_state["best_ask_tick_pre"]),
    }
    for column in STATE_COLUMNS:
        order_data[column] = _integer_array(matched_state[column], default=-1)
    order_data["state_key"] = (
        matched_state["state_key"].astype("string").fillna("unobservable").to_numpy()
    )
    order_data["observable_state"] = _boolean_array(
        matched_state["observable_state"]
    )
    orders = pd.DataFrame(order_data, columns=ORDER_COLUMNS)

    cancel_values = _flatten_cancel_events(life)
    old_columns = [
        "order_id",
        "submit_seq",
        "submit_ts",
        "side",
        "submit_price_tick",
    ]
    anchors_source = cancel_state.merge(
        cancel_values,
        left_on=["action_order_id", "seq"],
        right_on=["order_id", "cancel_seq"],
        how="inner",
        sort=False,
        validate="many_to_one",
    ).merge(
        life.loc[:, old_columns],
        left_on="action_order_id",
        right_on="order_id",
        how="inner",
        sort=False,
        validate="many_to_one",
        suffixes=("", "_old"),
    )
    anchor_data: dict[str, object] = {
        "schema_version": np.full(
            len(anchors_source), PLACEBO_SUFFICIENT_SCHEMA_VERSION, dtype=object
        ),
        "date": anchors_source["date"].astype(str).to_numpy(),
        "code": anchors_source["code"].astype(str).str.zfill(6).to_numpy(),
        "channel_no": _integer_array(anchors_source["channel_no"], default=-1),
        "cancel_order_id": _integer_array(
            anchors_source["action_order_id"], default=-1
        ),
        "cancel_seq": _integer_array(anchors_source["seq"], default=-1),
        "cancel_ts": pd.to_datetime(anchors_source["ts"], errors="raise").to_numpy(),
        "old_submit_seq": _integer_array(
            anchors_source["submit_seq"], default=-1
        ),
        "old_submit_ts": pd.to_datetime(
            anchors_source["submit_ts"], errors="raise"
        ).to_numpy(),
        "side": anchors_source["side"].astype(str).to_numpy(),
        "cancel_event_qty": _number_array(anchors_source["cancel_event_qty"]),
        "cancel_remaining_before": _number_array(
            anchors_source["cancel_remaining_before"]
        ),
        "old_price_tick": _number_array(anchors_source["submit_price_tick"]),
        "spread_ticks_pre": _number_array(anchors_source["spread_ticks_pre"]),
    }
    for column in STATE_COLUMNS:
        anchor_data[column] = _integer_array(anchors_source[column], default=-1)
    anchor_data["state_key"] = (
        anchors_source["state_key"]
        .astype("string")
        .fillna("unobservable")
        .to_numpy()
    )
    anchor_data["observable_state"] = _boolean_array(
        anchors_source["observable_state"]
    )
    anchors = pd.DataFrame(anchor_data, columns=ANCHOR_COLUMNS)
    anchors = _normalise_sufficient_frame(anchors, identity="anchors")
    orders = _normalise_sufficient_frame(orders, identity="orders")
    fingerprint = sufficient_fingerprint(anchors, orders)
    identity_started = time_module.perf_counter()
    dates = tuple(dict.fromkeys(life["date"].astype(str)))
    codes = tuple(dict.fromkeys(life["code"].astype(str).str.zfill(6)))
    if len(dates) != 1 or len(codes) != 1:
        raise ValueError("placebo sufficient artifact must contain one stock-date")
    channel_nos = tuple(
        int(value)
        for value in np.unique(_integer_array(life["channel_no"], default=-1))
    )
    _record_seconds(
        telemetry,
        "placebo_identity_build",
        time_module.perf_counter() - identity_started,
    )
    return PlaceboSufficientArtifact(
        anchors=anchors,
        orders=orders,
        fingerprint=fingerprint,
        date=dates[0],
        code=codes[0],
        channel_nos=channel_nos,
    )


def empty_placebo_sufficient() -> PlaceboSufficientArtifact:
    anchors = pd.DataFrame(columns=ANCHOR_COLUMNS)
    orders = pd.DataFrame(columns=ORDER_COLUMNS)
    anchors = _normalise_sufficient_frame(anchors, identity="anchors")
    orders = _normalise_sufficient_frame(orders, identity="orders")
    return PlaceboSufficientArtifact(
        anchors=anchors,
        orders=orders,
        fingerprint=sufficient_fingerprint(anchors, orders),
        date="",
        code="",
        channel_nos=(),
    )


def sufficient_fingerprint(anchors: pd.DataFrame, orders: pd.DataFrame) -> str:
    payload = hashlib.sha256()
    payload.update(PLACEBO_SUFFICIENT_SCHEMA_VERSION.encode("utf-8"))
    for label, frame, columns in (
        ("anchors", anchors, ANCHOR_COLUMNS),
        ("orders", orders, ORDER_COLUMNS),
    ):
        stable = frame.loc[:, columns].copy()
        timestamp_columns = (
            ("cancel_ts", "old_submit_ts")
            if label == "anchors"
            else ("submit_ts", "terminal_ts")
        )
        for column in timestamp_columns:
            stable[column] = pd.to_datetime(stable[column], errors="coerce").astype(
                "int64"
            )
        encoded = pd.util.hash_pandas_object(stable, index=False).to_numpy(
            dtype="uint64"
        )
        payload.update(encoded.tobytes())
        payload.update("\x1f".join(columns).encode("utf-8"))
    return payload.hexdigest()


def write_placebo_sufficient(
    artifact: PlaceboSufficientArtifact,
    root: str | Path,
    *,
    telemetry: MutableMapping[str, float] | None = None,
    artifact_commit_telemetry: ArtifactCommitTelemetry | None = None,
) -> tuple[Path, Path, Path]:
    write_started = time_module.perf_counter()
    if not isinstance(artifact, PlaceboSufficientArtifact):
        raise TypeError("artifact must be PlaceboSufficientArtifact")
    target = Path(root)
    commit_telemetry = (
        artifact_commit_telemetry or ArtifactCommitTelemetry()
    )
    generation = begin_artifact_generation(
        target,
        telemetry=commit_telemetry,
    )
    anchors_path = generation.component_path("anchors.parquet")
    orders_path = generation.component_path("orders.parquet")
    _record_seconds(
        telemetry,
        "placebo_generation_prepare",
        sum(
            float(getattr(commit_telemetry, phase))
            for phase in ARTIFACT_COMMIT_PHASE_FIELDS
        ),
    )
    anchors_receipt, orders_receipt, identity = (
        write_placebo_sufficient_components(
            artifact,
            anchors_path=anchors_path,
            orders_path=orders_path,
            anchors_relative_path=anchors_path.name,
            orders_relative_path=orders_path.name,
            telemetry=telemetry,
            artifact_commit_telemetry=commit_telemetry,
        )
    )
    manifest_metadata = {
        "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
        "fingerprint": artifact.fingerprint,
        "date": identity[0],
        "code": identity[1],
        "channel_nos": list(identity[2]),
        "anchor_rows": int(len(artifact.anchors)),
        "order_rows": int(len(artifact.orders)),
        "contains_raw_l2_rows": False,
        "return_labels_read": False,
        "state_time_bucket_seconds": STATE_TIME_BUCKET_SECONDS,
        "state_intensity_bucket_seconds": STATE_INTENSITY_BUCKET_SECONDS,
    }
    commit_before_manifest = {
        phase: float(getattr(commit_telemetry, phase))
        for phase in ARTIFACT_COMMIT_PHASE_FIELDS
    }
    manifest_started = time_module.perf_counter()
    manifest_path = generation.commit(
        artifact_schema_version=PLACEBO_SUFFICIENT_SCHEMA_VERSION,
        components=[anchors_receipt, orders_receipt],
        metadata=manifest_metadata,
    )
    _record_seconds(
        telemetry,
        "placebo_manifest_write",
        time_module.perf_counter() - manifest_started,
    )
    for phase in ARTIFACT_COMMIT_PHASE_FIELDS:
        _record_seconds(
            telemetry,
            f"placebo_manifest_commit_{phase}",
            float(getattr(commit_telemetry, phase))
            - commit_before_manifest[phase],
        )
    for phase in ARTIFACT_COMMIT_PHASE_FIELDS:
        _record_seconds(
            telemetry,
            f"placebo_commit_{phase}",
            float(getattr(commit_telemetry, phase)),
        )
    exclusive = (
        "placebo_generation_prepare",
        "placebo_anchor_encode",
        "placebo_anchor_write",
        "placebo_order_encode",
        "placebo_order_write",
        "placebo_data_finalize",
        "placebo_component_close",
        "placebo_manifest_write",
        "placebo_post_write_cleanup",
        "placebo_control",
    )
    _record_seconds(
        telemetry,
        "placebo_control",
        max(
            0.0,
            time_module.perf_counter()
            - write_started
            - sum(float((telemetry or {}).get(name, 0.0)) for name in exclusive),
        ),
    )
    return anchors_path, orders_path, manifest_path


def write_placebo_sufficient_components(
    artifact: PlaceboSufficientArtifact,
    *,
    anchors_path: str | Path,
    orders_path: str | Path,
    anchors_relative_path: str,
    orders_relative_path: str,
    telemetry: MutableMapping[str, float] | None = None,
    artifact_commit_telemetry: ArtifactCommitTelemetry | None = None,
) -> tuple[
    ClosedArtifactComponent,
    ClosedArtifactComponent,
    tuple[str, str, tuple[int, ...]],
]:
    """Close worker-owned placebo components without publishing a manifest."""

    write_started = time_module.perf_counter()
    if not isinstance(artifact, PlaceboSufficientArtifact):
        raise TypeError("artifact must be PlaceboSufficientArtifact")
    anchors_path = Path(anchors_path)
    orders_path = Path(orders_path)
    commit_telemetry = artifact_commit_telemetry or ArtifactCommitTelemetry()
    anchor_encode_started = time_module.perf_counter()
    anchors_table = pa.Table.from_pandas(artifact.anchors, preserve_index=False)
    _record_seconds(
        telemetry,
        "placebo_anchor_encode",
        time_module.perf_counter() - anchor_encode_started,
    )
    anchor_write_seconds, anchor_finalize_seconds = _atomic_write_arrow_table(
        anchors_table,
        anchors_path,
    )
    del anchors_table
    _record_seconds(telemetry, "placebo_anchor_write", anchor_write_seconds)
    order_encode_started = time_module.perf_counter()
    orders_table = pa.Table.from_pandas(artifact.orders, preserve_index=False)
    _record_seconds(
        telemetry,
        "placebo_order_encode",
        time_module.perf_counter() - order_encode_started,
    )
    order_write_seconds, order_finalize_seconds = _atomic_write_arrow_table(
        orders_table,
        orders_path,
    )
    _record_seconds(telemetry, "placebo_order_write", order_write_seconds)
    _record_seconds(
        telemetry,
        "placebo_data_finalize",
        anchor_finalize_seconds + order_finalize_seconds,
    )
    def validate_rows(expected_rows: int):
        def validate(path: Path) -> None:
            if int(pq.ParquetFile(path).metadata.num_rows) != expected_rows:
                raise ValueError("placebo Parquet row count mismatch")

        return validate

    component_close_started = time_module.perf_counter()
    anchors_receipt = close_artifact_component(
        anchors_path,
        name="anchors",
        relative_path=anchors_relative_path,
        row_count=int(len(artifact.anchors)),
        logical_fingerprint=artifact.fingerprint,
        schema_version=PLACEBO_SUFFICIENT_SCHEMA_VERSION,
        footer_validator=validate_rows(len(artifact.anchors)),
        telemetry=commit_telemetry,
    )
    orders_receipt = close_artifact_component(
        orders_path,
        name="orders",
        relative_path=orders_relative_path,
        row_count=int(len(artifact.orders)),
        logical_fingerprint=artifact.fingerprint,
        schema_version=PLACEBO_SUFFICIENT_SCHEMA_VERSION,
        footer_validator=validate_rows(len(artifact.orders)),
        telemetry=commit_telemetry,
    )
    _record_seconds(
        telemetry,
        "placebo_component_close",
        time_module.perf_counter() - component_close_started,
    )
    cleanup_started = time_module.perf_counter()
    del orders_table
    _record_seconds(
        telemetry,
        "placebo_post_write_cleanup",
        time_module.perf_counter() - cleanup_started,
    )
    exclusive = (
        "placebo_anchor_encode",
        "placebo_anchor_write",
        "placebo_order_encode",
        "placebo_order_write",
        "placebo_data_finalize",
        "placebo_component_close",
        "placebo_post_write_cleanup",
        "placebo_control",
    )
    _record_seconds(
        telemetry,
        "placebo_control",
        max(
            0.0,
            time_module.perf_counter()
            - write_started
            - sum(float((telemetry or {}).get(name, 0.0)) for name in exclusive),
        ),
    )
    return (
        anchors_receipt,
        orders_receipt,
        (artifact.date, artifact.code, artifact.channel_nos),
    )


def read_placebo_sufficient(root: str | Path) -> PlaceboSufficientArtifact:
    source = Path(root)
    manifest_payload = json.loads(
        (source / "manifest.json").read_text(encoding="utf-8")
    )
    if (
        manifest_payload.get("commit_schema_version")
        in SUPPORTED_COMMIT_SCHEMA_VERSIONS
    ):
        components = resolve_artifact_components(
            source,
            expected_artifact_schema=PLACEBO_SUFFICIENT_SCHEMA_VERSION,
        )
        manifest = manifest_payload.get("metadata")
        if not isinstance(manifest, dict):
            raise ValueError("placebo commit metadata must be an object")
        anchors_path = components.get("anchors")
        orders_path = components.get("orders")
        if anchors_path is None or orders_path is None:
            raise ValueError("placebo commit is missing anchors/orders components")
    else:
        manifest = manifest_payload
        anchors_path = source / "anchors.parquet"
        orders_path = source / "orders.parquet"
    anchors = _normalise_sufficient_frame(
        pd.read_parquet(anchors_path), identity="anchors"
    )
    orders = _normalise_sufficient_frame(
        pd.read_parquet(orders_path), identity="orders"
    )
    fingerprint = sufficient_fingerprint(anchors, orders)
    if manifest.get("schema_version") != PLACEBO_SUFFICIENT_SCHEMA_VERSION:
        raise ValueError("unsupported placebo sufficient schema version")
    if manifest.get("fingerprint") != fingerprint:
        raise ValueError("placebo sufficient fingerprint mismatch")
    return PlaceboSufficientArtifact(
        anchors=anchors,
        orders=orders,
        fingerprint=fingerprint,
        date=str(manifest.get("date", "")),
        code=str(manifest.get("code", "")),
        channel_nos=tuple(int(value) for value in manifest.get("channel_nos", ())),
    )


def read_day_placebo_sufficient(
    artifact_root: str | Path,
    *,
    date: str,
    code: str,
) -> PlaceboSufficientArtifact:
    """Read one stock from compacted day-level placebo shards."""

    from .formal_artifact_compaction import read_daily_bucket_artifact

    canonical_code = str(code).zfill(6)
    anchors = _normalise_sufficient_frame(
        read_daily_bucket_artifact(
            artifact_root,
            artifact="placebo_anchors",
            code=canonical_code,
        ).to_pandas(),
        identity="anchors",
    )
    orders = _normalise_sufficient_frame(
        read_daily_bucket_artifact(
            artifact_root,
            artifact="placebo_orders",
            code=canonical_code,
        ).to_pandas(),
        identity="orders",
    )
    channels = {
        int(value)
        for frame in (anchors, orders)
        for value in frame.get("channel_no", pd.Series(dtype="int64"))
    }
    return PlaceboSufficientArtifact(
        anchors=anchors,
        orders=orders,
        fingerprint=sufficient_fingerprint(anchors, orders),
        date=str(date),
        code=canonical_code,
        channel_nos=tuple(sorted(channels)),
    )


def calibrate_nonrandom_repost(
    artifact: PlaceboSufficientArtifact,
    real_edges: pd.DataFrame,
    *,
    placebo: PlaceboConfig,
    link: LinkScoringConfig,
) -> PlaceboCalibration:
    """Return per-cancellation empirical conditional non-randomness scores."""

    if not isinstance(artifact, PlaceboSufficientArtifact):
        raise TypeError("artifact must be PlaceboSufficientArtifact")
    if not isinstance(placebo, PlaceboConfig) or not isinstance(link, LinkScoringConfig):
        raise TypeError("explicit placebo and link configs are required")
    _reject_forbidden_columns(real_edges, "real_edges")
    required_edges = {
        "channel_no", "cancel_order_id", "cancel_seq", "replacement_order_id",
        "side", "edge_score",
    }
    _require_columns(real_edges, required_edges, "real_edges")
    anchors = artifact.anchors.copy()
    orders = artifact.orders.copy()
    if anchors.empty:
        return _empty_calibration(artifact, placebo, link, "no_cancel_anchors")
    scores = pd.to_numeric(real_edges["edge_score"], errors="coerce")
    invalid = scores.notna() & ~scores.between(0.0, 1.0, inclusive="both")
    if invalid.any():
        raise ValueError("real edge scores must be inside [0, 1]")
    edges = real_edges.loc[scores.notna()].copy()
    edges["edge_score"] = scores.loc[scores.notna()].astype(float)
    edges = edges.sort_values(
        ["edge_score", "replacement_order_id"],
        ascending=[False, True],
        kind="mergesort",
    ).drop_duplicates(["channel_no", "cancel_order_id", "cancel_seq"], keep="first")
    edge_by_key = {
        (int(row.channel_no), int(row.cancel_order_id), int(row.cancel_seq)): row
        for row in edges.itertuples(index=False)
    }
    orders_by_id = orders.set_index(["channel_no", "order_id"], drop=False)
    rng = np.random.default_rng(placebo.seed)
    rows: list[dict[str, object]] = []

    for state_key, group in anchors.groupby("state_key", sort=True, dropna=False):
        group = group.sort_values(
            ["channel_no", "cancel_seq", "cancel_order_id"], kind="mergesort"
        ).reset_index(drop=True)
        observable = group["observable_state"].astype(bool)
        state_orders = orders.loc[
            orders["state_key"].astype(str).eq(str(state_key))
            & orders["observable_state"].astype(bool)
        ].sort_values(["channel_no", "submit_seq", "order_id"], kind="mergesort")
        base_candidates: list[pd.Series | None] = []
        real_values: list[float] = []
        replacement_ids: list[int] = []
        for anchor in group.itertuples(index=False):
            edge = edge_by_key.get(
                (int(anchor.channel_no), int(anchor.cancel_order_id), int(anchor.cancel_seq))
            )
            real_values.append(float(edge.edge_score) if edge is not None else 0.0)
            replacement_id = int(edge.replacement_order_id) if edge is not None else -1
            replacement_ids.append(replacement_id)
            key = (int(anchor.channel_no), replacement_id)
            base_candidates.append(
                orders_by_id.loc[key] if replacement_id >= 0 and key in orders_by_id.index else None
            )

        real_mask = np.asarray([value > 0.0 for value in real_values], dtype=bool)
        valid_base = np.asarray([value is not None for value in base_candidates], dtype=bool)
        if len(state_orders):
            fallback = state_orders.iloc[0]
            base_frame = pd.DataFrame(
                [value if value is not None else fallback for value in base_candidates]
            ).reset_index(drop=True)
            base_legal = np.isfinite(
                _score_matrix(group, base_frame, link)[:, 0]
            )
            valid_base &= base_legal
        group_sufficient = (
            len(group) >= placebo.min_stratum_size
            and len(state_orders) >= placebo.min_stratum_size
            and int((real_mask & valid_base & observable.to_numpy()).sum())
            >= placebo.min_stratum_size
        )
        noncancel = state_orders.loc[~state_orders["is_observed_replacement"].astype(bool)]
        if len(noncancel) < placebo.min_stratum_size:
            group_sufficient = False

        exceed = np.zeros(len(group), dtype="int64")
        valid = np.zeros(len(group), dtype="int64")
        mechanism_counts = {
            mechanism: np.zeros(len(group), dtype="int64")
            for mechanism in PLACEBO_MECHANISMS
        }
        if group_sufficient:
            selected_positions = np.flatnonzero(real_mask & valid_base & observable.to_numpy())
            working_anchors = group.iloc[selected_positions].reset_index(drop=True)
            working_candidates = pd.DataFrame(
                [base_candidates[position] for position in selected_positions]
            ).reset_index(drop=True)
            matching_orders = state_orders.loc[
                state_orders["channel_no"].isin(working_anchors["channel_no"])
                & state_orders["side"].isin(working_anchors["side"])
            ].reset_index(drop=True)
            noncancel_orders = noncancel.loc[
                noncancel["channel_no"].isin(working_anchors["channel_no"])
                & noncancel["side"].isin(working_anchors["side"])
            ].reset_index(drop=True)
            if len(matching_orders) < placebo.min_stratum_size or len(noncancel_orders) < placebo.min_stratum_size:
                group_sufficient = False
            else:
                local_exceed = np.zeros(len(working_anchors), dtype="int64")
                local_valid = np.zeros(len(working_anchors), dtype="int64")
                local_mechanisms = {
                    mechanism: np.zeros(len(working_anchors), dtype="int64")
                    for mechanism in PLACEBO_MECHANISMS
                }
                real_array = np.asarray(
                    [real_values[position] for position in selected_positions], dtype=float
                )
                completed = 0
                while completed < placebo.permutations:
                    width = min(
                        placebo.permutation_batch_size,
                        placebo.permutations - completed,
                    )
                    n = len(working_anchors)
                    indices = draw_placebo_index_batch(
                        rng,
                        stratum_size=n,
                        width=width,
                        noncancel_size=len(noncancel_orders),
                    )
                    mechanisms = {
                        "shift_cancel_time": _score_matrix(
                            working_anchors,
                            working_candidates,
                            link,
                            cancel_index=indices["shift_cancel_time"],
                        ),
                        "shuffle_replacement_quantity": _score_matrix(
                            working_anchors,
                            working_candidates,
                            link,
                            quantity_index=indices["shuffle_replacement_quantity"],
                        ),
                        "sample_non_cancel_order": _score_matrix(
                            working_anchors,
                            noncancel_orders,
                            link,
                            candidate_index=indices["sample_non_cancel_order"],
                        ),
                        "randomize_cancel_replacement_relation": _score_matrix(
                            working_anchors,
                            working_candidates,
                            link,
                            candidate_index=indices[
                                "randomize_cancel_replacement_relation"
                            ],
                        ),
                    }
                    for mechanism, null in mechanisms.items():
                        finite = np.isfinite(null)
                        local_mechanisms[mechanism] += finite.sum(axis=1)
                        local_valid += finite.sum(axis=1)
                        local_exceed += (
                            finite & (null >= real_array[:, None])
                        ).sum(axis=1)
                    completed += width
                exceed[selected_positions] = local_exceed
                valid[selected_positions] = local_valid
                for mechanism in PLACEBO_MECHANISMS:
                    mechanism_counts[mechanism][selected_positions] = local_mechanisms[
                        mechanism
                    ]

        for position, anchor in enumerate(group.itertuples(index=False)):
            real_score = real_values[position]
            effective_permutations = min(
                int(mechanism_counts[mechanism][position])
                for mechanism in PLACEBO_MECHANISMS
            )
            if not bool(observable.iloc[position]):
                score = math.nan
                reason = "unobservable_state"
            elif real_score == 0.0:
                score = 0.0
                reason = "observed_no_real_link"
            elif not group_sufficient:
                score = math.nan
                reason = "insufficient_conditional_stratum"
            elif effective_permutations < placebo.min_effective_permutations:
                score = math.nan
                reason = "insufficient_effective_permutations"
            else:
                score = (float(valid[position]) - float(exceed[position])) / (
                    float(valid[position]) + 1.0
                )
                reason = ""
            rows.append(
                {
                    "schema_version": PLACEBO_RESULT_SCHEMA_VERSION,
                    "input_fingerprint": artifact.fingerprint,
                    "config_hash": _combined_config_hash(placebo, link),
                    "date": str(anchor.date),
                    "code": str(anchor.code).zfill(6),
                    "channel_no": int(anchor.channel_no),
                    "cancel_order_id": int(anchor.cancel_order_id),
                    "cancel_seq": int(anchor.cancel_seq),
                    "replacement_order_id": replacement_ids[position],
                    "side": str(anchor.side),
                    "real_score": real_score,
                    "nonrandom_score": score,
                    "null_sample_count": int(valid[position]),
                    "effective_permutations": effective_permutations,
                    "mechanism_valid_counts_json": json.dumps(
                        {
                            mechanism: int(mechanism_counts[mechanism][position])
                            for mechanism in PLACEBO_MECHANISMS
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    "failure_reason": reason,
                }
            )

    results = pd.DataFrame(rows, columns=RESULT_COLUMNS).sort_values(
        ["channel_no", "cancel_seq", "cancel_order_id"], kind="mergesort"
    ).reset_index(drop=True)
    invalid_scores = results["nonrandom_score"].notna() & ~results[
        "nonrandom_score"
    ].between(0.0, 1.0, inclusive="both")
    if invalid_scores.any():
        raise ValueError("placebo nonrandom scores must be inside [0, 1]")
    failures = results["failure_reason"].value_counts(dropna=False).to_dict()
    manifest = {
        "schema_version": PLACEBO_RESULT_SCHEMA_VERSION,
        "input_fingerprint": artifact.fingerprint,
        "config_hash": _combined_config_hash(placebo, link),
        "seed": placebo.seed,
        "requested_permutations": placebo.permutations,
        "mechanisms": list(PLACEBO_MECHANISMS),
        "anchor_rows": int(len(results)),
        "valid_score_rows": int(results["nonrandom_score"].notna().sum()),
        "failure_reasons": {str(key): int(value) for key, value in failures.items()},
        "return_labels_read": False,
    }
    return PlaceboCalibration(results=results, manifest=manifest)


def draw_placebo_index_batch(
    rng: np.random.Generator,
    *,
    stratum_size: int,
    width: int,
    noncancel_size: int,
) -> dict[str, np.ndarray]:
    """Draw one local, marginal-preserving batch for the four null mechanisms."""

    if not isinstance(rng, np.random.Generator):
        raise TypeError("rng must be an explicit numpy Generator")
    if stratum_size <= 0 or width <= 0 or noncancel_size <= 0:
        raise ValueError("placebo batch dimensions must be positive")

    def permutations() -> np.ndarray:
        return np.argsort(rng.random((stratum_size, width)), axis=0)

    return {
        "shift_cancel_time": permutations(),
        "shuffle_replacement_quantity": permutations(),
        "sample_non_cancel_order": rng.integers(
            0,
            noncancel_size,
            size=(stratum_size, width),
            endpoint=False,
        ),
        "randomize_cancel_replacement_relation": permutations(),
    }


def _score_matrix(
    anchors: pd.DataFrame,
    candidate_pool: pd.DataFrame,
    config: LinkScoringConfig,
    *,
    cancel_index: np.ndarray | None = None,
    candidate_index: np.ndarray | None = None,
    quantity_index: np.ndarray | None = None,
) -> np.ndarray:
    n = len(anchors)
    matrices = [value for value in (cancel_index, candidate_index, quantity_index) if value is not None]
    width = matrices[0].shape[1] if matrices else 1
    if any(value.shape != (n, width) for value in matrices):
        raise ValueError("placebo permutation index matrices must have identical shape")
    row_index = np.arange(n)[:, None]
    cancel_pos = cancel_index if cancel_index is not None else np.broadcast_to(row_index, (n, width))
    candidate_pos = candidate_index if candidate_index is not None else np.broadcast_to(row_index, (n, width))
    quantity_pos = quantity_index if quantity_index is not None else candidate_pos

    old_submit_seq = anchors["old_submit_seq"].to_numpy(dtype="int64")[:, None]
    old_submit_ns = _timestamp_ns(anchors["old_submit_ts"])[:, None]
    cancel_seq = anchors["cancel_seq"].to_numpy(dtype="int64")[cancel_pos]
    cancel_ns = _timestamp_ns(anchors["cancel_ts"])[cancel_pos]
    spread = anchors["spread_ticks_pre"].to_numpy(dtype=float)[cancel_pos]
    cancelled_qty = anchors["cancel_event_qty"].to_numpy(dtype=float)[:, None]
    old_price = anchors["old_price_tick"].to_numpy(dtype=float)[:, None]

    candidate_seq_values = candidate_pool["submit_seq"].to_numpy(dtype="int64")
    candidate_ns_values = _timestamp_ns(candidate_pool["submit_ts"])
    candidate_terminal_values = candidate_pool["terminal_seq"].to_numpy(dtype="int64")
    candidate_trade_values = candidate_pool["first_trade_seq"].to_numpy(dtype="int64")
    candidate_price_values = candidate_pool["submit_price_tick"].to_numpy(dtype=float)
    candidate_qty_values = candidate_pool["submit_qty"].to_numpy(dtype=float)
    candidate_seq = candidate_seq_values[candidate_pos]
    candidate_ns = candidate_ns_values[candidate_pos]
    terminal_seq = candidate_terminal_values[candidate_pos]
    first_trade_seq = candidate_trade_values[candidate_pos]
    candidate_price = candidate_price_values[candidate_pos]
    candidate_qty = candidate_qty_values[quantity_pos]

    cancel_first = (candidate_seq > cancel_seq) & (candidate_ns >= cancel_ns)
    replace_first = (
        (candidate_seq > old_submit_seq)
        & (candidate_seq < cancel_seq)
        & (candidate_ns >= old_submit_ns)
        & (candidate_ns <= cancel_ns)
        & ((terminal_seq < 0) | (terminal_seq >= cancel_seq) | ((first_trade_seq >= 0) & (first_trade_seq <= cancel_seq)))
    )
    if config.sequence == "cancel_first":
        legal = cancel_first
    elif config.sequence == "replace_first":
        legal = replace_first
    else:
        legal = cancel_first | replace_first
    day_ns = np.int64(86_400_000_000_000)
    cancel_clock = cancel_ns % day_ns
    candidate_clock = candidate_ns % day_ns
    start_ns = np.int64((9 * 3600 + 30 * 60) * 1_000_000_000)
    end_ns = np.int64((10 * 3600 + 30 * 60) * 1_000_000_000)
    legal &= (
        (cancel_clock >= start_ns)
        & (cancel_clock < end_ns)
        & (candidate_clock >= start_ns)
        & (candidate_clock < end_ns)
        & ((cancel_ns // day_ns) == (candidate_ns // day_ns))
    )
    finite_inputs = (
        np.isfinite(spread)
        & (spread >= 0.0)
        & np.isfinite(cancelled_qty)
        & (cancelled_qty > 0.0)
        & np.isfinite(candidate_qty)
        & (candidate_qty > 0.0)
        & np.isfinite(old_price)
        & (old_price > 0.0)
        & np.isfinite(candidate_price)
        & (candidate_price > 0.0)
    )
    legal &= finite_inputs
    wall = np.abs(candidate_ns - cancel_ns).astype("float64") / 1_000_000_000.0
    events = np.maximum(np.abs(candidate_seq - cancel_seq) - 1, 0).astype(float)
    time_similarity = np.sqrt(
        np.exp(-((wall / config.theta_wall_seconds) ** config.p))
        * np.exp(-((events / config.theta_events) ** config.p))
    )
    quantity_similarity = np.exp(
        -np.abs(np.log(candidate_qty / cancelled_qty)) / config.theta_qty
    )
    price_distance = np.abs(candidate_price - old_price) / np.maximum(spread, 1.0)
    price_similarity = np.exp(-price_distance / config.theta_price)
    score = (time_similarity**config.w_t) * (quantity_similarity**config.w_q)
    if config.include_price:
        score *= price_similarity**config.w_p
    score = np.where(legal, score, np.nan)
    return score


def _state_frame(event_prestate: pd.DataFrame) -> pd.DataFrame:
    frame = event_prestate.copy()
    frame["ts"] = pd.to_datetime(frame["ts"], errors="coerce")
    if frame["ts"].isna().any():
        raise ValueError("event_prestate contains invalid timestamps")
    wall_seconds = (
        frame["ts"].dt.hour * 3600
        + frame["ts"].dt.minute * 60
        + frame["ts"].dt.second
        + frame["ts"].dt.microsecond / 1_000_000.0
    )
    since_open = wall_seconds - (9 * 3600 + 30 * 60)
    frame["time_bucket"] = np.floor(since_open / STATE_TIME_BUCKET_SECONDS).astype("int64")
    intensity_bucket = np.floor(since_open / STATE_INTENSITY_BUCKET_SECONDS).astype("int64")
    unique = frame.drop_duplicates(["channel_no", "seq"])
    intensity = unique.assign(_bucket=intensity_bucket.loc[unique.index]).groupby(
        ["channel_no", "_bucket"], sort=False
    )["seq"].size()
    intensity_key = pd.MultiIndex.from_arrays(
        [frame["channel_no"].astype(int), intensity_bucket],
        names=["channel_no", "_bucket"],
    )
    counts = intensity.reindex(intensity_key).to_numpy(dtype=float)
    frame["intensity_bucket"] = np.floor(np.log2(1.0 + counts)).astype("int64")
    spread = pd.to_numeric(frame["spread_ticks_pre"], errors="coerce")
    frame["spread_bucket"] = pd.Series(-1, index=frame.index, dtype="int64")
    valid_spread = spread.notna() & spread.ge(0)
    frame.loc[valid_spread, "spread_bucket"] = np.floor(
        np.log2(1.0 + spread.loc[valid_spread])
    ).astype("int64")
    imbalance = pd.to_numeric(frame["book_imbalance_pre"], errors="coerce")
    frame["imbalance_bucket"] = np.select(
        [imbalance.lt(-0.25), imbalance.le(0.25), imbalance.gt(0.25)],
        [0, 1, 2],
        default=-1,
    ).astype("int64")
    price = pd.to_numeric(frame["price_tick"], errors="coerce")
    side = frame["action_side"].astype(str)
    same_bbo = pd.Series(
        np.where(
            side.eq("B"),
            pd.to_numeric(frame["best_bid_tick_pre"], errors="coerce"),
            pd.to_numeric(frame["best_ask_tick_pre"], errors="coerce"),
        ),
        index=frame.index,
        dtype="float64",
    )
    directed_distance = np.where(side.eq("B"), price - same_bbo, same_bbo - price)
    normalized = pd.to_numeric(
        directed_distance / spread.where(spread.gt(0), 1.0), errors="coerce"
    ).to_numpy(dtype="float64", na_value=np.nan)
    frame["price_bucket"] = np.where(
        np.isfinite(normalized), np.rint(normalized), -999
    ).astype("int64")
    complete = frame["pre_state_complete_pre"].astype("boolean").fillna(False)
    within = since_open.ge(0.0) & since_open.lt(3600.0)
    frame["observable_state"] = (
        complete
        & within
        & side.isin(["B", "S"])
        & price.gt(0)
        & spread.ge(0)
        & imbalance.between(-1.0, 1.0, inclusive="both")
    ).astype(bool)
    frame["state_key"] = _state_key(frame)
    return frame


def _state_values(row: pd.Series | None) -> dict[str, object]:
    if row is None:
        values = {column: -1 for column in STATE_COLUMNS}
        return {**values, "state_key": "unobservable", "observable_state": False}
    values = {column: _integer_or(row.get(column), -1) for column in STATE_COLUMNS}
    return {
        **values,
        "state_key": str(row.get("state_key", "unobservable")),
        "observable_state": _bool_or_false(row.get("observable_state")),
    }


def _state_key(frame: pd.DataFrame) -> pd.Series:
    parts = [frame["channel_no"].astype(str), frame["action_side"].astype(str)]
    parts.extend(frame[column].astype(str) for column in STATE_COLUMNS)
    result = parts[0]
    for part in parts[1:]:
        result = result.str.cat(part, sep="|")
    return result.where(frame["observable_state"].astype(bool), "unobservable")


def _normalise_sufficient_frame(frame: pd.DataFrame, *, identity: str) -> pd.DataFrame:
    columns = ANCHOR_COLUMNS if identity == "anchors" else ORDER_COLUMNS
    _validate_columns(frame, columns, f"placebo {identity}")
    result = frame.loc[:, columns].copy()
    if not result.empty:
        for column in ("date", "code", "side", "state_key", "schema_version"):
            result[column] = result[column].astype(str)
        for column in (
            ("cancel_ts", "old_submit_ts")
            if identity == "anchors"
            else ("submit_ts", "terminal_ts")
        ):
            result[column] = pd.to_datetime(result[column], errors="raise")
        expected = {PLACEBO_SUFFICIENT_SCHEMA_VERSION}
        if set(result["schema_version"]) != expected:
            raise ValueError(f"placebo {identity} has unsupported schema version")
    sort = (
        ["channel_no", "cancel_seq", "cancel_order_id"]
        if identity == "anchors"
        else ["channel_no", "submit_seq", "order_id"]
    )
    return result.sort_values(sort, kind="mergesort").reset_index(drop=True)


def _empty_calibration(
    artifact: PlaceboSufficientArtifact,
    placebo: PlaceboConfig,
    link: LinkScoringConfig,
    reason: str,
) -> PlaceboCalibration:
    return PlaceboCalibration(
        results=pd.DataFrame(columns=RESULT_COLUMNS),
        manifest={
            "schema_version": PLACEBO_RESULT_SCHEMA_VERSION,
            "input_fingerprint": artifact.fingerprint,
            "config_hash": _combined_config_hash(placebo, link),
            "seed": placebo.seed,
            "requested_permutations": placebo.permutations,
            "mechanisms": list(PLACEBO_MECHANISMS),
            "anchor_rows": 0,
            "valid_score_rows": 0,
            "failure_reasons": {reason: 1},
            "return_labels_read": False,
        },
    )


def _identity_from_sufficient_frames(
    anchors: pd.DataFrame,
    orders: pd.DataFrame,
) -> tuple[str, str, tuple[int, ...]]:
    frames = [frame for frame in (anchors, orders) if not frame.empty]
    if not frames:
        return "", "", ()
    stock_days = {
        (str(date), str(code).zfill(6))
        for frame in frames
        for date, code in zip(frame["date"], frame["code"])
    }
    if len(stock_days) != 1:
        raise ValueError("placebo sufficient artifact must contain one stock-date")
    date, code = next(iter(stock_days))
    channels = tuple(
        sorted(
            {
                int(value)
                for frame in frames
                for value in frame["channel_no"].to_numpy(copy=False)
            }
        )
    )
    return date, code, channels


def _combined_config_hash(placebo: PlaceboConfig, link: LinkScoringConfig) -> str:
    return _mapping_hash(
        {
            "placebo": asdict(placebo),
            "link": asdict(link),
            "mechanisms": PLACEBO_MECHANISMS,
            "schema_version": PLACEBO_RESULT_SCHEMA_VERSION,
        }
    )


def _mapping_hash(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _timestamp_ns(values: pd.Series) -> np.ndarray:
    parsed = pd.to_datetime(values, errors="coerce")
    if parsed.isna().any():
        raise ValueError("placebo timestamps must be valid")
    return parsed.astype("int64").to_numpy(dtype="int64")


def _reject_forbidden_columns(frame: pd.DataFrame, label: str) -> None:
    forbidden = sorted(column for column in frame.columns if _FORBIDDEN_COLUMN.search(str(column)))
    if forbidden:
        raise ValueError(f"{label} contains forbidden outcome/future columns: {forbidden}")


def _validate_columns(frame: pd.DataFrame, expected: tuple[str, ...], label: str) -> None:
    if not isinstance(frame, pd.DataFrame):
        raise TypeError(f"{label} must be a pandas DataFrame")
    missing = sorted(set(expected) - set(frame.columns))
    extra = sorted(set(frame.columns) - set(expected))
    if missing or extra:
        raise ValueError(f"{label} columns mismatch; missing={missing} extra={extra}")


def _require_columns(frame: pd.DataFrame, required: set[str], label: str) -> None:
    missing = sorted(required - set(frame.columns))
    if missing:
        raise KeyError(f"{label} missing columns: {missing}")


def _integer_array(values: pd.Series, *, default: int) -> np.ndarray:
    numeric = pd.to_numeric(values, errors="coerce").to_numpy(
        dtype="float64", na_value=np.nan
    )
    valid = np.isfinite(numeric) & (numeric == np.floor(numeric))
    return np.where(valid, numeric, int(default)).astype("int64")


def _number_array(values: pd.Series) -> np.ndarray:
    numeric = pd.to_numeric(values, errors="coerce").to_numpy(
        dtype="float64", na_value=np.nan
    )
    return np.where(np.isfinite(numeric), numeric, np.nan)


def _boolean_array(values: pd.Series) -> np.ndarray:
    return values.astype("object").where(values.notna(), False).astype(bool).to_numpy()


def _flatten_cancel_events(lifecycle: pd.DataFrame) -> pd.DataFrame:
    expanded = lifecycle.loc[:, ["order_id", "cancel_events"]].explode(
        "cancel_events", ignore_index=True
    )
    is_mapping = expanded["cancel_events"].map(lambda value: isinstance(value, dict))
    expanded = expanded.loc[is_mapping].reset_index(drop=True)
    if expanded.empty:
        return pd.DataFrame(
            {
                "order_id": pd.Series(dtype="int64"),
                "cancel_seq": pd.Series(dtype="int64"),
                "cancel_event_qty": pd.Series(dtype="float64"),
                "cancel_remaining_before": pd.Series(dtype="float64"),
            }
        )
    fields = pd.json_normalize(expanded["cancel_events"])
    seq = (
        pd.to_numeric(fields.get("seq"), errors="coerce")
        if "seq" in fields
        else pd.Series(np.nan, index=fields.index)
    )
    before = (
        pd.to_numeric(fields.get("remaining_before"), errors="coerce")
        if "remaining_before" in fields
        else pd.Series(np.nan, index=fields.index)
    )
    after = (
        pd.to_numeric(fields.get("remaining_after"), errors="coerce")
        if "remaining_after" in fields
        else pd.Series(np.nan, index=fields.index)
    )
    valid = (
        seq.notna()
        & np.isfinite(seq)
        & seq.ge(0)
        & seq.eq(np.floor(seq))
        & before.notna()
        & np.isfinite(before)
        & after.notna()
        & np.isfinite(after)
        & after.le(before)
        & before.sub(after).gt(0.0)
    )
    result = pd.DataFrame(
        {
            "order_id": pd.to_numeric(
                expanded.loc[valid, "order_id"], errors="raise"
            ).astype("int64"),
            "cancel_seq": seq.loc[valid].astype("int64"),
            "cancel_event_qty": before.loc[valid].sub(after.loc[valid]).astype(
                "float64"
            ),
            "cancel_remaining_before": before.loc[valid].astype("float64"),
        }
    )
    return result.drop_duplicates(
        ["order_id", "cancel_seq"], keep="last"
    ).reset_index(drop=True)


def _event_dicts(value: object) -> list[dict[str, object]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _optional_number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _number_or_nan(value: object) -> float:
    number = _optional_number(value)
    return number if number is not None else math.nan


def _integer_or(value: object, default: int) -> int:
    number = _optional_number(value)
    return int(number) if number is not None and number.is_integer() else int(default)


def _bool_or_false(value: object) -> bool:
    return False if value is None or pd.isna(value) else bool(value)


def _positive(value: object, name: str) -> float:
    number = _non_negative(value, name)
    if number <= 0.0:
        raise ValueError(f"{name} must be positive")
    return number


def _non_negative(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be finite and non-negative") from exc
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(f"{name} must be finite and non-negative")
    return number


def _record_seconds(
    telemetry: MutableMapping[str, float] | None,
    phase: str,
    seconds: float,
) -> None:
    if telemetry is not None:
        telemetry[phase] = float(telemetry.get(phase, 0.0)) + max(
            0.0,
            float(seconds),
        )


def _atomic_write_arrow_table(
    table: pa.Table,
    path: Path,
) -> tuple[float, float]:
    if not path.parent.is_dir():
        raise FileNotFoundError(f"placebo component parent is not prepared: {path.parent}")
    finalize_seconds = 0.0
    write_started = time_module.perf_counter()
    pq.write_table(table, path, compression="snappy")
    write_seconds = time_module.perf_counter() - write_started
    return write_seconds, finalize_seconds
