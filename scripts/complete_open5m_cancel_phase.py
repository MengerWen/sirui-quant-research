#!/usr/bin/env python3
"""完成独立因子面板的日内标签、评价、报告和 notebook。"""
import argparse
import json
import time
import re
import subprocess
from pathlib import Path
from build_open5m_intraday_labels import build_labels
from evaluate_open5m_cancel_phase_2026h1 import evaluate_run
from build_open5m_cancel_phase_report import build_report, build_phase_notebooks
from run_open5m_cancel_phase_panel import atomic_json, file_hash, validate_day


def reuse_evaluation(root, manifest):
    evaluation = json.loads((root / "evaluation/evaluation_manifest.json").read_text())
    if (evaluation.get("status") != "complete" or evaluation["dates"] != manifest["dates"]
            or evaluation["revision"] != manifest["revision"]
            or evaluation["registry_hash"] != manifest["registry_hash"]):
        raise ValueError("evaluation identity mismatch")
    repo = Path(__file__).resolve().parents[1]
    sources = ["scripts/evaluate_open5m_cancel_phase_2026h1.py",
               "scripts/build_open5m_intraday_labels.py", "scripts/run_open5m_cancel_phase_panel.py",
               "因子/algobench/src/algobench"]
    changed = subprocess.run(["git", "diff", "--name-only", evaluation["evaluation_revision"],
        "HEAD", "--", *sources], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    if changed:
        raise ValueError("evaluation implementation changed: " + changed)
    if [x["date"] for x in evaluation["label_files"]] != manifest["dates"]:
        raise ValueError("evaluation label inventory mismatch")
    for item in evaluation["label_files"]:
        if file_hash(Path(item["path"])) != item["sha256"]:
            raise ValueError("evaluation label input changed")
        validate_day(root / "panel/days" / item["date"])
    log = (root / "completion/label_evaluation/formal.log").read_text()
    timings = re.findall(r"stage=evaluation status=complete wall=([0-9.]+)s", log)
    if len(timings) != 1:
        raise ValueError("evaluation completion telemetry missing")
    label = json.loads((root / "labels/label_result.json").read_text())
    if label["status"] != "complete" or label["dates"] != manifest["dates"]:
        raise ValueError("label completion identity mismatch")
    atomic_json(root / "completion/evaluation_reuse.json", {
        "status": "verified", "evaluation_revision": evaluation["evaluation_revision"],
        "input_days_verified": len(manifest["dates"]), "implementation_changed": False,
        "evaluation_files": [{"path": str(p.relative_to(root)), "sha256": file_hash(p)}
            for p in sorted((root / "evaluation").iterdir()) if p.is_file()]})
    return label, evaluation["evaluation_revision"], dict(labels=label["wall_seconds"], evaluation=float(timings[0]))


def complete(run_root, revision, reports_only=False):
    root = Path(run_root).resolve()
    if (root / "RUN_SEAL.json").exists():
        raise ValueError("sealed run cannot be modified")
    manifest = json.loads((root / "panel/run_manifest.json").read_text())
    if reports_only:
        label, evaluation_revision, stages = reuse_evaluation(root, manifest)
        print(f"stage=evaluation status=reused input_days_verified={len(manifest['dates'])}", flush=True)
    else:
        stages = {}
        started = time.perf_counter()
        label = build_labels(root / "panel", root / "labels", revision=revision)
        stages["labels"] = time.perf_counter()-started
        print("stage=labels status=complete", flush=True)
        started = time.perf_counter()
        evaluate_run(root / "panel", label["shard_root"], root / "evaluation", evaluation_revision=revision)
        stages["evaluation"] = time.perf_counter()-started
        evaluation_revision = revision
        print(f"stage=evaluation status=complete wall={stages['evaluation']:.3f}s", flush=True)
    started = time.perf_counter()
    build_report(root / "evaluation", root / "report", manifest["revision"])
    build_phase_notebooks(root / "notebooks", manifest["registry_hash"],
                          scope="2024—2026Q2" if len(manifest["dates"]) == 601 else "2026H1")
    stages["report_notebooks"] = time.perf_counter()-started
    atomic_json(root / "completion/business_result.json", {
        "status": "complete", "factor_revision": manifest["revision"],
        "evaluation_revision": evaluation_revision, "report_revision": revision,
        "stages_seconds": stages, "evaluation_reused": reports_only,
        "day_count": len(manifest["dates"]), "label": label["label"]})
    print("stage=report_notebooks status=complete", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-root", required=True)
    p.add_argument("--revision", required=True)
    p.add_argument("--reports-only", action="store_true")
    complete(**vars(p.parse_args()))
