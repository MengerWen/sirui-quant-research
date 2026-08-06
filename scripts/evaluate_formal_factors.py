#!/usr/bin/env python3
"""Evaluate every formal factor against only its configured label binding."""

from __future__ import annotations

import argparse
import ast
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from typing import Mapping, Sequence

import pandas as pd
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
RESEARCH = ALGOBENCH_ROOT / "research"
for value in (SRC, RESEARCH):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

import factor_lab  # noqa: E402
from algobench.formal_evaluation_specs import (  # noqa: E402
    EvaluationBinding,
    FormalEvaluationSpecs,
    load_formal_evaluation_specs,
)
from algobench.formal_naming import render_formal_column_for_window  # noqa: E402
from algobench.formal_preregister_loader import (  # noqa: E402
    load_preregister_document,
    select_study_registry,
    study_scope_inventory,
)
from algobench.formal_study import (  # noqa: E402
    ALLOWED_EVALUATION_SCOPES,
    EXPECTED_EVALUATIONS,
)
from algobench.paths import (  # noqa: E402
    DEFAULT_FORMAL_EVALUATION_CONFIG,
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_OUTPUT_ROOT,
)


EVALUATION_SCHEMA_VERSION = "formal-factor-evaluation-v2"
ACTIVE_STATUSES = frozenset({"preregistered", "running", "retained"})
RESULT_TABLES = (
    "summary",
    "daily",
    "weekly",
    "groups",
    "bins",
    "diagnostics",
    "availability",
)
INTRADAY_LABEL_COMPATIBILITY_PATH = (
    "因子/algobench/src/algobench/intraday_labels.py"
)
INTRADAY_LABEL_COMPATIBILITY_BLOBS = {
    "business": "dac19d66cc85096d40682261b6ccb23b8db99099",
    "execution": "31a46d2c182af788207d0f7595e9a4d17d905756",
}


def evaluate_all_bindings(
    *,
    output_root: str | Path,
    evaluation_config: str | Path = DEFAULT_FORMAL_EVALUATION_CONFIG,
    registry_path: str | Path = DEFAULT_FORMAL_FACTOR_PREREGISTER,
    start: str | None = None,
    end: str | None = None,
    groups: int = 40,
    plots: bool = False,
    write_workers: int = 1,
    fresh_output: bool = False,
    business_revision: str | None = None,
    execution_revision: str | None = None,
) -> tuple[Path, ...]:
    if not 1 <= write_workers <= 64:
        raise ValueError("write_workers must be between 1 and 64")
    specs = load_formal_evaluation_specs(evaluation_config)
    evaluation_ids = tuple(item.evaluation_id for item in specs.evaluations)
    if evaluation_ids not in ALLOWED_EVALUATION_SCOPES:
        raise ValueError(
            "formal evaluator requires an approved Q2 evaluation scope: "
            f"{evaluation_ids}"
        )
    checkout_revision = _git_revision()
    revision = business_revision or checkout_revision
    semantic_provenance = _business_semantic_provenance(
        business_revision=revision,
        execution_revision=execution_revision or checkout_revision,
        checkout_revision=checkout_revision,
    )
    written = [
        evaluate_binding(
            binding,
            specs=specs,
            output_root=output_root,
            registry_path=registry_path,
            start=start,
            end=end,
            groups=groups,
            plots=plots,
            write_workers=write_workers,
            fresh_output=fresh_output,
            business_revision=revision,
            revision_provenance=semantic_provenance,
        )
        for binding in specs.evaluations
    ]
    return tuple(written)


def evaluate_binding(
    binding: EvaluationBinding,
    *,
    specs: FormalEvaluationSpecs,
    output_root: str | Path,
    registry_path: str | Path,
    start: str | None,
    end: str | None,
    groups: int,
    plots: bool,
    write_workers: int,
    fresh_output: bool,
    business_revision: str,
    revision_provenance: Mapping[str, object] | None = None,
) -> Path:
    root = Path(output_root).expanduser().resolve()
    window = specs.factor_windows[binding.factor_window_id]
    label_spec = specs.label_families[binding.label_family_id]
    records, registry_context = _registry_context(
        registry_path, window.output_token
    )
    registry_document = load_preregister_document(registry_path)
    if registry_document.get("study_exclusions"):
        active_evaluation_ids = tuple(
            item.evaluation_id for item in specs.evaluations
        )
        scope_inventory = study_scope_inventory(
            registry_document,
            active_evaluation_ids=active_evaluation_ids,
            active_window_tokens=tuple(
                dict.fromkeys(
                    specs.factor_windows[item.factor_window_id].output_token
                    for item in specs.evaluations
                )
            ),
            reference_evaluation_ids=tuple(
                dict.fromkeys((EXPECTED_EVALUATIONS[0], *active_evaluation_ids))
            ),
        )
        scope_payload = {
            "base_active_records": scope_inventory.base_active_records,
            "factor_exclusion_records": scope_inventory.factor_exclusion_records,
            "interday_scope_filtered_records": len(
                scope_inventory.scope_filtered_records
            ),
            "interday_scope_filtered_evaluation_bundles": (
                scope_inventory.scope_filtered_evaluation_bundles
            ),
            "final_intraday_study_active_records": (
                scope_inventory.final_study_active_records
            ),
            "final_evaluation_bundle_count": (
                scope_inventory.final_evaluation_bundle_count
            ),
            "final_notebook_count": scope_inventory.final_notebook_count,
            "active_evaluation_ids": list(scope_inventory.active_evaluation_ids),
            "scope_filtered_evaluation_ids": list(
                scope_inventory.scope_filtered_evaluation_ids
            ),
        }
    else:
        active_count = int(registry_context["expected_factors"])
        scope_payload = {
            "base_active_records": active_count,
            "factor_exclusion_records": 0,
            "interday_scope_filtered_records": 0,
            "interday_scope_filtered_evaluation_bundles": 0,
            "final_intraday_study_active_records": active_count,
            "final_evaluation_bundle_count": active_count * len(specs.evaluations),
            "final_notebook_count": active_count,
            "active_evaluation_ids": [
                item.evaluation_id for item in specs.evaluations
            ],
            "scope_filtered_evaluation_ids": [],
        }
    active_columns = [
        str(record["formal_column"])
        for record in records
        if record["status"] in ACTIVE_STATUSES
    ]
    panel = factor_lab.load_formal_panel(
        start=start,
        end=end,
        columns=active_columns,
        output_root=root,
        window_token=window.output_token,
        preregister_path=registry_path,
    )
    if panel.duplicated(["code", "date"]).any():
        raise ValueError("formal evaluation panel has duplicate code-date keys")
    if panel.empty:
        raise ValueError("formal evaluation panel has no rows")
    days = tuple(sorted(panel["date"].astype(str).unique()))
    metadata = factor_lab.label_family_metadata(
        binding.label_family_id,
        evaluation_config=specs.source_path,
        output_root=root,
    )
    labels = factor_lab.load_label_family(
        binding.label_family_id,
        days,
        evaluation_config=specs.source_path,
        output_root=root,
    )
    if labels.duplicated(["code", "date"]).any():
        raise ValueError("formal evaluation labels have duplicate code-date keys")
    label_days = tuple(sorted(labels["date"].astype(str).unique()))
    if label_days != days:
        raise ValueError(
            f"formal evaluation label dates mismatch: {label_days} != {days}"
        )
    if metadata.spec_hash != label_spec.spec_hash:
        raise ValueError("formal evaluation label spec hash mismatch")
    evaluation_root = root / "evaluations" / f"evaluation={binding.evaluation_id}"
    if fresh_output and evaluation_root.exists():
        raise FileExistsError(
            f"fresh evaluation output already exists: {evaluation_root}"
        )
    evaluation_root.mkdir(parents=True, exist_ok=True)
    inventory_rows: list[dict[str, object]] = []
    evaluated = 0
    no_values = 0
    failed = 0
    result_bundles: dict[str, object] = {}
    pending_writes: list[
        tuple[str, str, str, Future[dict[str, dict[str, object]]]]
    ] = []
    with ThreadPoolExecutor(
        max_workers=write_workers,
        thread_name_prefix="formal-evaluation-write",
    ) as write_pool:
        for record in records:
            status = str(record["status"])
            identity = {
                "record_id": record["record_id"],
                "specification_id": record["specification_id"],
                "formal_column": record["formal_column"],
                "registry_status": status,
                "status_reason": record.get("status_reason"),
            }
            if status not in ACTIVE_STATUSES:
                inventory_rows.append(
                    {**identity, "availability_state": f"registry_{status}"}
                )
                continue
            column = str(record["formal_column"])
            factor = panel.loc[:, ["code", "date", column]].rename(
                columns={column: "value"}
            )
            factor_root = evaluation_root / f"factor={record['record_id']}"
            availability_state = (
                "evaluated"
                if factor["value"].notna().any()
                else "no_valid_values"
            )
            result = factor_lab.evaluate(
                factor,
                name=str(record["record_id"]),
                plots=plots,
                groups=groups,
                save_dir=factor_root / "charts" if plots else None,
                labels=binding.label_family_id,
                evaluation_config=specs.source_path,
                output_root=root,
                label_data=labels,
                label_metadata_value=metadata,
            )
            record_id = str(record["record_id"])
            pending_writes.append(
                (
                    record_id,
                    availability_state,
                    column,
                    write_pool.submit(
                        _write_result_tables,
                        result,
                        factor_root,
                        relative_to=evaluation_root,
                        atomic_writes=not fresh_output,
                    ),
                )
            )
            if availability_state == "evaluated":
                evaluated += 1
            else:
                no_values += 1
            inventory_rows.append(
                {**identity, "availability_state": availability_state}
            )

        for record_id, availability_state, column, future in pending_writes:
            result_bundles[record_id] = {
                "availability_state": availability_state,
                "formal_column": column,
                "tables": future.result(),
            }

    inventory = pd.DataFrame(inventory_rows)
    inventory_path = evaluation_root / "factor_inventory.parquet"
    _write_parquet(inventory, inventory_path, atomic=not fresh_output)
    expected_factors = int(registry_context["expected_factors"])
    if evaluated + no_values + failed != expected_factors:
        raise ValueError(
            "formal evaluation factor counts do not reconcile: "
            f"{evaluated}+{no_values}+{failed}!={expected_factors}"
        )
    if len(result_bundles) != expected_factors:
        raise ValueError("formal evaluation result bundle count mismatch")
    manifest_path = evaluation_root / "manifest.json"
    payload = {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "business_revision": business_revision,
        "revision": business_revision,
        "revision_provenance": dict(revision_provenance or {}),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "output_root": str(root),
        "evaluation_root": str(evaluation_root),
        "date_range": {"start": start, "end": end, "observed_days": list(days)},
        "date_count": len(days),
        "evaluation_id": binding.evaluation_id,
        "factor_window_id": window.window_id,
        "factor_window_token": window.output_token,
        "factor_window_spec_hash": window.spec_hash,
        "label_family_id": label_spec.family_id,
        "label_spec_hash": label_spec.spec_hash,
        "evaluation_config_hash": specs.config_hash,
        "registry_hash": _sha256_file(Path(registry_path)),
        "panel_rows": int(len(panel)),
        "label_rows": int(len(labels)),
        "factor_records": int(len(records)),
        "expected_factors": expected_factors,
        "evaluated_factors": evaluated,
        "no_valid_value_factors": no_values,
        "failed_factors": failed,
        "study_exclusions": registry_context["study_exclusions"],
        "study_scope_inventory": scope_payload,
        "factor_inventory": {
            "path": inventory_path.relative_to(evaluation_root).as_posix(),
            "sha256": _sha256_file(inventory_path),
            "rows": int(len(inventory)),
        },
        "result_table_count": expected_factors * len(RESULT_TABLES),
        "result_bundles": result_bundles,
        "research_result_thresholds_applied": False,
        "evaluation_write_workers": write_workers,
        "fresh_output_fast_writes": fresh_output,
    }
    _atomic_write_json(payload, manifest_path)
    return manifest_path


def _registry_records(
    registry_path: str | Path,
    window_token: str,
) -> list[dict[str, object]]:
    records, _ = _registry_context(registry_path, window_token)
    return records


def _registry_context(
    registry_path: str | Path,
    window_token: str,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    document = load_preregister_document(registry_path)
    if document.get("study_exclusions"):
        selection = select_study_registry(document)
        rows = list(selection.active_records)
        study_exclusions: dict[str, object] = {
            "base_factor_ids": list(selection.excluded_base_factor_ids),
            "record_ids": list(selection.excluded_record_ids),
            "reason": selection.exclusion_reason,
            "excluded_records": len(selection.excluded_records),
            "base_active_records": len(selection.base_active_records),
            "study_active_records": len(selection.active_records),
        }
        expected_factors = selection.expected_study_active_records
    else:
        rows = document.get("records") if isinstance(document, Mapping) else None
        study_exclusions = {
            "base_factor_ids": [],
            "record_ids": [],
            "reason": "",
            "excluded_records": 0,
            "base_active_records": 0,
            "study_active_records": 0,
        }
        expected_factors = 0
    if not isinstance(rows, list) or not rows:
        raise ValueError("formal preregister records are unavailable")
    records: list[dict[str, object]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("formal preregister record must be a mapping")
        required = ("record_id", "specification_id", "formal_column", "status")
        missing = [key for key in required if not str(row.get(key, ""))]
        if missing:
            raise ValueError(f"formal preregister record is missing fields: {missing}")
        records.append(
            {
                "record_id": str(row["record_id"]),
                "specification_id": str(row["specification_id"]),
                "formal_column": render_formal_column_for_window(
                    str(row["formal_column"]), window_token
                ),
                "status": str(row["status"]),
                "status_reason": row.get("status_reason"),
            }
        )
    if len({row["record_id"] for row in records}) != len(records):
        raise ValueError("formal preregister record_id values must be unique")
    if len({row["formal_column"] for row in records}) != len(records):
        raise ValueError("formal preregister formal_column values must be unique")
    if not document.get("study_exclusions"):
        expected_factors = sum(
            str(record["status"]) in ACTIVE_STATUSES for record in records
        )
        study_exclusions["base_active_records"] = expected_factors
        study_exclusions["study_active_records"] = expected_factors
    return records, {
        "expected_factors": int(expected_factors),
        "study_exclusions": study_exclusions,
    }


def _write_result_tables(
    result: Mapping[str, pd.DataFrame],
    root: Path,
    *,
    relative_to: Path,
    atomic_writes: bool = True,
) -> dict[str, dict[str, object]]:
    declarations: dict[str, dict[str, object]] = {}
    for name in RESULT_TABLES:
        frame = result.get(name)
        if not isinstance(frame, pd.DataFrame):
            raise ValueError(f"factor evaluation result is missing table {name!r}")
        path = root / f"{name}.parquet"
        serialized = frame.reset_index()
        digest = _write_parquet(serialized, path, atomic=atomic_writes)
        declarations[name] = {
            "path": path.relative_to(relative_to).as_posix(),
            "sha256": digest,
            "rows": int(len(serialized)),
        }
    return declarations


def _write_parquet(
    frame: pd.DataFrame,
    path: Path,
    *,
    atomic: bool,
) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = BytesIO()
    frame.to_parquet(buffer, index=False)
    payload = buffer.getvalue()
    digest = hashlib.sha256(payload).hexdigest()
    if atomic:
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_bytes(payload)
        temporary.replace(path)
    else:
        with path.open("xb") as handle:
            handle.write(payload)
    return digest


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_revision() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _git_show(revision: str, relative_path: str) -> str:
    return subprocess.run(
        ["git", "show", f"{revision}:{relative_path}"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout


def _factor_lab_business_ast(source: str) -> str:
    tree = ast.parse(source)
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "plot_formal_result_bundle"
        )
    ]
    return ast.dump(tree, annotate_fields=True, include_attributes=False)


def _business_semantic_provenance(
    *,
    business_revision: str,
    execution_revision: str,
    checkout_revision: str,
) -> dict[str, object]:
    if execution_revision != checkout_revision:
        raise ValueError("evaluator execution revision mismatch")
    if business_revision == checkout_revision:
        return {
            "business_revision": business_revision,
            "execution_revision": execution_revision,
            "semantic_diff_status": "same_revision",
        }
    authorised_control_only_src = (
        "因子/algobench/src/algobench/formal_quote_tick_daily_validation.py",
        "因子/algobench/src/algobench/formal_quote_tick_evidence.py",
    )
    src_diff = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "diff",
            "--name-only",
            f"{business_revision}..{checkout_revision}",
            "--",
            "因子/algobench/src",
        ],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    observed_src_diff = tuple(
        sorted(filter(None, src_diff.stdout.splitlines()))
    )
    compatibility = {
        "path": INTRADAY_LABEL_COMPATIBILITY_PATH,
        "status": "not_applied",
        "business_blob": None,
        "execution_blob": None,
    }
    authorised_compatibility_src: tuple[str, ...] = ()
    if INTRADAY_LABEL_COMPATIBILITY_PATH in observed_src_diff:
        business_blob = subprocess.run(
            [
                "git",
                "rev-parse",
                f"{business_revision}:{INTRADAY_LABEL_COMPATIBILITY_PATH}",
            ],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout.strip()
        execution_blob = subprocess.run(
            [
                "git",
                "rev-parse",
                f"{checkout_revision}:{INTRADAY_LABEL_COMPATIBILITY_PATH}",
            ],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout.strip()
        compatibility = {
            "path": INTRADAY_LABEL_COMPATIBILITY_PATH,
            "status": (
                "passed"
                if business_blob
                == INTRADAY_LABEL_COMPATIBILITY_BLOBS["business"]
                and execution_blob
                == INTRADAY_LABEL_COMPATIBILITY_BLOBS["execution"]
                else "failed"
            ),
            "business_blob": business_blob,
            "execution_blob": execution_blob,
        }
        if compatibility["status"] == "passed":
            authorised_compatibility_src = (
                INTRADAY_LABEL_COMPATIBILITY_PATH,
            )
    unexpected_src_diff = tuple(
        path
        for path in observed_src_diff
        if path
        not in (*authorised_control_only_src, *authorised_compatibility_src)
    )
    if unexpected_src_diff:
        raise ValueError("algobench business source differs from business revision")
    relative_factor_lab = "因子/algobench/research/factor_lab.py"
    business_ast = _factor_lab_business_ast(
        _git_show(business_revision, relative_factor_lab)
    )
    execution_ast = _factor_lab_business_ast(
        (RESEARCH / "factor_lab.py").read_text(encoding="utf-8")
    )
    if business_ast != execution_ast:
        raise ValueError(
            "factor_lab business semantics differ outside the authorised plot"
        )
    return {
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "semantic_diff_status": "empty_for_business_path",
        "algobench_src_diff_empty": True,
        "algobench_src_control_only_diff_paths": list(observed_src_diff),
        "algobench_src_control_only_allowlist": list(
            authorised_control_only_src
        ),
        "intraday_label_input_compatibility": compatibility,
        "factor_lab_diff_scope": ["plot_formal_result_bundle"],
        "factor_lab_business_ast_sha256": hashlib.sha256(
            business_ast.encode("utf-8")
        ).hexdigest(),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
    )
    parser.add_argument(
        "--registry", type=Path, default=DEFAULT_FORMAL_FACTOR_PREREGISTER
    )
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--groups", type=int, default=40)
    parser.add_argument("--plots", action="store_true")
    parser.add_argument("--write-workers", type=int, default=1)
    parser.add_argument("--fresh-output", action="store_true")
    parser.add_argument("--revision")
    parser.add_argument("--business-revision")
    parser.add_argument("--execution-revision")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.revision and args.business_revision:
        raise ValueError("--revision and --business-revision are mutually exclusive")
    try:
        manifests = evaluate_all_bindings(
            output_root=args.output_root,
            evaluation_config=args.evaluation_config,
            registry_path=args.registry,
            start=args.start,
            end=args.end,
            groups=args.groups,
            plots=args.plots,
            write_workers=args.write_workers,
            fresh_output=args.fresh_output,
            business_revision=args.business_revision or args.revision,
            execution_revision=args.execution_revision,
        )
    except (OSError, KeyError, RuntimeError, TypeError, ValueError, yaml.YAMLError) as exc:
        print(f"formal evaluation failed: {exc}", file=sys.stderr)
        return 1
    for path in manifests:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
