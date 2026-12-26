"""Guarded engineering replay on wangly. The entry point accepts no trading dates."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa

from .ledger import DAYS, FILES, decode, reconcile, require, sha
from .sources import ARCHIVE, END, IM, PINS, Reader, intervals, pool

HISTORY = "305adb2654cceff868eed57108dac061fd320843"
ROOT = Path("/tmp/wangly-t0ia-base")
DECISION = (9 * 60 + 35) * 60 * 10**9


def adapt(frame, model, pin):
    require(model in ("B0", "D4b") and set(frame.date) == set(DAYS), "model/calendar")
    require(
        not frame.duplicated(["date", "code"]).any()
        and frame.code.str.fullmatch(r"[03][0-9]{5}").all()
        and np.isfinite(frame.score.dropna()).all(),
        "prediction keys",
    )
    return frame.assign(
        exchange="XSHE",
        decision_ns=DECISION,
        model_id=model,
        event_id="morning",
        side="buy",
        source_sha256=pin,
        source_received_ns=None,
        feature_available_ns=None,
        fold=None,
        label_mature_ns=None,
        tradable=False,
        rejection=np.where(
            frame.score.isna(), "missing_score", "unverified_clock_and_fold"
        ),
    )


def select(frame, basket, day, binary):
    group = frame.loc[frame.date.eq(day)]
    require(
        len(group)
        and group.decision_ns.eq(DECISION).all()
        and group.event_id.eq("morning").all()
        and not group.tradable.any(),
        "wrong slot",
    )
    stock = basket.loc[basket.date.eq(day)]
    merged = stock.merge(group, on=["code", "date"], how="left", validate="one_to_one")
    ok = merged.prev_close.gt(0) & merged.score.notna()
    candidates = merged.loc[ok].sort_values("code").reset_index(drop=True)
    ref = candidates.sort_values(
        ["score", "code"], ascending=[False, True]
    ).index.tolist()
    n = len(ref)
    head, total = (2 * n + 99) // 100, (5 * n + 99) // 100
    data = candidates[["weight", "prev_close", "score"]].to_csv(
        sep=" ", index=False, header=False, float_format="%.17g"
    )
    result = subprocess.check_output([binary], input=data, text=True, timeout=10)
    require(
        n and list(map(int, result.split())) == [n, head, *ref[:total]], "native order"
    )
    ordered = candidates.loc[ref[:total], "code"].tolist()
    return {
        "rows": len(group),
        "finite": int(group.score.notna().sum()),
        "members": len(stock),
        "eligible": n,
        "excluded": len(stock) - n,
        "head": head,
        "total": total,
        "order_sha256": sha("\n".join(ordered).encode()),
    }


def publish(path, evidence):
    data = (
        json.dumps(evidence, sort_keys=True, allow_nan=False, indent=2).encode() + b"\n"
    )
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(stream.name, path)
    except FileExistsError:
        require(path.read_bytes() == data, "existing receipt mismatch")
    finally:
        os.unlink(stream.name)
    require(path.read_bytes() == data, "receipt readback")


def main():
    start = time.monotonic()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    run = Path(sys.argv[1]).resolve(strict=True)
    require(run.parent == ROOT and Path.cwd().resolve() == ROOT / "repo", "task path")
    history = ROOT / "history"
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(
        subprocess.check_output(
            ["git", "-C", history, "rev-parse", "HEAD"], text=True
        ).strip()
        == HISTORY,
        "producer",
    )
    binary = Path((run / "ready").read_text().strip()).resolve(strict=True)
    require(binary.parent.parent == ROOT and binary.name == "rank", "rank path")
    sys.path.insert(0, str(history / "因子/algobench/native/d5_twoway_ledger"))
    from prepare_scores import native

    from scripts.storage_lifecycle_cli import NativeS3

    ledger = decode(json.loads((ROOT / "packet.json").read_bytes()))
    reader = Reader(NativeS3("wangly"))
    doc = json.loads(
        reader.signed(ARCHIVE + "validation.json", PINS["validation.json"])
    )
    require(
        {r["channel"]: r["sha256"] for r in doc}["morning"]
        == PINS["morning-d4b-d-aware.parquet"],
        "D4b validation",
    )
    _, _, im = reader.footer(IM)
    require(
        im.num_row_groups == 1 and next(intervals(im))[1] > END, "recheck IM source"
    )
    predictions = {}
    for model, name in zip(("B0", "D4b"), list(PINS)[:2], strict=True):
        frame = adapt(reader.scores(name), model, PINS[name])
        native(frame, DAYS, frame.code.unique(), venue="XSHE", channel="morning")
        predictions[model] = frame
    a, b = predictions.values()
    require(
        a[["date", "code"]].equals(b[["date", "code"]])
        and a.score.isna().equals(b.score.isna()),
        "frozen mask",
    )
    print("predictions checked", time.monotonic() - start, flush=True)
    basket = pool(reader.daily(), reader.roster())
    gate = {}
    for day in DAYS:
        gate[day] = {m: select(f, basket, day, binary) for m, f in predictions.items()}
    proof = reconcile(ledger, {day: gate[day]["D4b"]["total"] for day in DAYS})
    evidence = {
        "revision": revision,
        "history": HISTORY,
        "rank_sha256": sha(binary.read_bytes()),
        "python": sys.executable,
        "pandas": pd.__version__,
        "arrow": pa.__version__,
        "host": "wangly",
        "sources": reader.sources,
        "account_inputs": FILES,
        "day_checks": gate,
        "account_proofs": proof,
        "accounts": ["c3_on", "c3_off", "eq2", "E", "F"],
        "continuous": list(DAYS[:3]),
        "restart": DAYS[3],
        "decision_ns": DECISION,
        "exchange": "XSHE",
        "basis": "each_prior_nav",
        "weight": "SZ active CSI2000 equal",
        "clock": "R and feature availability absent",
        "im": "mixed group footer only",
        "new_trials": 0,
        "tradable": False,
        "independent_fill_replay": False,
        "scope": "H: daily reconciliation",
    }
    publish(run / "evidence.json", evidence)
    print(
        "complete", sha((run / "evidence.json").read_bytes()), time.monotonic() - start
    )


if __name__ == "__main__":
    main()
