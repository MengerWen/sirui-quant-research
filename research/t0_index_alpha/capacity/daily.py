"""中证 2000 四个单日切片，一日预热，三个交易日核对。"""

import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path

from . import _CHANGE, _NEW, _OLD, _digest, _exchange_stock, _stamp
from .coverage import _stock, _weights
from .day_source import INDEX, RQSource, commit_bytes, encode, read_day

WINDOWS = {
    "rename": ("2025-02-13", "2025-02-14", "2025-02-17", "2025-02-18"),
    "june": ("2025-06-12", "2025-06-13", "2025-06-16", "2025-06-17"),
    "december": ("2024-12-12", "2024-12-13", "2024-12-16", "2024-12-17"),
}
CUTOFF_NS = 33900 * 10**9 - 1
OPEN_NS = 34200 * 10**9


def _identity(symbol, doc):
    stock = _exchange_stock(
        _stock(symbol), date.fromisoformat(doc["date"]), doc["code_space"]
    )
    # 跨日集合比较保留连续证券身份。交易所代码仍由对应日原件提供。
    return _OLD if stock == _NEW else stock


def _members(doc):
    if doc is None:
        return None
    names = doc["members"]
    if any(not s.endswith((".XSHE", ".XSHG")) for s in names):
        return None
    ids = {_identity(s, doc) for s in names}
    if not ids or len(ids) != len(names) or len(ids) != doc.get("expected_count", 2000):
        return None
    return ids


def _match(members, doc):
    report = {"available": False, "snapshot": doc["date"] if doc else None}
    if members is None or doc is None:
        report["reason"] = "missing_members" if members is None else "missing_weights"
        return report
    data = doc["data"]
    unsupported = sum(
        not row["order_book_id"].endswith((".XSHE", ".XSHG")) for row in data
    )
    if unsupported:
        report.update(
            rows=len(data), unsupported=unsupported, reason="unsupported_exchange"
        )
        return report
    keys = {_identity(row["order_book_id"], doc) for row in data}
    report.update(
        rows=len(data),
        duplicates=len(data) - len(keys),
        matched=len(members & keys),
        missing_members=len(members - keys),
        extra_members=len(keys - members),
    )
    try:
        values = [Decimal(str(row.get("weight"))) for row in data]
        report.update(
            zero=sum(n.is_zero() for n in values),
            nonpositive_or_invalid=sum(not n.is_finite() or n <= 0 for n in values),
        )
        if report["nonpositive_or_invalid"]:
            report["reason"] = "nonpositive_or_invalid"
            return report
        report["raw_sum"] = str(sum(values))
        weights = _weights(data, doc["weight_unit"])
        if any(w <= 0 for _, w in weights):
            raise ValueError("weight_precision")
    except (ValueError, InvalidOperation, KeyError) as exc:
        report["reason"] = (
            "weight_sum_or_precision"
            if isinstance(exc, ValueError)
            else "invalid_weight"
        )
        return report
    if keys != members or len(data) != len(keys):
        report["reason"] = "membership_mismatch"
        return report
    canonical = sorted((_OLD if stock == _NEW else stock, w) for stock, w in weights)
    report.update(
        available=True,
        weight_sha256=doc["sha256"],
        value_sha256=sha256(encode(canonical)).hexdigest(),
    )
    return report


def _clocks(doc, day, kind):
    if doc is None:
        return [kind]
    fields = [
        "published",
        "received",
        "effective",
        "valid_through",
        "clock_proof_sha256",
    ]
    missing = [
        f"{kind}.{k}"
        for k in fields
        if not doc.get(k)
        or (
            k in fields[:3]
            and (
                not isinstance(doc[k], (list, tuple))
                or len(doc[k]) != 2
                or None in doc[k]
            )
        )
    ]
    if missing:
        return missing

    def stamp(k):
        iso, ns = doc[k]
        return _stamp((date.fromisoformat(iso), ns))

    try:
        published, received, effective = map(stamp, fields[:3])
        valid_through = date.fromisoformat(doc["valid_through"])
    except (ValueError, TypeError):
        return [kind + ".invalid_clock"]
    if not _digest(doc["clock_proof_sha256"]) or not _digest(doc["sha256"]):
        return [kind + ".invalid_digest"]
    if not (
        published <= received <= (day, CUTOFF_NS)
        and effective <= (day, OPEN_NS)
        and day <= valid_through
    ):
        return [kind + ".outside_window"]
    return []


def _advance(state, report, day, members, changed):
    if changed:
        state["pending"].append(day)
    action = "wait"
    if report["available"]:
        if state["members"] == members:
            action = "hold"
        else:
            action = "initialize" if state["members"] is None else "replace"
            state.update(
                members=members,
                snapshot=report["snapshot"],
                sha256=report["weight_sha256"],
            )
    report.update(
        action=action,
        target_snapshot=state.get("snapshot"),
        target_sha256=state.get("sha256"),
        events=list(state["pending"]),
        candidate_open=day if action in ("initialize", "replace") else None,
    )
    if report["available"]:
        state["pending"].clear()
    return report


def _lineage(doc):
    if doc is None:
        return {"status": "missing"}
    return {
        "rows": len(doc["members"] if doc["kind"] == "members" else doc["data"]),
        **{
            k: doc.get(k)
            for k in (
                "date",
                "kind",
                "provider",
                "blob",
                "path",
                "expected_count",
                "sha256",
                "code_space",
                "weight_unit",
                "published",
                "received",
                "effective",
                "valid_through",
                "clock_proof_sha256",
                "source_create_time",
                "retrieved_utc",
                "sdk",
                "quota_before",
                "quota_after",
            )
        },
    }


def run_window(window, load):
    dates = [date.fromisoformat(d) for d in WINDOWS[window]]
    sources = []
    rows = []
    strict = {"members": None, "pending": []}
    prior = {"members": None, "pending": []}
    previous = None
    yesterday = None
    previous_strict = None
    for pos, day in enumerate(dates):
        iso = day.isoformat()
        roster = load(day, "members")
        current = load(day, "weights")
        members = _members(roster)
        sources.append(
            {
                "date": iso,
                "members": _lineage(roster),
                "weights": _lineage(current),
                "roster_valid": members is not None,
                "roster_rows": len(roster["members"]) if roster is not None else None,
                "daily_check": _match(members, current),
            }
        )
        missing_roster = _clocks(roster, day, "members")
        if pos:
            known = members is not None and previous is not None
            changed = known and previous != members
            event = {
                "known": known,
                "added": len(members - previous) if known else None,
                "removed": len(previous - members) if known else None,
                "renamed": int(known and day == _CHANGE and _OLD in members & previous),
                "effective_date": iso if changed else None,
            }
            diagnostic = _advance(
                prior, _match(members, yesterday), iso, members, changed
            )
            today_missing = _clocks(current, day, "weights")
            missing = missing_roster + today_missing
            if not missing:
                decision = _match(members, current)
            elif not missing_roster and not _clocks(yesterday, day, "weights"):
                decision = _match(members, yesterday)
                decision["current_gaps"] = today_missing
            else:
                decision = {"available": False, "missing": missing}
            strict_change = (
                not missing_roster
                and members is not None
                and previous_strict is not None
                and members != previous_strict
            )
            rows.append(
                {
                    "date": iso,
                    "membership": event,
                    "strict": _advance(strict, decision, iso, members, strict_change),
                    "prior_day": diagnostic,
                }
            )
        previous_strict = members if not missing_roster else None
        previous = members
        yesterday = current
    return {
        "schema": "csi2000-day-v1",
        "index": INDEX,
        "window": window,
        "cutoff_ns": CUTOFF_NS,
        "assumption": "effective_roster_and_previous_session_weights_known_before_open",
        "daily_api": "index_weights_ex",
        "source_days": len(dates),
        "decision_days": len(rows),
        "candidate_open_ns": OPEN_NS,
        "sources": sources,
        "days": rows,
        "coverage": {
            k: sum(r[k]["available"] for r in rows) for k in ("strict", "prior_day")
        },
        "observed_membership_days": sum(s["roster_valid"] for s in sources),
        "pending_events": {"strict": strict["pending"], "prior_day": prior["pending"]},
        "observed_weight_days": sum(
            s["weights"].get("sha256") is not None and s["weights"].get("rows", 0) > 0
            for s in sources
        ),
        "distinct_matched_values": len(
            {
                s["daily_check"]["value_sha256"]
                for s in sources
                if s["daily_check"]["available"]
            }
        ),
        "matched_weight_days": sum(s["daily_check"]["available"] for s in sources),
    }


def _synthetic(day, kind):
    iso = day.isoformat()
    symbols = [f"{600000 + n:06d}.XSHG" for n in range(1000)]
    symbols.extend(f"{n:06d}.XSHE" for n in range(1, 999))
    symbols.append("300114.XSHE" if day < _CHANGE else "302132.XSHE")
    changed = "2024-12-16" <= iso <= "2024-12-17" or iso >= "2025-06-16"
    symbols.append("301002.XSHE" if changed else "301001.XSHE")
    item = {
        "date": iso,
        "index": INDEX,
        "kind": kind,
        "code_space": "exchange",
        "provider": "synthetic",
        "expected_count": 2000,
    }
    if kind == "members":
        item["members"] = symbols
    else:
        item.update(
            weight_unit="fraction",
            data=[
                {"order_book_id": s, "weight": "0.0004" if n < 1000 else "0.0006"}
                for n, s in enumerate(symbols)
            ],
        )
    if day.month in (6, 12):
        late = iso in ("2024-12-16", "2025-06-16") and kind == "weights"
        item.update(
            published=[iso, 1],
            received=[iso, OPEN_NS if late else 2],
            effective=[iso, OPEN_NS],
            valid_through=iso,
            clock_proof_sha256=sha256(encode(item)).hexdigest(),
        )
    return item


def publish_window(window, mode, output, cache=None, rate=625_000):
    if mode == "synthetic":
        if cache is not None:
            raise ValueError("合成入口只使用独立夹具")
        cache = output / "fixtures"
        fetch = _synthetic
    elif mode in ("offline", "rq") and cache is not None:
        fetch = RQSource(cache, rate) if mode == "rq" else None
    else:
        raise ValueError("需要指定数据源及单日目录")

    def load(day, kind):
        item = read_day(cache, day, kind, fetch, archive=mode != "synthetic")
        if item is not None and (item["provider"] == "synthetic") != (
            mode == "synthetic"
        ):
            raise ValueError("合成与真实来源混用")
        if item and mode == "synthetic":
            item.pop("path", None)
        return item

    report = run_window(window, load)
    report["mode"] = mode
    if mode != "synthetic":
        import platform

        report["machine"] = platform.node()
        report["cache_root"] = str(cache.resolve())
    report["source_sha256"] = {
        name: sha256(
            Path(__file__).with_name(name).read_text(encoding="utf8").encode()
        ).hexdigest()
        for name in ("daily.py", "day_source.py", "coverage.py", "__init__.py")
    }
    path = output / f"{window}-{mode}.json"
    commit_bytes(path, encode(report))
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", choices=WINDOWS, required=True)
    parser.add_argument("--mode", choices=("synthetic", "offline", "rq"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--rate", type=int, default=625_000)
    args = parser.parse_args()
    try:
        path = publish_window(
            args.window, args.mode, args.output, args.cache, args.rate
        )
    except Exception as exc:  # noqa: BLE001 -- SDK 异常仅允许输出类型
        # 供应商异常可能含连接信息。
        raise SystemExit(f"日切未完成 ({type(exc).__name__})") from None
    print(
        encode(
            {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}
        ).decode()
    )


if __name__ == "__main__":
    main()
