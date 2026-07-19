from __future__ import annotations

import importlib.util
import inspect
import json
import os
from pathlib import Path
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
OOM_INTEGRATION_SCRIPT = (
    REPO_ROOT / "scripts" / "run_guarded_oom_integration.py"
)
EXPECTED_ROLES = (
    "workload_parent",
    "memory_worker_0",
    "memory_worker_1",
    "memory_worker_2",
)


def _load_oom_integration():
    spec = importlib.util.spec_from_file_location(
        "run_guarded_oom_integration",
        OOM_INTEGRATION_SCRIPT,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {OOM_INTEGRATION_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


oom_integration = _load_oom_integration()


def _identities() -> list[dict[str, object]]:
    return [
        {
            "role": role,
            "pid": 1000 + index,
            "start_ticks": str(5000 + index),
        }
        for index, role in enumerate(EXPECTED_ROLES)
    ]


def test_pid_inventory_is_published_as_complete_atomic_jsonl(
    tmp_path,
    monkeypatch,
) -> None:
    path = tmp_path / "workload_pids.jsonl"
    fsync_calls: list[int] = []
    real_fsync = oom_integration.os.fsync

    def tracked_fsync(descriptor: int) -> None:
        fsync_calls.append(descriptor)
        real_fsync(descriptor)

    monkeypatch.setattr(oom_integration.os, "fsync", tracked_fsync)

    oom_integration._publish_pid_inventory(path, _identities())

    raw = path.read_bytes()
    assert b"\x00" not in raw
    text = raw.decode("utf-8")
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert tuple(row["role"] for row in rows) == EXPECTED_ROLES
    assert len({row["pid"] for row in rows}) == 4
    assert all(row["start_ticks"] for row in rows)
    assert fsync_calls
    assert oom_integration._read_pid_inventory(path) == rows


def test_pid_inventory_publish_refuses_to_overwrite_existing_file(
    tmp_path,
) -> None:
    path = tmp_path / "workload_pids.jsonl"
    path.write_text("immutable evidence\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        oom_integration._publish_pid_inventory(path, _identities())

    assert path.read_text(encoding="utf-8") == "immutable evidence\n"


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (
            lambda _rows: b'{"role":"workload_parent"\n',
            "malformed JSON",
        ),
        (
            lambda rows: json.dumps(rows[0]).encode("utf-8"),
            "partial final line",
        ),
        (
            lambda rows: (
                json.dumps(rows[0]).encode("utf-8")
                + b"\n\x00"
                + json.dumps(rows[1]).encode("utf-8")
                + b"\n"
            ),
            "NUL",
        ),
        (
            lambda rows: b"".join(
                (json.dumps(row) + "\n").encode("utf-8")
                for row in rows[:-1]
            ),
            "roles",
        ),
        (
            lambda rows: b"".join(
                (json.dumps(row) + "\n").encode("utf-8")
                for row in [
                    rows[0],
                    rows[1],
                    rows[2],
                    {
                        key: value
                        for key, value in rows[3].items()
                        if key != "role"
                    },
                ]
            ),
            "valid role",
        ),
        (
            lambda rows: b"".join(
                (json.dumps(row) + "\n").encode("utf-8")
                for row in [
                    rows[0],
                    rows[1],
                    rows[2],
                    {**rows[3], "role": rows[2]["role"]},
                ]
            ),
            "duplicate role",
        ),
        (
            lambda rows: b"".join(
                (json.dumps(row) + "\n").encode("utf-8")
                for row in [
                    rows[0],
                    rows[1],
                    rows[2],
                    {**rows[3], "pid": rows[2]["pid"]},
                ]
            ),
            "duplicate PID",
        ),
        (
            lambda rows: b"".join(
                (json.dumps(row) + "\n").encode("utf-8")
                for row in [
                    rows[0],
                    rows[1],
                    rows[2],
                    {
                        key: value
                        for key, value in rows[3].items()
                        if key != "start_ticks"
                    },
                ]
            ),
            "start_ticks",
        ),
    ],
)
def test_pid_inventory_parser_fails_closed(
    tmp_path,
    mutate,
    match,
) -> None:
    path = tmp_path / "workload_pids.jsonl"
    path.write_bytes(mutate(_identities()))

    with pytest.raises(RuntimeError, match=match):
        oom_integration._read_pid_inventory(path)


def test_workload_publishes_inventory_before_releasing_worker_gate(
    tmp_path,
    monkeypatch,
) -> None:
    events: list[str] = []

    class FakeGate:
        released = False

        def set(self) -> None:
            events.append("gate_released")
            self.released = True

    class FakeProcess:
        def __init__(self, *, target, args, name) -> None:
            self.target = target
            self.args = args
            self.name = name
            self.pid = None
            self.terminated = False

        def start(self) -> None:
            index = int(self.name.rsplit("-", 1)[1])
            self.pid = 2000 + index
            events.append(f"worker_{index}_started")

        def join(self) -> None:
            assert self.args[0].released
            events.append(f"{self.name}_joined")

        def terminate(self) -> None:
            self.terminated = True

    class FakeContext:
        def __init__(self) -> None:
            self.gate = FakeGate()
            self.processes: list[FakeProcess] = []

        def Event(self):
            return self.gate

        def Process(self, **kwargs):
            process = FakeProcess(**kwargs)
            self.processes.append(process)
            return process

    context = FakeContext()
    monkeypatch.setattr(
        oom_integration.multiprocessing,
        "get_context",
        lambda method: context,
    )
    monkeypatch.setattr(
        oom_integration,
        "_process_identity",
        lambda pid: {"pid": pid, "start_ticks": str(pid * 10)},
    )

    def fake_publish(path, identities) -> None:
        assert path == tmp_path / "workload_pids.jsonl"
        assert context.gate.released is False
        assert tuple(row["role"] for row in identities) == EXPECTED_ROLES
        assert len({row["pid"] for row in identities}) == 4
        events.append("inventory_published")

    monkeypatch.setattr(
        oom_integration,
        "_publish_pid_inventory",
        fake_publish,
    )

    assert (
        oom_integration._workload(tmp_path / "workload_pids.jsonl")
        == 125
    )
    assert events.index("inventory_published") < events.index("gate_released")
    assert len(context.processes) == 3
    for index, process in enumerate(context.processes):
        assert process.target is oom_integration._memory_worker
        assert process.args == (context.gate, index)


def test_memory_worker_waits_before_allocation_and_has_no_pid_file_writer() -> None:
    signature = inspect.signature(oom_integration._memory_worker)
    source = inspect.getsource(oom_integration._memory_worker)

    assert tuple(signature.parameters) == ("start_gate", "worker_index")
    assert source.index("start_gate.wait()") < source.index("bytearray(")
    assert "pid_file" not in source
    assert "_append_identity" not in source


@pytest.mark.skipif(
    os.name != "posix"
    or not Path("/sys/fs/cgroup/cgroup.controllers").is_file(),
    reason="real 512M OOM integration not executed without Linux cgroup v2",
)
def test_real_512m_oom_integration_is_manual_acceptance_only() -> None:
    pytest.skip(
        "requires explicit Linux/systemd acceptance command and fresh evidence"
    )
