"""退役已由完整F40消费的结构定参原料，保留冻结参数、数值支持及基准。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import subprocess

from cleanup_calibration_storage import digest
from cleanup_precheck_prediction_exports import read_document
from cleanup_wangly_s3 import Objects, apply, emit, validate_target_identity
from retire_wangly_historical_artifacts import PrefetchedHashes, references

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.durable_control import durable_json
from algobench.formal_artifact_retirement import (
    COMPLETED_SOURCE_ROOT, SOURCE_REFERENCE_DATES, category, publish_record,
)

F40 = "outputs/sirui/f40-full-period-20261024/calibration/"
PREFIX = COMPLETED_SOURCE_ROOT + "daily_supports/"
CERTIFICATE = "outputs/sirui/storage-cleanup/2026-10-25-completed-sources/"
RUNTIME_SHA = "7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25"
MOUNT = "/home/wangly/hdd-store/"


def document(objects, key):
    identity = objects.head(key)
    value, sha = read_document(objects, identity)
    return value, dict(identity=identity, sha256=sha)


def terminal(objects):
    records = {}
    runtime, records["runtime"] = document(objects, F40 + "runtime_parameters.json")
    acceptance, records["acceptance"] = document(objects, F40 + "final_acceptance.json")
    stages, records["stages"] = document(objects, F40 + "f40_stages.json")
    core, records["core"] = document(objects, COMPLETED_SOURCE_ROOT + "FROZEN_STRUCTURAL_CORE_BUNDLE.json")
    manifest, records["manifest"] = document(objects, PREFIX + "manifest.json")
    old, records["prior_recovery"] = document(objects, F40 + "cache_retirement/plan.json")
    if (records["runtime"]["sha256"] != RUNTIME_SHA or acceptance.get("passed") is not True
            or acceptance.get("guard_exit_code") != 0 or len(core["dates"]) != 601
            or len(set(core["dates"])) != 601 or len(old["entries"]) != 601
            or set(core["dates"]) != {r["date"] for r in old["entries"]}
            or set(core["dates"]) != {r["date"] for r in manifest["files"]}
            or runtime["structural_calibration"]["dates"] != core["dates"]
            or not SOURCE_REFERENCE_DATES.issubset(core["dates"])):
        raise ValueError("全期定参终态、日期或冻结运行包不符")
    if stages.get("source_root") != MOUNT + COMPLETED_SOURCE_ROOT.rstrip("/"):
        raise ValueError("F40原料来源不是本次结构全期目录")
    return records, old, {r["date"]:r for r in manifest["files"]}


def validate_entry(row, plan):
    validate_target_identity(row, plan)
    if (plan.get("allowed_prefixes") != [PREFIX] or row["classification"] != "obsolete"
            or category(row["target"]["key"]) not in ("completed_day_pack", "completed_f40_facts")
            or len(row.get("sha256", "")) != 64):
        raise ValueError("目标不是已完成定参的精确到期原料")


def publish(objects, name, raw):
    key = CERTIFICATE + name
    headers = {"Content-Type":"application/json", "x-amz-meta-uid":"1007",
               "x-amz-meta-gid":str(os.getgid()), "x-amz-meta-mode":str(0o100600)}
    with objects.request("PUT", "/wangly/"+key, headers=headers, data=raw) as response:
        response.read()
    identity = objects.head(key)
    if objects.hash(identity) != hashlib.sha256(raw).hexdigest():
        raise ValueError("处置凭证S3完整回读不符")


def prepare(objects, output):
    records, previous, manifests = terminal(objects)
    references([MOUNT + PREFIX, "sirui-wangly/wangly/" + PREFIX])
    started = time.monotonic()
    def inspect(row):
        day = row["date"]
        base = PREFIX + "date=" + day + "/"
        receipt, record = document(objects, base + "receipt.json")
        if record["sha256"] != manifests[day]["receipt_sha256"]:
            raise ValueError("结构日收据与冻结日清单不同："+day)
        if receipt["f40_sources_sha256"] != row["source_manifest_sha256"]:
            raise ValueError("结构与F40来源绑定不同："+day)
        archive = objects.head(base + "f40_sources.tar")
        if archive != row["source_archive"]:
            raise ValueError("原F40事实身份已变化："+day)
        pack = objects.head(base + "day_pack.arrow")
        if pack["bytes"] != receipt["pack_bytes"]:
            raise ValueError("日包字节数与收据不符："+day)
        if day in SOURCE_REFERENCE_DATES:
            return [], dict(date=day, files=[pack,archive]), None
        entries = []
        for identity, sha in ((pack,receipt["pack_sha256"]), (archive,row["source_archive_sha256"])):
            entry = dict(target=identity, sha256=sha, classification="obsolete",
                reason="601日结构与F40均已签收，冻结评分不再读取原料",
                proof=dict(date=day,category=category(identity["key"]),receipt=record))
            validate_entry(entry,dict(allowed_prefixes=[PREFIX]))
            entries.append(entry)
        recovery = dict(date=day, original_episode=row["target"], original_episode_sha256=row["sha256"],
                        former_source=archive, former_source_sha256=row["source_archive_sha256"])
        return entries, None, recovery
    entries, kept, superseded = [], [], []
    with ThreadPoolExecutor(max_workers=4) as readers:
        for index,(rows,reference,recovery) in enumerate(readers.map(inspect,previous["entries"]),1):
            entries.extend(rows)
            if reference: kept.append(reference)
            if recovery: superseded.append(recovery)
            if index % 50 == 0:emit("sources_inspected",dates=index,bytes=sum(r["target"]["bytes"] for r in entries))
    entries.sort(key=lambda r:(r["proof"]["category"],r["target"]["key"]))
    plan = dict(schema="wangly-s3-cleanup-v1", bucket="wangly", allowed_prefixes=[PREFIX],
        entries=entries, max_delete_bytes=sum(r["target"]["bytes"] for r in entries),
        terminal=records, kept_reference_dates=kept, ended_episode_recovery=superseded,
        recovery="Frozen scoring, all 601-day F40 numeric supports/audits and 11 full reference dates remain; other original input bytes and full pipeline replay expire",
        prepared_seconds=time.monotonic()-started)
    if len(entries) != 2*(601-len(SOURCE_REFERENCE_DATES)) or len(kept) != len(SOURCE_REFERENCE_DATES):
        raise ValueError("日期范围或每日日包/事实覆盖不完整")
    durable_json(output,plan)
    publish(objects,"plan.json",output.read_bytes())
    emit("plan_ready",sha256=digest(output),objects=len(entries),bytes=plan["max_delete_bytes"],kept_dates=len(kept))


def retire(objects, plan_path, receipt_path, expected_sha):
    if digest(plan_path) != expected_sha:raise ValueError("处置清单SHA不符")
    plan=json.loads(plan_path.read_text())
    current,_,_=terminal(objects)
    if current != plan["terminal"]:raise ValueError("定参终态已变化")
    roots=[MOUNT+PREFIX,"sirui-wangly/wangly/"+PREFIX]
    references(roots)
    rows=[dict(key=r["target"]["key"],bytes=r["target"]["bytes"],sha256=r["sha256"],
               category=category(r["target"]["key"])) for r in plan["entries"]]
    certificate=publish_record(COMPLETED_SOURCE_ROOT,rows,plan_sha256=expected_sha,
        revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
        reason="Completed 601-day calibration inputs expired after final parameter acceptance; reference dates and all numerical outputs remain")
    publish(objects,"retirement.json",certificate.read_bytes())
    prior=json.loads(receipt_path.read_text()) if receipt_path.exists() else dict(removed=[],prepared=None)
    removed={r["key"] for r in prior["removed"]};prepared=prior.get("prepared")
    prior_bytes=sum(r["bytes"] for r in prior["removed"])
    if prepared and objects.absent(prepared["key"]):prior_bytes+=prepared["bytes"]
    pending=[r for r in plan["entries"] if r["target"]["key"] not in removed and not
             (prepared and prepared["key"]==r["target"]["key"] and objects.absent(prepared["key"]))]
    import resource
    started=time.monotonic()
    cpu_started=resource.getrusage(resource.RUSAGE_SELF)
    source=PrefetchedHashes(objects,pending,workers=4)
    def save(path,value):
        durable_json(path,value)
        if value.get("complete") or (not value.get("prepared") and len(value["removed"])%25==0):
            publish(objects,"receipt.json",Path(path).read_bytes())
    try:
        result=apply(source,plan_path,receipt_path,expected_sha,reference_check=references,
                     entry_validator=validate_entry,receipt_writer=save)
    finally:source.close()
    current,_,_=terminal(objects)
    if current != plan["terminal"]:raise ValueError("冻结参数或终态在清理期间变化")
    for item in plan["kept_reference_dates"]:
        for identity in item["files"]:
            if objects.head(identity["key"]) != identity:raise ValueError("保留基准来源变化")
    usage=resource.getrusage(resource.RUSAGE_SELF)
    seconds=time.monotonic()-started
    cpu=usage.ru_utime+usage.ru_stime-cpu_started.ru_utime-cpu_started.ru_stime
    result.update(retained_verified=True,kept_reference_dates=len(plan["kept_reference_dates"]),
                  elapsed_seconds=seconds,cpu_seconds=cpu,average_cores=cpu/seconds,
                  attempt_removed_bytes=result['removed_bytes']-prior_bytes,
                  payload_bytes_per_second=(result['removed_bytes']-prior_bytes)/seconds,
                  peak_rss_bytes=usage.ru_maxrss*1024,retirement_certificate=str(certificate))
    save(receipt_path,result)
    emit("retirement_complete",bytes=result["removed_bytes"],objects=len(result["removed"]),seconds=result["elapsed_seconds"])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("prepare","apply"));parser.add_argument("--plan",type=Path,required=True)
    parser.add_argument("--receipt",type=Path);parser.add_argument("--plan-sha256")
    args=parser.parse_args()
    if os.getuid()!=1007 or Path.home()!=Path('/home/wangly'):raise ValueError("仅允许wangly账户")
    objects=Objects(timeout=45)
    if args.mode=="prepare":prepare(objects,args.plan)
    else:retire(objects,args.plan,args.receipt,args.plan_sha256)


if __name__=="__main__":main()
