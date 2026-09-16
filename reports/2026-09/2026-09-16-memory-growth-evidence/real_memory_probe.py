"""多日全市场隔离诊断：采集 cgroup 与进程内存，不提交正式运行。"""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time

GIB = 1024**3
ROOT = Path(__file__).resolve().parents[3]


def diagnostic_contract(plan):
    dates = list(plan.get("dates", ()))
    if not dates or dates != sorted(set(dates)):
        raise ValueError("诊断日期必须非空、唯一并按时间升序排列")
    wall_limit = int(plan["wall_limit_seconds"])
    scope_limit = int(plan["scope_stop_bytes"])
    parent_limit = int(plan["parent_stop_bytes"])
    if not 0 < wall_limit <= 7200:
        raise ValueError("诊断时限必须在 1–7200 秒之间")
    if scope_limit != 96 * GIB or parent_limit != 116 * GIB:
        raise ValueError("诊断内存停止线必须为 scope 96 GiB、parent 116 GiB")
    return dates, wall_limit, scope_limit, parent_limit


def key_values(path):
    return {parts[0].rstrip(":"): int(parts[1])
            for line in path.read_text().splitlines()
            if len(parts := line.split()) >= 2 and parts[1].isdigit()}


def read_sample(cgroup, *, proc_root=Path("/proc"), main_pid, elapsed, parent=None):
    sample = {"elapsed_seconds": elapsed, "scope_bytes": int((cgroup / "memory.current").read_text()),
              "peak_bytes": int((cgroup / "memory.peak").read_text()),
              "swap_bytes": int((cgroup / "memory.swap.current").read_text()),
              "memory_stat": key_values(cgroup / "memory.stat"),
              "memory_events": key_values(cgroup / "memory.events"), "processes": []}
    if parent is not None:
        sample["parent_bytes"] = int((parent / "memory.current").read_text())
        sample["parent_events"] = key_values(parent / "memory.events")
    for raw_pid in (cgroup / "cgroup.procs").read_text().split():
        pid = int(raw_pid)
        try:
            status = dict(line.split(":", 1) for line in (proc_root / raw_pid / "status").read_text().splitlines()
                          if ":" in line)
            smaps = key_values(proc_root / raw_pid / "smaps_rollup")
            sample["processes"].append({"pid": pid, "ppid": int(status["PPid"]),
                "threads": int(status["Threads"]), "role": "main" if pid == main_pid else "scope_child",
                "rss_bytes": int(status.get("VmRSS", "0 kB").split()[0]) * 1024,
                "pss_bytes": smaps.get("Pss", 0) * 1024,
                "private_dirty_bytes": smaps.get("Private_Dirty", 0) * 1024})
        except (OSError, ValueError, KeyError):
            continue
    return sample


def stop_reason(sample, *, wall_limit, scope_limit, parent_limit):
    if sample["elapsed_seconds"] >= wall_limit:
        return "wall_limit"
    if sample["scope_bytes"] >= scope_limit:
        return "scope_memory_stop"
    if sample.get("parent_bytes", 0) >= parent_limit:
        return "parent_memory_stop"
    return None


def run(plan_path):
    plan = json.loads(plan_path.read_text())
    dates, wall_limit, scope_limit, parent_limit = diagnostic_contract(plan)
    control = plan_path.parent
    output = Path(plan["output_root"])
    formal = Path(plan["formal_output_root"])
    if output == formal or formal in output.parents or output.exists():
        raise ValueError("诊断输出必须是未使用的独立目录")
    argv = plan["runner_argv"]
    if "--resume" in argv or "--build-labels" in argv or "--date" in argv:
        raise ValueError("诊断不能恢复正式任务、构建标签或改为单日")
    for flag, expected in {"--compute-workers": "16", "--compute-ramp-initial-workers": "16",
                           "--parser-threads": "1", "--day-callback-cpu-tokens": "0"}.items():
        if argv[argv.index(flag) + 1] != expected:
            raise ValueError(f"诊断资源配置不符：{flag}")
    if "--overlap-day-callbacks" not in argv:
        raise ValueError("诊断必须保留异步日终回调")
    relative = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                    if line.startswith("0::"))
    cgroup = Path("/sys/fs/cgroup") / relative.lstrip("/")
    if not cgroup.name.startswith("guard-") or not cgroup.name.endswith(".scope"):
        raise ValueError("诊断必须在独立 guard scope 内执行")
    if int((cgroup / "memory.max").read_text()) != 115 * GIB:
        raise ValueError("诊断硬上限必须精确为 115 GiB")
    if (cgroup / "cpu.max").read_text().split() != ["1600000", "100000"]:
        raise ValueError("诊断 CPU 配额必须为 16 核")
    if int((cgroup / "memory.swap.max").read_text()) != 0:
        raise ValueError("诊断禁止 swap")
    parent = Path("/sys/fs/cgroup/user.slice/user-1005.slice")
    stopped = threading.Event()
    started = time.monotonic()
    errors = []
    identity = {"diagnostic_only": True, "dates": dates, "main_pid": os.getpid(),
                "cgroup": str(cgroup), "formal_output_untouched": str(formal),
                "plan_sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest()}
    (control / "live.json").write_text(json.dumps(identity, ensure_ascii=False, indent=2))

    def observe():
        with (control / "memory.jsonl").open("x") as stream:
            while not stopped.is_set():
                try:
                    sample = read_sample(cgroup, main_pid=os.getpid(), elapsed=time.monotonic() - started, parent=parent)
                    reason = stop_reason(sample, wall_limit=wall_limit,
                                         scope_limit=scope_limit, parent_limit=parent_limit)
                    sample["stop_reason"] = reason
                    stream.write(json.dumps(sample) + "\n")
                    stream.flush()
                    if reason:
                        (control / "diagnostic_stop.json").write_text(json.dumps(sample))
                        print(f"[DEBUG-mem16] 隔离诊断停止：{reason}", flush=True)
                        # 仅结束当前诊断主进程；guard 负责清空它拥有的 scope。
                        os.kill(os.getpid(), signal.SIGTERM)
                        return
                except Exception as exc:
                    errors.append(f"{type(exc).__name__}: {exc}")
                    (control / "sampling_error.json").write_text(json.dumps(errors))
                    os.kill(os.getpid(), signal.SIGTERM)
                    return
                stopped.wait(10)

    observer = threading.Thread(target=observe, name="diagnostic-memory", daemon=True)
    observer.start()
    result = dict(identity, passed=False)
    try:
        spec = importlib.util.spec_from_file_location("raw_bank_diagnostic_runner", ROOT / "scripts/run_open5m_raw_bank.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        original_run = runner.run
        prepared = []

        def preflight(args):
            args.preflight_only = True
            original_run(args)
            prepared.append(args)
            return 0

        runner.run = preflight
        try:
            runner.main(argv)
        finally:
            runner.run = original_run
        args = prepared[0]
        cfg = runner.load_config(args.config)
        specs = runner.load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
        window = specs.factor_windows["open5m_v1"]
        registry_path = ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
        gate = runner.load_frozen_gate_bundle(args.runtime_parameters, window_spec=window)
        effective = json.loads((output / "startup_preflight.json").read_text())
        (output / "DIAGNOSTIC_ONLY.json").write_text(json.dumps(identity, ensure_ascii=False))
        outcome = runner.compute_panel(args, specs, window, dates, registry_path, gate, cfg=cfg,
                                       effective_config=effective)
        run_result = outcome.window_runs[window.window_id]
        result.update(processed_dates=list(run_result.processed_dates), failed_dates=list(run_result.failed_dates),
                      skipped_dates=list(run_result.skipped_dates))
        result["passed"] = (list(run_result.processed_dates) == dates
                            and not run_result.failed_dates and not run_result.skipped_dates)
        return 0 if result["passed"] else 1
    except Exception as exc:
        result.update(error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        stopped.set()
        observer.join(timeout=30)
        result.update(wall_seconds=time.monotonic() - started, sampling_errors=errors)
        (control / "diagnostic_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    raise SystemExit(run(parser.parse_args().plan))
