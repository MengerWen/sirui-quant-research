#!/usr/bin/env python3
"""Finalize complete-process samples and verify the production performance gate."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
for name in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / name))

import pandas as pd
from algobench.formal_factor_performance_contract import complete_process_sample, compare_complete_days
from algobench.formal_factor_performance_contract import guard_business_acceptance
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES, validate_performance_gate
from algobench.formal_model328_manifest import load_feature_manifest, content_hash
from algobench.formal_corrected344_manifest import load_corrected344_manifest
from algobench.formal_raw_bank_startup import object_publication_settings
from algobench.ml.artifacts import atomic_write_json
from algobench.artifact_io import ObjectPublication, publish_file


def _read_json_digest(path, publisher):
    if publisher:
        return publisher.read_json(path, with_sha256=True)
    raw = Path(path).read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def read_reference(item):
    path = Path(item["path"])
    publisher = ObjectPublication(**item["object_publication"]) if item.get("object_publication") else None
    value, digest = _read_json_digest(path, publisher)
    if digest != item["sha256"]: raise ValueError("performance evidence file changed")
    if publisher is None and value.get("object_publication"):
        publisher = ObjectPublication(**value["object_publication"])
        value, digest = _read_json_digest(path, publisher)
        if digest != item["sha256"]:
            raise ValueError("performance evidence object changed")
    if value.get("schema_version") == "szse-model328-complete-process-sample-v1":
        guard = value["guard"]
        guard_path = Path(guard["path"])
        document, digest = _read_json_digest(guard_path, publisher)
        if digest != guard["sha256"]: raise ValueError("sample guard evidence changed")
        if guard_business_acceptance(document, value["identity"]) != value["business_wall_seconds"]:
            raise ValueError("sample complete-process clock differs from guard")
        if len(value['columns']) == 344:
            expected_scope = value['identity']['scientific_identity']['feature_manifest_sha256']
            candidates = [ROOT / f'因子/algobench/configs/open5m_corrected_344_scope_v{version}.json'
                for version in (1, 2, 3)]
            matched = [path for path in candidates if json.loads(path.read_text(encoding='utf-8')).get('content_sha256') == expected_scope]
            if len(matched) != 1:
                raise ValueError('sample requires one exact registered corrected344 scope')
            manifest = load_corrected344_manifest(matched[0])
        else:
            manifest = load_feature_manifest(ROOT / "因子/algobench/configs/szse_model328_feature_manifest_v1.json")
        store = ReceiptStore(value["output_root"], value["hot_root"], value["identity"], manifest, publisher=publisher)
        if store._hash(store.root / "resource_history.json") != value["resource_history_sha256"]:
            raise ValueError("sample hot staging evidence changed")
        merged = store.load(value["date"], "model328")
        if merged is None or merged["source_receipts"] != value["source_receipts"] or store.receipt_hash(value["date"], "model328") != value["merged_receipt_sha256"]:
            raise ValueError("sample durable source/day receipt changed")
    return value


def finalize(args):
    publisher = object_publication_settings(args)
    read_json = publisher.read_json if publisher else lambda path: json.loads(Path(path).read_text())
    identity = read_json(args.run_root / "run_identity.json")
    header = read_json(args.run_root / "benchmark_startup.json")
    manifest = load_feature_manifest(args.feature_manifest)
    store = ReceiptStore(args.run_root, header["hot_root"], identity, manifest, publisher=publisher)
    guard = read_json(args.guard_manifest)
    result = complete_process_sample(store, header["dates"][0], header, guard, guard_path=args.guard_manifest)
    local = Path(header["hot_root"]) / "complete_process_sample.json"
    atomic_write_json(local, result)
    digest = publish_file(local, args.output, object_publication=store.publisher)
    print(json.dumps(dict(path=str(args.output), sha256=digest,
                         seconds=result["business_wall_seconds"], performance_passed=result["performance_passed"])), flush=True)
    return 0


def scientific_audits(sample, *, audit_frame_identity=None, retained_exactness=False, proxy_maxima_reader=None,
                      include_auxiliary_audits=True, stock_evidence_only=False):
    from compare_formal_window_outputs import collect_evidence, collect_stock_evidence
    if stock_evidence_only and include_auxiliary_audits:
        raise ValueError("stock evidence collection is scoped to the old source")
    from algobench.formal_accepted_detail_retention import matches_identity
    publisher = ObjectPublication(**sample["object_publication"]) if sample.get("object_publication") else None
    read_json = publisher.read_json if publisher else lambda path: json.loads(Path(path).read_text())
    def read_frame(artifact):
        if publisher:
            with TemporaryDirectory(prefix="scientific-panel-readback-") as temporary:
                path = Path(temporary) / "panel.parquet"
                publisher.stage_verified(artifact["path"], path,
                    expected_sha256=artifact["sha256"], maximum_bytes=64 * 1024**2)
                return pd.read_parquet(path)
        return pd.read_parquet(artifact["path"])
    sources = SOURCES if include_auxiliary_audits else ("old",)
    receipts = {name: read_json(Path(sample["output_root"]) / "day_receipts" / sample["date"] / name / "receipt.json")
                for name in sources}
    old = receipts["old"]["artifacts"]
    source_manifest = next(row for row in old if row["role"] == "manifest")
    source_path = Path(source_manifest["path"])
    source_document, source_digest = _read_json_digest(source_path, publisher)
    if not matches_identity(source_path, source_manifest["sha256"], source_digest):
        raise ValueError("scientific source manifest differs from accepted receipt")
    accepted = source_document["acceptance"]
    bound_artifacts = {row["manifest"]["path"]: row["manifest"]["file_sha256"]
        for row in accepted["order_audits"]}
    def read_artifact(path):
        value, digest = _read_json_digest(path, publisher)
        if str(path) not in bound_artifacts or not matches_identity(path, bound_artifacts[str(path)], digest):
            raise ValueError("scientific artifact manifest differs from accepted order-audit receipt")
        return value
    # Source root is explicit in the order-audit pointer, independent of panel layout.
    audit = read_frame(next(item for item in old if item["role"] == "audit"))
    old_root = Path(audit.acceptance_path.iloc[0]).parent
    old_result = read_json(old_root / "result.json")
    records = old_result["factor_manifests"]
    records = [record for record in records if record["date"] == sample["date"]]
    if len(records) != 1:
        raise ValueError("scientific audit requires one committed day manifest")
    record = records[0]
    with TemporaryDirectory(prefix="model328-scientific-audit-") as temporary:
        def read_manifest(bound):
            from algobench.formal_panel import resolve_day_manifest
            telemetry = resolve_day_manifest(bound,object_publication=publisher,staging_root=temporary)
            if proxy_maxima_reader is not None:
                proxy_maxima_reader(telemetry.get("stock_proxy_bank_telemetry", ()))
            return telemetry
        if stock_evidence_only:
            return collect_stock_evidence(old_root, date=sample["date"], window_token="win_0930_0935",
                telemetry=read_manifest(record), artifact_manifest_reader=read_artifact, retained_exactness=retained_exactness)
        evidence = collect_evidence(old_root, date=sample["date"], window_token="win_0930_0935",
            telemetry_record=record, manifest_reader=read_manifest, artifact_manifest_reader=read_artifact,
            retained_exactness=retained_exactness,
            panel_reader=(lambda path: read_frame(next(item for item in old_result["output_files"]
                if Path(item["path"]) == path))) if publisher else None)
    result = {key:evidence[key] for key in ("exactness", "candidate_hash", "replacement_ids", "calibration", "label_boundary_counts")}
    for name in sources[1:]:
        frame = read_frame(next(item for item in receipts[name]["artifacts"] if item["role"] == "audit"))
        frame = frame.sort_values(["date", "code"], kind="stable").reset_index(drop=True)
        result[name] = (audit_frame_identity(frame) if audit_frame_identity is not None else
            dict(columns=frame.columns.tolist(), rows=len(frame),
                values_sha256=content_hash(pd.util.hash_pandas_object(frame, index=False).astype(str).tolist())))
    return result


def build_gate(args):
    specification = json.loads(args.evidence_spec.read_text())
    identity = json.loads(args.identity.read_text())
    if identity.get("performance_policy") == "record_only":
        baseline = read_reference(specification["reference_sample"])
        sample = read_reference(specification["sample"])
        if baseline["identity"]["scientific_identity"] != sample["identity"]["scientific_identity"]:
            raise ValueError("equivalence reference scientific input identity differs")
        exact = compare_complete_days(baseline, sample, old_evidence=scientific_audits)
        gate = dict(schema_version="szse-model328-performance-gate-v2", status="accepted", identity=identity,
            performance_policy="record_only", sample=specification["sample"],
            reference_sample=specification["reference_sample"], equivalence=exact)
        validate_performance_gate(gate, identity, read_receipt=read_reference)
        atomic_write_json(args.output, gate)
        atomic_write_json(args.comparison_output, dict(equivalence=exact,
            business_wall_seconds=sample["business_wall_seconds"], performance_passed=sample["performance_passed"],
            performance_policy="record_only"))
        return 0
    ordinary = defaultdict(list)
    roots, pids = set(), set()
    for item in specification["ordinary_samples"]:
        sample = read_reference(item)
        if sample["role"] != "optimized": raise ValueError("ordinary gate requires final optimized samples")
        if sample["output_root"] in roots or sample["process_pid"] in pids:
            raise ValueError("ordinary performance samples reuse an output directory or business process")
        roots.add(sample["output_root"]);pids.add(sample["process_pid"])
        ordinary[sample["date"]].append(item)
    comparisons = {}
    for day, item in specification["pressure_comparisons"].items():
        baseline, optimized = [read_reference(item[name]) for name in ("baseline", "optimized")]
        if baseline["role"] != "baseline" or optimized["role"] != "optimized":
            raise ValueError("pressure sample roles differ")
        exact = compare_complete_days(baseline, optimized, old_evidence=scientific_audits)
        bottleneck = read_reference(item["bottleneck_evidence"])
        if bottleneck.get("date") != day or not bottleneck.get("measured_stages") or not bottleneck.get("remaining_bottlenecks"):
            raise ValueError("pressure optimization lacks measured bottleneck evidence")
        comparisons[day] = dict(baseline=item["baseline"], optimized=item["optimized"],
            output_equivalent=True, equivalence=exact, bottleneck_evidence=item["bottleneck_evidence"])
    gate = dict(schema_version="szse-model328-performance-gate-v1", status="accepted", identity=identity,
                ordinary_samples=dict(ordinary), pressure_comparisons=comparisons)
    validate_performance_gate(gate, identity, read_receipt=read_reference)
    atomic_write_json(args.output, gate)
    comparison = dict(ordinary={day:{"seconds":[read_reference(x)["business_wall_seconds"] for x in rows]}
                               for day, rows in ordinary.items()}, pressure=comparisons)
    atomic_write_json(args.comparison_output, comparison)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample")
    for name in ("run-root", "guard-manifest", "feature-manifest", "output"):
        sample.add_argument("--" + name, type=Path, required=True)
    sample.add_argument("--object-publication-prefix")
    sample.add_argument("--object-publication-mount", type=Path)
    gate = commands.add_parser("gate")
    for name in ("evidence-spec", "identity", "output", "comparison-output"):
        gate.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    return finalize(args) if args.command == "sample" else build_gate(args)


if __name__ == "__main__": raise SystemExit(main())
