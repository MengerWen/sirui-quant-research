"""Audit retained event-time GAP evidence without querying Doris."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pandas as pd

from algobench.artifact_io import ObjectPublication, sha256
from algobench.formal.preregister import load_preregister_document
import factor_candidates_batch4 as math4
import factor_candidates_batch4_selected_source as selected
import factor_candidates_batch4_sources as sources
import run_factor_candidates_batch4 as runner

REPAIR_ROOT = runner.ROOT / "batch4c/fc-batch4c-20261107-r01"
REGISTRY = sources.REPO / "PLAN/factor_preregister_candidates_batch4c_round21_v1.yaml"
EVENT_FIELDS = ("event_auction", "event_auction_ambiguous", "event_bid", "event_ask",
                "event_bid_qty", "event_ask_qty", "event_book_age_seconds")


def select_events(frame, choices):
    """Keep the registered identity and the immutable endpoint evidence."""
    mask = pd.Series(True, index=frame.index)
    for (day, market), choice in choices.items():
        affected = frame.date.eq(day) & frame.market.eq(market)
        identity = choice["source_time_basis"] + "|" + choice["run_id"]
        mask &= ~affected | frame.source_identity.eq(identity)
    return frame.loc[mask].copy()


def event_evidence(frame):
    """Separate retained endpoints from absent event-side missing-reason evidence."""
    formal = frame.loc[frame.date.ge(sources.FORMAL_FIRST)]
    missing_fields = sorted(set(EVENT_FIELDS) - set(frame.columns))
    if missing_fields or formal.empty:
        scope = formal.groupby(["date", "market"]).agg(
            stocks=("code", "size"), first_code=("code", "min"), last_code=("code", "max"))
        return dict(missing_fields=missing_fields if len(formal) else [], formal_rows=len(formal),
                    missing_event_rows=len(formal) if missing_fields else 0,
                    requery_scope=scope.reset_index().assign(kind="event_endpoints").to_dict("records"))
    auction = formal.event_auction.to_numpy(float)
    age = formal.event_book_age_seconds.to_numpy(float)
    book = formal[["event_bid", "event_ask", "event_bid_qty", "event_ask_qty"]].to_numpy(float)
    price_and_quantity = np.isfinite(book).all(axis=1) & (book > 0).all(axis=1) & (book[:, 1] >= book[:, 0])
    valid = price_and_quantity & np.isfinite(age) & (age > 0) & (age <= 15)
    confirmed = np.isfinite(auction) & (auction > 0) & ~formal.event_auction_ambiguous.fillna(True).to_numpy(bool)
    no_book = formal.loc[confirmed & ~valid]
    unavailable = no_book[["date", "market", "code", "source_identity", "book_reason"]].copy()
    unavailable["event_reason_identifiable"] = "event_book_reason" in formal.columns
    scope = no_book.groupby(["date", "market"]).agg(
        stocks=("code", "size"), first_code=("code", "min"), last_code=("code", "max"))
    return dict(missing_fields=[], formal_rows=len(formal), missing_event_rows=0,
                requery_scope=scope.reset_index().assign(kind="event_missing_reason").to_dict("records"),
                confirmed_auction=int(confirmed.sum()),
                event_book_rows=int(valid.sum()),
                nonpositive_event_age=int((np.isfinite(age) & (age <= 0)).sum()),
                over_15s_event_age=int((np.isfinite(age) & (age > 15)).sum()),
                partial_book_fields=int((np.isfinite(book).any(axis=1) & ~price_and_quantity).sum()),
                ambiguous_auction=int(formal.event_auction_ambiguous.fillna(False).sum()),
                unavailable=unavailable)


def audit(args):
    started = time.perf_counter()
    began = runner.moment()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=sources.REPO, text=True).strip()
    if os.name != "posix" or os.getuid() != 1005 or revision != args.revision:
        raise ValueError("the published wenjie execution identity is required")
    group = Path("/proc/self/cgroup").read_text().strip().split(":")[-1]
    scope = Path("/sys/fs/cgroup") / group.lstrip("/")
    if ((scope / "cpu.max").read_text().split() != ["200000", "100000"]
            or int((scope / "memory.max").read_text()) != 8 << 30
            or (scope / "memory.swap.max").read_text().strip() != "0"):
        raise ValueError("source audit requires its 2 CPU, 8 GiB, zero-swap guard")
    args.hot.mkdir(parents=True, exist_ok=True)
    original, repair_store = (runner.Store(root, args.hot) for root in (selected.SOURCE_ROOT, REPAIR_ROOT))
    summary, digest = original.publisher.read_json(selected.SOURCE_ROOT / "source-only-summary.json", with_sha256=True)
    if digest != selected.SUMMARY_SHA:
        raise ValueError("source-only summary SHA differs")
    choices = selected.selection_document()
    days = sorted({r["date"] for r in summary["market_days"]})
    selected.validate_inventory(summary, choices, days)
    repair, repair_sha = repair_store.publisher.read_json(REPAIR_ROOT / "source-repair/receipt.json", with_sha256=True)
    expected_repair = dict(summary_sha256=digest, selection_sha256=sha256(selected.SELECTION),
                           supplement_sha256=sha256(selected.mixed.SUPPLEMENT))
    if repair["identity"] != expected_repair:
        raise ValueError("source repair identity differs")
    registration = load_preregister_document(REGISTRY)
    base = sources.REPO / registration["replaces_registry"]
    if sha256(base) != registration["replaces_registry_sha256"]:
        raise ValueError("supplement parent registry SHA differs")
    jobs = [(original, row) for row in summary["files"]] + [(repair_store, row) for row in repair["files"]]

    def inspect(job):
        store, row = job
        frame = store.read_frame(row)
        current = select_events(frame, choices)
        result = event_evidence(current)
        result.update(file=row, columns=list(frame.columns), selected_rows=len(current),
                      partitions=current[["date", "market", "source_identity"]].drop_duplicates().to_dict("records"))
        if current.duplicated(math4.KEYS).any():
            raise ValueError("selected source repeats stock-day keys")
        return result

    results, unavailable, partitions, query_scope = [], [], set(), []
    totals = Counter()
    with ThreadPoolExecutor(max_workers=2) as executor:
        for result in executor.map(inspect, jobs):
            query_scope.extend(result.pop("requery_scope"))
            for row in result.pop("partitions"):
                key = row["date"], row["market"]
                if key in partitions:
                    raise ValueError(f"selected market-day repeats: {key}")
                partitions.add(key)
            absent = result.pop("unavailable", None)
            if absent is not None:
                unavailable.append(absent)
            for key, value in result.items():
                if isinstance(value, int):
                    totals[key] += value
            results.append(result)
    expected = {(d, m) for d in days for m in ("sse", "szse")}
    if partitions != expected:
        raise ValueError("selected source market-day coverage differs")
    absent = pd.concat(unavailable, ignore_index=True)
    groups = absent.groupby(["date", "market"]).agg(stocks=("code", "size"),
                                                    first_code=("code", "min"), last_code=("code", "max"))
    reasons = absent.groupby("book_reason", dropna=False).size().to_dict()
    missing_fields = sorted({c for r in results for c in r["missing_fields"]})
    indistinguishable = bool(len(absent) and not all("event_book_reason" in r["columns"] for r in results))
    status = "requires_source_evidence" if missing_fields or indistinguishable else "event_evidence_complete"
    query_keys = {(r["date"], r["market"]) for r in query_scope}
    history = [r for r in summary["market_days"] if (r["date"], r["market"]) in query_keys]
    query_rows = sum(r["stocks"] for r in query_scope)
    for row in query_scope:
        row["pages_at_80_codes"] = (row["stocks"] + 79) // 80
        row["pages_at_512_codes"] = (row["stocks"] + 511) // 512
    record = dict(schema="factor-candidates-batch4c-round21-source-audit-v1", status=status,
        started_at=began, completed_at=runner.moment(), wall_seconds=time.perf_counter()-started,
        code_sha=revision, interpreter=sys.executable, argv=sys.argv, scope=str(scope),
        source_summary_sha256=digest, source_repair_sha256=repair_sha, registry_sha256=sha256(REGISTRY),
        selection_sha256=sha256(selected.SELECTION), supplement_sha256=sha256(selected.mixed.SUPPLEMENT),
        source_files=len(jobs), source_bytes=sum(r["bytes"] for _, r in jobs), verified_files=results,
        totals=dict(totals), source_days=len(days), selected_market_days=len(partitions),
        event_missing_fields=missing_fields, missing_event_book_reason=indistinguishable,
        confirmed_auction_without_fresh_event_book=len(absent),
        legacy_book_reasons={str(k): int(v) for k, v in reasons.items()},
        affected_market_days=groups.reset_index().to_dict("records"),
        requery_scope=query_scope, requery_market_days=len(query_keys), requery_stock_days=query_rows,
        requery_pages_at_80_codes=sum(r["pages_at_80_codes"] for r in query_scope),
        requery_pages_at_512_codes=sum(r["pages_at_512_codes"] for r in query_scope),
        historical_same_market_days=dict(query_count=sum(r["query_count"] for r in history),
            read_rows=sum(r["read_rows"] for r in history), bytes_read=sum(r["bytes_read"] for r in history),
            interpretation="Historical wider-window reads; not a measured forecast for the new windows."),
        doris_new_queries=0, doris_new_rows=0, doris_new_bytes=0,
        reasons=(["Single-source reductions retained CORE_FIELDS and omitted event endpoints."] if missing_fields else [])
            + (["Retained event endpoints do not distinguish one-sided, stale, invalid and absent books."]
               if indistinguishable else []),
        retention=dict(policy="long_term_no_lifecycle_retirement", decision="用户 2026-11-07 确认",
                       roots=[str(selected.SOURCE_ROOT), str(REPAIR_ROOT / "source-repair")]))
    store = runner.Store(args.root, args.hot)
    proof = store.json("source-audit.json", record)
    print(json.dumps(dict(status=status, proof=proof, totals=dict(totals),
                         affected_market_days=len(groups), affected_stock_days=len(absent),
                         requery_market_days=len(query_keys), requery_stock_days=query_rows,
                         legacy_book_reasons=record["legacy_book_reasons"])), flush=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--hot", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    if (args.root != runner.ROOT / "batch4c/fc-batch4c-20261107-r03"
            or args.hot.parent != Path("/tmp") or not args.hot.name.startswith("wenjie-fc-round20-gap-round21-")):
        parser.error("use the new r03 result root and this task's dedicated hot directory")
    audit(args)


if __name__ == "__main__":
    main()
