"""Training-identity tests for the 330-factor Open5m LightGBM study."""

from __future__ import annotations

from datetime import date, timedelta
import math

import numpy as np
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_candidates import build_candidate_manifest
from algobench.ml.open5m_330_contract import (
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)
from algobench.ml.open5m_330_data import dataset_cache_key
from algobench.ml.open5m_330_ranking import (
    assert_effective_identity,
    assert_lightgbm_supports_contract,
    build_dataset,
    build_training_spec,
    contiguous_query_groups,
    dataset_parameters,
    effective_parameters,
    fit_candidate,
    lambdarank_truncation_level,
    lightgbm_version,
    relevance_levels,
    render_lightgbm_parameters,
)


@pytest.fixture(scope="module")
def contract():
    return load_open5m_330_contract(DEFAULT_CONFIG_PATH)


@pytest.fixture(scope="module")
def manifest(contract):
    return build_candidate_manifest(contract)


def _candidate(manifest, **match):
    for row in manifest["formal_candidates"]:
        if all(row[key] == value for key, value in match.items()):
            return row
    raise AssertionError(f"no candidate matches {match}")


def _panel(days: int, per_day: int, features: int, seed: int = 11):
    rng = np.random.default_rng(seed)
    start = date(2024, 1, 2)
    dates: list[date] = []
    cursor = start
    while len(dates) < days:
        if cursor.weekday() < 5:
            dates.append(cursor)
        cursor += timedelta(days=1)
    row_dates = [day for day in dates for _ in range(per_day)]
    x = rng.normal(size=(len(row_dates), features))
    signal = x[:, 0] * 0.4 + x[:, 1] * 0.2
    raw_return = signal * 0.01 + rng.normal(size=len(row_dates)) * 0.004
    return row_dates, x, raw_return


# --------------------------------------------------------------------------
# Ranking contract
# --------------------------------------------------------------------------

def test_one_trading_day_is_one_contiguous_group() -> None:
    days = [date(2024, 1, 2)] * 3 + [date(2024, 1, 3)] * 5 + [date(2024, 1, 4)] * 2
    assert list(contiguous_query_groups(days)) == [3, 5, 2]
    split = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 2)]
    with pytest.raises(ContractError):
        contiguous_query_groups(split)
    unordered = [date(2024, 1, 3)] * 2 + [date(2024, 1, 2)] * 2
    with pytest.raises(ContractError):
        contiguous_query_groups(unordered)


def test_relevance_uses_100_levels_oriented_by_side() -> None:
    returns = np.linspace(-0.05, 0.05, 200)
    long_levels = relevance_levels(returns, side="long", levels=100)
    short_levels = relevance_levels(returns, side="short", levels=100)
    assert long_levels.min() == 0 and long_levels.max() == 99
    assert short_levels.min() == 0 and short_levels.max() == 99
    # The best return is the long tail; the worst return is the short tail.
    assert long_levels[-1] == 99 and long_levels[0] == 0
    assert short_levels[0] == 99 and short_levels[-1] == 0
    assert len(set(long_levels.tolist())) == 100
    with pytest.raises(ContractError):
        relevance_levels(returns, side="neutral", levels=100)
    with pytest.raises(ContractError):
        relevance_levels(np.ones(10), side="long", levels=100)


def test_only_the_target_tail_carries_gain(contract) -> None:
    gain = contract.methods.ranking.label_gain()
    assert len(gain) == 100
    assert gain[:90] == [0.0] * 90
    assert gain[90] == pytest.approx(1.0)
    assert all(gain[index] < gain[index + 1] for index in range(90, 99))
    # A logarithmic tail, not a linear one.
    ratios = [gain[index + 1] / gain[index] for index in range(90, 99)]
    assert ratios == sorted(ratios, reverse=True)


def test_truncation_level_follows_the_frozen_formula(contract) -> None:
    assert lambdarank_truncation_level(
        contract, quantile=0.20, max_daily_cross_section=4500,
    ) == math.ceil(0.20 * 4500) + 3
    assert lambdarank_truncation_level(
        contract, quantile=0.10, max_daily_cross_section=4501,
    ) == math.ceil(0.10 * 4501) + 3
    with pytest.raises(ContractError):
        lambdarank_truncation_level(
            contract, quantile=0.10, max_daily_cross_section=0,
        )


def test_rankers_never_fall_back_to_rank_xendcg(contract, manifest) -> None:
    for row in manifest["formal_candidates"]:
        if row["family"] == "ranking":
            assert row["objective"] == "lambdarank"


def test_installed_lightgbm_satisfies_the_contract(contract) -> None:
    capabilities = assert_lightgbm_supports_contract(contract)
    assert capabilities["bagging_by_query"] is True
    assert capabilities["huber_alpha"] is True
    assert capabilities["lightgbm_version"] == lightgbm_version()


# --------------------------------------------------------------------------
# Rendered and effective parameters
# --------------------------------------------------------------------------

def test_rendered_parameters_carry_the_cpu_identity(contract, manifest) -> None:
    candidate = _candidate(manifest, target_id="R1")
    parameters = render_lightgbm_parameters(contract, candidate, num_threads=4)
    assert parameters["device_type"] == "cpu"
    assert parameters["use_quantized_grad"] is False
    assert parameters["deterministic"] is True
    assert parameters["force_col_wise"] is True
    assert parameters["force_row_wise"] is False
    assert parameters["boosting_type"] == "gbdt"
    assert parameters["objective"] == "regression_l2"
    assert "alpha" not in parameters
    assert parameters["num_threads"] == 4
    assert parameters["max_bin"] == candidate["max_bin"]
    for field in ("seed", "data_random_seed", "feature_fraction_seed", "bagging_seed"):
        assert isinstance(parameters[field], int)


@pytest.mark.parametrize("target_id,alpha", [("R2", 1.0), ("R3", 1.5), ("R4", 2.0)])
def test_huber_alphas_are_distinct(contract, manifest, target_id, alpha) -> None:
    candidate = _candidate(manifest, target_id=target_id)
    parameters = render_lightgbm_parameters(contract, candidate, num_threads=1)
    assert parameters["objective"] == "huber"
    assert parameters["alpha"] == pytest.approx(alpha)


def test_ranker_parameters_need_a_cross_section(contract, manifest) -> None:
    candidate = _candidate(manifest, target_id="LONG20")
    with pytest.raises(ContractError):
        render_lightgbm_parameters(contract, candidate, num_threads=1)
    parameters = render_lightgbm_parameters(
        contract, candidate, num_threads=1, max_daily_cross_section=4000,
    )
    assert parameters["objective"] == "lambdarank"
    assert parameters["lambdarank_norm"] is True
    assert parameters["lambdarank_truncation_level"] == math.ceil(0.20 * 4000) + 3
    assert len(parameters["label_gain"]) == 100


def test_subsampled_rankers_bag_by_query(contract, manifest) -> None:
    candidate = _candidate(manifest, target_id="SHORT10", bagging_by_query=True)
    parameters = render_lightgbm_parameters(
        contract, candidate, num_threads=1, max_daily_cross_section=3000,
    )
    assert parameters["bagging_by_query"] is True
    assert parameters["bagging_freq"] == 1
    assert parameters["bagging_fraction"] < 1.0

    degraded = dict(candidate)
    degraded["bagging_by_query"] = False
    with pytest.raises(ContractError):
        render_lightgbm_parameters(
            contract, degraded, num_threads=1, max_daily_cross_section=3000,
        )


def test_unsubsampled_rankers_do_not_set_query_bagging(contract, manifest) -> None:
    candidate = _candidate(manifest, target_id="LONG10", bagging_by_query=False)
    parameters = render_lightgbm_parameters(
        contract, candidate, num_threads=1, max_daily_cross_section=3000,
    )
    assert "bagging_by_query" not in parameters
    assert parameters["bagging_freq"] == 0


def test_regression_fit_reports_the_contract_parameters(contract, manifest) -> None:
    candidate = _candidate(manifest, target_id="R3", min_data_in_leaf=100)
    spec = build_training_spec(contract, candidate, num_threads=1)
    row_dates, x, raw_return = _panel(days=6, per_day=200, features=8)
    weight = np.ones(len(raw_return))
    dataset = build_dataset(spec, x, raw_return, weight)
    booster = fit_candidate(spec, dataset, num_boost_round=12)
    effective = assert_effective_identity(contract, spec, booster)
    assert effective["objective"].startswith("huber")
    assert effective["alpha"] == pytest.approx(1.5)
    assert effective["max_bin"] == candidate["max_bin"]
    assert effective["device_type"] == "cpu"
    assert booster.current_iteration() == 12


def test_ranking_fit_reports_the_contract_parameters(contract, manifest) -> None:
    candidate = _candidate(
        manifest, target_id="LONG20", bagging_by_query=True, min_data_in_leaf=100,
    )
    row_dates, x, raw_return = _panel(days=8, per_day=200, features=8)
    groups = contiguous_query_groups(row_dates)
    relevance = np.concatenate([
        relevance_levels(block, side="long", levels=100)
        for block in np.split(raw_return, np.cumsum(groups)[:-1])
    ])
    spec = build_training_spec(
        contract, candidate, num_threads=1, max_daily_cross_section=int(groups.max()),
    )
    dataset = build_dataset(
        spec, x, relevance, np.ones(len(relevance)), group=groups,
    )
    booster = fit_candidate(spec, dataset, num_boost_round=15)
    effective = assert_effective_identity(contract, spec, booster)
    assert effective["objective"].startswith("lambdarank")
    assert effective["lambdarank_truncation_level"] == math.ceil(0.20 * 200) + 3
    assert bool(effective["bagging_by_query"]) is True
    assert booster.current_iteration() == 15


def test_effective_parameters_catch_a_substituted_identity(contract, manifest) -> None:
    candidate = _candidate(manifest, target_id="R1")
    spec = build_training_spec(contract, candidate, num_threads=1)
    row_dates, x, raw_return = _panel(days=4, per_day=50, features=6)
    tampered = dict(spec.parameters)
    tampered["num_leaves"] = 5
    tampered["max_bin"] = 63
    import lightgbm as lgb

    dataset = lgb.Dataset(
        x, label=raw_return, weight=np.ones(len(raw_return)), free_raw_data=False,
        params={"max_bin": 63, "feature_pre_filter": False},
    )
    booster = lgb.train(tampered, dataset, num_boost_round=5)
    with pytest.raises(ContractError):
        assert_effective_identity(contract, spec, booster)
    observed = effective_parameters(booster)
    assert observed["num_leaves"] == 5


def test_dataset_rejects_misaligned_or_missing_groups(contract, manifest) -> None:
    ranker = _candidate(manifest, target_id="SHORT20")
    row_dates, x, raw_return = _panel(days=3, per_day=20, features=5)
    spec = build_training_spec(
        contract, ranker, num_threads=1, max_daily_cross_section=20,
    )
    with pytest.raises(ContractError):
        build_dataset(spec, x, raw_return, np.ones(len(raw_return)))
    with pytest.raises(ContractError):
        build_dataset(
            spec, x, raw_return, np.ones(len(raw_return)),
            group=np.array([20, 20], dtype=np.int64),
        )
    regression = _candidate(manifest, target_id="R1")
    regression_spec = build_training_spec(contract, regression, num_threads=1)
    with pytest.raises(ContractError):
        build_dataset(
            regression_spec, x, raw_return, np.ones(len(raw_return)),
            group=np.array([20, 20, 20], dtype=np.int64),
        )


def test_early_stopping_cannot_be_configured_under_this_contract(
    contract, manifest,
) -> None:
    """``metric: None`` leaves LightGBM with nothing to early-stop on."""

    import lightgbm as lgb

    candidate = _candidate(manifest, target_id="R1", min_data_in_leaf=100)
    spec = build_training_spec(contract, candidate, num_threads=1)
    assert spec.parameters["metric"] == "None"
    row_dates, x, raw_return = _panel(days=3, per_day=200, features=5)
    dataset = build_dataset(spec, x, raw_return, np.ones(len(raw_return)))
    valid = build_dataset(spec, x, raw_return, np.ones(len(raw_return)))
    with pytest.raises(ValueError, match="early stopping"):
        fit_candidate(
            spec, dataset, valid_sets=[valid], num_boost_round=50,
            callbacks=[lgb.early_stopping(1, verbose=False)],
        )


def test_fit_fails_when_the_round_ceiling_is_not_reached(contract, manifest) -> None:
    """A candidate that cannot grow to its ceiling is a failure, not a result."""

    candidate = _candidate(manifest, target_id="R1", min_data_in_leaf=3000)
    spec = build_training_spec(contract, candidate, num_threads=1)
    row_dates, x, raw_return = _panel(days=3, per_day=40, features=5)
    dataset = build_dataset(spec, x, raw_return, np.ones(len(raw_return)))
    with pytest.raises(ContractError, match="early stopping"):
        fit_candidate(spec, dataset, num_boost_round=20)


def test_dataset_parameters_expose_max_bin_as_identity(contract, manifest) -> None:
    for max_bin in (63, 127, 255):
        candidate = _candidate(manifest, target_id="R1", max_bin=max_bin)
        spec = build_training_spec(contract, candidate, num_threads=2)
        parameters = dataset_parameters(spec)
        assert parameters["max_bin"] == max_bin
        assert parameters["feature_pre_filter"] is False
        assert parameters["num_threads"] == 2


def test_cache_key_separates_max_bin_and_lightgbm_version(contract, manifest) -> None:
    candidate = _candidate(manifest, target_id="R1", max_bin=63)
    base = dict(
        contract_hash=contract.contract_hash(), input_hash="i" * 64,
        candidate_id=candidate["candidate_id"], feature_columns=["a", "b", "c"],
        row_keys_hash="rows", label_hash="label", weight_hash="weight",
        group_hash=None, max_bin=63, missing_policy="lightgbm_native_nan",
        lightgbm_version=lightgbm_version(),
    )
    assert dataset_cache_key(**base) != dataset_cache_key(**{**base, "max_bin": 255})
    assert dataset_cache_key(**base) != dataset_cache_key(
        **{**base, "lightgbm_version": "0.0.0"}
    )


def test_shared_dataset_cache_keeps_the_legacy_key(tmp_path) -> None:
    """The 127-factor research line's binary cache identity must not move."""

    from algobench.ml.contracts import logical_hash
    from algobench.ml.model_adapters import GPU_BOOSTER_HOST_THREADS
    import algobench.ml.model_adapters as adapters
    import inspect

    source = inspect.getsource(adapters._lightgbm_cached_dataset)
    assert "max_bin: int = 255" in source
    assert "num_threads: int = GPU_BOOSTER_HOST_THREADS" in source
    legacy = logical_hash({
        "schema": "lightgbm_all_row_binary_v2_host_threads",
        "matrix_context_id": "ctx", "rows": 10, "features": 3,
        "dtype": "<f8", "device": "cpu", "max_bin": 255,
        "bin_construct_sample_cnt": 10, "data_random_seed": 7,
        "host_threads": GPU_BOOSTER_HOST_THREADS,
    })
    generalized = logical_hash({
        "schema": "lightgbm_all_row_binary_v2_host_threads",
        "matrix_context_id": "ctx", "rows": 10, "features": 3,
        "dtype": "<f8", "device": "cpu", "max_bin": int(255),
        "bin_construct_sample_cnt": 10, "data_random_seed": 7,
        "host_threads": int(GPU_BOOSTER_HOST_THREADS),
    })
    assert legacy == generalized
