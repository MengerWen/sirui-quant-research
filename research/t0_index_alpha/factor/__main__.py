"""单日因子入口，单写者在回读成功后发布签收标记。"""
import argparse
import json
import os
from pathlib import Path

import pandas as pd

from research.t0_eval_fixture.dev_catalog import file_sha256
from research.t0_eval_fixture.execution import dev
from research.t0_eval_fixture.wave2_c_bridge_exporter import _write_json_atomic

from .sources import FACTORS, features, read_day


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--machine", required=True)
    parser.add_argument("--day", required=True, type=dev)
    parser.add_argument("--previous-day", required=True)
    parser.add_argument("--step-ns", required=True, type=int)
    args = parser.parse_args(argv)
    source = args.root.resolve() / args.day
    dest = args.out.resolve() / args.day
    manifest = dest / "receipt.json"
    output = dest / "factors.parquet"
    tables, inputs = {}, {}
    for name in ("intents", "book", "etf"):
        path = source / f"{name}.parquet"
        frame = read_day(args.root, args.day, name)
        tables[name] = frame
        item = dict(path=str(path), sha256=file_sha256(path), rows=len(frame),
                    exchanges=sorted(frame.exchange.dropna().unique().tolist()))
        if name != "intents":
            item.update(covered=int(frame.covered.eq(True).sum()),
                        independent_r=int(frame.independent_r.eq(True).sum()),
                        equal_clock=int(frame.event_ns.eq(frame.source_received_ns).sum()))
        inputs[name] = item
    config = dict(day=args.day, machine=args.machine, previous_day=args.previous_day,
                  step_ns=args.step_ns, inputs=inputs,
                  kernel_sha=file_sha256(Path(__file__).with_name("sources.py")))
    if manifest.exists():
        doc = json.loads(manifest.read_text(encoding="utf-8"))
        if doc["config"] != config or file_sha256(output) != doc["sha256"]:
            raise ValueError("已签收配置或输出不一致")
    else:
        result = features(**tables, previous_day=args.previous_day, step_ns=args.step_ns)
        dest.mkdir(parents=True, exist_ok=True)
        tmp = dest / ".factors.tmp"
        result.to_parquet(tmp, index=False)
        pd.testing.assert_frame_equal(result, pd.read_parquet(tmp), check_exact=True)
        os.replace(tmp, output)
        doc = dict(config=config, rows=len(result), sha256=file_sha256(output),
                   available={k: int(result[k].notna().sum()) for k in FACTORS})
        _write_json_atomic(manifest, doc)
        if json.loads(manifest.read_text(encoding="utf-8")) != doc:
            raise IOError("签收回读失败")
    print(json.dumps({k: doc[k] for k in ("rows", "available", "sha256")}))


if __name__ == "__main__":
    main()
