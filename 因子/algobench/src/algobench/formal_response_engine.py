"""Compact immutable stock context shared by pair and response scorers."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from .formal_impacts import (
    MARKET_IMPACT_COLUMNS,
    MARKET_IMPACT_SCHEMA_VERSION,
    MARKET_IMPACT_STRENGTH_COLUMNS,
)

if TYPE_CHECKING:
    from .formal_engine import SharedArtifacts


_MISSING = object()
_IMPACT_COMMON_NUMERIC_COLUMNS = (
    "normal_trade_qty",
    "visible_trade_depth",
    "short_volatility",
    "normal_volatility",
)


def _readonly(values: np.ndarray) -> np.ndarray:
    array = np.ascontiguousarray(values)
    array.setflags(write=False)
    return array


def _series_array(series: pd.Series) -> np.ndarray:
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return _readonly(
            pd.to_datetime(series, errors="raise").to_numpy(
                dtype="datetime64[ns]",
                copy=True,
            )
        )
    return _readonly(series.to_numpy(copy=True))


@dataclass(frozen=True)
class ColumnarRow:
    lookup: "IntColumnarLookup | CancelColumnarLookup"
    position: int

    def get(self, name: str, default: object = None) -> object:
        values = self.lookup.columns.get(str(name))
        return default if values is None else values[self.position]

    def __getattr__(self, name: str) -> object:
        value = self.get(name, _MISSING)
        if value is _MISSING:
            raise AttributeError(name)
        return value


@dataclass(frozen=True)
class IntColumnarLookup(Mapping[int, ColumnarRow]):
    key_values: np.ndarray
    columns: Mapping[str, np.ndarray]

    @classmethod
    def from_frame(
        cls,
        frame: pd.DataFrame,
        *,
        key_column: str | None = None,
    ) -> "IntColumnarLookup":
        if key_column is None:
            raw_keys = pd.to_numeric(
                pd.Series(frame.index, index=frame.index),
                errors="raise",
            ).to_numpy(dtype=np.int64)
        else:
            if key_column not in frame.columns:
                raise KeyError(f"columnar lookup missing key column: {key_column}")
            raw_keys = pd.to_numeric(
                frame[key_column], errors="raise"
            ).to_numpy(dtype=np.int64)
        order = np.argsort(raw_keys, kind="stable")
        keys = _readonly(raw_keys[order])
        if len(keys) > 1 and np.any(keys[1:] == keys[:-1]):
            raise ValueError("columnar lookup keys must be unique")
        columns = MappingProxyType(
            {
                str(name): _readonly(_series_array(frame[name])[order])
                for name in frame.columns
            }
        )
        return cls(key_values=keys, columns=columns)

    def position(self, key: int) -> int | None:
        value = int(key)
        position = int(np.searchsorted(self.key_values, value))
        if (
            position >= len(self.key_values)
            or int(self.key_values[position]) != value
        ):
            return None
        return position

    def get(self, key: int, default: object = None) -> ColumnarRow | object:
        position = self.position(int(key))
        return default if position is None else ColumnarRow(self, position)

    def __getitem__(self, key: int) -> ColumnarRow:
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        assert isinstance(value, ColumnarRow)
        return value

    def __iter__(self) -> Iterator[int]:
        return (int(value) for value in self.key_values)

    def __len__(self) -> int:
        return int(len(self.key_values))

    def retained_bytes(self) -> int:
        return int(
            self.key_values.nbytes
            + sum(array.nbytes for array in self.columns.values())
        )


@dataclass(frozen=True)
class CancelColumnarLookup(Mapping[tuple[int, int], ColumnarRow]):
    order_ids: np.ndarray
    sequences: np.ndarray
    columns: Mapping[str, np.ndarray]

    @classmethod
    def from_event_prestate(
        cls,
        frame: pd.DataFrame,
    ) -> "CancelColumnarLookup":
        required = {"event_leg", "action_order_id", "seq"}
        if frame.empty or not required.issubset(frame.columns):
            return cls(
                order_ids=_readonly(np.empty(0, dtype=np.int64)),
                sequences=_readonly(np.empty(0, dtype=np.int64)),
                columns=MappingProxyType({}),
            )
        selected = frame.loc[
            frame["event_leg"].astype(str).eq("cancel")
        ].reset_index(drop=True)
        order_ids = pd.to_numeric(
            selected["action_order_id"], errors="raise"
        ).to_numpy(dtype=np.int64)
        sequences = pd.to_numeric(
            selected["seq"], errors="raise"
        ).to_numpy(dtype=np.int64)
        order = np.lexsort((sequences, order_ids))
        ordered_ids = _readonly(order_ids[order])
        ordered_sequences = _readonly(sequences[order])
        if len(order) > 1:
            duplicates = (
                (ordered_ids[1:] == ordered_ids[:-1])
                & (ordered_sequences[1:] == ordered_sequences[:-1])
            )
            if np.any(duplicates):
                raise ValueError("duplicate cancel event prestate rows")
        columns = MappingProxyType(
            {
                str(name): _readonly(_series_array(selected[name])[order])
                for name in selected.columns
            }
        )
        return cls(
            order_ids=ordered_ids,
            sequences=ordered_sequences,
            columns=columns,
        )

    def position(self, key: tuple[int, int]) -> int | None:
        order_id, sequence = int(key[0]), int(key[1])
        left = int(np.searchsorted(self.order_ids, order_id, side="left"))
        right = int(np.searchsorted(self.order_ids, order_id, side="right"))
        if left >= right:
            return None
        offset = int(
            np.searchsorted(
                self.sequences[left:right],
                sequence,
                side="left",
            )
        )
        position = left + offset
        if position >= right or int(self.sequences[position]) != sequence:
            return None
        return position

    def get(
        self,
        key: tuple[int, int],
        default: object = None,
    ) -> ColumnarRow | object:
        position = self.position(key)
        return default if position is None else ColumnarRow(self, position)

    def __getitem__(self, key: tuple[int, int]) -> ColumnarRow:
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        assert isinstance(value, ColumnarRow)
        return value

    def __iter__(self) -> Iterator[tuple[int, int]]:
        return (
            (int(order_id), int(sequence))
            for order_id, sequence in zip(
                self.order_ids,
                self.sequences,
                strict=True,
            )
        )

    def __len__(self) -> int:
        return int(len(self.order_ids))

    def retained_bytes(self) -> int:
        return int(
            self.order_ids.nbytes
            + self.sequences.nbytes
            + sum(array.nbytes for array in self.columns.values())
        )


@dataclass(frozen=True)
class StrengthColumn:
    """Float64 side-major values stored dense or at strict nonzero positions."""

    logical_length: int
    dense: np.ndarray | None
    sparse_positions: np.ndarray | None
    sparse_values: np.ndarray | None

    @classmethod
    def from_values(cls, values: np.ndarray) -> "StrengthColumn":
        dense = _readonly(np.asarray(values, dtype=np.float64).reshape(-1))
        nonzero = np.flatnonzero(dense != 0.0)
        index_dtype = (
            np.int32
            if len(dense) <= np.iinfo(np.int32).max
            else np.int64
        )
        positions = _readonly(nonzero.astype(index_dtype, copy=False))
        sparse_values = _readonly(dense[nonzero].astype(np.float64, copy=False))
        sparse_bytes = positions.nbytes + sparse_values.nbytes
        if sparse_bytes < dense.nbytes:
            return cls(
                logical_length=len(dense),
                dense=None,
                sparse_positions=positions,
                sparse_values=sparse_values,
            )
        return cls(
            logical_length=len(dense),
            dense=dense,
            sparse_positions=None,
            sparse_values=None,
        )

    @property
    def mode(self) -> str:
        return "dense" if self.dense is not None else "sparse"

    def value(self, position: int) -> float:
        index = int(position)
        if not 0 <= index < self.logical_length:
            raise IndexError(index)
        if self.dense is not None:
            return float(self.dense[index])
        assert self.sparse_positions is not None
        assert self.sparse_values is not None
        offset = int(np.searchsorted(self.sparse_positions, index))
        if (
            offset < len(self.sparse_positions)
            and int(self.sparse_positions[offset]) == index
        ):
            return float(self.sparse_values[offset])
        return 0.0

    def to_dense(self) -> np.ndarray:
        if self.dense is not None:
            return self.dense.copy()
        result = np.zeros(self.logical_length, dtype=np.float64)
        assert self.sparse_positions is not None
        assert self.sparse_values is not None
        result[self.sparse_positions] = self.sparse_values
        return result

    def retained_bytes(self) -> int:
        return int(
            (0 if self.dense is None else self.dense.nbytes)
            + (
                0
                if self.sparse_positions is None
                else self.sparse_positions.nbytes
            )
            + (
                0
                if self.sparse_values is None
                else self.sparse_values.nbytes
            )
        )


@dataclass(frozen=True)
class ResponseStockContext:
    code: str
    date: str
    channel_no: np.ndarray
    shock_sequences: np.ndarray
    shock_timestamps: np.ndarray
    shock_event_positions: np.ndarray
    shock_event_types: np.ndarray
    trigger_offsets: np.ndarray
    trigger_order_ids: np.ndarray
    strengths: Mapping[str, StrengthColumn]
    common_numeric: Mapping[str, np.ndarray]
    attrs: Mapping[str, object]
    source_order_proven: bool

    @property
    def event_count(self) -> int:
        return int(len(self.shock_sequences))

    def side_offset(self, side: str) -> int | None:
        if str(side) == "B":
            return 0
        if str(side) == "S":
            return self.event_count
        return None

    def between(
        self,
        side: str,
        *,
        lower_exclusive: int,
        upper_exclusive: int,
    ) -> range:
        if self.side_offset(side) is None or upper_exclusive <= lower_exclusive:
            return range(0)
        left = int(
            np.searchsorted(
                self.shock_sequences,
                int(lower_exclusive),
                side="right",
            )
        )
        right = int(
            np.searchsorted(
                self.shock_sequences,
                int(upper_exclusive),
                side="left",
            )
        )
        return range(left, right)

    def trigger_ids_at(self, event_position: int) -> np.ndarray:
        position = int(event_position)
        start = int(self.trigger_offsets[position])
        end = int(self.trigger_offsets[position + 1])
        return self.trigger_order_ids[start:end]

    def strength_at(
        self,
        column: str,
        side: str,
        event_position: int,
    ) -> float:
        offset = self.side_offset(side)
        if offset is None:
            return 0.0
        return self.strengths[str(column)].value(
            offset + int(event_position)
        )

    def retained_bytes(self) -> int:
        arrays = (
            self.channel_no,
            self.shock_sequences,
            self.shock_timestamps,
            self.shock_event_positions,
            self.shock_event_types,
            self.trigger_offsets,
            self.trigger_order_ids,
            *self.common_numeric.values(),
        )
        return int(
            sum(array.nbytes for array in arrays)
            + sum(value.retained_bytes() for value in self.strengths.values())
        )


@dataclass(frozen=True)
class PairStockContext:
    code: str
    date: str
    lifecycle: IntColumnarLookup
    order_prestate: IntColumnarLookup
    cancel_prestate: CancelColumnarLookup
    response: ResponseStockContext

    def retained_bytes(self) -> int:
        return int(
            self.lifecycle.retained_bytes()
            + self.order_prestate.retained_bytes()
            + self.cancel_prestate.retained_bytes()
            + self.response.retained_bytes()
        )


def build_pair_stock_context(
    artifacts: "SharedArtifacts",
) -> PairStockContext:
    """Build exactly one immutable lookup/response context for a stock-day."""

    lifecycle = IntColumnarLookup.from_frame(
        artifacts.lifecycle,
        key_column="order_id",
    )
    order_prestate = IntColumnarLookup.from_frame(
        artifacts.order_prestate,
        key_column=None,
    )
    cancel_prestate = CancelColumnarLookup.from_event_prestate(
        artifacts.event_prestate
    )
    response = _build_response_stock_context(
        artifacts.market_impacts,
        code=str(artifacts.code),
        date=str(artifacts.date),
    )
    return PairStockContext(
        code=str(artifacts.code),
        date=str(artifacts.date),
        lifecycle=lifecycle,
        order_prestate=order_prestate,
        cancel_prestate=cancel_prestate,
        response=response,
    )


def _build_response_stock_context(
    frame: pd.DataFrame,
    *,
    code: str,
    date: str,
) -> ResponseStockContext:
    if frame.empty:
        return ResponseStockContext(
            code=code,
            date=date,
            channel_no=_readonly(np.empty(0, dtype=np.int64)),
            shock_sequences=_readonly(np.empty(0, dtype=np.int64)),
            shock_timestamps=_readonly(np.empty(0, dtype="datetime64[ns]")),
            shock_event_positions=_readonly(np.empty(0, dtype=np.int64)),
            shock_event_types=_readonly(np.empty(0, dtype="<U1")),
            trigger_offsets=_readonly(np.zeros(1, dtype=np.int64)),
            trigger_order_ids=_readonly(np.empty(0, dtype=np.int64)),
            strengths=MappingProxyType(
                {
                    column: StrengthColumn.from_values(
                        np.empty(0, dtype=np.float64)
                    )
                    for column in MARKET_IMPACT_STRENGTH_COLUMNS
                }
            ),
            common_numeric=MappingProxyType(
                {
                    column: _readonly(np.empty(0, dtype=np.float64))
                    for column in _IMPACT_COMMON_NUMERIC_COLUMNS
                }
            ),
            attrs=MappingProxyType(dict(frame.attrs)),
            source_order_proven=True,
        )
    missing = sorted(set(MARKET_IMPACT_COLUMNS).difference(frame.columns))
    if missing:
        raise KeyError(f"market impacts missing response context columns: {missing}")
    if len(frame) % 2:
        raise ValueError("market impacts must contain paired B/S rows")
    sides = frame["response_side"].astype(str).to_numpy()
    expected_sides = np.tile(np.asarray(["B", "S"]), len(frame) // 2)
    if not np.array_equal(sides, expected_sides):
        raise ValueError("market impact source order must be B,S interleaved")
    buy = frame.iloc[0::2].reset_index(drop=True)
    sell = frame.iloc[1::2].reset_index(drop=True)
    for column in (
        "channel_no",
        "shock_seq",
        "shock_ts",
        "shock_event_pos",
        "shock_etype",
        "trigger_order_ids",
        *_IMPACT_COMMON_NUMERIC_COLUMNS,
    ):
        left = buy[column].tolist()
        right = sell[column].tolist()
        if left != right:
            raise ValueError(
                f"market impact B/S metadata differs for column {column}"
            )
    sequences = _readonly(
        pd.to_numeric(buy["shock_seq"], errors="raise").to_numpy(
            dtype=np.int64
        )
    )
    if len(sequences) > 1 and np.any(sequences[1:] <= sequences[:-1]):
        raise ValueError(
            "market impact source sequences must already be strictly ordered"
        )
    trigger_offsets = np.zeros(len(buy) + 1, dtype=np.int64)
    flattened_triggers: list[int] = []
    for position, value in enumerate(buy["trigger_order_ids"]):
        if isinstance(value, (tuple, list, set, frozenset, np.ndarray)):
            values = tuple(int(item) for item in value)
        elif value is None or pd.isna(value):
            values = ()
        else:
            values = (int(value),)
        flattened_triggers.extend(values)
        trigger_offsets[position + 1] = len(flattened_triggers)
    strengths = {}
    for column in MARKET_IMPACT_STRENGTH_COLUMNS:
        values = frame[column].to_numpy(dtype=np.float64).reshape(-1, 2).T
        strengths[column] = StrengthColumn.from_values(values.reshape(-1))
    return ResponseStockContext(
        code=code,
        date=date,
        channel_no=_readonly(
            pd.to_numeric(buy["channel_no"], errors="raise").to_numpy(
                dtype=np.int64
            )
        ),
        shock_sequences=sequences,
        shock_timestamps=_readonly(
            pd.to_datetime(buy["shock_ts"], errors="raise").to_numpy(
                dtype="datetime64[ns]"
            )
        ),
        shock_event_positions=_readonly(
            pd.to_numeric(
                buy["shock_event_pos"], errors="raise"
            ).to_numpy(dtype=np.int64)
        ),
        shock_event_types=_readonly(
            buy["shock_etype"].astype(str).to_numpy(dtype=str)
        ),
        trigger_offsets=_readonly(trigger_offsets),
        trigger_order_ids=_readonly(
            np.asarray(flattened_triggers, dtype=np.int64)
        ),
        strengths=MappingProxyType(strengths),
        common_numeric=MappingProxyType(
            {
                column: _readonly(
                    pd.to_numeric(
                        buy[column], errors="raise"
                    ).to_numpy(dtype=np.float64)
                )
                for column in _IMPACT_COMMON_NUMERIC_COLUMNS
            }
        ),
        attrs=MappingProxyType(dict(frame.attrs)),
        source_order_proven=True,
    )


def market_impacts_from_response_context(
    context: ResponseStockContext,
) -> pd.DataFrame:
    """Legacy-only exact view adapter for real-stock shadow comparisons."""

    event_count = context.event_count
    repeat = lambda values: np.repeat(np.asarray(values), 2)
    triggers = [
        tuple(int(value) for value in context.trigger_ids_at(position))
        for position in range(event_count)
    ]
    trigger_objects = np.empty(event_count, dtype=object)
    trigger_objects[:] = triggers
    payload: dict[str, object] = {
        "schema_version": np.full(
            event_count * 2,
            MARKET_IMPACT_SCHEMA_VERSION,
            dtype=object,
        ),
        "date": np.full(event_count * 2, context.date, dtype=object),
        "code": np.full(event_count * 2, context.code, dtype=object),
        "channel_no": repeat(context.channel_no),
        "shock_seq": repeat(context.shock_sequences),
        "shock_ts": repeat(context.shock_timestamps),
        "shock_event_pos": repeat(context.shock_event_positions),
        "shock_etype": repeat(context.shock_event_types.astype(object)),
        "trigger_order_ids": repeat(trigger_objects),
        "response_side": np.tile(
            np.asarray(["B", "S"], dtype=object),
            event_count,
        ),
    }
    for column, storage in context.strengths.items():
        side_major = storage.to_dense().reshape(2, event_count)
        payload[column] = side_major.T.reshape(-1)
    for column, values in context.common_numeric.items():
        payload[column] = repeat(values)
    result = pd.DataFrame(payload, columns=MARKET_IMPACT_COLUMNS)
    result.attrs.update(context.attrs)
    return result
