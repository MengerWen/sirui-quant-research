"""退役旧因子库已验收日的非基准匹配边，保留面板、收据与日级统计。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import cleanup_wangly_s3 as storage
from cleanup_calibration_storage import digest, no_references, UnverifiedProcessReferences
from cleanup_s3_retired_trials import client
from retire_wangly_historical_artifacts import PrefetchedHashes

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.durable_control import durable_json
from algobench.formal_artifact_retirement import (
    WENJIE_MATCHING_ROOT as PREFIX, MATCHING_REFERENCE_DATES, category, publish_record,
)

ROOT = PREFIX.removesuffix("f40_matches/")
MOUNT = "/home/wenjie/hdd-store/"
CERTIFICATE = "outputs/sirui/storage-cleanup/2026-10-25-completed-matching/"


def references(roots):
    roots = list(roots) + [MOUNT + PREFIX, "quota/wenjie/" + PREFIX]
    for attempt in range(3):
        try:return no_references(roots, login_user="wenjie")
        except UnverifiedProcessReferences as error:
            if error.matches or attempt == 2:raise
            time.sleep(.1)


def document(objects, key):
    identity = objects.head(key)
    with objects.request("GET", "/wenjie/" + key, headers={"If-Match": identity["etag"]}) as response:
        raw = response.read(identity["bytes"] + 1)
    if len(raw) != identity["bytes"] or objects.head(key) != identity:
        raise ValueError("文档在回读期间变化")
    return json.loads(raw), dict(identity=identity, sha256=hashlib.sha256(raw).hexdigest())


def validate_entry(row, plan):
    target = row["target"]
    key = storage.object_key(target["key"])
    day = row["proof"]["date"]
    if (plan.get("bucket") != "wenjie" or plan.get("allowed_prefixes") != [PREFIX]
            or category(key) != "legacy_matching_edges" or target.get("uid") != "1005"
            or not stat.S_ISREG(int(target.get("mode") or "0"))
            or row.get("classification") != "obsolete" or not row.get("reason")
            or not re.fullmatch(r"[0-9a-f]{64}", row.get("sha256", ""))
            or date.fromisoformat(day).isoformat() != day or day in MATCHING_REFERENCE_DATES):
        raise ValueError("目标不属于已验收日的非基准匹配边")
    stem = Path(key).stem
    if key != PREFIX + stem[:2] + "/" + stem + ".parquet":raise ValueError("匹配键分桶不同")


def publish(objects, name, raw):
    key = CERTIFICATE + name
    with objects.request("PUT", "/wenjie/" + key, data=raw, headers={
            "Content-Type": "application/json", "x-amz-meta-uid": "1005",
            "x-amz-meta-gid": str(os.getgid()), "x-amz-meta-mode": str(0o100600)}) as response:response.read()
    if objects.hash(objects.head(key)) != hashlib.sha256(raw).hexdigest():raise ValueError("S3凭证回读不同")


def preserved(objects, row):
    if objects.hash(row["identity"]) != row["sha256"]:raise ValueError("保留结果的完整SHA不同")


def prepare(objects, inventory_path, plan_path):
    inventory = json.loads(inventory_path.read_text())
    if inventory.get("prefix") != PREFIX or inventory.get("complete") is not True:
        raise ValueError("匹配边盘点未完整结束")
    references([])
    listed = {r["key"]: r for r in inventory["rows"]}
    if len(listed) != len(inventory["rows"]):raise ValueError("盘点键重复")
    def inspect(key):
        receipt_key = key.removesuffix(".parquet") + ".json"
        record, proof = document(objects, receipt_key)
        identity = record["identity"]
        expected = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        if record.get("key") != expected or Path(key).stem != expected or receipt_key not in listed:
            raise ValueError("匹配收据与输入身份不符")
        day, code = identity["stock"].split("/")
        if date.fromisoformat(day).isoformat() != day or not re.fullmatch(r"\d{6}", code):raise ValueError("股票日非法")
        target = objects.head(key)
        if any(target[k] != listed[key][k] for k in ("bytes", "etag")):raise ValueError("盘点后载荷变化")
        if day in MATCHING_REFERENCE_DATES:
            return None, (day, dict(identity=target, sha256=record["edges_sha256"])), proof
        row = dict(target=target, sha256=record["edges_sha256"], classification="obsolete",
            reason="旧因子日已完整验收，匹配边的逐边复验与重放保留期结束",
            proof=dict(date=day, stock=identity["stock"], receipt=proof))
        validate_entry(row, dict(bucket="wenjie", allowed_prefixes=[PREFIX]))
        return row, (day, None), proof
    keys = sorted(k for k in listed if k.endswith(".parquet"))
    entries, controls, kept, days = [], [], [], set()
    with ThreadPoolExecutor(4) as pool:
        for index, (entry, (day, keep), proof) in enumerate(pool.map(inspect, keys), 1):
            if entry:entries.append(entry)
            if keep:kept.append(keep)
            controls.append(proof);days.add(day)
            if index % 500 == 0:storage.emit("matching_inspected", objects=index, bytes=sum(r["target"]["bytes"] for r in entries))
    def accepted(day):
        key = ROOT + "derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935/date=" + day + "/retention.json"
        value, control = document(objects, key)
        panel = value["factor_panel"]
        panel_key = ROOT + "panel_win0930_0935/shards/date=" + day + ".parquet"
        if (value.get("schema_version") != "raw-bank-verified-daily-retention-v2"
                or value.get("date") != day or value.get("full_order_validation") is not True
                or value.get("diagnostics_status") != "complete"
                or value["day_commit"].get("status") != "success"
                or panel["path"] != MOUNT + panel_key
                or value["day_commit"]["panel_parquet_sha256"] != panel["file_sha256"]):
            raise ValueError("旧因子日没有完整签收")
        retained = dict(identity=objects.head(panel_key), sha256=panel["file_sha256"])
        preserved(objects, retained)
        return control, retained
    with ThreadPoolExecutor(4) as pool:accepted_days=list(pool.map(accepted, sorted(days)))
    for control, panel in accepted_days:controls.append(control);kept.append(panel)
    plan = dict(schema="wangly-s3-cleanup-v1", bucket="wenjie", allowed_prefixes=[PREFIX],
        entries=entries, max_delete_bytes=sum(r["target"]["bytes"] for r in entries),
        preserved=controls+kept, reference_dates=sorted(MATCHING_REFERENCE_DATES),
        inventory_sha256=digest(inventory_path), accepted_dates=sorted(days),
        recovery="Final panels, aggregate diagnostics, original matching receipts and reference-date edges remain; other selected edges have no byte replay guarantee")
    durable_json(plan_path, plan);publish(objects, "plan.json", plan_path.read_bytes())
    storage.emit("plan_ready", sha256=digest(plan_path), objects=len(entries), bytes=plan["max_delete_bytes"], accepted_dates=len(days))


def retire(objects, plan_path, receipt_path, expected):
    if digest(plan_path) != expected:raise ValueError("计划SHA不同")
    plan=json.loads(plan_path.read_text());references([])
    with ThreadPoolExecutor(4) as pool:list(pool.map(lambda row:preserved(objects,row),plan["preserved"]))
    rows=[dict(key=r["target"]["key"], bytes=r["target"]["bytes"], sha256=r["sha256"],
               date=r["proof"]["date"], category="legacy_matching_edges") for r in plan["entries"]]
    certificate=publish_record(PREFIX,rows,plan_sha256=expected,
        revision=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
        reason="Completed legacy factor matching edges expired; final panels and reference dates retained")
    publish(objects,"retirement.json",certificate.read_bytes())
    prior=json.loads(receipt_path.read_text()) if receipt_path.exists() else dict(removed=[],prepared=None)
    removed={r["key"] for r in prior["removed"]};prepared=prior.get("prepared")
    prior_bytes=sum(r["bytes"] for r in prior["removed"])
    if prepared and objects.absent(prepared["key"]):prior_bytes+=prepared["bytes"]
    pending=[r for r in plan["entries"] if r["target"]["key"] not in removed and not
        (prepared and prepared["key"]==r["target"]["key"] and objects.absent(prepared["key"]))]
    import resource
    start=time.monotonic();cpu_start=resource.getrusage(resource.RUSAGE_SELF)
    source=PrefetchedHashes(objects,pending,workers=4)
    def save(path,value):
        durable_json(path,value)
        if value.get("complete") or not value.get("prepared") and len(value["removed"])%100==0:
            publish(objects,"receipt.json",Path(path).read_bytes())
    try:result=storage.apply(source,plan_path,receipt_path,expected,reference_check=references,entry_validator=validate_entry,receipt_writer=save)
    finally:source.close()
    with ThreadPoolExecutor(4) as pool:list(pool.map(lambda row:preserved(objects,row),plan["preserved"]))
    usage=resource.getrusage(resource.RUSAGE_SELF);wall=time.monotonic()-start
    cpu=usage.ru_utime+usage.ru_stime-cpu_start.ru_utime-cpu_start.ru_stime
    attempt_bytes=result["removed_bytes"]-prior_bytes
    result.update(retained_verified=True,elapsed_seconds=wall,cpu_seconds=cpu,average_cores=cpu/wall,
        attempt_removed_bytes=attempt_bytes,payload_bytes_per_second=attempt_bytes/wall,
        peak_rss_bytes=usage.ru_maxrss*1024)
    save(receipt_path,result)
    storage.emit("retirement_complete",objects=len(result["removed"]),bytes=result["removed_bytes"],seconds=wall)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("prepare","apply"));parser.add_argument("--inventory",type=Path)
    parser.add_argument("--plan",type=Path,required=True);parser.add_argument("--receipt",type=Path)
    parser.add_argument("--plan-sha256");args=parser.parse_args()
    objects=client("wenjie")
    if args.mode=="prepare":prepare(objects,args.inventory,args.plan)
    else:retire(objects,args.plan,args.receipt,args.plan_sha256)


if __name__=="__main__":main()
