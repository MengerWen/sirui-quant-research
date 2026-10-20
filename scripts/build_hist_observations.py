#!/usr/bin/env python3
"""Build frozen, window-isolated historical observations from replay artifacts.

The input directory contains causal derived shards named
``event_prestate.parquet``, ``lifecycle.parquet`` and
``market_impacts.parquet``.  This command never queries L2 again and rejects
all return, label, target, forward, future and IC-looking columns.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Sequence

import pandas as pd


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return (
        Path(configured).expanduser().resolve()
        if configured
        else Path(__file__).resolve().parents[1]
    )


REPO_ROOT = _repo_root()
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_evaluation_specs import load_formal_evaluation_specs  # noqa: E402
from algobench.formal_engine import (  # noqa: E402
    PreregisterCatalog,
    required_historical_baseline_kinds,
)
from algobench.formal_scorers import build_formal_scorer_registry  # noqa: E402
from algobench.formal_artifact_commit import resolve_artifact_components  # noqa: E402
from algobench.formal_day_buckets import DAY_BUCKET_SCHEMA_VERSION  # noqa: E402
from algobench.formal_derived_fragments import (  # noqa: E402
    HIST_OBSERVATION_FRAGMENT_KINDS,
    HIST_OBSERVATION_KIND_TO_FRAME,
)
from algobench.historical_baselines import (  # noqa: E402
    BASELINE_KINDS,
    HIST_OBSERVATION_PRIMITIVE_COLUMNS,
    HistoricalObservationPrimitives,
    HistoricalObservationResult,
    build_hist_observations,
    finalize_hist_observation_primitives,
    write_hist_observations,
)
from algobench.paths import (  # noqa: E402
    DEFAULT_FORMAL_EVALUATION_CONFIG,
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_OUTPUT_ROOT,
    formal_derived_day_bucket_window_root,
)


_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))", re.IGNORECASE
)
DERIVED_KINDS = ("event_prestate", "lifecycle", "market_impacts")


def load_derived_kind(root: str | Path, kind: str) -> pd.DataFrame:
    if kind not in DERIVED_KINDS:
        raise ValueError(f"unsupported derived observation kind: {kind!r}")
    source = Path(root).expanduser().resolve()
    paths = sorted(source.rglob(f"{kind}.parquet"))
    if not paths:
        raise FileNotFoundError(f"no {kind}.parquet shards below {source}")
    frame = pd.concat([pd.read_parquet(path) for path in paths], ignore_index=True)
    forbidden = sorted(
        str(column)
        for column in frame.columns
        if _FORBIDDEN_COLUMN.search(str(column))
    )
    if forbidden:
        raise ValueError(f"{kind} contains forbidden outcome columns: {forbidden}")
    return frame


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_committed_observation_primitives(
    output_root: str | Path,
    *,
    window_spec,
    included_kinds: Sequence[str] = BASELINE_KINDS,
) -> HistoricalObservationPrimitives:
    """Read each committed day-bucket component once for one exact window."""

    root = formal_derived_day_bucket_window_root(
        output_root, window_token=window_spec.output_token
    )
    selected_kinds = tuple(included_kinds)
    parts: dict[str, list[pd.DataFrame]] = {
        kind: [] for kind in selected_kinds
    }
    manifests = sorted(root.glob("date=*/manifest.json"))
    if not manifests:
        raise FileNotFoundError(f"no committed day buckets below {root}")
    for manifest_path in manifests:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if payload.get("artifact_schema_version") != DAY_BUCKET_SCHEMA_VERSION:
            raise ValueError(f"unsupported day bucket schema: {manifest_path}")
        metadata = payload.get("metadata")
        expected = {
            "factor_window_id": window_spec.window_id,
            "factor_window_token": window_spec.output_token,
            "factor_window_spec_hash": window_spec.spec_hash,
            "return_labels_read": False,
        }
        if not isinstance(metadata, dict) or any(
            metadata.get(key) != value for key, value in expected.items()
        ):
            raise ValueError(
                f"historical observation day bucket window mismatch: {manifest_path}"
            )
        components = resolve_artifact_components(
            manifest_path.parent,
            expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION,
        )
        excluded_fragment_kinds = {
            fragment_kind
            for fragment_kind, frame_kind in HIST_OBSERVATION_KIND_TO_FRAME.items()
            if frame_kind not in selected_kinds
        }
        if any(
            name.startswith(f"{fragment_kind}__")
            for name in components
            for fragment_kind in excluded_fragment_kinds
        ):
            raise ValueError(
                f"day bucket contains excluded historical observations: {manifest_path}"
            )
        for fragment_kind in HIST_OBSERVATION_FRAGMENT_KINDS:
            frame_kind = HIST_OBSERVATION_KIND_TO_FRAME[fragment_kind]
            if frame_kind not in selected_kinds:
                continue
            selected = [
                path
                for name, path in components.items()
                if name.startswith(f"{fragment_kind}__")
            ]
            if not selected:
                raise ValueError(
                    f"day bucket is missing {fragment_kind}: {manifest_path}"
                )
            parts[frame_kind].extend(pd.read_parquet(path) for path in selected)
    frames = {
        kind: (
            pd.concat(values, ignore_index=True)
            if values
            else pd.DataFrame(columns=HIST_OBSERVATION_PRIMITIVE_COLUMNS[kind])
        ).loc[:, HIST_OBSERVATION_PRIMITIVE_COLUMNS[kind]]
        for kind in BASELINE_KINDS
        for values in (parts.get(kind, []),)
    }
    return HistoricalObservationPrimitives(
        activity=frames["activity"],
        cancel_intensity=frames["cancel_intensity"],
        lifetime=frames["lifetime"],
        response_latency=frames["response_latency"],
        window_spec=window_spec,
        included_kinds=selected_kinds,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument(
        "--source-output-root",
        type=Path,
        default=None,
        help=(
            "read-only output root containing committed day buckets; "
            "defaults to --output-root"
        ),
    )
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
    )
    parser.add_argument("--window-id", required=True)
    parser.add_argument(
        "--derived-root",
        type=Path,
        default=None,
        help="root containing causal event_prestate/lifecycle/market_impacts shards",
    )
    parser.add_argument("--liquidity-membership", type=Path, default=None)
    parser.add_argument("--observation-root", type=Path, default=None)
    parser.add_argument("--source-revision", default=None)
    parser.add_argument(
        "--registry",
        type=Path,
        default=DEFAULT_FORMAL_FACTOR_PREREGISTER,
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        specs = load_formal_evaluation_specs(args.evaluation_config)
        try:
            window_spec = specs.factor_windows[args.window_id]
        except KeyError as exc:
            raise ValueError(f"unknown window-id: {args.window_id!r}") from exc
        included_kinds = required_historical_baseline_kinds(
            PreregisterCatalog.from_path(
                args.registry,
                frozen_parameters_path=None,
            ),
            build_formal_scorer_registry(),
        )
        calibration_root = args.output_root / "calibration" / window_spec.window_id
        derived_root = args.derived_root or calibration_root / "sufficient" / "observation_primitives"
        liquidity_path = args.liquidity_membership or (
            args.output_root
            / "calibration"
            / "liquidity"
            / "liquidity_group_2026q2_calibweek_v1.parquet"
        )
        observation_root = args.observation_root or (
            calibration_root / "historical" / "observations"
        )
        source_output_root = args.source_output_root or args.output_root
        if included_kinds:
            liquidity = pd.read_parquet(liquidity_path)
        if not included_kinds:
            result = HistoricalObservationResult(
                *(pd.DataFrame() for _ in BASELINE_KINDS), window_spec, ())
        elif args.derived_root is None:
            result = finalize_hist_observation_primitives(
                load_committed_observation_primitives(
                    source_output_root,
                    window_spec=window_spec,
                    included_kinds=included_kinds,
                ),
                liquidity,
            )
            empty_kinds = sorted(
                kind for kind, frame in result.frames().items() if frame.empty
            )
            if empty_kinds:
                raise ValueError(
                    "committed historical observations are empty for: "
                    + ", ".join(empty_kinds)
                )
        else:
            market_impacts = (
                load_derived_kind(derived_root, "market_impacts")
                if "response_latency" in included_kinds
                else pd.DataFrame()
            )
            result = build_hist_observations(
                load_derived_kind(derived_root, "event_prestate"),
                load_derived_kind(derived_root, "lifecycle"),
                market_impacts,
                liquidity,
                window_spec=window_spec,
                included_kinds=included_kinds,
            )
        written = write_hist_observations(
            result,
            observation_root,
            source_revision=args.source_revision,
            liquidity_membership_hash=file_sha256(liquidity_path) if included_kinds else "",
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"historical observation build failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "window_id": window_spec.window_id,
                "window_spec_hash": window_spec.spec_hash,
                "row_counts": {
                    kind: int(len(frame)) for kind, frame in result.frames().items()
                },
                "baseline_kinds": list(result.included_kinds),
                "excluded_baseline_kinds": [
                    kind
                    for kind in BASELINE_KINDS
                    if kind not in result.included_kinds
                ],
                "written_paths": [str(path) for path in written],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
