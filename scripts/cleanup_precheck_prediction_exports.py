"""保留完整恢复点，清理可以逐字节重建的预测表导出。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

from cleanup_calibration_storage import digest, no_references
from cleanup_wangly_s3 import Objects, apply, utc, write_json


PREFIX = "outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z/"
KEYS = {
    "canonical": PREFIX + "analysis_checkpoints/predictions/predictions.parquet",
    "parquet": PREFIX + "tables/predictions.parquet",
    "csv": PREFIX + "tables/predictions.csv",
    "manifest": PREFIX + "analysis_checkpoints/predictions/manifest.json",
    "result": PREFIX + "RESULT.json",
}
COLUMNS = ["date", "code", "prediction", "kernel", "model", "alpha"]


class VersioningObjects(Objects):
    def account(self):
        """仅提供删除器需要的版本状态，不读取账户、配额或管理接口。"""
        with self.request("GET", "/wangly", params={"versioning": ""}) as response:
            root = ET.fromstring(response.read(65536))
        if root.tag.rsplit("}", 1)[-1] != "VersioningConfiguration":
            raise ValueError("桶版本响应类型不符")
        status = root.findtext("{*}Status")
        if status not in (None, "", "Enabled", "Suspended"):
            raise ValueError("桶版本状态未知")
        return {"details": {"versioning": status == "Enabled", "versioningSuspended": status == "Suspended"}}


class HashText:
    def __init__(self):
        self.hash = hashlib.sha256()
        self.bytes = 0

    def write(self, text):
        raw = text.encode("utf-8")
        self.hash.update(raw)
        self.bytes += len(raw)
        return len(text)

    def flush(self):
        pass


def csv_fingerprint(parquet_path):
    import pyarrow.parquet as pq
    parquet = pq.ParquetFile(parquet_path)
    sink, rows = HashText(), 0
    for batch in parquet.iter_batches(batch_size=65536, use_threads=False):
        frame = batch.to_pandas()
        frame.to_csv(sink, index=False, header=rows == 0, lineterminator="\n")
        rows += len(frame)
    return dict(bytes=sink.bytes, sha256=sink.hash.hexdigest(), rows=rows,
                columns=parquet.schema_arrow.names)


def read_document(objects, identity, *, bucket='wangly',compressed=False):
    if bucket not in {'wenjie','wangly'}:
        raise ValueError('control document bucket is not registered')
    with objects.request("GET", "/"+bucket+"/" + identity["key"],
                         headers={"If-Match": identity["etag"]}) as response:
        raw = response.read(identity["bytes"] + 1)
    if len(raw) != identity["bytes"] or objects.head(identity["key"]) != identity:
        raise ValueError("文档回读期间身份改变")
    if compressed:
        import gzip
        document=gzip.decompress(raw)
    else:
        document=raw
    return json.loads(document), hashlib.sha256(raw).hexdigest()


def prove(objects, *, work_root=None):
    import pandas as pd
    import pyarrow
    identities = {name: objects.head(key) for name, key in KEYS.items()}
    manifest, manifest_hash = read_document(objects, identities["manifest"])
    result, result_hash = read_document(objects, identities["result"])
    if result.get("status") != "complete" or manifest.get("status") != "complete":
        raise ValueError("仅可清理已完成任务的导出")
    receipt = manifest["tables"]["predictions"]
    if (receipt["path"] != "predictions.parquet" or receipt["columns"] != COLUMNS
            or receipt["bytes"] != identities["canonical"]["bytes"]):
        raise ValueError("预测恢复点清单不符")
    with tempfile.TemporaryDirectory(prefix="wangly-prediction-export-proof-", dir=work_root) as folder:
        local = Path(folder) / "canonical.parquet"
        h, size = hashlib.sha256(), 0
        with objects.request("GET", "/wangly/" + KEYS["canonical"],
                             headers={"If-Match": identities["canonical"]["etag"]}) as response, local.open("xb") as out:
            for block in iter(lambda: response.read(8 * 1024**2), b""):
                size += len(block)
                if size > receipt["bytes"]:
                    raise ValueError("恢复点超过登记大小")
                out.write(block)
                h.update(block)
        if size != receipt["bytes"] or h.hexdigest() != receipt["sha256"]:
            raise ValueError("恢复点完整哈希不同")
        parquet_hash = objects.hash(identities["parquet"])
        if parquet_hash != h.hexdigest():
            raise ValueError("Parquet 导出与恢复点字节不同")
        csv_hash = objects.hash(identities["csv"])
        regenerated = csv_fingerprint(local)
        if regenerated != dict(bytes=identities["csv"]["bytes"], sha256=csv_hash,
                               rows=receipt["rows"], columns=COLUMNS):
            raise ValueError("CSV 导出不能从恢复点逐字节重建")
    for name, identity in identities.items():
        if objects.head(KEYS[name]) != identity:
            raise ValueError("证明期间对象身份改变")
    return dict(schema="precheck-prediction-exports-proof-v1", utc=utc(), complete=True,
                identities=identities, sha256=dict(canonical=h.hexdigest(), parquet=parquet_hash,
                csv=csv_hash, manifest=manifest_hash, result=result_hash), regenerated_csv=regenerated,
                versions=dict(pandas=pd.__version__, pyarrow=pyarrow.__version__),
                reconstruction=dict(batch_size=65536, index=False, encoding="utf-8", lineterminator="\n"))


def cleanup_plan(proof):
    if proof.get("schema") != "precheck-prediction-exports-proof-v1" or proof.get("complete") is not True:
        raise ValueError("缺少完整导出重建证明")
    identities, hashes = proof["identities"], proof["sha256"]
    if set(identities) != set(KEYS) or any(identities[n]["key"] != k for n, k in KEYS.items()):
        raise ValueError("证明越出固定任务对象范围")
    if hashes["canonical"] != hashes["parquet"] or proof["regenerated_csv"] != dict(
            bytes=identities["csv"]["bytes"], sha256=hashes["csv"],
            rows=proof["regenerated_csv"]["rows"], columns=COLUMNS):
        raise ValueError("导出重建证明不一致")
    entries = [dict(target=identities[name], sha256=hashes[name],
                    classification="duplicate" if name == "parquet" else "obsolete",
                    retained_source=identities["canonical"],
                    reason="完整预测恢复点保留，导出可逐字节重建",
                    proof=dict(canonical_sha256=hashes["canonical"],
                               manifest_sha256=hashes["manifest"], result_sha256=hashes["result"],
                               regenerated_csv=proof["regenerated_csv"], versions=proof["versions"],
                               reconstruction=proof["reconstruction"])) for name in ("parquet", "csv")]
    return dict(schema="wangly-s3-cleanup-v1", bucket="wangly", allowed_prefixes=[PREFIX + "tables/"],
                protected_prefixes=[PREFIX + "analysis_checkpoints/", PREFIX + "panel/"],
                max_delete_bytes=sum(row["target"]["bytes"] for row in entries), entries=entries)


def retire(objects, proof_path, expected_sha256, receipt_path):
    proof_bytes = Path(proof_path).read_bytes()
    if os.getuid() != 1007 or hashlib.sha256(proof_bytes).hexdigest() != expected_sha256:
        raise ValueError("清理账户或证明 SHA-256 不符")
    proof = json.loads(proof_bytes)
    plan = cleanup_plan(proof)
    receipt_path = Path(receipt_path)
    objects_receipt = receipt_path.with_suffix(".objects.json")
    write_json(receipt_path, dict(complete=False, proof_sha256=expected_sha256,
                                 objects_receipt=str(objects_receipt)))
    for name in ("canonical", "manifest", "result"):
        if objects.hash(proof["identities"][name]) != proof["sha256"][name]:
            raise ValueError("保留材料与证明不同")
    plan_path = Path(receipt_path).with_suffix(".plan.json")
    if plan_path.exists() and json.loads(plan_path.read_text(encoding="utf-8")) != plan:
        raise ValueError("已有清理清单内容不同")
    write_json(plan_path, plan)
    def check_run_references(paths):
        run_root = PREFIX.rstrip("/")
        no_references(["/home/wangly/hdd-store/" + run_root, "sirui-wangly/wangly/" + run_root, *paths])
    receipt = apply(objects, plan_path, objects_receipt, digest(plan_path), reference_check=check_run_references)
    for name in ("canonical", "manifest", "result"):
        if objects.hash(proof["identities"][name]) != proof["sha256"][name]:
            raise ValueError("最终保留材料核验失败")
    receipt = dict(receipt, proof_sha256=expected_sha256, retained_verified=True,
                   objects_receipt=str(objects_receipt))
    write_json(receipt_path, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prove", "apply"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--proof", type=Path)
    parser.add_argument("--proof-sha256")
    args = parser.parse_args()
    objects = VersioningObjects(timeout=30)
    if args.mode == "prove":
        value = prove(objects, work_root="/tmp")
        write_json(args.out, value)
        print(json.dumps(dict(complete=True, proof_sha256=digest(args.out),
                              reclaimable_bytes=cleanup_plan(value)["max_delete_bytes"])), flush=True)
    else:
        value = retire(objects, args.proof, args.proof_sha256, args.out)
        print(json.dumps(dict(complete=value["complete"], removed_bytes=value["removed_bytes"])), flush=True)


if __name__ == "__main__":
    main()
