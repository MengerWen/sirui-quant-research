from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Config:
    snapshot_root: Path
    output_root: Path
    price_scale: int
    market: str
    universe: list[str]
    dates: list[str]
    session: dict[str, list[str]]
    factor: str
    grids: dict[str, list[int]]
    primary: dict[str, Any]
    labels: list[str]
    label_base_shift: bool
    preprocess: dict[str, Any]
    eval: dict[str, Any]
    config_path: Path


def load_config(path: str | Path) -> Config:
    config_path = Path(path).resolve()
    with config_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    cfg = Config(
        snapshot_root=_resolve_config_path(raw["snapshot_root"], config_path),
        output_root=_resolve_config_path(raw["output_root"], config_path),
        price_scale=int(raw.get("price_scale", 10000)),
        market=str(raw.get("market", "SZ")),
        universe=[str(code).zfill(6) for code in raw.get("universe", [])],
        dates=[str(day) for day in raw.get("dates", [])],
        session=raw.get("session", {"am": ["09:30", "11:30"], "pm": ["13:00", "14:57"]}),
        factor=str(raw.get("factor", "OFI_L1")),
        grids=raw.get("grids", {"delta_s": [1], "W_s": [10], "h_s": [10]}),
        primary=raw.get("primary", {"delta_s": 1, "W_s": 10, "h_s": 10, "label": "mid"}),
        labels=list(raw.get("labels", ["mid", "micro"])),
        label_base_shift=bool(raw.get("label_base_shift", False)),
        preprocess=raw.get("preprocess", {}),
        eval=raw.get("eval", {}),
        config_path=config_path,
    )
    validate_config(cfg)
    return cfg


def _resolve_config_path(value: str | Path, config_path: Path) -> Path:
    expanded = os.path.expandvars(os.fspath(value))
    if "${SIRUI_" in expanded:
        raise ValueError(f"unresolved Sirui environment variable in path: {value}")
    path = Path(expanded).expanduser()
    if not path.is_absolute():
        path = config_path.parent / path
    return path.resolve()


def validate_config(cfg: Config) -> None:
    if cfg.market.upper() == "SZ":
        bad = [code for code in cfg.universe if not code.startswith(("0", "3"))]
        if bad:
            raise ValueError(f"SZ market mode rejects non-SZ codes: {bad}")
    for key in ("delta_s", "W_s", "h_s"):
        if key not in cfg.grids or not cfg.grids[key]:
            raise ValueError(f"missing grid config: {key}")
    if cfg.price_scale <= 0:
        raise ValueError("price_scale must be positive")
