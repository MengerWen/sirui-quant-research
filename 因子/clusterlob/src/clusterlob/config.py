from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class ClusterConfig:
    k: int
    window: int
    min_window: int
    standardize_include_current: bool
    standardize_transform: str
    standardize_transform_cols: list[str]
    naming_min_abs_corr: float
    reference_stock: str
    random_state: int
    n_init_reference: int


@dataclass(frozen=True)
class Config:
    raw_root: Path
    snapshot_engine_root: Path
    output_root: Path
    run_name: str
    market: str
    price_scale: int
    universe: list[str]
    train_dates: list[str]
    test_dates: list[str]
    cluster: ClusterConfig
    bucket_minutes: int
    event_types_for_cluster: list[str]
    returns_price: str
    cache_prepared: bool
    save: bool
    config_path: Path


def load_config(path: str | Path) -> Config:
    config_path = Path(path).resolve()
    with config_path.open("r", encoding="utf-8") as fh:
        raw: dict[str, Any] = yaml.safe_load(fh) or {}

    c = raw.get("cluster", {}) or {}
    cfg = Config(
        raw_root=_resolve_config_path(raw["raw_root"], config_path),
        snapshot_engine_root=_resolve_config_path(raw["snapshot_engine_root"], config_path),
        output_root=_resolve_config_path(raw["output_root"], config_path),
        run_name=str(raw.get("run_name", config_path.stem)),
        market=str(raw.get("market", "SZ")).upper(),
        price_scale=int(raw.get("price_scale", 10000)),
        universe=[str(code).zfill(6) for code in raw.get("universe", [])],
        train_dates=[str(x) for x in raw.get("train_dates", [])],
        test_dates=[str(x) for x in raw.get("test_dates", [])],
        cluster=ClusterConfig(
            k=int(c.get("k", 3)),
            window=int(c.get("window", 100)),
            min_window=int(c.get("min_window", 100)),
            standardize_include_current=bool(c.get("standardize_include_current", True)),
            standardize_transform=str(c.get("transform", c.get("standardize_transform", "log1p"))).lower(),
            standardize_transform_cols=[str(x) for x in c.get("transform_cols", ["V", "Tm", "T1", "Tprev", "SBS", "OBS"])],
            naming_min_abs_corr=float(c.get("min_abs_corr", c.get("naming_min_abs_corr", 0.10))),
            reference_stock=str(c.get("reference_stock", "000001")).zfill(6),
            random_state=int(c.get("random_state", 20260701)),
            n_init_reference=int(c.get("n_init_reference", 10)),
        ),
        bucket_minutes=int(raw.get("bucket_minutes", 30)),
        event_types_for_cluster=[str(x).upper()[:1] for x in raw.get("event_types_for_cluster", ["L", "U"])],
        returns_price=str(raw.get("returns_price", "mid")),
        cache_prepared=bool(raw.get("cache_prepared", False)),
        save=bool(raw.get("save", False)),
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
    if cfg.market == "SZ":
        bad = [code for code in cfg.universe if not code.startswith(("0", "3"))]
        if bad:
            raise ValueError(f"SZ market mode rejects non-SZ codes: {bad}")
    if cfg.price_scale <= 0:
        raise ValueError("price_scale must be positive")
    if cfg.cluster.k != 3:
        raise ValueError("ClusterLOB C1 requires k=3")
    if cfg.cluster.window <= 1 or cfg.cluster.min_window <= 1:
        raise ValueError("rolling window and min_window must exceed 1")
    if cfg.cluster.min_window > cfg.cluster.window:
        raise ValueError("min_window cannot exceed window")
    if cfg.cluster.standardize_transform not in {"log1p", "none"}:
        raise ValueError("cluster.transform must be 'log1p' or 'none'")
    feature_cols = {"V", "Tm", "T1", "Tprev", "SBS", "OBS"}
    bad_cols = [col for col in cfg.cluster.standardize_transform_cols if col not in feature_cols]
    if bad_cols:
        raise ValueError(f"unknown transform_cols: {bad_cols}")
    if cfg.bucket_minutes <= 0:
        raise ValueError("bucket_minutes must be positive")
    if "M" in cfg.event_types_for_cluster:
        raise ValueError("market orders must not enter 6-feature clustering")
