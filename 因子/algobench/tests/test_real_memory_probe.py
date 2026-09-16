"""隔离内存诊断的采样与停止边界。"""

import importlib.util
from pathlib import Path

import pytest


def probe(filename="real_memory_probe.py"):
    root = Path(__file__).resolve().parents[3]
    path = root / "reports/2026-09/2026-09-16-memory-growth-evidence" / filename
    spec = importlib.util.spec_from_file_location("real_memory_probe", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sample_separates_scope_file_pages_and_process_pss(tmp_path):
    cg = tmp_path / "cgroup"
    proc = tmp_path / "proc"
    cg.mkdir()
    for name, value in {"cgroup.procs": "42\n43\n", "memory.current": "8192",
                        "memory.peak": "16384", "memory.swap.current": "0",
                        "memory.max": "123480309760", "cpu.max": "1600000 100000",
                        "memory.stat": "anon 4096\nfile 2048\nshmem 1024\n",
                        "memory.events": "high 0\nmax 0\noom 0\noom_kill 0\n"}.items():
        (cg / name).write_text(value)
    pid = proc / "42"
    pid.mkdir(parents=True)
    (pid / "status").write_text("Name:\tpython\nPPid:\t2\nThreads:\t1\nVmRSS:\t8 kB\n")
    (pid / "smaps_rollup").write_text("000000-fffffff ---p 00000000 00:00 0 [rollup]\nRss: 8 kB\nPss: 5 kB\nPrivate_Dirty: 4 kB\n")
    sample = probe().read_sample(cg, proc_root=proc, main_pid=42, elapsed=3)
    assert sample["scope_bytes"] == 8192
    assert sample["memory_stat"] == {"anon": 4096, "file": 2048, "shmem": 1024}
    assert sample["processes"] == [{"pid": 42, "ppid": 2, "threads": 1,
                                    "role": "main", "rss_bytes": 8192,
                                    "pss_bytes": 5120, "private_dirty_bytes": 4096}]


@pytest.mark.parametrize("elapsed,scope,parent,expected", [
    (2699, 95, 115, None), (2700, 95, 115, "wall_limit"),
    (1, 96, 115, "scope_memory_stop"), (1, 95, 116, "parent_memory_stop"),
])
def test_stop_boundaries(elapsed, scope, parent, expected):
    module = probe()
    sample = {"elapsed_seconds": elapsed, "scope_bytes": scope * module.GIB,
              "parent_bytes": parent * module.GIB}
    assert module.stop_reason(sample, wall_limit=2700, scope_limit=96 * module.GIB,
                              parent_limit=116 * module.GIB) == expected


def test_diagnostic_contract_uses_plan_dates_and_limits():
    module = probe()
    plan = {
        "dates": ["2026-01-09", "2026-01-12", "2026-01-13"],
        "wall_limit_seconds": 7200,
        "scope_stop_bytes": 96 * module.GIB,
        "parent_stop_bytes": 116 * module.GIB,
    }
    assert module.diagnostic_contract(plan) == (
        plan["dates"], 7200, 96 * module.GIB, 116 * module.GIB,
    )


@pytest.mark.parametrize("dates", [[], ["2026-01-09", "2026-01-09"],
                                    ["2026-01-12", "2026-01-09"]])
def test_diagnostic_contract_rejects_missing_duplicate_or_unordered_dates(dates):
    module = probe()
    plan = {"dates": dates, "wall_limit_seconds": 7200,
            "scope_stop_bytes": 96 * module.GIB, "parent_stop_bytes": 116 * module.GIB}
    with pytest.raises(ValueError, match="诊断日期"):
        module.diagnostic_contract(plan)


def test_fragment_capture_reads_descriptors_and_excludes_incomplete_stock(tmp_path):
    import pyarrow as pa
    from algobench.formal_derived_fragments import write_derived_fragment
    table = pa.table({"date": ["2026-01-09"], "code": ["000001"],
                      "episode_id": [1], "replacement_order_id": [2], "W": [0.5],
                      "episode_end_seq": [3], "replacement_submit_seq": [4], "source_order_id": [5]})
    for code in ["000001", "000002"]:
        write_derived_fragment(tmp_path, run_id="capture", kind="f40_matching_edges",
                               date="2026-01-09", code=code, table=table,
                               schema_version="f40_matching_edges_v1", logical_fingerprint=code)
    capture = tmp_path / "capture/date=2026-01-09"
    (capture / "code=000002/response_template_winners.arrow").write_bytes(b"incomplete")
    fragments, rejected = probe("real_fragment_replay.py").load_capture(capture, code_limit=128)
    assert [(f.code, f.kind, f.row_count) for f in fragments] == [("000001", "f40_matching_edges", 1)]
    assert set(rejected) == {"000002"}
