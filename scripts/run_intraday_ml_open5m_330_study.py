"""Run the whole 330-factor study as one continuous state machine.

    inputs -> development -> development_validation -> winner_selection
           -> final_refit -> frozen_test_prediction -> test_evaluation
           -> review -> final_validation

Every candidate finishes Development.  Inside each of the 133 method
configurations the best tree and round are chosen on the concatenated
Development OOF Sharpe, every selected result is refit once on the full
Development range, and the frozen models are scored across Test in a single
pass.  Each stage runs only after the
previous one passed, and the run does not stop between Development and Test to
wait for a human.  On resume, a stage is skipped only when its own validator
already passed against the same four identities.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _open5m_330_common import (  # noqa: E402
    add_common_arguments,
    load_study,
    read_json,
    write_json,
)

STAGES = (
    "inputs",
    "development",
    "development_validation",
    "strategy_selection",
    "final_refit",
    "frozen_test_prediction",
    "test_evaluation",
    "review",
    "final_validation",
)
SCRIPTS = Path(__file__).resolve().parent


def _run(command: list[str], *, log: Path) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"\n$ {' '.join(command)}\n")
        handle.flush()
        return subprocess.call(command, stdout=handle, stderr=subprocess.STDOUT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--progress", type=Path, required=True)
    parser.add_argument("--limit-candidates", type=int, default=None)
    parser.add_argument("--limit-results", type=int, default=None)
    parser.add_argument("--limit-trees", type=int, default=None)
    parser.add_argument("--group-id", action="append", default=None)
    parser.add_argument("--strategy-result-id", action="append",
                        default=None)
    parser.add_argument("--peak-task-gib", type=float, default=28.0)
    args = parser.parse_args(argv)

    study = load_study(args)
    identities = study["identities"]
    development_output = args.output / "development"
    final_refit_output = args.output / "final_refit"
    test_output = args.output / "test"
    state = {
        "schema_version": "open5m_330_study_progress_v1",
        "stages": {name: "pending" for name in STAGES},
        **identities,
        "started_at": time.time(),
    }
    write_json(args.progress, state)

    def advance(name: str, status: str, **extra) -> None:
        state["stages"][name] = status
        state["updated_at"] = time.time()
        state.update(extra)
        write_json(args.progress, state)

    common = [
        "--config", str(args.config), "--inputs", str(args.inputs),
        "--hot-root", str(args.hot_root), "--labels-root", str(args.labels_root),
        "--run-root", str(args.run_root), "--topology", args.topology,
        "--cache-budget-gib", str(args.cache_budget_gib),
    ]
    limit = (
        ["--limit-candidates", str(args.limit_candidates)]
        if args.limit_candidates else []
    )
    result_limit = (
        ["--limit-results", str(args.limit_results)] if args.limit_results else []
    )
    for identifier in args.strategy_result_id or ():
        result_limit += ["--strategy-result-id", identifier]
    if args.limit_trees:
        limit += ["--limit-trees", str(args.limit_trees)]
    for identifier in args.group_id or ():
        limit += ["--group-id", identifier]
    advance("inputs", "complete", input_hash=identities["input_hash"])

    code = _run(
        [sys.executable, str(SCRIPTS / "run_intraday_ml_open5m_330_development.py"),
         *common, "--output", str(development_output),
         "--peak-task-gib", str(args.peak_task_gib), *limit],
        log=args.run_root / "development.log",
    )
    development = read_json(development_output / "development_result.json")
    advance(
        "development", "complete" if code == 0 else "failed",
        development_result=development["completed_task_count"],
    )
    if code != 0:
        return _finish(args, state, 1)
    advance(
        "development_validation",
        "complete" if development["correctness_passed"] else "failed",
    )
    if not development["correctness_passed"]:
        return _finish(args, state, 1)

    code = _run(
        [sys.executable, str(SCRIPTS / "build_intraday_ml_open5m_330_review.py"),
         *common, "--output", str(args.output),
         "--development-output", str(development_output), "--stage", "selection",
         *result_limit],
        log=args.run_root / "selection.log",
    )
    advance("strategy_selection", "complete" if code == 0 else "failed")
    if code != 0:
        return _finish(args, state, 1)
    receipt = read_json(development_output / "development_selection.json")
    state["strategy_result_count"] = receipt.get("strategy_result_count")
    state["model_count"] = receipt.get("model_count")

    code = _run(
        [sys.executable,
         str(SCRIPTS / "run_intraday_ml_open5m_330_final_refit.py"),
         *common, "--output", str(final_refit_output),
         "--development-output", str(development_output)],
        log=args.run_root / "final_refit.log",
    )
    advance("final_refit", "complete" if code == 0 else "failed")
    if code != 0:
        return _finish(args, state, 1)

    code = _run(
        [sys.executable, str(SCRIPTS / "run_intraday_ml_open5m_330_test.py"),
         *common, "--output", str(test_output),
         "--development-output", str(development_output),
         "--final-refit-output", str(final_refit_output)],
        log=args.run_root / "test.log",
    )
    advance("frozen_test_prediction", "complete" if code == 0 else "failed")
    if code != 0:
        return _finish(args, state, 1)
    test_result = read_json(test_output / "test_result.json")
    advance(
        "test_evaluation",
        "complete" if test_result["correctness_passed"] else "failed",
    )
    if not test_result["correctness_passed"]:
        return _finish(args, state, 1)

    code = _run(
        [sys.executable, str(SCRIPTS / "build_intraday_ml_open5m_330_review.py"),
         *common, "--output", str(args.output),
         "--development-output", str(development_output),
         "--test-output", str(test_output),
         "--final-refit-output", str(final_refit_output),
         "--stage", "review", *result_limit],
        log=args.run_root / "review.log",
    )
    advance("review", "complete" if code == 0 else "failed")
    if code != 0:
        return _finish(args, state, 1)

    code = _run(
        [sys.executable, str(SCRIPTS / "validate_intraday_ml_open5m_330_study.py"),
         *common, "--output", str(args.output),
         "--development-output", str(development_output),
         "--final-refit-output", str(final_refit_output),
         "--test-output", str(test_output), *result_limit],
        log=args.run_root / "final_validation.log",
    )
    advance("final_validation", "complete" if code == 0 else "failed")
    return _finish(args, state, code)


def _finish(args, state: dict, code: int) -> int:
    state["exit_code"] = int(code)
    state["finished_at"] = time.time()
    write_json(args.progress, state)
    print(json.dumps({
        "stages": state["stages"], "exit_code": int(code),
        "output": str(args.output),
    }, ensure_ascii=False, indent=2))
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
