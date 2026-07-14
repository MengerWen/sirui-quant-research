from __future__ import annotations

from typing import Protocol

import pandas as pd

from .m1_ee import EEMethod
from .m2_kx import KXMethod
from .m3_ccp import CCPMethod
from .m4_kkst import KKSTMethod
from .m5_hjm import HJMMethod
from .m6_gb import GBMethod


class Method(Protocol):
    name: str

    def order_flags(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None) -> pd.DataFrame | None: ...

    def stock_metrics(
        self,
        ev: pd.DataFrame,
        life: pd.DataFrame,
        book: pd.DataFrame | None,
        bars: pd.DataFrame | None,
    ) -> pd.DataFrame: ...


METHOD_CLASSES = {
    "m1_ee": EEMethod,
    "m2_kx": KXMethod,
    "m3_ccp": CCPMethod,
    "m4_kkst": KKSTMethod,
    "m5_hjm": HJMMethod,
    "m6_gb": GBMethod,
}


def build_methods(enabled: list[str], params: dict[str, dict]) -> list[Method]:
    methods: list[Method] = []
    for name in enabled:
        cls = METHOD_CLASSES[name]
        methods.append(cls(params.get(name, {})))
    return methods
