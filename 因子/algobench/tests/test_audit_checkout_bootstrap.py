"""在全新解释器中检查脚本使用当前检出的源码。"""
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
ENTRYPOINTS = (
    "sse_stage1_common.py",
    "benchmark_visible_g1.py",
    "audit_visible_factor_dependencies.py",
    "probe_sse_visibility_reuse.py",
    "analyze_sse_stage1.py",
    "attribute_visible_sources.py",
    "sse_original_v2_scope.py",
    "sse_original_v2_forward_arrow.py",
)


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS)
@pytest.mark.parametrize("stale_install", [False, True], ids=["uninstalled", "old-editable"])
@pytest.mark.parametrize("script_search_path", [False, True], ids=["file-loader", "script-path"])
def test_script_bootstraps_current_checkout(tmp_path, entrypoint, stale_install, script_search_path):
    stale = tmp_path / "old-checkout"
    stale.mkdir()
    for package in ("algobench", "snapshot", "lowlat"):
        directory = stale / package
        directory.mkdir()
        (directory / "__init__.py").write_text(
            "raise AssertionError('loaded stale checkout')", encoding="utf-8")
    source = ROOT / "scripts" / entrypoint
    expected = {
        "algobench": ROOT / "因子/algobench/src",
        "snapshot": ROOT / "lv2_snapshot_workspace/src",
        "lowlat": ROOT / "因子/lowlat/src",
    }
    # 故意把当前依赖路径放在旧安装之后，检验路径已存在时仍能恢复优先级。
    paths = [str(ROOT / "scripts")] if script_search_path else []
    if stale_install:
        paths += [str(stale), *(str(p) for p in expected.values())]
    dependencies = [p for p in sys.path if p and not Path(p).resolve().is_relative_to(ROOT)]
    paths += dependencies
    command = f"""
import importlib, pathlib, runpy, sys
root = pathlib.Path({str(ROOT)!r})
sys.path[:] = [p for p in sys.path if p and not pathlib.Path(p).resolve().is_relative_to(root)]
sys.path[:0] = {paths!r}
sys.argv = {[str(source), '--help']!r}
try:
    runpy.run_path({str(source)!r}, run_name='__main__')
except SystemExit as exc:
    if exc.code not in (None, 0):
        raise
for name, directory in { {name: str(path) for name, path in expected.items()}!r}.items():
    module = importlib.import_module(name)
    assert pathlib.Path(module.__file__).resolve().is_relative_to(pathlib.Path(directory)), (name, module.__file__)
print('CURRENT_CHECKOUT_CONFIRMED')
"""
    completed = subprocess.run(
        [sys.executable, "-I", "-c", command], capture_output=True,
        text=True, timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert completed.returncode == 0, completed.stderr
    assert "CURRENT_CHECKOUT_CONFIRMED" in completed.stdout
    if entrypoint not in {"sse_stage1_common.py", "sse_original_v2_forward_arrow.py"}:
        assert "usage:" in completed.stdout


def test_data_root_override_preserves_checkout_source_dependencies(tmp_path):
    dependencies = [p for p in sys.path if p and not Path(p).resolve().is_relative_to(ROOT)]
    command = f"""
import os, pathlib, runpy, sys
root = pathlib.Path({str(ROOT)!r})
sys.path.extend({dependencies!r})
os.environ['SIRUI_REPO_ROOT'] = {str(tmp_path)!r}
runpy.run_path(str(root / 'scripts/_bootstrap.py'))
from algobench.paths import WORKSPACE_ROOT, ensure_reuse_paths
assert WORKSPACE_ROOT == pathlib.Path({str(tmp_path)!r}).resolve()
ensure_reuse_paths(prefer=True)
import lowlat, snapshot
assert pathlib.Path(lowlat.__file__).resolve().is_relative_to(root / '因子/lowlat/src')
assert pathlib.Path(snapshot.__file__).resolve().is_relative_to(root / 'lv2_snapshot_workspace/src')
"""
    completed = subprocess.run(
        [sys.executable, "-I", "-c", command], capture_output=True,
        text=True, timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert completed.returncode == 0, completed.stderr
