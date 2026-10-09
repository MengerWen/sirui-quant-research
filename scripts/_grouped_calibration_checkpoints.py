"""按输入、源码身份和表格哈希保存分析阶段恢复点。"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import uuid

import pandas as pd


STAGES = ("predictions", "stock", "mechanisms", "market", "cells")
TABLES = {
    "predictions": ("coefficients", "prediction_fits", "coefficient_stability",
                    "prediction_scores", "predictions", "selected_predictions"),
    "stock": ("stock_curves", "group_support", "stock_errors", "boundaries", "annual_centers"),
    "mechanisms": ("mechanism_correlations", "mechanism_bins", "price_slopes", "quantity_atoms"),
    "market": ("daily_centers", "market_correlations", "market_curves"),
    "cells": ("cell_support", "cell_errors"),
}


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checkpoint_identity(panel_path, config_path, revision):
    root = Path(__file__).resolve().parents[1]
    sources = ("scripts/run_grouped_calibration_precheck_analysis.py",
               "scripts/_grouped_calibration_checkpoints.py",
               "因子/algobench/src/algobench/grouped_calibration_precheck.py")
    return {"schema": "grouped_calibration_analysis_checkpoint_v1", "revision": revision,
            "panel_sha256": file_sha256(panel_path), "config_sha256": file_sha256(config_path),
            "solvers": {name: os.environ.get(name, "highs") for name in
                        ("SIRUI_PRECHECK_FIT_SOLVER", "SIRUI_PRECHECK_MECHANISM_SOLVER")},
            "source_sha256": {name: file_sha256(root / name) for name in sources}}


class AnalysisCheckpoints:
    def __init__(self, root, identity, *, resume=False):
        self.root = Path(root)
        self.identity = identity
        self.root.mkdir(parents=True, exist_ok=True)
        self.completed = []
        missing = False
        for stage in STAGES:
            exists = (self.root / stage / "manifest.json").exists()
            if exists and missing:
                raise ValueError("analysis checkpoint stages are not a completed prefix")
            if exists:
                if not resume:
                    raise ValueError("completed analysis checkpoint requires explicit resume")
                self._manifest(stage)
                self.completed.append(stage)
            else:
                missing = True
        if resume and not self.completed:
            raise ValueError("no completed analysis checkpoint to resume")

    def _manifest(self, stage):
        if stage not in STAGES:
            raise ValueError("unknown analysis checkpoint stage")
        manifest = json.loads((self.root / stage / "manifest.json").read_text(encoding="utf-8"))
        if (manifest.get("status") != "complete" or manifest.get("stage") != stage
                or manifest.get("identity") != self.identity):
            raise ValueError("analysis checkpoint identity or status differs")
        inventory = manifest.get("tables", {})
        if set(inventory) != set(TABLES[stage]):
            raise ValueError("analysis checkpoint table inventory differs")
        for name, receipt in inventory.items():
            if not re.fullmatch(r"[a-z_]+", name) or receipt.get("path") != name + ".parquet":
                raise ValueError("unexpected analysis checkpoint table path")
            path = self.root / stage / receipt["path"]
            if (path.stat().st_size != receipt["bytes"]
                    or file_sha256(path) != receipt["sha256"]):
                raise ValueError("analysis checkpoint table hash differs: " + name)
        return manifest

    def load(self, stage):
        if stage not in self.completed:
            return None
        manifest = self._manifest(stage)
        tables = {}
        for name, receipt in manifest["tables"].items():
            table = pd.read_parquet(self.root / stage / receipt["path"])
            if len(table) != receipt["rows"] or list(table.columns) != receipt["columns"]:
                raise ValueError("analysis checkpoint table shape differs: " + name)
            tables[name] = table
        return tables, manifest["seconds"]

    def save(self, stage, tables, seconds):
        if (stage not in STAGES or STAGES.index(stage) != len(self.completed)
                or set(tables) != set(TABLES[stage])):
            raise ValueError("analysis checkpoint stage or inventory is not the next stage")
        destination = self.root / stage
        if destination.exists():
            raise ValueError("analysis checkpoint destination already exists")
        pending = self.root / (".pending-" + stage + "-" + uuid.uuid4().hex)
        pending.mkdir()
        inventory = {}
        for name, table in tables.items():
            path = pending / (name + ".parquet")
            table.to_parquet(path, index=False)
            inventory[name] = {"path": path.name, "rows": len(table), "columns": list(table.columns),
                               "bytes": path.stat().st_size, "sha256": file_sha256(path)}
        manifest = {"status": "complete", "stage": stage, "identity": self.identity,
                    "seconds": seconds, "tables": inventory,
                    "completed_at": datetime.now(timezone.utc).isoformat()}
        (pending / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
        pending.rename(destination)
        self._manifest(stage)
        self.completed.append(stage)


def restore_predictions(frame, selected):
    if not selected[["date", "code"]].equals(frame[["date", "code"]]):
        raise ValueError("checkpoint prediction keys or row order differ from panel")
    names = [name for name in selected if name.startswith("pred_")]
    if not names or len(names) + 2 != len(selected.columns):
        raise ValueError("checkpoint selected prediction inventory differs")
    for name in names:
        frame[name] = selected[name].to_numpy()
