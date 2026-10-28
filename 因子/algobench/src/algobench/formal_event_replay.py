"""Shared prestate/lifecycle replay with an exact legacy shadow gate."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
import time
from typing import Mapping, Sequence

import pandas as pd

from .event_prestate import build_event_prestate
from .event_windows import EventWindows
from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions
from .formal_lifecycle import (
    begin_formal_lifecycle_replay,
    build_formal_lifecycle,
)


EVENT_REPLAY_MODES = ("legacy", "shadow", "fused")


@dataclass(frozen=True)
class FormalEventReplayResult:
    event_prestate: pd.DataFrame
    lifecycle: pd.DataFrame
    phase_seconds: Mapping[str, float]
    factor_window_id: str = "open1h_v1"
    factor_window_token: str = "win_0930_1030"
    factor_window_spec_hash: str = ""


def build_formal_event_replay(
    windows: EventWindows,
    *,
    mode: str = "legacy",
    top_n: int = 5,
    trade_lookback_ms: int = 1000,
    projected_columns: Sequence[str] | None = None,
    emitted_event_legs: Sequence[str] | None = None,
    _column_hashes: dict | None = None,
    _lifecycle_column_hashes: dict | None = None,
    _replay_plan_consumer=None,
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    replay_plan: object | None = None,
    capture_post: bool = False,
) -> FormalEventReplayResult:
    """Build both schemas, optionally comparing fused output to legacy."""

    replay_kwargs = dict(replay_options=replay_options, replay_plan=replay_plan, capture_post=capture_post)
    if _replay_plan_consumer is not None:
        replay_kwargs['_replay_plan_consumer'] = _replay_plan_consumer
    selected = str(mode)
    if selected not in EVENT_REPLAY_MODES:
        raise ValueError(
            f"event replay mode must be one of {EVENT_REPLAY_MODES}, got {mode!r}"
        )
    if selected == "legacy":
        return _build_legacy(
            windows,
            top_n=top_n,
            trade_lookback_ms=trade_lookback_ms,
            projected_columns=projected_columns,
            emitted_event_legs=emitted_event_legs,
            **replay_kwargs,
        )
    if selected == "fused":
        return _build_fused(
            windows,
            top_n=top_n,
            trade_lookback_ms=trade_lookback_ms,
            projected_columns=projected_columns,
            emitted_event_legs=emitted_event_legs,
            _column_hashes=_column_hashes,
            _lifecycle_column_hashes=_lifecycle_column_hashes,
            **replay_kwargs,
        )

    legacy_started = time.perf_counter()
    legacy = _build_legacy(
        windows,
        top_n=top_n,
        trade_lookback_ms=trade_lookback_ms,
        projected_columns=projected_columns,
        emitted_event_legs=emitted_event_legs,
        **replay_kwargs,
    )
    legacy_seconds = time.perf_counter() - legacy_started
    fused_started = time.perf_counter()
    fused = _build_fused(
        windows,
        top_n=top_n,
        trade_lookback_ms=trade_lookback_ms,
        projected_columns=projected_columns,
        emitted_event_legs=emitted_event_legs,
        _column_hashes=_column_hashes,
        _lifecycle_column_hashes=_lifecycle_column_hashes,
        **replay_kwargs,
    )
    fused_seconds = time.perf_counter() - fused_started
    _assert_exact("event_prestate", legacy.event_prestate, fused.event_prestate)
    _assert_exact("lifecycle", legacy.lifecycle, fused.lifecycle)
    return FormalEventReplayResult(
        event_prestate=fused.event_prestate,
        lifecycle=fused.lifecycle,
        phase_seconds=MappingProxyType(
            {
                **dict(fused.phase_seconds),
                "event_replay_shadow_legacy": float(legacy_seconds),
                "event_replay_shadow_fused": float(fused_seconds),
            }
        ),
        factor_window_id=windows.window_spec.window_id,
        factor_window_token=windows.window_spec.output_token,
        factor_window_spec_hash=windows.window_spec.spec_hash,
    )


def _build_legacy(
    windows: EventWindows,
    *,
    top_n: int,
    trade_lookback_ms: int,
    projected_columns: Sequence[str] | None,
    emitted_event_legs: Sequence[str] | None,
    **replay_kwargs,
) -> FormalEventReplayResult:
    started = time.perf_counter()
    prestate = build_event_prestate(
        windows,
        top_n=top_n,
        trade_lookback_ms=trade_lookback_ms,
        accelerated=False,
        projected_columns=projected_columns,
        emitted_event_legs=emitted_event_legs,
        **replay_kwargs,
    )
    prestate_seconds = time.perf_counter() - started
    started = time.perf_counter()
    lifecycle = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=False)
    lifecycle_seconds = time.perf_counter() - started
    return FormalEventReplayResult(
        event_prestate=prestate,
        lifecycle=lifecycle,
        phase_seconds=MappingProxyType(
            {
                "event_prestate_build": float(prestate_seconds),
                "lifecycle_build": float(lifecycle_seconds),
                "event_replay_total": float(
                    prestate_seconds + lifecycle_seconds
                ),
            }
        ),
        factor_window_id=windows.window_spec.window_id,
        factor_window_token=windows.window_spec.output_token,
        factor_window_spec_hash=windows.window_spec.spec_hash,
    )


def _build_fused(
    windows: EventWindows,
    *,
    top_n: int,
    trade_lookback_ms: int,
    projected_columns: Sequence[str] | None,
    emitted_event_legs: Sequence[str] | None,
    _column_hashes: dict | None = None,
    _lifecycle_column_hashes: dict | None = None,
    **replay_kwargs,
) -> FormalEventReplayResult:
    if windows.context_events.empty and windows.evidence_events.empty:
        return _build_legacy(
            windows,
            top_n=top_n,
            trade_lookback_ms=trade_lookback_ms,
            projected_columns=projected_columns,
            emitted_event_legs=emitted_event_legs,
            **replay_kwargs,
        )
    from .event_prestate_accel import acceleration_available

    if acceleration_available():
        started = time.perf_counter()
        prestate = build_event_prestate(
            windows,
            top_n=top_n,
            trade_lookback_ms=trade_lookback_ms,
            projected_columns=projected_columns,
            emitted_event_legs=emitted_event_legs,
            _column_hashes=_column_hashes,
            **replay_kwargs,
        )
        prestate_seconds = time.perf_counter() - started
        started = time.perf_counter()
        lifecycle = build_formal_lifecycle(windows, event_prestate=prestate,
            _column_hashes=_lifecycle_column_hashes)
        lifecycle_seconds = time.perf_counter() - started
        return FormalEventReplayResult(
            event_prestate=prestate,
            lifecycle=lifecycle,
            phase_seconds=MappingProxyType(
                {
                    "event_prestate_build": float(prestate_seconds),
                    "lifecycle_build": float(lifecycle_seconds),
                    "event_replay_total": float(
                        prestate_seconds + lifecycle_seconds
                    ),
                }
            ),
            factor_window_id=windows.window_spec.window_id,
            factor_window_token=windows.window_spec.output_token,
            factor_window_spec_hash=windows.window_spec.spec_hash,
        )
    if replay_kwargs.get('replay_options', DEFAULT_REPLAY_OPTIONS).cancel_classification == 'szse-observable-immediate-residual-v1':
        return _build_legacy(windows, top_n=top_n, trade_lookback_ms=trade_lookback_ms,
            projected_columns=projected_columns, emitted_event_legs=emitted_event_legs, **replay_kwargs)
    started = time.perf_counter()
    lifecycle_replay = begin_formal_lifecycle_replay(windows)
    prestate = build_event_prestate(
        windows,
        top_n=top_n,
        trade_lookback_ms=trade_lookback_ms,
        lifecycle_replay=lifecycle_replay,
        projected_columns=projected_columns,
        emitted_event_legs=emitted_event_legs,
        **replay_kwargs,
    )
    lifecycle = lifecycle_replay.finish()
    total_seconds = time.perf_counter() - started
    lifecycle_seconds = float(lifecycle_replay.elapsed_seconds)
    return FormalEventReplayResult(
        event_prestate=prestate,
        lifecycle=lifecycle,
        phase_seconds=MappingProxyType(
            {
                "event_prestate_build": float(
                    max(total_seconds - lifecycle_seconds, 0.0)
                ),
                "lifecycle_build": lifecycle_seconds,
                "event_replay_total": float(total_seconds),
            }
        ),
        factor_window_id=windows.window_spec.window_id,
        factor_window_token=windows.window_spec.output_token,
        factor_window_spec_hash=windows.window_spec.spec_hash,
    )


def _assert_exact(name: str, expected: pd.DataFrame, actual: pd.DataFrame) -> None:
    try:
        pd.testing.assert_frame_equal(
            expected,
            actual,
            check_exact=True,
            check_dtype=True,
            check_like=False,
        )
    except AssertionError as exc:
        raise RuntimeError(f"{name} fused replay differs from legacy: {exc}") from exc
    expected_attrs = {k: v for k, v in expected.attrs.items() if k != "szse_replay_accelerated"}
    actual_attrs = {k: v for k, v in actual.attrs.items() if k != "szse_replay_accelerated"}
    if expected_attrs != actual_attrs:
        raise RuntimeError(
            f"{name} fused replay attrs differ from legacy: "
            f"expected={expected.attrs!r} actual={actual.attrs!r}"
        )
