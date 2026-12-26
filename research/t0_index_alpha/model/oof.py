"""按签收日历核验深市早盘折外预测。原分数各自保留，不授予交易资格。"""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from algobench.ml.artifacts import atomic_write_bytes, sha256_file

from research.t0_eval_fixture.dev_catalog import (
    assert_parquet_metadata_within_cutoff,
    assert_path_within_cutoff,
)

from .comparison import CLOCK, TARGETS, clock_proven, folds
from .run_folds import encode, fingerprint
from .shards import (
    DECISION,
    DEV_MAX_DATE,
    DEV_MIN_DATE,
    checked,
    date_bounds,
    require,
    track,
)

OOF_SHA = "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94"
OLD = {"D": "morning-d4b-d-aware.parquet", "B": "morning-b0.parquet"}
ROWS = 876572
PINS = {
    OLD["B"]: "e3da241dbb19bbf4eea66fd11ed7f283d6cfe2bfa78247ca86865ac68fd9714e",
    OLD["D"]: "fcbd1e3d5b376183b0091f0171943663de53b8c2dcb35654126566ebc373f84d",
    "validation.json": "29bbeb81f68b2a9f752efe98a81b82d8d973c9919f5d6e8c3b35f0ae95796308",
}


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "JSON 重复键")
    return obj


def _path(path):
    require(path.resolve() == path.absolute(), "路径含链接或越界")
    assert_path_within_cutoff(path)
    return path


def _load(path, pin=None):
    raw = _path(path).read_bytes()
    return json.loads(checked(raw, pin) if pin is not None else raw, object_pairs_hook=_unique)


def read_frame(path, pin, days, legacy=False, *, expected_rows=None):
    """先核行组，再核整件签名，解码时下推请求日。"""
    with pq.ParquetFile(_path(path)) as pf:
        assert_parquet_metadata_within_cutoff(pf, date_col="date")
        date_bounds(pf, "date", "2024-07-01", DEV_MAX_DATE)
        require(not legacy or pf.metadata.num_rows == ROWS, "历史行数")
        require(expected_rows is None or expected_rows == pf.metadata.num_rows, "折预测行数")
        for name in ("test_start", "train_mature_date", "calibration_mature_date"):
            if name in pf.schema_arrow.names:
                date_bounds(pf, name, DEV_MIN_DATE, DEV_MAX_DATE, nullable=True)
    require(sha256_file(path) == pin, "原预测签收")
    table = pq.read_table(
        path,
        columns=["date", "code", "score"] if legacy else None,
        filters=[("date", "in", days)],
        use_threads=False,
        partitioning=None,
    )
    frame = table.to_pandas(use_threads=False)
    require(
        set(frame.date) == set(days)
        and frame.code.str.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}").fillna(False).all(),
        "预测缺日或代码错误",
    )
    return frame


def _legacy(args, missing):
    if args.cache:
        doc = _load(args.cache / "manifest.json", args.cache_sha256)
        require(
            doc["sources"] == {a: PINS[n] for a, n in OLD.items()}
            and doc["validation"] == PINS["validation.json"]
            and set(missing) <= doc["files"].keys(),
            "原分数日片签收",
        )
        for day in missing:
            block = _load(args.cache / f"{day}.json", doc["files"][day])
            require(block["date"] == day and block["values"].keys() == OLD.keys(), "原分数日片日期")
            yield day, block["values"]
        return
    release = _load(args.archive / "validation.json", PINS["validation.json"])
    require([x["sha256"] for x in release if x["channel"] == "morning"] == [PINS[OLD["D"]]], "原发布签收")
    groups = {}
    for arm, name in OLD.items():
        f = read_frame(args.archive / name, PINS[name], missing, True)
        require(
            not f.duplicated(["date", "code"]).any() and np.isfinite(f.score.dropna()).all(),
            "原分数重复或异常",
        )
        groups[arm] = f.groupby("date", sort=False)
    for day in missing:
        values = {}
        for arm, g in groups.items():
            part = g.get_group(day)
            values[arm] = {
                k: None if pd.isna(v) else float(v) for k, v in zip(part.code, part.score, strict=True)
            }
        yield day, values


def _plan(path, gate_end, full):
    f = _load(path, track.SZSE344_COLL_SHA)
    days = f["dates"]
    windows = list(folds(days))
    require(
        len(days) == 425
        and days[0] == DEV_MIN_DATE
        and days[-1] == DEV_MAX_DATE
        and f["exchange"] == "XSHE"
        and f["unlock_clock_ns"] == DECISION
        and len(f["columns"]) == len(set(f["columns"])) == 344
        and sha256(("\n".join(days[117:]) + "\n").encode()).hexdigest() == OOF_SHA,
        "425/308 日历签收",
    )
    selected = days[117:]
    if not full:
        end = selected.index(gate_end) + 1
        require(end >= 4, "工程门日数不足")
        selected = selected[end - 4 : end]
    plan = {}
    for i, (a, b, c, d) in enumerate(windows):
        test = [day for day in days[c:d] if day in selected]
        if test:
            plan[f"f{i}"] = (a, b, c, d, test)
    require([day for *_, test in plan.values() for day in test] == selected, "滚动折缺日")
    return f, plan, selected


def _events(args, f, plan, selected, pending):
    if not args.fold_root:
        yield from ((day, None) for day in pending)
        return
    root = args.fold_root
    summary = _load(root / "summary.json", args.summary_sha256)
    ident = _load(root / "identity.json")
    run = fingerprint(ident)
    mode = ident["mode"]
    if ident["days"] != selected:
        # 完整签收可服务工程门，工程门的部分折不能充当完整签收。
        _, plan, selected = _plan(args.calendar, None, True)
    require(
        run == summary["run_id"]
        and summary["days"] == len(selected)
        and ident["days"] == selected
        and mode == summary["mode"]
        and mode in ("diagnostic", "strict")
        and ident["synthetic"] is False
        and ident["sources"]["features"] == track.SZSE344_COLL_SHA
        and ident["features"] == 344
        and (
            ident["sources"].get("quotes") == track.QUOTES_V3_COLL_SHA
            if mode == "diagnostic"
            else bool(ident["sources"].get("proof"))
        )
        and ident["decision_ns"] == DECISION
        and ident["exchange"] == "XSHE"
        and ident["side"] == "buy"
        and [x["fold"] for x in summary["folds"]] == list(plan),
        "折外运行身份",
    )
    pending = set(pending)
    for item in summary["folds"]:
        fold = item["fold"]
        a, b, c, d, test = plan[fold]
        todo = [day for day in test if day in pending]
        if not todo:
            continue
        doc = _load(root / f"{fold}.json")
        r = doc["report"]
        require(
            doc["sha256"] == fingerprint(r) == item["receipt_sha256"]
            and r["run_id"] == run
            and r["fold"] == fold
            and r["dates"] == test
            and r["event_rows"] == item["event_rows"],
            "折签收",
        )
        frame = read_frame(root / f"{fold}.parquet", r["event_sha256"], todo, expected_rows=r["event_rows"])
        days = f["dates"]
        fixed = {
            "exchange": "XSHE",
            "side": "buy",
            "event_id": "open_093505",
            "decision_ns": DECISION,
            "fold": fold,
            "test_start": days[c],
            "mode": mode,
            "usable": False,
            "source_sha256": fingerprint(ident["sources"]),
            "feature_sha256": sha256("\0".join("x_" + s for s in f["columns"]).encode()).hexdigest(),
        }
        models = {arm + "_" + target for arm in ("R", "T", "TR") for target in TARGETS}
        require(
            all(frame[k].eq(v).fillna(False).all() for k, v in fixed.items())
            and frame.code.str.startswith("30").astype(int).add(2).eq(frame.board).fillna(False).all()
            and frame.model_id.isin(models).all()
            and not frame.duplicated(["date", "code", "model_id"]).any()
            and len(frame) == 6 * len(frame.drop_duplicates(["date", "code"]))
            and frame.score_bp.isna().all()
            and not frame.get("prediction_completed_ns", pd.Series(dtype="Int64")).notna().any(),
            "事件身份或资格",
        )
        by_board = {item["board"]: item for item in r["boards"]}
        require(
            len(by_board) == len(r["boards"])
            and 6 * sum(x["oof_intents"] for x in r["boards"]) == r["event_rows"],
            "折意图数量",
        )
        for (board, model), group in frame.groupby(["board", "model_id"], sort=False):
            audit = by_board[board]
            pin = fingerprint([run, int(fold[1:]), model, int(board), audit["core"], audit["val"]])
            require(
                group.model_sha256.eq(pin).fillna(False).all()
                and audit["dates"] == [days[j] for j in (a, b, c, d - 1)],
                "模型或折边界",
            )
            for role, part in (("train", "core"), ("calibration", "val")):
                col = group[role + "_mature_date"]
                bound = audit[part].get("mature_max")
                require(
                    col.isna().all() if bound is None else col.eq(bound).fillna(False).all(), "标签签收不符"
                )
        scored = frame.diagnostic_score_bp.notna()
        require(
            frame.status.isin(["diagnostic", "missing_evidence", "insufficient_history"]).all()
            and scored.eq(frame.status.eq("diagnostic")).all()
            and np.isfinite(frame.diagnostic_score_bp[scored]).all(),
            "分数状态",
        )
        if mode == "diagnostic":
            require(frame[CLOCK].isna().all().all(), "历史时钟")
        else:
            require(clock_proven(frame)[scored].all(), "严格输入时钟")
        for role, lo, hi in (("train", a, b), ("calibration", b, c)):
            dates = frame[role + "_mature_date"]
            require(dates.dropna().isin(days[lo:hi]).all() and dates[scored].notna().all(), "标签成熟越折")
            if mode == "strict":
                start, end, ready = (
                    frame[role + "_" + s + "_ns"][scored] for s in ("label_start", "label_end", "mature")
                )
                require(
                    (
                        start.between(DECISION + 3 * 10**9, DECISION + 6 * 10**9)
                        & end.between(0, 86400 * 10**9 - 1)
                        & ready.between(0, 86400 * 10**9 - 1)
                    )
                    .fillna(False)
                    .all(),
                    "标签时钟",
                )
        for day, part in frame.groupby("date", sort=True):
            if mode == "diagnostic":
                require(len(part) == 6 * f["day_to_rows"][day], "全意图缺行")
            yield day, part


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calendar", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--full", action="store_true")
    scope.add_argument("--gate-end")
    old = parser.add_mutually_exclusive_group(required=True)
    old.add_argument("--archive", type=Path)
    old.add_argument("--cache", type=Path)
    parser.add_argument("--cache-sha256")
    parser.add_argument("--fold-root", type=Path)
    parser.add_argument("--summary-sha256")
    args = parser.parse_args(argv)
    require(
        bool(args.fold_root) == bool(args.summary_sha256) and bool(args.cache) == bool(args.cache_sha256),
        "缺少独立签收",
    )
    f, plan, selected = _plan(args.calendar, args.gate_end, args.full)
    out = _path(args.output.absolute())
    for src in (args.archive, args.cache, args.fold_root):
        if src:
            require(
                not out.is_relative_to(src.absolute()) and not src.absolute().is_relative_to(out),
                "输入输出目录重叠",
            )
    identity = {
        "calendar": track.SZSE344_COLL_SHA,
        "legacy": PINS,
        "cache": args.cache_sha256,
        "summary": args.summary_sha256,
        "days": selected,
        "adapter": sha256_file(Path(__file__)),
        "reader": sha256_file(Path(__file__).with_name("shards.py")),
    }
    key = fingerprint(identity)
    manifest = _path(out / "identity.json")
    if not manifest.exists():
        atomic_write_bytes(manifest, encode(identity))
    require(_load(manifest) == identity, "断点身份改变")
    receipts = {}
    pending = []
    for day in selected:
        path = _path(out / f"{day}.json")
        if not path.exists():
            pending.append(day)
            continue
        doc = _load(path)
        seal = doc.pop("sha256", None)
        require(
            doc.get("date") == day and doc.get("run_id") == key and fingerprint(doc) == seal, "按日断点损坏"
        )
        for kind in ("legacy", "events") if args.fold_root else ("legacy",):
            ext = "json" if kind == "legacy" else "parquet"
            require(
                sha256_file(_path(out / kind / f"{day}.{ext}")) == doc[kind + "_sha256"], "按日分片损坏"
            )
        receipts[day] = seal
    if pending:
        schedule = {day: fold for fold, (*_, test) in plan.items() for day in test}
        old = _legacy(args, pending)
        new = _events(args, f, plan, selected, pending)
        for expected, (day, values), (event_day, part) in zip(pending, old, new, strict=True):
            require(expected == day == event_day, "日期错配")
            counts = {}
            for arm, scores in values.items():
                require(
                    scores
                    and all(
                        isinstance(k, str)
                        and len(k) == 6
                        and k.isascii()
                        and k.isdecimal()
                        and k.startswith(("00", "30"))
                        and (v is None or (type(v) in (int, float) and np.isfinite(v)))
                        for k, v in scores.items()
                    ),
                    "历史日片内容",
                )
                counts[arm] = sum(x is not None for x in scores.values())
            raw = encode({"date": day, "values": values})
            atomic_write_bytes(_path(out / "legacy" / f"{day}.json"), raw)
            doc = {
                "date": day,
                "run_id": key,
                "fold": schedule[day],
                "legacy_sha256": sha256(raw).hexdigest(),
                "legacy_scores": counts,
                "legacy_rows": {k: len(v) for k, v in values.items()},
                "legacy_ready_ns": None,
                "new_scores": None,
                "source_received_rows": None,
                "prediction_completed_rows": None,
                "trading_eligible": False,
                "trade_count": None,
            }
            if part is not None:
                raw = part.to_parquet(index=False, compression="zstd")
                atomic_write_bytes(_path(out / "events" / f"{day}.parquet"), raw)
                doc.update(
                    events_sha256=sha256(raw).hexdigest(),
                    event_rows=len(part),
                    new_scores=part.groupby("model_id").diagnostic_score_bp.count().to_dict(),
                    source_received_rows=int(clock_proven(part).sum()),
                    prediction_completed_rows=0,
                )
            receipts[day] = fingerprint(doc)
            atomic_write_bytes(_path(out / f"{day}.json"), encode(dict(doc, sha256=receipts[day])))
    require(receipts.keys() == set(selected), "缺少日签收")
    report = {
        "run_id": key,
        "days": receipts,
        "folds": len(plan),
        "has_new_predictions": bool(args.fold_root),
        "trading_eligible": False,
        "clock_proof": {"B0": None, "D4b": None, "344_per_source": None, "prediction_completed": None},
        "scope": "full" if args.full else "engineering",
        "memory_scaling": "resident_linear",
    }
    path = _path(out / "summary.json")
    if path.exists():
        require(_load(path) == report, "总签收不符")
    else:
        atomic_write_bytes(path, encode(report))
    print(
        encode(
            {
                "run_id": key,
                "days": len(selected),
                "published": len(pending),
                "summary_sha256": fingerprint(report),
            }
        ).decode()
    )
    return report


if __name__ == "__main__":
    main()
