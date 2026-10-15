"""核验601日封存结果后，到期清理仅含成功过程事件的校准日志。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cleanup_calibration_storage import digest, no_references
from cleanup_completed_calibration_hot import terminal_proof
from cleanup_precheck_prediction_exports import VersioningObjects, read_document
from cleanup_wangly_s3 import MOUNT, apply, utc, validate_target_identity

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.durable_control import durable_json

PREFIX = "outputs/sirui/published/structural-calibration-grouped-v1/full-601d-20261010T1330Z/calibration/"
SCHEMA = "sealed-calibration-progress-retirement-v1"
TARGET = re.compile(re.escape(PREFIX) + r"daily_evidence/date=(\d{4}-\d{2}-\d{2})/scheduler_progress\.jsonl")
EVENTS = frozenset({"stock_task_start", "consumer_start", "response_progress", "consumer_progress",
                    "consumer_complete", "stock_task_complete"})
TASK_EVENTS = ("stock_task_start", "consumer_start", "consumer_complete", "stock_task_complete")
EXPECTED_BYTES = 15_451_530_285
EXPECTED_DAYS = 601


def target_day(key):
    matched = TARGET.fullmatch(key)
    if matched is None:
        raise ValueError("只允许固定601日校准根的 scheduler_progress.jsonl")
    day = matched.group(1)
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("进度日期非法")
    return day


def summarize_progress(lines, day, expected_stocks):
    """完整读取并绑定原字节；异常、重复终态与缺失任务一律保留原日志。"""
    h, size, count = hashlib.sha256(), 0, 0
    events, statuses, task_codes = Counter(), Counter(), defaultdict(set)
    elapsed = defaultdict(float)
    first, last = None, None
    for line in lines:
        h.update(line)
        size += len(line)
        event = json.loads(line)
        kind, status, code = event.get("event_type"), event.get("status"), event.get("code")
        if (event.get("schema_version") != "worker-progress-event-v1" or event.get("date") != day
                or kind not in EVENTS or not isinstance(code, str) or not re.fullmatch(r"\d{6}", code)
                or event.get("exception_type") or event.get("exception_message")
                or status != ("done" if kind in ("consumer_complete", "stock_task_complete") else "running")
                or event.get("consumer") not in ("", "open5m_structural_calibration_v2")):
            raise ValueError("进度含未知或异常事件，保留原日志")
        if kind in TASK_EVENTS:
            if code in task_codes[kind]:
                raise ValueError("进度任务事件重复，保留原日志")
            task_codes[kind].add(code)
        duration = float(event.get("elapsed_seconds", 0))
        if not 0 <= duration < float("inf"):
            raise ValueError("进度耗时非法")
        elapsed[kind] += duration
        stamp = event["timestamp"]
        first = stamp if first is None else min(first, stamp)
        last = stamp if last is None else max(last, stamp)
        events[kind] += 1
        statuses[status] += 1
        count += 1
    starts = task_codes["stock_task_start"]
    if len(starts) != expected_stocks or any(task_codes[kind] != starts for kind in TASK_EVENTS):
        raise ValueError("逐股启动和完成事件与终态数量不符")
    return dict(sha256=h.hexdigest(), bytes=size, records=count, event_counts=dict(events),
                status_counts=dict(statuses), elapsed_seconds_sum=dict(elapsed),
                first_timestamp=first, last_timestamp=last, completed_stocks=len(starts),
                completed_codes_sha256=hashlib.sha256("\n".join(sorted(starts)).encode()).hexdigest(),
                exceptions=0)


def prove_day(objects, target):
    day = target_day(target["key"])
    if objects.head(target["key"]) != target:
        raise ValueError("进度目标身份改变")
    base = PREFIX + "daily_supports/date=" + day + "/"
    retained, documents = {}, {}
    for name in ("day_summary.json", "input_receipt.json", "receipt.json"):
        identity = objects.head(base + name)
        value, sha = read_document(objects, identity)
        retained[name] = dict(identity=identity, sha256=sha)
        documents[name] = value
    summary, inputs, receipt = (documents[n] for n in ("day_summary.json", "input_receipt.json", "receipt.json"))
    input_sha = retained["input_receipt.json"]["sha256"]
    if (summary.get("status") != "complete" or summary.get("business_exit_code") != 0
            or summary.get("correctness", {}).get("passed") is not True
            or summary.get("dates") != [day] or inputs.get("date") != day or receipt.get("date") != day
            or summary.get("input_receipt_sha256") != input_sha or receipt.get("input_receipt_sha256") != input_sha
            or summary.get("business_revision") != receipt.get("business_revision")
            or inputs.get("business_revision") != receipt.get("business_revision")
            or inputs.get("selected_dates_sha256") != receipt.get("selected_dates_sha256")
            or inputs.get("rows") != summary.get("rows")
            or inputs.get("evidence_stock_days") != summary.get("evidence_stock_days")
            or summary.get("scratch_before_cleanup", {}).get("orphan_files")):
        raise ValueError("日期终态或输入绑定未通过")
    scratch = {r["path"]: r["bytes"] for r in summary["scratch_before_cleanup"]["files"]}
    if scratch.get("scheduler_progress.jsonl") != target["bytes"]:
        raise ValueError("进度大小与已验收日总结不同")
    for name, key, expected in (
        ("day_pack.arrow", base + "day_pack.arrow", receipt["pack_sha256"]),
        ("f40_sources.json", base + "f40_sources.json", receipt["f40_sources_sha256"]),
        ("scheduler_manifest.jsonl", PREFIX + "daily_evidence/date=" + day + "/scheduler_manifest.jsonl",
         inputs["scheduler_manifest_sha256"]),
    ):
        identity = objects.head(key)
        if objects.hash(identity) != expected:
            raise ValueError("保留数值包或输入凭证完整SHA不同")
        retained[name] = dict(identity=identity, sha256=expected)
    failure_key = PREFIX + "daily_evidence/date=" + day + "/scheduler_manifest.failures.jsonl"
    failure_identity = objects.head(failure_key)
    if failure_identity["bytes"] != 0:
        raise ValueError("日期存在调度失败记录，保留进度")
    retained["scheduler_manifest.failures.jsonl"] = dict(identity=failure_identity, sha256=objects.hash(failure_identity))
    with objects.request("GET", "/wangly/" + target["key"], headers={"If-Match": target["etag"]}) as stream:
        progress = summarize_progress(stream, day, summary["evidence_stock_days"])
    if progress["bytes"] != target["bytes"] or objects.head(target["key"]) != target:
        raise ValueError("进度完整读取期间身份改变")
    return dict(target=target, classification="obsolete", reason="601日校准已封存；成功过程事件已到保留终点",
                sha256=progress["sha256"], proof=dict(schema=SCHEMA, date=day, progress_summary=progress,
                retained=retained, terminal_documents=documents,
                expired_capability="逐事件的执行时序与中间进度详情；参数、统计和日级效率仍保留"))


def validate_entry(row, plan):
    validate_target_identity(row, plan)
    day = target_day(row["target"]["key"])
    proof = row["proof"]
    if (plan.get("retention_schema") != SCHEMA or plan.get("allowed_prefixes") != [PREFIX]
            or row["classification"] != "obsolete" or row.get("retained_source")
            or proof.get("schema") != SCHEMA or proof.get("date") != day
            or row.get("sha256") != proof.get("progress_summary", {}).get("sha256")
            or proof["progress_summary"].get("bytes") != row["target"]["bytes"]
            or proof["progress_summary"].get("exceptions") != 0):
        raise ValueError("进度到期清单或摘要绑定不符")
    required = {"day_summary.json", "input_receipt.json", "receipt.json", "day_pack.arrow", "f40_sources.json",
                "scheduler_manifest.jsonl", "scheduler_manifest.failures.jsonl"}
    if set(proof.get("retained", {})) != required:
        raise ValueError("进度到期缺少完整保留集合")
    for name, value in proof["retained"].items():
        folder = "daily_evidence" if name.startswith("scheduler_") else "daily_supports"
        if value["identity"]["key"] != PREFIX + folder + "/date=" + day + "/" + name:
            raise ValueError("进度保留集合越出对应日期")


def make_plan(objects, targets):
    dates = [target_day(row["key"]) for row in targets]
    if len(dates) != EXPECTED_DAYS or len(set(dates)) != EXPECTED_DAYS or sum(row["bytes"] for row in targets) != EXPECTED_BYTES:
        raise ValueError("必须使用已盘点的完整601日进度集合")
    terminal = terminal_proof()
    no_references([MOUNT + PREFIX, "sirui-wangly/wangly/" + PREFIX])
    with ThreadPoolExecutor(max_workers=4) as pool:
        entries = list(pool.map(lambda row: prove_day(objects, row), sorted(targets, key=lambda row: row["key"])))
    if terminal_proof() != terminal:
        raise ValueError("生成清单期间正式封存改变")
    return dict(schema="wangly-s3-cleanup-v1", retention_schema=SCHEMA, bucket="wangly", created_utc=utc(),
                terminal=terminal, allowed_prefixes=[PREFIX], max_delete_bytes=EXPECTED_BYTES, entries=entries)


def retire(objects, plan_path, receipt_path, expected_sha256, *, reference_check=None):
    if digest(plan_path) != expected_sha256:
        raise ValueError("到期清单SHA改变")
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    if len(plan["entries"]) != EXPECTED_DAYS or plan["max_delete_bytes"] != EXPECTED_BYTES:
        raise ValueError("到期清单不属于完整601日范围")
    for row in plan["entries"]:
        validate_entry(row, plan)
    if terminal_proof() != plan["terminal"]:
        raise ValueError("到期前正式封存改变")
    retained = [value for row in plan["entries"] for value in row["proof"]["retained"].values()]

    def check_retained(value, *, full=False):
        if objects.head(value["identity"]["key"]) != value["identity"]:
            raise ValueError("到期期间保留集合身份改变")
        if full and objects.hash(value["identity"]) != value["sha256"]:
            raise ValueError("到期后保留集合完整SHA改变")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(check_retained, retained))

    def checked_entry(row, document):
        validate_entry(row, document)
        for value in row["proof"]["retained"].values():
            check_retained(value)

    receipt = apply(objects, plan_path, receipt_path, expected_sha256,
                    reference_check=reference_check or no_references,
                    entry_validator=checked_entry, receipt_writer=durable_json)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda value: check_retained(value, full=True), retained))
    if terminal_proof() != plan["terminal"]:
        raise ValueError("到期后正式封存改变")
    receipt.update(retained_full_hashes_verified=len(retained), terminal=plan["terminal"],
                   retention_schema=SCHEMA, retained_verified_utc=utc())
    durable_json(receipt_path, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "apply"))
    parser.add_argument("--targets", type=Path)
    parser.add_argument("--targets-sha256")
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--plan-sha256")
    args = parser.parse_args()
    if os.getuid() != 1007:
        raise ValueError("仅可在 wangly UID 1007 执行")
    objects = VersioningObjects()
    if args.mode == "plan":
        if not args.targets or digest(args.targets) != args.targets_sha256 or args.plan.exists():
            raise ValueError("目标盘点SHA不符或清单已存在")
        plan = make_plan(objects, json.loads(args.targets.read_text(encoding="utf-8")))
        durable_json(args.plan, plan)
        print(json.dumps(dict(stage="plan_verified", sha256=digest(args.plan), bytes=plan["max_delete_bytes"])))
    else:
        receipt = retire(objects, args.plan, args.receipt, args.plan_sha256)
        print(json.dumps(dict(stage="retirement_verified", removed_bytes=receipt["removed_bytes"],
                              retained_full_hashes_verified=receipt["retained_full_hashes_verified"])))


if __name__ == "__main__":
    main()
