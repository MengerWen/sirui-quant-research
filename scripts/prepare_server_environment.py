"""从锁定的持久来源建立可正常启动的本地服务器环境。"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import time
import urllib.parse
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cache_structural_calibration_runtime import cache_runtime, matches_package_file, package_record
from cleanup_wangly_s3 import Objects, StorageError
from storage_lifecycle_cli import ALIASES as MINIO_ALIASES

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements/server-py314.lock"
BUDGET = 8 * 1024**3
INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
SMALL_WHEEL_REPAIRS = frozenset({"packaging", "tabulate", "fastjsonschema", "platformdirs", "tornado", "traitlets"})
STARTUP_PACKAGES = ("numpy", "pyarrow", "setuptools", "pandas", "scipy", "lightgbm", "rqdatac")
COMPLETE_SCHEMA = "sirui-local-server-environment-v1"
COMPLETE_EVIDENCE = {
    "runtime_cache.json": "runtime_cache_sha256",
    "environment-audit.json": "audit_sha256",
    "console-scripts.json": "console_scripts_sha256",
    "package-source-overrides.json": "package_sources_sha256",
}


def default_root(home=None):
    home = Path.home() if home is None else Path(home)
    digest = hashlib.sha256(LOCK.read_bytes()).hexdigest()
    return Path("/tmp") / f"{home.name}-sirui-server-environment" / digest[:16]


def checked_root(path):
    path = Path(path).absolute()
    expected = default_root()
    if path != expected or Path.home().name not in {"wenjie", "wangly"}:
        raise ValueError("环境目录必须是本账户、当前锁文件的固定本地路径")
    for parent in (path, *path.parents):
        if parent.exists() and parent.is_symlink():
            raise ValueError("环境目录不能经过符号链接")
    for parent in (path, path.parent):
        if parent.exists() and parent.stat().st_uid != os.getuid():
            raise ValueError("环境目录必须属于当前账户")
    return path


def source_reader(root):
    """复用对象签名传输；只开放当前账户的既有环境前缀。"""
    home = Path.home()
    alias_name = MINIO_ALIASES[home.name]
    alias = json.loads((home / ".mc/config.json").read_text())["aliases"][alias_name]
    parsed = urllib.parse.urlsplit(alias["url"])
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or parsed.path:
        raise ValueError("环境来源端点格式不合法")
    client = Objects.__new__(Objects)
    client.endpoint = alias["url"].rstrip("/")
    client.access, client.secret, client.timeout = alias["accessKey"], alias["secretKey"], 30
    hot = Path("/tmp") / ("wangly-szse-model328-preparation-20261012T0328Z" if home.name == "wangly"
                         else "wenjie-sse-sequence-audit-deps") / "site-packages"
    wheels = {}
    mirror_bytes = 0

    def wheel_files(package, version):
        nonlocal mirror_bytes
        package = next((name for name in versions if name.lower().replace("-", "_") == package.lower().replace("-", "_")), package)
        key = (package, version)
        if key not in wheels:
            if package not in SMALL_WHEEL_REPAIRS or versions.get(package) != version:
                raise ValueError(f"镜像修复包不在当前锁文件内：{package}=={version}")
            folder = root / "bootstrap-wheels" / package
            folder.mkdir(parents=True, exist_ok=True)
            subprocess.run([str(root / "venv/bin/python"), "-m", "pip", "download",
                            "--no-deps", "--only-binary=:all:", "--no-cache-dir", "--index-url", INDEX,
                            "--dest", str(folder), f"{package}=={version}"], check=True,
                           stdout=sys.stderr, timeout=120)
            paths = list(folder.glob("*.whl"))
            if len(paths) != 1 or paths[0].stat().st_size > 1024**2:
                raise ValueError("引导包必须是唯一且不超过 1 MiB 的 wheel")
            mirror_bytes += paths[0].stat().st_size
            if mirror_bytes > 16 * 1024**2:
                raise ValueError("镜像修复包累计超过 16 MiB 预算")
            with zipfile.ZipFile(paths[0]) as archive:
                entries = archive.namelist()
                if any(PurePosixPath(n).is_absolute() or ".." in PurePosixPath(n).parts for n in entries):
                    raise ValueError("wheel 成员越出包目录")
                wheels[key] = {n: archive.read(n) for n in entries if not n.endswith("/")}
        return wheels[key]

    versions = dict(line.split("==") for line in LOCK.read_text().splitlines() if line and not line.startswith("#"))
    overrides = {}
    for package in ("packaging", "tabulate"):
        version = versions[package]
        record = f"{package}-{version}.dist-info/RECORD"
        local = hot / record
        if local.is_file() and not local.is_symlink():
            raw = local.read_bytes()
            for name, _, _ in csv.reader(io.StringIO(raw.decode())):
                if ".." not in PurePosixPath(name).parts:
                    overrides[name] = (hot / name, hot)
    installed = root / "venv/lib/python3.14/site-packages"
    origin_path = root / "package-source-overrides.json"
    origins = {"lock_sha256": hashlib.sha256(LOCK.read_bytes()).hexdigest(), "packages": {}}

    def register_installed(package):
        record = f"{package.lower().replace('-', '_')}-{versions[package]}.dist-info/RECORD"
        path = installed / record
        if path.is_symlink() or installed.resolve() not in path.resolve().parents:
            raise ValueError("恢复包的安装记录越出本地环境")
        raw = path.read_bytes()
        for name, _, _ in csv.reader(io.StringIO(raw.decode())):
            if ".." not in PurePosixPath(name).parts:
                overrides[name] = (installed / name, installed)
        return hashlib.sha256(raw).hexdigest()

    if origin_path.exists():
        origins = json.loads(origin_path.read_text())
        if origins.get("lock_sha256") != hashlib.sha256(LOCK.read_bytes()).hexdigest():
            raise ValueError("恢复包来源凭证与锁文件不符")
        for package, identity in origins["packages"].items():
            if package not in SMALL_WHEEL_REPAIRS or identity["version"] != versions.get(package):
                raise ValueError("恢复包不在已核对范围内")
            if register_installed(package) != identity["record_sha256"]:
                raise ValueError("恢复包安装记录的内容身份改变")
    repair_packages = recorded_source_repairs(root)
    if repair_packages:
        for package in sorted(repair_packages):
            if package in origins["packages"]:
                continue
            wheel_files(package, versions[package])
            folder = root / "bootstrap-wheels" / package
            wheel = next(folder.glob("*.whl"))
            subprocess.run([str(root / "venv/bin/python"), "-m", "pip", "install", "--no-deps", "--no-index",
                            "--no-cache-dir", "--force-reinstall", str(wheel)], check=True,
                           stdout=sys.stderr, timeout=120)
            origins["packages"][package] = {"version": versions[package], "index": INDEX,
                "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(), "record_sha256": register_installed(package)}
    temporary_origin = origin_path.with_suffix(".json.tmp")
    temporary_origin.write_text(json.dumps(origins, indent=2))
    temporary_origin.replace(origin_path)

    def read(name):
        relative = PurePosixPath(name)
        shared = relative.parts[:4] == ("..", "..", "..", "share") and ".." not in relative.parts[4:]
        if relative.is_absolute() or (".." in relative.parts and not shared) or "\\" in name:
            raise ValueError("环境对象路径越出 site-packages")
        if name in overrides:
            path, origin = overrides[name]
            if path.is_symlink() or origin.resolve() not in path.resolve().parents:
                raise ValueError("本地包来源不能经过越界链接")
            return path.read_bytes()
        for files in wheels.values():
            if name in files:
                return files[name]
        try:
            key = (".venvs/sirui/" + "/".join(relative.parts[3:]) if shared
                   else ".venvs/sirui/lib/python3.14/site-packages/" + name)
            with client.request("GET", f"/{home.name}/{key}") as stream:
                raw = stream.read(2 * 1024**3 + 1)
            if len(raw) > 2 * 1024**3:
                raise ValueError("单个包文件超过 2 GiB 预算")
            return raw
        except StorageError as error:
            if error.status != 404 or not name.endswith(".dist-info/RECORD"):
                raise
            package, version = relative.parts[0][:-10].rsplit("-", 1)
            return wheel_files(package, version)[name]

    return read


def ensure_venv(environment):
    import venv
    if not (environment / "bin/python").is_file() or not (environment / "bin/activate").is_file():
        venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)


def _remove_tree_no_symlink(path):
    import shutil
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        raise ValueError(f"安装记录目录不能为符号链接：{path}")
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def clean_incomplete_dist_infos(destination):
    """清除 tmpfs 老化残留的缺失 METADATA 或 RECORD 的损坏安装目录。"""
    if not destination.is_dir():
        return
    for dist_info in list(destination.glob("*.dist-info")):
        if dist_info.is_symlink() or not (dist_info / "METADATA").is_file() or not (dist_info / "RECORD").is_file():
            _remove_tree_no_symlink(dist_info)


def editable_repo_root():
    """共享本地环境的可编辑包优先绑定账户持久正式检出，避免绑定短期临时目录。"""
    if Path.home().name in {"wenjie", "wangly"}:
        canonical = Path.home() / "src/sirui-quant-research"
        canonical_lock = canonical / "requirements/server-py314.lock"
        if canonical_lock.is_file() and canonical_lock.read_bytes() == LOCK.read_bytes():
            return canonical
    return ROOT


def bootstrap_pip(root, destination, python, read):
    """优先从持久安装记录恢复 pip；持久源缺对应版本 RECORD 时清理残缺目录后经清华镜像引导。"""
    import shutil
    pip_version = re.search(r'__version__\s*=\s*["\']([^"\']+)', read("pip/__init__.py").decode()).group(1)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", pip_version):
        raise ValueError("引导 pip 的版本格式不合法")
    pip_dist_info = destination / f"pip-{pip_version}.dist-info"
    has_other_dist_info = destination.is_dir() and any(
        p.name != pip_dist_info.name for p in destination.glob("pip-*.dist-info")
    )
    if ((destination / "pip/__init__.py").is_file()
            and (destination / "pip/_vendor/pyproject_hooks/_in_process/_in_process.py").is_file()
            and (pip_dist_info / "METADATA").is_file()
            and (pip_dist_info / "RECORD").is_file()
            and not has_other_dist_info):
        return
    try:
        restore_pip_sources(root, destination, read)
    except ValueError as error:
        if str(error) != f"镜像修复包不在当前锁文件内：pip=={pip_version}":
            raise
        if destination.is_dir():
            for dist_info in list(destination.glob("pip-*.dist-info")):
                _remove_tree_no_symlink(dist_info)
            _remove_tree_no_symlink(destination / "pip")
        uv = shutil.which("uv") or str(Path.home() / "hdd-store/bin/uv")
        if not Path(uv).is_file():
            raise ValueError("缺少已部署的 uv，不能建立默认环境") from None
        subprocess.run([uv, "pip", "install", "--python", python, "--default-index", INDEX,
                        "--cache-dir", str(root / "bootstrap-cache"), "--only-binary=:all:",
                        "--reinstall", "--no-deps", f"pip=={pip_version}"],
                       check=True, stdout=sys.stderr, timeout=120)


def restore_pip_sources(root, destination, read):
    """从持久安装记录恢复 pip 引导文件，逐文件验证来源哈希并移除失效旧版元数据。"""
    version = re.search(r'__version__\s*=\s*["\']([^"\']+)', read("pip/__init__.py").decode()).group(1)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", version):
        raise ValueError("pip 持久来源版本格式不合法")
    expected_dist_info = f"pip-{version}.dist-info"
    if destination.is_dir():
        for dist_info in destination.glob("pip-*.dist-info"):
            if dist_info.name != expected_dist_info:
                if dist_info.is_symlink():
                    raise ValueError("pip 旧版安装记录不能为符号链接")
                import shutil
                shutil.rmtree(dist_info)
    lock = root / "pip-source.lock"
    lock.write_text(f"pip=={version}\n")
    receipt = cache_runtime(Path.home() / "hdd-store/.venvs/sirui/lib/python3.14/site-packages",
        destination, lock, packages=("pip",), budget_bytes=64 * 1024**2,
        read_bytes=read, resume=True, prefix_assets=True, workers=16)
    (root / "pip-runtime-cache.json").write_text(json.dumps(receipt, indent=2))


def build(root):
    import fcntl
    import shutil
    root = checked_root(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if accepted(root):
            return
        if shutil.disk_usage(root).free < BUDGET:
            raise ValueError("热暂存可用量不足 8 GiB")
        # 修复途中不沿用旧完成标记。凭证只在新环境复核通过后原子发布。
        (root / "COMPLETE.json").unlink(missing_ok=True)
        started = time.monotonic()
        environment = root / "venv"
        ensure_venv(environment)
        python = str(environment / "bin/python")
        packages = [line.split("==")[0] for line in LOCK.read_text().splitlines() if line and not line.startswith("#")]
        destination = environment / "lib/python3.14/site-packages"
        read = source_reader(root)
        clean_incomplete_dist_infos(destination)
        bootstrap_pip(root, destination, python, read)
        cached = cache_runtime(Path.home() / "hdd-store/.venvs/sirui/lib/python3.14/site-packages",
                               destination, LOCK, packages=packages, budget_bytes=BUDGET,
                               read_bytes=read, resume=True, prefix_assets=True, workers=16,
                               failure_receipt=root / f"source-failures-{time.time_ns()}.json",
                               repair_packages=STARTUP_PACKAGES)
        (root / "runtime_cache.json").write_text(json.dumps(cached, indent=2))
        (environment / "pip.conf").write_text(f"[global]\nindex-url = {INDEX}\n")
        clean_incomplete_dist_infos(destination)
        target_repo = editable_repo_root()
        for project in ("lv2_snapshot_workspace", "因子/lowlat", "因子/clusterlob", "因子/factor_lab", "因子/algobench"):
            subprocess.run([python, "-m", "pip", "install", "--no-deps", "--no-build-isolation", "--no-index",
                            "--no-cache-dir", "--editable", str(target_repo / project)], check=True, stdout=sys.stderr, timeout=120)
        console_code = r'''
import importlib.metadata as metadata, json, pathlib, re, sys
scripts = pathlib.Path(sys.prefix) / 'bin'
manifest = {}
for distribution in metadata.distributions():
    for entry in distribution.entry_points:
        if entry.group != 'console_scripts':
            continue
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', entry.name) or entry.name in {'python', 'python3', 'python3.14'}:
            raise ValueError('invalid console entry name')
        if not entry.attr or not all(part.isidentifier() for part in entry.attr.split('.')):
            raise ValueError('invalid console callable')
        body = '#!' + sys.executable + '\nimport sys\nfrom importlib import import_module\nentry = import_module(' + repr(entry.module) + ')\n'
        for part in entry.attr.split('.'):
            body += 'entry = getattr(entry, ' + repr(part) + ')\n'
        body += 'sys.exit(entry())\n'
        target = scripts / entry.name
        target.write_text(body)
        target.chmod(0o755)
        manifest[entry.name] = {'distribution': distribution.metadata['Name'], 'version': distribution.version, 'value': entry.value}
pathlib.Path(sys.argv[1]).write_text(json.dumps(manifest, indent=2))
'''
        subprocess.run([python, "-c", console_code, str(root / "console-scripts.json")], check=True, timeout=30)
        subprocess.run([python, "-m", "pip", "check"], check=True, stdout=sys.stderr, timeout=60)
        audit = root / "environment-audit.json"
        subprocess.run([python, str(ROOT / "scripts/audit_server_environment.py"), "--repo-root", str(target_repo),
                        "--expected-index-url", INDEX, "--output", str(audit)], check=True, timeout=180)
        if not runtime_healthy(environment, cached):
            raise ValueError("环境关键包文件或运行导入未通过验收")
        receipt = {"schema": COMPLETE_SCHEMA, "complete": True,
                   "lock_sha256": hashlib.sha256(LOCK.read_bytes()).hexdigest(), "venv": str(environment),
                   "activation_sha256": hashlib.sha256((environment / "bin/activate").read_bytes()).hexdigest(),
                   "source": str(Path.home() / "hdd-store/.venvs/sirui"), "source_preserved": True,
                   "package_count": len(packages), "bytes": cached["bytes"], "budget_bytes": BUDGET,
                   "runtime_cache_sha256": hashlib.sha256((root / "runtime_cache.json").read_bytes()).hexdigest(),
                   "console_scripts_sha256": hashlib.sha256((root / "console-scripts.json").read_bytes()).hexdigest(),
                   "package_sources_sha256": hashlib.sha256((root / "package-source-overrides.json").read_bytes()).hexdigest(),
                   "audit_sha256": hashlib.sha256(audit.read_bytes()).hexdigest(),
                   "seconds": time.monotonic() - started}
        temporary = root / "COMPLETE.json.tmp"
        temporary.write_text(json.dumps(receipt, indent=2))
        temporary.replace(root / "COMPLETE.json")


def runtime_healthy(environment, cached):
    site_packages = environment / "lib/python3.14/site-packages"
    try:
        for package in STARTUP_PACKAGES:
            identity = cached["packages"][package]
            record = f"{package}-{identity['version']}.dist-info/RECORD"
            path = site_packages / record
            if path.is_symlink():
                return False
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != identity["record_sha256"]:
                return False
            files = package_record(record, data, prefix_assets=True)
            if record not in files or len(files) < 2:
                return False
            if not all(matches_package_file(site_packages / name, *entry) for name, entry in files.items()):
                return False
        probe = subprocess.run(
            [str(environment.absolute() / "bin/python"), "-I", "-B", "-c",
             "import sys; import pyarrow, pyarrow.parquet, numpy, pandas, scipy, lightgbm, rqdatac; "
             "assert sys.prefix == sys.argv[1]; assert callable(pyarrow.parquet.read_table)",
             str(environment.absolute())],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15,
        )
        if probe.returncode:
            print("本地环境导入探针失败：", probe.stderr.decode(errors="replace").strip()[-2000:], file=sys.stderr)
        return probe.returncode == 0
    except (OSError, ValueError, TypeError, KeyError, csv.Error, subprocess.TimeoutExpired):
        return False


def accepted(root):
    environment = root / "venv"
    marker = root / "COMPLETE.json"
    activation = environment / "bin/activate"
    try:
        if marker.is_symlink() or activation.is_symlink() or not (environment / "bin/python").is_file():
            return False
        value = json.loads(marker.read_bytes())
        if (not isinstance(value, dict) or value.get("schema") != COMPLETE_SCHEMA or value.get("complete") is not True
                or value.get("lock_sha256") != hashlib.sha256(LOCK.read_bytes()).hexdigest()
                or value.get("venv") != str(environment)
                or hashlib.sha256(activation.read_bytes()).hexdigest() != value.get("activation_sha256")):
            return False
        evidence = {}
        for name, key in COMPLETE_EVIDENCE.items():
            path = root / name
            if path.is_symlink():
                return False
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != value.get(key):
                return False
            evidence[name] = data
        return runtime_healthy(environment, json.loads(evidence["runtime_cache.json"]))
    except (OSError, ValueError):
        return False


def guard_arguments(root):
    attempt = time.time_ns()
    return ["--name", "default-server-environment", "--memory-max", "32G", "--cpu-quota", "1600%",
            "--trading-window", "freeze", "--lock-name", "heavy_task",
            "--manifest-out", str(root / f"build-{attempt}.json"),
            "--log", str(root / f"build-{attempt}.log"), "--watchdog-timeout", "600", "--watchdog-cpu-progress",
            "--", "/usr/bin/python3.14", "-I", "-B", "-S", str(Path(__file__)), "--build"]


def repairable_source_failures(root):
    receipts = sorted(root.glob("source-failures-*.json"), key=lambda p: p.stat().st_mtime_ns)
    if not receipts:
        return False
    value = json.loads(receipts[-1].read_text())
    failures = value.get("failures", [])
    locked = {line.split("==", 1)[0] for line in LOCK.read_text().splitlines() if line and not line.startswith("#")}
    return (value.get("lock_sha256") == hashlib.sha256(LOCK.read_bytes()).hexdigest() and bool(failures)
            and all(row.get("kind") == "source_hash_mismatch" and row.get("package") in SMALL_WHEEL_REPAIRS
                    and row.get("package") in locked
                    for row in failures))


def recorded_source_repairs(root):
    receipts = sorted(root.glob("source-failures-*.json"), key=lambda p: p.stat().st_mtime_ns)
    if not receipts:
        return set()
    values = [json.loads(path.read_text()) for path in receipts]
    expected = hashlib.sha256(LOCK.read_bytes()).hexdigest()
    if any(value.get("lock_sha256") != expected for value in values):
        raise ValueError("环境源损坏回执的锁文件身份不符")
    if any(row.get("kind") != "source_hash_mismatch" for row in values[-1].get("failures", [])):
        raise ValueError("环境来源存在读取或缓存错误，先检查损坏回执")
    return {row["package"] for value in values for row in value.get("failures", [])
            if row.get("kind") == "source_hash_mismatch"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--ensure", action="store_true")
    args = parser.parse_args()
    root = checked_root(default_root())
    if not accepted(root):
        if args.build:
            build(root)
        elif args.ensure:
            root.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env.update(SIRUI_GUARD_RUNTIME_ROOT=str(root / "guard-runtime"), SIRUI_MEM_QUOTA_GIB="100")
            from run_guarded import _build_parser
            for attempt in range(2):
                arguments = guard_arguments(root)
                _build_parser().parse_args(arguments)
                result = subprocess.run(["/usr/bin/python3.14", "-I", "-B", "-S", str(ROOT / "scripts/run_guarded.py"), *arguments],
                                        env=env, stdout=sys.stderr)
                if result.returncode == 0:
                    break
                if attempt == 1 or not repairable_source_failures(root):
                    raise subprocess.CalledProcessError(result.returncode, result.args)
        else:
            raise ValueError("默认本地环境尚未验收；先使用 --ensure")
        if not accepted(root):
            raise ValueError("本地环境完整性凭证不成立")
    print(root / "venv")


if __name__ == "__main__":
    main()
