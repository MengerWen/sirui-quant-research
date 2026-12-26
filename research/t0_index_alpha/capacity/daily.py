"""中证 2000 四个单日切片，一日预热，三个交易日核对。"""

import argparse
import re
from datetime import date
from hashlib import sha256
from pathlib import Path

from . import _CHANGE, _OLD, _digest, _stamp
from .day_source import INDEX, JUNE, RQSource, _legacy, commit_bytes, encode, read_day
from .quality import (
    _match,
    _members,
    june_zero_check,
    roster_check,
)
from .quality import compare_archive as compare_snapshots

WINDOWS = {
    "rename": ("2025-02-13", "2025-02-14", "2025-02-17", "2025-02-18"),
    "june": JUNE,
    "december": ("2024-12-12", "2024-12-13", "2024-12-16", "2024-12-17"),
}
CUTOFF_NS = 33900 * 10**9 - 1
OPEN_NS = 34200 * 10**9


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
                "coverage_scope",
                "coverage_proof_sha256",
                "weight_unit_basis",
                "unit_proof_sha256",
                "response_shape",
                "sdk_source_sha256",
                "sdk_connection_sha256",
                "rate",
                "request_start",
                "request_end",
                "response_date",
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
        check = roster_check(roster, members)
        proven = members if check["scope"] == "full_index" else None
        same_day = _match(members, current, coverage=check)
        sources.append(
            {
                "date": iso,
                "members": _lineage(roster),
                "weights": _lineage(current),
                "roster_valid": members is not None,
                "roster_check": check,
                "roster_rows": len(roster["members"]) if roster is not None else None,
                "daily_check": same_day,
            }
        )
        missing_roster = _clocks(roster, day, "members")
        if pos:
            known = proven is not None and previous is not None
            changed = known and previous != members
            event = {
                "known": known,
                "added": len(members - previous) if known else None,
                "removed": len(previous - members) if known else None,
                "renamed": int(known and day == _CHANGE and _OLD in members & previous),
                "effective_date": iso if changed else None,
            }
            prior_check = _match(members, yesterday, coverage=check)
            diagnostic = _advance(prior, prior_check.copy(), iso, members, changed)
            today_missing = _clocks(current, day, "weights")
            missing = missing_roster + today_missing
            if not missing:
                decision = same_day.copy()
            elif not missing_roster and not _clocks(yesterday, day, "weights"):
                decision = prior_check
                decision["current_gaps"] = today_missing
            else:
                decision = {"available": False, "missing": missing}
            strict_change = (
                not missing_roster
                and proven is not None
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
        previous_strict = proven if not missing_roster else None
        previous = proven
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
        item.update(
            members=symbols,
            coverage_scope="full_index",
            coverage_proof_sha256=sha256(encode([iso, symbols])).hexdigest(),
        )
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


def publish_window(
    window, mode, output, cache=None, rate=625_000, *, compare_archive=False
):
    if compare_archive and (mode != "rq" or window != "june"):
        raise ValueError("仅支持六月同日接口对照")
    if mode == "synthetic":
        if cache is not None:
            raise ValueError("合成入口只使用独立夹具")
        cache = output / "fixtures"
        fetch = _synthetic
    elif mode in ("offline", "rq") and cache is not None:
        if mode == "rq" and window != "june":
            raise ValueError("实取仅限六月四个单日")
        fetch = RQSource(cache, rate) if mode == "rq" else None
    else:
        raise ValueError("需要指定数据源及单日目录")

    weights = {}

    def load(day, kind):
        item = read_day(
            cache, day, kind, fetch, archive=mode != "synthetic" and not compare_archive
        )
        if item is not None and (item["provider"] == "synthetic") != (
            mode == "synthetic"
        ):
            raise ValueError("合成与真实来源混用")
        if item and mode == "synthetic":
            item.pop("path", None)
        if kind == "weights" and window == "june":
            weights[day.isoformat()] = item
        return item

    report = run_window(window, load)
    if compare_archive:
        report["archive_comparison"] = compare_snapshots(
            _legacy(date(2025, 6, 16)), weights["2025-06-16"]
        )
    if window == "june":
        report["june16"] = june_zero_check(weights)
    if mode == "rq":
        for source in report["sources"]:
            for kind in ("members", "weights"):
                reason = fetch.reasons.get((source["date"], kind))
                if reason:
                    source[kind]["reason"] = reason
    report["mode"] = mode
    if mode != "synthetic":
        import platform

        report["machine"] = platform.node()
        report["cache_root"] = str(cache.resolve())
    report["source_sha256"] = {
        name: sha256(
            Path(__file__).with_name(name).read_text(encoding="utf8").encode()
        ).hexdigest()
        for name in (
            "daily.py",
            "day_source.py",
            "quality.py",
            "coverage.py",
            "__init__.py",
        )
    }
    path = output / f"{window}-{mode}.json"
    commit_bytes(path, encode(report))
    commit_bytes(output / f"{window}-{mode}-anonymous.json", encode(anonymous(report)))
    return path


def anonymous(report):
    """仅返回按日聚合和可核查的响应字段，原始来源位置留在本机。"""
    result = {
        k: report[k]
        for k in (
            "schema",
            "index",
            "mode",
            "window",
            "assumption",
            "coverage",
            "source_sha256",
            "observed_membership_days",
            "observed_weight_days",
            "matched_weight_days",
            "days",
            "cutoff_ns",
            "candidate_open_ns",
        )
    }
    if "archive_comparison" in report:
        result["archive_comparison"] = report["archive_comparison"]
    if "june16" in report:
        result["june16"] = report["june16"]
    result["sources"] = []
    for source in report["sources"]:
        row = {k: source[k] for k in ("date", "daily_check", "roster_check")}
        for kind in ("members", "weights"):
            meta = source[kind]
            summary = {
                k: meta.get(k)
                for k in (
                    "rows",
                    "sha256",
                    "blob",
                    "sdk_source_sha256",
                    "sdk_connection_sha256",
                    "rate",
                    "request_start",
                    "request_end",
                    "response_date",
                    "response_shape",
                    "weight_unit_basis",
                    "unit_proof_sha256",
                    "coverage_proof_sha256",
                    "clock_proof_sha256",
                    "expected_count",
                    "published",
                    "received",
                    "effective",
                    "valid_through",
                    "retrieved_utc",
                )
            }
            if "reason" in meta:
                summary["reason"] = meta["reason"]
            summary["api"] = (
                meta.get("provider")
                if meta.get("provider")
                in (
                    "index_components",
                    "index_weights_ex",
                    "archived_index_weights_ex",
                    "synthetic",
                )
                else None
            )
            sdk = meta.get("sdk")
            if isinstance(sdk, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,4}", sdk):
                summary["sdk"] = sdk
            summary["has_source_creation"] = bool(meta.get("source_create_time"))
            summary["status"] = "observed" if meta.get("sha256") else "missing"
            before, after = meta.get("quota_before"), meta.get("quota_after")
            if before is not None and after is not None:
                summary["quota_delta"] = before - after
            row[kind] = summary
        result["sources"].append(row)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", choices=WINDOWS, required=True)
    parser.add_argument("--mode", choices=("synthetic", "offline", "rq"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--rate", type=int, default=625_000)
    parser.add_argument("--compare-archive", action="store_true")
    args = parser.parse_args()
    try:
        path = publish_window(
            args.window,
            args.mode,
            args.output,
            args.cache,
            args.rate,
            compare_archive=args.compare_archive,
        )
    except Exception as exc:  # noqa: BLE001 -- SDK 异常仅允许输出类型
        # 供应商异常可能含连接信息。
        raise SystemExit(f"日切未完成 ({type(exc).__name__})") from None
    public = path.with_name(path.stem + "-anonymous.json")
    print(
        encode(
            {
                "path": str(path),
                "sha256": sha256(path.read_bytes()).hexdigest(),
                "anonymous_sha256": sha256(public.read_bytes()).hexdigest(),
            }
        ).decode()
    )


if __name__ == "__main__":
    main()
