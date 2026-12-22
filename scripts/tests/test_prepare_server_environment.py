import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_server_environment as environment


def test_startup_packages_include_runtime_science_dependencies():
    assert {"numpy", "pyarrow", "setuptools", "pandas", "scipy", "lightgbm", "rqdatac"} <= set(environment.STARTUP_PACKAGES)
    assert environment.MINIO_ALIASES == {"wenjie": "quota", "wangly": "sirui-wangly"}


@pytest.mark.parametrize("settings,expected", [
    ({}, "2|4|8|1"),
    ({"SIRUI_EXTRACT_WORKERS": "1"}, "1|4|12|1"),
    ({"SIRUI_EXTRACT_WORKERS": "0"}, "0|4|16|1"),
    ({"SIRUI_WORKER_INTERNAL_THREADS": "2"}, "2|4|4|2"),
    ({"SIRUI_COMPUTE_WORKERS": "16"}, None),
    ({"SIRUI_CPU_QUOTA": "17"}, None),
])
def test_shell_cpu_budget(settings, expected, tmp_path):
    git = shutil.which("git")
    bash = Path(git).parent.parent / "bin/bash.exe" if os.name == "nt" and git else Path(shutil.which("bash") or "missing")
    if not bash.is_file():
        pytest.skip("Bash not installed")
    script = tmp_path / "server-env.sh"
    script.write_text((environment.ROOT / "scripts/server-env.sh").read_text(encoding="utf-8"), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("SIRUI_")}
    env.update(SIRUI_VENV="", **settings)
    command = 'source ./server-env.sh || exit $?; printf "%s|%s|%s|%s" "$SIRUI_EXTRACT_WORKERS" "$SIRUI_PARSER_THREADS_PER_STREAM" "$SIRUI_COMPUTE_WORKERS" "$SIRUI_WORKER_INTERNAL_THREADS"'
    result = subprocess.run([str(bash), "-c", command], cwd=tmp_path, env=env, capture_output=True, text=True)
    if expected is None:
        assert result.returncode == 2 and "CPU budget exceeded" in result.stderr
    else:
        assert result.returncode == 0 and result.stdout == expected


from run_guarded import _build_parser


def test_pip_source_restore_verifies_missing_files(tmp_path):
    destination = tmp_path / 'site-packages'
    stale = destination / 'pip-26.1.2.dist-info'
    stale.mkdir(parents=True)
    (stale / 'RECORD').write_bytes(b'pip/__init__.py,,\n')
    partial_current = destination / 'pip-25.2.dist-info'
    partial_current.mkdir(parents=True)
    source = {'pip/__init__.py': b'__version__ = "25.2"\n',
        'pip/_vendor/pyproject_hooks/_in_process/_in_process.py': b'print("builder")\n',
        'pip-25.2.dist-info/METADATA': b'Metadata-Version: 2.1\nName: pip\nVersion: 25.2\n'}
    record = 'pip-25.2.dist-info/RECORD'
    source[record] = (''.join(f'{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")},{len(raw)}\n'
        for name,raw in source.items()) + f'{record},,\n').encode()
    environment.restore_pip_sources(tmp_path,destination,source.__getitem__)
    assert not stale.exists()
    for name,raw in source.items():
        assert (destination/name).read_bytes() == raw
    (destination/'pip/__init__.py').write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='hash differs'):
        environment.restore_pip_sources(tmp_path,destination,source.__getitem__)


def test_bootstrap_pip_cleans_broken_dist_info_before_uv_fallback(tmp_path, monkeypatch):
    destination = tmp_path / 'site-packages'
    broken = destination / 'pip-26.1.2.dist-info'
    broken.mkdir(parents=True)
    (broken / 'RECORD').write_bytes(b'pip/__init__.py,,\n')
    fake_uv = tmp_path / 'uv'
    fake_uv.write_bytes(b'uv')
    calls = []

    def read(name):
        if name == 'pip/__init__.py':
            return b'__version__ = "26.1.2"\n'
        raise ValueError('镜像修复包不在当前锁文件内：pip==26.1.2')

    def run(command, **kwargs):
        assert not broken.exists()
        calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(shutil, 'which', lambda name: str(fake_uv) if name == 'uv' else None)
    monkeypatch.setattr(environment.subprocess, 'run', run)
    environment.bootstrap_pip(tmp_path, destination, str(tmp_path / 'python'), read)
    assert len(calls) == 1
    assert '--reinstall' in calls[0] and 'pip==26.1.2' in calls[0]


def test_clean_incomplete_dist_infos_removes_missing_record_or_metadata(tmp_path):
    destination = tmp_path / 'site-packages'
    no_record = destination / 'lv2_snapshot_workspace-0.1.0.dist-info'
    no_record.mkdir(parents=True)
    (no_record / 'METADATA').write_bytes(b'Name: lv2-snapshot-workspace\n')
    no_metadata = destination / 'algobench-0.1.0.dist-info'
    no_metadata.mkdir(parents=True)
    (no_metadata / 'RECORD').write_bytes(b'algobench/__init__.py,,\n')
    complete = destination / 'numpy-1.0.dist-info'
    complete.mkdir(parents=True)
    (complete / 'METADATA').write_bytes(b'Name: numpy\n')
    (complete / 'RECORD').write_bytes(b'numpy/__init__.py,,\n')
    environment.clean_incomplete_dist_infos(destination)
    assert not no_record.exists()
    assert not no_metadata.exists()
    assert complete.exists()


def test_environment_build_satisfies_guard_contract(tmp_path):
    arguments = environment.guard_arguments(tmp_path)
    parsed = _build_parser().parse_args(arguments)
    assert parsed.manifest_out.parent == tmp_path
    assert parsed.manifest_out.suffix == ".json" and not parsed.manifest_pointer
    assert parsed.trading_window == "freeze" and parsed.memory_swap_max == "0"
    assert parsed.memory_max == "32G" and parsed.cpu_quota == "1600%"
    assert parsed.command[-1] == "--build"
    assert not parsed.manifest_out.exists()
    assert parsed.log.stem == parsed.manifest_out.stem
    next_attempt = _build_parser().parse_args(environment.guard_arguments(tmp_path))
    assert next_attempt.log != parsed.log and next_attempt.manifest_out != parsed.manifest_out


@pytest.fixture
def environment_cache(tmp_path, monkeypatch):
    lock = tmp_path / "lock"
    lock.write_text("".join(f"{package}==1.0\n" for package in environment.STARTUP_PACKAGES))
    monkeypatch.setattr(environment, "LOCK", lock)
    python = tmp_path / "venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"interpreter")
    activation = python.with_name("activate")
    activation.write_bytes(b"activation")
    packages = {}
    site = tmp_path / "venv/lib/python3.14/site-packages"
    for package in environment.STARTUP_PACKAGES:
        content = b"payload"
        payload = f"{package}/__init__.py"
        (site / payload).parent.mkdir(parents=True)
        (site / payload).write_bytes(content)
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
        record = f"{package}-1.0.dist-info/RECORD"
        raw = f"{payload},sha256={digest},{len(content)}\n{record},,\n".encode()
        (site / record).parent.mkdir()
        (site / record).write_bytes(raw)
        packages[package] = {"version": "1.0", "record_sha256": hashlib.sha256(raw).hexdigest()}
    values = {"schema": environment.COMPLETE_SCHEMA,
              "complete": True, "lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
              "venv": str(tmp_path / "venv"), "activation_sha256": hashlib.sha256(activation.read_bytes()).hexdigest()}
    for name, key in environment.COMPLETE_EVIDENCE.items():
        data = json.dumps({"packages": packages} if name == "runtime_cache.json" else {}).encode()
        (tmp_path / name).write_bytes(data)
        values[key] = hashlib.sha256(data).hexdigest()
    (tmp_path / "COMPLETE.json").write_text(json.dumps(values))

    def probe(command, **kwargs):
        assert command[:4] == [str(python), "-I", "-B", "-c"]
        assert "import pyarrow, pyarrow.parquet, numpy" in command[4]
        assert command[-1] == str(tmp_path / "venv")
        assert kwargs["timeout"] == 15
        return subprocess.CompletedProcess(command, 0, stderr=b"")

    monkeypatch.setattr(environment.subprocess, "run", probe)
    return tmp_path, activation, site


def test_environment_acceptance_binds_lock_and_evidence(environment_cache):
    tmp_path, activation, _ = environment_cache
    assert environment.accepted(tmp_path)
    activation.unlink()
    assert not environment.accepted(tmp_path)
    activation.write_bytes(b"changed")
    assert not environment.accepted(tmp_path)
    activation.write_bytes(b"activation")
    (tmp_path / "environment-audit.json").write_bytes(b"changed")
    assert not environment.accepted(tmp_path)


@pytest.mark.parametrize(("relative", "replacement"), [
    ("pyarrow-1.0.dist-info/RECORD", None),
    ("pyarrow-1.0.dist-info/RECORD", b"pyarrow-1.0.dist-info/RECORD,,\n"),
    ("pyarrow/__init__.py", None),
    ("numpy/__init__.py", b"damaged"),
    ("setuptools/__init__.py", None),
])
def test_complete_marker_cannot_hide_missing_or_damaged_packages(environment_cache, relative, replacement):
    root, _, site = environment_cache
    assert environment.accepted(root)
    if replacement is None:
        (site / relative).unlink()
    else:
        (site / relative).write_bytes(replacement)
    assert (root / "COMPLETE.json").exists()
    assert not environment.accepted(root)


@pytest.mark.parametrize("marker", [b'{"complete":', b'null', b'{"complete": true}', b"\xff"])
def test_bad_complete_marker_is_rejected_without_raising(environment_cache, marker):
    root, _, _ = environment_cache
    (root / "COMPLETE.json").write_bytes(marker)
    assert not environment.accepted(root)


@pytest.mark.parametrize("timeout", [False, True])
def test_runtime_import_failure_rejects_complete_marker(environment_cache, monkeypatch, timeout):
    root, _, _ = environment_cache

    def failed_import(command, **_):
        if timeout:
            raise subprocess.TimeoutExpired(command, 15)
        return subprocess.CompletedProcess(command, 1, stderr=b"ImportError: pyarrow.parquet")

    monkeypatch.setattr(environment.subprocess, "run", failed_import)
    assert not environment.accepted(root)


def test_ensure_routes_damaged_cache_to_shared_guard(environment_cache, monkeypatch, capsys):
    root, _, site = environment_cache
    payload = site / "pyarrow/__init__.py"
    payload.unlink()
    probe = environment.subprocess.run
    monkeypatch.setattr(environment, "default_root", lambda: root)
    monkeypatch.setattr(environment, "checked_root", lambda path: path)
    monkeypatch.setattr(sys, "argv", ["prepare_server_environment.py", "--ensure"])
    monkeypatch.setenv("SIRUI_SCRATCH_ROOT", "/shared/sirui")
    calls = []

    def run(command, **kwargs):
        if "--build" not in command:
            return probe(command, **kwargs)
        calls.append(command)
        assert command[command.index("--lock-name") + 1] == "heavy_task"
        assert kwargs["env"]["SIRUI_SCRATCH_ROOT"] == "/shared/sirui"
        payload.write_bytes(b"payload")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(environment.subprocess, "run", run)
    environment.main()
    assert len(calls) == 1
    assert capsys.readouterr().out.strip() == str(root / "venv")


def test_cache_repairs_only_verified_bytes_for_opted_in_packages(environment_cache):
    root, _, site = environment_cache
    relative = "pyarrow/__init__.py"
    record = "pyarrow-1.0.dist-info/RECORD"
    source = {relative: (site / relative).read_bytes(), record: (site / record).read_bytes()}
    (site / relative).write_bytes(b"damaged")
    options = dict(packages=("pyarrow",), read_bytes=source.__getitem__, resume=True, workers=1)
    args = (root / "persistent", site, environment.LOCK)
    with pytest.raises(ValueError, match="cached package file hash differs"):
        environment.cache_runtime(*args, **options)
    environment.cache_runtime(*args, **options, repair_packages=environment.STARTUP_PACKAGES)
    assert environment.accepted(root)


@pytest.mark.skipif(sys.platform != "linux", reason="服务器 shell 激活流程在 Linux 验收")
def test_partial_venv_recovery_provides_an_activated_shell(tmp_path):
    import shlex
    environment.ensure_venv(tmp_path / "venv")
    activation = tmp_path / "venv/bin/activate"
    activation.unlink()
    retained = tmp_path / "venv/lib/research-package"
    retained.write_bytes(b"retained")
    environment.ensure_venv(tmp_path / "venv")
    completed = subprocess.run(["bash", "-c", "source " + shlex.quote(str(activation))
        + "; python -c 'import sys; print(sys.prefix)'"], text=True, capture_output=True, check=True)
    assert completed.stdout.strip() == str(tmp_path / "venv")
    assert retained.read_bytes() == b"retained"


@pytest.mark.skipif(sys.platform != "linux", reason="服务器 shell 激活流程在 Linux 验收")
@pytest.mark.parametrize("selection", ["unset", "inherited", "bare", "custom", "failed"])
def test_shell_rechecks_inherited_default_without_altering_overrides(tmp_path, selection):
    shell = tmp_path / "server-env.sh"
    base = tmp_path / "base-python"
    root = Path.home()
    default = f"/tmp/{root.name}-sirui-server-environment/current/venv"
    text = (environment.ROOT / "scripts/server-env.sh").read_text(encoding="utf-8")
    shell.write_text(text.replace("/usr/bin/python3.14", str(base)), encoding="utf-8")
    base.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >&2\n'
                    f'if [[ "$N4_PROBE_FAIL" == 1 ]]; then exit 42; fi\n'
                    f'printf "%s\\n" "{default}"\n', encoding="utf-8")
    base.chmod(0o755)
    env = {**os.environ, "SIRUI_SCRATCH_ROOT": "/shared/sirui", "N4_PROBE_FAIL": "0"}
    env.pop("SIRUI_VENV", None)
    if selection == "inherited":
        env["SIRUI_VENV"] = f"/tmp/{root.name}-sirui-server-environment/previous/venv"
    if selection == "bare":
        env["SIRUI_VENV"] = ""
    if selection == "custom":
        env["SIRUI_VENV"] = str(tmp_path / "custom")
    if selection == "failed":
        env["N4_PROBE_FAIL"] = "1"
    result = subprocess.run(
        ["bash", "-c", 'source "$1" || exit $?; printf "%s|%s" "$SIRUI_VENV" "$SIRUI_SCRATCH_ROOT"', "bash", str(shell)],
        env=env, check=False, capture_output=True, text=True,
    )
    if selection == "failed":
        assert result.returncode == 42 and result.stdout == ""
    else:
        assert result.returncode == 0
        expected = env["SIRUI_VENV"] if selection in {"bare", "custom"} else default
        assert result.stdout == f"{expected}|/shared/sirui"
    assert ("-I -B -S " in result.stderr) == (selection in {"unset", "inherited", "failed"})


@pytest.mark.parametrize(("package", "kind", "expected"), [
    ("fastjsonschema", "source_hash_mismatch", True),
    ("platformdirs", "source_hash_mismatch", True),
    ("tornado", "source_hash_mismatch", True),
    ("traitlets", "source_hash_mismatch", True),
    ("torch", "source_hash_mismatch", False),
    ("fastjsonschema", "read_or_cache_error", False),
])
def test_source_recovery_requires_bounded_confirmed_package_corruption(tmp_path, monkeypatch, package, kind, expected):
    lock = tmp_path / "lock"
    lock.write_text("fastjsonschema==2.22.1\nplatformdirs==4.11.2\ntornado==6.5.8\ntraitlets==5.16.1\n")
    monkeypatch.setattr(environment, "LOCK", lock)
    receipt = {"lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
               "failures": [{"package": package, "kind": kind}]}
    path = tmp_path / "source-failures-1.json"
    path.write_text(json.dumps(receipt))
    assert environment.repairable_source_failures(tmp_path) is expected
    lock.write_text("changed")
    assert not environment.repairable_source_failures(tmp_path)


def test_successful_source_audit_preserves_prior_repair_identity(tmp_path, monkeypatch):
    lock = tmp_path / "lock"
    lock.write_text("fastjsonschema==2.22.1\n")
    monkeypatch.setattr(environment, "LOCK", lock)
    identity = hashlib.sha256(lock.read_bytes()).hexdigest()
    for number, failures in ((1, [{"package": "fastjsonschema", "kind": "source_hash_mismatch"}]), (2, [])):
        path = tmp_path / f"source-failures-{number}.json"
        path.write_text(json.dumps({"lock_sha256": identity, "failures": failures}))
        os.utime(path, (number, number))
    assert environment.recorded_source_repairs(tmp_path) == {"fastjsonschema"}
    assert not environment.repairable_source_failures(tmp_path)
