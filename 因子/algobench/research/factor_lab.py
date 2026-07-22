# -*- coding: utf-8 -*-
"""Notebook-facing factor evaluation lab.

Exploratory layer on top of the frozen outputs: reads the daily factor panel
and evaluates any (code, date, value) factor against configured formal label
families. Historical ret_cc/co/oc labels remain available only through
``evaluate(..., labels="legacy")``.

This module never writes to outputs/ and never touches pipeline code; results
produced here are exploratory and sit outside the preregistered PLAN 13
report unless promoted through the formal registry.

Typical notebook usage::

    import factor_lab as fl

    panel = fl.load_panel()                      # 27 frozen factors + aux cols
    fac = panel[["code", "date"]].copy()
    fac["value"] = panel["attn__cancel_any_qty_share"] - panel["attn__taker_qty_share"]
    res = fl.evaluate(fac, name="cancel_minus_taker")
    res["summary"]
"""
from __future__ import annotations

import glob
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Mapping

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import pyarrow.parquet as pq
import yaml

ALGOBENCH_ROOT = Path(__file__).resolve().parents[1]
SRC = ALGOBENCH_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_labels import FORMAL_PRICE_COLUMNS, FORMAL_RETURN_COLUMNS
from algobench.formal_evaluation_specs import (
    FormalLabelSpec,
    IntradayLabelSpec,
    load_formal_evaluation_specs,
)
from algobench.formal_naming import render_formal_column_for_window
from algobench.formal_preregister_loader import (
    apply_study_exclusions,
    load_preregister_document,
)
from algobench.paths import (
    DEFAULT_FORMAL_EVALUATION_CONFIG,
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_OUTPUT_ROOT,
    formal_label_root,
    intraday_label_root,
    formal_panel_root,
    formal_stage2_root,
)

SHARD_DIR = DEFAULT_OUTPUT_ROOT / "attention" / "panel" / "shards"
PRICE_GLOB = str(DEFAULT_OUTPUT_ROOT / "attention" / "prices" / "adjusted_daily" / "**" / "*.parquet")
FORMAL_LABEL_SHARD_DIR = formal_label_root(DEFAULT_OUTPUT_ROOT) / "shards"
FORMAL_PANEL_SHARD_DIR = formal_panel_root(DEFAULT_OUTPUT_ROOT) / "shards"
FORMAL_STAGE2_PROCESSORS = ("nonrandom_placebo_v1", "idiosyncratic_active_v1")
FORMAL_PREREGISTER_PATH = DEFAULT_FORMAL_FACTOR_PREREGISTER
FORMAL_EVALUATION_CONFIG = DEFAULT_FORMAL_EVALUATION_CONFIG
ACTIVE_FORMAL_STATUSES = frozenset({"preregistered", "running", "retained"})
FORMAL_RESULT_TABLES = (
    "summary",
    "daily",
    "weekly",
    "groups",
    "bins",
    "diagnostics",
    "availability",
)
FORMAL_EVALUATION_SCHEMA_VERSION = "formal-factor-evaluation-v2"

HORIZONS = (1, 2, 3)
FAMILIES = ("cc", "co", "oc")
MIN_NAMES = 30
GROUPS = 10

_PRICE_CACHE: dict[str, pd.DataFrame] = {}


class LabelFamilyMetadata:
    __slots__ = (
        "family_id",
        "schema_version",
        "shard_root",
        "price_columns",
        "return_columns",
        "nw_lags",
        "default_dist_label",
        "default_daily_label",
        "spec_hash",
    )

    def __init__(
        self,
        *,
        family_id: str,
        schema_version: str,
        shard_root: Path,
        price_columns: tuple[str, ...],
        return_columns: tuple[str, ...],
        nw_lags: Mapping[str, int],
        default_dist_label: str,
        default_daily_label: str,
        spec_hash: str,
    ) -> None:
        self.family_id = family_id
        self.schema_version = schema_version
        self.shard_root = shard_root
        self.price_columns = price_columns
        self.return_columns = return_columns
        self.nw_lags = dict(nw_lags)
        self.default_dist_label = default_dist_label
        self.default_daily_label = default_daily_label
        self.spec_hash = spec_hash


class FormalResultBundle:
    """Hash-verified tables for one formal evaluation and registry record."""

    __slots__ = (
        "output_root",
        "evaluation_id",
        "record_id",
        "manifest_sha256",
        "availability_state",
        "manifest",
        "tables",
    )

    def __init__(
        self,
        *,
        output_root: Path,
        evaluation_id: str,
        record_id: str,
        manifest_sha256: str,
        availability_state: str,
        manifest: Mapping[str, object],
        tables: Mapping[str, pd.DataFrame],
    ) -> None:
        self.output_root = output_root
        self.evaluation_id = evaluation_id
        self.record_id = record_id
        self.manifest_sha256 = manifest_sha256
        self.availability_state = availability_state
        self.manifest = manifest
        self.tables = tables


def load_formal_result_bundle(
    *,
    output_root: str | Path,
    evaluation_id: str,
    record_id: str,
    manifest_sha256: str,
) -> FormalResultBundle:
    """Load one formal result bundle only after verifying its manifest and tables.

    ``output_root`` and the manifest hash are deliberately required.  Notebook
    consumers therefore cannot silently fall back to historical default output.
    """

    root = Path(output_root).expanduser().resolve()
    evaluation = _safe_result_identity(evaluation_id, "evaluation_id")
    record = _safe_result_identity(record_id, "record_id")
    expected_manifest_hash = str(manifest_sha256).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_manifest_hash):
        raise ValueError("manifest_sha256 must be a lowercase SHA-256 digest")
    evaluation_root = root / "evaluations" / f"evaluation={evaluation}"
    manifest_path = evaluation_root / "manifest.json"
    actual_manifest_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    if actual_manifest_hash != expected_manifest_hash:
        raise ValueError(
            f"evaluation manifest hash mismatch: {actual_manifest_hash} != "
            f"{expected_manifest_hash}"
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, Mapping):
        raise ValueError("evaluation manifest must be a mapping")
    if manifest.get("schema_version") != FORMAL_EVALUATION_SCHEMA_VERSION:
        raise ValueError("unsupported formal evaluation manifest schema")
    if manifest.get("evaluation_id") != evaluation:
        raise ValueError("evaluation manifest identity mismatch")
    manifest_root = Path(str(manifest.get("output_root", ""))).expanduser().resolve()
    if manifest_root != root:
        raise ValueError("evaluation manifest output_root mismatch")
    bundles = manifest.get("result_bundles")
    if not isinstance(bundles, Mapping) or record not in bundles:
        raise KeyError(f"record_id is absent from evaluation manifest: {record}")
    bundle = bundles[record]
    if not isinstance(bundle, Mapping):
        raise ValueError("formal result bundle declaration must be a mapping")
    state = str(bundle.get("availability_state", ""))
    if state not in {"evaluated", "no_valid_values"}:
        raise ValueError(f"formal result bundle has invalid state: {state!r}")
    declared_tables = bundle.get("tables")
    if not isinstance(declared_tables, Mapping) or set(declared_tables) != set(
        FORMAL_RESULT_TABLES
    ):
        raise ValueError("formal result bundle table inventory mismatch")
    tables: dict[str, pd.DataFrame] = {}
    for table_name in FORMAL_RESULT_TABLES:
        declaration = declared_tables[table_name]
        if not isinstance(declaration, Mapping):
            raise ValueError(f"result table declaration is invalid: {table_name}")
        relative_value = declaration.get("path")
        if not isinstance(relative_value, str) or not relative_value:
            raise ValueError(f"result table path is invalid: {table_name}")
        relative = Path(relative_value)
        if relative.is_absolute():
            raise ValueError(f"result table path must be relative: {table_name}")
        path = (evaluation_root / relative).resolve()
        if evaluation_root.resolve() not in path.parents:
            raise ValueError(f"result table escapes evaluation root: {table_name}")
        expected_hash = str(declaration.get("sha256", ""))
        if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
            raise ValueError(f"result table hash is invalid: {table_name}")
        actual_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_hash != expected_hash:
            raise ValueError(f"result table hash mismatch: {table_name}")
        frame = pd.read_parquet(path)
        expected_rows = declaration.get("rows")
        if isinstance(expected_rows, bool) or not isinstance(expected_rows, int):
            raise ValueError(f"result table row count is invalid: {table_name}")
        if len(frame) != expected_rows:
            raise ValueError(f"result table row count mismatch: {table_name}")
        tables[table_name] = frame
    return FormalResultBundle(
        output_root=root,
        evaluation_id=evaluation,
        record_id=record,
        manifest_sha256=actual_manifest_hash,
        availability_state=state,
        manifest=manifest,
        tables=tables,
    )


def _safe_result_identity(value: str, field: str) -> str:
    text = str(value).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", text):
        raise ValueError(f"{field} contains unsafe characters")
    return text


def validate_formal_result_bundle(
    bundle: FormalResultBundle,
    *,
    expected_revision: str,
    expected_window_id: str,
    expected_label_family_id: str,
    expected_formal_column: str,
) -> None:
    """Fail closed when a Notebook binding differs from its result manifest."""

    manifest = bundle.manifest
    revision = str(manifest.get("business_revision", ""))
    if revision != str(expected_revision):
        raise ValueError(
            f"formal result business revision mismatch: {revision} != "
            f"{expected_revision}"
        )
    if manifest.get("revision") != revision:
        raise ValueError("formal result revision aliases disagree")
    if manifest.get("factor_window_id") != str(expected_window_id):
        raise ValueError("formal result factor window mismatch")
    if manifest.get("label_family_id") != str(expected_label_family_id):
        raise ValueError("formal result label family mismatch")
    declarations = manifest.get("result_bundles")
    if not isinstance(declarations, Mapping):
        raise ValueError("formal result bundle declarations are unavailable")
    declaration = declarations.get(bundle.record_id)
    if not isinstance(declaration, Mapping):
        raise ValueError("formal result record declaration is unavailable")
    if declaration.get("formal_column") != str(expected_formal_column):
        raise ValueError("formal result factor column mismatch")


def formal_result_bundle_identity(
    bundle: FormalResultBundle,
) -> dict[str, object]:
    """Return the run and binding identity displayed by formal Notebooks."""

    manifest = bundle.manifest
    declarations = manifest.get("result_bundles")
    declaration = (
        declarations.get(bundle.record_id, {})
        if isinstance(declarations, Mapping)
        else {}
    )
    return {
        "run_id": bundle.output_root.name,
        "output_root": str(bundle.output_root),
        "business_revision": manifest.get("business_revision"),
        "evaluation_id": bundle.evaluation_id,
        "record_id": bundle.record_id,
        "formal_column": (
            declaration.get("formal_column")
            if isinstance(declaration, Mapping)
            else None
        ),
        "availability_state": bundle.availability_state,
        "factor_window_id": manifest.get("factor_window_id"),
        "factor_window_spec_hash": manifest.get("factor_window_spec_hash"),
        "label_family_id": manifest.get("label_family_id"),
        "label_spec_hash": manifest.get("label_spec_hash"),
        "evaluation_config_hash": manifest.get("evaluation_config_hash"),
        "registry_hash": manifest.get("registry_hash"),
        "date_count": manifest.get("date_count"),
        "manifest_sha256": bundle.manifest_sha256,
    }


def plot_formal_result_bundle(
    bundle: FormalResultBundle,
    *,
    title_prefix: str = "formal",
) -> dict[str, plt.Figure]:
    """Render daily, weekly, group, and 100-bin evidence without decisions."""

    tables = bundle.tables
    figures: dict[str, plt.Figure] = {}

    daily = tables["daily"].copy()
    fig, ax = plt.subplots(figsize=(11, 4))
    if not daily.empty:
        for label, frame in daily.groupby("label", sort=False):
            ax.plot(
                pd.to_datetime(frame["date"]),
                frame["rank_ic"],
                lw=1.0,
                label=str(label),
            )
    ax.axhline(0.0, color="#777", lw=0.7)
    if "label" in daily and daily["label"].nunique():
        ax.legend(ncol=3, fontsize=7)
    ax.set_title(f"{title_prefix}: daily Spearman RankIC")
    figures["daily_rank_ic"] = fig

    weekly = tables["weekly"].copy()
    fig, ax = plt.subplots(figsize=(11, 4))
    if not weekly.empty:
        for label, frame in weekly.groupby("label", sort=False):
            ax.plot(
                frame["iso_week"].astype(str),
                frame["mean_ic"],
                marker="o",
                ms=3,
                lw=1.0,
                label=str(label),
            )
    ax.axhline(0.0, color="#777", lw=0.7)
    if "label" in weekly and weekly["label"].nunique():
        ax.legend(ncol=3, fontsize=7)
    ax.tick_params(axis="x", rotation=45)
    ax.set_title(f"{title_prefix}: weekly RankIC stability")
    figures["weekly_rank_ic"] = fig

    groups = tables["groups"].copy()
    fig, ax = plt.subplots(figsize=(11, 4))
    group_x = groups.get("group_id", pd.Series(groups.index, index=groups.index))
    for column in [value for value in groups if str(value).endswith("_bps")]:
        ax.plot(group_x, groups[column], lw=1.0, label=str(column))
    ax.axhline(0.0, color="#777", lw=0.7)
    if any(str(value).endswith("_bps") for value in groups):
        ax.legend(ncol=3, fontsize=7)
    if "factor_mean" in groups:
        factor_ax = ax.twinx()
        factor_ax.plot(
            group_x,
            groups["factor_mean"],
            color="#111",
            ls="--",
            lw=1.0,
            label="factor_mean",
        )
        factor_ax.set_ylabel("factor mean")
    ax.set_title(f"{title_prefix}: 40-group returns and factor mean")
    figures["groups"] = fig

    bins = tables["bins"].copy()
    fig, ax = plt.subplots(figsize=(11, 4))
    bin_x = bins.get("bin_id", pd.Series(bins.index, index=bins.index))
    for column in [value for value in bins if str(value).endswith("_bps")]:
        ax.plot(bin_x, bins[column], lw=1.0, label=str(column))
    ax.axhline(0.0, color="#777", lw=0.7)
    if any(str(value).endswith("_bps") for value in bins):
        ax.legend(ncol=3, fontsize=7)
    ax.set_title(f"{title_prefix}: 100 equal-width bin monotonicity")
    figures["bins"] = fig
    for figure in figures.values():
        figure.tight_layout()
    plt.show()
    return figures


def load_panel(start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """Load ok-status rows of all completed daily shards (optionally date-bounded)."""
    files = sorted(glob.glob(str(SHARD_DIR / "date=*.parquet")))
    if not files:
        raise FileNotFoundError(f"no shards under {SHARD_DIR}")
    frames = []
    for f in files:
        day = Path(f).stem.split("=", 1)[1]
        if (start and day < start) or (end and day > end):
            continue
        frames.append(pd.read_parquet(f))
    panel = pd.concat(frames, ignore_index=True)
    panel = panel[panel["factor_status"] == "ok"].copy()
    panel["date"] = panel["date"].astype(str)
    panel["code"] = panel["code"].astype(str)
    # drop legacy smoke shards / partial days that cannot form a cross-section
    day_counts = panel.groupby("date")["code"].size()
    panel = panel[panel["date"].isin(day_counts[day_counts >= MIN_NAMES].index)]
    return panel.reset_index(drop=True)


def load_formal_panel(
    start: str | None = None,
    end: str | None = None,
    columns: list[str] | None = None,
    *,
    output_root: str | Path | None = None,
    window_token: str | None = None,
    preregister_path: str | Path | None = None,
) -> pd.DataFrame:
    """Load schema-validated formal daily shards for one factor window."""

    resolved_output = Path(output_root) if output_root is not None else DEFAULT_OUTPUT_ROOT
    panel_shard_dir = (
        formal_panel_root(resolved_output, window_token=window_token) / "shards"
        if window_token is not None
        else FORMAL_PANEL_SHARD_DIR
    )
    files = sorted(panel_shard_dir.glob("date=*.parquet"))
    if not files:
        raise FileNotFoundError(f"no formal panel shards under {panel_shard_dir}")
    if columns is not None:
        if not isinstance(columns, list) or any(
            not isinstance(column, str) or not column for column in columns
        ):
            raise TypeError("formal panel columns must be a list of non-empty strings")
        requested_columns = list(dict.fromkeys(["code", "date", *columns]))
        requested_set = set(requested_columns)
    else:
        requested_columns = None
        requested_set: set[str] | None = None

    expected_columns = list(pq.read_schema(files[0]).names)
    if not {"code", "date"}.issubset(expected_columns):
        raise ValueError(f"formal panel shard {files[0].name} missing code/date")
    primary_read_columns = (
        expected_columns
        if requested_set is None
        else [
            "code",
            "date",
            *[
                column
                for column in expected_columns
                if column in requested_set and column not in {"code", "date"}
            ],
        ]
    )
    frames: list[pd.DataFrame] = []
    for path in files:
        day = path.stem.split("=", 1)[1]
        if (start and day < start) or (end and day > end):
            continue
        shard_columns = list(pq.read_schema(path).names)
        if not {"code", "date"}.issubset(shard_columns):
            raise ValueError(f"formal panel shard {path.name} missing code/date")
        if shard_columns != expected_columns:
            raise ValueError(f"formal panel shard schema drift: {path.name}")
        frame = pd.read_parquet(path, columns=primary_read_columns)
        frame["date"] = frame["date"].astype(str)
        frame["code"] = frame["code"].astype(str).str.zfill(6)
        if not frame["date"].eq(day).all():
            raise ValueError(f"formal panel shard date mismatch: {path.name}")
        frames.append(frame)
    if not frames:
        if requested_columns is None:
            return pd.DataFrame(columns=expected_columns)
        panel = pd.DataFrame(columns=primary_read_columns)
    else:
        panel = pd.concat(frames, ignore_index=True)
    if panel.duplicated(["code", "date"]).any():
        raise ValueError("formal panel shards contain duplicate code-date keys")
    for processor_id in FORMAL_STAGE2_PROCESSORS:
        stage2_dir = formal_stage2_root(
            resolved_output,
            processor_id,
            window_token=window_token,
        ) / "shards"
        stage2_files = sorted(stage2_dir.glob("date=*.parquet"))
        if not stage2_files:
            continue
        first_stage2_columns = list(pq.read_schema(stage2_files[0]).names)
        if not {"code", "date"}.issubset(first_stage2_columns):
            raise ValueError(
                f"formal stage-2 shard {stage2_files[0].name} missing code/date"
            )
        stage2_formal_schema = [
            column for column in first_stage2_columns if "__" in str(column)
        ]
        selected_formal = (
            stage2_formal_schema
            if requested_set is None
            else [
                column
                for column in stage2_formal_schema
                if column in requested_set
            ]
        )
        if requested_set is not None and not selected_formal:
            continue
        stage2_frames: list[pd.DataFrame] = []
        for path in stage2_files:
            day = path.stem.split("=", 1)[1]
            if (start and day < start) or (end and day > end):
                continue
            shard_columns = list(pq.read_schema(path).names)
            if not {"code", "date"}.issubset(shard_columns):
                raise ValueError(f"formal stage-2 shard {path.name} missing code/date")
            formal = [column for column in shard_columns if "__" in str(column)]
            if formal != stage2_formal_schema:
                raise ValueError(f"formal stage-2 shard schema drift: {path.name}")
            selected = pd.read_parquet(
                path,
                columns=["code", "date", *selected_formal],
            )
            selected["date"] = selected["date"].astype(str)
            selected["code"] = selected["code"].astype(str).str.zfill(6)
            if not selected["date"].eq(day).all():
                raise ValueError(f"formal stage-2 shard date mismatch: {path.name}")
            stage2_frames.append(selected)
        if stage2_frames or requested_set is not None:
            if stage2_frames:
                stage2 = pd.concat(stage2_frames, ignore_index=True)
            else:
                stage2 = pd.DataFrame(columns=["code", "date", *selected_formal])
            if stage2.duplicated(["code", "date"]).any():
                raise ValueError(f"{processor_id} contains duplicate code-date keys")
            overlap = (set(panel.columns) & set(stage2.columns)) - {"code", "date"}
            if overlap:
                raise ValueError(f"{processor_id} duplicates formal columns: {sorted(overlap)}")
            panel = panel.merge(stage2, on=["code", "date"], how="left", validate="one_to_one")
    active_columns, blocked_columns = _formal_inventory_columns(
        window_token=window_token,
        preregister_path=preregister_path,
    )
    if requested_columns is not None:
        missing = [
            column for column in requested_columns if column not in panel.columns
        ]
        if missing:
            raise RuntimeError(
                "formal column is not produced yet: " + ", ".join(missing)
            )
        requested_blocked = [
            column for column in blocked_columns if column in requested_set
        ]
        blocked_with_values = [
            column
            for column in requested_blocked
            if panel[column].notna().any()
        ]
        if blocked_with_values:
            raise ValueError(
                f"blocked formal columns contain values: {blocked_with_values}"
            )
        return panel.loc[:, requested_columns].sort_values(
            ["date", "code"], kind="mergesort"
        ).reset_index(drop=True)

    inventory = [*active_columns, *blocked_columns]
    for column in inventory:
        if column not in panel.columns:
            panel[column] = np.nan
    blocked_with_values = [
        column for column in blocked_columns if panel[column].notna().any()
    ]
    if blocked_with_values:
        raise ValueError(
            f"blocked formal columns contain values: {blocked_with_values}"
        )
    nonformal = [column for column in panel.columns if column not in set(inventory)]
    panel = panel.loc[:, [*nonformal, *active_columns, *blocked_columns]]
    return panel.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)


def _formal_inventory_columns(
    *,
    window_token: str | None = None,
    preregister_path: str | Path | None = None,
) -> tuple[list[str], list[str]]:
    source = Path(preregister_path or FORMAL_PREREGISTER_PATH)
    document = load_preregister_document(source)
    if document.get("study_exclusions"):
        document = apply_study_exclusions(document)
    if not isinstance(document, dict) or not isinstance(document.get("records"), list):
        raise ValueError("formal preregister records are unavailable")
    active: list[str] = []
    blocked: list[str] = []
    for record in document["records"]:
        status = str(record.get("status", ""))
        column = str(record.get("formal_column", ""))
        if window_token is not None:
            column = render_formal_column_for_window(column, window_token)
        if status in ACTIVE_FORMAL_STATUSES:
            active.append(column)
        elif status == "blocked":
            blocked.append(column)
    if not active or len(active) != len(set(active)) or len(blocked) != len(set(blocked)):
        raise ValueError("formal preregister active/blocked inventory is invalid")
    return active, blocked


def factor_columns(panel: pd.DataFrame) -> list[str]:
    return sorted(c for c in panel.columns if c.startswith("attn__") and c.endswith("_share"))


def _price_mats() -> dict[str, pd.DataFrame]:
    """date x code matrices for close/open/suspended, cached per kernel."""
    if _PRICE_CACHE:
        return _PRICE_CACHE
    files = sorted(glob.glob(PRICE_GLOB, recursive=True))
    px = pd.concat(
        [pd.read_parquet(f, columns=["code", "date", "open_adj", "close_adj", "is_suspended"]) for f in files],
        ignore_index=True,
    )
    px["date"] = px["date"].astype(str)
    px = px.drop_duplicates(subset=["code", "date"], keep="last")
    _PRICE_CACHE["close"] = px.pivot(index="date", columns="code", values="close_adj").sort_index()
    _PRICE_CACHE["open"] = px.pivot(index="date", columns="code", values="open_adj").sort_index()
    susp = px.pivot(index="date", columns="code", values="is_suspended").sort_index()
    _PRICE_CACHE["susp"] = susp.astype(object).fillna(True).astype(bool)
    return _PRICE_CACHE


def build_labels(days: list[str]) -> pd.DataFrame:
    """Build the historical ret_cc/co/oc labels for explicit legacy use."""
    m = _price_mats()
    close, open_, susp = m["close"], m["open"], m["susp"]
    out = {}
    for h in HORIZONS:
        bad_t = susp
        bad_h = susp.shift(-h).astype(object).fillna(True).astype(bool)
        bad_1 = susp.shift(-1).astype(object).fillna(True).astype(bool)
        out[f"ret_cc_{h}d"] = (close.shift(-h) / close - 1.0).mask(bad_t | bad_h)
        out[f"ret_co_{h}d"] = (open_.shift(-h) / close - 1.0).mask(bad_t | bad_h)
        out[f"ret_oc_{h}d"] = (close.shift(-h) / open_.shift(-1) - 1.0).mask(bad_1 | bad_h)
    cols = []
    for name, mat in out.items():
        s = mat.loc[mat.index.isin(days)].stack(future_stack=True)
        s.name = name
        cols.append(s)
    lab = pd.concat(cols, axis=1).reset_index()
    lab.columns = ["date", "code"] + list(out.keys())
    lab["date"] = lab["date"].astype(str)
    lab["code"] = lab["code"].astype(str)
    return lab


def load_formal9_labels(
    days: list[str] | tuple[str, ...] | None = None,
) -> pd.DataFrame:
    """Load completed PLAN §7 daily shards, including ten auditable prices."""

    specs = load_formal_evaluation_specs(FORMAL_EVALUATION_CONFIG)
    spec = specs.label_families["formal9_d1_1030_v1"]
    metadata = _metadata_from_spec(spec, shard_root=FORMAL_LABEL_SHARD_DIR)
    return _load_label_shards(metadata, days=days)


def label_family_metadata(
    family_id: str,
    *,
    evaluation_config: str | Path = FORMAL_EVALUATION_CONFIG,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
) -> LabelFamilyMetadata:
    specs = load_formal_evaluation_specs(evaluation_config)
    try:
        spec = specs.label_families[str(family_id)]
    except KeyError as exc:
        raise ValueError(f"unknown label family: {family_id!r}") from exc
    shard_root = (
        formal_label_root(output_root) / "shards"
        if isinstance(spec, FormalLabelSpec)
        else intraday_label_root(output_root, spec.family_id) / "shards"
    )
    return _metadata_from_spec(spec, shard_root=shard_root)


def load_label_family(
    family_id: str,
    days: list[str] | tuple[str, ...] | None = None,
    *,
    evaluation_config: str | Path = FORMAL_EVALUATION_CONFIG,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
) -> pd.DataFrame:
    """Load one configured label family with its exact declared schema."""

    metadata = label_family_metadata(
        family_id,
        evaluation_config=evaluation_config,
        output_root=output_root,
    )
    return _load_label_shards(metadata, days=days)


def _metadata_from_spec(
    spec: FormalLabelSpec | IntradayLabelSpec,
    *,
    shard_root: Path,
) -> LabelFamilyMetadata:
    returns = tuple(spec.return_columns)
    if not returns:
        raise ValueError(f"label family {spec.family_id!r} has no return columns")
    preferred = "ret_d2_close_from_d1_1030_close"
    default = preferred if preferred in returns else returns[0]
    return LabelFamilyMetadata(
        family_id=spec.family_id,
        schema_version=spec.schema_version,
        shard_root=Path(shard_root),
        price_columns=tuple(spec.price_columns),
        return_columns=returns,
        nw_lags=dict(spec.nw_lags),
        default_dist_label=default,
        default_daily_label=default,
        spec_hash=spec.spec_hash,
    )


def _load_label_shards(
    metadata: LabelFamilyMetadata,
    *,
    days: list[str] | tuple[str, ...] | None = None,
) -> pd.DataFrame:
    requested = {str(day) for day in days} if days is not None else None
    files = sorted(metadata.shard_root.glob("date=*.parquet"))
    if not files:
        raise FileNotFoundError(f"no label shards under {metadata.shard_root}")
    required = [
        "code",
        "date",
        *metadata.price_columns,
        *metadata.return_columns,
    ]
    frames: list[pd.DataFrame] = []
    for path in files:
        shard_day = path.stem.split("=", 1)[1]
        if requested is not None and shard_day not in requested:
            continue
        frame = pd.read_parquet(path)
        missing = sorted(set(required).difference(frame.columns))
        if missing:
            raise ValueError(f"label shard {path.name} missing columns: {missing}")
        frame = frame.loc[:, required].copy()
        frame["date"] = pd.to_datetime(
            frame["date"], errors="coerce"
        ).dt.strftime("%Y-%m-%d")
        if frame["date"].isna().any() or not frame["date"].eq(shard_day).all():
            raise ValueError(f"label shard date mismatch: {path.name}")
        frame["code"] = frame["code"].astype(str).str.zfill(6)
        frames.append(frame)
    labels = (
        pd.concat(frames, ignore_index=True)
        if frames
        else pd.DataFrame(columns=required)
    )
    if labels.duplicated(["code", "date"]).any():
        raise ValueError("label shards contain duplicate code-date keys")
    labels = labels.sort_values(["date", "code"], kind="mergesort").reset_index(
        drop=True
    )
    labels.attrs["label_family_metadata"] = metadata
    return labels


def _normalise_factor(factor: pd.DataFrame | pd.Series) -> pd.DataFrame:
    if isinstance(factor, pd.Series):
        df = factor.reset_index()
        df.columns = ["code", "date", "value"] if df.shape[1] == 3 else df.columns
    else:
        df = factor.copy()
    missing = {"code", "date", "value"} - set(df.columns)
    if missing:
        raise ValueError(f"factor needs columns code/date/value, missing {missing}")
    df["code"] = df["code"].astype(str)
    df["date"] = df["date"].astype(str)
    return df[["code", "date", "value"]]


NW_LAGS = {1: 1, 2: 2, 3: 4}  # PLAN 13: fixed Newey-West lags per horizon
EW_BINS = 100


def _nw_tstat(ics: pd.Series, lag: int) -> float:
    """Newey-West t-stat of the mean of a daily IC series (Bartlett kernel)."""
    x = ics.dropna().to_numpy(dtype=float)
    n = len(x)
    if n < 3:
        return np.nan
    mu = x.mean()
    e = x - mu
    s = float(e @ e) / n
    for j in range(1, min(lag, n - 1) + 1):
        gamma = float(e[j:] @ e[:-j]) / n
        s += 2.0 * (1.0 - j / (lag + 1.0)) * gamma
    if s <= 0:
        return np.nan
    return mu / np.sqrt(s / n)


def _label_lag(label: str, nw_lags: Mapping[str, int] | None = None) -> int:
    if nw_lags is not None:
        if label not in nw_lags:
            raise ValueError(f"label metadata has no Newey-West lag for {label!r}")
        lag = int(nw_lags[label])
        if lag <= 0:
            raise ValueError(f"Newey-West lag must be positive for {label!r}")
        return lag
    legacy = re.fullmatch(r"ret_(?:cc|co|oc)_([123])d", label)
    if legacy:
        return NW_LAGS[int(legacy.group(1))]
    formal = re.fullmatch(r"ret_d([234])_(?:open|close|vwap)_from_d1_1030_close", label)
    if formal:
        return NW_LAGS[int(formal.group(1)) - 1]
    raise ValueError(f"unknown label horizon: {label}")


def evaluate(
    factor: pd.DataFrame | pd.Series,
    name: str = "factor",
    plots: bool = True,
    groups: int = 40,
    dist_label: str | None = None,
    daily_label: str | None = None,
    save_dir: str | Path | None = None,
    labels: str = "formal9",
    evaluation_config: str | Path = FORMAL_EVALUATION_CONFIG,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
    label_data: pd.DataFrame | None = None,
    label_metadata_value: LabelFamilyMetadata | None = None,
) -> dict[str, pd.DataFrame]:
    """Evaluate one factor against formal9, legacy, or a configured family.

    Returns a dict of tables:
      summary      per label: mean/ICIR/pos-share of daily Spearman RankIC,
                   metadata-driven Newey-West t, naive t, Pearson mean
      daily        per date x label: n, rank_ic, pearson_ic
      weekly       ISO-week stability: mean RankIC, pos-day share, n_days
      groups       40 average-rank quantile groups: avg size, factor mean,
                   mean forward return (bps) and label NA rate for every label
      bins         100 equal-width bins (fixed [0,1] for share factors, else
                   min-max), pooled: count and mean returns; empty bins kept
      diagnostics  per-day cross-section health: zero share, unique values,
                   max tie share (summarised mean/min/max over days)
      availability label NA rate per label over the factor's stock-days
    RankIC is primary; nothing is annualised. Exploratory output — outside the
    preregistered PLAN 13 report.
    """
    fac = _normalise_factor(factor)
    if fac.duplicated(["code", "date"]).any():
        raise ValueError("factor contains duplicate code-date keys")
    days = sorted(fac["date"].unique())
    panel_sample_count = int(len(fac))
    factor_sample_count = int(fac["value"].notna().sum())
    factor_coverage = (
        factor_sample_count / panel_sample_count if panel_sample_count else np.nan
    )
    if labels == "formal9":
        lab = label_data.copy() if label_data is not None else load_formal9_labels(days)
        metadata = label_metadata_value or _metadata_from_spec(
            load_formal_evaluation_specs(evaluation_config).label_families["formal9_d1_1030_v1"],
            shard_root=FORMAL_LABEL_SHARD_DIR,
        )
        label_order = list(metadata.return_columns)
        label_lags = dict(metadata.nw_lags)
        dist_label = dist_label or metadata.default_dist_label
        daily_label = daily_label or metadata.default_daily_label
    elif labels == "legacy":
        lab = build_labels(days)
        label_order = [f"ret_{family}_{horizon}d" for family in FAMILIES for horizon in HORIZONS]
        label_lags = {label: _label_lag(label) for label in label_order}
        dist_label = dist_label or "ret_cc_1d"
        daily_label = daily_label or "ret_co_1d"
    else:
        metadata = label_metadata_value or label_family_metadata(
            labels,
            evaluation_config=evaluation_config,
            output_root=output_root,
        )
        lab = (
            label_data.copy()
            if label_data is not None
            else load_label_family(
                labels,
                days,
                evaluation_config=evaluation_config,
                output_root=output_root,
            )
        )
        label_order = list(metadata.return_columns)
        label_lags = dict(metadata.nw_lags)
        dist_label = dist_label or metadata.default_dist_label
        daily_label = daily_label or metadata.default_daily_label
    missing_labels = sorted(set(label_order).difference(lab.columns))
    if missing_labels:
        raise ValueError(f"label table missing expected columns: {missing_labels}")
    lab = lab.loc[:, ["code", "date", *label_order]]
    merged = fac.merge(lab, on=["code", "date"], how="left", validate="one_to_one")
    label_cols = label_order

    # ---- daily cross-sectional IC (Spearman primary, Pearson auxiliary) ----
    rows = []
    diag_rows = []
    for day, g in merged.groupby("date"):
        x = g["value"]
        xn = x.dropna()
        if len(xn):
            vc_max = xn.value_counts().iloc[0]
            diag_rows.append((day, len(xn), float((xn == 0).mean()), int(xn.nunique()), float(vc_max / len(xn))))
        for lc in label_cols:
            y = g[lc]
            ok = x.notna() & y.notna()
            n = int(ok.sum())
            if n >= MIN_NAMES:
                r_ic = x[ok].corr(y[ok], method="spearman")
                p_ic = x[ok].corr(y[ok], method="pearson")
            else:
                r_ic, p_ic = np.nan, np.nan
            rows.append((day, lc, n, r_ic, p_ic))
    daily = pd.DataFrame(rows, columns=["date", "label", "n", "rank_ic", "pearson_ic"])
    diagnostics_daily = pd.DataFrame(
        diag_rows, columns=["date", "n", "zero_share", "n_unique", "max_tie_share"]
    )
    diagnostics = diagnostics_daily[["n", "zero_share", "n_unique", "max_tie_share"]].agg(["mean", "min", "max"]).T
    diagnostics.index.name = "metric"

    # ---- per-label summary ----
    def _summ(g: pd.DataFrame) -> pd.Series:
        ics = g["rank_ic"].dropna()
        std = ics.std(ddof=1)
        ok = len(ics) > 1 and std > 0
        return pd.Series({
            "n_days": len(ics),
            "sample_count": int(g["n"].sum()),
            "coverage": (
                float(g["n"].sum()) / factor_sample_count
                if factor_sample_count
                else np.nan
            ),
            "mean_ic": ics.mean(),
            "std_ic": std,
            "icir_raw": ics.mean() / std if ok else np.nan,
            "pos_share": (ics > 0).mean() if len(ics) else np.nan,
            "t_naive": ics.mean() / std * np.sqrt(len(ics)) if ok else np.nan,
            "t_nw": _nw_tstat(
                g.set_index("date")["rank_ic"].sort_index(),
                _label_lag(str(g.name), label_lags),
            ),
            "mean_pearson": g["pearson_ic"].mean(),
        })

    summary = daily.groupby("label").apply(_summ, include_groups=False).reset_index()
    summary["label"] = pd.Categorical(summary["label"], label_order)
    summary = summary.sort_values("label").reset_index(drop=True)

    # ---- ISO-week stability ----
    dd = daily.copy()
    iso = pd.to_datetime(dd["date"]).dt.isocalendar()
    dd["iso_week"] = iso["year"].astype(str) + "-W" + iso["week"].astype(str).str.zfill(2)
    weekly = (
        dd.dropna(subset=["rank_ic"])
        .groupby(["iso_week", "label"])
        .agg(mean_ic=("rank_ic", "mean"), pos_share=("rank_ic", lambda s: (s > 0).mean()), n_days=("rank_ic", "size"))
        .reset_index()
    )

    # ---- 40 average-rank quantile groups (grouping precedes label dropna) ----
    merged["grp"] = merged.groupby("date")["value"].transform(
        lambda s: pd.qcut(s.rank(method="average"), groups, labels=False, duplicates="drop")
    )
    valid_merged = merged.dropna(subset=["value"]).copy()
    n_days = merged["date"].nunique()
    g_size = valid_merged.groupby("grp")["code"].size() / n_days
    g_fac = valid_merged.groupby("grp")["value"].mean()
    grp = pd.DataFrame({"avg_size": g_size, "factor_mean": g_fac})
    for lc in label_order:
        grp[f"{lc}_bps"] = valid_merged.groupby("grp")[lc].mean() * 1e4
        grp[f"{lc}_na"] = valid_merged.groupby("grp")[lc].apply(
            lambda s: s.isna().mean()
        )
    grp.index.name = "group_id"

    # ---- 100 equal-width bins, pooled, empty bins kept ----
    v = valid_merged["value"]
    in_unit = bool(v.empty or (v.min() >= 0 and v.max() <= 1))
    lo, hi = (0.0, 1.0) if in_unit else (float(v.min()), float(v.max()))
    if lo == hi:
        hi = lo + 1.0
    edges = np.linspace(lo, hi, EW_BINS + 1)
    valid_merged["bin"] = np.clip(
        np.digitize(v, edges[1:-1]), 0, EW_BINS - 1
    )
    bins = pd.DataFrame(index=pd.RangeIndex(EW_BINS, name="bin_id"))
    bins["left_edge"] = edges[:-1]
    counts = valid_merged.groupby("bin")["code"].size()
    bins["count"] = counts.reindex(bins.index).fillna(0).astype(int)
    for lc in label_order:
        bins[f"{lc}_bps"] = (
            valid_merged.groupby("bin")[lc].mean() * 1e4
        ).reindex(bins.index)

    # ---- label availability audit ----
    availability = pd.DataFrame({
        "na_share": (
            valid_merged[label_order].isna().mean()
            if factor_sample_count
            else pd.Series(np.nan, index=label_order)
        ),
        "n_obs": valid_merged[label_order].notna().sum(),
        "factor_sample_count": factor_sample_count,
        "panel_sample_count": panel_sample_count,
        "factor_coverage": factor_coverage,
    })
    availability.index.name = "label"

    out = {
        "summary": summary, "daily": daily, "weekly": weekly, "groups": grp,
        "bins": bins, "diagnostics": diagnostics, "availability": availability,
    }
    if plots and factor_sample_count:
        _charts(
            name,
            out,
            merged,
            dist_label,
            daily_label,
            save_dir,
            label_order,
            label_lags,
        )
    return out


# ---- chart styling: colour = target/family, linestyle = horizon -------------
FAMILY_COLORS = {
    "cc": "#31629f",
    "co": "#e08214",
    "oc": "#2f9e63",
    "open": "#e08214",
    "close": "#31629f",
    "vwap": "#2f9e63",
    "label": "#7656a5",
}
HZ_LS = {1: "-", 2: "--", 3: ":"}


def _label_parts(label: str) -> tuple[str, int]:
    legacy = re.fullmatch(r"ret_(cc|co|oc)_([123])d", label)
    if legacy:
        return legacy.group(1), int(legacy.group(2))
    formal = re.fullmatch(r"ret_d([234])_(open|close|vwap)_from_d1_1030_close", label)
    if formal:
        return formal.group(2), int(formal.group(1)) - 1
    return "label", 1


def _finish(fig, save_dir, name: str, chart: str) -> None:
    fig.tight_layout()
    if save_dir is not None:
        d = Path(save_dir)
        d.mkdir(parents=True, exist_ok=True)
        fig.savefig(d / f"{name}__{chart}.png", dpi=120)
    plt.show()


def _charts(
    name,
    out,
    merged,
    dist_label,
    daily_label,
    save_dir,
    label_order,
    label_lags,
) -> None:
    summary, daily = out["summary"], out["daily"]
    grp, bins, av = out["groups"], out["bins"], out["availability"]
    dates = sorted(daily["date"].unique())
    xpos = list(range(len(dates)))

    # 1) quantile-group mean forward return for the configured family
    fig, ax = plt.subplots(figsize=(10, 5))
    for lc in label_order:
        fam, hz = _label_parts(lc)
        ax.plot(grp.index, grp[f"{lc}_bps"], color=FAMILY_COLORS[fam], ls=HZ_LS[hz], lw=1.5, label=lc)
    ax.axhline(0, color="#999", lw=0.5)
    ax.legend(ncol=3, fontsize=8, framealpha=0.9)
    ax.set_xlabel("factor quantile group (low → high)")
    ax.set_ylabel("mean forward return (bps)")
    ax.set_title(
        f"{name}: {len(grp)}-group mean forward return, "
        f"{len(label_order)} configured label(s)",
        fontsize=10,
    )
    _finish(fig, save_dir, name, "group_returns_all_labels")

    # 2) factor distribution + mean return by factor value (shared factor-value axis)
    width = float(bins["left_edge"].iloc[1] - bins["left_edge"].iloc[0])
    centers = bins["left_edge"].to_numpy() + width / 2.0
    occupied = bins["count"].to_numpy() >= 5  # ignore stray outlier bins when framing
    if not occupied.any():
        occupied = bins["count"].to_numpy() > 0
    lo_x = centers[occupied].min() - 2 * width
    hi_x = centers[occupied].max() + 2 * width
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(10, 8), sharex=True, gridspec_kw={"height_ratios": [1.0, 1.5]}
    )
    hist_kw = dict(
        width=width, edgecolor="#31629f", linewidth=0.8,
        facecolor=(0.192, 0.384, 0.624, 0.15), align="center",
    )
    ax1.bar(centers, bins["count"], **hist_kw)
    ax1.set_ylabel("stock-day count")
    ax1.set_title(f"{name}: factor distribution (top) and mean {dist_label} by factor value (bottom)", fontsize=10)
    shown = bins["count"] >= 5  # tiny bins give wild means; full table remains in res["bins"]
    ax2.bar(centers[shown.to_numpy()], bins.loc[shown, f"{dist_label}_bps"], **hist_kw)
    ax2.axhline(0, color="#999", lw=0.6)
    ax2.set_xlim(lo_x, hi_x)
    ax2.set_xlabel("factor value")
    ax2.set_ylabel(f"{dist_label} (bps)")
    _finish(fig, save_dir, name, "distribution_and_bins")

    # 3) daily RankIC (primary label) above all-label cumulative, shared date axis
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(10, 8), sharex=True, gridspec_kw={"height_ratios": [1.0, 1.2]}
    )
    d = daily[daily["label"] == daily_label].set_index("date")["rank_ic"].reindex(dates).fillna(0)
    ax1.bar(xpos, d.values, color=["#c44" if v < 0 else "#2a7" for v in d.values])
    ax1.plot(xpos, d.cumsum().values, color="#333", lw=1.5)
    ax1.axhline(0, color="#999", lw=0.5)
    ax1.set_ylabel(f"daily RankIC ({daily_label})")
    ax1.set_title(
        f"{name}: daily RankIC vs {daily_label} + cumulative (top); "
        f"cumulative RankIC for {len(label_order)} configured label(s) (bottom)",
        fontsize=10,
    )
    for lc in label_order:
        fam, hz = _label_parts(lc)
        s = daily[daily["label"] == lc].set_index("date")["rank_ic"].reindex(dates).fillna(0).cumsum()
        ax2.plot(xpos, s.values, color=FAMILY_COLORS[fam], ls=HZ_LS[hz], lw=1.6, label=lc)
    ax2.axhline(0, color="#999", lw=0.5)
    ax2.legend(ncol=3, fontsize=8, framealpha=0.9)
    ax2.set_ylabel("cumulative RankIC")
    ax2.set_xticks(xpos)
    ax2.set_xticklabels([s[5:] for s in dates], rotation=90, fontsize=7)
    _finish(fig, save_dir, name, "daily_and_cumulative_ic")

    # 4) label summaries, 2x2: mean IC / NW t / target-family comparison / NA share
    fig, axes = plt.subplots(2, 2, figsize=(13, 8))

    ax = axes[0, 0]
    s = summary.set_index("label")["mean_ic"]
    ax.bar(range(len(s)), s.values, color=[FAMILY_COLORS[_label_parts(str(l))[0]] for l in s.index])
    ax.set_xticks(range(len(s)))
    ax.set_xticklabels(s.index, rotation=45, ha="right", fontsize=8)
    ax.axhline(0, color="#999", lw=0.5)
    ax.set_title("mean RankIC by label", fontsize=10)

    ax = axes[0, 1]
    t = summary.set_index("label")["t_nw"]
    ax.bar(range(len(t)), t.values, color=[FAMILY_COLORS[_label_parts(str(l))[0]] for l in t.index])
    ax.set_xticks(range(len(t)))
    ax.set_xticklabels(t.index, rotation=45, ha="right", fontsize=8)
    ax.axhline(2, color="#999", lw=0.7, ls="--")
    ax.axhline(-2, color="#999", lw=0.7, ls="--")
    ax.axhline(0, color="#999", lw=0.5)
    lags = "/".join(str(value) for value in sorted(set(label_lags.values())))
    ax.set_title(f"Newey-West t by label (configured lag {lags})", fontsize=10)

    ax = axes[1, 0]
    families = list(dict.fromkeys(_label_parts(label)[0] for label in label_order))
    horizons = sorted({_label_parts(label)[1] for label in label_order})
    xh = np.arange(len(horizons))
    width = 0.8 / max(len(families), 1)
    indexed = summary.set_index(summary["label"].astype(str))["mean_ic"]
    for offset, family in enumerate(families):
        positions = xh + (offset - (len(families) - 1) / 2.0) * width
        values = []
        for horizon in horizons:
            matching = [
                label
                for label in label_order
                if _label_parts(label) == (family, horizon)
            ]
            values.append(float(indexed.get(matching[0], np.nan)) if matching else np.nan)
        ax.bar(
            positions,
            values,
            width=width,
            label=family,
            color=FAMILY_COLORS[family],
        )
    ax.set_xticks(xh)
    ax.set_xticklabels([f"h{h}" for h in horizons])
    ax.axhline(0, color="#999", lw=0.5)
    ax.legend(fontsize=9)
    ax.set_title("target-family mean RankIC", fontsize=10)

    ax = axes[1, 1]
    ax.bar(range(len(av)), av["na_share"].values, color="#a55")
    ax.set_xticks(range(len(av)))
    ax.set_xticklabels(av.index, rotation=45, ha="right", fontsize=8)
    ax.set_title("label NA share", fontsize=10)

    fig.suptitle(f"{name}: label summaries", fontsize=11)
    _finish(fig, save_dir, name, "label_summaries")
