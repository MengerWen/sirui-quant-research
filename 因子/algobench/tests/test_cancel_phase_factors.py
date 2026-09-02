from __future__ import annotations

import math
from datetime import time

import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_factors import (
    CancelPhaseEventTable,
    build_cancel_phase_event_table,
    cancel_phase_kernel,
    compute_cancel_phase_bank,
)
from algobench.cancel_phase_registry import (
    expand_cancel_phase_specs,
    render_cancel_phase_column,
)
from algobench.formal_evaluation_specs import FactorWindowSpec


TICK_NS = 10_000_000
WINDOW = FactorWindowSpec(
    window_id="open5m_v1",
    market="SZSE",
    output_token="win_0930_0935",
    evidence_start=time(9, 30),
    evidence_end_exclusive=time(9, 35),
    preopen_context="include",
    spec_hash="test_open5m_window",
)


def _score_map(
    lag_ms: list[int],
    order_index: list[int],
    *,
    all_order_count: int,
    order_block_size: int = 256,
) -> dict[str, float]:
    values = compute_cancel_phase_bank(
        lag_ns=np.asarray(lag_ms, dtype=np.int64) * 1_000_000,
        order_index=np.asarray(order_index, dtype=np.int64),
        all_order_count=all_order_count,
        order_block_size=order_block_size,
    )
    specs = expand_cancel_phase_specs()
    assert values.shape == (24,)
    assert values.dtype == np.float64
    return {
        render_cancel_phase_column(spec): float(value)
        for spec, value in zip(specs, values, strict=True)
    }


@pytest.mark.parametrize(
    ("period_ms", "bins", "g20", "g50", "gsharp"),
    [
        (500, 50, 8.9735570060, 2.9894228040, 5.9841342020),
        (1000, 100, 18.9471140131, 6.9788456080, 11.9682684051),
    ],
)
def test_cancel_phase_kernel_matches_the_frozen_fourier_contract(
    period_ms: int,
    bins: int,
    g20: float,
    g50: float,
    gsharp: float,
) -> None:
    kernel = cancel_phase_kernel(period_ms)

    assert kernel.bins == bins
    assert kernel.multiplicity[:-1].tolist() == [2.0] * (bins // 2 - 1)
    assert kernel.multiplicity[-1] == 1.0
    assert np.all(kernel.sharp > 0.0)
    assert kernel.g20 == pytest.approx(g20, abs=5e-11)
    assert kernel.g50 == pytest.approx(g50, abs=5e-11)
    assert kernel.gsharp == pytest.approx(gsharp, abs=5e-11)
    assert kernel.gsharp == pytest.approx(kernel.g20 - kernel.g50, abs=1e-13)


def _pair_oracle(
    lag_ms: list[int],
    *,
    period_ms: int,
    kernel_name: str,
    keep_pair,
) -> float:
    kernel = cancel_phase_kernel(period_ms)
    phases = (np.asarray(lag_ms, dtype=np.int64) // 10) % kernel.bins
    frequencies = np.arange(1, kernel.bins // 2 + 1, dtype=np.float64)
    weights = {
        "heat_20ms": kernel.heat20,
        "heat_50ms": kernel.heat50,
        "sharp_20_50ms": kernel.sharp,
    }[kernel_name]
    normalizer = {
        "heat_20ms": kernel.g20,
        "heat_50ms": kernel.g50,
        "sharp_20_50ms": kernel.gsharp,
    }[kernel_name]
    contributions: list[float] = []
    for left in range(len(phases)):
        for right in range(len(phases)):
            if left == right or not keep_pair(left, right):
                continue
            delta = int(phases[left] - phases[right])
            contributions.append(
                float(
                    np.sum(
                        kernel.multiplicity
                        * weights
                        * np.cos(2.0 * np.pi * frequencies * delta / kernel.bins)
                    )
                    / normalizer
                )
            )
    return math.nan if not contributions else float(np.mean(contributions))


def test_fft_statistics_match_independent_event_cycle_and_order_pair_oracles() -> None:
    lag_ms = [1010, 1270, 1510, 2260, 2780]
    orders = [0, 0, 1, 2, 2]
    scores = _score_map(lag_ms, orders, all_order_count=7)
    cycles = np.asarray(lag_ms) // 500

    cke_name = "cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935"
    ccc_name = "cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935"
    xorder_name = "cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935"
    sharp_name = "cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935"
    sharp_xorder_name = "cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935"

    assert scores[cke_name] == pytest.approx(
        _pair_oracle(
            lag_ms,
            period_ms=500,
            kernel_name="heat_20ms",
            keep_pair=lambda _left, _right: True,
        ),
        abs=1e-12,
    )
    assert scores[ccc_name] == pytest.approx(
        _pair_oracle(
            lag_ms,
            period_ms=500,
            kernel_name="heat_20ms",
            keep_pair=lambda left, right: cycles[left] != cycles[right],
        ),
        abs=1e-12,
    )
    assert scores[xorder_name] == pytest.approx(
        _pair_oracle(
            lag_ms,
            period_ms=500,
            kernel_name="heat_20ms",
            keep_pair=lambda left, right: orders[left] != orders[right],
        ),
        abs=1e-12,
    )
    assert scores[sharp_name] == pytest.approx(
        _pair_oracle(
            lag_ms,
            period_ms=500,
            kernel_name="sharp_20_50ms",
            keep_pair=lambda _left, _right: True,
        ),
        abs=1e-12,
    )
    assert scores[sharp_xorder_name] == pytest.approx(
        _pair_oracle(
            lag_ms,
            period_ms=500,
            kernel_name="sharp_20_50ms",
            keep_pair=lambda left, right: orders[left] != orders[right],
        ),
        abs=1e-12,
    )


def test_same_phase_events_have_unit_heat_and_sharp_energy() -> None:
    scores = _score_map([1000, 2000], [0, 1], all_order_count=2)

    for name, value in scores.items():
        if name.startswith("cph01_") or name.startswith("cph05_") or name.startswith("cph06_") or name.startswith("cph07_"):
            assert value == pytest.approx(1.0, abs=1e-12)


def test_degenerate_pair_cycle_order_and_cross_fit_support_produce_nan() -> None:
    scores = _score_map([1010], [0], all_order_count=1)

    assert all(math.isnan(value) for value in scores.values())


@pytest.mark.parametrize(
    ("lag_ms", "orders", "message"),
    [
        ([1005, 1500], [0, 1], "10ms grid"),
        ([999, 1500], [0, 1], "age band"),
        ([1000, 10_000], [0, 1], "age band"),
    ],
)
def test_cancel_phase_bank_rejects_off_contract_lags(
    lag_ms: list[int],
    orders: list[int],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _score_map(lag_ms, orders, all_order_count=2)


def _score(
    scores: dict[str, float],
    family_prefix: str,
    period_ms: int,
    kernel: str,
) -> float:
    matches = [
        value
        for name, value in scores.items()
        if name.startswith(family_prefix)
        and f"__period_{period_ms}ms__" in name
        and f"__kernel_{kernel}__" in name
    ]
    assert len(matches) == 1
    return matches[0]


def test_cftv_uses_actual_cycle_parity_and_is_symmetric_between_halves() -> None:
    shared_template = [1010, 1110, 1510, 1610, 2010, 2110, 2510, 2610]
    shifted_parity = [value + 500 for value in shared_template]
    scores = _score_map(shared_template, list(range(8)), all_order_count=8)
    shifted = _score_map(shifted_parity, list(range(8)), all_order_count=8)

    for kernel in ("heat_20ms", "heat_50ms"):
        original = _score(scores, "cph03_", 500, kernel)
        swapped = _score(shifted, "cph03_", 500, kernel)
        assert original > 0.0
        assert swapped == pytest.approx(original, abs=1e-12)

    one_sided_template = [1010] * 8 + [1510, 1560, 1610, 1660, 1710, 1760, 1810, 1860]
    one_sided = _score_map(
        one_sided_template,
        list(range(len(one_sided_template))),
        all_order_count=len(one_sided_template),
    )
    assert _score(one_sided, "cph03_", 500, "heat_20ms") < _score(
        scores, "cph03_", 500, "heat_20ms"
    )


def test_attention_and_sharp_scores_satisfy_the_frozen_identities() -> None:
    lag_ms = [1010, 1270, 1510, 2260, 2780]
    scores = _score_map(lag_ms, [0, 0, 1, 2, 2], all_order_count=7)
    event_count = len(lag_ms)

    for period_ms in (500, 1000):
        kernel = cancel_phase_kernel(period_ms)
        cke20 = _score(scores, "cph01_", period_ms, "heat_20ms")
        cke50 = _score(scores, "cph01_", period_ms, "heat_50ms")
        sharp = _score(scores, "cph06_", period_ms, "sharp_20_50ms")
        assert _score(scores, "cph04_", period_ms, "heat_20ms") == pytest.approx(
            cke20 * event_count * (event_count - 1) / 7**2,
            abs=1e-12,
        )
        assert sharp == pytest.approx(
            (kernel.g20 * cke20 - kernel.g50 * cke50) / kernel.gsharp,
            abs=1e-12,
        )
        assert sharp != pytest.approx(cke20 - cke50, abs=1e-6)


def test_all_seven_families_are_invariant_to_circular_phase_translation() -> None:
    lag_ms = [1110, 1210, 1610, 1710, 2110, 2210, 2610, 2710]
    orders = list(range(len(lag_ms)))
    original = _score_map(lag_ms, orders, all_order_count=len(orders))
    translated = _score_map(
        [value + 30 for value in lag_ms],
        orders,
        all_order_count=len(orders),
    )

    assert tuple(translated) == tuple(original)
    assert np.asarray(tuple(translated.values())) == pytest.approx(
        np.asarray(tuple(original.values())), abs=1e-12, nan_ok=True
    )


def test_uniform_phase_simulation_is_zero_mean_without_clipping() -> None:
    random = np.random.default_rng(20260901)
    repetitions: list[np.ndarray] = []
    for _ in range(200):
        ticks = random.integers(100, 1000, size=80, dtype=np.int64)
        repetitions.append(
            compute_cancel_phase_bank(
                lag_ns=ticks * TICK_NS,
                order_index=np.arange(80, dtype=np.int64),
                all_order_count=80,
            )
        )
    matrix = np.asarray(repetitions)

    assert np.nanmax(np.abs(np.nanmean(matrix, axis=0))) < 0.01
    assert np.any(matrix < 0.0)


def test_finite_sample_negative_values_are_preserved() -> None:
    scores = _score_map([1000, 1250], [0, 1], all_order_count=2)

    assert _score(scores, "cph01_", 500, "heat_20ms") < 0.0
    assert _score(scores, "cph01_", 500, "heat_50ms") < 0.0
    assert _score(scores, "cph06_", 500, "sharp_20_50ms") < 0.0


def test_single_cycle_burst_does_not_create_cross_cycle_evidence() -> None:
    burst = [1010] * 40
    background = [
        cycle * 500 + phase * 10
        for cycle in range(3, 10)
        for phase in range(50)
    ]
    lag_ms = [*burst, *background]
    scores = _score_map(
        lag_ms, list(range(len(lag_ms))), all_order_count=len(lag_ms)
    )

    cke = _score(scores, "cph01_", 500, "heat_20ms")
    ccc = _score(scores, "cph02_", 500, "heat_20ms")
    assert cke > 0.0
    assert abs(ccc) < 0.01
    assert cke > ccc


@pytest.mark.parametrize("peak_count", [1, 2, 3, 5, 7])
def test_equal_k_peak_templates_match_the_cross_cycle_pair_oracle(
    peak_count: int,
) -> None:
    phase_ticks = np.rint(
        np.arange(peak_count, dtype=np.float64) * 50.0 / peak_count
    ).astype(np.int64)
    lag_ms = [
        cycle * 500 + int(phase) * 10
        for cycle in range(2, 10)
        for phase in phase_ticks
    ]
    cycles = np.asarray(lag_ms) // 500
    scores = _score_map(
        lag_ms, list(range(len(lag_ms))), all_order_count=len(lag_ms)
    )

    assert _score(scores, "cph02_", 500, "heat_20ms") == pytest.approx(
        _pair_oracle(
            lag_ms,
            period_ms=500,
            kernel_name="heat_20ms",
            keep_pair=lambda left, right: cycles[left] != cycles[right],
        ),
        abs=1e-12,
    )


def test_random_whole_cycle_rotations_remove_cross_cycle_coherence() -> None:
    random = np.random.default_rng(20260902)
    values: list[float] = []
    for _ in range(200):
        phase_ticks = random.integers(0, 50, size=8)
        lag_ms = [
            cycle * 500 + int(phase) * 10
            for cycle, phase in zip(range(2, 10), phase_ticks, strict=True)
            for _ in range(4)
        ]
        scores = _score_map(
            lag_ms, list(range(len(lag_ms))), all_order_count=len(lag_ms)
        )
        values.append(_score(scores, "cph02_", 500, "heat_20ms"))

    assert abs(float(np.mean(values))) < 0.02


def test_fixed_total_mass_dilutes_as_equal_peak_count_grows() -> None:
    event_count = 60
    energies: list[float] = []
    for peak_count in range(1, 11):
        peak_ticks = np.rint(
            np.arange(peak_count, dtype=np.float64) * 50.0 / peak_count
        ).astype(np.int64)
        phase_ticks = np.resize(peak_ticks, event_count)
        lag_ms = (1000 + phase_ticks * 10).tolist()
        scores = _score_map(
            lag_ms,
            list(range(event_count)),
            all_order_count=event_count,
        )
        energy = _score(scores, "cph01_", 500, "heat_20ms")
        assert energy == pytest.approx(
            _pair_oracle(
                lag_ms,
                period_ms=500,
                kernel_name="heat_20ms",
                keep_pair=lambda _left, _right: True,
            ),
            abs=1e-12,
        )
        energies.append(energy)

    assert energies[0] == pytest.approx(1.0)
    assert energies[-1] < 0.05
    assert float(np.mean(energies[5:])) < float(np.mean(energies[:5]))


def test_repeated_multimodal_template_is_positive_across_cycles() -> None:
    lag_ms = [1010, 1020, 1510, 1520, 2010, 2020, 2510, 2520, 3010, 3020, 3510, 3520]
    scores = _score_map(lag_ms, list(range(len(lag_ms))), all_order_count=len(lag_ms))

    for family in ("cph01_", "cph02_", "cph03_"):
        assert _score(scores, family, 500, "heat_20ms") > 0.4


def test_single_order_message_splitting_has_no_cross_order_value() -> None:
    lag_ms = [1010, 1010, 1510, 1510]
    scores = _score_map(lag_ms, [0, 0, 0, 0], all_order_count=1)

    assert _score(scores, "cph01_", 500, "heat_20ms") == pytest.approx(1.0)
    assert _score(scores, "cph06_", 500, "sharp_20_50ms") == pytest.approx(1.0)
    assert math.isnan(_score(scores, "cph05_", 500, "heat_20ms"))
    assert math.isnan(_score(scores, "cph07_", 500, "sharp_20_50ms"))


def test_narrow_peak_has_more_sharp_energy_than_a_broad_envelope() -> None:
    centers = [1100 + 500 * index for index in range(17)]
    narrow = [value + (index % 3 - 1) * 10 for index, value in enumerate(centers)]
    broad = [value + (index % 9 - 4) * 20 for index, value in enumerate(centers)]
    orders = list(range(len(centers)))
    narrow_scores = _score_map(narrow, orders, all_order_count=len(orders))
    broad_scores = _score_map(broad, orders, all_order_count=len(orders))

    assert _score(narrow_scores, "cph06_", 500, "sharp_20_50ms") > _score(
        broad_scores, "cph06_", 500, "sharp_20_50ms"
    )


def _lifecycle_row(
    channel_no: int,
    order_id: int,
    submit: str,
    *,
    eligible: bool = True,
    observable: bool = True,
) -> dict[str, object]:
    return {
        "channel_no": channel_no,
        "order_id": order_id,
        "submit_ts": pd.Timestamp(submit),
        "count_eligible_pre": eligible,
        "conservation_ok": observable,
        "ref_complete": observable,
        "anomaly_reasons": [] if observable else ["synthetic_invalid"],
        "observable_for_lifecycle": observable,
    }


def test_event_table_extracts_each_eligible_message_once_with_composite_keys() -> None:
    lifecycle = pd.DataFrame(
        [
            _lifecycle_row(1, 7, "2026-09-01 09:30:01"),
            _lifecycle_row(2, 7, "2026-09-01 09:30:02"),
            _lifecycle_row(1, 8, "2026-09-01 09:30:03", eligible=False),
            _lifecycle_row(1, 9, "2026-09-01 09:30:04", observable=False),
            _lifecycle_row(1, 10, "2026-09-01 09:29:59"),
            _lifecycle_row(1, 11, "2026-09-01 09:34:59"),
        ]
    )
    cancel_rows = pd.DataFrame(
        {
            "channel_no": [2, 1, 1, 1, 1, 1, 1],
            "order_id": [7, 7, 7, 8, 9, 10, 11],
            "etype": ["cancel"] * 7,
            "ts": pd.to_datetime(
                [
                    "2026-09-01 09:30:03",
                    "2026-09-01 09:30:02",
                    "2026-09-01 09:30:02.500",
                    "2026-09-01 09:30:04",
                    "2026-09-01 09:30:05",
                    "2026-09-01 09:30:01",
                    "2026-09-01 09:35:00",
                ],
                format="mixed",
            ),
        }
    )

    table = build_cancel_phase_event_table(
        lifecycle, cancel_rows, window_spec=WINDOW
    )

    assert isinstance(table, CancelPhaseEventTable)
    assert table.all_order_count == 3
    assert table.lag_ns.tolist() == [1_000_000_000, 1_000_000_000, 1_500_000_000]
    assert table.order_index.tolist() == [0, 1, 1]
    assert table.phase_bins(500).tolist() == [0, 0, 0]
    assert table.cycle_indices(500).tolist() == [2, 2, 3]
    for array in (
        table.lag_ns,
        table.order_index,
        table.phase_bins(500),
        table.cycle_indices(500),
    ):
        assert array.dtype == np.int64
        assert array.flags.c_contiguous
        assert not array.flags.writeable


def test_event_table_fails_closed_for_off_grid_or_inconsistent_lifecycle() -> None:
    lifecycle = pd.DataFrame(
        [_lifecycle_row(1, 7, "2026-09-01 09:30:01")]
    )
    off_grid = pd.DataFrame(
        {
            "channel_no": [1],
            "order_id": [7],
            "etype": ["cancel"],
            "ts": [pd.Timestamp("2026-09-01 09:30:02.005")],
        }
    )

    with pytest.raises(ValueError, match="10ms grid"):
        build_cancel_phase_event_table(
            lifecycle, off_grid, window_spec=WINDOW
        )

    inconsistent = lifecycle.copy()
    inconsistent.loc[0, "anomaly_reasons"] = ["quantity_error"]
    with pytest.raises(ValueError, match="lifecycle contract"):
        build_cancel_phase_event_table(
            inconsistent, off_grid.iloc[0:0], window_spec=WINDOW
        )


def test_event_table_rejects_missing_timestamps_and_off_grid_lags_outside_age_band() -> None:
    lifecycle = pd.DataFrame(
        [_lifecycle_row(1, 7, "2026-09-01 09:30:01")]
    )
    missing = pd.DataFrame(
        {
            "channel_no": [1],
            "order_id": [7],
            "etype": ["cancel"],
            "ts": [pd.NaT],
        }
    )
    with pytest.raises(ValueError, match="missing timestamps"):
        build_cancel_phase_event_table(
            lifecycle, missing, window_spec=WINDOW
        )

    off_grid_outside_age = missing.copy()
    off_grid_outside_age["ts"] = [
        pd.Timestamp("2026-09-01 09:30:01.505")
    ]
    with pytest.raises(ValueError, match="10ms grid"):
        build_cancel_phase_event_table(
            lifecycle, off_grid_outside_age, window_spec=WINDOW
        )


def test_bank_reuses_kernel_cycle_spectra_and_bounds_order_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_rfft = np.fft.rfft
    rfft_shapes: list[tuple[int, ...]] = []

    def recording_rfft(values, *args, **kwargs):
        rfft_shapes.append(np.asarray(values).shape)
        return original_rfft(values, *args, **kwargs)

    monkeypatch.setattr(np.fft, "rfft", recording_rfft)
    event_count = 137
    lag_ticks = 100 + (np.arange(event_count, dtype=np.int64) * 37) % 900
    order_index = np.arange(event_count, dtype=np.int64)
    block_size = 7

    first = compute_cancel_phase_bank(
        lag_ns=lag_ticks * TICK_NS,
        order_index=order_index,
        all_order_count=event_count,
        order_block_size=block_size,
    )
    second = compute_cancel_phase_bank(
        lag_ns=lag_ticks * TICK_NS,
        order_index=order_index,
        all_order_count=event_count,
        order_block_size=31,
    )

    assert cancel_phase_kernel(500) is cancel_phase_kernel(500)
    assert cancel_phase_kernel(1000) is cancel_phase_kernel(1000)
    np.testing.assert_allclose(first, second, rtol=1e-14, atol=1e-14, equal_nan=True)
    two_dimensional = [shape for shape in rfft_shapes if len(shape) == 2]
    for bins in (50, 100):
        matching = [shape for shape in two_dimensional if shape[1] == bins]
        # 每次 bank 调用各有一个 cycle×phase FFT；其余均为 order block。
        assert matching[0][0] <= 18
        second_cycle = next(
            index
            for index, shape in enumerate(matching[1:], start=1)
            if shape[0] > block_size
        )
        assert all(shape[0] <= block_size for shape in matching[1:second_cycle])
        assert all(shape[0] <= 31 for shape in matching[second_cycle + 1 :])
    assert sum(len(shape) == 1 for shape in rfft_shapes) == 16
