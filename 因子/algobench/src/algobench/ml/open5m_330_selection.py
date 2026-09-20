"""Automatic per-candidate iteration selection and Test ranking.

Selection is objective-aligned and strictly per candidate: a regression row is
judged on its Development OOF mean daily RankIC, a Long ranker on its mean
proportional NDCG at its own quantile, and a Short ranker on the same NDCG
computed against the short tail.  No candidate competes with another for a
place, so nothing is eliminated before Test.

The Test side produces per-metric ranks and stops there.  Weighting several
metrics into one number would make the choice for the reader, and this study
leaves that choice with them.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from .contracts import ContractError
from .open5m_330_contract import Open5m330Contract


SELECTION_COLUMNS = (
    "candidate_id", "target_id", "family", "primary_metric", "selected_iteration",
    "primary_value", "worst_fold_value", "fold_std", "fold_count", "oof_date_count",
    "tie_candidates", "contract_hash", "input_hash", "candidate_hash",
)
RANK_COLUMNS = (
    "rank_rankic", "rank_ndcg", "rank_long", "rank_short", "rank_long_short",
)
_RANK_SOURCE = {
    "rank_rankic": "mean_daily_rankic",
    "rank_ndcg": "mean_ndcg",
    "rank_long": "long_sharpe",
    "rank_short": "short_sharpe",
    "rank_long_short": "long_short_sharpe",
}


def primary_metric_column(contract: Open5m330Contract, target_id: str) -> str:
    """Map the contract's metric name onto the per-round metric column."""

    metric = contract.selection.primary_metric_for(target_id)
    if metric.endswith("_short"):
        return metric[: -len("_short")]
    return metric


@dataclass(frozen=True)
class CandidateSelection:
    candidate_id: str
    target_id: str
    family: str
    primary_metric: str
    selected_iteration: int
    primary_value: float
    worst_fold_value: float
    fold_std: float
    fold_count: int
    oof_date_count: int
    tie_candidates: int

    def row(self, *, contract_hash: str, input_hash: str, candidate_hash: str) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "target_id": self.target_id,
            "family": self.family,
            "primary_metric": self.primary_metric,
            "selected_iteration": self.selected_iteration,
            "primary_value": self.primary_value,
            "worst_fold_value": self.worst_fold_value,
            "fold_std": self.fold_std,
            "fold_count": self.fold_count,
            "oof_date_count": self.oof_date_count,
            "tie_candidates": self.tie_candidates,
            "contract_hash": contract_hash,
            "input_hash": input_hash,
            "candidate_hash": candidate_hash,
        }


def select_candidate_iteration(
    contract: Open5m330Contract,
    *,
    candidate_id: str,
    target_id: str,
    family: str,
    fold_metrics: pd.DataFrame,
    expected_folds: int,
    expected_oof_dates: int,
) -> CandidateSelection:
    """Pick one iteration for one candidate from its complete OOF fold table.

    ``fold_metrics`` carries one row per (fold_id, iteration) with the primary
    metric column and the fold's OOF date count.  Every fold must be present at
    every iteration, so no round can win by having been evaluated on fewer days.
    """

    metric = primary_metric_column(contract, target_id)
    required = {"fold_id", "iteration", metric, "oof_date_count"}
    missing = required - set(fold_metrics.columns)
    if missing:
        raise ContractError(f"{candidate_id}: fold metrics lack {sorted(missing)}")
    if fold_metrics.empty:
        raise ContractError(f"{candidate_id}: no Development OOF metrics")
    folds = sorted(fold_metrics["fold_id"].unique())
    if len(folds) != expected_folds:
        raise ContractError(
            f"{candidate_id}: {len(folds)} folds present, {expected_folds} required"
        )
    pivot = fold_metrics.pivot_table(
        index="iteration", columns="fold_id", values=metric, aggfunc="first",
    )
    if pivot.isna().to_numpy().any():
        raise ContractError(
            f"{candidate_id}: at least one fold is missing an iteration's {metric}"
        )
    dates = fold_metrics.groupby("fold_id")["oof_date_count"].first()
    total_dates = int(dates.sum())
    if total_dates != expected_oof_dates:
        raise ContractError(
            f"{candidate_id}: OOF covers {total_dates} dates, "
            f"{expected_oof_dates} required"
        )
    weights = dates.reindex(pivot.columns).to_numpy(dtype=np.float64)
    values = pivot.to_numpy(dtype=np.float64)
    if not np.isfinite(values).all():
        raise ContractError(f"{candidate_id}: {metric} is not finite on every fold")
    # The OOF mean is date-weighted so an uneven month cannot tilt the choice.
    primary = values @ weights / weights.sum()
    if not np.isfinite(primary).any():
        raise ContractError(f"{candidate_id}: no iteration has a valid {metric}")
    iterations = np.asarray(pivot.index, dtype=np.int64)
    worst = values.min(axis=1)
    spread = values.std(axis=1, ddof=0)

    tolerance = contract.selection.tie_tolerance
    best = float(primary.max())
    tied = np.flatnonzero(primary >= best - tolerance)
    order = sorted(
        tied.tolist(),
        key=lambda index: (-worst[index], spread[index], iterations[index]),
    )
    chosen = order[0]
    return CandidateSelection(
        candidate_id=candidate_id, target_id=target_id, family=family,
        primary_metric=contract.selection.primary_metric_for(target_id),
        selected_iteration=int(iterations[chosen]),
        primary_value=float(primary[chosen]),
        worst_fold_value=float(worst[chosen]),
        fold_std=float(spread[chosen]),
        fold_count=len(folds), oof_date_count=total_dates,
        tie_candidates=int(tied.size),
    )


def build_development_selection(
    contract: Open5m330Contract,
    formal_candidates: Sequence[Mapping[str, Any]],
    fold_metrics: pd.DataFrame,
    *,
    contract_hash: str,
    input_hash: str,
    candidate_hash: str,
) -> pd.DataFrame:
    """Exactly one selected iteration per formal candidate, or the study fails."""

    if fold_metrics.empty:
        raise ContractError("Development selection needs fold metrics")
    if "candidate_id" not in fold_metrics.columns:
        raise ContractError("fold metrics must carry candidate_id")
    grouped = dict(tuple(fold_metrics.groupby("candidate_id", sort=False)))
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for candidate in formal_candidates:
        candidate_id = candidate["candidate_id"]
        block = grouped.get(candidate_id)
        if block is None:
            missing.append(candidate_id)
            continue
        selection = select_candidate_iteration(
            contract, candidate_id=candidate_id, target_id=candidate["target_id"],
            family=candidate["family"], fold_metrics=block,
            expected_folds=contract.dates.development_fold_count,
            expected_oof_dates=contract.dates.development_oof_trading_days,
        )
        rows.append(selection.row(
            contract_hash=contract_hash, input_hash=input_hash,
            candidate_hash=candidate_hash,
        ))
    if missing:
        raise ContractError(
            f"Development selection is missing {len(missing)} candidates, "
            f"for example {missing[:3]}; Test must not start"
        )
    frame = pd.DataFrame(rows, columns=list(SELECTION_COLUMNS))
    if len(frame) != len(formal_candidates):
        raise ContractError("Development selection did not cover every candidate")
    if frame["candidate_id"].duplicated().any():
        raise ContractError("Development selection produced duplicate candidates")
    return frame


def validate_development_selection(
    contract: Open5m330Contract,
    selection: pd.DataFrame,
    formal_candidates: Sequence[Mapping[str, Any]],
    *,
    contract_hash: str,
    input_hash: str,
    candidate_hash: str,
) -> dict[str, Any]:
    """Gate between Development and Test; it never asks a human to fill a gap."""

    expected = {row["candidate_id"] for row in formal_candidates}
    observed = set(selection["candidate_id"])
    if observed != expected:
        raise ContractError(
            "selection coverage differs from the candidate manifest: "
            f"missing={len(expected - observed)}, unexpected={len(observed - expected)}"
        )
    if selection["candidate_id"].duplicated().any():
        raise ContractError("selection contains duplicate candidates")
    if (selection["selected_iteration"] < 1).any():
        raise ContractError("a selected iteration must be at least one")
    if not np.isfinite(selection["primary_value"].to_numpy()).all():
        raise ContractError("a selected candidate has no finite primary metric")
    for column, value in (
        ("contract_hash", contract_hash), ("input_hash", input_hash),
        ("candidate_hash", candidate_hash),
    ):
        if not (selection[column] == value).all():
            raise ContractError(f"selection rows carry a foreign {column}")
    if (selection["fold_count"] != contract.dates.development_fold_count).any():
        raise ContractError("a selection was made on an incomplete fold set")
    if (selection["oof_date_count"] != contract.dates.development_oof_trading_days).any():
        raise ContractError("a selection was made on an incomplete OOF date set")
    return {
        "schema_version": "open5m_330_development_selection_v1",
        "status": "pass",
        "candidate_count": int(len(selection)),
        "fold_count": contract.dates.development_fold_count,
        "oof_date_count": contract.dates.development_oof_trading_days,
        "contract_hash": contract_hash,
        "input_hash": input_hash,
        "candidate_hash": candidate_hash,
        "automatic_continue_to_test": contract.selection.automatic_continue_to_test,
    }


def build_test_rankings(
    contract: Open5m330Contract, summary: pd.DataFrame,
) -> pd.DataFrame:
    """Per-metric ranks only: the study does not name an overall winner."""

    if summary.empty:
        raise ContractError("Test ranking needs a candidate summary")
    if "candidate_id" not in summary.columns:
        raise ContractError("Test summary must carry candidate_id")
    if summary["candidate_id"].duplicated().any():
        raise ContractError("Test summary contains duplicate candidates")
    ranked = summary.copy()
    for column in RANK_COLUMNS:
        source = _RANK_SOURCE[column]
        if source not in ranked.columns:
            raise ContractError(f"Test summary lacks the ranking source {source}")
        ranked[column] = ranked[source].rank(
            ascending=False, method="min", na_option="bottom",
        ).astype("int64")
    forbidden = {"winner", "champion", "best_config", "composite_score", "total_score"}
    present = forbidden & set(ranked.columns)
    if present:
        raise ContractError(
            f"the Test review must not declare an overall winner: {sorted(present)}"
        )
    return ranked


def review_tables(
    development_selection: pd.DataFrame, test_rankings: pd.DataFrame,
) -> pd.DataFrame:
    """Development and Test stay in separate columns, joined on the candidate."""

    development = development_selection.add_prefix("development_").rename(
        columns={"development_candidate_id": "candidate_id"},
    )
    test = test_rankings.add_prefix("test_").rename(
        columns={"test_candidate_id": "candidate_id"},
    )
    merged = development.merge(test, on="candidate_id", how="outer", validate="one_to_one")
    if merged["candidate_id"].isna().any():
        raise ContractError("review tables lost a candidate id on the join")
    return merged
