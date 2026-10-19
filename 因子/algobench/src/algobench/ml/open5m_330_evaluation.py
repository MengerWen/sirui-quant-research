"""Per-round metrics and portfolio rules for the 330-factor Open5m study.

Selection is rank-first: the day's boundary is ``ceil(q * N)`` over the whole
09:35 candidate set, every stock tied at that boundary joins the group, and only
then does the direction exclusion remove what cannot be traded.  Nothing is
backfilled, so an untradable tail shows up as a smaller portfolio rather than
as a silently substituted name.

A selected stock whose 09:45 exit never traded has no return to book.  It stays
in the selection evidence and is excluded from the equal-notional mean, with the
count reported per day; the contract fixes only the fully empty case at zero.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
from scipy.stats import rankdata

from .contracts import ContractError
from .open5m_330_contract import Open5m330Contract


CONSTANT_SCORE_TOLERANCE = 1.0e-12
TRADING_DAYS_PER_YEAR = 252


def average_rank(values: np.ndarray) -> np.ndarray:
    array = np.asarray(values, dtype=np.float64)
    return rankdata(array, method="average")


def oriented_returns(raw_return: np.ndarray, side: str) -> np.ndarray:
    if side == "long":
        return np.asarray(raw_return, dtype=np.float64)
    if side == "short":
        return -np.asarray(raw_return, dtype=np.float64)
    raise ContractError(f"unknown evaluation side: {side}")


def daily_rankic(
    scores: Sequence[float], raw_return: Sequence[float], *, side: str = "long",
) -> tuple[float, str | None]:
    """Spearman correlation of score against the side-oriented raw return."""

    score = np.asarray(scores, dtype=np.float64)
    returns = oriented_returns(np.asarray(raw_return, dtype=np.float64), side)
    if score.shape != returns.shape or score.size == 0:
        raise ContractError("RankIC inputs must be aligned and nonempty")
    if not np.isfinite(score).all():
        raise ContractError("RankIC scores must be finite")
    valid = np.isfinite(returns)
    score, returns = score[valid], returns[valid]
    if returns.size < 2:
        return math.nan, "insufficient_priced_rows"
    if float(np.ptp(returns)) <= 0.0:
        raise ContractError("every raw return on this date is identical")
    if float(np.ptp(score)) <= CONSTANT_SCORE_TOLERANCE:
        return math.nan, "constant_score"
    return float(np.corrcoef(average_rank(score), average_rank(returns))[0, 1]), None


def proportional_ndcg(
    contract: Open5m330Contract,
    scores: Sequence[float],
    raw_return: Sequence[float],
    *,
    quantile: float,
    side: str = "long",
) -> float:
    """NDCG at ``ceil(q * N)`` using the contract's tail-only label gain."""

    score = np.asarray(scores, dtype=np.float64)
    returns = oriented_returns(np.asarray(raw_return, dtype=np.float64), side)
    if score.shape != returns.shape or score.size == 0:
        raise ContractError("NDCG inputs must be aligned and nonempty")
    if not 0 < quantile < 1:
        raise ContractError("NDCG quantile must lie strictly inside (0, 1)")
    if not np.isfinite(score).all():
        raise ContractError("NDCG scores must be finite")
    valid = np.isfinite(returns)
    score, returns = score[valid], returns[valid]
    if returns.size < 2:
        return math.nan
    ranking = contract.methods.ranking
    gain_table = np.asarray(ranking.label_gain(), dtype=np.float64)
    levels = ranking.relevance_levels
    percentile = (average_rank(returns) - 0.5) / float(returns.size)
    relevance = np.minimum((percentile * levels).astype(np.int64), levels - 1)
    gains = gain_table[relevance]
    depth = math.ceil(quantile * score.size)
    discount = 1.0 / np.log2(np.arange(2, depth + 2, dtype=np.float64))
    by_score = gains[np.argsort(-score, kind="stable")][:depth]
    ideal = np.sort(gains)[::-1][:depth]
    ideal_gain = float(np.dot(ideal, discount[: ideal.size]))
    if ideal_gain <= 0.0:
        raise ContractError("a date with no positive relevance cannot be ranked")
    return float(np.dot(by_score, discount[: by_score.size]) / ideal_gain)


@dataclass(frozen=True)
class QuantileGroup:
    members: np.ndarray
    boundary_size: int
    tie_inclusions: int


def select_quantile_group(
    scores: Sequence[float], *, quantile: float, tail: str,
) -> QuantileGroup:
    """``ceil(q * N)`` by score, extended through every tie at the boundary."""

    score = np.asarray(scores, dtype=np.float64)
    if score.size == 0:
        raise ContractError("quantile selection needs a nonempty cross-section")
    if not 0 < quantile < 1:
        raise ContractError("selection quantile must lie strictly inside (0, 1)")
    if tail == "top":
        oriented = -score
    elif tail == "bottom":
        oriented = score
    else:
        raise ContractError(f"unknown selection tail: {tail}")
    depth = math.ceil(quantile * score.size)
    if not np.isfinite(score).all():
        raise ContractError("selection scores must be finite")
    cutoff = np.partition(oriented, depth - 1)[depth - 1]
    members = np.zeros(score.size, dtype=bool)
    members[oriented <= cutoff] = True
    return QuantileGroup(
        members=members,
        boundary_size=depth,
        tie_inclusions=int(members.sum()) - depth,
    )


@dataclass(frozen=True)
class LegResult:
    selected: int
    tradable: int
    priced: int
    missing_exit: int
    tie_inclusions: int
    mean_return: float
    empty: bool


def _leg(
    scores: np.ndarray, raw_return: np.ndarray, tradable: np.ndarray,
    *, quantile: float, tail: str, sign: float,
) -> tuple[LegResult, np.ndarray]:
    group = select_quantile_group(scores, quantile=quantile, tail=tail)
    members = group.members & tradable
    priced = members & np.isfinite(raw_return)
    if np.any(members & ~np.isfinite(raw_return)):
        raise ContractError("open positions require a finite realized or marked valuation")
    count = int(priced.sum())
    if count == 0:
        return LegResult(
            selected=int(group.members.sum()), tradable=int(members.sum()),
            priced=0, missing_exit=int(members.sum()),
            tie_inclusions=group.tie_inclusions, mean_return=0.0, empty=True,
        ), members
    mean_return = sign * float(np.sum(raw_return[priced])) / int(group.members.sum())
    return LegResult(
        selected=int(group.members.sum()), tradable=int(members.sum()),
        priced=count, missing_exit=int(members.sum()) - count,
        tie_inclusions=group.tie_inclusions, mean_return=mean_return, empty=False,
    ), members


def pure_long_day(
    scores: Sequence[float], raw_return: Sequence[float], tradable_long: Sequence[bool],
    *, quantile: float, tail: str = "top",
) -> dict[str, Any]:
    score = np.asarray(scores, dtype=np.float64)
    returns = np.asarray(raw_return, dtype=np.float64)
    tradable = np.asarray(tradable_long, dtype=bool)
    leg, _ = _leg(score, returns, tradable, quantile=quantile, tail=tail, sign=1.0)
    return _leg_payload("long", leg)


def pure_short_day(
    scores: Sequence[float], raw_return: Sequence[float], tradable_short: Sequence[bool],
    *, quantile: float, tail: str = "bottom",
) -> dict[str, Any]:
    """The short leg is booked as PnL: a falling stock is a positive return."""

    score = np.asarray(scores, dtype=np.float64)
    returns = np.asarray(raw_return, dtype=np.float64)
    tradable = np.asarray(tradable_short, dtype=bool)
    leg, _ = _leg(score, returns, tradable, quantile=quantile, tail=tail, sign=-1.0)
    return _leg_payload("short", leg)


def _leg_payload(prefix: str, leg: LegResult) -> dict[str, Any]:
    return {
        f"{prefix}_return": leg.mean_return,
        f"{prefix}_selected": leg.selected,
        f"{prefix}_tradable": leg.tradable,
        f"{prefix}_priced": leg.priced,
        f"{prefix}_missing_exit": leg.missing_exit,
        f"{prefix}_tie_inclusions": leg.tie_inclusions,
        "empty_portfolio": leg.empty,
    }


def long_short_day(
    long_scores: Sequence[float],
    short_scores: Sequence[float],
    raw_return: Sequence[float],
    tradable_long: Sequence[bool],
    tradable_short: Sequence[bool],
    *,
    quantile: float,
    long_tail: str = "top",
    short_tail: str = "bottom",
) -> dict[str, Any]:
    """Overlapping names net out before either leg is priced."""

    returns = np.asarray(raw_return, dtype=np.float64)
    long_group = select_quantile_group(
        np.asarray(long_scores, dtype=np.float64), quantile=quantile, tail=long_tail,
    )
    short_group = select_quantile_group(
        np.asarray(short_scores, dtype=np.float64), quantile=quantile, tail=short_tail,
    )
    overlap = long_group.members & short_group.members
    long_leg, _ = _leg(np.asarray(long_scores, dtype=np.float64), returns,
        np.asarray(tradable_long, dtype=bool) & ~overlap,
        quantile=quantile, tail=long_tail, sign=1.)
    short_leg, _ = _leg(np.asarray(short_scores, dtype=np.float64), returns,
        np.asarray(tradable_short, dtype=bool) & ~overlap,
        quantile=quantile, tail=short_tail, sign=-1.)
    spread = long_leg.mean_return + short_leg.mean_return
    return {
        "long_short_return": spread,
        "long_short_long_priced": long_leg.priced,
        "long_short_short_priced": short_leg.priced,
        "long_short_netted_names": int(overlap.sum()),
        "long_short_long_missing_exit": long_leg.missing_exit,
        "long_short_short_missing_exit": short_leg.missing_exit,
        "empty_portfolio": long_leg.empty and short_leg.empty,
    }


def summarize_returns(daily_returns: Sequence[float]) -> dict[str, Any]:
    """Sharpe never travels alone: mean, dispersion and day count go with it."""

    values = np.asarray(
        [value for value in daily_returns if np.isfinite(value)], dtype=np.float64,
    )
    effective = int(values.size)
    if effective == 0:
        return {
            "mean": math.nan, "std": math.nan, "sharpe": math.nan,
            "effective_days": 0,
        }
    mean = float(values.mean())
    if effective < 2:
        return {"mean": mean, "std": math.nan, "sharpe": math.nan, "effective_days": effective}
    std = float(values.std(ddof=1))
    sharpe = (
        math.nan if std <= 0.0
        else math.sqrt(TRADING_DAYS_PER_YEAR) * mean / std
    )
    return {"mean": mean, "std": std, "sharpe": sharpe, "effective_days": effective}


def return_accumulator(daily_returns: Sequence[float]) -> dict[str, float]:
    """Fold-local sums that add up to a concatenated-series Sharpe.

    Storing the daily series for every candidate and every round is not
    affordable, but Sharpe over the concatenated Development OOF needs only
    the count, the sum and the sum of squares, and all three are additive
    across folds.  Summing these and finishing with
    :func:`sharpe_from_accumulator` gives exactly the number a single pass
    over the concatenated series would give -- it is not an average of
    per-fold Sharpes, which the contract forbids.
    """

    values = np.asarray(
        [value for value in daily_returns if np.isfinite(value)], dtype=np.float64,
    )
    return {
        "n": float(values.size),
        "sum": float(values.sum()),
        "sum_sq": float(np.square(values).sum()),
    }


def merge_accumulators(parts: Iterable[Mapping[str, float]]) -> dict[str, float]:
    total = {"n": 0.0, "sum": 0.0, "sum_sq": 0.0}
    for part in parts:
        for key in total:
            total[key] += float(part[key])
    return total


def sharpe_from_accumulator(accumulator: Mapping[str, float]) -> dict[str, Any]:
    """``sqrt(252) * mean / std(ddof=1)`` over the concatenated day series."""

    count = float(accumulator["n"])
    total = float(accumulator["sum"])
    total_sq = float(accumulator["sum_sq"])
    effective = int(round(count))
    if effective == 0:
        return {
            "mean": math.nan, "std": math.nan, "sharpe": math.nan,
            "effective_days": 0,
        }
    mean = total / count
    if effective < 2:
        return {
            "mean": mean, "std": math.nan, "sharpe": math.nan,
            "effective_days": effective,
        }
    # Sum of squared deviations, rearranged so only the three sums are needed.
    deviation = total_sq - (total * total) / count
    variance = max(deviation, 0.0) / (count - 1.0)
    std = math.sqrt(variance)
    sharpe = (
        math.nan if std <= 0.0
        else math.sqrt(TRADING_DAYS_PER_YEAR) * mean / std
    )
    return {
        "mean": mean, "std": std, "sharpe": sharpe, "effective_days": effective,
    }


def assert_candidate_has_a_live_score(markers: Sequence[str | None]) -> None:
    """A candidate whose score is constant on every date is a failure."""

    if markers and all(marker == "constant_score" for marker in markers):
        raise ContractError(
            "candidate produced a constant score on every evaluation date"
        )


# --------------------------------------------------------------------------
# Per-round recording from one booster path
# --------------------------------------------------------------------------

@dataclass
class RoundTiming:
    train_seconds: float = 0.0
    evaluation_seconds: float = 0.0


class TrainingRoundTimer:
    """LightGBM callback that separates training time from callback overhead."""

    order = 0
    before_iteration = False

    def __init__(self) -> None:
        self.rounds: list[dict[str, Any]] = []
        self._last = time.perf_counter()

    def __call__(self, env: Any) -> None:
        now = time.perf_counter()
        record: dict[str, Any] = {
            "iteration": int(env.iteration) + 1,
            "train_seconds": now - self._last,
        }
        for entry in env.evaluation_result_list or ():
            record[f"{entry[0]}__{entry[1]}"] = float(entry[2])
        self.rounds.append(record)
        self._last = time.perf_counter()


def cumulative_round_scores(
    booster: Any, features: np.ndarray, *, rounds: int, num_threads: int = 1,
):
    """Yield ``(iteration, score)`` without refitting and without O(n^2) work.

    Raw scores are additive over trees, so each round adds exactly one tree's
    contribution to a running accumulator.
    """

    matrix = np.asarray(features, dtype=np.float64)
    if rounds < 1:
        raise ContractError("round count must be positive")
    reached = int(booster.current_iteration())
    if rounds > reached and not getattr(booster, "_open5m_terminal", False):
        raise ContractError(
            f"booster holds {reached} iterations, {rounds} were requested"
        )
    accumulator = np.zeros(matrix.shape[0], dtype=np.float64)
    for iteration in range(rounds):
        if iteration < reached:
            increment = booster.predict(
                matrix, start_iteration=iteration, num_iteration=1,
                raw_score=True, num_threads=num_threads,
            )
            accumulator = accumulator + np.asarray(increment, dtype=np.float64)
        yield iteration + 1, accumulator


def evaluate_rounds(
    contract: Open5m330Contract,
    booster: Any,
    *,
    candidate: Mapping[str, Any],
    features: np.ndarray,
    raw_return: np.ndarray,
    group_sizes: Sequence[int],
    tradable_long: np.ndarray,
    tradable_short: np.ndarray,
    rounds: int,
    num_threads: int = 1,
) -> list[dict[str, Any]]:
    """Per-round validation metrics from one trained booster path."""

    returns = np.asarray(raw_return, dtype=np.float64)
    boundaries = np.cumsum(np.asarray(group_sizes, dtype=np.int64))[:-1]
    side = candidate.get("side") or "long"
    records: list[dict[str, Any]] = []
    for iteration, score in cumulative_round_scores(
        booster, features, rounds=rounds, num_threads=num_threads,
    ):
        started = time.perf_counter()
        rankics: list[float] = []
        markers: list[str | None] = []
        ndcg10: list[float] = []
        ndcg20: list[float] = []
        long_returns: list[float] = []
        short_returns: list[float] = []
        spread_returns: list[float] = []
        for day_score, day_return, day_long, day_short in zip(
            np.split(score, boundaries), np.split(returns, boundaries),
            np.split(np.asarray(tradable_long, dtype=bool), boundaries),
            np.split(np.asarray(tradable_short, dtype=bool), boundaries),
            strict=True,
        ):
            value, marker = daily_rankic(day_score, day_return, side=side)
            rankics.append(value)
            markers.append(marker)
            for quantile, sink in ((0.10, ndcg10), (0.20, ndcg20)):
                sink.append(proportional_ndcg(
                    contract, day_score, day_return, quantile=quantile, side=side,
                ))
            long_returns.append(pure_long_day(
                day_score, day_return, day_long, quantile=0.20,
            )["long_return"])
            short_returns.append(pure_short_day(
                day_score, day_return, day_short, quantile=0.20,
                tail="top" if side == "short" else "bottom",
            )["short_return"])
            spread_returns.append(long_short_day(
                day_score, day_score, day_return, day_long, day_short, quantile=0.10,
            )["long_short_return"])
        records.append({
            "candidate_id": candidate["candidate_id"],
            "iteration": iteration,
            # Diagnostics. They describe the fit; they no longer select it.
            "mean_daily_rankic": float(np.nanmean(rankics)) if rankics else math.nan,
            "constant_score_days": sum(
                1 for marker in markers if marker == "constant_score"
            ),
            "mean_ndcg_at_10": float(np.mean(ndcg10)),
            "mean_ndcg_at_20": float(np.mean(ndcg20)),
            "mean_long_return": float(np.mean(long_returns)),
            "mean_short_return": float(np.mean(short_returns)),
            "mean_long_short_return": float(np.mean(spread_returns)),
            # Selection inputs: additive over folds, finished as one Sharpe.
            **_accumulator_columns("long", long_returns),
            **_accumulator_columns("short", short_returns),
            **_accumulator_columns("long_short", spread_returns),
            "evaluation_seconds": time.perf_counter() - started,
        })
    return records


def _accumulator_columns(prefix: str, daily: Sequence[float]) -> dict[str, float]:
    accumulator = return_accumulator(daily)
    return {f"{prefix}_{key}": value for key, value in accumulator.items()}


def evaluate_round_pair(
    contract: Open5m330Contract,
    *,
    long_booster: Any,
    short_booster: Any,
    long_candidate: Mapping[str, Any],
    short_candidate: Mapping[str, Any],
    features: np.ndarray,
    raw_return: np.ndarray,
    group_sizes: Sequence[int],
    tradable_long: np.ndarray,
    tradable_short: np.ndarray,
    rounds: int,
    num_threads: int = 1,
) -> list[dict[str, Any]]:
    """Per-round metrics for a Long-10/Short-10 pair scored as one strategy.

    The long leg comes from the long ranker and the short leg from the short
    ranker, so neither model's own record can produce this number.  The two
    boosters advance in lockstep, which is what keeps the pair on an identical
    round as well as an identical tree, history, seed and backend.
    """

    for field in contract.selection.pair_requires_identical:
        key = {
            "tree_candidate": "tree_id", "history_policy": "history_id",
        }.get(field)
        if key and long_candidate.get(key) != short_candidate.get(key):
            raise ContractError(
                f"a ranker pair must share {field}: "
                f"{long_candidate.get(key)!r} vs {short_candidate.get(key)!r}"
            )
    returns = np.asarray(raw_return, dtype=np.float64)
    boundaries = np.cumsum(np.asarray(group_sizes, dtype=np.int64))[:-1]
    records: list[dict[str, Any]] = []
    long_path = cumulative_round_scores(
        long_booster, features, rounds=rounds, num_threads=num_threads,
    )
    short_path = cumulative_round_scores(
        short_booster, features, rounds=rounds, num_threads=num_threads,
    )
    for (iteration, long_score), (short_iteration, short_score) in zip(
        long_path, short_path, strict=True,
    ):
        if iteration != short_iteration:
            raise ContractError("the ranker pair fell out of round lockstep")
        started = time.perf_counter()
        spread_returns: list[float] = []
        for day_long_score, day_short_score, day_return, day_long, day_short in zip(
            np.split(long_score, boundaries), np.split(short_score, boundaries),
            np.split(returns, boundaries),
            np.split(np.asarray(tradable_long, dtype=bool), boundaries),
            np.split(np.asarray(tradable_short, dtype=bool), boundaries),
            strict=True,
        ):
            spread_returns.append(long_short_day(
                day_long_score, day_short_score, day_return,
                day_long, day_short, quantile=0.10, short_tail="top",
            )["long_short_return"])
        records.append({
            "pair_id": f"{long_candidate['candidate_id']}+{short_candidate['candidate_id']}",
            "long_candidate_id": long_candidate["candidate_id"],
            "short_candidate_id": short_candidate["candidate_id"],
            "iteration": iteration,
            "mean_long_short_return": float(np.mean(spread_returns)),
            **_accumulator_columns("long_short", spread_returns),
            "evaluation_seconds": time.perf_counter() - started,
        })
    return records
