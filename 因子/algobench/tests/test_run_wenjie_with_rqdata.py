import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace


SPEC = importlib.util.spec_from_file_location("rqdata_guard_launcher", Path(__file__).resolve().parents[3] / "scripts/run_wenjie_with_rqdata.py")
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


def test_temporary_checkout_uses_explicit_task_paths_and_stdin_only(monkeypatch, capsys):
    monkeypatch.setenv("RQDATAC_CONF", "dummy-credential-never-in-command")
    monkeypatch.delenv("RQDATAC2_CONF", raising=False)
    calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(launcher.subprocess, "run", run)
    assert launcher.main(["--checkout", "/tmp/wenjie-signal-horizon-r01", "--pycache-prefix", "/tmp/task-pycache",
                          "--guard-runtime-root", "/tmp/task-guard", "--", "--name", "task"]) == 0
    command, kwargs = calls[0]
    assert "dummy-credential" not in " ".join(command)
    assert "/home/wenjie/src/sirui-quant-research" not in " ".join(command)
    assert "sse-stage1" not in " ".join(command)
    assert "/tmp/wenjie-signal-horizon-r01" in " ".join(command)
    assert json.loads(kwargs["input"])["conf"] == "dummy-credential-never-in-command"
    assert "dummy-credential" not in capsys.readouterr().out


def test_default_checkout_and_explicit_rqdata2_precedence(monkeypatch, capsys):
    monkeypatch.setenv("RQDATAC_CONF", "conf1")
    monkeypatch.setenv("RQDATAC2_CONF", "conf2")
    calls = []
    monkeypatch.setattr(launcher.subprocess, "run", lambda command, **kwargs: calls.append((command, kwargs)) or SimpleNamespace(returncode=0))
    launcher.main(["--", "--name", "existing"])
    assert "/home/wenjie/src/sirui-quant-research" in " ".join(calls[0][0])
    assert json.loads(calls[0][1]["input"])["conf"] == "conf2"


def test_detached_guard_keeps_credential_in_stdin_and_returns_only_receipt(monkeypatch, capsys):
    monkeypatch.setenv("RQDATAC_CONF", "dummy-secret")
    monkeypatch.delenv("RQDATAC2_CONF", raising=False)
    calls = []
    log = "/home/wenjie/.local/state/sirui/rq1m-full/controller.log"
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps(dict(launched_pid=123, launch_log=log)))
    monkeypatch.setattr(launcher.subprocess, "run", run)
    assert launcher.main(["--checkout", "/tmp/task", "--launch-log", log, "--", "--name", "task"]) == 0
    assert "start_new_session=True" in calls[0][0][-1]
    assert "dummy-secret" not in " ".join(calls[0][0])
    assert json.loads(calls[0][1]["input"])["launch_log"] == log
    output = capsys.readouterr().out
    assert "dummy-secret" not in output and '"launched_pid": 123' in output
