"""Locate retained channel gaps by their observed neighbours, without typing them."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
sys.path.insert(0, str(Path(__file__).parent))
from algobench.sse_channel_sequence import ChannelSequenceIndex
from collect_inputs import load, sha, write


def gap_summary(events, observed, day):
    events = events.sort_values("seq").set_index("seq")
    assert np.array_equal(events.index.to_numpy(np.int64), observed)
    lengths = np.diff(observed) - 1
    select = lengths > 0
    left = events.loc[observed[:-1][select]]
    right = events.loc[observed[1:][select]]
    missing = lengths[select]
    lo = pd.Timestamp(day + " 09:30:00")
    lt = pd.to_datetime(left.data_time).to_numpy()
    rt = pd.to_datetime(right.data_time).to_numpy()
    lower = np.datetime64(lo)
    labels = np.select([(lt < lower) & (rt < lower),
                        (lt < lower) & (rt >= lower),
                        (lt >= lower) & (rt >= lower)],
                       ["preopen", "cross_open", "window"],
                       default="backward_to_preopen")
    def counts(values):
        return {str(k): int(v) for k, v in pd.Series(values).value_counts().items()}
    return dict(
        native_min=int(observed[0]), native_max=int(observed[-1]),
        positions_before_first_observed=int(observed[0]) - 1,
        missing_positions=int(missing.sum()), missing_runs=len(missing),
        gap_length_counts=counts(missing),
        missing_positions_by_bracket={k: int(missing[labels == k].sum())
                                      for k in sorted(set(labels))},
        backward_time_brackets=int((rt < lt).sum()),
        same_security_brackets=int((left.code.to_numpy() == right.code.to_numpy()).sum()),
        left_unique_securities=int(left.code.nunique()),
        right_unique_securities=int(right.code.nunique()),
        left_time_counts=counts(pd.to_datetime(left.data_time).dt.strftime("%H:%M:%S.%f")),
        right_time_counts=counts(pd.to_datetime(right.data_time).dt.strftime("%H:%M:%S.%f")),
        table_pairs=counts(left.table.to_numpy() + "->" + right.table.to_numpy()),
    )


def audit(raw, diagnostic_root, output):
    diagnostic = json.loads((diagnostic_root / "diagnostic.json").read_text())
    frames = [load(raw, t)[["seq", "channel_no", "code", "data_time"]].assign(table=t)
              for t in ("order", "trade", "cancel")]
    events = pd.concat(frames, ignore_index=True).drop_duplicates()
    rows = []
    for channel in diagnostic["channels"]:
        ch = channel["channel_no"]
        path = diagnostic_root / f"channel-{ch}.npz"
        idx = ChannelSequenceIndex.load(path)
        row = gap_summary(events.loc[events.channel_no.eq(ch)], idx.observed, diagnostic["day"])
        assert row["missing_positions"] == channel["missing_positions"]
        rows.append(dict(channel_no=ch, securities=channel["securities"], **row))
    write(output, dict(day=diagnostic["day"], channels=rows,
        diagnostic_sha256=sha(diagnostic_root / "diagnostic.json"),
        source_receipt_sha256=sha(raw / "receipt.json"), scientific_sha256=sha(Path(__file__)),
        query_count=0, message_types_of_gaps="not observed; neighbour patterns cannot identify S"))
    print(json.dumps(dict(day=diagnostic["day"], channels=[
        {k: v for k, v in row.items() if not k.endswith("time_counts")} for row in rows])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--diagnostic-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    audit(args.raw, args.diagnostic_root, args.output)
