"""Offline-only delayed-label contract check and synthetic production-kernel gate."""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

import lightgbm
import numpy as np
import pandas as pd

from . import delay_targets as dt
from . import run_folds
from .cost_bridge import immutable
from .shards import require

FEATURES = [f"x_fixture_{i}" for i in range(344)]


def file_hash(p):
    return sha256(Path(p).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def preflight():
    reg = dt.registration()
    from exec import relay_probe as rp

    pins = {}
    for f, h in reg["exec_files"].items():
        mod = sys.modules["exec." + f[:-3]]
        require(file_hash(mod.__file__) == h, "exec dependency")
        pins["exec/" + f] = h
    for mod in (
        dt,
        sys.modules[__name__],
        dt.cmp,
        dt.prior_limits,
        dt.sealed_import,
        run_folds,
        run_folds.shards,
        run_folds.contracts,
        run_folds.m2_pure_prediction,
        run_folds.split_regime_lgbm,
        run_folds.decay_curve_engine,
        sys.modules[immutable.__module__],
    ):
        pins[Path(mod.__file__).name] = file_hash(mod.__file__)
    return rp, {
        "version": reg["version"],
        "trial_sha256": dt.PIN,
        "code": pins,
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "lightgbm": lightgbm.__version__,
        "axis": reg["calendar_sha"],
        "folds": len(reg["windows"]),
        "gate": reg["gate_days"],
        "business_ready": False,
        "queries": 0,
        "missing": [
            "ex_ante_roster_sigma_and_per_source_receipts",
            "new_prediction_completion_and_rank",
            "independent_pre_order_limits",
            "complete_shifted_dual_clock_ladders",
            "mature_labels",
            "sellable_inventory",
        ],
    }


def receipt(day, code, buy, price):
    t = dt.OPEN if buy else dt.EXIT
    sign = 1 if buy else -1
    ladder = [[price + sign * j, 40] for j in range(10)]
    book = {"reason": "ok", "e": t + dt.NS, "r": t + 3 * dt.NS}
    book["ask" if buy else "bid"] = ladder
    return {
        "date": day,
        "code": code,
        "side": "buy" if buy else "sell",
        "decision_ns": t,
        "limit_ready_ns": t - 1,
        "limit_fen": price + sign * 4,
        "complete": True,
        "independent_receive": True,
        "frames": [book],
    }


def example(day, code, offset=6):
    return {
        "entry": receipt(day, code, True, 1000),
        "exit": receipt(day, code, False, 1000 + offset),
        "mature_date": day,
        "mature_ns": dt.EXIT + 7 * dt.NS,
    }


class Fixture:
    def __init__(self):
        self.days = dt.registration()["calendar"]
        self.codes = [
            str(start + i).zfill(6) for start in [0, 300000] for i in range(1, 7)
        ]
        self.loaded = set()
        self.target_days = set()

    def inputs(self, day):
        require(day not in self.loaded, "duplicate input")
        self.loaded.add(day)
        index = self.days.index(day)
        rng = np.random.default_rng(33000 + index)
        x = pd.DataFrame(
            rng.standard_normal((len(self.codes), 344), dtype=np.float32),
            columns=FEATURES,
        )
        x["date"] = day
        x["code"] = self.codes
        x["board"] = [2] * 6 + [3] * 6
        x["sigma_bp"] = np.arange(len(x)) + 15.0
        for k, t in zip(
            dt.CLOCKS,
            [dt.DECISION - 1, dt.DECISION, dt.DECISION + 500000000, dt.OPEN - 1],
        ):
            x[k] = t
        return x

    def labels(self, day):
        require(
            day in self.loaded and day not in self.target_days and day < self.days[117],
            "held out",
        )
        self.target_days.add(day)
        index = self.days.index(day)
        labels = {
            c: example(day, c, (i + index) % 19 - 7) for i, c in enumerate(self.codes)
        }
        if index in (86, 116):
            labels[self.codes[0]]["mature_date"] = self.days[index + 1]
        if index == 0:
            labels[self.codes[1]]["entry"]["frames"] = []
            labels[self.codes[2]]["entry"]["limit_fen"] = 990
            labels[self.codes[3]]["exit"]["limit_fen"] = 1200
        return labels


def gate(root, rp, meta, verify=False):
    plan = immutable(root / "plan.json", meta, verify)
    final = root / "gate.json"
    if final.exists() or verify:
        doc = json.loads(final.read_bytes())
        require(
            doc["plan"] == plan
            and file_hash(root / "events.json") == doc["events_sha256"]
            and file_hash(root / "audit.json") == doc["audit_sha256"],
            "checkpoint",
        )
        return immutable(final, doc, True)
    sample = Fixture()
    events, audit = dt.fit_pair(
        rp, 0, 121, FEATURES, sample.inputs, sample.labels, plan
    )
    require(
        len(sample.loaded) == 121
        and len(sample.target_days) == 117
        and len(events) == 288
        and events.diagnostic_score_bp.notna().all()
        and events.score_bp.isna().all()
        and not events.usable.any()
        and len(audit["boards"]) == 2,
        "coverage",
    )
    for board in audit["boards"]:
        require(
            board["rounds"] == 60
            and board["alpha"] == 40
            and board["tree_weight"] == 0.5
            and board["params"]["max_bin"] == 63
            and board["params"]["num_threads"] == 16,
            "settings",
        )
    rows = json.loads(events.to_json(orient="records", double_precision=15))
    eh = immutable(root / "events.json", rows)
    ah = immutable(root / "audit.json", audit)
    return immutable(
        final,
        {
            "plan": plan,
            "events_sha256": eh,
            "audit_sha256": ah,
            "synthetic": True,
            "trading_eligible": False,
            "inputs": len(sample.loaded),
            "label_days": len(sample.target_days),
            "test_days": len(audit["held_out"]),
            "scores": len(events),
            "usable": 0,
            "boards": [
                {
                    "board": x["board"],
                    "core": x["core"]["n"],
                    "calibration": x["val"]["n"],
                    "purged": x["core"]["purged"] + x["val"]["purged"],
                }
                for x in audit["boards"]
            ],
        },
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["preflight", "synthetic", "verify"])
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--pin")
    parser.add_argument(
        "--collection",
        type=Path,
        help="Check only a pinned W19 collection manifest, without opening any daily object.",
    )
    args = parser.parse_args()
    rp, meta = preflight()
    if args.collection is not None:
        require(
            args.mode == "preflight"
            and args.collection.is_file()
            and args.collection.stat().st_size < 16 * 1024**2,
            "manifest only",
        )
        dt.feature_names(args.collection.read_bytes())
        print(
            json.dumps(
                {
                    "verified_collection": dt.registration()["collection"],
                    "business_ready": False,
                }
            )
        )
        return
    if args.mode == "preflight":
        digest = immutable(args.root / "plan.json", meta)
    else:
        f = args.root / "gate.json"
        if args.mode == "verify" or f.exists():
            require(args.pin and args.pin == file_hash(f), "external gate pin required")
        else:
            require(
                args.pin and args.pin == file_hash(args.root / "plan.json"),
                "external plan pin required",
            )
        digest = gate(args.root, rp, meta, args.mode == "verify")
    print(json.dumps({"sha256": digest, "mode": args.mode, "business_ready": False}))


if __name__ == "__main__":
    main()
