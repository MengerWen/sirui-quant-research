from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .paths import ALGOBENCH_ROOT, DEFAULT_CONFIG, DEFAULT_OUTPUT_ROOT, resolve_path
from .universe import load_calendar_file, load_universe_file


@dataclass(frozen=True)
class BenchConfig:
    raw: dict[str, Any]
    path: Path
    output_root: Path
    dataset_root: Path
    lowlat_src: Path
    snapshot_src: Path
    config_hash: str

    @property
    def stocks(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self.raw["universe"].get("stocks", [])]

    @property
    def dates(self) -> list[str]:
        return [str(item) for item in self.raw["universe"].get("dates", [])]

    @property
    def enabled_methods(self) -> list[str]:
        return [str(item) for item in self.raw["methods"].get("enabled", [])]

    def method_params(self, name: str) -> dict[str, Any]:
        return dict(self.raw.get("methods", {}).get(name, {}))


def load_config(path: str | Path = DEFAULT_CONFIG) -> BenchConfig:
    cfg_path = Path(path).resolve()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"invalid config: {cfg_path}")
    raw = _hydrate_manifest_universe(raw)
    _validate(raw)
    paths = raw["paths"]
    output_root = resolve_path(paths.get("output_root", DEFAULT_OUTPUT_ROOT), base=ALGOBENCH_ROOT)
    dataset_root = resolve_path(paths["dataset_root"], base=ALGOBENCH_ROOT)
    lowlat_src = resolve_path(paths.get("lowlat_src", "../lowlat/src"), base=ALGOBENCH_ROOT)
    snapshot_src = resolve_path(paths.get("snapshot_src", "../../lv2_snapshot_workspace/src"), base=ALGOBENCH_ROOT)
    digest = hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    return BenchConfig(
        raw=raw,
        path=cfg_path,
        output_root=output_root,
        dataset_root=dataset_root,
        lowlat_src=lowlat_src,
        snapshot_src=snapshot_src,
        config_hash=digest,
    )


def _validate(raw: dict[str, Any]) -> None:
    for top in ["paths", "runtime", "universe", "methods", "eval"]:
        if top not in raw:
            raise ValueError(f"config missing section: {top}")
    runtime = raw["runtime"]
    if float(runtime.get("time_bucket_s", 0)) <= 0:
        raise ValueError("runtime.time_bucket_s must be positive")
    try:
        attention_workers = int(runtime.get("attention_workers", 1))
    except (TypeError, ValueError) as exc:
        raise ValueError("runtime.attention_workers must be a positive integer") from exc
    if attention_workers <= 0:
        raise ValueError("runtime.attention_workers must be a positive integer")
    if "attention" in raw:
        for top in ["labels", "evaluation"]:
            if top not in raw:
                raise ValueError(f"attention config missing section: {top}")
        return
    stocks = raw["universe"].get("stocks", [])
    dates = raw["universe"].get("dates", [])
    if not stocks or not dates:
        raise ValueError("universe.stocks and universe.dates must be non-empty")
    for stock in stocks:
        code = str(stock.get("code", "")).zfill(6)
        if not code.startswith(("0", "3")):
            raise ValueError(f"first-stage universe must be SZSE 0/3 code, got {code}")


def _hydrate_manifest_universe(raw: dict[str, Any]) -> dict[str, Any]:
    hydrated = dict(raw)
    universe = dict(hydrated.get("universe", {}))
    base = ALGOBENCH_ROOT
    universe_file = universe.get("universe_file")
    calendar_file = universe.get("calendar_file")
    if universe_file:
        universe["stocks"] = load_universe_file(universe_file, base=base)
    if calendar_file:
        universe["dates"] = load_calendar_file(calendar_file, base=base)
    hydrated["universe"] = universe
    return hydrated


def params_hash(params: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(params, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
