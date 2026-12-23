"""Unit tests for scripts/chronon_workflow.py."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chronon_workflow as cw  # noqa: E402


@dataclass(frozen=True)
class FakeFrame:
    function: str
    file: str
    line: int
    is_native: bool = False


class FakeSample:
    def __init__(
        self,
        frames: list[FakeFrame],
        *,
        process_id: int = 100,
        thread_id: int = 101,
        timestamp_us: int = 1_000_000,
        on_cpu: bool = True,
        cpu_unknown: bool = False,
        has_gil: bool = True,
        gil_requested: bool = False,
        in_gc: bool = False,
        has_exception: bool = False,
    ) -> None:
        self._frames = frames
        self.process_id = process_id
        self.thread_id = thread_id
        self.timestamp_us = timestamp_us
        self.on_cpu = on_cpu
        self.cpu_unknown = cpu_unknown
        self.has_gil = has_gil
        self.gil_requested = gil_requested
        self.in_gc = in_gc
        self.has_exception = has_exception

    def __iter__(self):
        return iter(self._frames)


class FakeProfile:
    def __init__(self, samples: list[FakeSample], *, processes: list[dict] | None = None) -> None:
        self._samples = samples
        self.python_version = (3, 14, 4)
        self.profiler_version = "0.17.1"
        self.sample_interval_us = 5000
        self.processes = processes or [{"pid": 100}]

    def __iter__(self):
        return iter(self._samples)


def _sample_profile() -> FakeProfile:
    py_root = FakeFrame("<module>", "/repo/main.py", 10, False)
    py_caller = FakeFrame("run_stock", "/repo/main.py", 42, False)
    ctypes_f = FakeFrame("fun_17100", "/usr/lib/_ctypes.cpython-314-x86_64-linux-gnu.so", 0, True)
    ffi_f = FakeFrame("ffi_call", "/usr/lib/libffi.so.8", 0, True)
    cpp_kernel = FakeFrame("cpp_score_kernel", "/repo/native/score.cpp", 88, True)
    cpp_inline = FakeFrame("inlined_step", "/repo/native/score.cpp", 15, True)
    sys_read = FakeFrame("pread64", "/usr/lib/libc.so.6", 0, True)

    samples = [
        FakeSample(
            [py_root, py_caller, ctypes_f, ffi_f, cpp_kernel, cpp_inline],
            process_id=100,
            thread_id=101,
            timestamp_us=1_000_000,
            on_cpu=True,
            has_gil=False,
            gil_requested=False,
        ),
        FakeSample(
            [py_root, py_caller, ctypes_f, ffi_f, cpp_kernel],
            process_id=100,
            thread_id=101,
            timestamp_us=1_500_000,
            on_cpu=True,
            has_gil=False,
            gil_requested=True,
        ),
        FakeSample(
            [py_root, py_caller],
            process_id=200,
            thread_id=201,
            timestamp_us=2_000_000,
            on_cpu=True,
            has_gil=True,
            in_gc=True,
        ),
        FakeSample(
            [py_root, sys_read],
            process_id=200,
            thread_id=201,
            timestamp_us=3_000_000,
            on_cpu=False,
            has_gil=False,
        ),
    ]
    return FakeProfile(samples, processes=[{"pid": 100}, {"pid": 200}])


def test_analyze_triage_boundary_and_focus():
    prof = _sample_profile()
    report = cw.analyze_profile(prof, focus="cpp_score_kernel", top=5, budget=8000)

    s = report["summary"]
    assert s["total_samples"] == 4
    assert s["processes"] == 2
    assert s["threads"] == 2
    assert s["wall_span_secs"] == 2.0
    assert s["on_cpu"] == 3
    assert s["off_cpu_wait"] == 1
    assert s["native_leaf_on_cpu"] == 2
    assert s["python_leaf_on_cpu"] == 1
    assert s["gil_requested_pct"] == 25.0
    assert s["in_gc_pct"] == 25.0

    # First Python->Native transition skips _ctypes/libffi noise and names cpp_score_kernel.
    top_cross = report["top_py_to_native_boundaries"][0]
    assert "run_stock (main.py:42)" in top_cross["crossing"]
    assert "cpp_score_kernel (score.cpp:88) [native]" in top_cross["crossing"]
    assert top_cross["samples"] == 2

    # Noise frames are excluded from project cumulative ranking.
    cum_names = [row["frame"] for row in report["top_project_cumulative"]]
    assert any("cpp_score_kernel" in n for n in cum_names)
    assert not any("libffi" in n or "_ctypes" in n for n in cum_names)

    # Focus reports caller and bounded root->leaf stack.
    focus = report["focus"]
    assert focus["matched_samples"] == 2
    assert any("ffi_call" in row["caller"] for row in focus["top_callers"])
    assert focus["top_stacks"][0]["frames"][0].startswith("<module>")
    assert focus["top_stacks"][0]["frames"][-1].startswith("inlined_step")


def test_analyze_budget_enforcement_and_valid_json():
    many_frames = [FakeFrame(f"very_long_function_name_{i}", f"/repo/pkg/mod_{i}.py", i, False) for i in range(40)]
    prof = FakeProfile([FakeSample(many_frames, timestamp_us=1_000_000 + i * 1000) for i in range(20)])
    report = cw.analyze_profile(prof, focus="very_long_function_name_10", top=20, budget=900)
    text_out = cw._fit_analyze_budget(report, as_json=True, top=20, budget=900)
    assert len(text_out.encode("utf-8")) <= 900
    parsed = json.loads(text_out)
    assert parsed["truncated"] is True
    assert parsed["budget_exceeded"] is False
    assert parsed["summary"]["total_samples"] == 20

    # When budget is smaller than the minimal summary header, budget_exceeded is flagged.
    tiny_report = cw.analyze_profile(prof, top=20, budget=200)
    tiny_out = cw._fit_analyze_budget(tiny_report, as_json=True, top=20, budget=200)
    tiny_parsed = json.loads(tiny_out)
    assert tiny_parsed["truncated"] is True
    assert tiny_parsed["budget_exceeded"] is True


def test_diff_reports_computes_metric_and_leaf_shifts():
    p_before = _sample_profile()
    p_after = FakeProfile(
        [
            FakeSample(
                [FakeFrame("<module>", "/repo/main.py", 10, False), FakeFrame("fast_py", "/repo/main.py", 50, False)],
                timestamp_us=1_000_000,
                on_cpu=True,
            ),
            FakeSample(
                [FakeFrame("<module>", "/repo/main.py", 10, False), FakeFrame("fast_py", "/repo/main.py", 50, False)],
                timestamp_us=1_500_000,
                on_cpu=True,
            ),
        ]
    )
    b = cw.analyze_profile(p_before, top=10)
    a = cw.analyze_profile(p_after, top=10)
    d = cw.diff_reports(b, a, top=10, budget=8000)

    assert d["metrics"]["total_samples"]["before"] == 4
    assert d["metrics"]["total_samples"]["after"] == 2
    assert d["metrics"]["on_cpu_pct"]["delta"] == 25.0
    leaf_names = {r["frame"]: r["delta_pct"] for r in d["leaf_shifts"]}
    assert leaf_names["fast_py (main.py:50)"] == 100.0


def test_build_record_argv_modes_and_validation(tmp_path):
    out = tmp_path / "p.bin"
    hybrid = cw._build_record_argv(
        "/bin/chronon",
        output_path=out,
        command=["python3", "app.py"],
        rate="200",
        duration="0",
        mode="all",
        python_only=False,
        native_only=False,
        subprocesses=True,
        syscalls=True,
    )
    assert "--native" in hybrid
    assert "--native-only" not in hybrid
    assert "--syscalls" in hybrid
    assert "--subprocesses" in hybrid and "--merge" in hybrid
    assert hybrid[-3:] == ["--", "python3", "app.py"]

    py_only = cw._build_record_argv(
        "/bin/chronon",
        output_path=out,
        command=["python3", "app.py"],
        rate="1000",
        duration="5s",
        mode="cpu",
        python_only=True,
        native_only=False,
        subprocesses=False,
        syscalls=False,
    )
    assert "--native" not in py_only
    assert "--native-only" not in py_only
    assert "--syscalls" not in py_only
    assert "--duration" in py_only and "5s" in py_only

    nat_only = cw._build_record_argv(
        "/bin/chronon",
        output_path=out,
        command=["./bin"],
        rate="200",
        duration="0",
        mode="all",
        python_only=False,
        native_only=True,
        subprocesses=True,
        syscalls=True,
    )
    assert "--native-only" in nat_only
    assert "--native" not in nat_only

    with pytest.raises(ValueError, match="不能同时指定"):
        cw._build_record_argv(
            "/bin/chronon",
            output_path=out,
            command=["./bin"],
            rate="200",
            duration="0",
            mode="all",
            python_only=True,
            native_only=True,
            subprocesses=False,
            syscalls=False,
        )

    # In cpu mode, --syscalls is automatically omitted even when syscalls=True.
    nat_cpu = cw._build_record_argv(
        "/bin/chronon",
        output_path=out,
        command=["./bin"],
        rate="200",
        duration="0",
        mode="cpu",
        python_only=False,
        native_only=True,
        subprocesses=False,
        syscalls=True,
    )
    assert "--syscalls" not in nat_cpu
    assert "--native-only" in nat_cpu

    attach_cpu = cw._build_attach_argv(
        "/bin/chronon",
        pid=1234,
        sample_secs=2.5,
        output_path=out,
        rate="200",
        mode="cpu",
        python_only=False,
        native_only=False,
        subprocesses=True,
        syscalls=True,
    )
    assert "--syscalls" not in attach_cpu
    assert "--native" in attach_cpu
    assert "--duration" in attach_cpu and "2.5s" in attach_cpu


def test_discover_guard_target_skips_sentinel_wrapper(tmp_path):
    cg = tmp_path / "cgroup"
    proc = tmp_path / "proc"
    scope = cg / "user.slice" / "user-1007.slice" / "user@1007.service" / "app.slice" / "guard-demo-123.scope"
    scope.mkdir(parents=True)
    (scope / "cgroup.procs").write_text("10\n11\n12\n", encoding="utf-8")

    def _mkproc(pid: int, comm: str, ppid: int, starttime: int, cmd: str) -> None:
        d = proc / str(pid)
        d.mkdir(parents=True)
        # Field 1..22 where field 4 is ppid and field 22 is starttime (index 1 and 19 after ')')
        rest = ["S", str(ppid)] + ["0"] * 17 + [str(starttime)]
        (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(rest) + "\n", encoding="utf-8")
        (d / "cmdline").write_bytes(cmd.replace(" ", "\x00").encode("utf-8"))

    _mkproc(10, "python", 1, 100, "python scripts/_guard_sentinel.py --command foo")
    _mkproc(11, "python", 10, 200, "python scripts/run_factor.py --day 2026-12-23")
    _mkproc(12, "python", 11, 210, "python scripts/run_factor.py --worker 1")

    tgt = cw.discover_guard_target(cgroup_root=cg, proc_root=proc, uid=1007)
    assert tgt.scope == "guard-demo-123.scope"
    assert tgt.pid == 11
    assert "run_factor.py" in tgt.cmdline
    assert tgt.scope_pids == 3
