"""核对执行检出与已验收科学源码的身份。

取数层文件决定怎样把同一批 Doris 原始行读进内存（查询写法、分页、调度），不决定计算口径。
它们可以与已验收版本不同，但会逐项列进身份证明；改动前后取回的原始行需另行核对一致。
"""
import ast
import hashlib
from pathlib import Path
import subprocess


SCIENTIFIC_PATHS = (
    "因子/algobench/src", "因子/algobench/configs", "因子/lowlat/src",
    "lv2_snapshot_workspace/src", "reports/2026-08",
    "scripts/calibrate_kernel_scales.py",
    "scripts/run_open5m_kernel_calibration_szse_history.py",
    "scripts/fetch_grouped_calibration_precheck_rqdata.py",
    "scripts/build_grouped_calibration_precheck_panel.py",
    "scripts/run_grouped_calibration_precheck_analysis.py",
    "scripts/run_guarded.py", "scripts/_guard_sentinel.py", "scripts/server-env.sh",
)
DATA_ACCESS_FILES = (
    "lv2_snapshot_workspace/src/snapshot/io.py",
    "lv2_snapshot_workspace/src/snapshot/query_plan.py",
    "lv2_snapshot_workspace/src/snapshot/scheduler.py",
)
# 这些文件里只有列出的函数属于取数层，其余部分仍须与已验收版本的语法树一致。
DATA_ACCESS_FUNCTIONS = {
    "scripts/run_open5m_kernel_calibration_szse_history.py": ("build_calibration_query_plan",),
    "scripts/build_grouped_calibration_precheck_panel.py": ("extract_inputs",),
}

ANALYSIS_IMPLEMENTATION = (
    "scripts/run_grouped_calibration_precheck_analysis.py",
    "因子/algobench/src/algobench/grouped_calibration_precheck.py",
    "scripts/_grouped_calibration_checkpoints.py",
)
ANALYSIS_FROZEN_INPUTS = (
    "因子/algobench/configs/grouped_calibration_precheck_szse_601_v1.yaml",
    "因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt",
    "scripts/fetch_grouped_calibration_precheck_rqdata.py",
    "scripts/run_guarded.py", "scripts/_guard_sentinel.py", "scripts/server-env.sh",
)


def require_analysis_checkout(root, scientific_revision, checkout_revision, benchmark, *,
                              implementation=ANALYSIS_IMPLEMENTATION, frozen=ANALYSIS_FROZEN_INPUTS):
    """将已通过逐表对照的实现绑定到同一科学版本和冻结输入。"""
    root = Path(root)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    head = git("rev-parse", "HEAD").decode().strip()
    if head != checkout_revision or git("branch", "--show-current").decode().strip() != "main":
        raise ValueError("analysis checkout revision or branch mismatch")
    if git("status", "--porcelain=v1", "--untracked-files=all").strip():
        raise ValueError("analysis checkout must be clean")
    if benchmark.get("status") != "passed" or benchmark.get("scientific_revision") != scientific_revision:
        raise ValueError("analysis benchmark did not pass at the scientific revision")
    tables = benchmark.get("tables", [])
    if len(tables) != 21 or len({row["table"] for row in tables}) != 21 or len(benchmark.get("dates", [])) < 2:
        raise ValueError("analysis benchmark coverage is incomplete")
    if benchmark.get("atol", float("inf")) > 1e-8:
        raise ValueError("analysis benchmark tolerance exceeds the acceptance limit")
    reference = benchmark["reference_revision"]
    tested = benchmark["checkout_revision"]
    sources = {}
    for path in implementation:
        source = git("show", head + ":" + path)
        if source != git("show", tested + ":" + path):
            raise ValueError("analysis implementation differs from benchmark: " + path)
        sources[path] = hashlib.sha256(source).hexdigest()
    for path, key in zip(implementation[:2], ("analysis", "core")):
        source = git("show", scientific_revision + ":" + path)
        if source != git("show", reference + ":" + path):
            raise ValueError("benchmark reference differs from scientific source: " + path)
        if hashlib.sha256(source).hexdigest() != benchmark["reference_source_sha256"][key]:
            raise ValueError("benchmark reference source hash failed: " + path)
    for path in frozen:
        source = git("show", scientific_revision + ":" + path)
        if any(source != git("show", revision + ":" + path) for revision in (reference, tested, head)):
            raise ValueError("frozen analysis input changed: " + path)
    if frozen and hashlib.sha256(git("show", head + ":" + frozen[0])).hexdigest() != benchmark["config_sha256"]:
        raise ValueError("benchmark configuration hash failed")
    return {"scientific_revision": scientific_revision, "checkout_revision": head,
            "reference_revision": reference, "benchmark_checkout_revision": tested,
            "analysis_source_sha256": sources, "fit_solver": benchmark["fit_solver"],
            "mechanism_solver": benchmark["mechanism_solver"], "validation": "21_tables_within_1e-8"}


def _tree_without(source, names):
    tree = ast.parse(source)
    tree.body = [node for node in tree.body
                 if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names)]
    return ast.dump(tree, include_attributes=False)


def require_execution_checkout(root, scientific_revision, checkout_revision=None, *, paths=SCIENTIFIC_PATHS,
                               data_access_files=DATA_ACCESS_FILES, data_access_functions=DATA_ACCESS_FUNCTIONS):
    root = Path(root)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True, encoding="utf-8").strip()

    def blobs(revision, path):
        entries = subprocess.check_output(["git", "ls-tree", "-r", "-z", revision, "--", path], cwd=root,
                                          text=True, encoding="utf-8").split("\0")
        return {entry.split("\t", 1)[1]: entry.split()[2] for entry in entries if entry}

    head = git("rev-parse", "HEAD")
    expected = checkout_revision or scientific_revision
    if head != expected or git("branch", "--show-current") != "main":
        raise ValueError("execution checkout revision or branch mismatch")
    if git("status", "--porcelain=v1", "--untracked-files=all"):
        raise ValueError("execution checkout must be clean")
    objects, data_access_changes = {}, []
    for path in paths:
        accepted = git("rev-parse", scientific_revision + ":" + path)
        executed = git("rev-parse", head + ":" + path)
        objects[path] = accepted
        if accepted == executed:
            continue
        before, after = blobs(scientific_revision, path), blobs(head, path)
        for name in sorted(set(before) | set(after)):
            if before.get(name) == after.get(name):
                continue
            if name in before and name in after:
                functions = data_access_functions.get(name)
                if name in data_access_files or (functions and _tree_without(
                        git("show", scientific_revision + ":" + name), functions)
                        == _tree_without(git("show", head + ":" + name), functions)):
                    data_access_changes.append(name)
                    continue
            raise ValueError("accepted scientific source changed: " + name)
    return {"scientific_revision": scientific_revision, "checkout_revision": head,
            "scientific_git_objects": objects, "data_access_changes": data_access_changes}
