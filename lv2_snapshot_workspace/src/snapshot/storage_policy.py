"""Storage boundary for data derived from the Doris Level-2 event stream.

Parquet is not prohibited as a format. Persisting raw or reversibly normalised
order/trade/cancel rows is prohibited, regardless of file format or filename.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Literal


ArtifactKind = Literal[
    "snapshot",
    "lifecycle",
    "feature",
    "flag",
    "panel",
    "scorecard",
    "model",
    "report",
    "manifest",
    "telemetry",
    "availability",
    "plot",
]


ALLOWED_DERIVED_ARTIFACTS: dict[ArtifactKind, str] = {
    "snapshot": "reconstructed order-book state sampled on a time grid",
    "lifecycle": "order-level terminal state and aggregated fills/cancels",
    "feature": "irreversible features, clusters, factors, and aggregated profiles",
    "flag": "order-level method labels without a recoverable full event stream",
    "panel": "stock-day, time-bucket, or cross-sectional factor panels",
    "scorecard": "evaluation metrics and comparison tables",
    "model": "fitted parameters, centroids, predictions, and model metadata",
    "report": "human-readable reports and derived summary tables",
    "manifest": "task status, artifact paths, and reproducibility metadata",
    "telemetry": "row/byte counts, timings, and process resource measurements",
    "availability": "stock-date presence derived from a streamed daily query",
    "plot": "figures rendered from allowed derived artifacts",
}


_FORBIDDEN_DORIS_L2_CACHE_NAMES = {
    "events.parquet",
    "events_full.parquet",
    "event_records.parquet",
    "order_features.parquet",
    "standardized.parquet",
    "midpoints.parquet",
}
_RAW_TABLE_CACHE_RE = re.compile(
    r"(?:^|[_-])(?:raw|standardized)[_-]?(?:order|trade|cancel)(?:[_-]|\.)",
    re.IGNORECASE,
)


def assert_allowed_derived_artifact(
    path: str | Path,
    *,
    kind: ArtifactKind,
) -> Path:
    """Validate a declared Doris-derived artifact before a writer uses it."""

    if kind not in ALLOWED_DERIVED_ARTIFACTS:
        raise ValueError(f"unknown derived artifact kind: {kind!r}")
    target = Path(path)
    name = target.name.lower()
    if name in _FORBIDDEN_DORIS_L2_CACHE_NAMES or _RAW_TABLE_CACHE_RE.search(name):
        raise ValueError(f"raw or reversibly normalised Doris L2 cache is forbidden: {name}")
    return target


def forbidden_doris_l2_cache_names() -> frozenset[str]:
    return frozenset(_FORBIDDEN_DORIS_L2_CACHE_NAMES)
