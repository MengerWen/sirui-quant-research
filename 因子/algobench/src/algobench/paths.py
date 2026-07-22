from __future__ import annotations

import os
import re
import sys
from pathlib import Path


ALGOBENCH_ROOT = Path(__file__).resolve().parents[2]
RESEARCH_ROOT = ALGOBENCH_ROOT.parent
_DISCOVERED_WORKSPACE_ROOT = RESEARCH_ROOT.parent


def _environment_path(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    path = Path(value).expanduser() if value else fallback
    return path.resolve()


WORKSPACE_ROOT = _environment_path("SIRUI_REPO_ROOT", _DISCOVERED_WORKSPACE_ROOT)
RESEARCH_ROOT = (WORKSPACE_ROOT / "因子").resolve()
ALGOBENCH_ROOT = (RESEARCH_ROOT / "algobench").resolve()
DEFAULT_OUTPUT_ROOT = (
    _environment_path("SIRUI_OUTPUT_ROOT", WORKSPACE_ROOT / "outputs") / "algobench"
).resolve()
DEFAULT_CONFIG = ALGOBENCH_ROOT / "configs" / "default.yaml"
DEFAULT_FACTOR_REGISTRY = ALGOBENCH_ROOT / "configs" / "factor_registry.yaml"
DEFAULT_EVALV2_CONFIG = ALGOBENCH_ROOT / "configs" / "evalv2.yaml"
DEFAULT_FORMAL_LABEL_CONFIG = ALGOBENCH_ROOT / "configs" / "labels_d1_1030.yaml"
DEFAULT_FORMAL_EVALUATION_CONFIG = (
    ALGOBENCH_ROOT / "configs" / "formal_evaluation_windows_v1.yaml"
)
DEFAULT_FORMAL_FACTOR_PREREGISTER = WORKSPACE_ROOT / "PLAN" / "factor_preregister.yaml"
DEFAULT_FORMAL_PARAMS_FROZEN = ALGOBENCH_ROOT / "configs" / "params_set01_frozen.yaml"
DEFAULT_LOWLAT_SRC = RESEARCH_ROOT / "lowlat" / "src"
DEFAULT_SNAPSHOT_SRC = WORKSPACE_ROOT / "lv2_snapshot_workspace" / "src"
ATTENTION_PERIODS = ("m202507",)
DEFAULT_FORMAL_WINDOW_TOKEN = "win_0930_1030"
_FORMAL_WINDOW_TOKEN_RE = re.compile(r"^win_[0-9]{4}_[0-9]{4}$")


def resolve_path(value: str | Path, *, base: str | Path = ALGOBENCH_ROOT) -> Path:
    expanded = os.path.expandvars(os.fspath(value))
    if "${SIRUI_" in expanded:
        raise ValueError(f"unresolved Sirui environment variable in path: {value}")
    path = Path(expanded).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (Path(base) / path).resolve()


def ensure_on_path(path: str | Path) -> Path:
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(resolved)
    text = str(resolved)
    if text not in sys.path:
        sys.path.insert(0, text)
    return resolved


def ensure_reuse_paths(*, lowlat_src: str | Path | None = None, snapshot_src: str | Path | None = None) -> None:
    ensure_on_path(lowlat_src or DEFAULT_LOWLAT_SRC)
    ensure_on_path(snapshot_src or DEFAULT_SNAPSHOT_SRC)


def day_output_dir(output_root: str | Path, code: str, date: str) -> Path:
    return Path(output_root) / f"code={code}" / f"date={date}"


def lifecycle_path(output_root: str | Path, code: str, date: str) -> Path:
    return Path(output_root) / "lifecycle" / f"code={code}" / f"date={date}" / "lifecycle.parquet"


def formal_lifecycle_path(
    output_root: str | Path,
    code: str,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    """PLAN §2.3 lifecycle path, isolated from legacy lifecycle artifacts."""
    return (
        Path(output_root)
        / "lifecycle"
        / _formal_window_token(window_token)
        / f"code={code}"
        / f"date={date}"
        / "lifecycle.parquet"
    )


def flags_path(output_root: str | Path, code: str, date: str) -> Path:
    return Path(output_root) / "flags" / f"code={code}" / f"date={date}" / "order_flags.parquet"


def panel_day_path(output_root: str | Path) -> Path:
    return Path(output_root) / "panel" / "panel_stock_day.parquet"


def panel_day_wide_path(output_root: str | Path) -> Path:
    return Path(output_root) / "panel" / "panel_stock_day_wide.parquet"


def litepanel_manifest_path(output_root: str | Path) -> Path:
    return Path(output_root) / "panel" / "panel_stock_day_wide_manifest.md"


def panel_bucket_path(output_root: str | Path) -> Path:
    return Path(output_root) / "panel" / "panel_stock_bucket.parquet"


def eval_path(output_root: str | Path, name: str) -> Path:
    return Path(output_root) / "eval" / name


def evalv2_path(output_root: str | Path, name: str) -> Path:
    return Path(output_root) / "evalv2" / name


def scorecard_v2_path(output_root: str | Path) -> Path:
    return evalv2_path(output_root, "scorecard_v2.parquet")


def anchors_path(output_root: str | Path) -> Path:
    return Path(output_root) / "anchors"


def anchors_raw_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "raw"


def rqdata_raw_path(output_root: str | Path) -> Path:
    # Provider-neutral reference cache: written by anchors.l1_fetch (default,
    # company Doris l1) or anchors.rqdata_fetch (RQData fallback); the manifest
    # records the actual provider per batch.
    return anchors_raw_path(output_root) / "reference"


def rqdata_manifest_path(output_root: str | Path) -> Path:
    return rqdata_raw_path(output_root) / "manifest.md"


def rqdata_batch_manifest_path(output_root: str | Path) -> Path:
    return rqdata_raw_path(output_root) / "batch_manifest.jsonl"


def rqdata_preflight_path(output_root: str | Path) -> Path:
    return rqdata_raw_path(output_root) / "preflight.parquet"


def anchor_stock_day_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "anchor_stock_day.parquet"


def anchor_stock_static_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "anchor_stock_static.parquet"


def anchor_manifest_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "data_manifest.md"


def quant_seats_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "quant_seats.yaml"


def event_calendar_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "event_calendar.yaml"


def universe_wide_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "universe_wide.csv"


def calendar_wide_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "calendar_wide.csv"


def anchor_build_manifest_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "build_manifest.md"


def anchor_thresholds_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "daily_thresholds.parquet"


def quant_seat_scores_path(output_root: str | Path) -> Path:
    return anchors_path(output_root) / "quant_seat_scores.parquet"


def factor_registry_path() -> Path:
    return DEFAULT_FACTOR_REGISTRY


def evalv2_config_path() -> Path:
    return DEFAULT_EVALV2_CONFIG


def _attention_period(period: str) -> str:
    value = str(period)
    if value not in ATTENTION_PERIODS:
        allowed = "|".join(ATTENTION_PERIODS)
        raise ValueError(f"attention period must be one of {allowed}, got {value!r}")
    return value


def attention_root(output_root: str | Path) -> Path:
    return Path(output_root) / "attention"


def attention_price_root(output_root: str | Path) -> Path:
    return attention_root(output_root) / "prices"


def attention_adjusted_price_root(output_root: str | Path) -> Path:
    return attention_price_root(output_root) / "adjusted_daily"


def attention_adjusted_price_manifest_path(output_root: str | Path) -> Path:
    return attention_price_root(output_root) / "adjusted_price_manifest.jsonl"


def attention_price_smoke_root(output_root: str | Path) -> Path:
    return attention_price_root(output_root) / "live_smoke"


def attention_panel_shard_path(output_root: str | Path, date: str) -> Path:
    return attention_root(output_root) / "panel" / "shards" / f"date={date}.parquet"


def attention_panel_shard_manifest_path(output_root: str | Path, date: str) -> Path:
    return attention_root(output_root) / "panel" / "shards" / f"date={date}.manifest.json"


def attention_panel_snapshot_path(output_root: str | Path, period: str) -> Path:
    value = _attention_period(period)
    return attention_root(output_root) / "panel" / "snapshots" / f"period={value}" / "panel_stock_day_attention.parquet"


def attention_panel_period_manifest_path(output_root: str | Path, period: str) -> Path:
    value = _attention_period(period)
    return attention_root(output_root) / "panel" / "manifests" / f"panel_{value}.json"


def attention_panel_path(output_root: str | Path) -> Path:
    return attention_root(output_root) / "panel" / "panel_stock_day_attention.parquet"


def attention_label_path(output_root: str | Path, period: str) -> Path:
    value = _attention_period(period)
    return attention_root(output_root) / "labels" / f"period={value}" / "forward_returns_1d3d.parquet"


def attention_label_manifest_path(output_root: str | Path, period: str) -> Path:
    value = _attention_period(period)
    return attention_root(output_root) / "labels" / f"period={value}" / "label_manifest.json"


def attention_eval_path(output_root: str | Path, period: str, name: str) -> Path:
    value = _attention_period(period)
    return attention_root(output_root) / "eval" / f"period={value}" / name


def attention_report_path(output_root: str | Path) -> Path:
    return attention_root(output_root) / "ATTENTION_FACTOR_IC_1D3D_REPORT.md"


def formal_label_root(output_root: str | Path) -> Path:
    return Path(output_root) / "labels_d1_1030"


def formal_label_shard_path(output_root: str | Path, date: str) -> Path:
    return formal_label_root(output_root) / "shards" / f"date={date}.parquet"


def formal_label_shard_manifest_path(output_root: str | Path, date: str) -> Path:
    return formal_label_root(output_root) / "shards" / f"date={date}.manifest.json"


def formal_label_audit_path(output_root: str | Path) -> Path:
    return formal_label_root(output_root) / "audits" / "rqdata_vwap_units.json"


def intraday_label_root(output_root: str | Path, family_id: str) -> Path:
    value = str(family_id).strip()
    if not value or not re.fullmatch(r"[a-z0-9_]+", value):
        raise ValueError(f"invalid intraday label family_id: {family_id!r}")
    return Path(output_root) / "intraday_labels" / value


def intraday_label_shard_path(
    output_root: str | Path,
    family_id: str,
    date: str,
) -> Path:
    return intraday_label_root(output_root, family_id) / "shards" / f"date={date}.parquet"


def intraday_label_shard_manifest_path(
    output_root: str | Path,
    family_id: str,
    date: str,
) -> Path:
    return (
        intraday_label_root(output_root, family_id)
        / "shards"
        / f"date={date}.manifest.json"
    )


def formal_panel_root(
    output_root: str | Path,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    token = _formal_window_token(window_token)
    return Path(output_root) / f"panel_{token.replace('win_', 'win', 1)}"


def formal_panel_shard_path(
    output_root: str | Path,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return formal_panel_root(output_root, window_token=window_token) / "shards" / f"date={date}.parquet"


def formal_panel_telemetry_path(
    output_root: str | Path,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return formal_panel_root(output_root, window_token=window_token) / "shards" / f"date={date}.telemetry.json"


def formal_l2_availability_root(
    output_root: str | Path,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    """Small formal-run audit artifacts derived from the already-loaded L2 day."""

    return formal_panel_root(output_root, window_token=window_token) / "l2_availability"


def formal_l2_availability_path(
    output_root: str | Path,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return (
        formal_l2_availability_root(output_root, window_token=window_token)
        / f"date={date}"
        / "availability.parquet"
    )


def formal_l2_availability_manifest_path(
    output_root: str | Path,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return (
        formal_l2_availability_root(output_root, window_token=window_token)
        / f"date={date}"
        / "availability.manifest.json"
    )


def formal_pair_candidate_path(
    output_root: str | Path,
    code: str,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return (
        Path(output_root)
        / "pair_candidates"
        / _formal_window_token(window_token)
        / f"code={code}"
        / f"date={date}"
        / "components.parquet"
    )


def formal_pair_candidate_root(
    output_root: str | Path,
    code: str,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return formal_pair_candidate_path(
        output_root,
        code,
        date,
        window_token=window_token,
    ).parent


def formal_pair_candidate_staging_root(
    output_root: str | Path,
    *,
    window_token: str | None = None,
) -> Path:
    root = Path(output_root) / ".pair-candidate-staging"
    return root if window_token is None else root / _formal_window_token(window_token)


def formal_artifact_manifest_path(artifact_root: str | Path) -> Path:
    return Path(artifact_root) / "manifest.json"


def formal_artifact_generations_root(artifact_root: str | Path) -> Path:
    return Path(artifact_root) / "generations"


def formal_placebo_sufficient_root(
    output_root: str | Path,
    code: str,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return (
        Path(output_root)
        / "placebo_sufficient"
        / "placebo_sufficient_v1"
        / _formal_window_token(window_token)
        / f"code={code}"
        / f"date={date}"
    )


def formal_calibration_pair_sufficient_root(
    output_root: str | Path,
    code: str,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return (
        Path(output_root)
        / "calibration_pair_sufficient"
        / "calibration_pair_sufficient_v1"
        / _formal_window_token(window_token)
        / f"code={code}"
        / f"date={date}"
    )


def formal_derived_day_bucket_root(
    output_root: str | Path,
    date: str,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return (
        formal_derived_day_bucket_window_root(
            output_root,
            window_token=window_token,
        )
        / f"date={date}"
    )


def formal_derived_day_bucket_window_root(
    output_root: str | Path,
    *,
    window_token: str = DEFAULT_FORMAL_WINDOW_TOKEN,
) -> Path:
    return (
        Path(output_root)
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / _formal_window_token(window_token)
    )


def formal_stage2_root(
    output_root: str | Path,
    processor_id: str,
    *,
    window_token: str | None = None,
) -> Path:
    value = str(processor_id).strip()
    if value not in {"nonrandom_placebo_v1", "idiosyncratic_active_v1"}:
        raise ValueError(f"unsupported formal stage-2 processor: {processor_id!r}")
    root = Path(output_root) / "stage2" / value
    return root if window_token is None else root / _formal_window_token(window_token)


def formal_stage2_shard_path(
    output_root: str | Path,
    processor_id: str,
    date: str,
    *,
    window_token: str | None = None,
) -> Path:
    return formal_stage2_root(
        output_root,
        processor_id,
        window_token=window_token,
    ) / "shards" / f"date={date}.parquet"


def formal_stage2_manifest_path(
    output_root: str | Path,
    processor_id: str,
    date: str,
    *,
    window_token: str | None = None,
) -> Path:
    return formal_stage2_root(
        output_root,
        processor_id,
        window_token=window_token,
    ) / "shards" / f"date={date}.manifest.json"


def hist_baseline_root(
    output_root: str | Path,
    *,
    window_token: str | None = None,
) -> Path:
    root = Path(output_root) / "hist_baselines" / "hist_baseline_v1"
    return root if window_token is None else root / _formal_window_token(window_token)


def hist_baseline_day_root(
    output_root: str | Path,
    date: str,
    *,
    window_token: str | None = None,
) -> Path:
    return hist_baseline_root(
        output_root,
        window_token=window_token,
    ) / f"date={date}"


def hist_baseline_path(
    output_root: str | Path,
    date: str,
    kind: str,
    *,
    window_token: str | None = None,
) -> Path:
    value = str(kind).strip()
    if value not in {
        "activity",
        "cancel_intensity",
        "lifetime",
        "response_latency",
    }:
        raise ValueError(f"unsupported historical baseline kind: {kind!r}")
    return hist_baseline_day_root(
        output_root,
        date,
        window_token=window_token,
    ) / f"{value}.parquet"


def hist_baseline_manifest_path(
    output_root: str | Path,
    date: str,
    *,
    window_token: str | None = None,
) -> Path:
    return hist_baseline_day_root(
        output_root,
        date,
        window_token=window_token,
    ) / "manifest.json"


def hist_baseline_frozen_root(
    output_root: str | Path,
    *,
    window_token: str,
) -> Path:
    """Calibration-only lookup artifacts shared by all evaluation dates."""

    return hist_baseline_root(
        output_root,
        window_token=window_token,
    ) / "frozen"


def hist_baseline_frozen_path(
    output_root: str | Path,
    kind: str,
    *,
    window_token: str,
) -> Path:
    value = str(kind).strip()
    if value not in {
        "activity",
        "cancel_intensity",
        "lifetime",
        "response_latency",
    }:
        raise ValueError(f"unsupported historical baseline kind: {kind!r}")
    return hist_baseline_frozen_root(
        output_root,
        window_token=window_token,
    ) / f"{value}.parquet"


def hist_baseline_frozen_size_reference_path(
    output_root: str | Path,
    kind: str,
    *,
    window_token: str,
) -> Path:
    return hist_baseline_frozen_path(
        output_root,
        kind,
        window_token=window_token,
    ).with_name(f"{kind}_size_references.parquet")


def hist_baseline_frozen_manifest_path(
    output_root: str | Path,
    *,
    window_token: str,
) -> Path:
    return hist_baseline_frozen_root(
        output_root,
        window_token=window_token,
    ) / "MANIFEST.json"


def _formal_window_token(value: str) -> str:
    token = str(value).strip()
    path = Path(token)
    if (
        not _FORMAL_WINDOW_TOKEN_RE.fullmatch(token)
        or path.is_absolute()
        or ".." in path.parts
        or "/" in token
        or "\\" in token
    ):
        raise ValueError(f"invalid window_token: {value!r}")
    return token
