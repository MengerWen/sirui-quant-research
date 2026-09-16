#!/usr/bin/env python3
"""Prepare, clean, or resume raw-bank production as manually separated stages."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid


class StorageUnavailable(RuntimeError):
    pass


PRODUCTION_MEMORY_MAX = "123480309760"
PRODUCTION_CPU_QUOTA = "1600%"
PRODUCTION_COMPUTE_WORKERS = "16"
PRODUCTION_SHARED_WORKERS = "8"
PRODUCTION_CALLBACK_CPU_TOKENS = "0"


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def option(argv, name):
    if argv.count(name) != 1:
        raise ValueError(f"启动参数必须唯一：{name}")
    return argv[argv.index(name) + 1]


def set_option(argv, name, value):
    if argv.count(name) > 1:
        raise ValueError(f"启动参数必须唯一：{name}")
    if name in argv:
        argv[argv.index(name) + 1] = str(value)
    else:
        argv.extend((name, str(value)))


def storage_probe(business, control, *, runner=subprocess.run):
    mount = Path(option(business, "--object-publication-mount")).resolve()
    output = Path(option(business, "--output-root")).resolve()
    prefix = option(business, "--object-publication-prefix").rstrip("/")
    key = prefix + "/" + output.relative_to(mount).as_posix()
    key += "/storage-probes/" + uuid.uuid4().hex + ".txt"
    payload = ("raw-bank-storage-probe-" + uuid.uuid4().hex).encode()
    record = {"checked_unix": time.time(), "target": key, "status": "checking"}
    written = False
    try:
        result = runner(["mc", "--quiet", "--json", "pipe", key], input=payload,
                        capture_output=True, timeout=45)
        if result.returncode:
            codes = []
            for line in (result.stdout + result.stderr).decode(errors="replace").splitlines():
                try:
                    error = json.loads(line[line.index("{"):]).get("error", {})
                    code = error.get("cause", {}).get("error", {}).get("Code")
                    if code:
                        codes.append(code)
                except (ValueError, AttributeError, TypeError):
                    continue
            record.update(status="failed", error_codes=codes, exit_code=result.returncode)
            raise StorageUnavailable("对象存储写入失败：" + (", ".join(codes) or "mc pipe 非零退出"))
        written = True
        result = runner(["mc", "cat", key], capture_output=True, timeout=45)
        if result.returncode or result.stdout != payload:
            raise StorageUnavailable("对象存储探针回读不一致")
        record["status"] = "passed"
    except BaseException as exc:
        record.update(status="failed", error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        if written:
            try:
                removed = runner(["mc", "--json", "rm", key], capture_output=True, timeout=45)
                record["probe_removed"] = removed.returncode == 0
            except (OSError, subprocess.SubprocessError) as exc:
                record["probe_removed"] = False
                record["cleanup_error_type"] = type(exc).__name__
        write_json(Path(control) / "storage_probe.json", record)


def cleanup_acceptance_bytes(path, business, *, runner=subprocess.run, reader=None):
    """Read cleanup evidence through S3 directly when FUSE metadata denies access."""
    path = Path(path)
    reader = reader or Path.read_bytes
    try:
        return reader(path), {"path": str(path.resolve()), "read_via": "s3fs"}
    except PermissionError:
        mount = Path(option(business, "--object-publication-mount")).resolve()
        resolved = path.resolve()
        if not resolved.is_relative_to(mount):
            raise
        key = option(business, "--object-publication-prefix").rstrip("/")
        key += "/" + resolved.relative_to(mount).as_posix()
        result = runner(["mc", "cat", key], capture_output=True, timeout=45)
        if result.returncode:
            raise StorageUnavailable("无法通过对象存储读取清理验收记录")
        return result.stdout, {
            "path": str(resolved), "read_via": "object_client", "object_key": key,
        }


def production_environment(repo, sirui_output_root, temporary_root, *, environ=None):
    env = dict(os.environ if environ is None else environ)
    env.update(SIRUI_REPO_ROOT=str(repo), SIRUI_CPU_QUOTA="16",
               SIRUI_MEM_QUOTA_GIB=str(int(PRODUCTION_MEMORY_MAX) // 1024**3),
               SIRUI_OUTPUT_ROOT=str(sirui_output_root),
               PYTHONPATH=":".join(str(repo / p) for p in (
                   "因子/algobench/src", "lv2_snapshot_workspace/src", "因子/lowlat/src")),
               NUMBA_CACHE_DIR=str(temporary_root / "numba"),
               SIRUI_PROGRESS_HOT_ROOT=str(temporary_root / "progress"),
               SIRUI_F40_TELEMETRY_DIR=str(temporary_root / "matching-events"),
               SIRUI_GUARD_RUNTIME_ROOT=str(temporary_root / "guard-runtime"))
    for name in ("NUMBA_NUM_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                 "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "BLIS_NUM_THREADS"):
        env[name] = "1"
    return env


def guarded_command(original, control, guard_script, *, stage):
    separator = original.index("--")
    guard, business = list(original[:separator]), list(original[separator + 1:])
    if option(guard, "--memory-max") not in {"100G", "110000000000", PRODUCTION_MEMORY_MAX} or option(guard, "--lock-name") != "heavy_task":
        raise ValueError("恢复必须来自兼容的生产 guard，并保留 heavy_task 账户锁")
    guard[1] = str(guard_script)
    set_option(guard, "--memory-max", PRODUCTION_MEMORY_MAX)
    set_option(guard, "--memory-swap-max", "0")
    set_option(guard, "--cpu-quota", PRODUCTION_CPU_QUOTA)
    for name, value in (
        ("--name", stage + "-rawbank-resume-" + Path(control).name[-40:]),
        ("--manifest-out", str(Path(control) / (stage + "_guard.path"))),
        ("--log", str(Path(control) / (stage + ".log"))),
    ):
        guard[guard.index(name) + 1] = value
    guard += ["--evidence-root", str(Path(control) / "guard-evidence")]
    if stage == "business":
        for name in ("--extract-workers", "--publication-workers", "--audit-workers"):
            set_option(business, name, PRODUCTION_SHARED_WORKERS)
        for name, value in (
            ("--compute-workers", PRODUCTION_COMPUTE_WORKERS),
            ("--compute-queue-depth", "24"),
            ("--materialized-day-limit", "2"),
            ("--compute-ramp-initial-workers", PRODUCTION_COMPUTE_WORKERS),
            ("--parser-threads", "1"),
            ("--prefetch-queue-depth", "2"),
            ("--day-callback-cpu-tokens", PRODUCTION_CALLBACK_CPU_TOKENS),
            ("--memory-high-watermark-gib", "88"),
            ("--memory-resume-watermark-gib", "80"),
        ):
            set_option(business, name, value)
        if "--streaming-dispatch-after-extraction" not in business:
            business.append("--streaming-dispatch-after-extraction")
        if "--overlap-day-callbacks" not in business:
            business.append("--overlap-day-callbacks")
        if "--resume" not in business:
            business.append("--resume")
    return [*guard, "--", *business]


def execute_stage(command, *, stage, repo, env, control, status):
    status["phase"] = stage + "_running"
    write_json(control / "production_status.json", status)
    with (control / (stage + "_launcher.log")).open("xb") as log:
        process = subprocess.Popen(command, cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT)
        status[stage + "_guard_pid"] = process.pid
        write_json(control / "production_status.json", status)
        code = process.wait()
    status[stage + "_exit_code"] = code
    write_json(control / "production_status.json", status)
    if code:
        raise RuntimeError(f"{stage} guard 退出码为 {code}；详见本地日志与 guard 清单")


def run(args):
    control = args.control_root.resolve()
    control.mkdir(parents=True, exist_ok=False)
    status = {"phase": "preparing", "launcher_pid": os.getpid(), "started_unix": time.time(),
              "control_root": str(control), "codex_monitoring": False}
    write_json(control / "production_status.json", status)
    try:
        filesystem = subprocess.check_output(
            ["findmnt", "-T", str(control), "-n", "-o", "FSTYPE"], text=True).strip()
        if filesystem not in {"ext4", "xfs", "btrfs", "zfs"}:
            raise ValueError("控制目录必须位于持久化本地文件系统")
        root = args.run_root.resolve()
        output_filesystem = subprocess.check_output(
            ["findmnt", "-T", str(root), "-n", "-o", "FSTYPE"], text=True).strip()
        if output_filesystem != "fuse.s3fs":
            raise ValueError("正式结果目录必须位于 S3FS")
        temporary_root = Path("/tmp") / ("sirui-old-factor-resume-" + control.name)
        temporary_filesystem = subprocess.check_output(
            ["findmnt", "-T", str(temporary_root.parent), "-n", "-o", "FSTYPE"], text=True).strip()
        if temporary_filesystem != "tmpfs":
            raise ValueError("计算中间目录必须位于 /tmp tmpfs")
        for directory in (temporary_root / name for name in (
                "scratch", "local-hot", "spool", "audit-retention-outbox",
                "numba", "progress", "matching-events", "guard-runtime")):
            directory.mkdir(parents=True, exist_ok=True)
        source = (root / "production_launch_plan.json").read_bytes()
        plan = json.loads(source)
        original_repo = Path(plan["checkout"])
        original_revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=original_repo, text=True).strip()
        if original_revision != plan["business_revision"] or subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=original_repo).strip():
            raise ValueError("冻结业务 checkout 的 revision 或干净状态不符合运行记录")
        guard_script = args.guard_script.resolve()
        guard_repo = guard_script.parent.parent
        repo = guard_repo
        guard_revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=guard_repo, text=True).strip()
        revision = guard_revision
        if subprocess.check_output(["git", "status", "--porcelain"], cwd=guard_repo).strip():
            raise ValueError("guard checkout 存在未提交修改")
        identity_bytes = (root / "run_identity.json").read_bytes()
        identity = json.loads(identity_bytes)
        if (identity["business_revision"] != original_revision or identity["dates"] != plan["dates"]
                or identity["runtime_content_sha256"] != plan["runtime_content_sha256"]
                or identity["labels_built"] != plan["labels_built"]):
            raise ValueError("已有运行身份与冻结启动记录不一致")
        if guard_repo != Path(__file__).resolve().parents[1]:
            raise ValueError("恢复入口和 guard 必须来自同一干净 checkout")
        sys.path.insert(0, str(repo / "因子/algobench/src"))
        from algobench.formal_audit_retention import validate_storage_resume
        validate_storage_resume(repo, identity, {**identity, "business_revision": revision})
        business_guard = guarded_command(plan["business_argv"], control, guard_script, stage="business")
        acceptance = guarded_command(plan["acceptance_argv"], control, guard_script, stage="acceptance")
        business_guard[business_guard.index("--expected-revision") + 1] = revision
        for name, value in (
            ("--scratch-root", temporary_root / "scratch"),
            ("--local-temp-root", temporary_root / "local-hot"),
            ("--local-spool-root", temporary_root / "spool"),
            ("--audit-retention-outbox", temporary_root / "audit-retention-outbox"),
        ):
            set_option(business_guard, name, value)
        business_guard += ["--resume-source-revision", original_revision,
                           "--output-policy", "production_compact_v1"]
        day_policy_identity = None
        if getattr(args, "day_resource_policy", None) is not None:
            from algobench.formal_day_resources import load_day_resource_policy
            day_policy, day_policy_sha = load_day_resource_policy(args.day_resource_policy)
            if (day_policy["run_identity_sha256"] != hashlib.sha256(identity_bytes).hexdigest()
                    or day_policy["runtime_content_sha256"] != identity["runtime_content_sha256"]
                    or [row["date"] for row in day_policy["days"]]
                        != [day for day in identity["dates"] if day > day_policy["after_date"]]):
                raise ValueError("daily resource prescan differs from the original run identity or remaining calendar")
            frozen_policy_path = control / "day_resource_policy.json"
            payload = args.day_resource_policy.read_bytes()
            if frozen_policy_path.exists():
                if frozen_policy_path.read_bytes() != payload:
                    raise ValueError("runtime control has a different frozen daily resource policy")
            else:
                with frozen_policy_path.open("xb") as stream:
                    stream.write(payload)
            set_option(business_guard, "--day-resource-policy", frozen_policy_path)
            day_policy_identity = {"path": str(frozen_policy_path), "file_sha256": day_policy_sha}
        execution_dates_identity = None
        if getattr(args, "execution_dates_file", None) is not None:
            from algobench.formal_day_resources import load_execution_dates
            selected_dates = load_execution_dates(args.execution_dates_file, identity["dates"])
            if day_policy_identity is None or identity["labels_built"]:
                raise ValueError("date-subset resume requires a frozen resource policy and factor-only identity")
            caps = {row["date"]: row["compute_workers"] for row in day_policy["days"]}
            if not set(selected_dates).issubset(caps):
                raise ValueError("execution dates are missing from the resource prescan")
            payload = args.execution_dates_file.read_bytes()
            selected_path = control / "execution_dates.json"
            with selected_path.open("xb") as stream:
                stream.write(payload)
            set_option(business_guard, "--execution-dates-file", selected_path)
            set_option(business_guard, "--execution-record-root", control / "execution-records")
            set_option(business_guard, "--watchdog-path", control / "execution-records" / "progress.json")
            set_option(business_guard, "--cpu-quota", str(max(caps[day] for day in selected_dates) * 100) + "%")
            execution_dates_identity = {"path": str(selected_path), "file_sha256": hashlib.sha256(payload).hexdigest(),
                                        "dates": selected_dates}
        acceptance += ["--guard-pointer", str(control / "business_guard.path")]
        business = business_guard[business_guard.index("--") + 1:]
        if Path(option(business, "--output-root")).resolve() != root or option(business, "--expected-revision") != revision:
            raise ValueError("业务命令与恢复根目录或 revision 不一致")
        if root.parent.name != "old-factor-bank":
            raise ValueError("无法从生产根确定 SIRUI_OUTPUT_ROOT")
        sirui_output_root = root.parent.parent
        env = production_environment(repo, sirui_output_root, temporary_root)
        resumed = {"source_plan_sha256": hashlib.sha256(source).hexdigest(),
                   "run_identity_sha256": hashlib.sha256(identity_bytes).hexdigest(),
                   "business_revision": revision, "original_business_revision": original_revision, "guard_revision": guard_revision,
                   "guard_script_sha256": hashlib.sha256(guard_script.read_bytes()).hexdigest(),
                   "output_root": str(root), "control_root": str(control),
                   "sirui_output_root": str(sirui_output_root),
                   "output_filesystem": output_filesystem,
                   "temporary_root": str(temporary_root),
                   "temporary_filesystem": temporary_filesystem,
                   "date_count": len(plan["dates"]), "business_argv": business_guard,
                   "acceptance_argv": acceptance, "guard_runtime_root": env["SIRUI_GUARD_RUNTIME_ROOT"],
                   "progress_hot_root": env["SIRUI_PROGRESS_HOT_ROOT"]}
        if day_policy_identity is not None:
            resumed["day_resource_policy"] = day_policy_identity
        if execution_dates_identity is not None:
            resumed["execution_dates"] = execution_dates_identity
        write_json(control / "production_resume_plan.json", resumed)
        status.update(business_revision=revision, guard_revision=guard_revision,
                      output_root=str(root), date_count=len(plan["dates"]))
        if args.stage == "prepare":
            status["phase"] = "ready"
            return 0
        if args.stage == "cleanup":
            bootstrap_guard = guarded_command(plan["business_argv"], control, guard_script, stage="retention")
            bootstrap_guard = bootstrap_guard[:bootstrap_guard.index("--") + 1] + [business[0],
                "scripts/retire_open5m_raw_bank_audits.py", "--run-root", str(root),
                "--outbox-root", str(control.parent / "audit-retention-outbox"),
                "--inventory-path", str(control / "retention_inventory.json"),
                "--status-path", str(control / "retention_status.json"),
                "--object-publication-prefix", option(business, "--object-publication-prefix"),
                "--object-publication-mount", option(business, "--object-publication-mount"),
                "--mode", "all", "--allow-pending-publication",
                "--release-long-term-artifacts"]
            bootstrap_guard[bootstrap_guard.index("--watchdog-path") + 1] = str(control / "retention.log")
            write_json(control / "retention_launch_plan.json", bootstrap_guard)
            execute_stage(bootstrap_guard, stage="retention", repo=repo, env=env, control=control, status=status)
            status.update(phase="cleanup_exited", completed_unix=time.time())
            return 0
        acceptance_bytes, acceptance_source = cleanup_acceptance_bytes(
            args.cleanup_acceptance, business)
        acceptance_record = json.loads(acceptance_bytes.decode("utf-8"))
        if not (acceptance_record.get("status") in {"accepted", "passed"}
                or acceptance_record.get("passed") is True):
            raise ValueError("production resume requires accepted cleanup evidence")
        resumed["cleanup_acceptance"] = {
            **acceptance_source,
            "sha256": hashlib.sha256(acceptance_bytes).hexdigest(),
        }
        write_json(control / "production_resume_plan.json", resumed)
        storage_probe(business, control)
        execute_stage(business_guard, stage="business", repo=repo, env=env, control=control, status=status)
        status.update(phase="business_exited", completed_unix=time.time(),
                      acceptance_automatic=False)
        return 0
    except BaseException as exc:
        status.update(phase="storage_blocked" if isinstance(exc, StorageUnavailable) else "failed",
                      failed_unix=time.time(), error_type=type(exc).__name__, error=str(exc))
        print(str(exc), file=sys.stderr, flush=True)
        return 1
    finally:
        write_json(control / "production_status.json", status)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--day-resource-policy", type=Path)
    parser.add_argument("--execution-dates-file", type=Path)
    parser.add_argument("--control-root", type=Path, required=True)
    parser.add_argument("--guard-script", type=Path, required=True)
    parser.add_argument("--stage", choices=("prepare", "cleanup", "production"), default="prepare")
    parser.add_argument("--cleanup-acceptance", type=Path)
    args = parser.parse_args()
    if args.stage == "production" and args.cleanup_acceptance is None:
        parser.error("--cleanup-acceptance is required for production")
    raise SystemExit(run(args))
