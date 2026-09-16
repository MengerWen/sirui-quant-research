import copy
import gzip
import json
from pathlib import Path
import tempfile

import pandas as pd
import pytest

from algobench.formal_audit_retention import (
    LEGACY_SCHEMA,
    SCHEMA,
    build_retention_inventory,
    manifest_digest,
    migrate_legacy_retention,
    retention_outbox_dir,
    retention_manifest_record,
    release_full_telemetry,
    release_factor_blocks,
    retire_day,
    verified_retention,
)
from algobench.formal_day_buckets import formal_day_bucket_root, day_bucket_committed, read_day_bucket_table
from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
from algobench.formal_raw_bank_diagnostics import verify_published_order_audits
from algobench.formal_mechanism_distributions import METRICS, KEYS, reduce_order_distribution, combine_distribution_counts, evaluate_order_distributions


@pytest.fixture
def day():
    from test_formal_day_buckets import raw_bank_audit_example
    with tempfile.TemporaryDirectory(prefix="retention-") as directory:
        base = Path(directory)
        root, manifest = raw_bank_audit_example(base, 4)
        from algobench.paths import formal_panel_shard_path
        from algobench.formal_raw_bank_startup import file_identity
        panel = formal_panel_shard_path(root, manifest["date"], window_token=manifest["factor_window_token"])
        panel.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(dict(date=[manifest["date"]]*2, code=manifest["expected_codes"], factor=[.5, float("nan")])).to_parquet(panel)
        manifest.update(status="success", panel_parquet_sha256=file_identity(panel)["file_sha256"])
        yield base, root, manifest


def test_daily_release_preserves_exact_counts_coverage_and_annual_evaluation(day):
    base, output, manifest = day
    root = formal_day_bucket_root(output, manifest["date"], window_token=manifest["factor_window_token"])
    original = (root/"manifest.json").read_bytes()
    counts = None
    for kind in METRICS:
        table, _ = read_day_bucket_table(output, kind=kind, date=manifest["date"], code="000001", window_token=manifest["factor_window_token"])
        counts = combine_distribution_counts(counts, reduce_order_distribution(kind, table.to_pandas(), ["all"]))
    receipt = retire_day(output, manifest, outbox_root=base/"outbox")
    from algobench.formal_raw_bank_startup import file_identity
    assert file_identity(receipt["factor_panel"]["path"]) == receipt["factor_panel"]
    assert receipt["schema_version"] == SCHEMA
    assert receipt["day_commit"]["panel_parquet_sha256"] == manifest["panel_parquet_sha256"]
    assert not (root/"manifest.json.gz").exists()
    pd.testing.assert_frame_equal(pd.read_parquet(root/"distribution_counts.parquet").set_index(KEYS).sort_index(), counts.sort_index())
    assert not list(root.rglob("bucket=*.parquet")) and not (root/"manifest.json").exists()
    assert receipt == retire_day(output, manifest, outbox_root=base/"outbox")
    assert day_bucket_committed(output, date=manifest["date"], codes=manifest["expected_codes"], required_kinds=tuple(RAW_BANK_AUDIT_SCHEMAS), bucket_count=1, window_token=manifest["factor_window_token"])
    accepted = verify_published_order_audits(output, manifest)
    def publish(local, destination):
        import shutil
        from algobench.formal_raw_bank_startup import file_identity
        records = []
        for path in local.iterdir():
            shutil.copyfile(path, destination/path.name)
            records.append(dict(name=path.name, sha256=file_identity(path)["file_sha256"]))
        return records
    hot = base/"temp"
    hot.mkdir()
    result = evaluate_order_distributions(dict(dates=[manifest["date"]], order_audits=[accepted]), base/"evaluation", hot, publish_outputs=publish)
    assert result["passed"]
    altered = copy.deepcopy(manifest)
    altered["stock_proxy_bank_telemetry"][0]["f40_matching"][0]["matched_edge_count"] += 1
    with pytest.raises(ValueError, match="telemetry differs"):
        verify_published_order_audits(output, altered)
    (root/"distribution_counts.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="content changed"):
        verified_retention(root)


def test_compact_receipt_does_not_require_the_original_manifest_archive(day):
    base, output, manifest = day
    root = formal_day_bucket_root(output, manifest["date"], window_token=manifest["factor_window_token"])

    receipt = retire_day(output, manifest, outbox_root=base/"outbox")

    assert receipt["schema_version"] == SCHEMA
    assert receipt["retained_files"] == {
        "distribution_counts.parquet": receipt["retained_files"]["distribution_counts.parquet"]
    }
    assert receipt["day_commit"]["schema_version"] == "raw-bank-compact-day-commit-v1"
    assert verified_retention(root)["day_commit"] == receipt["day_commit"]
    assert not list(root.rglob("manifest.json.gz"))


def test_parallel_inventory_preserves_protection_and_order(day):
    base, output, manifest = day
    options = dict(window_token=manifest["factor_window_token"], outbox_root=base / "outbox")
    serial = build_retention_inventory(output, [manifest["date"]], **options)
    progress = []
    parallel = build_retention_inventory(output, [manifest["date"]], io_workers=8,
                                         progress=lambda done, total: progress.append((done, total)), **options)
    assert serial["days"] == parallel["days"]
    assert progress == [(1, 1)]


def test_remote_generation_is_readable_after_temporary_outbox_loss(day):
    from test_checkpoint_old_factor_storage import LocalObjects
    base, output, manifest = day
    receipt = retire_day(output, manifest, outbox_root=base / "outbox",
                         object_publication=LocalObjects())
    assert receipt["distribution_counts_path"].startswith("retained/")
    assert receipt["distribution_counts_path"] in receipt["retained_files"]
    checked = verify_published_order_audits(output, manifest)
    assert checked["retention"] == receipt
    assert retire_day(output, manifest, outbox_root=base / "fresh-tmp",
                      object_publication=LocalObjects()) == receipt


def test_remote_commit_and_release_do_not_require_fuse_cache_visibility(day):
    import hashlib
    from test_checkpoint_old_factor_storage import LocalObjects
    base, output, manifest = day
    class HiddenObjects(LocalObjects):
        def __init__(self):
            self.objects = {}

        def upload(self, source, target):
            self.objects[str(target)] = Path(source).read_bytes()

        def read_bytes(self, path):
            return self.objects[str(path)] if str(path) in self.objects else Path(path).read_bytes()

        def readback_sha256(self, path):
            return hashlib.sha256(self.read_bytes(path)).hexdigest()

        def stat(self, path):
            return {"size": len(self.read_bytes(path))} if self.exists(path) else None

        def exists(self, path):
            return str(path) in self.objects or Path(path).is_file()

        def assert_absent(self, path):
            assert not self.exists(path)

        def remove_verified(self, path, *, expected_sha256):
            assert self.readback_sha256(path) == expected_sha256
            if str(path) in self.objects:
                del self.objects[str(path)]
            else:
                Path(path).unlink()
    publisher = HiddenObjects()
    receipt = retire_day(output, manifest, outbox_root=base / "outbox", object_publication=publisher)
    root = Path(receipt["root"])
    assert not (root / "retention.json").exists()
    assert verified_retention(root, object_publication=publisher) == receipt
    assert retire_day(output, manifest, outbox_root=base / "fresh-tmp", object_publication=publisher) == receipt
    assert publisher.exists(root / "release.json")
    from algobench.formal_audit_retention import resolve_retention_manifest
    record = retention_manifest_record(receipt, object_publication=publisher)
    assert resolve_retention_manifest(record, object_publication=publisher) == receipt["day_commit"]


def test_telemetry_release_recovers_from_remote_intent_after_tmp_loss(day, monkeypatch):
    import algobench.formal_audit_retention as retention
    from algobench.paths import formal_panel_telemetry_path
    base, output, manifest = day
    telemetry = formal_panel_telemetry_path(output, manifest["date"],
                                            window_token=manifest["factor_window_token"])
    telemetry.parent.mkdir(parents=True, exist_ok=True)
    telemetry.write_text(json.dumps(manifest), encoding="utf-8")
    receipt = retire_day(output, manifest, outbox_root=base / "outbox")
    original_publish = retention.publish_file
    def publication(source, target, **kwargs):
        if target.name == "telemetry_release.json":
            raise RuntimeError("publication unavailable")
        return original_publish(source, target, **kwargs)
    monkeypatch.setattr(retention, "publish_file", publication)
    with pytest.raises(RuntimeError):
        release_full_telemetry(output, manifest, receipt, outbox_root=base / "outbox")
    assert not telemetry.exists()
    monkeypatch.setattr(retention, "publish_file", original_publish)
    result = release_full_telemetry(output, manifest, receipt, outbox_root=base / "fresh-tmp")
    assert result["status"] == "released"
    assert result["telemetry"] == receipt["telemetry_file"]


def test_compact_reference_survives_full_telemetry_release(day):
    from algobench.formal_panel import resolve_day_manifest
    from algobench.paths import formal_panel_telemetry_path

    base, output, manifest = day
    telemetry = formal_panel_telemetry_path(
        output, manifest["date"], window_token=manifest["factor_window_token"]
    )
    telemetry.parent.mkdir(parents=True, exist_ok=True)
    telemetry.write_text(json.dumps(manifest), encoding="utf-8")
    receipt = retire_day(output, manifest, outbox_root=base / "outbox")
    record = retention_manifest_record(receipt)
    assert resolve_day_manifest(record) == receipt["day_commit"]
    released = release_full_telemetry(
        output, manifest, receipt, outbox_root=base / "outbox"
    )
    assert released["status"] == "released" and not telemetry.exists()
    assert resolve_day_manifest(record) == receipt["day_commit"]
    assert (Path(receipt["root"]) / "telemetry_release.json").is_file()


def test_factor_blocks_release_only_after_exact_wide_panel_comparison(day):
    from algobench.formal_artifact_commit import write_factor_block_generation
    from algobench.paths import formal_panel_root, formal_panel_shard_path

    base, output, manifest = day
    panel = formal_panel_shard_path(
        output, manifest["date"], window_token=manifest["factor_window_token"]
    )
    block_root = (
        formal_panel_root(output, window_token=manifest["factor_window_token"])
        / "factor_blocks" / f"date={manifest['date']}"
    )
    write_factor_block_generation(
        block_root, pd.read_parquet(panel), factor_columns=["factor"],
        registry_hash="registry", window_hash="window",
        denominator_schema_hash="denominator", context_schema_hash="context",
    )
    receipt = retire_day(output, manifest, outbox_root=base / "outbox")
    released = release_factor_blocks(
        output, manifest, receipt, outbox_root=base / "outbox"
    )
    assert released["status"] == "released"
    assert released["equivalence"]["factor_count"] == 1
    assert not list(block_root.rglob("*"))
    assert (Path(receipt["root"]) / "factor_block_release.json").is_file()


def test_legacy_local_commit_migrates_after_details_were_legally_released(day):
    base, output, manifest = day
    root = formal_day_bucket_root(output, manifest["date"], window_token=manifest["factor_window_token"])
    original = (root/"manifest.json").read_bytes()
    first = retire_day(output, manifest, outbox_root=base/"first")
    outbox = retention_outbox_dir(base/"legacy", root)
    outbox.mkdir(parents=True)
    source_counts = root/"distribution_counts.parquet"
    (outbox/"distribution_counts.parquet").write_bytes(source_counts.read_bytes())
    (outbox/"manifest.json.gz").write_bytes(gzip.compress(original, mtime=0))
    legacy = {
        **first,
        "schema_version": LEGACY_SCHEMA,
        "retained_files": {
            "distribution_counts.parquet": first["retained_files"]["distribution_counts.parquet"],
            "manifest.json.gz": __import__("hashlib").sha256((outbox/"manifest.json.gz").read_bytes()).hexdigest(),
        },
    }
    legacy.pop("day_commit")
    prepared = outbox/"retention.json"
    prepared.write_text(json.dumps(legacy, separators=(",", ":")), encoding="utf-8")
    receipt_sha = __import__("hashlib").sha256(prepared.read_bytes()).hexdigest()
    (outbox/"local_commit.json").write_text(json.dumps({"receipt_sha256": receipt_sha}), encoding="utf-8")

    migrated = migrate_legacy_retention(output, manifest, outbox_root=base/"legacy")

    assert migrated["schema_version"] == SCHEMA
    assert migrated["migration"]["source_schema_version"] == LEGACY_SCHEMA
    assert migrated["migration"]["source_receipt_sha256"] == receipt_sha
    assert manifest_digest(manifest) == migrated["telemetry_content_sha256"]
    assert (outbox/"manifest.json.gz").exists()
    assert verified_retention(outbox, local=True)["day_commit"]["date"] == manifest["date"]


def test_inventory_is_read_only_and_lists_protected_and_exact_delete_targets(day):
    base, output, manifest = day
    root = formal_day_bucket_root(output, manifest["date"], window_token=manifest["factor_window_token"])
    before = sorted((str(path.relative_to(base)), path.stat().st_size) for path in base.rglob("*") if path.is_file())

    inventory = build_retention_inventory(
        output,
        [manifest["date"]],
        window_token=manifest["factor_window_token"],
        outbox_root=base/"outbox",
    )

    after = sorted((str(path.relative_to(base)), path.stat().st_size) for path in base.rglob("*") if path.is_file())
    row = inventory["days"][0]
    assert before == after
    assert inventory["schema_version"] == "raw-bank-retention-inventory-v1"
    assert row["protected"]["factor_panel"]["file_sha256"] == manifest["panel_parquet_sha256"]
    assert row["state"] == "details_ready"
    assert {item["path"] for item in row["delete_targets"]} == {
        str((root/"manifest.json").resolve()),
        *(str(path.resolve()) for path in root.rglob("bucket=*.parquet")),
    }


def test_failed_verification_preserves_all_details(day):
    base, output, manifest = day
    root = formal_day_bucket_root(output, manifest["date"], window_token=manifest["factor_window_token"])
    manifest["stock_proxy_bank_telemetry"][0]["f40_matching"][0]["matched_edge_count"] = 99
    with pytest.raises(ValueError, match="one-to-one"):
        retire_day(output, manifest, outbox_root=base/"outbox", bootstrap=True)
    assert (root/"manifest.json").exists() and len(list(root.rglob("bucket=*.parquet"))) == 4
    assert not (root/"retention.json").exists()


def test_full_bucket_recovery_uses_durable_prepared_receipt(day, monkeypatch):
    base, output, manifest = day
    root = formal_day_bucket_root(output, manifest["date"], window_token=manifest["factor_window_token"])
    import algobench.formal_audit_retention as module
    publish = module.publish_file
    def full(*args, **kwargs):
        raise OSError("bucket quota exceeded")
    monkeypatch.setattr(module, "publish_file", full)
    receipt = retire_day(output, manifest, outbox_root=base/"outbox", bootstrap=True)
    assert receipt["publication_pending"]
    assert not (root/"manifest.json").exists()
    assert not list(root.rglob("bucket=*.parquet"))
    assert len(list((base/"outbox").rglob("retention.v2.json"))) == 1
    assert len(list((base/"outbox").rglob("local_commit.json"))) == 1
    assert pd.read_parquet(Path(receipt["local_outbox"])/"distribution_counts.parquet")["count"].sum() > 0
    monkeypatch.setattr(module, "publish_file", publish)
    retire_day(output, manifest, outbox_root=base/"outbox")
    assert verified_retention(root)["full_order_validation"]
    assert not list(root.rglob("bucket=*.parquet"))


def test_publication_failure_preserves_details_before_remote_receipt(day, monkeypatch):
    base, output, manifest = day
    root = formal_day_bucket_root(output, manifest["date"], window_token=manifest["factor_window_token"])
    import algobench.formal_audit_retention as module
    def full(*args, **kwargs):
        raise OSError("bucket quota exceeded")
    monkeypatch.setattr(module, "publish_file", full)
    with pytest.raises(OSError, match="quota"):
        retire_day(output, manifest, outbox_root=base/"outbox")
    assert (root/"manifest.json").exists() and len(list(root.rglob("bucket=*.parquet"))) == 4


def test_interrupted_release_resumes_from_published_certificate(day, monkeypatch):
    base, output, manifest = day
    original = Path.unlink
    removed = []
    def interrupt(path, *args, **kwargs):
        if path.name.startswith("bucket="):
            if removed:
                raise OSError("interrupted deletion")
            removed.append(str(path))
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        retire_day(output, manifest, outbox_root=base/"outbox")
    monkeypatch.setattr(Path, "unlink", original)
    retire_day(output, manifest, outbox_root=base/"outbox")
    assert verify_published_order_audits(output, manifest)["row_counts"]["f40_matching_edges"] == 1


def test_storage_resume_preserves_parameters_and_rejects_formula_changes(tmp_path, monkeypatch):
    import subprocess
    from algobench.formal_audit_retention import validate_storage_resume
    original = dict(business_revision="old", window_config=dict(path="old/config", file_sha256="same"),
                    dates=["2024-01-02"], runtime_content_sha256="frozen")
    active = copy.deepcopy(original)
    active.update(business_revision="new", window_config=dict(path="new/config", file_sha256="same"))
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: "因子/algobench/src/algobench/formal_panel.py\n")
    validate_storage_resume(tmp_path, original, active)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: (
        "CONTEXT.md\n"
        "scripts/build_open5m_count_proxy_bank_result.py\n"
        "scripts/checkpoint_old_factor_storage.py\n"
        "因子/algobench/src/algobench/historical_factor_retention.py\n"
    ))
    validate_storage_resume(tmp_path, original, active)
    with pytest.raises(ValueError, match="identity differs"):
        validate_storage_resume(tmp_path, original, {**active, "runtime_content_sha256":"changed"})
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: "因子/algobench/src/algobench/formal_engine.py\n")
    with pytest.raises(ValueError, match="calculation source change"):
        validate_storage_resume(tmp_path, original, active)


@pytest.mark.parametrize("path,admitted", [
    ("decisions/2026-09-16-guard-memory-quota.md", True),
    ("decisions/calculation.py", False),
    ("因子/algobench/src/algobench/formal_bbo_matching.py", True),
    ("因子/algobench/src/algobench/formal_bbo_interval.py", True),
    ("因子/algobench/src/algobench/formal_pair_reducers.py", False),
])
def test_storage_resume_classifies_reviewed_paths(tmp_path, monkeypatch, path, admitted):
    import subprocess
    from algobench.formal_audit_retention import validate_storage_resume
    original = {"business_revision": "old", "runtime_content_sha256": "frozen",
                "window_config": {"file_sha256": "same"}}
    active = {**original, "business_revision": "new"}
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: path + "\n")
    if admitted:
        validate_storage_resume(tmp_path, original, active)
    else:
        with pytest.raises(ValueError, match="calculation source change"):
            validate_storage_resume(tmp_path, original, active)


@pytest.mark.parametrize("ramp,tokens,overlap", [(8, 1, False), (16, 0, True)])
@pytest.mark.parametrize("daily_limit", [None, 4, 16])
def test_storage_resume_admits_production_cross_day_resource_transition(
    tmp_path, monkeypatch, ramp, tokens, overlap, daily_limit
):
    import subprocess
    from algobench.formal_audit_retention import validate_storage_resume

    original = dict(
        business_revision="old", window_config=dict(path="old/config", file_sha256="same"),
        dates=["2024-01-02"], runtime_content_sha256="frozen",
        output_policy_schema_version=None,
        resolved_base_config={"file_sha256": "same",
            "resolved_lowlat_src": "/old/因子/lowlat/src",
            "resolved_snapshot_src": "/old/lv2_snapshot_workspace/src"},
        scheduler_settings={"compute_workers": 16, "derived_publication_workers": 16,
                            "compute_queue_depth": 24, "materialized_day_limit": 1,
                            "quota": {"cpu_cores": 16, "memory_gib": 120}},
    )
    active = copy.deepcopy(original)
    active.update(
        business_revision="new", output_policy_schema_version="production_compact_v1",
        resolved_base_config={"file_sha256": "same",
            "resolved_lowlat_src": "/current/因子/lowlat/src",
            "resolved_snapshot_src": "/current/lv2_snapshot_workspace/src"},
        scheduler_settings={"compute_workers": 16, "derived_publication_workers": 8,
                            "compute_queue_depth": 24, "materialized_day_limit": 2,
                            "compute_ramp_initial_workers": ramp,
                            "streaming_prefetch_queue_depth": 2,
                            "day_callback_cpu_tokens": tokens,
                            "streaming_memory_high_bytes": 88 * 1024**3,
                            "streaming_memory_resume_bytes": 80 * 1024**3,
                            "quota": {"cpu_cores": 16, "memory_gib": 128}},
    )
    if overlap:
        active["scheduler_settings"]["overlap_day_callbacks"] = True
    active["scheduler_settings"]["compute_workers_by_date"] = ({"2024-01-02": daily_limit} if daily_limit else {})
    active["scheduler_settings"]["compute_memory_budget_by_date"] = ({"2024-01-02": 50 * 1024**3} if daily_limit else {})
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: (
        "scripts/resume_open5m_raw_bank.py\n"
        "lv2_snapshot_workspace/src/snapshot/scheduler.py\n"
        "lv2_snapshot_workspace/tests/test_scheduler.py\n"
    ))
    validate_storage_resume(tmp_path, original, active)
    altered = copy.deepcopy(active)
    altered["scheduler_settings"]["compute_queue_depth"] = 23
    with pytest.raises(ValueError, match="identity differs"):
        validate_storage_resume(tmp_path, original, altered)
    if overlap:
        altered = copy.deepcopy(active)
        altered["scheduler_settings"]["overlap_day_callbacks"] = False
        with pytest.raises(ValueError, match="identity differs"):
            validate_storage_resume(tmp_path, original, altered)


def test_parallel_bucket_checks_preserve_every_row_and_distribution(day):
    base, output, manifest = day
    expected, actual = [], []
    def collect(kind, frame):
        if kind in METRICS:
            expected.append(reduce_order_distribution(kind, frame, ["all"]))
    serial = verify_published_order_audits(output, manifest, distribution_sink=collect)
    parallel = verify_published_order_audits(output, manifest, workers=2,
        consensus_groups=["all"], distribution_counts_sink=actual.append)
    assert parallel == serial
    def combined(tables):
        result = None
        for table in tables:
            result = combine_distribution_counts(result, table)
        return result.sort_index()
    pd.testing.assert_frame_equal(combined(expected), combined(actual))
    manifest["stock_proxy_bank_telemetry"][0]["f40_matching"][0]["matched_edge_count"] += 1
    with pytest.raises(ValueError, match="one-to-one"):
        verify_published_order_audits(output, manifest, workers=2)
