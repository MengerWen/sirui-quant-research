"""深市四日冻结名单的买先留仓对账。"""

import argparse
import json
from datetime import UTC, date, datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from statistics import fmean, pstdev
from types import SimpleNamespace

from algobench.anchors import l1_io
from capacity import _NEW, _OLD, _exchange_stock, close_pages
from capacity.day_source import commit_bytes
from capacity.inventory import _number, _tick

from scripts.t0_stage0_contracts import encode

from . import cached as c
from .cached import check, costs, digest, file_sha256, p

BASE = Path("/tmp/wangly-t0ia-model-w7/output")
BASE_REV = "99a7277e0203cb6883640f6a9736e75fdcd44104"
CAPACITY = "1216348819b47cff2fa4cdf4fdad9faec81e55f8"
PINS = {
    "output/2024-09-25/audit.json": "88e3d35d4719f13948f47ddecb9f0f3ccc16c37297b345edd3db0426281c756d",
    "output/2024-09-25/frozen.json": "393a78023611ef96fbb47a25bf2cb93cbfa2cb10aae3f55c5d68416026d9bba2",
    "output/2024-09-26/audit.json": "23a485797654283d40e8ae9bdc80f420cbaad556c3c5a51169af8eebb96127f2",
    "output/2024-09-26/frozen.json": "96cbfe23fabac4c8abdbff80547be138cbda1b01c38d836f17eb8b5ac3b0a5b2",
    "output/2024-09-27/audit.json": "730fe3675e7434a94acf48c83b43dbca1cfcd4b3af7cc0be086270082acefd7d",
    "output/2024-09-27/frozen.json": "e9cc405bc8edad84457f2fc8cc8868aa34fc13b67e7f26fa6ebd030660aaed5f",
    "output/2024-09-30/audit.json": "68ffc37b216995c4e725f5d65d785b2ec0f81df9baf08d10227c8e62af8aed91",
    "output/2024-09-30/frozen.json": "67c8563e973d5546c89bf01dc06c41aa5926297b98ed55b8774f15a59dbec784",
    "output/summary.json": "84fdaeba3d442842ddaa71f99e3e87c3d4a2b755f06b5de9209a7d0e9f8dd8bf",
}
ROOT = Path("/tmp/wangly-t0ia-model-w8")
COLUMNS = ("order_book_id", "date", "close")
CENT = costs.CENT


def ratio(n, d):
    return n / d if d and n is not None else None


def mark(trades, prices):
    """以分核对货款，以千万分之一元归属已发生成本。"""
    total = c.amounts(list(trades.values()))
    pending = {k: t for k, t in trades.items() if t.pending}
    missing = [t for k, t in pending.items() if prices.get(k) is None]
    check(
        all(type(prices[k]) is int and prices[k] > 0 for k in pending if prices.get(k) is not None),
        "无效收盘",
    )
    value = sum(t.pending * prices[k] for k, t in pending.items() if prices.get(k) is not None)
    absent = sum(t.entry.cash - t.matched_entry_cents for t in missing)
    buy, sell = total["entry_cash_cents"], total["exit_cash_cents"]
    carry = total["pending_entry_cents"]
    realized = (
        total["matched_gross_cents"] * CENT - total["matched_entry_cents"] * 9 - total["exit_fee_1e7"]
    )
    unrealized = None if missing else (value - carry) * CENT - carry * 9
    net = None if missing else (value + sell - buy) * CENT - total["entry_fee_1e7"] - total["exit_fee_1e7"]
    check(net is None or net == realized + unrealized, "估值净额不守恒")
    total.update(
        known_mark_cents=value,
        unpriced_requests=len(missing),
        unpriced_shares=sum(t.pending for t in missing),
        unpriced_entry_cents=absent,
        unpriced_fee_1e7=absent * 9,
        comparable=not missing,
        realized_net_1e7=realized,
        unrealized_net_1e7=unrealized,
        net_1e7=net,
        net_bp=ratio(net, buy * 10),
        yuan_per_request=ratio(net, total["requests"] * 10**7),
        open_rate=ratio(total["opened"], total["requests"]),
        carry_share_ratio=ratio(total["pending_shares"], total["entry_shares"]),
        carry_request_ratio=ratio(total["pending"], total["requests"]),
        carry_open_ratio=ratio(total["pending"], total["opened"]),
        carry_cost_ratio=ratio(carry, buy),
    )
    return total


def valid_codes(day, codes):
    check(day in c.PINS, "日期越界")
    d = date.fromisoformat(day)
    check(_exchange_stock(_OLD, d) == _OLD, "换码时段")
    return {_exchange_stock(("XSHE", k), d)[1] for k in codes if k != _NEW[1]}


def aliases(codes):
    return {"current": int(_OLD[1] in codes), "wrong_period": int(_NEW[1] in codes)}


def alias_check(day, part, codes, plan):
    roster = [v for v in codes if not v.startswith("6")]
    eligible = valid_codes(day, roster)
    alt = c.freeze(part, sorted(eligible))
    groups = {}
    for key, block in plan.items():
        group = groups[key] = {}
        for name, members in block.items():
            replacement = alt[key][name]
            group[name] = {
                "before": len(members),
                "after": len(replacement),
                "before_sha256": digest(members),
                "after_sha256": digest(replacement),
                "in": len(set(replacement) - set(members)),
                "out": len(set(members) - set(replacement)),
                **aliases(members),
            }
    return {
        "roster": aliases(roster),
        "roster_n": len(roster),
        "exchange_n": len(eligible),
        "prediction": aliases(set(part.code)),
        "wrong_period_finite": {
            name: int(
                (part.model_id.eq(name) & part.code.eq(_NEW[1]) & part.diagnostic_score_bp.notna()).sum()
            )
            for name in sorted(c.MODELS)
        },
        "groups": groups,
    }


def validate(day, records, pages):
    check(day in c.PINS and records, "收盘分区")
    close_pages.check_pages(
        date.fromisoformat(day),
        "XSHE",
        pages,
        len(records),
        kind="end_close" if day == "2024-09-30" else "close",
    )
    for page in pages:
        sql = l1_io.sql_l1_day_page(
            "daily_bar", day=day, exchange="XSHE", lower=page["lower"], upper=page["upper"], columns=COLUMNS
        )
        check(sha256(sql.encode()).hexdigest() == page["sql_sha256"], "投影或日期漂移")
    prices = {}
    for row in records:
        symbol = row["order_book_id"]
        check(
            set(row) == set(COLUMNS)
            and row["date"] == day
            and p.re.fullmatch(r"(?:00[0-3]|30[0-9])[0-9]{3}\.XSHE", symbol)
            and symbol[:6] not in prices,
            "收盘键",
        )
        prices[symbol[:6]] = _tick(_number(row["close"]))
    return {k: prices[k] for k in valid_codes(day, prices)}, aliases(prices)


def fetch_day(day):
    check(
        day in c.PINS and l1_io.default_database() == "l1" and l1_io.default_login_path() == "l2",
        "日期或网关错误",
    )
    pages = []
    df = l1_io.fetch_l1_day(
        "daily_bar",
        day=day,
        exchange="XSHE",
        ranges=close_pages.RANGES["XSHE"],
        columns=COLUMNS,
        telemetry=pages.append,
        reader=partial(l1_io.read_l1_day_page, timeout_s=8.0),
    )
    check(tuple(df.columns) == COLUMNS, "收盘字段")
    return df.astype(object).where(df.notna(), None).to_dict("records"), pages


def partition(cache, day, batch, pin=None, fetch=False):
    folder = cache / day
    check(day in c.PINS and folder.resolve() == folder.absolute(), "日切路径")
    files = list(folder.glob("*.json"))
    queried = False
    if not files and fetch and pin is None:
        records, pages = fetch_day(day)
        validate(day, records, pages)
        raw = encode(dict(**batch, day=day, market="XSHE", records=records, pages=pages))
        path = folder / (sha256(raw).hexdigest() + ".json")
        commit_bytes(path, raw)
        files = [path]
        queried = True
    check(len(files) == 1 and not files[0].is_symlink(), "收盘片缺失或冲突")
    file = files[0]
    check(pin is None or pin == file.stem, "收盘片签收")
    doc = p._pinned(file, file.stem, sealed=False)
    check(
        doc["day"] == day and doc["market"] == "XSHE" and all(doc[k] == v for k, v in batch.items()),
        "收盘批次",
    )
    prices, mapping = validate(day, doc["records"], doc["pages"])
    meta = {
        "sha256": file.stem,
        "rows": len(prices),
        "pages": len(doc["pages"]),
        "bytes": sum(row["bytes_read"] for row in doc["pages"]),
        "sql_sha256": [row["sql_sha256"] for row in doc["pages"]],
    }
    if fetch:
        print(json.dumps(dict(day=day, queried=queried, **meta)), flush=True)
    return prices, mapping, meta


def acquire(cache):
    check(cache.resolve() == cache.absolute(), "缓存路径")
    manifest = cache / "manifest.json"
    batch_file = cache / "batch.json"
    check(not batch_file.is_symlink() and not manifest.is_symlink(), "清单路径")
    if manifest.exists():
        pin = file_sha256(manifest)
        load_closes(cache, pin)
        return pin
    if not batch_file.exists():
        commit_bytes(
            batch_file, encode({"provider": "DorisL1", "fetched_at": datetime.now(UTC).isoformat()})
        )
    batch = json.loads(batch_file.read_bytes())
    check(batch["provider"] == "DorisL1" and batch["fetched_at"], "批次来源")
    days = {day: partition(cache, day, batch, fetch=True)[2] for day in c.PINS}
    commit_bytes(manifest, encode({"batch": batch, "days": days}))
    return file_sha256(manifest)


def load_closes(cache, pin):
    check(cache.resolve() == cache.absolute(), "缓存路径")
    manifest = p._pinned(cache / "manifest.json", pin, sealed=False)
    batch = manifest["batch"]
    check(
        batch["provider"] == "DorisL1" and batch["fetched_at"] and set(manifest["days"]) == set(c.PINS),
        "批次签收",
    )
    check(
        not (cache / "batch.json").is_symlink() and (cache / "batch.json").read_bytes() == encode(batch),
        "批次漂移",
    )
    data = {}
    for day in c.PINS:
        meta = manifest["days"][day]
        data[day] = partition(cache, day, batch, pin=meta["sha256"])
        check(data[day][2] == meta, "分区元数据")
    return data


def rebuild(out):
    check(BASE.resolve() == BASE, "原件路径")
    baseline = p._pinned(BASE / "summary.json", PINS["output/summary.json"], sealed=False)
    check(
        baseline["model_sha"] == c.MODEL
        and baseline["exec_sha"] == c.EXEC
        and baseline["factor_sha"] == c.FACTOR
        and baseline["prediction_receipt"] == c.RECEIPT
        and baseline["code_sha256"] == file_sha256(Path(c.__file__))
        and set(baseline["days"]) == set(c.PINS)
        and baseline["diagnostic_only"]
        and not baseline["trading_eligible"],
        "原版身份",
    )
    f = c.predictions()
    jobs = {}
    for day, (roster_pin, summary_pin) in c.PINS.items():
        args = SimpleNamespace(
            day=day,
            roster=c.ROSTERS / (day + ".json"),
            roster_sha256=roster_pin,
            summary_sha256=summary_pin,
            input=c.PROBES,
            exec_git=c.EXEC,
            synthetic=False,
        )
        check(
            (BASE / day).resolve() == BASE / day
            and (out / day).resolve() == (out / day).absolute()
            and c.PROBES.resolve() == c.PROBES,
            "分区路径",
        )
        codes = c.roster(args)
        part = f.loc[f.date.eq(day)]
        plan = c.freeze(part, codes)
        lock = c.lock_day(out / day, args, part, codes, plan)
        pin = PINS[f"output/{day}/frozen.json"]
        check(
            file_sha256(out / day / "frozen.json") == pin == baseline["days"][day]["frozen_sha256"]
            and lock == p._pinned(BASE / day / "frozen.json", pin, sealed=False),
            "排名不符",
        )
        counter = alias_check(day, part, codes, plan)
        p._publish(out / day / "counterfactual.json", counter)
        jobs[day] = (args, plan, counter)
    for day in jobs:
        pin = PINS[f"output/{day}/audit.json"]
        old = p._pinned(BASE / day / "audit.json", pin, sealed=False)
        check(
            old["day"] == day
            and old["exec_summary_sha256"] == c.PINS[day][1]
            and old["frozen_sha256"] == baseline["days"][day]["frozen_sha256"]
            and digest(old) == baseline["days"][day]["audit_sha256"] == pin,
            "原版日签收",
        )
        jobs[day] += (old["groups"],)
    return jobs


def describe(values):
    known = sum(v is not None for v in values)
    valid = known == len(values) and known > 0
    return {
        "n": len(values),
        "known": known,
        "mean": fmean(values) if valid else None,
        "sd": pstdev(values) if valid else None,
    }


METRICS = (
    "net_bp",
    "yuan_per_request",
    "open_rate",
    "carry_share_ratio",
    "carry_open_ratio",
    "carry_cost_ratio",
    "conditional_bp",
)


def diff(x, y):
    return x - y if x is not None and y is not None else None


def reconcile(plan, old, trades, prices):
    groups = {}
    for key, block in plan.items():
        rows = groups[key] = {}
        check(set(old[key]) == {g for g in block if not g.endswith("/ranking")}, "原版分组")
        for name, prior in old[key].items():
            current = mark({k: trades[k] for k in block[name]}, prices)
            current["not_submitted"] = sum(k.startswith(key[:2]) for k in trades) - len(block[name])
            current["conditional_minus_pool_bp"] = diff(
                current["conditional_bp"], old[key]["pool"]["conditional_bp"]
            )
            check(all(current[k] == v for k, v in prior.items()), "原版对账")
            rows[name] = current
        for x in rows.values():
            for metric in METRICS:
                x["delta_" + metric] = diff(x[metric], rows["pool"][metric])
            x["marked_minus_closed_bp"] = diff(x["net_bp"], x["conditional_bp"])
        for arm in c.ARMS:
            h, e, t = (rows[arm + "/" + suffix] for suffix in ("head", "extension", "top5"))
            for field in (
                "requests",
                "entry_cash_cents",
                "realized_net_1e7",
                "known_mark_cents",
                "unpriced_shares",
                "pending_shares",
                "unpriced_entry_cents",
            ):
                check(h[field] + e[field] == t[field], "头部与扩展")
            if t["comparable"]:
                check(h["net_1e7"] + e["net_1e7"] == t["net_1e7"], "估值加总")
    return groups


def summarize(cells, metrics):
    dates = list(c.PINS)
    check(set(cells) == set(dates), "四日覆盖")
    summary = {}
    for target in c.TARGETS:
        key = "00/" + target
        if key not in cells[dates[0]]:
            continue
        result = summary[target] = {}
        for name in cells[dates[0]][key]:
            group = result[name] = {}
            for label, days in (("eight", dates), ("first_three", dates[:3]), ("last", dates[3:])):
                sample = [cells[day][prefix + "/" + target][name] for day in days for prefix in c.BOARDS]
                group[label] = {k: describe([r[k] for r in sample]) for k in metrics}
            if "net_bp" in metrics:
                for day in dates:
                    for prefix in c.BOARDS:
                        row = cells[day][prefix + "/" + target][name]
                        row["deviation_from_eight_bp"] = diff(
                            row["net_bp"], group["eight"]["net_bp"]["mean"]
                        )
                        row["delta_deviation_from_eight_bp"] = diff(
                            row["delta_net_bp"], group["eight"]["delta_net_bp"]["mean"]
                        )
    return summary


def value(out, jobs, cache, pin):
    closes = load_closes(cache, pin)
    cells = {}
    notes = {}
    for day, (args, plan, counter, old) in jobs.items():
        prices, seen, meta = closes[day]
        trades = c.read_trades(args)
        cells[day] = reconcile(plan, old, trades, prices)
        wrong = trades.get(_NEW[1])
        notes[day] = {
            "probe": aliases(trades),
            "wrong_period_probe_opened": int(bool(wrong and wrong.entry.shares)),
            "wrong_period_probe_shares": wrong.entry.shares if wrong else 0,
            "close": seen,
            "close_receipt": meta,
            "frozen_sha256": file_sha256(out / day / "frozen.json"),
            "counterfactual_sha256": digest(counter),
            "verified_audit_sha256": PINS[f"output/{day}/audit.json"],
        }
    stats = summarize(cells, [*METRICS, *("delta_" + k for k in METRICS), "marked_minus_closed_bp"])
    for day, groups in cells.items():
        report = dict(day=day, groups=groups, **notes[day])
        p._publish(out / day / "value.json", report)
        notes[day]["value_sha256"] = digest(report)
    summary = {
        "days": notes,
        "code_sha256": file_sha256(Path(__file__)),
        "baseline_revision": BASE_REV,
        "signed_baseline": PINS,
        "capacity_revision": CAPACITY,
        "factor_revision": c.FACTOR,
        "reference_sha256": pin,
        "execution_revision": c.EXEC,
        "model_revision": c.MODEL,
        "diagnostic_only": True,
        "trading_eligible": False,
        "non_account": True,
        "raw_close": True,
        "preopen_verified": False,
        "source_received_proven": False,
        "exit_definition_matches_target": False,
        "alias_policy": "preserve original rows, no transfer, drop-only counterfactual",
        "direction": "XSHE buy",
        "decision_ns": c.D,
        "exit_ns": costs.EXIT,
        "units": {
            "money": "1e-7 yuan unless cents or yuan named",
            "bp": "actual entry cash",
            "sd": "population",
        },
        "equal_cells": stats,
    }
    p._publish(out / "summary.json", summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--fetch", action="store_true")
    actions.add_argument("--value", metavar="MANIFEST_SHA256")
    args = parser.parse_args(argv)
    out = ROOT / "output"
    cache = ROOT / "anchors/raw/reference"
    check(out.resolve() == out and cache.resolve() == cache, "根目录重定向")
    jobs = rebuild(out)
    if args.fetch:
        print(json.dumps({"reference_sha256": acquire(cache)}))
    else:
        print(json.dumps({"summary_sha256": digest(value(out, jobs, cache, args.value))}))


if __name__ == "__main__":
    main()
