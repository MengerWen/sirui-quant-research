"""Input, label and preprocessing tests for the 330-factor Open5m study."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_contract import (
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)
from algobench.ml.open5m_330_data import (
    old_bank_raw_column_count,
    build_feature_plan,
    build_input_manifest,
    dataset_cache_key,
    file_signature,
    join_day_panel,
    materialize_day,
    plan_old_bank_columns,
    read_hot_day,
)


@pytest.fixture(scope="module")
def contract():
    return load_open5m_330_contract(DEFAULT_CONFIG_PATH)


# --------------------------------------------------------------------------
# Synthetic source schemas that reproduce the sealed upstream naming.
# --------------------------------------------------------------------------

def _old_bank_columns() -> list[str]:
    """288 sealed columns: 142 buy, 142 sell, 4 diagnostics."""

    excluded_both = ["f87", "f88", "f89", "f90", "f93", "f94", "f95", "f129", "f130", "f135"]
    single = {"f110": "sell", "f111": "buy", "f112": "sell", "f113": "buy",
              "f114": "sell", "f115": "buy"}
    tokens: list[str] = []
    index = 1
    while len(tokens) < 142:
        token = f"f{index:02d}"
        if token not in {"f22", "f23", "f24", "f25"}:
            tokens.append(token)
        index += 1
    for token in excluded_both + list(single):
        if token not in tokens:
            tokens.append(token)
    tokens = list(dict.fromkeys(tokens))[:142]
    for token in excluded_both + list(single):
        if token not in tokens:
            tokens[-1] = token
    columns: list[str] = []
    for token in tokens:
        for side in ("buy", "sell"):
            columns.append(f"{token}_name__side_{side}__den_all_orders__win_0930_0935")
    for token in ("f22", "f23", "f24", "f25"):
        columns.append(f"{token}_name__status_diagnostic__den_all_orders__win_0930_0935")
    assert len(columns) == 288
    return columns


def _cancel_phase_columns() -> list[str]:
    return [f"cph{index:02d}_cancel_phase__win_0930_0935" for index in range(1, 25)]


def _depth_match_columns() -> list[str]:
    return [
        f"dm{index:02d}_metric_{side}"
        for index in range(1, 13) for side in ("buy", "sell")
    ]


def _frame(columns: list[str], codes: list[str], seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    data = {"trade_date": [date(2024, 1, 2)] * len(codes), "stock_code": codes}
    for offset, column in enumerate(columns):
        data[column] = rng.normal(size=len(codes)) + offset * 0.001
    return pd.DataFrame(data)


@pytest.fixture(scope="module")
def source_columns():
    return {
        "old_factor_bank": _old_bank_columns(),
        "cancel_phase_buy": _cancel_phase_columns(),
        "cancel_phase_sell": _cancel_phase_columns(),
        "depth_match": _depth_match_columns(),
    }


@pytest.fixture(scope="module")
def feature_plan(contract, source_columns):
    return build_feature_plan(contract, source_columns)


# --------------------------------------------------------------------------
# Task 4: source audit, key alignment and cache identity
# --------------------------------------------------------------------------

def test_exclusion_table_reduces_288_columns_to_258(contract, source_columns) -> None:
    assert old_bank_raw_column_count(contract) == 288
    assert len(source_columns["old_factor_bank"]) == 288
    kept, dropped = plan_old_bank_columns(contract, source_columns["old_factor_bank"])
    assert len(kept) == 258
    assert len(dropped) == 30
    reasons = {row["reason"] for row in dropped}
    assert reasons == {"both_directions", "single_direction", "diagnostic"}
    assert sum(row["reason"] == "both_directions" for row in dropped) == 20
    assert sum(row["reason"] == "single_direction" for row in dropped) == 6
    assert sum(row["reason"] == "diagnostic" for row in dropped) == 4
    kept_tokens = {item.factor_token for item in kept}
    assert "f96" in kept_tokens and "f97" in kept_tokens
    assert not kept_tokens & {"f87", "f129", "f22"}
    # One-sided removals keep the surviving direction.
    survivors = {
        (item.factor_token, item.direction) for item in kept
        if item.factor_token in {"f110", "f111"}
    }
    assert survivors == {("f110", "buy"), ("f111", "sell")}


def test_feature_plan_is_exactly_330_columns(feature_plan) -> None:
    assert len(feature_plan.columns) == 330
    assert len(set(feature_plan.model_columns)) == 330
    counts = {}
    for item in feature_plan.columns:
        counts[item.source_id] = counts.get(item.source_id, 0) + 1
    assert counts == {
        "old_factor_bank": 258, "cancel_phase_buy": 24,
        "cancel_phase_sell": 24, "depth_match": 24,
    }


def test_direction_namespace_prevents_buy_sell_collisions(feature_plan) -> None:
    buy = {item.model_column for item in feature_plan.by_source("cancel_phase_buy")}
    sell = {item.model_column for item in feature_plan.by_source("cancel_phase_sell")}
    assert not buy & sell
    assert all(name.startswith("buy__") for name in buy)
    assert all(name.startswith("sell__") for name in sell)
    # The depth-match source already carries its direction in the column name.
    depth = {item.model_column for item in feature_plan.by_source("depth_match")}
    assert all(not name.startswith(("buy__", "sell__")) for name in depth)


def test_feature_plan_rejects_a_wrong_column_count(contract, source_columns) -> None:
    broken = dict(source_columns)
    broken["old_factor_bank"] = source_columns["old_factor_bank"][:-2]
    with pytest.raises(ContractError):
        build_feature_plan(contract, broken)
    broken = dict(source_columns)
    broken["depth_match"] = source_columns["depth_match"][:-1]
    with pytest.raises(ContractError):
        build_feature_plan(contract, broken)


def test_feature_plan_rejects_unknown_sources(contract, source_columns) -> None:
    broken = dict(source_columns)
    broken["surprise_source"] = ["x"]
    with pytest.raises(ContractError):
        build_feature_plan(contract, broken)


def test_feature_plan_column_order_is_stable(contract, source_columns) -> None:
    first = build_feature_plan(contract, source_columns).model_columns
    second = build_feature_plan(contract, dict(source_columns)).model_columns
    assert first == second


def test_join_requires_one_to_one_keys(contract, feature_plan, source_columns) -> None:
    codes = [f"{index:06d}.SZ" for index in range(20)]
    frames = {
        source_id: _frame(columns, codes, seed)
        for seed, (source_id, columns) in enumerate(source_columns.items())
    }
    panel = join_day_panel(feature_plan, frames, trade_date=date(2024, 1, 2))
    assert len(panel) == 20
    assert list(panel.columns)[:2] == ["trade_date", "stock_code"]
    assert len(panel.columns) == 332

    duplicated = dict(frames)
    duplicated["depth_match"] = pd.concat(
        [frames["depth_match"], frames["depth_match"].iloc[:1]], ignore_index=True,
    )
    with pytest.raises(ContractError):
        join_day_panel(feature_plan, duplicated, trade_date=date(2024, 1, 2))


def test_join_preserves_legal_nan(contract, feature_plan, source_columns) -> None:
    codes = [f"{index:06d}.SZ" for index in range(10)]
    frames = {
        source_id: _frame(columns, codes, seed)
        for seed, (source_id, columns) in enumerate(source_columns.items())
    }
    target = source_columns["cancel_phase_buy"][0]
    frames["cancel_phase_buy"].loc[0, target] = np.nan
    panel = join_day_panel(feature_plan, frames, trade_date=date(2024, 1, 2))
    assert panel[f"buy__{target}"].isna().sum() == 1


def test_join_fails_when_a_source_is_missing(feature_plan, source_columns) -> None:
    codes = [f"{index:06d}.SZ" for index in range(5)]
    frames = {
        source_id: _frame(columns, codes, seed)
        for seed, (source_id, columns) in enumerate(source_columns.items())
    }
    frames.pop("depth_match")
    with pytest.raises(ContractError):
        join_day_panel(feature_plan, frames, trade_date=date(2024, 1, 2))


def _write_sources(root: Path, source_columns, trade_dates, codes) -> dict[str, str]:
    overrides = {}
    for seed, (source_id, columns) in enumerate(source_columns.items()):
        folder = root / source_id
        folder.mkdir(parents=True, exist_ok=True)
        for trade_date in trade_dates:
            frame = _frame(columns, codes, seed)
            frame["trade_date"] = [trade_date] * len(codes)
            frame.to_parquet(folder / f"{trade_date.isoformat()}.parquet", index=False)
        overrides[source_id] = str(folder / "{date}.parquet")
    return overrides


def test_input_manifest_records_signatures_and_universes(
    contract, source_columns, tmp_path,
) -> None:
    trade_dates = [date(2024, 1, 2), date(2024, 1, 3)]
    codes = [f"{index:06d}.SZ" for index in range(30)]
    overrides = _write_sources(tmp_path, source_columns, trade_dates, codes)
    result = build_input_manifest(contract, trade_dates, path_overrides=overrides)
    manifest = result["manifest"]
    assert manifest["trade_date_count"] == 2
    assert len(manifest["input_hash"]) == 64
    for day in manifest["days"]:
        assert set(day["sources"]) == set(source_columns)
        assert day["common_universe_size"] == 30
        for row in day["sources"].values():
            assert len(row["sha256"]) == 64
            assert row["row_count"] == 30
    counts = result["daily_universe_counts"]
    assert list(counts["common_universe"]) == [30, 30]
    assert len(result["feature_plan"].columns) == 330


def test_input_hash_changes_when_a_source_file_changes(
    contract, source_columns, tmp_path,
) -> None:
    trade_dates = [date(2024, 1, 2)]
    codes = [f"{index:06d}.SZ" for index in range(12)]
    overrides = _write_sources(tmp_path, source_columns, trade_dates, codes)
    before = build_input_manifest(
        contract, trade_dates, path_overrides=overrides,
    )["manifest"]["input_hash"]
    path = Path(overrides["depth_match"].format(date="2024-01-02"))
    frame = pd.read_parquet(path)
    frame.iloc[0, -1] = float(frame.iloc[0, -1]) + 1.0
    frame.to_parquet(path, index=False)
    after = build_input_manifest(
        contract, trade_dates, path_overrides=overrides,
    )["manifest"]["input_hash"]
    assert before != after


def test_input_manifest_rejects_a_column_order_change(
    contract, source_columns, tmp_path,
) -> None:
    trade_dates = [date(2024, 1, 2), date(2024, 1, 3)]
    codes = [f"{index:06d}.SZ" for index in range(8)]
    overrides = _write_sources(tmp_path, source_columns, trade_dates, codes)
    path = Path(overrides["cancel_phase_buy"].format(date="2024-01-03"))
    frame = pd.read_parquet(path)
    columns = list(frame.columns)
    columns[2], columns[3] = columns[3], columns[2]
    frame[columns].to_parquet(path, index=False)
    with pytest.raises(ContractError):
        build_input_manifest(contract, trade_dates, path_overrides=overrides)


def test_input_manifest_rejects_duplicate_keys(contract, source_columns, tmp_path) -> None:
    trade_dates = [date(2024, 1, 2)]
    codes = [f"{index:06d}.SZ" for index in range(6)]
    overrides = _write_sources(tmp_path, source_columns, trade_dates, codes)
    path = Path(overrides["old_factor_bank"].format(date="2024-01-02"))
    frame = pd.read_parquet(path)
    pd.concat([frame, frame.iloc[:1]], ignore_index=True).to_parquet(path, index=False)
    with pytest.raises(ContractError):
        build_input_manifest(contract, trade_dates, path_overrides=overrides)


def test_input_manifest_rejects_a_missing_day(contract, source_columns, tmp_path) -> None:
    trade_dates = [date(2024, 1, 2), date(2024, 1, 3)]
    codes = [f"{index:06d}.SZ" for index in range(6)]
    overrides = _write_sources(tmp_path, source_columns, trade_dates, codes)
    Path(overrides["depth_match"].format(date="2024-01-03")).unlink()
    with pytest.raises(Exception):
        build_input_manifest(contract, trade_dates, path_overrides=overrides)


def test_materialized_day_is_hidden_until_the_marker_lands(
    contract, feature_plan, source_columns, tmp_path,
) -> None:
    codes = [f"{index:06d}.SZ" for index in range(15)]
    frames = {
        source_id: _frame(columns, codes, seed)
        for seed, (source_id, columns) in enumerate(source_columns.items())
    }
    trade_date = date(2024, 1, 2)
    hot_root = tmp_path / "hot"
    with pytest.raises(ContractError):
        read_hot_day(hot_root, trade_date)
    destination = materialize_day(
        feature_plan, frames, trade_date=trade_date, hot_root=hot_root,
        input_hash="a" * 64, contract_hash=contract.contract_hash(),
    )
    assert (destination / "_COMPLETE.json").is_file()
    panel = read_hot_day(hot_root, trade_date)
    assert len(panel) == 15 and len(panel.columns) == 332
    receipt = json.loads((destination / "_COMPLETE.json").read_text(encoding="utf-8"))
    assert receipt["column_count"] == 330
    # A second call with the same identity is a no-op; a different identity fails.
    materialize_day(
        feature_plan, frames, trade_date=trade_date, hot_root=hot_root,
        input_hash="a" * 64, contract_hash=contract.contract_hash(),
    )
    with pytest.raises(ContractError):
        materialize_day(
            feature_plan, frames, trade_date=trade_date, hot_root=hot_root,
            input_hash="b" * 64, contract_hash=contract.contract_hash(),
        )


def test_dataset_cache_key_covers_max_bin_and_versions() -> None:
    base = dict(
        contract_hash="c" * 64, input_hash="i" * 64, candidate_id="c330-x",
        feature_columns=["a", "b"], row_keys_hash="r", label_hash="l",
        weight_hash="w", group_hash="g", max_bin=255,
        missing_policy="lightgbm_native_nan", lightgbm_version="4.7.0",
    )
    reference = dataset_cache_key(**base)
    assert dataset_cache_key(**base) == reference
    for field, value in (
        ("max_bin", 127), ("lightgbm_version", "4.6.0"), ("group_hash", None),
        ("feature_columns", ["b", "a"]), ("row_keys_hash", "r2"),
        ("label_hash", "l2"), ("weight_hash", "w2"),
        ("missing_policy", "zero_fill"), ("contract_hash", "d" * 64),
    ):
        altered = dict(base)
        altered[field] = value
        assert dataset_cache_key(**altered) != reference


def test_file_signature_reports_a_missing_file(tmp_path) -> None:
    with pytest.raises(ContractError):
        file_signature(tmp_path / "absent.parquet")


# --------------------------------------------------------------------------
# Task 5: labels, tradability and the no-lookahead selection set
# --------------------------------------------------------------------------

from algobench.ml.open5m_330_data import (  # noqa: E402
    assert_daily_label_floor,
    compute_day_labels,
    selection_set,
    tradable_mask,
    window_trades,
    window_vwap,
)

TRADE_DATE = date(2024, 1, 2)


def _trade(code: str, clock: str, price: float, volume: float) -> dict:
    return {
        "stock_code": code,
        "timestamp": pd.Timestamp(f"2024-01-02 {clock}"),
        "price": price,
        "volume": volume,
    }


def _reference(codes, *, limit_up=11.0, limit_down=9.0, halted=None, new_listing=None):
    halted = halted or set()
    new_listing = new_listing or set()
    return pd.DataFrame({
        "stock_code": list(codes),
        "limit_up": [limit_up] * len(codes),
        "limit_down": [limit_down] * len(codes),
        "halted": [code in halted for code in codes],
        "new_listing": [code in new_listing for code in codes],
    })


def test_vwap_windows_are_half_open_on_the_left(contract) -> None:
    trades = pd.DataFrame([
        _trade("A", "09:34:59.999", 1.0, 100),
        _trade("A", "09:35:00.000", 10.0, 100),
        _trade("A", "09:35:59.999", 12.0, 300),
        _trade("A", "09:36:00.000", 99.0, 100),
    ])
    block = window_trades(trades, trade_date=TRADE_DATE, window=contract.label.entry_window)
    assert len(block) == 2
    vwap = window_vwap(block)
    assert vwap["A"] == pytest.approx((10.0 * 100 + 12.0 * 300) / 400)


def test_missing_window_gets_no_substitute_price(contract) -> None:
    trades = pd.DataFrame([
        _trade("A", "09:35:10", 10.0, 100),
        _trade("B", "09:35:10", 10.0, 100),
        _trade("A", "09:45:10", 11.0, 100),
        _trade("B", "09:50:00", 20.0, 100),
    ])
    labels = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=trades,
        reference=_reference(["A", "B"]), common_universe=["A", "B"],
    ).set_index("stock_code")
    assert bool(labels.loc["B", "exit_trade_present"]) is False
    assert pd.isna(labels.loc["B", "exit_vwap"])
    assert pd.isna(labels.loc["B", "raw_return"])
    assert bool(labels.loc["B", "label_valid"]) is False
    assert labels.loc["B", "exclusion_reason"] == "no_exit_trade"
    assert labels.loc["A", "raw_return"] == pytest.approx(11.0 / 10.0 - 1.0)
    assert bool(labels.loc["A", "label_valid"]) is True


def test_full_day_halt_is_excluded_and_new_listing_is_kept(contract) -> None:
    trades = pd.DataFrame([
        _trade("A", "09:35:10", 10.0, 100), _trade("A", "09:45:10", 10.5, 100),
        _trade("N", "09:35:10", 10.0, 100), _trade("N", "09:45:10", 10.5, 100),
    ])
    labels = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=trades,
        reference=_reference(["A", "H", "N"], halted={"H"}, new_listing={"N"}),
        common_universe=["A", "H", "N"],
    ).set_index("stock_code")
    assert bool(labels.loc["H", "label_valid"]) is False
    assert labels.loc["H", "exclusion_reason"] == "halted"
    assert bool(labels.loc["N", "label_valid"]) is True
    assert bool(labels.loc["N", "new_listing"]) is True


def test_limit_band_locks_are_direction_specific(contract) -> None:
    tolerance = contract.label.limit_band_tolerance
    trades = pd.DataFrame([
        _trade("UP", "09:35:01", 11.0, 100),
        _trade("UP", "09:35:02", 11.0 - tolerance * 0.8, 100),
        _trade("UP", "09:45:01", 11.0, 100),
        _trade("DOWN", "09:35:01", 9.0, 100),
        _trade("DOWN", "09:45:01", 9.2, 100),
        _trade("MIX", "09:35:01", 11.0, 100),
        _trade("MIX", "09:35:02", 10.5, 100),
        _trade("MIX", "09:45:01", 10.8, 100),
    ])
    labels = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=trades,
        reference=_reference(["UP", "DOWN", "MIX"]),
        common_universe=["UP", "DOWN", "MIX"],
    ).set_index("stock_code")
    assert bool(labels.loc["UP", "no_long"]) is True
    assert bool(labels.loc["UP", "no_short"]) is False
    assert bool(labels.loc["DOWN", "no_short"]) is True
    assert bool(labels.loc["DOWN", "no_long"]) is False
    assert bool(labels.loc["MIX", "no_long"]) is False
    assert bool(labels.loc["MIX", "no_short"]) is False
    # A stock that cannot be bought still keeps its regression label.
    assert bool(labels.loc["UP", "label_valid"]) is True
    assert not pd.isna(labels.loc["UP", "raw_return"])


def test_tolerance_is_applied_at_the_band_edge(contract) -> None:
    tolerance = contract.label.limit_band_tolerance
    trades = pd.DataFrame([
        _trade("IN", "09:35:01", 11.0 - tolerance * 0.8, 100),
        _trade("IN", "09:45:01", 11.0, 100),
        _trade("OUT", "09:35:01", 11.0 - tolerance * 2, 100),
        _trade("OUT", "09:45:01", 11.0, 100),
    ])
    labels = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=trades,
        reference=_reference(["IN", "OUT"]), common_universe=["IN", "OUT"],
    ).set_index("stock_code")
    assert bool(labels.loc["IN", "no_long"]) is True
    assert bool(labels.loc["OUT", "no_long"]) is False


def test_direction_exclusion_is_side_specific(contract) -> None:
    trades = pd.DataFrame([
        _trade("UP", "09:35:01", 11.0, 100), _trade("UP", "09:45:01", 11.0, 100),
        _trade("OK", "09:35:01", 10.0, 100), _trade("OK", "09:45:01", 10.2, 100),
    ])
    labels = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=trades,
        reference=_reference(["UP", "OK"]), common_universe=["UP", "OK"],
    )
    assert list(labels["stock_code"]) == ["OK", "UP"]
    assert list(tradable_mask(labels, "long")) == [True, False]
    assert list(tradable_mask(labels, "short")) == [True, True]
    with pytest.raises(ContractError):
        tradable_mask(labels, "neutral")


def test_selection_set_ignores_the_missing_exit_trade(contract) -> None:
    """Two datasets differing only in the 09:45 exit must select identically."""

    entry = [
        _trade("A", "09:35:01", 10.0, 100),
        _trade("B", "09:35:01", 10.0, 100),
        _trade("C", "09:35:01", 10.0, 100),
    ]
    with_exit = pd.DataFrame(entry + [
        _trade("A", "09:45:01", 10.5, 100),
        _trade("B", "09:45:01", 10.5, 100),
        _trade("C", "09:45:01", 10.5, 100),
    ])
    without_exit = pd.DataFrame(entry + [_trade("A", "09:45:01", 10.5, 100)])
    codes = ["A", "B", "C"]
    reference = _reference(codes)
    full = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=with_exit,
        reference=reference, common_universe=codes,
    )
    partial = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=without_exit,
        reference=reference, common_universe=codes,
    )
    assert list(selection_set(full)) == [True, True, True]
    assert list(selection_set(partial)) == [True, True, True]
    assert list(full["no_long"]) == list(partial["no_long"])
    assert list(full["no_short"]) == list(partial["no_short"])
    assert list(full["label_valid"]) == [True, True, True]
    assert list(partial["label_valid"]) == [True, False, False]


def test_candidates_keep_the_predeclared_universe_before_execution(contract) -> None:
    trades = pd.DataFrame([
        _trade("A", "09:35:01", 10.0, 100), _trade("A", "09:45:01", 10.5, 100),
    ])
    labels = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=trades,
        reference=_reference(["A", "H", "Q"], halted={"H"}),
        common_universe=["A", "H", "Q"],
    )
    assert list(labels["stock_code"]) == ["A", "H", "Q"]
    assert list(selection_set(labels)) == [True, True, True]
    assert labels.set_index("stock_code").loc["Q", "exclusion_reason"] == "no_entry_trade"


def test_daily_label_floor_fails_the_whole_day(contract) -> None:
    codes = [f"S{index:04d}" for index in range(2400)]
    rows = []
    for index, code in enumerate(codes):
        rows.append(_trade(code, "09:35:01", 10.0, 100))
        if index < 1100:
            rows.append(_trade(code, "09:45:01", 10.5, 100))
    labels = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=pd.DataFrame(rows),
        reference=_reference(codes), common_universe=codes,
    )
    assert int(labels["label_valid"].sum()) == 1100
    assert assert_daily_label_floor(
        contract, labels, trade_date=TRADE_DATE, universe_size=2000,
    ) == 1100
    with pytest.raises(ContractError):
        assert_daily_label_floor(
            contract, labels, trade_date=TRADE_DATE, universe_size=2400,
        )


def test_labels_reject_duplicate_or_absent_universe_rows(contract) -> None:
    trades = pd.DataFrame([_trade("A", "09:35:01", 10.0, 100)])
    with pytest.raises(ContractError):
        compute_day_labels(
            contract, trade_date=TRADE_DATE, trades=trades,
            reference=_reference(["A"]), common_universe=["A", "A"],
        )
    with pytest.raises(ContractError):
        compute_day_labels(
            contract, trade_date=TRADE_DATE, trades=trades,
            reference=_reference(["A"]), common_universe=["A", "B"],
        )


def test_zero_volume_window_produces_no_price(contract) -> None:
    trades = pd.DataFrame([
        _trade("A", "09:35:01", 10.0, 0),
        _trade("A", "09:45:01", 10.5, 100),
    ])
    labels = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=trades,
        reference=_reference(["A"]), common_universe=["A"],
    ).set_index("stock_code")
    assert bool(labels.loc["A", "entry_trade_present"]) is False
    assert bool(labels.loc["A", "label_valid"]) is False


# --------------------------------------------------------------------------
# Task 6: soft robust transforms and history sample weights
# --------------------------------------------------------------------------

import inspect  # noqa: E402
import math  # noqa: E402
from datetime import timedelta  # noqa: E402

from algobench.ml import open5m_330_data as data_module  # noqa: E402
from algobench.ml.open5m_330_data import (  # noqa: E402
    HistoryPolicySpec,
    average_rank_percentile_label,
    day_transform_cache_key,
    history_policy_from_method,
    history_sample_weights,
    robust_scale,
    soft_compress,
    standardize_day_features,
    standardize_day_label,
    training_dates_for_policy,
)


def _calendar(count: int, start: date = date(2024, 1, 2)) -> list[date]:
    days: list[date] = []
    cursor = start
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def test_mad_is_the_primary_scale() -> None:
    values = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    result = robust_scale(values, threshold=6.0)
    assert result.scale_source == "mad"
    assert result.center == pytest.approx(3.0)
    assert result.scale == pytest.approx(1.4826 * 1.0)
    assert result.values[2] == pytest.approx(0.0)
    assert result.values[4] == pytest.approx(2.0 / (1.4826 * 1.0))


def test_iqr_fallback_when_the_mad_collapses() -> None:
    # Half the mass sits on one value, so the MAD is zero but the IQR is not.
    values = np.array([0.0] * 6 + [10.0, 20.0, 30.0, 40.0])
    result = robust_scale(values, threshold=6.0)
    assert result.scale_source == "iqr"
    q25, q75 = np.quantile(values, (0.25, 0.75), method="linear")
    assert result.scale == pytest.approx((q75 - q25) / 1.349)


def test_std_fallback_when_mad_and_iqr_collapse() -> None:
    values = np.array([0.0] * 9 + [100.0])
    result = robust_scale(values, threshold=6.0)
    assert result.scale_source == "std"
    assert result.scale == pytest.approx(float(np.std(values, ddof=0)))


def test_all_equal_finite_values_become_zero() -> None:
    values = np.array([7.0, 7.0, 7.0, np.nan])
    result = robust_scale(values, threshold=6.0)
    assert result.constant is True
    assert result.scale is None
    assert list(result.values[:3]) == [0.0, 0.0, 0.0]
    assert np.isnan(result.values[3])


def test_nan_is_preserved_and_never_imputed() -> None:
    values = np.array([1.0, np.nan, 3.0, np.inf, -np.inf])
    result = robust_scale(values, threshold=6.0)
    assert np.isnan(result.values[1])
    assert np.isnan(result.values[3])
    assert np.isnan(result.values[4])
    assert result.finite_count == 2
    assert result.missing_count == 3


def test_quantiles_use_linear_interpolation() -> None:
    values = np.array([0.0] * 6 + [1.0, 2.0, 3.0, 4.0])
    result = robust_scale(values, threshold=6.0)
    q25, q75 = np.quantile(values, (0.25, 0.75), method="linear")
    assert result.scale == pytest.approx((q75 - q25) / 1.349)


def test_soft_compression_replaces_hard_clipping() -> None:
    z = np.array([-20.0, -6.0, -1.0, 0.0, 1.0, 6.0, 7.0, 20.0])
    compressed = soft_compress(z, threshold=6.0)
    # Inside the band nothing moves.
    assert list(compressed[1:6]) == [-6.0, -1.0, 0.0, 1.0, 6.0]
    # Outside it the excess enters through log1p, so order survives.
    assert compressed[6] == pytest.approx(6.0 + math.log(1.0 + 1.0))
    assert compressed[7] == pytest.approx(6.0 + math.log(1.0 + 14.0))
    assert compressed[0] == pytest.approx(-(6.0 + math.log(1.0 + 14.0)))
    assert compressed[7] > compressed[6] > compressed[5]
    # Nothing is pinned to a shared bound the way clip(-10, 10) would pin it.
    assert len(set(np.abs(compressed[[5, 6, 7]]))) == 3


def test_no_clip10_survives_in_the_new_transform_path() -> None:
    source = inspect.getsource(data_module)
    assert "clip(" not in source
    assert "np.clip" not in source
    assert "clip10" not in source


def test_feature_transform_ignores_label_validity(contract) -> None:
    panel = pd.DataFrame({
        "a": [1.0, 2.0, 3.0, 4.0, 100.0],
        "b": [1.0, 1.0, 1.0, 1.0, 1.0],
    })
    matrix, telemetry = standardize_day_features(contract, panel, ["a", "b"])
    assert matrix.shape == (5, 2)
    assert telemetry[1]["constant"] is True
    assert list(matrix[:, 1]) == [0.0] * 5
    # Dropping label validity cannot change the feature transform.
    again, _ = standardize_day_features(contract, panel, ["a", "b"])
    assert np.allclose(matrix, again, equal_nan=True)


def test_label_standardization_uses_only_valid_rows(contract) -> None:
    raw = np.array([0.01, 0.02, 0.03, 99.0, np.nan])
    valid = np.array([True, True, True, False, False])
    z = standardize_day_label(contract, raw, valid, trade_date=TRADE_DATE)
    assert np.isnan(z[3]) and np.isnan(z[4])
    assert z[1] == pytest.approx(0.0)
    assert z[0] == pytest.approx(-z[2])


def test_label_standardization_fails_when_returns_are_all_equal(contract) -> None:
    raw = np.array([0.01, 0.01, 0.01])
    valid = np.array([True, True, True])
    with pytest.raises(ContractError):
        standardize_day_label(contract, raw, valid, trade_date=TRADE_DATE)


def test_r5_label_is_a_scaled_average_rank() -> None:
    raw = np.array([0.3, 0.1, 0.1, 0.2, np.nan])
    valid = np.array([True, True, True, True, False])
    label = average_rank_percentile_label(raw, valid, trade_date=TRADE_DATE)
    # Ties share the average rank 1.5; N is the valid-label count.
    assert label[1] == pytest.approx((1.5 - 0.5) / 4)
    assert label[2] == pytest.approx((1.5 - 0.5) / 4)
    assert label[3] == pytest.approx((3.0 - 0.5) / 4)
    assert label[0] == pytest.approx((4.0 - 0.5) / 4)
    assert np.isnan(label[4])
    with pytest.raises(ContractError):
        average_rank_percentile_label(
            np.array([0.1, 0.1]), np.array([True, True]), trade_date=TRADE_DATE,
        )


@pytest.mark.parametrize(
    "history_id,mode,half_life,window",
    [
        ("full_no_decay", "full", None, None),
        ("full_hl20", "full", 20, None),
        ("full_hl60", "full", 60, None),
        ("full_hl120", "full", 120, None),
        ("full_hl252", "full", 252, None),
        ("rolling_120", "rolling", None, 120),
        ("rolling_252", "rolling", None, 252),
    ],
)
def test_every_history_policy_produces_mean_one_weights(
    history_id, mode, half_life, window,
) -> None:
    calendar = _calendar(300)
    rows = [day for day in calendar for _ in range(3)]
    policy = HistoryPolicySpec(history_id, mode, half_life, window)
    included, weights = history_sample_weights(
        rows, policy=policy, date_weight_alpha=0.0, calendar=calendar,
    )
    assert weights[included].mean() == pytest.approx(1.0)
    assert list(weights[~included]) == [0.0] * int((~included).sum())


def test_rolling_windows_cut_the_history_at_the_trading_day_boundary() -> None:
    calendar = _calendar(300)
    rows = list(calendar)
    for window in (120, 252):
        policy = HistoryPolicySpec(f"rolling_{window}", "rolling", None, window)
        included, _ = history_sample_weights(
            rows, policy=policy, date_weight_alpha=0.0, calendar=calendar,
        )
        assert int(included.sum()) == window
        assert rows[int(np.flatnonzero(included)[0])] == calendar[-window]
    assert training_dates_for_policy(calendar, HistoryPolicySpec(
        "rolling_120", "rolling", None, 120,
    )) == tuple(calendar[-120:])


def test_half_life_decay_is_counted_in_trading_days() -> None:
    calendar = _calendar(61)
    rows = list(calendar)
    policy = HistoryPolicySpec("full_hl60", "full", 60, None)
    _, weights = history_sample_weights(
        rows, policy=policy, date_weight_alpha=0.0, calendar=calendar,
    )
    # The newest row is one trading day; 60 trading days earlier is one half-life.
    assert weights[-1] / weights[0] == pytest.approx(2.0 ** (60 / 60))
    assert weights[-1] > weights[-2] > weights[0]


def test_no_decay_policy_keeps_every_day_equal() -> None:
    calendar = _calendar(40)
    rows = list(calendar)
    _, weights = history_sample_weights(
        rows, policy=HistoryPolicySpec("full_no_decay", "full", None, None),
        date_weight_alpha=0.0, calendar=calendar,
    )
    assert np.allclose(weights, 1.0)


def test_date_weight_alpha_rebalances_uneven_cross_sections() -> None:
    calendar = _calendar(2)
    rows = [calendar[0]] * 10 + [calendar[1]] * 40
    policy = HistoryPolicySpec("full_no_decay", "full", None, None)
    for alpha, expected_ratio in ((0.0, 1.0), (0.5, 2.0), (1.0, 4.0)):
        _, weights = history_sample_weights(
            rows, policy=policy, date_weight_alpha=alpha, calendar=calendar,
        )
        assert weights[0] / weights[-1] == pytest.approx(expected_ratio)
        assert weights.mean() == pytest.approx(1.0)
        # Each day's total weight share follows N_t ** (1 - alpha).
        day_one = weights[:10].sum()
        day_two = weights[10:].sum()
        assert day_two / day_one == pytest.approx(4.0 ** (1.0 - alpha))


def test_rankers_weight_each_day_internally_equally(contract) -> None:
    calendar = _calendar(3)
    rows = [calendar[0]] * 5 + [calendar[1]] * 9 + [calendar[2]] * 2
    ranking = [
        row for row in contract.methods.method_candidates()
        if row["family"] == "ranking" and row["history_id"] == "full_hl20"
    ][0]
    policy = history_policy_from_method(ranking)
    _, weights = history_sample_weights(
        rows, policy=policy,
        date_weight_alpha=ranking["date_weight_alpha"], calendar=calendar,
    )
    assert len(set(np.round(weights[:5], 12))) == 1
    assert len(set(np.round(weights[5:14], 12))) == 1
    assert weights.mean() == pytest.approx(1.0)


def test_history_policy_round_trips_from_a_method_row(contract) -> None:
    for method in contract.methods.method_candidates():
        policy = history_policy_from_method(method)
        assert policy.history_id == method["history_id"]
        assert policy.mode == method["history_mode"]
        assert policy.half_life == method["history_half_life"]
        assert policy.window == method["history_window"]


def test_weights_reject_rows_outside_the_calendar() -> None:
    calendar = _calendar(10)
    with pytest.raises(ContractError):
        history_sample_weights(
            [date(2030, 1, 1)],
            policy=HistoryPolicySpec("full_no_decay", "full", None, None),
            date_weight_alpha=0.0, calendar=calendar,
        )


def test_day_transform_cache_key_binds_input_and_contract() -> None:
    base = dict(contract_hash="c" * 64, input_hash="i" * 64, trade_date=TRADE_DATE)
    reference = day_transform_cache_key(**base)
    assert day_transform_cache_key(**base) == reference
    assert day_transform_cache_key(**{**base, "input_hash": "j" * 64}) != reference
    assert day_transform_cache_key(**{**base, "contract_hash": "d" * 64}) != reference
    assert day_transform_cache_key(**{**base, "trade_date": date(2024, 1, 3)}) != reference


# --------------------------------------------------------------------------
# Server-side window aggregates agree with the tick reference path
# --------------------------------------------------------------------------

from algobench.ml.open5m_330_data import (  # noqa: E402
    labels_from_window_aggregates,
    reference_sql,
    window_aggregate_sql,
)


def test_label_source_is_declared(contract) -> None:
    source = contract.label_source
    assert source.engine == "doris"
    assert source.trade_table == "l2.trade"
    assert source.daily_bar_table == "l1.daily_bar"
    assert source.instrument_table == "l1.instrument_daily"
    assert source.code_prefixes == ("0", "3")
    assert source.new_listing_sessions == 5
    assert source.prior_art.endswith("diagnose_label_soft_compression.py")


def test_window_sql_uses_half_open_minutes(contract) -> None:
    sql = window_aggregate_sql(contract, TRADE_DATE)
    assert "FROM l2.trade" in sql
    assert "data_time >= '2024-01-02 09:35:00'" in sql
    assert "data_time < '2024-01-02 09:36:00'" in sql
    assert "data_time >= '2024-01-02 09:45:00'" in sql
    assert "data_time < '2024-01-02 09:46:00'" in sql
    assert "price > 0 AND qty > 0" in sql
    assert "GROUP BY code" in sql
    reference = reference_sql(contract, TRADE_DATE)
    assert "l1.instrument_daily" in reference and "l1.daily_bar" in reference
    assert "exchange = 'XSHE'" in reference


def _aggregate_row(code, **overrides):
    row = {
        "stock_code": code, "entry_vwap": 10.0, "entry_qty": 100.0,
        "entry_min": 10.0, "entry_max": 10.0, "exit_vwap": 10.5,
        "exit_qty": 100.0, "limit_up": 11.0, "limit_down": 9.0,
        "daily_volume": 5000.0, "listing_session": 400.0,
    }
    row.update(overrides)
    return row


def test_aggregate_labels_match_the_tick_reference(contract) -> None:
    """Both paths must produce the same audit frame for the same day."""

    trades = pd.DataFrame([
        _trade("A", "09:35:01", 10.0, 60), _trade("A", "09:35:30", 10.0, 40),
        _trade("A", "09:45:01", 10.5, 100),
        _trade("UP", "09:35:01", 11.0, 100), _trade("UP", "09:45:01", 11.0, 100),
        _trade("Q", "09:45:01", 10.0, 100),
    ])
    codes = ["A", "Q", "UP"]
    tick = compute_day_labels(
        contract, trade_date=TRADE_DATE, trades=trades,
        reference=_reference(codes), common_universe=codes,
    )
    aggregates = pd.DataFrame([
        _aggregate_row("A"),
        _aggregate_row("Q", entry_vwap=np.nan, entry_qty=0.0,
                       entry_min=np.nan, entry_max=np.nan, exit_vwap=10.0),
        _aggregate_row("UP", entry_vwap=11.0, entry_min=11.0, entry_max=11.0,
                       exit_vwap=11.0),
    ])
    aggregated = labels_from_window_aggregates(
        contract, aggregates, trade_date=TRADE_DATE, common_universe=codes,
    )
    for column in (
        "stock_code", "entry_trade_present", "exit_trade_present",
        "no_long", "no_short", "label_valid", "exclusion_reason",
    ):
        assert list(aggregated[column]) == list(tick[column]), column
    assert aggregated.loc[0, "raw_return"] == pytest.approx(tick.loc[0, "raw_return"])
    assert list(aggregated.columns) == list(tick.columns)


def test_aggregate_labels_mark_halts_and_new_listings(contract) -> None:
    aggregates = pd.DataFrame([
        _aggregate_row("HALT", daily_volume=0.0),
        _aggregate_row("NEW", listing_session=3.0),
        _aggregate_row("OLD"),
    ])
    frame = labels_from_window_aggregates(
        contract, aggregates, trade_date=TRADE_DATE,
        common_universe=["HALT", "NEW", "OLD"],
    ).set_index("stock_code")
    assert bool(frame.loc["HALT", "halted"]) is True
    assert bool(frame.loc["HALT", "label_valid"]) is False
    assert frame.loc["HALT", "exclusion_reason"] == "halted"
    assert bool(frame.loc["NEW", "new_listing"]) is True
    assert bool(frame.loc["NEW", "label_valid"]) is True
    assert bool(frame.loc["OLD", "new_listing"]) is False


def test_aggregate_labels_need_the_whole_universe(contract) -> None:
    aggregates = pd.DataFrame([_aggregate_row("A")])
    with pytest.raises(ContractError):
        labels_from_window_aggregates(
            contract, aggregates, trade_date=TRADE_DATE, common_universe=["A", "B"],
        )
    with pytest.raises(ContractError):
        labels_from_window_aggregates(
            contract, aggregates.drop(columns=["limit_up"]),
            trade_date=TRADE_DATE, common_universe=["A"],
        )


def test_unknown_limit_prices_never_block_a_direction(contract) -> None:
    aggregates = pd.DataFrame([
        _aggregate_row("NOBAND", limit_up=0.0, limit_down=0.0,
                       entry_min=10.0, entry_max=10.0),
    ])
    frame = labels_from_window_aggregates(
        contract, aggregates, trade_date=TRADE_DATE, common_universe=["NOBAND"],
    )
    assert bool(frame.loc[0, "no_long"]) is False
    assert bool(frame.loc[0, "no_short"]) is False
