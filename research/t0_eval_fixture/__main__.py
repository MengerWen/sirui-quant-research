"""部署入口。正式业务必须置于项目 guard 下。在输出目录之外不发布任何结果。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import socket
import time
from urllib.parse import urlsplit
import numpy as np

from .execution import END
from .experiment import experiment
from .inputs import PILOT, SignedDays, verify
from .native import load_kernel
from .terrain import Summary
from .transform import Recipe


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)+"\n").encode()


def write(out, name, value):
    raw = encoded(value)
    path = out/name
    with path.open("xb") as f:
        f.write(raw)
    verify(path.read_bytes(), sha256(raw).hexdigest())


def seal(out, names):
    records = [sha256((out/n).read_bytes()).hexdigest()+"  "+n+"\n" for n in sorted(names)]
    with (out/"SHA256SUMS.txt").open("x", encoding="utf8", newline="\n") as f:
        f.writelines(records)
    for line in (out/"SHA256SUMS.txt").read_text().splitlines():
        digest, name = line.split("  ", 1)
        verify((out/name).read_bytes(), digest)


def run_days(source, days, kernel, workers):
    """一次只保留一个并发批，按交易日顺序合并以固定浮点加法次序。"""
    result = Summary()
    if workers not in (1, 4, 8, 16):
        raise ValueError("并发数超出测速方案")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i in range(0, len(days), workers):
            batch = days[i:i+workers]
            jobs = [pool.submit(source.one, day, kernel) for day in batch]
            for d, job in zip(batch, jobs, strict=True):
                result.add(d, *job.result())
    return result.result()


def admit(pilot, identity):
    if (pilot.get("stage") != "pilot" or pilot.get("identity") != identity or
            pilot.get("dates") != list(PILOT) or not pilot.get("same_results") or
            not pilot.get("reference_verified") or
            pilot.get("database_queries") != 0 or pilot.get("passed") is not True or
            not 0 < pilot["projected_seconds"] <= 600 or pilot["workers"] not in (1, 4, 8, 16)):
        raise ValueError("三日分层测速尚未通过或执行身份已改变")


def measure(source, kernel, overhead):
    records = []
    reference = run_days(source, PILOT, None, 1)
    for count in (1, 4, 8, 16):
        started = time.perf_counter()
        cpu = time.process_time()
        report = run_days(source, PILOT, kernel, count)
        digest = sha256(encoded(report)).hexdigest()
        wall = time.perf_counter()-started
        records.append(dict(workers=count, elapsed=wall, cpu=time.process_time()-cpu, digest=digest))
        if count == 1:
            if report.keys() != reference.keys() or report["groups"].keys() != reference["groups"].keys():
                raise ValueError("原生分组范围不一致")
            for key in reference.keys() - {"groups"}:
                if reference[key] != report[key]:
                    raise ValueError("原生参考口径不一致")
            for key, group in reference["groups"].items():
                actual = report["groups"][key]
                if group["supported_days"] != actual["supported_days"]:
                    raise ValueError("有效截面分母不一致")
                np.testing.assert_allclose(np.asarray(actual["values"], float), np.asarray(group["values"], float),
                                           equal_nan=True, rtol=2e-12, atol=1e-9)
    same = len({r["digest"] for r in records}) == 1
    # 三日并发最多能测到三路。只按实际批次墙钟外推，不额外除以配置核数。
    selected = min(records, key=lambda r:r["elapsed"])
    projected = overhead+selected["elapsed"]*((425+2)//3)
    return report, dict(dates=list(PILOT), timings=records, workers=selected["workers"], reference_verified=True,
                        projected_seconds=projected, same_results=same, passed=same and projected <= 600)


def check_guard():
    paths = json.loads(os.environ.get("SIRUI_TRADING_EVENT_LOGS", "[]"))
    cgroup = Path("/proc/self/cgroup")
    if not paths or not cgroup.is_file() or "guard-" not in cgroup.read_text():
        raise RuntimeError("正式运行需要 run_guarded.py 的交易冻结环境")


class StorageOnly:
    """正式子进程的 Python TCP 连接只允许本机已登记的存储端点。"""

    def __init__(self, endpoint):
        target = urlsplit(endpoint)
        port = target.port or {"https":443, "http":80}[target.scheme]
        self.allowed = {(a[4][0], port) for a in socket.getaddrinfo(target.hostname, port,
                                                                  type=socket.SOCK_STREAM)}
        self.allowed.add((target.hostname, port))
        self.blocked = 0

    def __call__(self, event, params):
        if event == "socket.connect" and isinstance(params[1], tuple) and params[1][:2] not in self.allowed:
            self.blocked += 1
            raise PermissionError("只允许本桶对象存储连接")


def constrain_io(exchange):
    from algobench.artifact_io import ObjectPublication
    account = {"XSHE":"wangly", "XSHG":"wenjie"}[exchange]
    home = Path("/home")/account
    if Path.home() != home:
        raise RuntimeError("当前账户与市场数据来源不匹配")
    reader = ObjectPublication.for_path(home/"hdd-store/outputs/sirui")._native_reader()
    guard = StorageOnly(reader.objects.endpoint)
    sys.addaudithook(guard)
    return guard


def main():
    started = time.perf_counter()
    p = argparse.ArgumentParser()
    p.add_argument("stage", choices=["recipe", "pilot", "terrain", "experiment", "track_c_xshe"])
    p.add_argument("--exchange", required=True, choices=["XSHE", "XSHG"])
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--request", type=Path)
    p.add_argument("--request-sha")
    p.add_argument("--kernel", type=Path)
    p.add_argument("--pilot", type=Path)
    p.add_argument("--pilot-sha")
    p.add_argument("--mode", choices=["pilot_gate", "full"], default="full")
    args = p.parse_args()
    if args.stage == "recipe":
        args.out.mkdir(parents=True, exist_ok=False)
        write(args.out, "recipe.json", Recipe(args.exchange).document())
        seal(args.out, ["recipe.json"])
        return
    check_guard()
    req = json.loads(verify(args.request.read_bytes(), args.request_sha))
    if req["exchange"] != args.exchange:
        raise ValueError("市场身份不一致")
    if args.stage == "track_c_xshe":
        if args.exchange != "XSHE":
            raise ValueError("track_c_xshe 仅支持深市 XSHE")
        from .track_c_xshe import execute_track_c_xshe_pipeline

        io_guard = constrain_io("XSHE")
        args.out.mkdir(parents=True, exist_ok=False)
        summary = execute_track_c_xshe_pipeline(request=req, out_dir=args.out, mode=args.mode)
        if io_guard.blocked:
            raise RuntimeError("观察到非存储网络连接，拒绝签收")
        status = dict(
            stage="track_c_xshe",
            mode=args.mode,
            identity=dict(
                request_sha256=args.request_sha,
                commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            ),
            blocked_connections=io_guard.blocked,
            network_check="python_socket_connect",
            **summary,
        )
        write(args.out, "status.json", status)
        sealed_names = (
            [
                "causal_invariance_proof.json",
                "factor_screen_ledger.json",
                "fold_feature_admission_audit.json",
                "hazard_calibration_audit.json",
                "speed_gate_pilot.json",
                "status.json",
            ]
            if args.mode == "pilot_gate"
            else [
                "arm_c0_baseline.json",
                "arm_c1_orth_factors_hazard.json",
                "causal_invariance_proof.json",
                "factor_screen_ledger.json",
                "fold_feature_admission_audit.json",
                "hazard_calibration_audit.json",
                "paired_delta_attribution.json",
                "status.json",
                "trial_ledger.json",
            ]
        )
        seal(args.out, sealed_names)
        if not status["passed"]:
            raise SystemExit(2)
        return
    if args.stage != "experiment" and args.exchange != "XSHE":
        raise ValueError("双市地形仅从 wangly 本桶读取")
    io_guard = constrain_io(args.exchange)
    args.out.mkdir(parents=True, exist_ok=False)
    identity = dict(request_sha256=args.request_sha, commit=subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True).strip())
    status = dict(stage=args.stage, identity=identity, database_queries=0)
    names = ["result.json", "status.json"]
    if args.stage == "experiment":
        report, recipe = experiment(req, args.out/"scratch")
        write(args.out, "recipe.json", recipe)
        names.append("recipe.json")
        status.update(k_star=report["k_star"], gate_passed=report["k_star"] is not None,
                      passed=report["days"] == 425 and report["oof_days"] == 308 and report["max_date"] == END)
    else:
        identity.update(kernel_sha256=sha256(args.kernel.read_bytes()).hexdigest())
        if args.stage == "terrain":
            pilot = json.loads(verify(args.pilot.read_bytes(), args.pilot_sha))
            admit(pilot, identity)
        kernel = load_kernel(args.kernel.resolve())
        source = SignedDays(req["extra_pools"], req["l2_sha256"])
        if args.stage == "pilot":
            report, readings = measure(source, kernel, time.perf_counter()-started)
            status.update(readings)
        else:
            report = run_days(source, source.days, kernel, pilot["workers"])
            status.update(workers=pilot["workers"], passed=report["days"] == 425 and report["max_date"] == END)
    if io_guard.blocked:
        raise RuntimeError("观察到非存储连接，不能签收")
    report.update(database_queries=0)
    status.update(blocked_connections=io_guard.blocked, network_check="python_socket_connect")
    write(args.out, "result.json", report)
    status.update(max_date=report["max_date"], wall_seconds=time.perf_counter()-started)
    if args.stage == "terrain" and status["wall_seconds"] > 600:
        status["passed"] = False
    write(args.out, "status.json", status)
    seal(args.out, names)
    if not status["passed"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
