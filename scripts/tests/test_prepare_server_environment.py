import hashlib
import json
from pathlib import Path
import sys
import pytest
import base64

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_server_environment as environment
from run_guarded import _build_parser


def test_pip_source_restore_verifies_missing_files(tmp_path):
    destination = tmp_path / 'site-packages'
    source = {'pip/__init__.py': b'__version__ = "25.2"\n',
        'pip/_vendor/pyproject_hooks/_in_process/_in_process.py': b'print("builder")\n'}
    record = 'pip-25.2.dist-info/RECORD'
    source[record] = (''.join(f'{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")},{len(raw)}\n'
        for name,raw in source.items()) + f'{record},,\n').encode()
    environment.restore_pip_sources(tmp_path,destination,source.__getitem__)
    for name,raw in source.items():
        assert (destination/name).read_bytes() == raw
    (destination/'pip/__init__.py').write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='hash differs'):
        environment.restore_pip_sources(tmp_path,destination,source.__getitem__)


def test_environment_build_satisfies_guard_contract(tmp_path):
    arguments = environment.guard_arguments(tmp_path)
    parsed = _build_parser().parse_args(arguments)
    assert parsed.manifest_out.parent == tmp_path
    assert parsed.trading_window == "freeze" and parsed.memory_swap_max == "0"
    assert parsed.memory_max == "32G" and parsed.cpu_quota == "1600%"
    assert parsed.command[-1] == "--build"
    assert not parsed.manifest_out.exists()
    assert parsed.log.stem == parsed.manifest_out.stem
    next_attempt = _build_parser().parse_args(environment.guard_arguments(tmp_path))
    assert next_attempt.log != parsed.log and next_attempt.manifest_out != parsed.manifest_out


def test_environment_acceptance_binds_lock_and_evidence(tmp_path, monkeypatch):
    lock = tmp_path / "lock"
    lock.write_text("example==1.0\n")
    monkeypatch.setattr(environment, "LOCK", lock)
    python = tmp_path / "venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"interpreter")
    activation = python.with_name("activate")
    activation.write_bytes(b"activation")
    values = {"complete": True, "lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
              "venv": str(tmp_path / "venv"), "activation_sha256": hashlib.sha256(activation.read_bytes()).hexdigest()}
    for name, key in (("runtime_cache.json", "runtime_cache_sha256"), ("environment-audit.json", "audit_sha256"),
                      ("console-scripts.json", "console_scripts_sha256"),
                      ("package-source-overrides.json", "package_sources_sha256")):
        (tmp_path / name).write_bytes(b"{}")
        values[key] = hashlib.sha256(b"{}").hexdigest()
    (tmp_path / "COMPLETE.json").write_text(json.dumps(values))
    assert environment.accepted(tmp_path)
    activation.unlink()
    assert not environment.accepted(tmp_path)
    activation.write_bytes(b"changed")
    assert not environment.accepted(tmp_path)
    activation.write_bytes(b"activation")
    (tmp_path / "environment-audit.json").write_bytes(b"changed")
    assert not environment.accepted(tmp_path)


@pytest.mark.skipif(sys.platform != "linux", reason="服务器 shell 激活流程在 Linux 验收")
def test_partial_venv_recovery_provides_an_activated_shell(tmp_path):
    import subprocess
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
    import os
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
