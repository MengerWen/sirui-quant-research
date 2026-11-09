"""Extract missing SSE340 full-market daily L1/L20 from signed predictions and labels."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
from types import SimpleNamespace

import _bootstrap
import numpy as np
import pyarrow as pa

import report_szse344_d19 as report
import sse340_sources as sources
from recompute_szse344_absolute_returns import block_from_labels
from sse340_evaluation import bind, portfolio_day
from algobench.ml.szse344_evaluation import accumulator, metrics


REGISTRY = Path(__file__).resolve().parents[1] / "reports/2026-11/2026-11-09-model-sse340-baseline-registration.json"
COVERAGE = {"development": "oof", "seen": "test_seen", "unseen": "test_unseen"}
QUANTILES = {"L1": .01, "L5": .05, "L20": .20}
LABEL_COLUMNS = (
    "date", "code", "horizon", "selection_eligible", "raw_return", "short_return", "mid_return",
    "no_long", "no_short", "new_listing", "delisting",
)
READ_OOF = bind(report.read_oof, w5=SimpleNamespace(v4=SimpleNamespace(sources=sources)))


def ensemble_oof(records, pool):
    first = sources.read_frame(records[0])
    keys = first[["date", "code"]]
    expected = pa.Table.from_pandas(keys, preserve_index=False)
    scores = first["score"].to_numpy()
    if scores.dtype != np.float32 or not np.isfinite(scores).all():
        raise ValueError("Invalid first OOF prediction")
    remaining = [dict(prediction=record, prediction_rows=len(keys)) for record in records[1:]]
    others = pool.map(lambda receipt: READ_OOF(receipt, expected), remaining)
    return keys.assign(ensemble=np.mean([scores, *others], axis=0, dtype=np.float64))


def evaluate_series(predictions, labels, horizon, stage, registry, pool):
    if predictions.duplicated(["date", "code"]).any() or not np.isfinite(predictions["ensemble"]).all():
        raise ValueError("Invalid signed prediction keys or scores")
    groups = list(predictions.groupby("date", sort=False))
    coverage = registry["coverage"][COVERAGE[stage]]
    expected_days = [day for day in labels if coverage["start"] <= day <= coverage["end"]]
    if [day for day, _ in groups] != expected_days or len(groups) != coverage["days"]:
        raise ValueError(f"Signed calendar differs: {stage}/{horizon}")

    def evaluate(group):
        day, scores = group
        record = labels[day]["artifacts"][horizon]
        frame = sources.read_frame(record, columns=LABEL_COLUMNS)
        block = block_from_labels(frame, scores[["date", "code"]], day, horizon)
        kwargs = dict(short_return=block.short_return, mid_return=block.mid_return)
        return day, {
            name: portfolio_day(scores["ensemble"], block.raw_return, block.no_long, block.no_short, q=q, **kwargs)["L"]
            for name, q in QUANTILES.items()
        }

    values = list(pool.map(evaluate, groups))
    (registered,) = [row for row in registry["ensemble_results"] if (row["stage"], row["horizon"]) == (stage, horizon)]
    result = {}
    for name, q in QUANTILES.items():
        daily = [[day, returns[name]] for day, returns in values]
        observed = metrics(accumulator([value for _, value in daily]))
        (reference,) = [m for m in registered["metrics"] if (m["subset"], m["strategy"], m["q"]) == ("all", "L", q)]
        if observed["days"] != len(daily) or any(
            not math.isclose(observed[key], reference[key], rel_tol=0, abs_tol=1e-9)
            for key in ("mean_bp", "sharpe", "t")
        ):
            raise ValueError(f"Signed return statistics differ: {stage}/{horizon}/{name}")
        result[f"{stage}/{horizon}/{name}"] = daily
    return result


def main():
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    objects = registry["objects"]
    (collection,) = [record for record in objects if record["kind"] == "label_collection"]
    receipt = sources.read_json(collection["path"], collection["sha256"])
    labels = {row["date"]: row for row in receipt["days"]}
    if registry["baseline_id"] != "sse340-baseline-v1" or not receipt["complete"] or len(labels) != 683:
        raise ValueError("Invalid signed SSE340 baseline or labels")

    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    result = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for horizon in ("morning", "close"):
            oof = [r for r in objects if r["kind"] == "oof_prediction" and r["horizon"] == horizon]
            if len(oof) != 25 or len({r["id"] for r in oof}) != 25:
                raise ValueError("Expected all 25 signed OOF predictions")
            result.update(evaluate_series(ensemble_oof(oof, pool), labels, horizon, "development", registry, pool))
            for stage in ("seen", "unseen"):
                (test,) = [r for r in objects if r["kind"] == "test_prediction" and (r["horizon"], r["id"]) == (horizon, stage)]
                predictions = sources.read_frame(test, columns=["date", "code", "ensemble"])
                if predictions["ensemble"].dtype != np.float64:
                    raise ValueError("Invalid signed test ensemble precision")
                result.update(evaluate_series(predictions, labels, horizon, stage, registry, pool))

    print(json.dumps(result, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
