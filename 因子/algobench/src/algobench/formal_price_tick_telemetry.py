"""Bounded aggregate telemetry for raw-price and normalized-tick distances."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Mapping

import numpy as np

from .formal_price_units import (
    PRICE_UNIT_SEMANTICS,
    QuoteTickContractError,
    raw_gaps_to_ticks,
)


TELEMETRY_SCHEMA_VERSION = "formal_price_tick_telemetry_v1"
TICK_BIN_NAMES = ("0", "1", "2", "3", "4", "5", "6-10", "11+")


def raw_distance_bin_names(raw_units_per_tick: int) -> tuple[str, ...]:
    units = int(raw_units_per_tick)
    if units <= 0:
        raise QuoteTickContractError(
            "invalid_raw_units_per_tick",
            "raw_units_per_tick must be positive",
        )
    return (
        "0",
        str(units),
        str(2 * units),
        str(3 * units),
        str(4 * units),
        str(5 * units),
        f"{6 * units}-{10 * units}",
        f"{11 * units}+",
    )


def tick_distance_histogram(values: object) -> dict[str, int]:
    numeric = np.asarray(values, dtype=np.float64)
    if numeric.ndim != 1:
        numeric = numeric.reshape(-1)
    if np.any(~np.isfinite(numeric)) or np.any(numeric < 0):
        raise QuoteTickContractError(
            "invalid_tick_distance",
            "histogram values must be finite and non-negative",
        )
    exact = np.rint(numeric)
    if np.any(numeric != exact):
        raise QuoteTickContractError(
            "non_integral_tick_distance",
            "histogram values must be exact quote ticks",
        )
    integers = exact.astype(np.int64)
    return {
        "0": int(np.count_nonzero(integers == 0)),
        "1": int(np.count_nonzero(integers == 1)),
        "2": int(np.count_nonzero(integers == 2)),
        "3": int(np.count_nonzero(integers == 3)),
        "4": int(np.count_nonzero(integers == 4)),
        "5": int(np.count_nonzero(integers == 5)),
        "6-10": int(np.count_nonzero((integers >= 6) & (integers <= 10))),
        "11+": int(np.count_nonzero(integers >= 11)),
    }


@dataclass
class PriceTickTelemetry:
    checked_rows: int = 0
    observable_rows: int = 0
    unobservable_rows: int = 0
    alignment_failure_count: int = 0
    marketability_underflow_count: int = 0
    scalar_vector_reconciliation_count: int = 0
    scalar_vector_mismatch_count: int = 0
    raw_distance_sum: int = 0
    raw_distance_max: int = 0
    raw_units_per_tick: int = 0
    tick_histogram: dict[str, int] = field(
        default_factory=lambda: {name: 0 for name in TICK_BIN_NAMES}
    )
    raw_distance_histogram: dict[str, int] = field(
        default_factory=lambda: {name: 0 for name in TICK_BIN_NAMES}
    )

    def consume_raw_gaps(
        self,
        raw_gaps: object,
        *,
        raw_units_per_tick: int,
        unobservable_count: int = 0,
    ) -> None:
        values = np.asarray(raw_gaps)
        if values.ndim != 1:
            values = values.reshape(-1)
        self.checked_rows += len(values) + int(unobservable_count)
        self.unobservable_rows += int(unobservable_count)
        units = int(raw_units_per_tick)
        if self.raw_units_per_tick not in (0, units):
            raise QuoteTickContractError(
                "raw_units_per_tick_mismatch",
                "telemetry cannot merge different quote tick units",
            )
        self.raw_units_per_tick = units
        try:
            ticks = raw_gaps_to_ticks(
                values,
                units,
                absolute=True,
            )
        except QuoteTickContractError:
            self.alignment_failure_count += len(values)
            raise
        integers = values.astype(np.int64, copy=False)
        self.observable_rows += len(integers)
        if len(integers):
            absolute = np.abs(integers)
            self.raw_distance_sum += int(absolute.sum())
            self.raw_distance_max = max(
                self.raw_distance_max, int(absolute.max())
            )
        histogram = tick_distance_histogram(ticks)
        for name, count in histogram.items():
            self.tick_histogram[name] += int(count)
            self.raw_distance_histogram[name] += int(count)

    def merge(self, other: "PriceTickTelemetry") -> None:
        if not isinstance(other, PriceTickTelemetry):
            raise TypeError("other must be PriceTickTelemetry")
        if (
            self.raw_units_per_tick
            and other.raw_units_per_tick
            and self.raw_units_per_tick != other.raw_units_per_tick
        ):
            raise QuoteTickContractError(
                "raw_units_per_tick_mismatch",
                "telemetry cannot merge different quote tick units",
            )
        self.raw_units_per_tick = (
            self.raw_units_per_tick or other.raw_units_per_tick
        )
        for name in (
            "checked_rows",
            "observable_rows",
            "unobservable_rows",
            "alignment_failure_count",
            "marketability_underflow_count",
            "scalar_vector_reconciliation_count",
            "scalar_vector_mismatch_count",
            "raw_distance_sum",
        ):
            setattr(self, name, int(getattr(self, name)) + int(getattr(other, name)))
        self.raw_distance_max = max(
            int(self.raw_distance_max), int(other.raw_distance_max)
        )
        for name in TICK_BIN_NAMES:
            self.tick_histogram[name] += int(other.tick_histogram[name])
            self.raw_distance_histogram[name] += int(
                other.raw_distance_histogram[name]
            )

    def as_payload(
        self,
        *,
        quote_metadata_hash: str,
        quote_rule_sha256: str,
        lane: str,
    ) -> dict[str, object]:
        if self.observable_rows + self.unobservable_rows != self.checked_rows:
            raise QuoteTickContractError(
                "tick_histogram_reconciliation_mismatch",
                "observable + unobservable != checked",
            )
        if sum(self.tick_histogram.values()) != self.observable_rows:
            raise QuoteTickContractError(
                "tick_histogram_reconciliation_mismatch",
                "histogram total != observable",
            )
        if self.scalar_vector_mismatch_count:
            raise QuoteTickContractError(
                "scalar_vector_tick_mismatch",
                "scalar/vector mismatches must be zero",
            )
        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "price_unit_semantics": PRICE_UNIT_SEMANTICS,
            "lane": str(lane),
            "checked_rows": int(self.checked_rows),
            "observable_rows": int(self.observable_rows),
            "unobservable_rows": int(self.unobservable_rows),
            "alignment_failure_count": int(self.alignment_failure_count),
            "raw_distance_sum": int(self.raw_distance_sum),
            "raw_distance_max": int(self.raw_distance_max),
            "raw_price_distance_histogram": {
                raw_name: int(self.raw_distance_histogram[tick_name])
                for raw_name, tick_name in zip(
                    raw_distance_bin_names(
                        self.raw_units_per_tick or 1
                    ),
                    TICK_BIN_NAMES,
                    strict=True,
                )
            },
            "normalized_tick_distance_histogram": dict(self.tick_histogram),
            "marketability_underflow_count": int(
                self.marketability_underflow_count
            ),
            "scalar_vector_reconciliation_count": int(
                self.scalar_vector_reconciliation_count
            ),
            "scalar_vector_mismatch_count": int(
                self.scalar_vector_mismatch_count
            ),
            "quote_metadata_hash": str(quote_metadata_hash),
            "quote_rule_sha256": str(quote_rule_sha256),
        }


def merge_histograms(
    values: Mapping[str, Mapping[str, int]],
) -> dict[str, int]:
    result = {name: 0 for name in TICK_BIN_NAMES}
    for histogram in values.values():
        for name in TICK_BIN_NAMES:
            result[name] += int(histogram.get(name, 0))
    return result
