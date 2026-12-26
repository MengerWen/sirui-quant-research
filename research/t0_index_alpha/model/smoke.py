"""固定种子合成探针。无外部数据入口。"""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from algobench.ml.artifacts import atomic_write_bytes, sha256_file

from research.t0_modular import contracts, m2_pure_prediction
from research.t0_modular.contracts import MINUTE_NS, BoardId
from research.t0_wave3_synth import split_regime_lgbm
from research.t0_wave4_joint_oof import decay_curve_engine

from . import comparison
from .comparison import CLOCK, KEY, OPEN_NS, align_frozen, compare_fold


def sample(board=BoardId.SZSE_MAIN, side="buy", morning=True):
    days = pd.bdate_range("2024-01-02", "2024-06-28").strftime("%Y-%m-%d").tolist()[-117:]
    days += pd.bdate_range("2024-07-01", periods=4).strftime("%Y-%m-%d").tolist()
    n = 10
    rng = np.random.default_rng(429 + int(board))
    x, y = rng.normal(size=(2, len(days) * n))
    sigma = 12 + rng.random(len(x)) * 10
    sign = 1 if side == "buy" else -1
    t = OPEN_NS if morning else np.tile([610, 875], len(x) // 2) * MINUTE_NS
    start = [600000, 688000, 0, 300000][board]
    frame = pd.DataFrame(
        {
            "date": np.repeat(days, n),
            "code": np.tile([f"{start + i:06d}" for i in range(n)], len(days)),
            "exchange": board.exchange,
            "board": int(board),
            "decision_ns": t,
            "side": side,
            "event_id": "open" if morning else "intraday",
            "source_received_ns": t - 2,
            "feature_available_ns": t - 1,
            "sigma_bp": sigma,
            "x_flow": x,
            "x_depth": y,
            "absolute_bp": sigma * sign * (x + y * y),
            "relative_bp": sigma * sign * (x * y - y),
            "mature_date": np.repeat(days, n),
        }
    )
    return days, frame


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _hash(frame):
    return sha256(pd.util.hash_pandas_object(frame, index=False).values.tobytes()).hexdigest()


def _stage(morning):
    samples = []
    for board in BoardId:
        for side in ("buy", "sell"):
            days, part = sample(board, side, morning)
            samples.append(part)
    panel = pd.concat(samples, ignore_index=True)
    panel.loc[1170, "sigma_bp"] = np.nan
    panel.loc[869, "mature_date"] = days[87]
    panel.loc[1169, "mature_date"] = days[117]
    predictions, audits = compare_fold(days, 0, panel, ["x_flow", "x_depth"], source_sha256=_hash(panel))
    base = predictions.loc[
        predictions.model_id.eq("R_absolute_bp")
        & predictions.exchange.eq("XSHE")
        & predictions.side.eq("buy"),
        KEY + CLOCK + ["fold", "test_start"],
    ]
    proof = None
    if morning:
        proof = pd.concat(
            [
                base.assign(
                    model_id=arm,
                    score=np.arange(len(base), dtype=float),
                    mature_max=days[116],
                    source_sha256=_hash(base),
                )
                for arm in ("B", "D")
            ]
        )
        proof = proof.iloc[1:]
    refs, coverage = align_frozen(predictions, verified=proof)
    return {
        "folds": audits,
        "coverage": coverage,
        "per_arm": predictions.groupby(["model_id", "status"]).size().unstack(fill_value=0).to_dict(),
        "predictions_sha256": _hash(predictions),
        "frozen_sha256": _hash(refs),
    }


def run(directory):
    """仅发布合成验证摘要。中断后复用完整阶段，损坏或身份变化即停。"""
    identity = {
        "synthetic": True,
        "spec": "w1.1",
        "trial_count_ledger": 20,
        "bh_fdr_screening_ledger": 471,
        "new_trials": 0,
        "versions": [sys.version, lgb.__version__, np.__version__, pd.__version__],
        "code": [
            sha256_file(Path(p))
            for p in (
                __file__,
                comparison.__file__,
                contracts.__file__,
                m2_pure_prediction.__file__,
                decay_curve_engine.__file__,
                split_regime_lgbm.__file__,
            )
        ],
    }
    results, reused = {}, []
    for stage in ("morning", "intraday"):
        path = directory / (stage + ".json")
        if path.exists():
            reused.append(stage)
        else:
            payload = {"identity": identity, "stage": stage, "result": _stage(stage == "morning")}
            atomic_write_bytes(
                path, _json({"payload": payload, "sha256": sha256(_json(payload)).hexdigest()})
            )
        record = json.loads(path.read_bytes())
        payload = record["payload"]
        if (
            payload["identity"] != identity
            or payload["stage"] != stage
            or sha256(_json(payload)).hexdigest() != record["sha256"]
        ):
            raise ValueError("回执来源或内容不符")
        results[stage] = payload["result"]
    return {"completed": list(results), "results": results, "reused": reused}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="同折模型合成验证")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = run(args.output)
    print(
        json.dumps(
            {
                "reused": report["reused"],
                "coverage": {k: v["coverage"] for k, v in report["results"].items()},
            }
        )
    )
