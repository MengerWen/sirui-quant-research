"""Canonical date roles and strictly-forward nested walk-forward splits."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Iterable, Sequence

from .contracts import ContractError


@dataclass(frozen=True)
class Fold:
    fold_id: str
    train_dates: tuple[date, ...]
    validation_dates: tuple[date, ...]

    def manifest(self) -> dict[str, object]:
        if not self.train_dates or not self.validation_dates:
            raise ContractError("fold train and validation dates must be nonempty")
        return {
            "fold_id": self.fold_id,
            "train_start": self.train_dates[0].isoformat(),
            "train_end": self.train_dates[-1].isoformat(),
            "n_train_dates": len(self.train_dates),
            "validation_start": self.validation_dates[0].isoformat(),
            "validation_end": self.validation_dates[-1].isoformat(),
            "n_validation_dates": len(self.validation_dates),
            "purge_days": 0,
            "embargo_days": 0,
            "gap_days": 0,
        }


def _canonical_dates(dates: Iterable[date]) -> tuple[date, ...]:
    output = tuple(dates)
    if not output or output != tuple(sorted(output)) or len(set(output)) != len(output):
        raise ContractError("dates must be nonempty, strictly increasing, and unique")
    return output


def classify_date(day: date) -> str:
    if date(2025, 1, 2) <= day <= date(2026, 3, 20):
        return "development"
    if date(2026, 3, 23) <= day <= date(2026, 3, 27):
        return "blackout"
    if day in {date(2026, 3, 30), date(2026, 3, 31)}:
        return "bridge"
    if date(2026, 4, 1) <= day <= date(2026, 6, 30):
        return "final"
    raise ContractError(f"date outside frozen study intervals: {day}")


def validate_accepted_dates(dates: Sequence[date], *, expected_count: int = 354) -> dict[str, int]:
    canonical = _canonical_dates(dates)
    if len(canonical) != expected_count:
        raise ContractError(f"accepted-date count must be {expected_count}, got {len(canonical)}")
    counts = {role: 0 for role in ("development", "blackout", "bridge", "final")}
    for day in canonical:
        counts[classify_date(day)] += 1
    if counts["blackout"]:
        raise ContractError("permanent blackout dates must not appear in accepted dates")
    if counts["bridge"] != 2:
        raise ContractError("accepted dates must contain exactly two bridge dates")
    return counts


def outer_walk_forward(
    development_dates: Sequence[date],
    *,
    initial_train_dates: int = 180,
    validation_dates: int = 20,
    step_dates: int = 20,
    keep_final_short_block: bool = True,
) -> tuple[Fold, ...]:
    dates = _canonical_dates(development_dates)
    if any(classify_date(day) != "development" for day in dates):
        raise ContractError("outer folds may contain Development dates only")
    if initial_train_dates < 1 or validation_dates < 1 or step_dates < 1:
        raise ContractError("fold lengths must be positive")
    folds: list[Fold] = []
    train_end = initial_train_dates
    number = 1
    while train_end < len(dates):
        validation_end = min(train_end + validation_dates, len(dates))
        block = dates[train_end:validation_end]
        if len(block) < validation_dates and not keep_final_short_block:
            break
        fold = Fold(f"outer_{number:02d}", dates[:train_end], block)
        if max(fold.train_dates) >= min(fold.validation_dates):
            raise ContractError("outer fold is not strictly forward")
        folds.append(fold)
        number += 1
        train_end += step_dates
    if not folds:
        raise ContractError("no outer folds could be constructed")
    oof = tuple(day for fold in folds for day in fold.validation_dates)
    if oof != dates[initial_train_dates:]:
        raise ContractError("outer OOF coverage is not a unique chronological suffix")
    return tuple(folds)


def inner_walk_forward(outer_train_dates: Sequence[date], *, blocks: int = 3, block_dates: int = 20) -> tuple[Fold, ...]:
    dates = _canonical_dates(outer_train_dates)
    needed = blocks * block_dates
    if len(dates) <= needed:
        raise ContractError("outer train does not leave history before the 3x20 inner validation suffix")
    validation_start = len(dates) - needed
    folds: list[Fold] = []
    for idx in range(blocks):
        start = validation_start + idx * block_dates
        fold = Fold(f"inner_{idx + 1:02d}", dates[:start], dates[start:start + block_dates])
        if max(fold.train_dates) >= min(fold.validation_dates):
            raise ContractError("inner fold is not strictly forward")
        folds.append(fold)
    return tuple(folds)


def validate_label_horizon(*, feature_end: str, label_start: str, label_end: str, crosses_trading_date: bool) -> None:
    if not feature_end or not label_start or not label_end:
        raise ContractError("label horizon metadata is required")
    if not feature_end < label_start <= label_end or crosses_trading_date:
        raise ContractError("feature/label horizon violates the frozen no-gap same-day ordering")
