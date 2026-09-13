import copy
import gzip
import json
from pathlib import Path
import tempfile

import pandas as pd
import pytest

from algobench.formal_audit_retention import retire_day, verified_retention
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
    assert gzip.decompress((root/"manifest.json.gz").read_bytes()) == original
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
    assert len(list((base/"outbox").rglob("retention.json"))) == 1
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
    with pytest.raises(ValueError, match="identity differs"):
        validate_storage_resume(tmp_path, original, {**active, "runtime_content_sha256":"changed"})
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: "因子/algobench/src/algobench/formal_engine.py\n")
    with pytest.raises(ValueError, match="calculation source change"):
        validate_storage_resume(tmp_path, original, active)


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
