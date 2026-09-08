"""Frozen twelve-dimensional PLAN §1.2 formal column names."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re


FORMAL_NAME_DIMENSIONS = (
    "logic",
    "market",
    "window",
    "clock",
    "scale",
    "sequence",
    "matching",
    "calibration",
    "decomposition",
    "params",
    "score_version",
    "aggregation",
)
FORMAL_AGGREGATIONS = ("count", "qty", "amount")
FORMAL_CLOCKS = (
    "clock_na",
    "clock_wall",
    "clock_event",
    "clock_hybrid",
    "clock_activity",
)

_PREFIXES = {
    "market": "mkt_",
    "window": "win_",
    "clock": "clock_",
    "scale": "scale_",
    "sequence": "seq_",
    "matching": "match_",
    "calibration": "calib_",
    "decomposition": "decomp_",
    "params": "params_",
}
_TOKEN_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_]*$")


@dataclass(frozen=True)
class FormalColumnSpec:
    logic: str
    market: str
    window: str
    clock: str
    scale: str
    sequence: str
    matching: str
    calibration: str
    decomposition: str
    params: str
    score_version: str
    aggregation: str


def make_formal_column_name(spec: FormalColumnSpec) -> str:
    """Validate and join all twelve dimensions in the PLAN-fixed order."""

    if not isinstance(spec, FormalColumnSpec):
        raise TypeError("spec must be FormalColumnSpec")
    if str(spec.aggregation).strip() not in FORMAL_AGGREGATIONS:
        allowed = ", ".join(FORMAL_AGGREGATIONS)
        raise ValueError(f"aggregation must be one of {allowed}")
    if str(spec.clock).strip() not in FORMAL_CLOCKS:
        allowed = ", ".join(FORMAL_CLOCKS)
        raise ValueError(f"clock must be one of {allowed}")
    parts: list[str] = []
    for dimension in FORMAL_NAME_DIMENSIONS:
        value = str(getattr(spec, dimension)).strip()
        _validate_token(dimension, value)
        prefix = _PREFIXES.get(dimension)
        if prefix is not None and not value.startswith(prefix):
            raise ValueError(f"{dimension} must start with {prefix!r}")
        parts.append(value)
    if spec.score_version not in {"score_v1", "score_v2"}:
        raise ValueError("formal products require score_v1 or score_v2")
    if spec.decomposition == "decomp_na":
        raise ValueError("raw non-decomposed products must use decomp_raw, not decomp_na")
    return "__".join(parts)


def parse_formal_column_name(value: str) -> FormalColumnSpec:
    """Parse and validate one exact twelve-dimensional formal column name."""

    if not isinstance(value, str):
        raise TypeError("formal column name must be a string")
    parts = value.split("__")
    if len(parts) != len(FORMAL_NAME_DIMENSIONS):
        raise ValueError("formal column name must contain exactly 12 dimensions")
    spec = FormalColumnSpec(**dict(zip(FORMAL_NAME_DIMENSIONS, parts, strict=True)))
    rendered = make_formal_column_name(spec)
    if rendered != value:
        raise ValueError("formal column name is not in canonical form")
    return spec


def render_formal_column_for_window(value: str, window_token: str) -> str:
    """Change only the validated window dimension of a formal column name."""

    spec = parse_formal_column_name(value)
    rendered = make_formal_column_name(replace(spec, window=str(window_token)))
    derived = parse_formal_column_name(rendered)
    for dimension in FORMAL_NAME_DIMENSIONS:
        if dimension == "window":
            continue
        if getattr(derived, dimension) != getattr(spec, dimension):
            raise RuntimeError(f"formal column derivation changed {dimension}")
    return rendered


def _validate_token(dimension: str, value: str) -> None:
    if not value:
        raise ValueError(f"{dimension} dimension cannot be empty")
    if "__" in value:
        raise ValueError(f"{dimension} cannot contain the '__' separator")
    if not _TOKEN_PATTERN.fullmatch(value):
        raise ValueError(f"{dimension} must be a lowercase alphanumeric token")
