"""将已释放订单的完整验收日清单和遥测迁移为有凭证的摘要。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO/"scripts"))
sys.path.insert(0, str(REPO/"因子/algobench/src"))
from algobench import formal_accepted_detail_retention as policy
from algobench.durable_control import durable_json
from cleanup_precheck_prediction_exports import VersioningObjects
from cleanup_wangly_s3 import emit

MOUNT = "/home/wangly/hdd-store/"


def key(path):
    policy.category(path)
    return str(path).removeprefix(MOUNT)


def compact_day(release, objects, scratch, *, check_references=True, storage="ext4"):
    from release_model328_order_audits import local_release_root, validate_completion, references
    from algobench.formal_order_audit_retention import validate_release_record, release_record
    summary_only = release.get('schema_version') == 'accepted-order-audit-summary-completion-v1'
    state = local_release_root(release["bucket_root"])
    if summary_only:
        from algobench.formal_order_audit_storage import summary_completion
        from release_model328_order_audits import CleanupPublication
        publisher = CleanupPublication(MOUNT.rstrip('/'), 'sirui-wangly/wangly', objects)
        if summary_completion(release['bucket_root'], publisher=publisher) != release:
            raise ValueError('摘要保留凭证身份改变')
    else:
        validate_release_record(release)
        if release_record(release["bucket_root"]) != release:raise ValueError("原始释放凭证身份改变")
        progress = json.loads((state/"progress.json").read_text())
        validate_completion(release, progress)
    if not policy.approved_bank(release["factor_bank_root"]):
        raise ValueError("摘要日不属于已批准因子库")
    if check_references:references(Path(release["raw_root"]))
    if storage == "ext4" and os.name != "nt":
        registry = policy.control_path(release["bucket_root"]+"/manifest.json").parent
        registry.mkdir(parents=True,exist_ok=True)
        if (Path.home() not in registry.resolve().parents or registry.is_symlink()
                or registry.stat().st_dev != Path.home().stat().st_dev or registry.stat().st_uid != os.getuid()):
            raise ValueError("摘要必须保存在本账户持久home文件系统")
    rows = []
    for row in release["retained"]:
        try:kind = policy.category(row["path"])
        except ValueError:continue
        rows.append((kind,row))
    if sorted(kind for kind,row in rows) != ["manifest","telemetry"]:raise ValueError("日摘要对象覆盖不同")
    results = []
    for kind,row in rows:
        path = row["path"];name = key(path)
        certificate = policy.record(path)
        if certificate and (certificate['release_sha256'] != release['content_sha256']
                or certificate['acceptance_sha256'] != release['original_acceptance']['sha256']):
            raise ValueError('日摘要断点与验收凭证不同')
        if certificate and certificate.get("storage") == "ext4":
            if certificate["original_sha256"] != row["sha256"]:raise ValueError("摘要断点与原验收不同")
            policy.summary_payload(path)
            if not objects.absent(name):
                identity = objects.head(name)
                if objects.hash(identity) != row["sha256"]:raise ValueError("待释放正文身份不同")
                if check_references:references(Path(release["raw_root"]))
                objects.delete(identity)
            results.append(certificate);continue
        identity = objects.head(name)
        actual = objects.hash(identity)
        if certificate and actual == certificate["summary_sha256"]:
            if certificate["original_sha256"] != row["sha256"]:raise ValueError("摘要断点与旧验收不一致")
            results.append(certificate);continue
        if actual != row["sha256"]:raise ValueError("摘要前完整SHA不符")
        if identity.get("uid") != "1007" or identity["bytes"] > 512*1024**2:
            raise ValueError("摘要原对象归属或大小不同")
        if kind == "telemetry" and identity["bytes"] > 180_000_000:
            raise ValueError("遥测超过本批实测内存模型的180MB输入上限")
        scratch = Path(scratch);scratch.mkdir(parents=True,exist_ok=True)
        with TemporaryDirectory(prefix="accepted-detail-",dir=scratch) as folder:
            local = Path(folder)/Path(path).name
            digest,size = hashlib.sha256(),0
            with objects.request("GET","/wangly/"+name,headers={"If-Match":identity["etag"]}) as stream, local.open("xb") as output:
                for block in iter(lambda:stream.read(1024*1024),b""):
                    size += len(block)
                    if size > identity["bytes"]:raise ValueError("摘要读取超过原对象边界")
                    digest.update(block);output.write(block)
            if size != identity["bytes"] or digest.hexdigest() != row["sha256"]:raise ValueError("摘要读取身份不同")
            opener = gzip.open if kind == "telemetry" else open
            with opener(local,"rt",encoding="utf-8") as stream:value = json.load(stream)
            if kind == "telemetry" and (value.get("status") != "success" or value.get("date") != release["date"]):
                raise ValueError("遥测日期或成功终态不同")
            audit = release['original_order_validation'] if summary_only else release['original_full_order_validation']
            includes_summary = summary_only or audit.get('order_audit_storage') == 'both'
            if kind == 'manifest' and includes_summary:
                from algobench.formal_order_audit_storage import accepted_summary_inventory
                mode = 'summary' if summary_only else 'both'
                accepted = accepted_summary_inventory(value, audit, mode=mode)
                expected_kinds = {'order_audit_summary'} | (set() if summary_only else set(audit['row_counts']))
                if set(value['metadata']['entries']) != expected_kinds:
                    raise ValueError('摘要保留的审计种类不同')
            summary = policy.summarize(value,kind,original_sha256=row["sha256"])
            if kind == "manifest":
                counts = {k:v["rows"] for k,v in summary["metadata"]["entries_summary"].items()}
                expected = {} if summary_only else dict(audit['row_counts'])
                if includes_summary:
                    expected['order_audit_summary'] = len(accepted)
                if counts != expected:raise ValueError("日摘要科学计数不同")
            del value
            raw = (json.dumps(summary,ensure_ascii=False,separators=(",",":"))+"\n").encode()
            if kind == "telemetry":raw = gzip.compress(raw,compresslevel=6,mtime=0)
            if len(raw) > 8*1024**2:raise ValueError("单对象摘要超过8MiB元数据预算")
            if storage == "ext4":policy.persist_payload(path,raw)
            certificate = policy.publish_record(dict(schema=policy.SCHEMA,path=path,category=kind,storage=storage,
                date=release["date"],original_sha256=row["sha256"],original_bytes=identity["bytes"],
                summary_sha256=hashlib.sha256(raw).hexdigest(),summary_bytes=len(raw),
                release_sha256=release["content_sha256"],acceptance_sha256=release["original_acceptance"]["sha256"]))
            if check_references:references(Path(release["raw_root"]))
            if objects.head(name) != identity:raise ValueError("替换摘要前原对象改变")
            if storage == "ext4":
                policy.summary_payload(path)
                objects.delete(identity)
            else:
                with objects.request("PUT","/wangly/"+name,data=raw,headers={"If-Match":identity["etag"],
                    "Content-Type":"application/gzip" if kind == "telemetry" else "application/json",
                    "x-amz-meta-uid":"1007","x-amz-meta-gid":str(os.getgid()),
                    "x-amz-meta-mode":identity["mode"]}) as response:response.read()
                new = objects.head(name)
                if new["bytes"] != len(raw) or objects.hash(new) != certificate["summary_sha256"]:
                    raise ValueError("日摘要持久回读失败")
            results.append(certificate)
            emit("accepted_detail_compacted",date=release["date"],category=kind,
                 original_bytes=identity["bytes"],summary_bytes=len(raw))
    # 原始验收记录保持原字节；每项当前载荷按迁移凭证重新验证。
    for row in release["retained"]:
        name = str(row["path"]).removeprefix(MOUNT)
        payload = policy.summary_payload(row["path"])
        actual = hashlib.sha256(payload).hexdigest() if payload is not None else objects.hash(objects.head(name))
        if not policy.matches_identity(row["path"],row["sha256"],actual):
            raise ValueError("摘要后保留的验收或因子结果改变")
    receipt = dict(schema=policy.SCHEMA,date=release["date"],complete=True,artifacts=results,
                   preserved_verified=len(release["retained"]))
    durable_json(state/"DETAIL_SUMMARY_COMPLETE.json",receipt)
    return receipt


def run_day(args):
    release_path,scratch,storage = args
    release = json.loads(Path(release_path).read_text())
    return compact_day(release,VersioningObjects(),scratch,storage=storage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch",type=Path,required=True)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--workers",type=int,choices=range(1,17),default=16)
    parser.add_argument("--limit",type=int)
    parser.add_argument("--storage",choices=("ext4","s3"),default="ext4")
    args = parser.parse_args()
    if os.getuid() != 1007:raise ValueError("仅允许wangly执行")
    status = VersioningObjects().account()["details"]
    if status["versioning"] or status["versioningSuspended"]:raise ValueError("版本桶不能替换日摘要")
    paths = sorted((Path.home()/".local/state/sirui/order-audit-releases").glob("*/ORDER_AUDIT_RELEASE.json"))
    if len(paths) != 271:raise ValueError("已批准的271日释放凭证覆盖不同")
    if args.limit:paths=paths[:args.limit]
    rows = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for row in pool.map(run_day,[(str(p),str(args.scratch),args.storage) for p in paths]):
            rows.append(row);durable_json(args.receipt,dict(complete=False,days=rows))
    durable_json(args.receipt,dict(complete=True,days=rows,
        original_bytes=sum(v["original_bytes"] for r in rows for v in r["artifacts"]),
        summary_bytes=sum(v["summary_bytes"] for r in rows for v in r["artifacts"])))


if __name__ == "__main__":main()
