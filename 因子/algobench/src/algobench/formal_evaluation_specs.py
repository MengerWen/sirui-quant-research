"""Immutable factor-window, label-family, and evaluation-binding contracts."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from datetime import time
import hashlib
import json
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping, Sequence

import yaml

from .formal_labels import FORMAL_PRICE_COLUMNS, FORMAL_RETURN_COLUMNS
from .paths import DEFAULT_FORMAL_EVALUATION_CONFIG


_ID_RE = re.compile(r"^[a-z0-9_]+$")
_COLUMN_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_FROZEN_INTRADAY_SCHEMA_TIMES = MappingProxyType(
    {
        "intraday-vwap-d1-0933-0944-0945-v1": (
            time(9, 33),
            time(9, 33),
            time(9, 44),
            time(9, 45),
        ),
        "intraday-vwap-d1-0935-0944-0945-v1": (
            time(9, 35),
            time(9, 35),
            time(9, 44),
            time(9, 45),
        ),
    }
)


@dataclass(frozen=True)
class FactorWindowSpec:
    window_id: str
    market: str
    output_token: str
    evidence_start: time
    evidence_end_exclusive: time
    preopen_context: str
    spec_hash: str


@dataclass(frozen=True)
class FormalLabelSpec:
    family_id: str
    schema_version: str
    factor_window_id: str
    builder: str
    config: str
    price_columns: tuple[str, ...]
    return_columns: tuple[str, ...]
    nw_lags: Mapping[str, int]
    default_nw_lags_by_horizon: tuple[int, ...]
    spec_hash: str


@dataclass(frozen=True)
class IntradayLabelSpec:
    family_id: str
    schema_version: str
    factor_window_id: str
    builder: str
    anchor_time: time
    target_start_inclusive: time
    target_end_exclusive: time
    price_columns: tuple[str, ...]
    return_columns: tuple[str, ...]
    nw_lags: Mapping[str, int]
    spec_hash: str


LabelFamilySpec = FormalLabelSpec | IntradayLabelSpec


@dataclass(frozen=True)
class EvaluationBinding:
    evaluation_id: str
    factor_window_id: str
    label_family_id: str


@dataclass(frozen=True)
class FormalEvaluationSpecs:
    schema_version: str
    factor_windows: Mapping[str, FactorWindowSpec]
    label_families: Mapping[str, LabelFamilySpec]
    evaluations: tuple[EvaluationBinding, ...]
    config_hash: str
    source_path: Path

    def evaluation(self, evaluation_id: str) -> EvaluationBinding:
        for binding in self.evaluations:
            if binding.evaluation_id == evaluation_id:
                return binding
        raise KeyError(f"unknown evaluation_id: {evaluation_id!r}")

    def selected_evaluations(
        self, evaluation_ids: Sequence[str] | None = None
    ) -> tuple[EvaluationBinding, ...]:
        if evaluation_ids is None:
            return self.evaluations
        selected = tuple(self.evaluation(value) for value in evaluation_ids)
        if len({item.evaluation_id for item in selected}) != len(selected):
            raise ValueError("evaluation_ids must be unique")
        return selected

    def query_data_time_upper_bound(
        self, evaluation_ids: Sequence[str] | None = None
    ) -> time:
        """Derive the inclusive query plan's exclusive upper time bound."""

        bindings = self.selected_evaluations(evaluation_ids)
        if not bindings:
            raise ValueError("at least one evaluation must be active")
        candidates: list[time] = []
        for binding in bindings:
            window = self.factor_windows[binding.factor_window_id]
            candidates.append(window.evidence_end_exclusive)
            label = self.label_families[binding.label_family_id]
            if isinstance(label, IntradayLabelSpec):
                candidates.extend(
                    (
                        label.anchor_time,
                        label.target_end_exclusive,
                    )
                )
        return max(candidates)

    def consumer_required_time_intervals(
        self,
        evaluation_ids: Sequence[str] | None = None,
        *,
        build_labels: bool,
    ) -> Mapping[str, tuple[tuple[str | None, str], ...]]:
        """Return minimal per-table wall-time intervals for active consumers."""

        bindings = self.selected_evaluations(evaluation_ids)
        if not bindings:
            raise ValueError("at least one evaluation must be active")
        factor_end = max(
            self.factor_windows[binding.factor_window_id].evidence_end_exclusive
            for binding in bindings
        ).isoformat()
        label_intervals: list[tuple[str, str]] = []
        if build_labels:
            for family_id in dict.fromkeys(
                binding.label_family_id for binding in bindings
            ):
                label = self.label_families[family_id]
                if isinstance(label, IntradayLabelSpec):
                    label_intervals.append(
                        (
                            label.target_start_inclusive.isoformat(),
                            label.target_end_exclusive.isoformat(),
                        )
                    )
        trade_intervals: list[tuple[str | None, str]] = [(None, factor_end)]
        for start, end in sorted(label_intervals):
            if start is not None and start >= end:
                raise ValueError("consumer-required interval is empty")
            previous_start, previous_end = trade_intervals[-1]
            if start <= previous_end:
                trade_intervals[-1] = (
                    previous_start,
                    max(previous_end, end),
                )
            else:
                trade_intervals.append((start, end))
        factor_interval = ((None, factor_end),)
        return MappingProxyType(
            {
                "order": factor_interval,
                "trade": tuple(trade_intervals),
                "cancel": factor_interval,
            }
        )

    def query_bound_components(
        self, evaluation_ids: Sequence[str] | None = None
    ) -> Mapping[str, object]:
        bindings = self.selected_evaluations(evaluation_ids)
        return MappingProxyType(
            {
                "evaluation_ids": tuple(item.evaluation_id for item in bindings),
                "factor_window_ids": tuple(
                    dict.fromkeys(item.factor_window_id for item in bindings)
                ),
                "label_family_ids": tuple(
                    dict.fromkeys(item.label_family_id for item in bindings)
                ),
                "query_data_time_upper_bound": self.query_data_time_upper_bound(
                    [item.evaluation_id for item in bindings]
                ).isoformat(),
            }
        )


def load_formal_evaluation_specs(
    path: str | Path = DEFAULT_FORMAL_EVALUATION_CONFIG,
) -> FormalEvaluationSpecs:
    source_path = Path(path).resolve()
    return _parse_formal_evaluation_specs(source_path, source_path.read_text(encoding="utf-8"))


@lru_cache(maxsize=8)
def _parse_formal_evaluation_specs(source_path: Path, content: str) -> FormalEvaluationSpecs:
    # The complete content is the cache key; edits are visible even when file
    # size and timestamp stay unchanged. The returned contract is immutable.
    raw = yaml.safe_load(content)
    document = _mapping(raw, "formal evaluation config")
    schema_version = _required_text(document, "schema_version")
    if schema_version != "formal-evaluation-windows-v1":
        raise ValueError(f"unsupported formal evaluation schema_version: {schema_version!r}")

    window_documents = _mapping(document.get("factor_windows"), "factor_windows")
    windows: dict[str, FactorWindowSpec] = {}
    tokens: set[str] = set()
    for window_id, value in window_documents.items():
        _validate_id(window_id, "factor window id")
        payload = _mapping(value, f"factor_windows.{window_id}")
        token = _required_text(payload, "output_token")
        _validate_id(token, f"factor_windows.{window_id}.output_token")
        if not token.startswith("win_"):
            raise ValueError(f"output_token must start with 'win_': {token!r}")
        if token in tokens:
            raise ValueError(f"output_token must be unique: {token!r}")
        tokens.add(token)
        start = _parse_time(payload.get("evidence_start"), f"{window_id}.evidence_start")
        end = _parse_time(
            payload.get("evidence_end_exclusive"),
            f"{window_id}.evidence_end_exclusive",
        )
        if not start < end:
            raise ValueError(
                f"factor window evidence_start must precede evidence_end_exclusive: {window_id}"
            )
        normalized = {
            "window_id": window_id,
            "market": _required_text(payload, "market"),
            "output_token": token,
            "evidence_start": start.isoformat(),
            "evidence_end_exclusive": end.isoformat(),
            "preopen_context": _required_text(payload, "preopen_context"),
        }
        windows[window_id] = FactorWindowSpec(
            window_id=window_id,
            market=normalized["market"],
            output_token=token,
            evidence_start=start,
            evidence_end_exclusive=end,
            preopen_context=normalized["preopen_context"],
            spec_hash=_stable_hash(normalized),
        )
    if not windows:
        raise ValueError("factor_windows must not be empty")

    label_documents = _mapping(document.get("label_families"), "label_families")
    labels: dict[str, LabelFamilySpec] = {}
    normalized_labels: dict[str, object] = {}
    for family_id, value in label_documents.items():
        _validate_id(family_id, "label family id")
        payload = _mapping(value, f"label_families.{family_id}")
        factor_window_id = _required_text(payload, "factor_window_id")
        if factor_window_id not in windows:
            raise ValueError(
                f"label family {family_id!r} references unknown factor_window_id {factor_window_id!r}"
            )
        builder = _required_text(payload, "builder")
        if builder == "intraday_trade_vwap":
            label, normalized = _load_intraday_label(
                family_id, payload, windows[factor_window_id]
            )
        elif builder == "formal9":
            label, normalized = _load_formal_label(family_id, payload)
        else:
            raise ValueError(f"unsupported label builder for {family_id!r}: {builder!r}")
        labels[family_id] = label
        normalized_labels[family_id] = normalized
    if not labels:
        raise ValueError("label_families must not be empty")

    evaluation_documents = document.get("evaluations")
    if not isinstance(evaluation_documents, list) or not evaluation_documents:
        raise ValueError("evaluations must be a non-empty list")
    evaluations: list[EvaluationBinding] = []
    evaluation_ids: set[str] = set()
    for index, value in enumerate(evaluation_documents):
        payload = _mapping(value, f"evaluations[{index}]")
        evaluation_id = _required_text(payload, "id")
        _validate_id(evaluation_id, "evaluation id")
        if evaluation_id in evaluation_ids:
            raise ValueError(f"evaluation id must be unique: {evaluation_id!r}")
        evaluation_ids.add(evaluation_id)
        factor_window_id = _required_text(payload, "factor_window_id")
        label_family_id = _required_text(payload, "label_family_id")
        if factor_window_id not in windows:
            raise ValueError(
                f"evaluation {evaluation_id!r} references unknown factor_window_id {factor_window_id!r}"
            )
        if label_family_id not in labels:
            raise ValueError(
                f"evaluation {evaluation_id!r} references unknown label_family_id {label_family_id!r}"
            )
        label = labels[label_family_id]
        if label.factor_window_id != factor_window_id:
            raise ValueError(
                f"evaluation {evaluation_id!r} factor window does not match label family"
            )
        evaluations.append(
            EvaluationBinding(
                evaluation_id=evaluation_id,
                factor_window_id=factor_window_id,
                label_family_id=label_family_id,
            )
        )

    normalized_document = {
        "schema_version": schema_version,
        "factor_windows": {
            key: {
                "window_id": value.window_id,
                "market": value.market,
                "output_token": value.output_token,
                "evidence_start": value.evidence_start.isoformat(),
                "evidence_end_exclusive": value.evidence_end_exclusive.isoformat(),
                "preopen_context": value.preopen_context,
            }
            for key, value in windows.items()
        },
        "label_families": normalized_labels,
        "evaluations": [
            {
                "id": item.evaluation_id,
                "factor_window_id": item.factor_window_id,
                "label_family_id": item.label_family_id,
            }
            for item in evaluations
        ],
    }
    return FormalEvaluationSpecs(
        schema_version=schema_version,
        factor_windows=MappingProxyType(dict(windows)),
        label_families=MappingProxyType(dict(labels)),
        evaluations=tuple(evaluations),
        config_hash=_stable_hash(normalized_document),
        source_path=source_path,
    )


def default_factor_window_spec(window_id: str = "open1h_v1") -> FactorWindowSpec:
    return load_formal_evaluation_specs().factor_windows[window_id]


def _load_formal_label(
    family_id: str, payload: Mapping[str, object]
) -> tuple[FormalLabelSpec, Mapping[str, object]]:
    factor_window_id = _required_text(payload, "factor_window_id")
    lag_payload = _mapping(payload.get("nw_lag"), f"{family_id}.nw_lag")
    default_lags_raw = lag_payload.get("default_by_horizon")
    if not isinstance(default_lags_raw, list) or not default_lags_raw:
        raise ValueError(f"{family_id}.nw_lag.default_by_horizon must be a non-empty list")
    default_lags = tuple(_positive_int(value, f"{family_id}.nw_lag") for value in default_lags_raw)
    if len(default_lags) != 3:
        raise ValueError(f"{family_id}.nw_lag.default_by_horizon must contain D2/D3/D4 lags")
    nw_lags = {
        column: default_lags[index // 3]
        for index, column in enumerate(FORMAL_RETURN_COLUMNS)
    }
    normalized = {
        "family_id": family_id,
        "schema_version": _required_text(payload, "schema_version"),
        "factor_window_id": factor_window_id,
        "builder": "formal9",
        "config": _required_text(payload, "config"),
        "price_columns": list(FORMAL_PRICE_COLUMNS),
        "return_columns": list(FORMAL_RETURN_COLUMNS),
        "nw_lags": nw_lags,
        "default_nw_lags_by_horizon": list(default_lags),
    }
    return (
        FormalLabelSpec(
            family_id=family_id,
            schema_version=normalized["schema_version"],
            factor_window_id=factor_window_id,
            builder="formal9",
            config=normalized["config"],
            price_columns=FORMAL_PRICE_COLUMNS,
            return_columns=FORMAL_RETURN_COLUMNS,
            nw_lags=MappingProxyType(nw_lags),
            default_nw_lags_by_horizon=default_lags,
            spec_hash=_stable_hash(normalized),
        ),
        normalized,
    )


def _load_intraday_label(
    family_id: str,
    payload: Mapping[str, object],
    window: FactorWindowSpec,
) -> tuple[IntradayLabelSpec, Mapping[str, object]]:
    schema_version = _required_text(payload, "schema_version")
    anchor = _mapping(payload.get("anchor"), f"{family_id}.anchor")
    target = _mapping(payload.get("target"), f"{family_id}.target")
    if _required_text(anchor, "kind") != "last_valid_trade_strictly_before":
        raise ValueError(f"unsupported intraday anchor kind for {family_id!r}")
    if _required_text(target, "kind") != "trade_vwap":
        raise ValueError(f"unsupported intraday target kind for {family_id!r}")
    anchor_time = _parse_time(anchor.get("time"), f"{family_id}.anchor.time")
    target_start = _parse_time(
        target.get("start_inclusive"), f"{family_id}.target.start_inclusive"
    )
    target_end = _parse_time(
        target.get("end_exclusive"), f"{family_id}.target.end_exclusive"
    )
    if anchor_time != window.evidence_end_exclusive:
        raise ValueError(
            f"{family_id} anchor_time must equal factor window end {window.evidence_end_exclusive.isoformat()}"
        )
    if not window.evidence_end_exclusive <= target_start < target_end:
        raise ValueError(
            f"{family_id} requires factor window end <= target start < target end"
        )
    frozen_times = _FROZEN_INTRADAY_SCHEMA_TIMES.get(schema_version)
    actual_times = (
        window.evidence_end_exclusive,
        anchor_time,
        target_start,
        target_end,
    )
    if frozen_times is not None and actual_times != frozen_times:
        window_start = window.evidence_start.isoformat(timespec="minutes")
        window_end = frozen_times[0].isoformat(timespec="minutes")
        target_start_text = frozen_times[2].isoformat(timespec="minutes")
        target_end_text = frozen_times[3].isoformat(timespec="minutes")
        raise ValueError(
            f"{family_id} frozen evidence/label intervals must be "
            f"[{window_start},{window_end}) and "
            f"[{target_start_text},{target_end_text})"
        )
    price_columns = _columns(payload.get("price_columns"), f"{family_id}.price_columns")
    return_columns = _columns(payload.get("return_columns"), f"{family_id}.return_columns")
    lag_payload = _mapping(payload.get("nw_lag"), f"{family_id}.nw_lag")
    if set(lag_payload) != set(return_columns):
        raise ValueError(f"{family_id}.nw_lag keys must exactly match return_columns")
    nw_lags = {
        column: _positive_int(lag_payload[column], f"{family_id}.nw_lag.{column}")
        for column in return_columns
    }
    normalized = {
        "family_id": family_id,
        "schema_version": schema_version,
        "factor_window_id": window.window_id,
        "builder": "intraday_trade_vwap",
        "anchor_time": anchor_time.isoformat(),
        "target_start_inclusive": target_start.isoformat(),
        "target_end_exclusive": target_end.isoformat(),
        "price_columns": list(price_columns),
        "return_columns": list(return_columns),
        "nw_lags": nw_lags,
    }
    return (
        IntradayLabelSpec(
            family_id=family_id,
            schema_version=normalized["schema_version"],
            factor_window_id=window.window_id,
            builder="intraday_trade_vwap",
            anchor_time=anchor_time,
            target_start_inclusive=target_start,
            target_end_exclusive=target_end,
            price_columns=price_columns,
            return_columns=return_columns,
            nw_lags=MappingProxyType(nw_lags),
            spec_hash=_stable_hash(normalized),
        ),
        normalized,
    )


def _mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a mapping")
    if not all(isinstance(key, str) for key in value):
        raise ValueError(f"{label} keys must be strings")
    return value


def _required_text(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value.strip()


def _parse_time(value: object, label: str) -> time:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be an ISO time string")
    try:
        parsed = time.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO time string: {value!r}") from exc
    if parsed.tzinfo is not None:
        raise ValueError(f"{label} must be timezone-naive Shanghai wall time")
    return parsed


def _validate_id(value: object, label: str) -> None:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{label} must contain only lowercase letters, digits, and underscores: {value!r}")


def _columns(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a non-empty list")
    columns = tuple(value)
    if not all(isinstance(column, str) and _COLUMN_RE.fullmatch(column) for column in columns):
        raise ValueError(f"invalid column in {label}: {columns!r}")
    if len(set(columns)) != len(columns):
        raise ValueError(f"{label} columns must be unique")
    return columns


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def _stable_hash(payload: object) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


__all__ = [
    "EvaluationBinding",
    "FactorWindowSpec",
    "FormalEvaluationSpecs",
    "FormalLabelSpec",
    "IntradayLabelSpec",
    "LabelFamilySpec",
    "default_factor_window_spec",
    "load_formal_evaluation_specs",
]
