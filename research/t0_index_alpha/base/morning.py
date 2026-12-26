"""Validate externally signed, daily XSHE replay evidence for the 09:35:05 decision."""

import argparse
import json
import re
import struct
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DEV_MIN_DATE,
    DevSealedCatalog,
    validate_iso_date,
)
from research.t0_modular.contracts import OPENING_ANCHOR_SLOT_V5_NS as D
from research.t0_modular.tools import run_wangly_track_a_screen as track
from research.t0_wave4_joint_oof.feature_mount import (
    filter_szse344_collection_before_open,
)

from .gate import private_panel, publish
from .ledger import require, sha

NS = 10**9
OPEN, CUT, CLOSE = (m * 60 * NS for m in (570, 575, 690))
SCOPE = (
    Path(__file__).resolve().parents[3]
    / "因子/algobench/configs/open5m_corrected_344_scope_v3.json"
)
SCOPE_SHA = "38c48b6622141cabc50789062b1c2a5fbe2ae8e97419e9402021a7e79fa3edaa"
STREAMS = ("order", "trade", "cancel")
GROUPS = {
    "old": (*STREAMS, "quote_tick"),
    "cancel_buy": STREAMS,
    "cancel_sell": STREAMS,
    "depth": STREAMS,
}
LEG_FIELDS = [
    "requested",
    "arrival_ns",
    "event_ns",
    "received_ns",
    "shares",
    "cash_cents",
    "fee_1e7",
    "fill_ns",
    "ack_ns",
    "terminal_ack_ns",
    "reason",
]


def scope():
    data = SCOPE.read_bytes().replace(b"\r\n", b"\n")
    require(sha(data) == SCOPE_SHA, "scope digest")
    features = json.loads(data)["features"]
    columns = [f["model_column"] for f in features]
    groups = {
        g: [f["model_column"] for f in features if f["source"] == g] for g in GROUPS
    }
    return columns, groups


def audit_344():
    _, groups = scope()
    return {
        "schema": "xshe344.coverage.v1",
        "scope_sha256": SCOPE_SHA,
        "collection_sha256": track.SZSE344_COLL_SHA,
        "archive_proven_columns": [],
        "required": [
            "complete_event_range",
            "independent_receive",
            "available",
            "exact_replay",
        ],
        "groups": {
            g: {"columns": cols, "sources": GROUPS[g]} for g, cols in groups.items()
        },
    }


def local(root, rel):
    path = root / rel
    require(path.resolve() == path, "path redirection")
    return path


def pinned(root, name, digest):
    raw = local(root, name).read_bytes()
    require(sha(raw) == digest, "manifest digest")
    return raw


def _footer(stream, day, names):
    # A normal ParquetFile open may prefetch 64 KiB, including data pages.
    stream.seek(-8, 2)
    tail = stream.read(8)
    size, magic = struct.unpack("<I4s", tail)
    require(
        magic == b"PAR1" and 0 < size <= min(stream.tell() - 12, 16 << 20),
        "footer length",
    )
    stream.seek(-8 - size, 2)
    meta = pq.read_metadata(pa.BufferReader(b"PAR1" + stream.read(size) + tail))
    require(
        meta.num_rows and sorted(meta.schema.names) == sorted(names), "daily schema"
    )
    for i in range(meta.num_row_groups):
        rg = meta.row_group(i)
        stats = rg.column(meta.schema.names.index("date")).statistics
        require(
            stats
            and stats.has_min_max
            and stats.null_count == 0
            and stats.min == stats.max == day,
            "physical partition",
        )


def daily(root, kind, day, digest, fields):
    require(DEV_MIN_DATE <= validate_iso_date(day) <= DEV_MAX_DATE, "Dev date")
    names = ["date", "code", *fields]
    with local(root, f"{kind}/{day}.parquet").open("rb", buffering=0) as stream:
        _footer(stream, day, names)
        stream.seek(0)
        raw = stream.read()
    require(sha(raw) == digest, "partition digest")
    t = DevSealedCatalog(max_date=DEV_MAX_DATE).read_parquet_bytes(
        raw, columns=names, partition_date=day, date_col="date", source_label=kind
    )
    for f in fields:
        if (
            f.endswith("_ns")
            or f in ("observations", "side")
            or (f.startswith("active_") and not f.endswith("_reason"))
        ):
            require(pa.types.is_int64(t.schema.field(f).type), "integer field " + f)
        if f.endswith("_complete"):
            require(pa.types.is_boolean(t.schema.field(f).type), "source completeness")
    x = t.to_pandas(
        use_threads=False,
        types_mapper=lambda typ: pd.Int64Dtype() if pa.types.is_int64(typ) else None,
    )
    require(
        x.pop("date").eq(day).all()
        and x.code.str.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}").fillna(False).all(),
        "XSHE keys",
    )
    return x.set_index("code", verify_integrity=True).sort_index()


def evidence(record, sources):
    if not record or record.get("independent_received_clock") is not True:
        return False
    pins = record.get("sources", {})
    return (
        set(pins) == set(sources)
        and len(set(pins.values())) == len(sources)
        and all(re.fullmatch("[0-9a-f]{64}", v) for v in pins.values())
    )


def replay(root, day, g, record, x, cols, shard_sha):
    """Validate per-source extrema covering all inputs, including initialization."""
    if (
        not evidence(record, GROUPS[g])
        or record.get("factor_day_sha256") != shard_sha
        or record.get("scope_sha256") != SCOPE_SHA
    ):
        return None
    fields = [
        s + "_" + k for s in GROUPS[g] for k in ("event_ns", "received_ns", "complete")
    ]
    z = daily(root, g, day, record["sha256"], [*fields, "computed_ns", *cols])
    require(z.index.isin(x.index).all(), "replay keys")
    z = z.reindex(x.index)
    a, b = (df[cols].to_numpy(dtype=float, na_value=np.nan) for df in (z, x))
    ok = (np.isfinite(a) & (a == b)).all(axis=1)
    events, clock = pd.DataFrame(index=x.index), pd.DataFrame(index=x.index)
    for s in GROUPS[g]:
        e, r, c = (z[s + "_" + k] for k in ("event_ns", "received_ns", "complete"))
        events[s] = e
        ok &= (
            (
                c
                & e.between(1 if s == "quote_tick" else OPEN, CUT - 1)
                & r.ge(e)
                & r.le(z.computed_ns)
                & z.computed_ns.le(D)
            )
            .fillna(False)
            .to_numpy(bool)
        )
        clock[s] = r
    result = pd.DataFrame(
        {
            "event_ns": events.max(axis=1).astype("Int64"),
            "received_ns": clock.max(axis=1).astype("Int64"),
            "computed_ns": z.computed_ns,
        }
    )
    result.loc[~ok, :] = pd.NA
    return result


def clocks(root, day, rec, factor, previous):
    columns, groups = scope()
    shard = factor["day_to_sha256"][day]
    roster = rec["roster"]
    u = daily(root, "roster", day, roster["sha256"], ["received_ns", "available_ns"])
    require(
        len(u) == roster["rows"]
        and roster.get("full_universe") is True
        and evidence(roster, ["security_master"])
        and (
            u.received_ns.gt(0)
            & u.available_ns.ge(u.received_ns)
            & u.available_ns.lt(OPEN)
        )
        .fillna(False)
        .all(),
        "independent premarket roster",
    )
    x = daily(root, "shards", day, shard, columns)
    require(
        len(x) == factor["day_to_rows"][day] and x.index.isin(u.index).all(),
        "roster coverage",
    )
    sigma = rec.get("sigma")
    base = u.copy()
    base["sigma_bp"] = np.nan
    base["available_ns"] = pd.Series(pd.NA, index=u.index, dtype="Int64")
    if evidence(sigma, ["prior_closes"]) and sigma.get("asof") == previous:
        v = daily(
            root,
            "sigma",
            day,
            sigma["sha256"],
            ["sigma_bp", "observations", "received_ns", "available_ns"],
        )
        require(v.index.isin(u.index).all(), "sigma keys")
        ok = (
            v.observations.gt(0)
            & np.isfinite(v.sigma_bp)
            & v.sigma_bp.gt(0)
            & v.received_ns.gt(0)
            & v.available_ns.ge(v.received_ns)
            & v.available_ns.lt(OPEN)
        )
        base["sigma_bp"] = v.sigma_bp.where(ok)
        base["available_ns"] = (
            pd.concat([u.available_ns, v.available_ns.where(ok)], axis=1)
            .max(axis=1)
            .astype("Int64")
            .where(base.sigma_bp.notna())
        )
        base["received_ns"] = (
            pd.concat([u.received_ns, v.received_ns], axis=1)
            .max(axis=1)
            .astype("Int64")
        )
    mask = base.rename(
        columns={
            "received_ns": "premarket_received_ns",
            "available_ns": "premarket_available_ns",
        }
    )
    received = [base.received_ns]
    counts = {}
    for g, cols in groups.items():
        proof = replay(root, day, g, rec.get(g), x, cols, shard)
        for k in ("event_ns", "received_ns", "computed_ns"):
            mask[g + "_" + k] = (
                pd.Series(pd.NA, index=u.index, dtype="Int64")
                if proof is None
                else proof[k]
            )
        received.append(mask[g + "_received_ns"])
        counts[g] = int(received[-1].notna().sum())
    valid = mask.notna().all(axis=1)
    clock = base[["sigma_bp"]].assign(decision_ns=D)
    clock["source_received_ns"] = (
        pd.concat(received, axis=1).max(axis=1).astype("Int64").where(valid)
    )
    clock["feature_available_ns"] = pd.Series(D, index=u.index, dtype="Int64").where(
        valid
    )
    return clock, mask, counts


def leg(z, decision, rate):
    r = z.received_ns
    return (
        z.requested.between(1, 10_000_000)
        & z.shares.eq(z.requested)
        & z.reason.eq("filled")
        & z.arrival_ns.eq(decision + 3 * NS)
        & r.ge(z.arrival_ns)
        & r.le(decision + 6 * NS)
        & r.lt(CLOSE)
        & z.event_ns.gt(decision)
        & z.event_ns.le(r)
        & z.fill_ns.eq(r)
        & z.ack_ns.ge(r + 50_000_000)
        & z.terminal_ack_ns.ge(z.ack_ns)
        & z.cash_cents.between(1, (2**63 - 1) // 100059)
        & z.fee_1e7.eq(z.cash_cents * rate)
    )


def labels(root, day, rec, roster, dates):
    require(
        evidence(rec, ["ten_level", "frozen_intents", "first_fresh_replay"]),
        "execution evidence",
    )
    mature, ns = rec["mature_date"], rec["mature_ns"]
    require(
        mature in dates
        and mature >= day
        and type(ns) is int
        and CLOSE <= ns < 86400 * NS,
        "label completion",
    )
    fields = [
        "decision_ns",
        "side",
        "exit_ns",
        *["active_" + p + "_" + f for p in ("open", "close") for f in LEG_FIELDS],
    ]
    z = daily(root, "fills", day, rec["sha256"], fields)
    require(
        z.index.isin(roster).all()
        and (z.decision_ns.eq(D) & z.side.eq(0)).fillna(False).all(),
        "buy intents",
    )
    y = pd.DataFrame(index=roster)
    y["status"] = "missing"
    y.loc[z.index, "status"] = "invalid"
    a, b = (
        z.filter(regex="^active_" + p + "_").rename(
            columns=lambda c, p=p: c.removeprefix("active_" + p + "_")
        )
        for p in ("open", "close")
    )
    y.loc[a.index[a.shares.eq(0).fillna(False)], "status"] = "unfilled"
    y.loc[
        a.index[
            (
                a.shares.gt(0) & (b.shares.ne(a.shares) | a.shares.ne(a.requested))
            ).fillna(False)
        ],
        "status",
    ] = "partial"
    no_quote = a.reason.isin(["no_quote", "no_fresh_book"]) | b.reason.isin(
        ["no_quote", "no_fresh_book"]
    )
    y.loc[z.index[no_quote], "status"] = "no_quote"
    ok = (
        leg(a, D, 9)
        & z.exit_ns.ge(a.terminal_ack_ns)
        & z.exit_ns.lt(CLOSE)
        & leg(b, z.exit_ns, 59)
        & b.shares.eq(a.shares)
        & b.terminal_ack_ns.le(ns)
    ).fillna(False)
    y["open_shares"] = a.shares
    y["close_shares"] = b.shares
    y.loc[z.index[ok], "status"] = "matched"
    y["label_start_ns"] = a.fill_ns.where(ok)
    y["label_end_ns"] = b.fill_ns.where(ok)
    # Cash already includes ladder impact. Convert 1e-7 yuan to cents exactly once.
    y["absolute_bp"] = (
        ((b.cash_cents - a.cash_cents) * 100000 - a.fee_1e7 - b.fee_1e7)
        / 100000
        / a.cash_cents.where(ok)
        * 10000
    ).astype(float)
    y["relative_bp"] = y.absolute_bp - y.groupby(
        y.index.str.startswith("30")
    ).absolute_bp.transform("mean")
    y["mature_date"] = mature
    y["mature_ns"] = ns
    return y


def partition(out, kind, day, frame):
    folder = local(out, kind)
    folder.mkdir(exist_ok=True)
    path = local(folder, day + ".parquet")
    return private_panel(path, frame.reset_index().assign(date=day))["sha256"]


def compile_days(root, pin, out, first, last, history_before):
    """Only open historical execution receipts. history_before is exclusive."""
    root = Path(root).resolve(strict=True)
    doc = json.loads(pinned(root, "inputs.json", pin))
    raw = pinned(root, "collection.json", track.SZSE344_COLL_SHA)
    factor, audit = filter_szse344_collection_before_open(raw)
    original = json.loads(raw)
    factor["day_to_rows"] = original["day_to_rows"]
    dates = factor["dates"]
    require(
        doc["schema"] == "xshe344.inputs.v1"
        and doc["exchange"] == "XSHE"
        and doc["factor_sha256"] == track.SZSE344_COLL_SHA
        and audit["source_day_count"] == len(dates) == 425
        and dates == sorted(set(dates))
        and dates[0] == DEV_MIN_DATE
        and dates[-1] == DEV_MAX_DATE
        and dates[117] == "2024-07-01"
        and factor["columns"] == scope()[0]
        and original["unlock_clock_ns"] == D,
        "collection contract",
    )
    require(
        first in dates
        and last in dates
        and history_before in dates
        and first <= history_before <= last,
        "prediction range",
    )
    selected = dates[dates.index(first) : dates.index(last) + 1]
    require(
        all(
            factor["day_to_rel_shard_path"][d] == f"shards/{d}.parquet"
            for d in selected
        ),
        "shard path",
    )
    out = Path(out).resolve()
    require(
        out != root and out not in root.parents and root not in out.parents,
        "separate output",
    )
    out.mkdir(parents=True, exist_ok=True)
    identity = {
        "input_sha256": pin,
        "first": first,
        "last": last,
        "history_before": history_before,
        "code_sha256": sha(Path(__file__).read_bytes()),
        "scope_sha256": SCOPE_SHA,
        "factor_sha256": track.SZSE344_COLL_SHA,
    }
    publish(local(out, "identity.json"), identity)
    proof, stats = {}, {}
    accepted = True
    for day in selected:
        rec = doc["days"][day]
        i = dates.index(day)
        previous = dates[i - 1] if i else "2023-12-29"
        clock, mask, counts = clocks(root, day, rec, factor, previous)
        row = {
            "rows": len(clock),
            "group_proven_rows": counts,
            "complete_rows": int(clock.source_received_ns.notna().sum()),
            "subset_sha256": partition(out, "subset", day, mask),
        }
        accepted &= row["complete_rows"] > 0
        p = {"clock_sha256": partition(out, "clock", day, clock)}
        if day < history_before:
            receipt = rec.get("fills")
            if evidence(receipt, ["ten_level", "frozen_intents", "first_fresh_replay"]):
                y = labels(root, day, receipt, clock.index, dates)
                p.update(
                    labels_sha256=partition(out, "labels", day, y),
                    mature_max=receipt["mature_date"],
                )
                row["labels"] = y.status.value_counts().to_dict()
            else:
                row["labels"] = "unproved"
                accepted = False
        proof[day] = p
        stats[day] = row
    result = {
        "schema": "xshe344.audit.v1",
        "identity": identity,
        "days": stats,
        "strict": accepted,
        "proof": proof,
    }
    publish(local(out, "audit.json"), result)
    manifest = local(out, "manifest.json")
    if accepted:
        publish(
            manifest,
            {
                "schema": "xshe344.pit.v1",
                "factor_sha256": track.SZSE344_COLL_SHA,
                "decision_ns": D,
                "side": "buy",
                "independent_received_clock": True,
                "full_universe": True,
                "days": proof,
                "audit_sha256": sha((out / "audit.json").read_bytes()),
            },
        )
    else:
        require(not manifest.exists(), "stale proof")
    return {
        "strict": accepted,
        "audit_sha256": sha((out / "audit.json").read_bytes()),
        "proof_sha256": sha(manifest.read_bytes()) if accepted else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("audit")
    run = sub.add_parser("compile")
    for arg in ("root", "pin", "out", "first", "last", "history_before"):
        run.add_argument(arg)
    args = vars(parser.parse_args())
    result = audit_344() if args.pop("cmd") == "audit" else compile_days(**args)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
