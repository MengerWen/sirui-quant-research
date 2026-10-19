"""Development selection: one frozen result per method, per strategy.

All 133 method/history configurations survive.  Selection happens inside a
method, over its own tree candidates and boosting rounds, and the metric is a
Sharpe ratio on the concatenated Development OOF daily return series --
``sqrt(252) * mean / std(ddof=1)`` taken once over all 308 days, never an
average of per-fold Sharpes.  RankIC and NDCG stay in the tables as
diagnostics and are barred from choosing anything.

A regression method is judged twice, on Pure Long Top-20% Sharpe and on
Long-Short Top10/Bottom10 Sharpe, and the two lanes may land on different
trees and different rounds; forcing them onto one shared version would hide
the disagreement that makes the comparison worth running.  A Long-20 ranker is
judged on Pure Long Sharpe, a Short-20 on Pure Short Sharpe, and a Long-10 and
its Short-10 partner are judged together on the spread they actually trade,
pinned to an identical tree, history, round, seed and backend.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from .contracts import ContractError
from .open5m_330_contract import Open5m330Contract
from .open5m_330_evaluation import merge_accumulators, sharpe_from_accumulator


ACCUMULATOR_SUFFIXES = ("n", "sum", "sum_sq")
SHARPE_SOURCE = {
    "long_sharpe": "long",
    "short_sharpe": "short",
    "long_short_sharpe": "long_short",
}
SELECTION_COLUMNS = (
    "strategy_result_id", "result_id", "method_id", "target_id", "family",
    "history_id", "portfolio_id", "sharpe_metric", "is_joint", "tree_id",
    "candidate_ids", "selected_iteration", "sharpe", "mean_daily_return",
    "return_std", "effective_days", "fold_count", "oof_date_count",
    "tie_candidates", "runner_up_sharpe", "margin_over_runner_up",
    "diagnostic_mean_daily_rankic", "diagnostic_mean_ndcg_at_10",
    "diagnostic_mean_ndcg_at_20", "contract_hash", "input_hash", "candidate_hash",
)
DIAGNOSTIC_COLUMNS = (
    "mean_daily_rankic", "mean_ndcg_at_10", "mean_ndcg_at_20",
)


def accumulator_columns(prefix: str) -> tuple[str, ...]:
    return tuple(f"{prefix}_{suffix}" for suffix in ACCUMULATOR_SUFFIXES)


def sharpe_prefix(contract: Open5m330Contract, sharpe_metric: str) -> str:
    """Map a contract Sharpe name onto its per-round accumulator prefix."""

    if sharpe_metric not in SHARPE_SOURCE:
        raise ContractError(f"unknown Sharpe metric: {sharpe_metric}")
    if sharpe_metric in contract.selection.diagnostic_metrics:
        raise ContractError(f"{sharpe_metric} is registered as a diagnostic")
    return SHARPE_SOURCE[sharpe_metric]


@dataclass(frozen=True)
class StrategySelection:
    """The frozen answer for one method in one strategy lane."""

    strategy_result_id: str
    result_id: str
    tree_id: str
    candidate_ids: tuple[str, ...]
    selected_iteration: int
    sharpe: float
    mean_daily_return: float
    return_std: float
    effective_days: int
    tie_candidates: int
    runner_up_sharpe: float | None
    diagnostics: Mapping[str, float]


def _require_columns(frame: pd.DataFrame, names: Iterable[str], where: str) -> None:
    missing = [name for name in names if name not in frame.columns]
    if missing:
        raise ContractError(f"{where} lacks {sorted(missing)}")


def select_strategy_result(
    contract: Open5m330Contract,
    *,
    strategy_result: Mapping[str, Any],
    round_metrics: pd.DataFrame,
    expected_folds: int,
    expected_oof_dates: int,
) -> StrategySelection:
    """Pick one (tree, iteration) for one method in one strategy lane.

    ``round_metrics`` carries one row per (tree_id, fold_id, iteration) with
    the three accumulator columns for this lane's portfolio.  Folds are summed
    before the Sharpe is taken, which is the same number a single pass over
    the concatenated 308-day series would give.
    """

    prefix = sharpe_prefix(contract, strategy_result["sharpe_metric"])
    columns = accumulator_columns(prefix)
    _require_columns(
        round_metrics,
        ("tree_id", "fold_id", "iteration", *columns),
        strategy_result["strategy_result_id"],
    )
    if round_metrics.empty:
        raise ContractError(
            f"{strategy_result['strategy_result_id']}: no Development OOF metrics"
        )
    if round_metrics.duplicated(["tree_id", "fold_id", "iteration"]).any():
        raise ContractError("duplicate tree/fold/checkpoint rows would double-count OOF returns")

    grouped = round_metrics.groupby(["tree_id", "iteration"], sort=True)
    fold_counts = grouped["fold_id"].nunique()
    incomplete = fold_counts[fold_counts != expected_folds]
    if not incomplete.empty:
        example = incomplete.index[0]
        raise ContractError(
            f"{strategy_result['strategy_result_id']}: tree {example[0]} "
            f"iteration {example[1]} covers {int(incomplete.iloc[0])} folds, "
            f"{expected_folds} required"
        )
    totals = grouped[list(columns)].sum()
    day_counts = totals[columns[0]].to_numpy(dtype=np.float64)
    if not np.allclose(day_counts, expected_oof_dates):
        observed = sorted({int(round(value)) for value in day_counts})
        raise ContractError(
            f"{strategy_result['strategy_result_id']}: OOF day counts {observed} "
            f"do not all equal {expected_oof_dates}"
        )

    finished = [
        sharpe_from_accumulator(dict(zip(ACCUMULATOR_SUFFIXES, row)))
        for row in totals[list(columns)].to_numpy(dtype=np.float64)
    ]
    sharpes = np.asarray([row["sharpe"] for row in finished], dtype=np.float64)
    if not np.isfinite(sharpes).any():
        raise ContractError(
            f"{strategy_result['strategy_result_id']}: no version has a finite Sharpe"
        )
    usable = np.where(np.isfinite(sharpes), sharpes, -np.inf)
    effective = np.asarray(
        [row["effective_days"] for row in finished], dtype=np.float64,
    )
    spreads = np.asarray([row["std"] for row in finished], dtype=np.float64)
    keys = list(totals.index)
    iterations = np.asarray([int(key[1]) for key in keys], dtype=np.int64)
    tree_ids = [str(key[0]) for key in keys]

    tolerance = contract.selection.tie_tolerance
    best = float(usable.max())
    tied = np.flatnonzero(usable >= best - tolerance)
    order = sorted(
        tied.tolist(),
        key=lambda index: (
            -effective[index], spreads[index], iterations[index], tree_ids[index],
        ),
    )
    chosen = order[0]
    ranked = np.argsort(-usable, kind="stable").tolist()
    runner_up = next((i for i in ranked if i != chosen), None)

    block = round_metrics[
        (round_metrics["tree_id"] == tree_ids[chosen])
        & (round_metrics["iteration"] == iterations[chosen])
    ]
    diagnostics = {
        name: float(block[name].mean()) if name in block.columns else float("nan")
        for name in DIAGNOSTIC_COLUMNS
    }
    return StrategySelection(
        strategy_result_id=str(strategy_result["strategy_result_id"]),
        result_id=str(strategy_result["result_id"]),
        tree_id=tree_ids[chosen],
        candidate_ids=tuple(sorted(set(block["candidate_id"]))) if
        "candidate_id" in block.columns else (),
        selected_iteration=int(iterations[chosen]),
        sharpe=float(sharpes[chosen]),
        mean_daily_return=float(finished[chosen]["mean"]),
        return_std=float(finished[chosen]["std"]),
        effective_days=int(finished[chosen]["effective_days"]),
        tie_candidates=int(tied.size),
        runner_up_sharpe=(
            float(sharpes[runner_up]) if runner_up is not None
            and np.isfinite(sharpes[runner_up]) else None
        ),
        diagnostics=diagnostics,
    )


def build_development_selection(
    contract: Open5m330Contract,
    strategy_results: Sequence[Mapping[str, Any]],
    methods: Sequence[Mapping[str, Any]],
    round_metrics: pd.DataFrame,
    *,
    contract_hash: str,
    input_hash: str,
    candidate_hash: str,
) -> pd.DataFrame:
    """Exactly one frozen version per strategy result, or the study fails."""

    if round_metrics.empty:
        raise ContractError("Development selection needs per-round metrics")
    _require_columns(round_metrics, ("method_id",), "per-round metrics")
    by_method = {row["method_id"]: row for row in methods}
    # Rows are keyed by the method (or the joined pair), not by lane: a
    # regression method's two lanes read different accumulator columns off the
    # same rows rather than storing the table twice.
    blocks = dict(tuple(round_metrics.groupby("method_id", sort=False)))
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for strategy_result in strategy_results:
        identifier = strategy_result["strategy_result_id"]
        block = blocks.get("+".join(strategy_result["method_ids"]))
        if block is None:
            missing.append(identifier)
            continue
        selection = select_strategy_result(
            contract, strategy_result=strategy_result, round_metrics=block,
            expected_folds=contract.dates.development_fold_count,
            expected_oof_dates=contract.dates.development_oof_trading_days,
        )
        lead = by_method[strategy_result["method_ids"][0]]
        rows.append({
            "strategy_result_id": selection.strategy_result_id,
            "result_id": selection.result_id,
            "method_id": "+".join(strategy_result["method_ids"]),
            "target_id": "+".join(
                by_method[name]["target_id"]
                for name in strategy_result["method_ids"]
            ),
            "family": lead["family"],
            "history_id": strategy_result["history_id"],
            "portfolio_id": strategy_result["portfolio_id"],
            "sharpe_metric": strategy_result["sharpe_metric"],
            "is_joint": bool(strategy_result["is_joint"]),
            "tree_id": selection.tree_id,
            "candidate_ids": "+".join(selection.candidate_ids),
            "selected_iteration": selection.selected_iteration,
            "sharpe": selection.sharpe,
            "mean_daily_return": selection.mean_daily_return,
            "return_std": selection.return_std,
            "effective_days": selection.effective_days,
            "fold_count": contract.dates.development_fold_count,
            "oof_date_count": contract.dates.development_oof_trading_days,
            "tie_candidates": selection.tie_candidates,
            "runner_up_sharpe": selection.runner_up_sharpe,
            "margin_over_runner_up": (
                selection.sharpe - selection.runner_up_sharpe
                if selection.runner_up_sharpe is not None else None
            ),
            "diagnostic_mean_daily_rankic": selection.diagnostics[
                "mean_daily_rankic"
            ],
            "diagnostic_mean_ndcg_at_10": selection.diagnostics[
                "mean_ndcg_at_10"
            ],
            "diagnostic_mean_ndcg_at_20": selection.diagnostics[
                "mean_ndcg_at_20"
            ],
            "contract_hash": contract_hash,
            "input_hash": input_hash,
            "candidate_hash": candidate_hash,
        })
    if missing:
        raise ContractError(
            f"Development selection is missing {len(missing)} strategy results, "
            f"for example {missing[:3]}; Test must not start"
        )
    frame = pd.DataFrame(rows, columns=list(SELECTION_COLUMNS))
    if len(frame) != len(strategy_results):
        raise ContractError("Development selection did not cover every result")
    if frame["strategy_result_id"].duplicated().any():
        raise ContractError("Development selection produced duplicate results")
    return frame


def validate_development_selection(
    contract: Open5m330Contract,
    selection: pd.DataFrame,
    strategy_results: Sequence[Mapping[str, Any]],
    methods: Sequence[Mapping[str, Any]],
    *,
    contract_hash: str,
    input_hash: str,
    candidate_hash: str,
) -> dict[str, Any]:
    """Gate between Development and the final refits."""

    expected = {row["strategy_result_id"] for row in strategy_results}
    observed = set(selection["strategy_result_id"])
    if observed != expected:
        raise ContractError(
            "selection coverage differs from the strategy result manifest: "
            f"missing={len(expected - observed)}, "
            f"unexpected={len(observed - expected)}"
        )
    if selection["strategy_result_id"].duplicated().any():
        raise ContractError("selection contains duplicate strategy results")
    if (selection["selected_iteration"] < 1).any():
        raise ContractError("a selected iteration must be at least one")
    if not np.isfinite(selection["sharpe"].to_numpy(dtype=np.float64)).all():
        raise ContractError("a selected version has no finite Sharpe")
    for column, value in (
        ("contract_hash", contract_hash), ("input_hash", input_hash),
        ("candidate_hash", candidate_hash),
    ):
        if not (selection[column] == value).all():
            raise ContractError(f"selection rows carry a foreign {column}")
    if (selection["fold_count"] != contract.dates.development_fold_count).any():
        raise ContractError("a selection was made on an incomplete fold set")
    if (selection["effective_days"] > contract.dates.development_oof_trading_days).any():
        raise ContractError("a Sharpe used more days than Development has")

    # Every method configuration must still be represented.
    surviving = set()
    for value in selection["method_id"]:
        surviving.update(str(value).split("+"))
    declared = {row["method_id"] for row in methods}
    if surviving != declared:
        raise ContractError(
            "selection dropped method configurations: "
            f"{sorted(declared - surviving)[:5]}"
        )

    # Each regression method must carry both of its independent lanes.
    lanes = selection.groupby("method_id")["result_id"].nunique()
    regression_methods = {
        row["method_id"] for row in methods if row["family"] == "regression"
    }
    short_changed = [
        name for name in regression_methods if int(lanes.get(name, 0)) != 2
    ]
    if short_changed:
        raise ContractError(
            "a regression method must produce both Sharpe lanes: "
            f"{sorted(short_changed)[:5]}"
        )

    # A joint result is one row naming both models on one tree and round.
    joint = selection[selection["is_joint"]]
    for _, row in joint.iterrows():
        if len(str(row["method_id"]).split("+")) != 2:
            raise ContractError(
                f"{row['strategy_result_id']} is joint but names one model"
            )

    model_count = int(
        sum(len(str(value).split("+")) for value in selection["method_id"])
    )
    return {
        "schema_version": "open5m_330_development_selection_v2",
        "status": "pass",
        "strategy_result_count": int(len(selection)),
        "model_count": model_count,
        "method_configurations_preserved": len(declared),
        "fold_count": contract.dates.development_fold_count,
        "oof_date_count": contract.dates.development_oof_trading_days,
        "sharpe_formula": contract.selection.sharpe_formula,
        "sharpe_source": contract.selection.sharpe_source,
        "diagnostics_may_not_select": contract.selection.diagnostics_may_not_select,
        "contract_hash": contract_hash,
        "input_hash": input_hash,
        "candidate_hash": candidate_hash,
        "automatic_continue_to_test": contract.selection.automatic_continue_to_test,
    }


def build_test_report(
    contract: Open5m330Contract,
    selection: pd.DataFrame,
    test_summary: pd.DataFrame,
) -> dict[str, Any]:
    """Frozen results' Test evidence, joined to the Development evidence.

    Test never ranks the results against each other: by the time anything is
    scored here the choice has already been made and frozen.
    """

    forbidden = {
        "winner", "champion", "best_config", "composite_score", "total_score",
        "rank_rankic", "rank_ndcg", "rank_long", "rank_short", "rank_long_short",
        "rank_sharpe",
    }
    present = forbidden & set(test_summary.columns)
    if present:
        raise ContractError(
            f"the Test report must not rank or score results: {sorted(present)}"
        )
    development = selection.add_prefix("development_").rename(
        columns={"development_strategy_result_id": "strategy_result_id"},
    )
    test = test_summary.add_prefix("test_").rename(
        columns={"test_strategy_result_id": "strategy_result_id"},
    )
    merged = development.merge(
        test, on="strategy_result_id", how="left", validate="one_to_one",
    )
    return {
        "schema_version": "open5m_330_test_report_v2",
        "strategy_result_count": int(len(merged)),
        "model_count": int(
            sum(
                len(str(value).split("+"))
                for value in selection["method_id"]
            )
        ),
        "model_source": contract.test.model_source,
        "retraining_in_test": False,
        "test_refit_count": contract.test.test_refit_count,
        "test_informs_any_selection": contract.test.test_informs_any_selection,
        "is_untouched_confirmatory_holdout": (
            contract.test.is_untouched_confirmatory_holdout
        ),
        "holdout_caveat": contract.test.holdout_caveat,
        "selection_metric": contract.selection.sharpe_formula,
        "diagnostics_did_not_select": contract.selection.diagnostics_may_not_select,
        "table": merged,
    }
