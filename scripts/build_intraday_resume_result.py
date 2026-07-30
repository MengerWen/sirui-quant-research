#!/usr/bin/env python3
"""Build the fail-closed acceptance result for an intraday continuation."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tarfile
from typing import Any, Mapping, Sequence
import uuid

import yaml


SCHEMA_VERSION = "intraday_feasibility_resume_result_v1"
CANONICAL_PANEL_SCHEMA_VERSION = "canonical_intraday_panel_evidence_v1"
BUSINESS_SHA = "a429f9f99b2e5a1475ea39d9529f64003461b423"
SHA40 = re.compile(r"^[0-9a-f]{40}$")
STAGES = ("panel_labels", "factor_evaluation", "output_validation")
EXPECTED_EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
EXPECTED_SUMMARY = (
    "formal-multiwindow dates=60 windows=1 "
    "processed=19 skipped=41 failed=0"
)
SUMMARY_PATTERN = re.compile(
    r"formal-multiwindow dates=\d+ windows=\d+ "
    r"processed=\d+ skipped=\d+ failed=\d+"
)
CONTINUATION_PREFIX = "open3m_evaluation_full_resume_"
CANONICAL_PANEL_FILENAME = "CANONICAL_PANEL_EVIDENCE.json"


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON document must be an object: {path}")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _require_within(path: Path, root: Path, *, label: str) -> Path:
    resolved = path.expanduser().resolve()
    boundary = root.expanduser().resolve()
    if resolved != boundary and boundary not in resolved.parents:
        raise ValueError(f"{label} escapes the continuation boundary: {resolved}")
    return resolved


def _continuations_root(source_output: Path) -> Path:
    return source_output.expanduser().resolve() / "continuations"


def _continuation_artifact(
    continuation_root: Path,
    relative_path: str,
    *,
    source_output: Path,
) -> dict[str, Any]:
    root = _require_within(
        continuation_root,
        _continuations_root(source_output),
        label="continuation root",
    )
    path = _require_within(
        root / relative_path,
        root,
        label="continuation artifact",
    )
    if not path.is_file():
        raise FileNotFoundError(path)
    return {
        "path": str(path),
        "relative_path": relative_path,
        "sha256": _sha256(path),
        "bytes": path.stat().st_size,
    }


def _load_continuation_identity(
    continuation_root: Path,
    *,
    source_output: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    root = _require_within(
        continuation_root,
        _continuations_root(source_output),
        label="continuation root",
    )
    if not root.name.startswith(CONTINUATION_PREFIX):
        raise ValueError(f"invalid continuation identity: {root.name}")
    result_artifact = _continuation_artifact(
        root,
        "INTRADAY_FEASIBILITY_RESUME_RESULT.json",
        source_output=source_output,
    )
    result = _json(Path(str(result_artifact["path"])))
    if (
        result.get("continuation_id") != root.name
        or Path(str(result.get("continuation_root", ""))).resolve() != root
        or Path(str(result.get("source_output", ""))).resolve()
        != source_output.resolve()
        or result.get("business_revision") != BUSINESS_SHA
        or not SHA40.fullmatch(str(result.get("execution_revision", "")))
    ):
        raise ValueError(f"continuation result identity mismatch: {root}")
    ledger_artifact = _continuation_artifact(
        root,
        "EVALUATION_CONTINUATION_STAGES.json",
        source_output=source_output,
    )
    ledger = _json(Path(str(ledger_artifact["path"])))
    return (
        {
            "continuation_id": root.name,
            "continuation_root": str(root),
            "business_revision": result["business_revision"],
            "execution_revision": result["execution_revision"],
            "result": result_artifact,
            "stage_ledger": ledger_artifact,
        },
        ledger,
    )


def _guard_pointer_for_panel(continuation_root: Path) -> Path:
    candidates = (
        continuation_root / "evidence" / "execution_guard" / "formal.manifest_path",
        continuation_root / "guards" / "formal.manifest_path",
    )
    existing = [value.resolve() for value in candidates if value.is_file()]
    if len(existing) != 1:
        raise ValueError(
            "panel continuation must contain exactly one supported guard pointer"
        )
    return existing[0]


def _argv_value(argv: Sequence[object], option: str) -> str | None:
    values = [str(value) for value in argv]
    positions = [index for index, value in enumerate(values) if value == option]
    if len(positions) != 1 or positions[0] + 1 >= len(values):
        return None
    return values[positions[0] + 1]


def _panel_guard_evidence(
    continuation: Mapping[str, Any],
    ledger: Mapping[str, Any],
    *,
    source_output: Path,
) -> dict[str, Any]:
    root = Path(str(continuation["continuation_root"])).resolve()
    pointer = _guard_pointer_for_panel(root)
    manifest_path = Path(pointer.read_text(encoding="utf-8").strip()).resolve()
    manifest = _json(manifest_path)
    argv = manifest.get("argv")
    panel_stage = ledger.get("stages", {}).get("panel_labels")
    if (
        not isinstance(argv, list)
        or argv[:2]
        != ["bash", "scripts/run_intraday_feasibility_resume_server_task.sh"]
        or "--resume-from-factor-evaluation" in argv
        or _argv_value(argv, "--task") != "evaluation_full_resume"
        or _argv_value(argv, "--continuation-id")
        != continuation["continuation_id"]
        or Path(
            str(_argv_value(argv, "--continuation-root") or "")
        ).resolve()
        != root
        or Path(
            str(_argv_value(argv, "--source-output-root") or "")
        ).resolve()
        != source_output.resolve()
        or _argv_value(argv, "--business-revision")
        != continuation["business_revision"]
        or _argv_value(argv, "--execution-revision")
        != continuation["execution_revision"]
        or manifest.get("name") != "evaluation_full_resume"
        or manifest.get("git_revision") != continuation["execution_revision"]
        or not isinstance(panel_stage, Mapping)
        or panel_stage.get("status") != "completed"
        or panel_stage.get("exit_code") != 0
        or panel_stage.get("failures") != []
    ):
        raise ValueError("referenced guard is not the actual panel execution guard")
    watchdog = manifest.get("watchdog")
    termination_reason = manifest.get("termination_reason")
    if (
        not isinstance(watchdog, Mapping)
        or watchdog.get("triggered") is not False
        or termination_reason
        not in (None, "command_nonzero_exit")
        or (
            termination_reason == "command_nonzero_exit"
            and manifest.get("exit_code") == 0
        )
        or manifest.get("guard_error") not in (None, "")
    ):
        raise ValueError("panel execution guard terminated abnormally")
    return {
        "pointer_path": str(pointer),
        "pointer_sha256": _sha256(pointer),
        "manifest_path": str(manifest_path),
        "manifest_sha256": _sha256(manifest_path),
        "manifest_name": manifest.get("name"),
        "manifest_exit_code": manifest.get("exit_code"),
        "manifest_termination_reason": termination_reason,
        "manifest_git_revision": manifest.get("git_revision"),
        "argv": list(map(str, argv)),
        "watchdog_triggered": False,
    }


def _validate_panel_summary(log_path: Path) -> tuple[str, str]:
    text = log_path.read_text(encoding="utf-8", errors="replace")
    summaries = SUMMARY_PATTERN.findall(text)
    if summaries != [EXPECTED_SUMMARY]:
        raise ValueError(
            "panel log must contain exactly the canonical 60/1/19/41/0 summary"
        )
    return EXPECTED_SUMMARY, _sha256(log_path)


def _bootstrap_panel_hop(
    panel_continuation_root: Path,
    *,
    source_output: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    identity, ledger = _load_continuation_identity(
        panel_continuation_root,
        source_output=source_output,
    )
    panel_stage = ledger.get("stages", {}).get("panel_labels")
    if (
        ledger.get("schema_version") != "intraday_evaluation_stages_v1"
        or not isinstance(panel_stage, Mapping)
        or panel_stage.get("status") != "completed"
        or panel_stage.get("exit_code") != 0
    ):
        raise ValueError("panel continuation stage ledger is incomplete")
    log_artifact = _continuation_artifact(
        panel_continuation_root,
        "logs/formal.log",
        source_output=source_output,
    )
    summary, log_sha = _validate_panel_summary(
        Path(str(log_artifact["path"]))
    )
    if log_artifact["sha256"] != log_sha:
        raise ValueError("panel log hash changed during canonicalization")
    guard = _panel_guard_evidence(
        identity,
        ledger,
        source_output=source_output,
    )
    hop = {
        **identity,
        "role": "panel_execution",
        "prior_continuation_root": None,
    }
    panel = {
        "panel_continuation_id": identity["continuation_id"],
        "panel_continuation_root": identity["continuation_root"],
        "business_revision": identity["business_revision"],
        "execution_revision": identity["execution_revision"],
        "formal_log": log_artifact,
        "summary": summary,
        "guard": guard,
        "stage_ledger": identity["stage_ledger"],
    }
    return hop, panel


def _validate_artifact_record(
    value: object,
    *,
    boundary: Path,
    label: str,
) -> Path:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} declaration is missing")
    path = _require_within(
        Path(str(value.get("path", ""))),
        boundary,
        label=label,
    )
    if (
        not path.is_file()
        or value.get("sha256") != _sha256(path)
        or value.get("bytes") != path.stat().st_size
    ):
        raise ValueError(f"{label} hash or byte size changed")
    return path


def validate_canonical_panel_evidence(
    evidence_path: Path,
    *,
    source_output: Path,
    expected_owner_root: Path | None = None,
) -> dict[str, Any]:
    source = source_output.expanduser().resolve()
    path = evidence_path.expanduser().resolve()
    payload = _json(path)
    owner = payload.get("owner")
    panel = payload.get("panel")
    chain = payload.get("inheritance_chain")
    if (
        payload.get("schema_version") != CANONICAL_PANEL_SCHEMA_VERSION
        or payload.get("status") != "passed"
        or not isinstance(owner, Mapping)
        or not isinstance(panel, Mapping)
        or not isinstance(chain, list)
        or not chain
    ):
        raise ValueError("canonical panel evidence schema mismatch")
    owner_root = _require_within(
        Path(str(owner.get("continuation_root", ""))),
        _continuations_root(source),
        label="canonical owner",
    )
    if (
        owner.get("continuation_id") != owner_root.name
        or (
            expected_owner_root is not None
            and owner_root != expected_owner_root.resolve()
        )
    ):
        raise ValueError("canonical panel owner identity mismatch")
    observed_roots: set[Path] = set()
    previous: Path | None = None
    for index, raw_hop in enumerate(chain):
        if not isinstance(raw_hop, Mapping):
            raise ValueError("canonical inheritance hop is invalid")
        root = _require_within(
            Path(str(raw_hop.get("continuation_root", ""))),
            _continuations_root(source),
            label="canonical inheritance hop",
        )
        if root in observed_roots:
            raise ValueError("canonical continuation chain contains a cycle")
        observed_roots.add(root)
        if raw_hop.get("continuation_id") != root.name:
            raise ValueError("canonical continuation identity mismatch")
        declared_prior = raw_hop.get("prior_continuation_root")
        if index == 0:
            if declared_prior is not None:
                raise ValueError("panel continuation cannot declare a prior hop")
        elif Path(str(declared_prior)).resolve() != previous:
            raise ValueError("canonical continuation chain is broken")
        _validate_artifact_record(
            raw_hop.get("result"),
            boundary=root,
            label="canonical continuation result",
        )
        result_payload = _json(Path(str(raw_hop["result"]["path"])))
        if (
            result_payload.get("continuation_id") != root.name
            or Path(
                str(result_payload.get("continuation_root", ""))
            ).resolve()
            != root
            or result_payload.get("business_revision") != BUSINESS_SHA
            or result_payload.get("execution_revision")
            != raw_hop.get("execution_revision")
            or raw_hop.get("business_revision") != BUSINESS_SHA
        ):
            raise ValueError("canonical continuation result identity mismatch")
        ledger_path = _validate_artifact_record(
            raw_hop.get("stage_ledger"),
            boundary=root,
            label="canonical stage ledger",
        )
        ledger = _json(ledger_path)
        if ledger.get("schema_version") != "intraday_evaluation_stages_v1":
            raise ValueError("canonical stage ledger identity mismatch")
        previous = root
    declared_owner_prior = owner.get("prior_continuation_root")
    if declared_owner_prior is not None and (
        Path(str(declared_owner_prior)).resolve()
        != Path(str(chain[-1]["continuation_root"])).resolve()
    ):
        raise ValueError("canonical owner prior chain is broken")
    panel_root = Path(str(panel.get("panel_continuation_root", ""))).resolve()
    if (
        panel_root != Path(str(chain[0]["continuation_root"])).resolve()
        or panel.get("panel_continuation_id") != panel_root.name
        or panel.get("business_revision") != BUSINESS_SHA
        or panel.get("summary") != EXPECTED_SUMMARY
    ):
        raise ValueError("canonical panel identity mismatch")
    log_path = _validate_artifact_record(
        panel.get("formal_log"),
        boundary=panel_root,
        label="canonical panel log",
    )
    _validate_panel_summary(log_path)
    _validate_artifact_record(
        panel.get("stage_ledger"),
        boundary=panel_root,
        label="canonical panel stage ledger",
    )
    guard = panel.get("guard")
    if not isinstance(guard, Mapping):
        raise ValueError("canonical panel guard is missing")
    pointer = _require_within(
        Path(str(guard.get("pointer_path", ""))),
        panel_root,
        label="canonical panel guard pointer",
    )
    manifest_path = Path(str(guard.get("manifest_path", ""))).resolve()
    if (
        not pointer.is_file()
        or _sha256(pointer) != guard.get("pointer_sha256")
        or not manifest_path.is_file()
        or _sha256(manifest_path) != guard.get("manifest_sha256")
        or Path(pointer.read_text(encoding="utf-8").strip()).resolve()
        != manifest_path
    ):
        raise ValueError("canonical panel guard provenance changed")
    manifest = _json(manifest_path)
    if (
        manifest.get("argv") != guard.get("argv")
        or manifest.get("name") != guard.get("manifest_name")
        or manifest.get("git_revision")
        != guard.get("manifest_git_revision")
    ):
        raise ValueError("canonical panel guard identity changed")
    inherited = payload.get("inherited_canonical")
    if inherited is not None:
        if not isinstance(inherited, Mapping) or len(chain) < 2:
            raise ValueError("canonical inherited provenance is invalid")
        prior_root = Path(str(chain[-1]["continuation_root"])).resolve()
        inherited_path = _require_within(
            Path(str(inherited.get("path", ""))),
            prior_root,
            label="inherited canonical panel evidence",
        )
        if (
            not inherited_path.is_file()
            or inherited.get("sha256") != _sha256(inherited_path)
            or inherited.get("bytes") != inherited_path.stat().st_size
        ):
            raise ValueError("inherited canonical panel evidence changed")
    return payload


def _legacy_prior_root(
    continuation_root: Path,
    *,
    source_output: Path,
) -> Path | None:
    copied = (
        continuation_root
        / "evidence"
        / "prior_continuation"
        / "INTRADAY_FEASIBILITY_RESUME_RESULT.json"
    )
    if not copied.is_file():
        return None
    payload = _json(copied)
    prior = _require_within(
        Path(str(payload.get("continuation_root", ""))),
        _continuations_root(source_output),
        label="legacy prior continuation",
    )
    actual = prior / "INTRADAY_FEASIBILITY_RESUME_RESULT.json"
    if not actual.is_file() or _sha256(actual) != _sha256(copied):
        raise ValueError("legacy prior continuation result provenance changed")
    return prior


def build_canonical_panel_evidence(
    *,
    source_output: Path,
    owner_continuation_root: Path,
    business_revision: str,
    execution_revision: str,
    prior_continuation_root: Path | None = None,
    panel_continuation_root: Path | None = None,
) -> dict[str, Any]:
    source = source_output.expanduser().resolve()
    owner_root = _require_within(
        owner_continuation_root,
        _continuations_root(source),
        label="canonical owner",
    )
    if (
        business_revision != BUSINESS_SHA
        or not SHA40.fullmatch(execution_revision)
        or owner_root.name == ""
    ):
        raise ValueError("canonical owner revision identity mismatch")
    inherited_canonical: dict[str, Any] | None = None
    chain: list[dict[str, Any]]
    panel: dict[str, Any]
    if prior_continuation_root is not None:
        prior_root = _require_within(
            prior_continuation_root,
            _continuations_root(source),
            label="prior continuation",
        )
        canonical_path = prior_root / CANONICAL_PANEL_FILENAME
        if canonical_path.is_file():
            prior_payload = validate_canonical_panel_evidence(
                canonical_path,
                source_output=source,
                expected_owner_root=prior_root,
            )
            chain = [dict(value) for value in prior_payload["inheritance_chain"]]
            panel = dict(prior_payload["panel"])
            if Path(str(chain[-1]["continuation_root"])).resolve() != prior_root:
                identity, _ = _load_continuation_identity(
                    prior_root,
                    source_output=source,
                )
                identity["role"] = "recovery"
                identity["prior_continuation_root"] = str(
                    Path(str(chain[-1]["continuation_root"])).resolve()
                )
                chain.append(identity)
            inherited_canonical = {
                "path": str(canonical_path.resolve()),
                "sha256": _sha256(canonical_path),
                "bytes": canonical_path.stat().st_size,
            }
        else:
            if panel_continuation_root is None:
                raise ValueError(
                    "legacy prior chain requires an explicit panel continuation"
                )
            panel_root = _require_within(
                panel_continuation_root,
                _continuations_root(source),
                label="panel continuation",
            )
            panel_hop, panel = _bootstrap_panel_hop(
                panel_root,
                source_output=source,
            )
            reverse_hops: list[dict[str, Any]] = []
            cursor = prior_root
            seen = {owner_root}
            while cursor != panel_root:
                if cursor in seen:
                    raise ValueError("legacy continuation chain contains a cycle")
                seen.add(cursor)
                identity, _ = _load_continuation_identity(
                    cursor,
                    source_output=source,
                )
                previous = _legacy_prior_root(
                    cursor,
                    source_output=source,
                )
                if previous is None:
                    raise ValueError("legacy continuation chain is broken")
                identity["role"] = "recovery"
                identity["prior_continuation_root"] = str(previous)
                reverse_hops.append(identity)
                cursor = previous
            chain = [panel_hop, *reversed(reverse_hops)]
    elif panel_continuation_root is not None:
        panel_hop, panel = _bootstrap_panel_hop(
            panel_continuation_root,
            source_output=source,
        )
        chain = [panel_hop]
    else:
        raise ValueError(
            "canonical panel evidence requires a prior or panel continuation"
        )
    roots = [Path(str(value["continuation_root"])).resolve() for value in chain]
    if len(roots) != len(set(roots)) or owner_root in roots:
        raise ValueError("canonical continuation chain contains a cycle")
    for index, hop in enumerate(chain):
        expected_prior = None if index == 0 else str(roots[index - 1])
        if hop.get("prior_continuation_root") != expected_prior:
            raise ValueError("canonical continuation chain is broken")
    return {
        "schema_version": CANONICAL_PANEL_SCHEMA_VERSION,
        "status": "passed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "owner": {
            "continuation_id": owner_root.name,
            "continuation_root": str(owner_root),
            "business_revision": business_revision,
            "execution_revision": execution_revision,
            "prior_continuation_root": (
                str(prior_continuation_root.resolve())
                if prior_continuation_root is not None
                else None
            ),
        },
        "panel": panel,
        "inheritance_chain": chain,
        "inherited_canonical": inherited_canonical,
        "failures": [],
    }


def _load_evidence(
    path: Path,
    name: str,
    failures: list[str],
) -> dict[str, Any]:
    try:
        return _json(path.resolve())
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        failures.append(f"{name}_unreadable")
        return {}


def _artifact_identity(items: object) -> list[tuple[str, str, str]]:
    if not isinstance(items, list):
        return []
    identities: list[tuple[str, str, str]] = []
    for item in items:
        if not isinstance(item, Mapping):
            return []
        relative = item.get("relative_path", item.get("path"))
        identities.append(
            (
                str(item.get("date")),
                str(relative),
                str(item.get("sha256")),
            )
        )
    return sorted(identities)


def _all_zero(mapping: object, keys: Sequence[str]) -> bool:
    return isinstance(mapping, Mapping) and all(
        int(mapping.get(key, 0)) == 0 for key in keys
    )


def _automatic_retain_reject(value: object) -> bool | None:
    if isinstance(value, Mapping):
        if "automatic_retain_reject" in value:
            candidate = value["automatic_retain_reject"]
            return candidate if isinstance(candidate, bool) else None
        for child in value.values():
            result = _automatic_retain_reject(child)
            if result is not None:
                return result
    elif isinstance(value, list):
        for child in value:
            result = _automatic_retain_reject(child)
            if result is not None:
                return result
    return None


def _guard_evidence(
    pointer_path: Path,
    failures: list[str],
) -> dict[str, Any]:
    try:
        target = Path(
            pointer_path.resolve().read_text(encoding="utf-8").strip()
        ).resolve()
        guard = _json(target)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        failures.append("guard_evidence_unreadable")
        return {}
    usage = guard.get("resource_usage")
    scope = guard.get("scope")
    parent = guard.get("parent_slice")
    watchdog = guard.get("watchdog")
    events = scope.get("events_delta") if isinstance(scope, Mapping) else None
    parent_events = (
        parent.get("events_delta") if isinstance(parent, Mapping) else None
    )
    resource_ok = (
        isinstance(usage, Mapping)
        and int(usage.get("swap_peak_bytes", -1)) == 0
        and float(usage.get("cpu_throttled_seconds", -1)) == 0.0
        and _all_zero(events, ("max", "oom", "oom_kill"))
        and _all_zero(parent_events, ("oom_kill",))
    )
    watchdog_ok = (
        isinstance(watchdog, Mapping)
        and watchdog.get("enabled") is True
        and float(watchdog.get("timeout_seconds", 0)) == 7200.0
        and watchdog.get("triggered") is False
        and watchdog.get("termination_reason") is None
    )
    peak = guard.get("scope_memory_peak_bytes")
    if (
        guard.get("exit_code") != 0
        or guard.get("sentinel_exit_code") != 0
        or guard.get("killed_by_guard") is not False
        or guard.get("guard_error") is not None
        or guard.get("termination_reason") is not None
        or guard.get("memory_max") != "100G"
        or not isinstance(peak, int)
        or peak >= 100 * 1024**3
        or not resource_ok
        or not watchdog_ok
    ):
        failures.append("guard_resource_violation")
    return {
        "pointer_path": str(pointer_path.resolve()),
        "manifest_path": str(target),
        "manifest_sha256": _sha256(target),
        "exit_code": guard.get("exit_code"),
        "memory_peak_bytes": peak,
        "memory_max": guard.get("memory_max"),
        "resource_usage": usage,
        "watchdog": watchdog,
    }


def _evaluation_evidence(
    source_output: Path,
    business_revision: str,
    expected_dates: list[str],
    failures: list[str],
) -> dict[str, Any]:
    roots = sorted(
        (
            source_output
            / "algobench"
            / "evaluations"
        ).glob("evaluation=*/manifest.json")
    )
    if len(roots) != 1:
        failures.append("evaluation_manifest_inventory_mismatch")
        return {"manifest_count": len(roots), "bundle_count": 0}
    manifest_path = roots[0]
    try:
        manifest = _json(manifest_path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        failures.append("evaluation_manifest_unreadable")
        return {"manifest_count": 1, "bundle_count": 0}
    bundles = manifest.get("result_bundles")
    bundle_count = len(bundles) if isinstance(bundles, Mapping) else 0
    observed = manifest.get("date_range", {}).get("observed_days")
    failed_factors = manifest.get("failed_factors")
    if (
        manifest.get("schema_version") != "formal-factor-evaluation-v2"
        or manifest.get("business_revision") != business_revision
        or manifest.get("revision") != business_revision
        or manifest.get("evaluation_id") != EXPECTED_EVALUATION_ID
        or manifest.get("date_count") != 60
        or observed != expected_dates
        or manifest.get("expected_factors") != 165
        or bundle_count != 165
        or manifest.get("study_scope_inventory", {}).get(
            "final_evaluation_bundle_count"
        )
        != 165
        or (
            int(manifest.get("evaluated_factors", -1))
            + int(manifest.get("no_valid_value_factors", -1))
            + int(failed_factors if isinstance(failed_factors, int) else -1)
            != 165
        )
    ):
        failures.append("evaluation_manifest_contract_failed")
    if failed_factors != 0:
        failures.append("evaluation_failed_factors")
    if manifest.get("research_result_thresholds_applied") is not False:
        failures.append("automatic_retain_reject_enabled")
    return {
        "manifest_path": str(manifest_path.resolve()),
        "manifest_sha256": _sha256(manifest_path),
        "bundle_count": bundle_count,
        "failed_factor_count": failed_factors,
        "observed_dates": observed,
    }


def _notebook_evidence(
    *,
    source_output: Path,
    continuation_root: Path,
    notebook_archive: Path,
    business_revision: str,
    execution_revision: str,
    evaluation_manifest_sha256: object,
    failures: list[str],
) -> dict[str, Any]:
    algobench = source_output / "algobench"
    notebook_root = continuation_root / "notebooks"
    manifest_path = notebook_root / "NOTEBOOK_EXECUTION_MANIFEST.json"
    pre_path = algobench / "FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json"
    study_result_path = algobench / "FORMAL_STUDY_RESULT.json"
    manifest = _load_evidence(
        manifest_path, "notebook_manifest", failures
    )
    pre = _load_evidence(pre_path, "pre_notebook_result", failures)
    study = _load_evidence(
        study_result_path, "formal_study_result", failures
    )
    expected_hashes = {
        EXPECTED_EVALUATION_ID: evaluation_manifest_sha256
    }
    notebooks = manifest.get("notebooks")
    manifest_provenance = manifest.get("revision_provenance")
    if not (
        manifest.get("schema_version")
        == "formal-notebook-execution-v1"
        and manifest.get("status") == "complete"
        and manifest.get("revision") == business_revision
        and isinstance(manifest_provenance, Mapping)
        and manifest_provenance.get("business_revision")
        == business_revision
        and manifest_provenance.get("execution_revision")
        == execution_revision
        and manifest_provenance.get("control_revision")
        == execution_revision
        and Path(str(manifest.get("output_root", ""))).resolve()
        == algobench
        and Path(
            str(manifest.get("notebook_target_root", ""))
        ).resolve()
        == notebook_root
        and manifest.get("expected") == 165
        and manifest.get("generated") == 165
        and manifest.get("executed") == 165
        and manifest.get("failed") == 0
        and manifest.get("evaluation_ids") == [EXPECTED_EVALUATION_ID]
        and manifest.get("evaluation_manifest_hashes") == expected_hashes
        and isinstance(notebooks, list)
        and len(notebooks) == 165
    ):
        failures.append("notebook_manifest_contract_failed")
    if (
        pre.get("status") != "pending_notebooks"
        or pre.get("revision") != business_revision
        or pre.get("revision_provenance") != manifest_provenance
        or Path(str(pre.get("output_root", ""))).resolve() != algobench
    ):
        failures.append("pre_notebook_result_contract_failed")
    validations = study.get("validations")
    notebook_validation = (
        validations.get("notebooks")
        if isinstance(validations, Mapping)
        else None
    )
    manifest_sha256 = (
        _sha256(manifest_path) if manifest_path.is_file() else None
    )
    archive_declaration = study.get("outputs", {}).get("notebook_archive")
    observability = study.get("execution_observability")
    inherited_stages = (
        observability.get("inherited_stage_evidence")
        if isinstance(observability, Mapping)
        else None
    )
    current_stages = (
        observability.get("current_stage_evidence")
        if isinstance(observability, Mapping)
        else None
    )
    guard_executions = (
        observability.get("guard_executions")
        if isinstance(observability, Mapping)
        else None
    )
    if not (
        study.get("status") == "complete"
        and study.get("revision") == business_revision
        and study.get("revision_provenance") == manifest_provenance
        and Path(str(study.get("output_root", ""))).resolve() == algobench
        and isinstance(validations, Mapping)
        and validations.get("evaluation_bindings")
        == [EXPECTED_EVALUATION_ID]
        and isinstance(notebook_validation, Mapping)
        and notebook_validation.get("executed") == 165
        and notebook_validation.get("failed") == 0
        and Path(
            str(notebook_validation.get("manifest_path", ""))
        ).resolve()
        == manifest_path
        and notebook_validation.get("manifest_sha256")
        == manifest_sha256
        and isinstance(archive_declaration, Mapping)
        and isinstance(observability, Mapping)
        and observability.get("schema_version")
        == "formal-resume-stage-evidence-v1"
        and isinstance(inherited_stages, list)
        and [value.get("stage") for value in inherited_stages]
        == ["panel_labels", "factor_evaluation"]
        and isinstance(current_stages, list)
        and [value.get("stage") for value in current_stages]
        == [
            "calibration_handoff_and_historical_observations",
            "output_validation",
            "notebooks",
        ]
        and isinstance(guard_executions, list)
        and len(guard_executions) == 4
        and study.get("resource_usage", {}).get(
            "resource_values_are_unique_guard_executions"
        )
        is True
    ):
        failures.append("formal_study_result_contract_failed")

    archive_path = Path(notebook_archive).resolve()
    archive_sha256: str | None = None
    archive_notebooks: list[str] = []
    archive_names: set[str] = set()
    try:
        archive_sha256 = _sha256(archive_path)
        with tarfile.open(archive_path, "r:gz") as stream:
            archive_names = {
                member.name.removeprefix("./") for member in stream
            }
        archive_notebooks = sorted(
            name for name in archive_names if name.endswith(".ipynb")
        )
    except (OSError, tarfile.TarError, ValueError):
        failures.append("notebook_archive_unreadable")
    if (
        len(archive_notebooks) != 165
        or "notebooks/NOTEBOOK_EXECUTION_MANIFEST.json"
        not in archive_names
        or not isinstance(archive_declaration, Mapping)
        or Path(str(archive_declaration.get("target_archive", ""))).resolve()
        != archive_path
        or archive_declaration.get("sha256") != archive_sha256
        or archive_declaration.get("bytes")
        != (archive_path.stat().st_size if archive_path.is_file() else None)
    ):
        failures.append("notebook_archive_contract_failed")
    return {
        "count": (
            manifest.get("executed")
            if isinstance(manifest.get("executed"), int)
            else 0
        ),
        "executed": manifest.get("executed"),
        "failed": manifest.get("failed"),
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_sha256,
        "pre_notebook_result_path": str(pre_path),
        "formal_study_result_path": str(study_result_path),
        "archive_path": str(archive_path),
        "archive_sha256": archive_sha256,
        "archive_bytes": (
            archive_path.stat().st_size if archive_path.is_file() else None
        ),
        "archive_sha256_path": (
            archive_declaration.get("target_sha256")
            if isinstance(archive_declaration, Mapping)
            else None
        ),
        "local_cache_root": manifest.get("notebook_local_cache_root"),
        "publication": manifest.get("publication"),
    }


def build_resume_result(
    *,
    source_evidence_path: Path,
    post_panel_evidence_path: Path,
    readiness_path: Path,
    stage_ledger_path: Path,
    guard_pointer_path: Path,
    canonical_panel_evidence_path: Path,
    source_output: Path,
    continuation_root: Path,
    hot_root: Path,
    study_config: Path,
    notebook_archive: Path,
    business_revision: str,
    execution_revision: str,
    continuation_id: str,
    business_exit_code: int,
) -> dict[str, Any]:
    failures: list[str] = []
    source_output = Path(source_output).resolve()
    continuation_root = Path(continuation_root).resolve()
    hot_root = Path(hot_root).resolve()
    if business_revision != BUSINESS_SHA:
        failures.append("business_revision_mismatch")
    if not SHA40.fullmatch(execution_revision):
        failures.append("execution_revision_invalid")
    if int(business_exit_code) != 0:
        failures.append(f"business_nonzero_exit:{int(business_exit_code)}")

    source = _load_evidence(
        Path(source_evidence_path), "source_evidence", failures
    )
    post = _load_evidence(
        Path(post_panel_evidence_path), "post_panel_evidence", failures
    )
    readiness = _load_evidence(
        Path(readiness_path), "resume_readiness", failures
    )
    ledger = _load_evidence(
        Path(stage_ledger_path), "stage_ledger", failures
    )

    if (
        source.get("schema_version")
        != "intraday_resume_source_evidence_v1"
        or source.get("status") != "passed"
        or source.get("business_revision") != business_revision
        or Path(str(source.get("source_output", ""))).resolve()
        != source_output
        or source.get("reused_date_count") != 41
        or source.get("missing_date_count") != 19
        or len(source.get("expected_dates", [])) != 60
    ):
        failures.append("source_evidence_contract_failed")
    root_cause = source.get("root_cause")
    if (
        not isinstance(root_cause, Mapping)
        or root_cause.get("verification")
        != "externally_observed_not_independently_verified_in_source_logs"
        or root_cause.get("approved_exception") is not True
        or root_cause.get("claim_as_source_native_evidence") is not False
    ):
        failures.append("source_root_cause_exception_mismatch")

    expected_dates = list(map(str, source.get("expected_dates", [])))
    reused_dates = list(map(str, source.get("reused_dates", [])))
    processed_dates = list(map(str, source.get("missing_dates", [])))
    if (
        post.get("schema_version")
        != "intraday_resume_post_panel_evidence_v1"
        or post.get("status") != "passed"
        or post.get("business_revision") != business_revision
        or post.get("expected_dates") != expected_dates
        or post.get("complete_dates") != expected_dates
        or post.get("missing_dates") != []
        or post.get("reused_dates") != reused_dates
        or post.get("processed_dates") != processed_dates
        or post.get("reused_date_count") != 41
        or post.get("processed_date_count") != 19
        or post.get("complete_date_count") != 60
        or post.get("missing_date_count") != 0
    ):
        failures.append("post_panel_evidence_contract_failed")
    if post.get("reused_artifacts_unchanged") is not True:
        failures.append("reused_artifacts_changed")
    if _artifact_identity(source.get("reused_artifacts")) != (
        _artifact_identity(post.get("reused_artifacts"))
    ):
        failures.append("reused_artifact_hash_mismatch")

    if (
        readiness.get("schema_version") != "intraday_resume_readiness_v1"
        or readiness.get("status") != "passed"
        or readiness.get("ready") is not True
        or readiness.get("business_revision") != business_revision
        or readiness.get("execution_revision") != execution_revision
        or readiness.get("reused_date_count") != 41
        or readiness.get("missing_date_count") != 19
        or readiness.get("failures") != []
    ):
        failures.append("resume_readiness_contract_failed")
    if (
        readiness.get("semantic_diff_empty") is not True
        or readiness.get("semantic_diff", {}).get("status") != "passed"
        or readiness.get("semantic_diff", {}).get("paths") != []
    ):
        failures.append("semantic_diff_not_empty")

    stages = ledger.get("stages")
    if (
        ledger.get("schema_version") != "intraday_evaluation_stages_v1"
        or ledger.get("status") != "completed"
        or ledger.get("stage_order") != list(STAGES)
        or not isinstance(stages, Mapping)
        or set(stages) != set(STAGES)
        or any(
            not isinstance(stages.get(stage), Mapping)
            or stages[stage].get("status") != "completed"
            or stages[stage].get("exit_code") != 0
            or stages[stage].get("failures") != []
            for stage in STAGES
        )
    ):
        failures.append("stage_ledger_not_completed")

    guard = _guard_evidence(Path(guard_pointer_path), failures)
    try:
        canonical_panel = validate_canonical_panel_evidence(
            Path(canonical_panel_evidence_path),
            source_output=source_output,
            expected_owner_root=continuation_root,
        )
        summaries = [str(canonical_panel["panel"]["summary"])]
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        canonical_panel = {}
        summaries = []
        failures.append("canonical_panel_evidence_invalid")

    evaluation = _evaluation_evidence(
        source_output, business_revision, expected_dates, failures
    )
    validation_path = source_output / "INTRADAY_VALIDATION.json"
    validation = _load_evidence(
        validation_path, "intraday_validation", failures
    )
    compatibility = validation.get("control_compatibility")
    control_provenance = (
        compatibility.get("revision_provenance")
        if isinstance(compatibility, Mapping)
        else None
    )
    control_script = (
        control_provenance.get("control_script")
        if isinstance(control_provenance, Mapping)
        else None
    )
    business_validator = (
        compatibility.get("business_validator")
        if isinstance(compatibility, Mapping)
        else None
    )
    source_patch = (
        compatibility.get("source_patch")
        if isinstance(compatibility, Mapping)
        else None
    )
    provenance_compatibility = (
        control_provenance.get("compatibility")
        if isinstance(control_provenance, Mapping)
        else None
    )
    business_validator_sha = (
        business_validator.get("sha256")
        if isinstance(business_validator, Mapping)
        else None
    )
    control_script_path = (
        Path(str(control_script.get("path", ""))).expanduser().resolve()
        if isinstance(control_script, Mapping)
        else None
    )
    business_validator_path = (
        Path(str(business_validator.get("path", ""))).expanduser().resolve()
        if isinstance(business_validator, Mapping)
        else None
    )
    if (
        validation.get("schema_version")
        != "formal-intraday-validation-v1"
        or validation.get("status") != "complete"
        or validation.get("revision") != business_revision
        or validation.get("inventory", {}).get(
            "final_evaluation_bundle_count"
        )
        != 165
        or validation.get("panel", {}).get("dates") != expected_dates
        or validation.get("panel", {}).get("date_count") != 60
        or not isinstance(compatibility, Mapping)
        or compatibility.get("schema_version")
        != "intraday-v4-validation-control-compatibility-v2"
        or compatibility.get("status") != "applied"
        or compatibility.get("legacy_validator_excluded_base_factors")
        != ["f08", "f09", "f48", "f49", "f50", "f53"]
        or compatibility.get("v4_registry_excluded_base_factors")
        != ["ctrl05", "f08", "f09", "f39", "f48", "f49", "f50", "f53"]
        or compatibility.get("approved_added_base_factors")
        != ["ctrl05", "f39"]
        or compatibility.get("business_semantics_changed") is not False
        or not isinstance(source_patch, Mapping)
        or source_patch.get("schema_version")
        != "intraday-v4-validator-source-patch-v1"
        or source_patch.get("status") != "applied"
        or source_patch.get("original_source_sha256")
        != business_validator_sha
        or not isinstance(source_patch.get("patched_source_sha256"), str)
        or len(source_patch.get("patched_source_sha256", "")) != 64
        or not isinstance(source_patch.get("patch_sha256"), str)
        or len(source_patch.get("patch_sha256", "")) != 64
        or source_patch.get("transformations")
        != [
            {
                "kind": "exact_path_token_correction",
                "from": "panel_win09300933",
                "to": "panel_win0930_0933",
                "occurrences": 1,
                "business_semantics_changed": False,
            }
        ]
        or Path(str(compatibility.get("continuation_root", ""))).resolve()
        != continuation_root
        or not isinstance(control_provenance, Mapping)
        or control_provenance.get("business_revision") != business_revision
        or control_provenance.get("execution_revision") != execution_revision
        or control_provenance.get("control_revision") != execution_revision
        or not isinstance(provenance_compatibility, Mapping)
        or provenance_compatibility.get("patch_sha256")
        != source_patch.get("patch_sha256")
        or not isinstance(control_script_path, Path)
        or not control_script_path.is_file()
        or control_script.get("sha256") != _sha256(control_script_path)
        or not isinstance(business_validator_path, Path)
        or not business_validator_path.is_file()
        or business_validator.get("business_revision") != business_revision
        or business_validator.get("sha256")
        != _sha256(business_validator_path)
    ):
        failures.append("intraday_validation_contract_failed")

    try:
        study = yaml.safe_load(
            Path(study_config).resolve().read_text(encoding="utf-8")
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        study = {}
        failures.append("study_config_unreadable")
    if (
        _automatic_retain_reject(study) is not False
        or validation.get("automatic_retain_reject", False) is not False
    ):
        failures.append("automatic_retain_reject_enabled")

    notebooks = _notebook_evidence(
        source_output=source_output,
        continuation_root=continuation_root,
        notebook_archive=Path(notebook_archive),
        business_revision=business_revision,
        execution_revision=execution_revision,
        evaluation_manifest_sha256=evaluation.get("manifest_sha256"),
        failures=failures,
    )

    algobench = source_output / "algobench"
    forbidden = (
        algobench / "panel_win09301030",
        algobench / "labels_d1_1030",
        algobench
        / "evaluations"
        / "evaluation=interday_open1h_formal9_v1",
        algobench / "calibration" / "open1h_v1",
        algobench
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / "win_0930_1030",
        algobench
        / "hist_baselines"
        / "hist_baseline_v1"
        / "win_0930_1030",
    )
    present_forbidden = [str(path) for path in forbidden if path.exists()]
    if present_forbidden:
        failures.append("forbidden_artifacts_present")
    hot_files = (
        sorted(str(path) for path in hot_root.rglob("*") if path.is_file())
        if hot_root.is_dir()
        else ["<hot-root-missing>"]
    )
    if hot_files:
        failures.append("hot_root_not_file_empty")

    failures = sorted(set(failures))
    passed = not failures
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "completed" if passed else "failed",
        "acceptance_status": "passed" if passed else "failed",
        "acceptance_failures": failures,
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "source_run_id": source_output.name,
        "continuation_id": continuation_id,
        "source_output": str(source_output),
        "continuation_root": str(continuation_root),
        "business_exit_code": int(business_exit_code),
        "resume": {
            "reused_date_count": 41 if passed else len(reused_dates),
            "processed_date_count": 19 if passed else len(processed_dates),
            "failed_date_count": 0 if passed else None,
        },
        "source_root_cause": root_cause,
        "panel_summary": summaries,
        "canonical_panel_evidence": canonical_panel,
        "evaluation": evaluation,
        "validation": {
            "path": str(validation_path.resolve()),
            "status": validation.get("status"),
            "bundle_count": validation.get("inventory", {}).get(
                "final_evaluation_bundle_count"
            ),
            "control_compatibility": compatibility,
        },
        "notebooks": notebooks,
        "guard": guard,
        "forbidden_paths_present": present_forbidden,
        "hot_files": hot_files,
        "evidence": {
            "source": str(Path(source_evidence_path).resolve()),
            "post_panel": str(Path(post_panel_evidence_path).resolve()),
            "readiness": str(Path(readiness_path).resolve()),
            "stage_ledger": str(Path(stage_ledger_path).resolve()),
            "canonical_panel": str(
                Path(canonical_panel_evidence_path).resolve()
            ),
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-evidence", type=Path)
    parser.add_argument("--post-panel-evidence", type=Path)
    parser.add_argument("--resume-readiness", type=Path)
    parser.add_argument("--stage-ledger", type=Path)
    parser.add_argument("--guard-pointer", type=Path)
    parser.add_argument("--canonical-panel-evidence", type=Path)
    parser.add_argument("--source-output", type=Path, required=True)
    parser.add_argument("--continuation-root", type=Path, required=True)
    parser.add_argument("--hot-root", type=Path)
    parser.add_argument("--study-config", type=Path)
    parser.add_argument("--notebook-archive", type=Path)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--continuation-id", required=True)
    parser.add_argument("--business-exit-code", type=int)
    parser.add_argument("--prior-continuation-root", type=Path)
    parser.add_argument("--panel-continuation-root", type=Path)
    parser.add_argument("--canonical-panel-output", type=Path)
    parser.add_argument("--json-output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.canonical_panel_output is not None:
        payload = build_canonical_panel_evidence(
            source_output=args.source_output,
            owner_continuation_root=args.continuation_root,
            business_revision=args.business_revision,
            execution_revision=args.execution_revision,
            prior_continuation_root=args.prior_continuation_root,
            panel_continuation_root=args.panel_continuation_root,
        )
        _atomic_json(args.canonical_panel_output.resolve(), payload)
        print(
            json.dumps(
                {
                    "status": payload["status"],
                    "canonical_panel_evidence": str(
                        args.canonical_panel_output.resolve()
                    ),
                },
                sort_keys=True,
            )
        )
        return 0
    required = {
        "source_evidence": args.source_evidence,
        "post_panel_evidence": args.post_panel_evidence,
        "resume_readiness": args.resume_readiness,
        "stage_ledger": args.stage_ledger,
        "guard_pointer": args.guard_pointer,
        "canonical_panel_evidence": args.canonical_panel_evidence,
        "hot_root": args.hot_root,
        "study_config": args.study_config,
        "notebook_archive": args.notebook_archive,
        "business_exit_code": args.business_exit_code,
        "json_output": args.json_output,
    }
    missing = sorted(name for name, value in required.items() if value is None)
    if missing:
        raise ValueError(f"resume result arguments are missing: {missing}")
    payload = build_resume_result(
        source_evidence_path=args.source_evidence,
        post_panel_evidence_path=args.post_panel_evidence,
        readiness_path=args.resume_readiness,
        stage_ledger_path=args.stage_ledger,
        guard_pointer_path=args.guard_pointer,
        canonical_panel_evidence_path=args.canonical_panel_evidence,
        source_output=args.source_output,
        continuation_root=args.continuation_root,
        hot_root=args.hot_root,
        study_config=args.study_config,
        notebook_archive=args.notebook_archive,
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        continuation_id=args.continuation_id,
        business_exit_code=args.business_exit_code,
    )
    assert args.json_output is not None
    _atomic_json(args.json_output.resolve(), payload)
    print(
        json.dumps(
            {
                "status": payload["status"],
                "acceptance_status": payload["acceptance_status"],
                "failure_count": len(payload["acceptance_failures"]),
            },
            sort_keys=True,
        )
    )
    return 0 if payload["acceptance_status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
