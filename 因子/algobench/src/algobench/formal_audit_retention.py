"""每日全量校验、保存精确分布与收据，再释放订单明细。"""

import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import time

import numpy as np
import pandas as pd

from .formal_raw_bank_startup import file_identity
from .prescreen_runtime import publish_file

SCHEMA = "raw-bank-verified-daily-retention-v1"


def validate_storage_resume(repo, original, active):
    import subprocess
    before, after = dict(original), dict(active)
    source, target = before.pop("business_revision"), after.pop("business_revision")
    for value in (before, after):
        value["window_config"] = {k:v for k,v in value["window_config"].items() if k != "path"}
    if before != after:
        raise ValueError("factor resume input, parameter or registry identity differs")
    allowed = {"formal_panel.py", "formal_day_buckets.py", "formal_raw_bank_diagnostics.py",
               "formal_mechanism_distributions.py", "formal_audit_retention.py"}
    names = subprocess.check_output(["git", "-c", "core.quotepath=false", "diff", "--name-only", source, target],
                                   cwd=repo, text=True, encoding="utf-8").splitlines()
    for name in names:
        if name.startswith(("reports/", "因子/algobench/tests/")):
            continue
        if name in {"scripts/run_guarded.py", "scripts/run_open5m_raw_bank.py",
                    "scripts/resume_open5m_raw_bank.py", "scripts/retire_open5m_raw_bank_audits.py",
                    "scripts/build_open5m_raw_bank_acceptance.py"}:
            continue
        if name.startswith("因子/algobench/src/algobench/") and Path(name).name in allowed:
            continue
        raise ValueError("storage resume includes an unapproved calculation source change: " + name)


class DailyAuditRetention:
    def __init__(self, output_root, dates, window_token, *, outbox_root, object_publication=None):
        from .paths import formal_panel_telemetry_path
        from .formal_day_buckets import formal_day_bucket_root
        self.root, self.outbox, self.publication = output_root, outbox_root, object_publication
        self.pending = []
        for day in dates:
            path = formal_panel_telemetry_path(output_root, day, window_token=window_token).with_suffix(".json.gz")
            root = formal_day_bucket_root(output_root, day, window_token=window_token)
            if path.exists() and not (root / "release.json").exists():
                self.pending.append(path)

    def __call__(self, manifest):
        receipt = retire_day(self.root, manifest, outbox_root=self.outbox, object_publication=self.publication, workers=4)
        print(json.dumps(dict(event="daily_audit_released", date=manifest["date"],
              released_bytes=sum(row["byte_size"] for row in receipt["components"])), ensure_ascii=False), flush=True)
        if self.pending:
            self._retire_pending()

    def _retire_pending(self):
        path = self.pending[0]
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            previous = json.load(stream)
        receipt = retire_day(self.root, previous, outbox_root=self.outbox, object_publication=self.publication, workers=4)
        self.pending.pop(0)
        print(json.dumps(dict(event="historical_audit_released", date=previous["date"],
              released_bytes=sum(row["byte_size"] for row in receipt["components"])), ensure_ascii=False), flush=True)

    def finish(self):
        while self.pending:
            self._retire_pending()


def manifest_digest(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def _save(path, payload):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def _owned(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise ValueError("retention file escapes the verified day root")
    return path


def _release_details(root, receipt):
    for component in receipt["components"]:
        path = _owned(root, component["relative_path"])
        if not str(Path(component["relative_path"])).replace("\\", "/").startswith("generations/"):
            raise ValueError("retirement requires a generation-owned component")
        if path.exists():
            if path.stat().st_size != component["byte_size"]:
                raise ValueError("audit component size changed before release")
            path.unlink()
    original_path = root / "manifest.json"
    if original_path.exists():
        if file_identity(original_path) != receipt["original_manifest"]:
            raise ValueError("audit manifest changed before release")
        original_path.unlink()


def verified_retention(root):
    root = Path(root)
    receipt = json.loads((root / "retention.json").read_text(encoding="utf-8"))
    if receipt["schema_version"] != SCHEMA or receipt["full_order_validation"] is not True:
        raise ValueError("daily retention verification is missing")
    for name, sha in receipt["retained_files"].items():
        if file_identity(_owned(root, name))["file_sha256"] != sha:
            raise ValueError("retained audit summary or archive content changed")
    return receipt


def retire_day(output_root, manifest, *, outbox_root, object_publication=None, bootstrap=False, workers=1):
    from .formal_artifact_commit import resolve_artifact_components
    from .formal_day_buckets import formal_day_bucket_root, DAY_BUCKET_SCHEMA_VERSION
    from .formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
    from .formal_raw_bank_diagnostics import verify_published_order_audits
    from .formal_mechanism_distributions import METRICS, KEYS, reduce_order_distribution, combine_distribution_counts
    from .paths import formal_panel_shard_path

    root = formal_day_bucket_root(output_root, manifest["date"], window_token=manifest["factor_window_token"])
    panel = formal_panel_shard_path(output_root, manifest["date"], window_token=manifest["factor_window_token"])
    panel_identity = file_identity(panel)
    if manifest.get("status") != "success" or panel_identity["file_sha256"] != manifest["panel_parquet_sha256"]:
        raise ValueError("daily factor panel differs from committed successful telemetry")
    outbox = Path(outbox_root) / hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:20]
    receipt_path = root / "retention.json"
    if receipt_path.exists():
        receipt = verified_retention(root)
        if receipt["telemetry_content_sha256"] != manifest_digest(manifest):
            raise ValueError("retention telemetry content changed")
    else:
        outbox.mkdir(parents=True, exist_ok=True)
        prepared = outbox / "retention.json"
        local_commit = outbox / "local_commit.json"
        if prepared.exists():
            receipt = json.loads(prepared.read_text(encoding="utf-8"))
            if receipt["root"] != str(root.resolve()) or receipt["telemetry_content_sha256"] != manifest_digest(manifest):
                raise ValueError("prepared retention belongs to a different day")
            for name, sha in receipt["retained_files"].items():
                if file_identity(outbox / name)["file_sha256"] != sha:
                    raise ValueError("prepared retention file changed")
            for component in receipt["components"]:
                path = _owned(root, component["relative_path"])
                if not path.exists() and local_commit.exists():
                    if json.loads(local_commit.read_text())["receipt_sha256"] != file_identity(prepared)["file_sha256"]:
                        raise ValueError("local retention commit differs from prepared receipt")
                    continue
                if file_identity(path)["file_sha256"] != component["sha256"]:
                    raise ValueError("prepared audit component changed before publication")
        else:
            original = (root / "manifest.json").read_bytes()
            bucket = json.loads(original)
            entries = bucket["metadata"]["entries"]
            if set(entries) != set(RAW_BANK_AUDIT_SCHEMAS):
                raise ValueError("daily retention requires exactly the four raw-bank audit kinds")
            codes = sorted(manifest["expected_codes"])
            if any(sorted(values) != codes for values in entries.values()):
                raise ValueError("daily retention stock coverage differs")
            components = resolve_artifact_components(root, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION)
            mappings = {tuple(entry["metadata"]["consensus_groups"])
                        for entry in entries["raw_consensus_orders"].values()
                        if entry["metadata"].get("consensus_groups")}
            if len(mappings) > 1:
                raise ValueError("consensus group mapping differs between stocks")
            groups = next(iter(mappings), ())
            total = pd.DataFrame(columns=[*KEYS, "count"]).set_index(KEYS).astype(np.int64)
            def collect(kind, frame):
                nonlocal total
                if kind in METRICS:
                    total = combine_distribution_counts(total, reduce_order_distribution(kind, frame, groups))
            def collect_counts(counts):
                nonlocal total
                total = combine_distribution_counts(total, counts)
            checked = verify_published_order_audits(output_root, manifest,
                distribution_sink=collect, distribution_counts_sink=collect_counts,
                workers=workers, consensus_groups=groups, require_details=True)
            total.reset_index().to_parquet(outbox / "distribution_counts.parquet", index=False)
            with (outbox / "distribution_counts.parquet").open("rb+") as stream:
                os.fsync(stream.fileno())
            _save(outbox / "manifest.json.gz", gzip.compress(original, compresslevel=6, mtime=0))
            if hashlib.sha256(gzip.decompress((outbox / "manifest.json.gz").read_bytes())).hexdigest() != checked["manifest"]["file_sha256"]:
                raise ValueError("audit manifest archive differs from verified source")
            receipt = dict(schema_version=SCHEMA, root=str(root.resolve()), date=manifest["date"],
                factor_window_token=manifest["factor_window_token"], bucket_count=bucket["metadata"]["bucket_count"],
                expected_codes=codes, kinds=sorted(entries), row_counts=checked["row_counts"],
                full_order_validation=True, verified_unix=time.time(),
                verification_workers=workers,
                telemetry_content_sha256=manifest_digest(manifest), original_manifest=checked["manifest"],
                factor_panel=panel_identity,
                verifier=file_identity(Path(__file__).with_name("formal_raw_bank_diagnostics.py")),
                reducer=file_identity(Path(__file__).with_name("formal_mechanism_distributions.py")),
                components=[dict(relative_path=str(path.relative_to(root)), byte_size=path.stat().st_size,
                                 sha256=bucket["metadata"]["component_file_sha256"][name])
                            for name, path in sorted(components.items())],
                retained_files={name:file_identity(outbox / name)["file_sha256"]
                                for name in ("distribution_counts.parquet", "manifest.json.gz")})
            _save(prepared, json.dumps(receipt, ensure_ascii=False, separators=(",", ":")).encode())
            if os.name == "posix":
                descriptor = os.open(outbox, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        # 满桶恢复以持久化本地收据为提交点；远端回读成功前保留整个恢复包。
        if bootstrap:
            _save(local_commit, json.dumps(dict(receipt_sha256=file_identity(prepared)["file_sha256"])).encode())
            if os.name == "posix":
                descriptor = os.open(outbox, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            _release_details(root, receipt)
        try:
            for name, sha in receipt["retained_files"].items():
                publish_file(outbox / name, root / name, expected_sha256=sha, object_publication=object_publication)
            # 收据曾被 exists 探测；通过挂载写入以更新 S3FS 的负缓存。
            _save(receipt_path, prepared.read_bytes())
            receipt_sha = file_identity(prepared)["file_sha256"]
            if file_identity(receipt_path)["file_sha256"] != receipt_sha:
                raise ValueError("retention receipt file readback differs")
            if object_publication is not None and object_publication.readback_sha256(receipt_path) != receipt_sha:
                raise ValueError("retention receipt object readback differs")
        except (OSError, RuntimeError):
            if not bootstrap:
                raise
            return {**receipt, "publication_pending": True, "local_outbox": str(outbox)}
        receipt = verified_retention(root)
    # 收据发布完成后可重复删除，崩溃恢复不会再次要求已经释放的明细。
    _release_details(root, receipt)
    _save(root / "release.json", json.dumps(dict(schema_version=SCHEMA,
        retention=file_identity(receipt_path), completed_unix=time.time()), separators=(",", ":")).encode())
    if outbox.exists():
        if not outbox.resolve().is_relative_to(Path(outbox_root).resolve()) or outbox.is_symlink():
            raise ValueError("retention outbox cleanup escapes its local root")
        shutil.rmtree(outbox)
    return receipt
