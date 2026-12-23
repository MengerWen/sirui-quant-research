"""check_guardrails.py 的回归与阻断/放行测试。"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import check_guardrails  # noqa: E402


def _repo_root() -> Path:
    return SCRIPT_DIR.parent


def _prepare_scoped_repo(tmp_path: Path) -> Path:
    """Create a minimal tmp repo root referencing the real sgconfig.yml rules."""
    sg_src = _repo_root() / "configs" / "ast-grep" / "rules"
    cfg = tmp_path / "sgconfig.yml"
    cfg.write_text(f"ruleDirs:\n  - {sg_src.as_posix()}\n", encoding="utf-8")
    return tmp_path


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
    scoped_root = _prepare_scoped_repo(tmp_path)
    target = scoped_root / "scripts" / "pa_fork.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        'import pyarrow as pa\nimport multiprocessing as mp\nctx = mp.get_context("fork")\n',
        encoding="utf-8",
    )
    errors, warnings = check_guardrails.run_ast_grep(scoped_root, [target], strict_tools=True)
    assert errors == []
    assert any("warn-pyarrow-fork-context" in w for w in warnings), warnings
    assert check_guardrails.main(["--files", str(target), "--repo-root", str(scoped_root)]) == 0


def test_oversubscribe_dict_argparse_and_env_blocked(tmp_path: Path) -> None:
    target = tmp_path / "over.py"
    target.write_text(
        "\n".join([
            "import os",
            'params = {"num_threads": 24, "n_jobs": -1}',
            'def cli(p):',
            '    p.add_argument("--num-threads", type=int, default=24)',
            'os.environ["OMP_NUM_THREADS"] = "24"',
        ]) + "\n",
        encoding="utf-8",
    )
    errors, _warnings = check_guardrails.run_ast_grep(_repo_root(), [target], strict_tools=True)
    matched = [e for e in errors if "no-unbounded-cpu-oversubscribe" in e]
    assert len(matched) >= 4, errors


def test_research_cross_module_fork_blocked(tmp_path: Path) -> None:
    scoped_root = _prepare_scoped_repo(tmp_path)
    target = scoped_root / "research" / "foo.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        'import multiprocessing as mp\nctx = mp.get_context("fork")\n',
        encoding="utf-8",
    )
    errors, _warnings = check_guardrails.run_ast_grep(scoped_root, [target], strict_tools=True)
    assert any("no-research-fork-context" in e for e in errors), errors


def test_cpp_rules_checked_via_files_mode(tmp_path: Path) -> None:
    bad_omp = tmp_path / "bad_omp.cpp"
    bad_omp.write_text("void f() { omp_set_num_threads(24); }\n", encoding="utf-8")
    assert check_guardrails.main(["--files", str(bad_omp), "--repo-root", str(_repo_root()), "--strict-tools"]) == 1

    bad_sys = tmp_path / "bad_sys.cpp"
    bad_sys.write_text('#include <cstdlib>\nvoid f() { std::system("ls"); }\n', encoding="utf-8")
    assert check_guardrails.main(["--files", str(bad_sys), "--repo-root", str(_repo_root()), "--strict-tools"]) == 1

    good_cpp = tmp_path / "good.cpp"
    good_cpp.write_text("void f() { omp_set_num_threads(4); }\n", encoding="utf-8")
    assert check_guardrails.main(["--files", str(good_cpp), "--repo-root", str(_repo_root()), "--strict-tools"]) == 0


def test_staged_added_fork_in_scripts_blocked(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    s_file = repo / "scripts" / "job.py"
    s_file.parent.mkdir(parents=True)
    s_file.write_text('import multiprocessing as mp\nctx = mp.get_context("spawn")\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "scripts/job.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    # 新增 fork 行必须被拦截
    s_file.write_text(
        'import multiprocessing as mp\nctx = mp.get_context("spawn")\nctx2 = mp.get_context("fork")\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "scripts/job.py"], check=True)
    errs = check_guardrails.check_staged_added_fork_in_scripts(repo)
    assert len(errs) == 1 and "scripts/job.py" in errs[0], errs

    # scripts/_mp_safety.py 允许封装单线程校验后的 fork，且不放宽其他脚本拦截
    helper = repo / "scripts" / "_mp_safety.py"
    helper.write_text('import multiprocessing as mp\nctx = mp.get_context("fork")\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "scripts/_mp_safety.py"], check=True)
    errs2 = check_guardrails.check_staged_added_fork_in_scripts(repo)
    assert len(errs2) == 1 and "scripts/job.py" in errs2[0], errs2


def test_thread_pool_io_and_normalized_equity_tol_pass(tmp_path: Path) -> None:
    target = tmp_path / "allowed.py"
    target.write_text(
        "\n".join([
            "from concurrent.futures import ThreadPoolExecutor",
            "ex = ThreadPoolExecutor(max_workers=32)",
            "nav_equity_tol = 1e-10",
            "unit_equity_cons_err = 1e-13",
            "assert unit_equity_cons_err < 1e-12",
        ]) + "\n",
        encoding="utf-8",
    )
    errors, _warnings = check_guardrails.run_ast_grep(_repo_root(), [target], strict_tools=True)
    assert errors == [], errors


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
