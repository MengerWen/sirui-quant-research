from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "ladder_next.py"
GIB = 1024**3


def _load_module():
    spec = importlib.util.spec_from_file_location("ladder_next", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ladder = _load_module()


def _manifest(*, peak: int, exit_code: int = 0) -> dict[str, object]:
    return {
        "exit_code": exit_code,
        "killed_by_guard": False,
        "scope_memory_peak_bytes": peak,
        "scope": {
            "events_delta": {
                "low": 0,
                "high": 0,
                "max": 0,
                "oom": 0,
                "oom_kill": 0,
            }
        },
        "parent_slice": {
            "events_delta": {
                "low": 0,
                "high": 0,
                "max": 0,
                "oom": 0,
                "oom_kill": 0,
            }
        },
    }


def _run(
    tmp_path: Path,
    document: dict[str, object],
    *,
    level: int,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    manifest = tmp_path / "guard.json"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    log = tmp_path / "ladder.jsonl"
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--workload",
            "panel",
            "--level",
            str(level),
            "--manifest",
            str(manifest),
            "--ladder-log",
            str(log),
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return completed, manifest, log


@pytest.mark.parametrize(
    ("peak", "level", "expected_level", "workers"),
    [
        (45 * GIB, 2, 3, "2 2"),
        (60 * GIB, 2, 2, "1 2"),
        (81 * GIB, 3, 2, "1 2"),
    ],
)
def test_ladder_promotes_holds_and_demotes(
    tmp_path, peak, level, expected_level, workers
):
    completed, manifest, log = _run(
        tmp_path, _manifest(peak=peak), level=level
    )

    record = json.loads(log.read_text(encoding="utf-8"))
    assert completed.returncode == 0
    assert completed.stdout.strip() == workers
    assert record["prev_level"] == level
    assert record["next_level"] == expected_level
    assert record["scope_peak_bytes"] == peak
    assert record["manifest_sha256"] == hashlib.sha256(
        manifest.read_bytes()
    ).hexdigest()


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.update(exit_code=7),
        lambda value: value.update(killed_by_guard=True),
        lambda value: value["scope"]["events_delta"].update(oom_kill=1),
        lambda value: value["scope"]["events_delta"].update(max=1),
        lambda value: value["parent_slice"]["events_delta"].update(high=1),
        lambda value: value["parent_slice"]["events_delta"].update(oom_kill=1),
    ],
)
def test_unsafe_manifest_prints_stop_without_log(tmp_path, mutation):
    document = _manifest(peak=1 * GIB)
    mutation(document)

    completed, _manifest_path, log = _run(tmp_path, document, level=2)

    assert completed.returncode != 0
    assert completed.stdout.strip() == "STOP"
    assert not log.exists()


def test_missing_manifest_prints_stop(tmp_path):
    log = tmp_path / "ladder.jsonl"
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--workload",
            "labels",
            "--level",
            "2",
            "--manifest",
            str(tmp_path / "missing.json"),
            "--ladder-log",
            str(log),
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert completed.returncode != 0
    assert completed.stdout.strip() == "STOP"
    assert not log.exists()


def test_print_workers_does_not_read_manifest_or_write_log(capsys):
    assert ladder.main(["--level", "5", "--print-workers"]) == 0
    assert capsys.readouterr().out.strip() == "4 8"


def test_concurrent_processes_append_complete_json_lines(tmp_path):
    manifest = tmp_path / "guard.json"
    manifest.write_text(json.dumps(_manifest(peak=60 * GIB)), encoding="utf-8")
    log = tmp_path / "ladder.jsonl"
    common = [
        sys.executable,
        str(SCRIPT),
        "--level",
        "2",
        "--manifest",
        str(manifest),
        "--ladder-log",
        str(log),
    ]
    processes = [
        subprocess.Popen(
            [*common, "--workload", workload],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for workload in ("panel", "labels")
    ]

    outputs = [process.communicate(timeout=10) for process in processes]
    assert [process.returncode for process in processes] == [0, 0]
    assert [stdout.strip() for stdout, _ in outputs] == ["1 2", "1 2"]
    lines = log.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    assert len(records) == 2
    assert {record["workload"] for record in records} == {"panel", "labels"}
