from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

import pandas as pd


class Factor(ABC):
    name: str
    needs_snapshots: bool = True
    needs_raw_events: bool = False

    @abstractmethod
    def compute(self, snap: pd.DataFrame, *, delta_s: int, W_s: int, ctx: object) -> pd.DataFrame:
        """Return [code, date, dt, raw_factor] using only rows with dt <= t."""


_REGISTRY: dict[str, type[Factor]] = {}


def register(name: str) -> Callable[[type[Factor]], type[Factor]]:
    def decorator(cls: type[Factor]) -> type[Factor]:
        _REGISTRY[name] = cls
        cls.name = name
        return cls

    return decorator


def get_factor(name: str) -> Factor:
    try:
        return _REGISTRY[name]()
    except KeyError as exc:
        choices = ", ".join(sorted(_REGISTRY))
        raise ValueError(f"unknown factor {name!r}; available: {choices}") from exc
