"""check_guardrails.py 的回归与阻断/放行测试。"""

from __future__ import annotations

import os
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import check_guardrails  # noqa: E402


def _repo_root() -> Path:
    return SCRIPT_DIR.parent


def test_clean_python_passes(tmp_path: Path) -> None:
    target = tmp_path / "clean.py"
    target.write_text("import os\n\ndef add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    rc = check_guardrails.main(["--files", str(target), "--repo-root", str(_repo_root())])
    assert rc == 0


def test_shell_true_blocked_by_ast_grep(tmp_path: Path) -> None:
    target = tmp_path / "bad_shell.py"
    target.write_text('import subprocess\nsubprocess.run("echo hi", shell=True)\n', encoding="utf-8")
    errors, _warnings = check_guardrails.run_ast_grep(_repo_root(), [target], strict_tools=True)
    assert any("no-subprocess-shell-true" in e for e in errors), errors


def test_pyarrow_fork_warns_without_blocking(tmp_path: Path) -> None:
    target = tmp_path / "pa_fork.py"
    target.write_text(
        'import pyarrow as pa\nimport multiprocessing as mp\nctx = mp.get_context("fork")\n',
        encoding="utf-8",
    )
    errors, warnings = check_guardrails.run_ast_grep(_repo_root(), [target], strict_tools=True)
    assert errors == []
    assert any("warn-pyarrow-fork-context" in w for w in warnings), warnings
    assert check_guardrails.main(["--files", str(target), "--repo-root", str(_repo_root())]) == 0


def test_undefined_name_blocked_by_ruff(tmp_path: Path) -> None:
    target = tmp_path / "undef.py"
    target.write_text("def f():\n    return undefined_var_xyz\n", encoding="utf-8")
    errors = check_guardrails.run_ruff_fatal(_repo_root(), [target], strict_tools=True)
    assert any("F821" in e for e in errors), errors


def test_skip_env_bypasses_all_checks(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "bad.py"
    target.write_text("def f(:\n", encoding="utf-8")
    monkeypatch.setenv("SIRUI_SKIP_GUARDRAILS", "1")
    assert check_guardrails.main(["--files", str(target), "--repo-root", str(_repo_root())]) == 0
    monkeypatch.delenv("SIRUI_SKIP_GUARDRAILS", raising=False)
