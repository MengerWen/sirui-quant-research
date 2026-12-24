#!/usr/bin/env python3
"""提交前与按文件护栏检查：reports/ 转储、ast-grep 架构规则与 ruff 致命错误。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import check_report_artifacts  # noqa: E402

RUFF_FATAL_SELECT = "E9,F63,F7,F82"
QUANT_STATIC_GUARDRAIL_RULES: tuple[str, ...] = (
    "no-same-day-prev-price-fallback",
    "no-discarded-pit-audit-return",
)
CPP_SUFFIXES = frozenset({".cpp", ".hpp", ".cc", ".cxx", ".h", ".hh"})
SCRIPT_ADDED_FORK_RE = re.compile(
    r"""get_context\(\s*['"]fork['"]\s*\)|\b(?:mp|multiprocessing)\.Pool\("""
)
MAX_WARNINGS_SHOWN = 10
BATCH_SIZE = 100


def _find_ast_grep() -> str | None:
    """Strictly look for ast-grep (never sg, which collides with /usr/bin/sg on Linux)."""
    found = shutil.which("ast-grep")
    if found:
        return found
    for cand in (
        Path(r"D:\DevEnv\Tools\ast-grep.exe"),
        Path.home() / ".local" / "bin" / "ast-grep",
    ):
        if cand.is_file():
            return str(cand)
    return None


def _find_ruff() -> str | None:
    found = shutil.which("ruff")
    if found:
        return found
    for cand in (
        Path(r"D:\DevEnv\Tools\ruff.exe"),
        Path.home() / ".local" / "bin" / "ruff",
    ):
        if cand.is_file():
            return str(cand)
    return None


def _git_bytes(repo_root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo_root), *args])


def check_staged_reports(repo_root: Path) -> list[str]:
    paths = _git_bytes(
        repo_root,
        "diff",
        "--cached",
        "--name-only",
        "--diff-filter=AM",
        "--no-renames",
        "-z",
        "--",
        "reports/",
    )
    errors: list[str] = []
    for raw in paths.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8")
        size = int(_git_bytes(repo_root, "cat-file", "-s", ":" + rel))
        reason = check_report_artifacts.violation(rel, size)
        if reason:
            errors.append(f"[reports] {rel} ({size} B): {reason}")
    return errors


def collect_staged_source_files(repo_root: Path) -> tuple[list[Path], list[Path]]:
    raw = _git_bytes(
        repo_root,
        "diff",
        "--cached",
        "--name-only",
        "--diff-filter=ACMR",
        "-z",
    )
    py_files: list[Path] = []
    cpp_files: list[Path] = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        rel = item.decode("utf-8")
        path = repo_root / rel
        if not path.is_file():
            continue
        if path.suffix == ".py":
            py_files.append(path)
        elif path.suffix.lower() in CPP_SUFFIXES:
            cpp_files.append(path)
    return py_files, cpp_files


def collect_staged_python_files(repo_root: Path) -> list[Path]:
    py_files, _cpp_files = collect_staged_source_files(repo_root)
    return py_files


def check_staged_added_fork_in_scripts(repo_root: Path) -> list[str]:
    """仅拦截 scripts/ 非测试文件中本次暂存新增的 fork/Pool 调用，不干扰历史存量脚本。"""
    raw = _git_bytes(repo_root, "diff", "--cached", "-U0", "--", "scripts/")
    diff_text = raw.decode("utf-8", errors="replace")
    errors: list[str] = []
    current_rel = ""
    skip_file = False
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                current_rel = ""
                skip_file = True
                continue
            current_rel = target[2:] if target.startswith("b/") else target
            norm_rel = current_rel.replace("\\", "/")
            skip_file = (
                not norm_rel.endswith(".py")
                or "/tests/" in norm_rel
                or norm_rel == "scripts/_mp_safety.py"
            )
            continue
        if skip_file or not line.startswith("+"):
            continue
        added = line[1:]
        if added.lstrip().startswith("#"):
            continue
        if SCRIPT_ADDED_FORK_RE.search(added):
            errors.append(
                f"[guardrails] {current_rel}: 禁止新增 fork 多进程上下文或裸 Pool（请改用 forkserver 或 spawn）：{added.strip()}"
            )
    return errors


def _resolve_sgconfig(repo_root: Path) -> Path | None:
    cand = repo_root / "sgconfig.yml"
    if cand.is_file():
        return cand
    fallback = SCRIPT_DIR.parent / "sgconfig.yml"
    if fallback.is_file():
        return fallback
    return None


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def run_ast_grep(
    repo_root: Path,
    target_files: list[Path] | None,
    *,
    strict_tools: bool = False,
) -> tuple[list[str], list[str]]:
    ast_grep_bin = _find_ast_grep()
    if not ast_grep_bin:
        msg = "未找到 ast-grep（跳过架构规则检查；Linux 禁用 sg）。"
        if strict_tools:
            return [f"[ast-grep] {msg}"], []
        print(f"提示：{msg}", file=sys.stderr)
        return [], []

    sgconfig = _resolve_sgconfig(repo_root)
    if not sgconfig:
        msg = f"未找到 sgconfig.yml（跳过 ast-grep 检查）：{repo_root}"
        if strict_tools:
            return [f"[ast-grep] {msg}"], []
        print(f"提示：{msg}", file=sys.stderr)
        return [], []

    if strict_tools:
        rule_dirs: list[Path] = []
        in_rule_dirs = False
        for raw_line in sgconfig.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("ruleDirs:"):
                in_rule_dirs = True
                continue
            if in_rule_dirs:
                if stripped.startswith("-"):
                    entry = stripped[1:].strip().strip("'\"")
                    if entry:
                        p = Path(entry)
                        rule_dirs.append(p if p.is_absolute() else (sgconfig.parent / p))
                elif not raw_line[:1].isspace():
                    break
        if not rule_dirs:
            rule_dirs = [sgconfig.parent / "configs" / "ast-grep" / "rules"]
        missing_rules = [
            r for r in QUANT_STATIC_GUARDRAIL_RULES
            if not any((d / f"{r}.yml").is_file() for d in rule_dirs)
        ]
        if missing_rules:
            return [f"[ast-grep] 缺少必需量化静态护栏规则: {missing_rules}"], []

    if target_files is None:
        batches = [[]]
    else:
        if not target_files:
            return [], []
        rel_or_abs = []
        for f in target_files:
            try:
                rel_or_abs.append(str(f.resolve().relative_to(repo_root.resolve())))
            except ValueError:
                rel_or_abs.append(str(f.resolve()))
        batches = _chunks(rel_or_abs, BATCH_SIZE)

    errors: list[str] = []
    warnings: list[str] = []
    for batch in batches:
        cmd = [ast_grep_bin, "scan", "--config", str(sgconfig), "--json=compact", *batch]
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        stdout = proc.stdout.strip()
        if not stdout:
            if proc.returncode not in (0, 1):
                errors.append(
                    f"[ast-grep] 扫描失败（exit={proc.returncode}）：{proc.stderr.strip()}"
                )
            continue
        try:
            findings = json.loads(stdout)
        except json.JSONDecodeError as exc:
            errors.append(f"[ast-grep] JSON 解析失败：{exc}")
            continue
        for item in findings:
            sev = item.get("severity", "warning")
            rid = item.get("ruleId", "unknown")
            file_path = item.get("file", "")
            line = item.get("range", {}).get("start", {}).get("line", 0) + 1
            message = item.get("message", "")
            line_text = f"{file_path}:{line} [{rid}] {message}"
            if sev == "error":
                errors.append(f"[ast-grep] {line_text}")
            else:
                warnings.append(line_text)
    return errors, warnings


def run_ruff_fatal(
    repo_root: Path,
    target_files: list[Path] | None,
    *,
    strict_tools: bool = False,
) -> list[str]:
    ruff_bin = _find_ruff()
    if not ruff_bin:
        msg = "未找到 ruff（跳过致命语法/未定义名检查）。"
        if strict_tools:
            return [f"[ruff] {msg}"]
        print(f"提示：{msg}", file=sys.stderr)
        return []

    if target_files is None:
        batches = [["."]]
    else:
        if not target_files:
            return []
        rel_or_abs = []
        for f in target_files:
            try:
                rel_or_abs.append(str(f.resolve().relative_to(repo_root.resolve())))
            except ValueError:
                rel_or_abs.append(str(f.resolve()))
        batches = _chunks(rel_or_abs, BATCH_SIZE)

    errors: list[str] = []
    for batch in batches:
        cmd = [
            ruff_bin,
            "check",
            "--no-cache",
            "--select",
            RUFF_FATAL_SELECT,
            "--output-format",
            "concise",
            *batch,
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            detail = (proc.stdout.strip() or proc.stderr.strip() or f"exit={proc.returncode}")
            for line in detail.splitlines():
                if line.strip() and not line.startswith("Found "):
                    errors.append(f"[ruff] {line}")
            if not errors:
                errors.append(f"[ruff] 检查未通过：{detail}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="仅检查已暂存文件（默认）")
    mode.add_argument("--files", nargs="+", type=Path, help="仅检查指定文件")
    mode.add_argument("--all", action="store_true", help="扫描整个仓库")
    parser.add_argument("--repo-root", type=Path, default=None, help="目标仓库根目录")
    parser.add_argument("--strict-tools", action="store_true", help="缺少工具时直接失败")
    args = parser.parse_args(argv)

    if os.environ.get("SIRUI_SKIP_GUARDRAILS") == "1":
        print("已按 SIRUI_SKIP_GUARDRAILS=1 跳过提交前护栏检查。", file=sys.stderr)
        return 0

    repo_root = (args.repo_root or SCRIPT_DIR.parent).resolve()
    use_staged = args.staged or (not args.files and not args.all)

    errors: list[str] = []
    if use_staged:
        errors.extend(check_staged_reports(repo_root))
        errors.extend(check_staged_added_fork_in_scripts(repo_root))
        py_files, cpp_files = collect_staged_source_files(repo_root)
        ag_files: list[Path] | None = [*py_files, *cpp_files]
    elif args.files:
        resolved = [
            (p if p.is_absolute() else (Path.cwd() / p)).resolve()
            for p in args.files
            if (p if p.is_absolute() else (Path.cwd() / p)).is_file()
        ]
        py_files = [p for p in resolved if p.suffix == ".py"]
        cpp_files = [p for p in resolved if p.suffix.lower() in CPP_SUFFIXES]
        ag_files = [*py_files, *cpp_files]
    else:
        py_files = None
        ag_files = None

    ag_errors, ag_warnings = run_ast_grep(
        repo_root, ag_files, strict_tools=args.strict_tools
    )
    errors.extend(ag_errors)
    errors.extend(
        run_ruff_fatal(repo_root, py_files, strict_tools=args.strict_tools)
    )

    if ag_warnings:
        print(
            f"[ast-grep] 提醒（不阻断提交，共 {len(ag_warnings)} 条，展示前 {min(MAX_WARNINGS_SHOWN, len(ag_warnings))} 条）：",
            file=sys.stderr,
        )
        for line in ag_warnings[:MAX_WARNINGS_SHOWN]:
            print(f"  WARN {line}", file=sys.stderr)

    if errors:
        print("提交前护栏未通过，请修复以下阻断项：", file=sys.stderr)
        for line in errors:
            print(f"  ERR  {line}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
