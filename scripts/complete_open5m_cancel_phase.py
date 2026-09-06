#!/usr/bin/env python3
"""完成独立因子面板的日内标签、评价、报告和 notebook。"""
import argparse
import json
import time
from pathlib import Path
from build_open5m_intraday_labels import build_labels
from evaluate_open5m_cancel_phase_2026h1 import evaluate_run
from build_open5m_cancel_phase_report import build_report, build_phase_notebooks
from run_open5m_cancel_phase_panel import atomic_json


def complete(run_root, revision):
    root = Path(run_root).resolve()
    if (root / "RUN_SEAL.json").exists():
        raise ValueError("sealed run cannot be modified")
    manifest = json.loads((root / "panel/run_manifest.json").read_text())
    stages = {}
    started = time.perf_counter()
    label = build_labels(root / "panel", root / "labels", revision=revision)
    stages["labels"] = time.perf_counter()-started
    print("stage=labels status=complete", flush=True)
    started = time.perf_counter()
    evaluate_run(root / "panel", label["shard_root"], root / "evaluation", evaluation_revision=revision)
    stages["evaluation"] = time.perf_counter()-started
    print(f"stage=evaluation status=complete wall={stages['evaluation']:.3f}s", flush=True)
    build_report(root / "evaluation", root / "report", manifest["revision"])
    build_phase_notebooks(root / "notebooks", manifest["registry_hash"],
                          scope="2024—2026Q2" if len(manifest["dates"]) == 601 else "2026H1")
    atomic_json(root / "completion/business_result.json", {
        "status": "complete", "factor_revision": manifest["revision"],
        "evaluation_revision": revision, "stages_seconds": stages,
        "day_count": len(manifest["dates"]), "label": label["label"]})
    print("stage=report_notebooks status=complete", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-root", required=True)
    p.add_argument("--revision", required=True)
    complete(**vars(p.parse_args()))

