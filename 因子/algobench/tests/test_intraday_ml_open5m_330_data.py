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
    OLD_BANK_RAW_COLUMN_COUNT,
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
    assert len(columns) == OLD_BANK_RAW_COLUMN_COUNT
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
