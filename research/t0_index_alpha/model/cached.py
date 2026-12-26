"""四日事前预测交集与固定股数成交探针的匿名对账。"""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from factor import prior_probes as p
from factor.prior_probes import check, costs, digest, file_sha256

from research.t0_eval_fixture.dev_catalog import DevSealedCatalog

MODEL = "9eed10c02bea85911de10d21ee5aef0af1fc72f3"
FACTOR = "fd98625d0b896101d9e04edfeefd60a1fbe23fe5"
EXEC = "e7e23092c85a52e4324b31413f9e05bdeb5a7e25"
MODEL_ROOT = Path("/tmp/wangly-t0ia-model-w6")
RECEIPT = "eb555a51ced3b0955d56627a7091c1068f77399d1389d2ed8dd4989b18163346"
ROSTERS = Path("/tmp/wangly-t0ia-base/reference-e65f2a3913fe/universe")
PROBES = Path("/tmp/wangly-t0ia-exec-w8/e7e23092c85a52e4324b31413f9e05bdeb5a7e25")
PINS = {
    "2024-09-25": [
        "90dd373c58f74f7ba676136cd3cbcc0388abba5e5824117304782b62bfaa9e0f",
        "87e0492cee64491589f225d1c706c75c8d5401b1a9b873e5c5dcc0c8e8525da1",
    ],
    "2024-09-26": [
        "0bb3aed7fb42b193a3c2848d5c96ec993bf02fe669eccabc609a6a856946af64",
        "e17238ff65da1af56495dc14dc9dfd1264db4fd58d4e939d5f0584b4d660ce5a",
    ],
    "2024-09-27": [
        "ebc494bf77aa11dbb2da2b2fd4fdb69b23b5416da9e9f2019971d0239dabc687",
        "ebb0e85e834c13cf099217d650abe5e828ca557ba09ea67eceeddf0016921c54",
    ],
    "2024-09-30": [
        "61a17c89dd1e965bb3ad3a3e22b700ed41c8af3cdb919f5c7b67862ee1169413",
        "31c984fc6d570e03279cc089d9fcfc79ac93ec7006a8f4d83f20cb712b0b8fa6",
    ],
}
ARMS = ("R", "T", "TR")
TARGETS = ("absolute_bp", "relative_bp")
MODELS = {a + "_" + t for a in ARMS for t in TARGETS}
BOARDS = {"00": 2, "30": 3}
D = 34505000000000


def freeze(frame, codes):
    """只使用代码、模型名及有限预测。返回机上内存中的有序名单。"""
    wide = frame.pivot(index="code", columns="model_id", values="diagnostic_score_bp")
    check(set(wide.columns) == MODELS, "模型集合")
    groups = {}
    for prefix in BOARDS:
        roster = [c for c in codes if c.startswith(prefix)]
        for target in TARGETS:
            x = wide.reindex(roster)[[a + "_" + target for a in ARMS]]
            x = x.loc[np.isfinite(x).all(axis=1)].sort_index()
            n = len(x)
            k, m = (2 * n + 99) // 100, (5 * n + 99) // 100
            block = {"pool": x.index.tolist()}
            for arm in ARMS:
                rank = x[arm + "_" + target].sort_values(ascending=False, kind="stable").index.tolist()
                block.update(
                    {
                        arm + "/ranking": rank,
                        arm + "/head": rank[:k],
                        arm + "/extension": rank[k:m],
                        arm + "/top5": rank[:m],
                    }
                )
            for new, old in (("T", "R"), ("TR", "R"), ("TR", "T")):
                for part in ("head", "extension", "top5"):
                    key = f"{new}-{old}/{part}"
                    a, b = (set(block[name + "/" + part]) for name in (new, old))
                    block[key + "/in"] = sorted(a - b)
                    block[key + "/out"] = sorted(b - a)
            groups[prefix + "/" + target] = block
    return groups


def roster(args):
    day = args.day
    check(
        day in PINS
        and args.roster.name == day + ".json"
        and args.roster.resolve() == args.roster.absolute(),
        "名册分区",
    )
    doc = p._pinned(args.roster, args.roster_sha256, sealed=False)
    check(doc["date"] == day and doc["prior_date"] == p.PRIOR[day] and doc["scope"] == p.SCOPE, "前日名册")
    codes = doc["codes"]
    check(
        codes == sorted(set(codes))
        and all(p.re.fullmatch(r"(?:00[0-3]|30[0-2]|60[0135]|688)[0-9]{3}", c) for c in codes),
        "名册身份",
    )
    return codes


def membership(plan):
    return {
        k: {g: {"n": len(x), "sha256": digest(x)} for g, x in block.items()} for k, block in plan.items()
    }


def lock_day(out, args, raw, codes, plan):
    check(roster(args) == codes, "事前名单")
    coverage = {}
    for k, b in plan.items():
        prefix, target = k.split("/")
        base = {c for c in codes if c.startswith(prefix)}
        rows = raw[raw.code.str.startswith(prefix)]
        seen = set(rows.code)
        coverage[k] = {
            "roster": len(base),
            "predicted_keys": len(seen),
            "outside_roster": len(seen - base),
            "no_model_key": len(base - seen),
            "common": len(b["pool"]),
            "zero_declaration": len(base) - len(b["pool"]),
            "finite_by_arm": {
                arm: int(
                    (
                        rows.model_id.eq(arm + "_" + target)
                        & rows.code.isin(base)
                        & np.isfinite(rows.diagnostic_score_bp)
                    ).sum()
                )
                for arm in ARMS
            },
        }
    lock = {
        "day": args.day,
        "prior": p.PRIOR[args.day],
        "roster_sha256": args.roster_sha256,
        "prediction_receipt": RECEIPT if not args.synthetic else None,
        "decision_ns": D,
        "exit_ns": costs.EXIT,
        "coverage": coverage,
        "lists": membership(plan),
    }
    p._publish(out / "frozen.json", lock)
    return lock


def read_trades(args):
    root, summary, codes = p._inputs(args)
    check(p.D == D and costs.EXIT == 40800000000000, "决策或退出时点")
    reference = {}
    for code, t, pair in p._rows(root, summary, codes, "probes"):
        if code.startswith("6") or t not in (D, costs.EXIT):
            continue
        legs = [costs.leg(row[8:20], row[7], t, 100) for row in pair]
        for row, leg in zip(pair, legs, strict=True):
            check(row[20:] == ["pending_rule", str(leg.shares)], "原入场状态")
        costs.check_book(*legs)
        reference[code, t] = legs
    trades = {}
    for code, _, pair in p._rows(root, summary, codes, "exit1120"):
        if code.startswith("6"):
            continue
        trades[code] = costs.reconcile(
            pair[0], "buy", reference[code, D][0], reference[code, costs.EXIT][1]
        )
    groups = {}
    for prefix in BOARDS:
        group = costs.aggregate(t for c, t in trades.items() if c.startswith(prefix))
        groups[f"XSHE/{prefix}/buy"] = {"roster": group["requests"], "all_probes": group}
    p._quality(summary, groups)
    check(
        file_sha256(root / "summary.json") == args.summary_sha256
        and file_sha256(args.roster) == args.roster_sha256,
        "签收漂移",
    )
    return trades


def amounts(group):
    totals = costs.aggregate(group)
    complete = costs.aggregate(t for t in group if t.status == "closed")
    buy = complete["entry_cash_cents"]
    sell = complete["exit_cash_cents"]
    fees = complete["entry_fee_1e7"] + complete["exit_fee_1e7"]
    net = (sell - buy) * costs.CENT - fees
    check(
        complete["matched_gross_cents"] == sell - buy
        and fees == buy * 9 + sell * 59
        and totals["entry_fee_1e7"] == totals["entry_cash_cents"] * 9
        and totals["exit_fee_1e7"] == totals["exit_cash_cents"] * 59,
        "费用或金额",
    )
    totals.update(
        closed_entry_cents=buy,
        closed_exit_cents=sell,
        closed_fees_1e7=fees,
        closed_net_1e7=net,
        conditional_bp=net * 10000 / (buy * costs.CENT) if buy else None,
    )
    return totals


def settle(out, args, plan):
    path = out / "frozen.json"
    check(not path.is_symlink(), "锁定路径")
    lock = json.loads(path.read_bytes(), object_pairs_hook=p._unique)
    check(
        lock.get("lists") == membership(plan)
        and lock["day"] == args.day
        and lock["roster_sha256"] == args.roster_sha256,
        "排名漂移",
    )
    trades = read_trades(args)
    groups = {}
    for key, block in plan.items():
        rows = {}
        for group, codes in block.items():
            if group.endswith("/ranking"):
                continue
            z = amounts([trades[c] for c in codes])
            z["not_submitted"] = lock["coverage"][key]["roster"] - len(codes)
            rows[group] = z
        for arm in ARMS:
            head, extension, top = (rows[arm + "/" + k] for k in ("head", "extension", "top5"))
            for field, v in top.items():
                if type(v) is int and field != "not_submitted":
                    check(v == head[field] + extension[field], "头部和增量不守恒")
        pool = rows["pool"]["conditional_bp"]
        for name, z in rows.items():
            own = z["conditional_bp"]
            z["conditional_minus_pool_bp"] = own - pool if own is not None and pool is not None else None
            if name.endswith("/in"):
                delta, part, _ = name.split("/")
                new, old = delta.split("-")
                for field, value in z.items():
                    if type(value) is int and field != "not_submitted":
                        check(
                            rows[f"{new}/{part}"][field] - rows[f"{old}/{part}"][field]
                            == value - rows[f"{delta}/{part}/out"][field],
                            "新入与挤出对账",
                        )
        groups[key] = rows
    doc = {
        "day": args.day,
        "frozen_sha256": digest(lock),
        "exec_summary_sha256": args.summary_sha256,
        "groups": groups,
    }
    p._publish(out / "audit.json", doc)
    return doc


def check_events(f):
    required = {
        "fold": "f2",
        "decision_ns": D,
        "event_id": "open_093505",
        "exchange": "XSHE",
        "side": "buy",
        "mode": "diagnostic",
        "usable": False,
    }
    check(
        all(f[k].eq(v).fillna(False).all() for k, v in required.items()) and f.date.isin(PINS).all(),
        "事件错时或身份冲突",
    )
    check(f[["score_bp", "source_received_ns", "feature_available_ns"]].isna().all().all(), "诊断资格")
    check(
        f.code.str.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}").fillna(False).all()
        and f.code.str[:2].map(BOARDS).eq(f.board).all()
        and not f.duplicated(["date", "code", "model_id"]).any()
        and f.model_id.isin(MODELS).all(),
        "重复键或板块",
    )
    check(
        f.status.isin(["diagnostic", "missing_evidence", "insufficient_history"]).all()
        and f.status.eq("diagnostic").eq(f.diagnostic_score_bp.notna()).all()
        and np.isfinite(f.diagnostic_score_bp.dropna()).all(),
        "预测状态",
    )


def predictions():
    check(MODEL_ROOT.resolve() == MODEL_ROOT, "模型路径")
    signed = p._pinned(MODEL_ROOT / "model-w6-receipt.json", RECEIPT, sealed=False)
    check(
        signed["revision"] == MODEL and signed["double_pass"] and not signed["strict_trading_eligible"],
        "模型签收",
    )
    root = MODEL_ROOT / "A/diagnostic"
    check(root.resolve() == root, "折路径")
    pins = signed["artifact_sha256"]
    identity = p._pinned(root / "identity.json", pins["A/diagnostic/identity.json"], sealed=False)
    gate = p._pinned(MODEL_ROOT / "A-gate.summary.json", pins["A-gate.summary.json"], sealed=False)
    fold = p._pinned(root / "f2.json", pins["A/diagnostic/f2.json"], sealed=False)
    r = fold["report"]
    run_id = digest(identity)
    check(
        identity == signed["identity"]
        and identity["mode"] == "diagnostic"
        and not identity["synthetic"]
        and identity["days"] == list(PINS) == r["dates"]
        and identity["features"] == 344
        and identity["decision_ns"] == D
        and run_id == gate["run_id"] == r["run_id"]
        and r["fold"] == "f2"
        and gate["folds"]
        == [{"fold": "f2", "receipt_sha256": digest(r), "reused": False, "event_rows": 68034}]
        and digest(r) == fold["sha256"]
        and r["event_sha256"] == pins["A/diagnostic/f2.parquet"],
        "模型折或日期签收",
    )
    path = root / "f2.parquet"
    check(not path.is_symlink() and path.stat().st_size < 32 * 1024**2, "分片路径")
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == r["event_sha256"], "预测字节签收")
    f = (
        DevSealedCatalog(max_date=max(PINS))
        .read_parquet_bytes(raw, date_col="date")
        .to_pandas(use_threads=False)
    )
    check_events(f)
    check(
        len(f) == r["event_rows"] == 68034 and set(f.date) == set(PINS) and set(f.board) == {2, 3}, "覆盖"
    )
    for item in r["boards"]:
        board = item["board"]
        rows = f.loc[f.board.eq(board)]
        check(
            rows.feature_sha256.eq(item["feature_sha256"]).all()
            and rows.source_sha256.eq(item["source_sha256"]).all(),
            "特征或来源",
        )
        for stage, role, cut in (("train", "core", 1), ("calibration", "val", 2)):
            upper = item[role]["mature_max"]
            check(
                upper < item["dates"][cut]
                and rows[stage + "_mature_date"].eq(upper).all()
                and rows[stage + "_label_start_ns"].eq(34500000000000).all()
                and rows[stage + "_label_end_ns"].eq(41400000000000).all(),
                "标签时钟",
            )
        for name in MODELS:
            sig = digest([run_id, 2, name, board, item["core"], item["val"]])
            check(rows.loc[rows.model_id.eq(name), "model_sha256"].eq(sig).all(), "模型签名")
    return f[["date", "code", "model_id", "diagnostic_score_bp"]]


def run(out):
    check(
        out.absolute() == out.resolve() and out.resolve().is_relative_to(Path("/tmp/wangly-t0ia-model-w7")),
        "输出目录",
    )
    frame = predictions()
    jobs = []
    for day, (roster_pin, summary_pin) in PINS.items():
        args = SimpleNamespace(
            input=PROBES,
            day=day,
            roster=ROSTERS / (day + ".json"),
            roster_sha256=roster_pin,
            summary_sha256=summary_pin,
            synthetic=False,
            exec_git=EXEC,
        )
        codes = roster(args)
        part = frame.loc[frame.date.eq(day)]
        plan = freeze(part, codes)
        dest = out / day
        check(dest.resolve() == dest.absolute() and PROBES.resolve() == PROBES, "日分区重定向")
        lock_day(dest, args, part, codes, plan)
        jobs.append((dest, args, plan))
    days = {}
    for dest, args, plan in jobs:
        report = settle(dest, args, plan)
        days[args.day] = {"frozen_sha256": report["frozen_sha256"], "audit_sha256": digest(report)}
    summary = {
        "model_sha": MODEL,
        "prediction_receipt": RECEIPT,
        "exec_sha": EXEC,
        "factor_sha": FACTOR,
        "code_sha256": file_sha256(Path(__file__)),
        "days": days,
        "rows": len(frame),
        "training": False,
        "reference_missing": ["B0", "D4b"],
        "diagnostic_only": True,
        "trading_eligible": False,
        "side": "buy",
        "exchange": "XSHE",
        "decision_ns": D,
        "probe_exit_ns": costs.EXIT,
        "target": "09:35-09:36 to 11:00-11:30 quote windows, absolute and board relative",
        "same_exit_definition": False,
        "preopen_verified": False,
        "source_received_proven": False,
        "shanghai": "excluded_clock_anomaly",
        "pending_valued": False,
        "conditional_bp": "closed only, sum net / sum entry cash, not account return",
        "units": {"cash": "cents", "fee": "1e-7 yuan", "net": "1e-7 yuan"},
    }
    p._publish(out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().output)))
