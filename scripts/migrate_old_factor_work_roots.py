#!/usr/bin/env python3
"""封存旧因子工作目录；排除运行时、其他清理任务及当前参数输入。"""

import argparse
import json
from pathlib import Path

from checkpoint_old_factor_storage import checkpoint
from benchmark_old_factor_resources import _publish
from algobench.ml.artifacts import atomic_write_json
from algobench.prescreen_runtime import ObjectPublication

PREFIXES = ("continuity-", "diagnostic-", "f40-memory-", "frozen-parameters-", "full-",
            "history-", "linux-tests-", "optimization-", "production-preparation-", "startup-")


def source_roots(source_root, runtime_input):
    source_root, runtime_input = Path(source_root).resolve(), Path(runtime_input).resolve()
    roots = []
    for path in sorted(source_root.iterdir()):
        if not path.name.startswith(PREFIXES):
            continue
        if path.is_symlink() or path.resolve().parent != source_root:
            raise ValueError("work directory escapes its reviewed parent")
        if runtime_input.is_relative_to(path.resolve()):
            raise ValueError("active runtime input must be relocated before releasing its work root")
        if path.is_dir() and any(item.is_file() for item in path.rglob("*")):
            roots.append(path)
    return roots


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--runtime-input", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--object-publication-mount", required=True)
    parser.add_argument("--object-publication-prefix", required=True)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=False)
    roots = source_roots(args.source_root, args.runtime_input)
    publication = ObjectPublication(args.object_publication_mount, args.object_publication_prefix)
    state = {"status": "running", "sources": [str(path) for path in roots], "completed": [],
             "excluded": ["python-runtime", "historical-factor-cleanup", "active runtime input"]}
    status = args.work / "migration.json"
    try:
        for source in roots:
            state["current_root"] = str(source)
            atomic_write_json(status, state)
            _publish(status, args.destination, publication)
            result = checkpoint(source, args.work / source.name, args.destination / source.name,
                                publication, remove_source=True)
            state["completed"].append(result)
            print(json.dumps({"event": "work_root_migrated", "source": str(source), **result}), flush=True)
        state.update(status="success", current_root=None)
    except Exception as exc:
        state.update(status="failed", error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        atomic_write_json(status, state)
        _publish(status, args.destination, publication)


if __name__ == "__main__":
    main()
