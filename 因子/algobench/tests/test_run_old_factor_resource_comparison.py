from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from run_old_factor_resource_comparison import command


def test_comparison_keeps_guard_and_scopes_work_to_diagnostics(tmp_path):
    args = SimpleNamespace(work=tmp_path / "run", run_root=tmp_path / "production",
                           source_outbox=tmp_path / "source", destination=tmp_path / "remote",
                           repeats=3, object_publication_mount=str(tmp_path), object_publication_prefix="bucket/user")
    argv = command(args, "audit", ["2024-08-01", "2024-10-09"])
    assert argv[argv.index("--cpu-quota") + 1] == "1600%"
    assert argv[argv.index("--memory-max") + 1] == "100G"
    assert argv[argv.index("--lock-name") + 1] == "heavy_task"
    assert any(item.endswith("benchmark_old_factor_resources.py") for item in argv)
    assert not any(item.endswith("run_open5m_raw_bank.py") for item in argv)
