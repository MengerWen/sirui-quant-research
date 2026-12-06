"""提交前核对 reports/ 的增量机器转储；不触碰已有 Git 历史。"""
from __future__ import annotations

import argparse
from pathlib import PurePosixPath
import subprocess
import sys

MAX_SMALL_EVIDENCE = 1024**2
SMALL_EVIDENCE = {".json", ".csv", ".tsv"}
DUMP_SUFFIXES = {".jsonl", ".ndjson", ".log", ".err", ".out", ".parquet", ".arrow",
                 ".npy", ".npz", ".gz", ".zst", ".zip", ".tar", ".sqlite", ".db"}


def violation(path: str, size: int) -> str | None:
    item = PurePosixPath(path)
    if not item.parts or item.parts[0] != "reports":
        return None
    suffix = item.suffix.lower()
    if suffix in DUMP_SUFFIXES:
        return "机器转储格式：保存到任务运行时，不进入 reports/"
    if suffix in SMALL_EVIDENCE and size > MAX_SMALL_EVIDENCE:
        return "机器证据超过 1 MiB：仅提交人工审核的小型摘要"
    return None


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def check_staged() -> list[tuple[str, int, str]]:
    paths = git("diff", "--cached", "--name-only", "--diff-filter=AM",
                "--no-renames", "-z", "--", "reports/")
    violations = []
    for raw in paths.split(b"\0"):
        if not raw:
            continue
        path = raw.decode("utf-8")
        size = int(git("cat-file", "-s", ":" + path))
        problem = violation(path, size)
        if problem:
            violations.append((path, size, problem))
    return violations


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    failures = check_staged()
    for path, size, reason in failures:
        print(f"{path} ({size} B): {reason}", file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
