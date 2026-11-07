"""Complete the event-time GAP contract from retained and authorized supplemental inputs."""
from __future__ import annotations

import argparse
from collections import Counter
from functools import partial
import hashlib
import inspect
from itertools import islice
import json
from math import isfinite
import os
from pathlib import Path
from statistics import median
import sys
import time
import traceback
from unittest.mock import patch

import numpy as np
import pandas as pd
import pyarrow as pa

from algobench.artifact_io import ObjectPublication, sha256
from algobench.factor_candidates_batch1a import history_z, industry_relative
from algobench.factor_candidates_gap import normalized_snapshots
from algobench.formal.preregister import load_preregister_document
from factor_candidates_batch3a import NUMERIC, COLUMNS, bbo, canonical_page
import factor_candidates_batch4 as math4
import factor_candidates_batch4_identity_source as mixed
import factor_candidates_batch4_selected_source as selected
import factor_candidates_batch4_sources as sources
import run_factor_candidates_batch4 as runner
import verify_factor_candidates_batch4 as verify
from check_factor_candidates_batch4_round21 import EVENT_FIELDS, REPAIR_ROOT, REGISTRY, select_events
from snapshot import io as gateway
from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan
from snapshot.external_snapshot import external_gateway

AUDIT_SHA = "2c123ec061a88a7e34d71c5d40dfdaa0db49d4db15a3d8703b6777283ead8f4e"
REGISTRY_SHA = "98aa0cca2600f8e08b5e7b3a8e06ada5f4f9078b9b0dfa58157445537f53a9ce"
RESULT_ROOT = runner.ROOT / "batch4c/fc-batch4c-20261107-r03"
R02 = runner.ROOT / "batch4c/fc-batch4c-20261107-r02"
EVENT_COLUMNS = ["auction", "midpoint", "book_reason", "auction_event_time", "book_event_time",
                 "book_age_seconds"]
_FETCH = _HISTORY = None


def reduce_events(raw, day, codes):
    """Select event-time endpoints with the frozen auction and book validity rules."""
    f = canonical_page(raw, day)
    cutoff, opening_end = pd.Timestamp(day + " 09:35"), pd.Timestamp(day + " 09:30")
    tail = cutoff - pd.Timedelta(seconds=15)
    times = f.source_event_time
    auction, ambiguous = sources.event_auction_evidence(f, pd.Timestamp(day + " 09:25"), opening_end)
    if ambiguous:
        raise ValueError(f"inconsistent pre-continuous opening match state: {day}/{sorted(ambiguous)[:5]}")
    matches = f.loc[times.ge(pd.Timestamp(day + " 09:25")) & times.lt(opening_end)
                    & np.isfinite(f.total_volume) & f.total_volume.gt(0)]
    at = matches.groupby("code", sort=False).tail(1).set_index("code").source_event_time.to_dict()
    recent = f.loc[times.ge(tail) & times.lt(cutoff)]
    valid, bid, ask, _, _ = bbo(recent)
    bilateral = recent.loc[valid & bid & ask].groupby("code", sort=False).tail(1).set_index("code")
    one = set(recent.loc[valid & (bid ^ ask), "code"])
    recent_codes = set(recent.code)
    prior = f.loc[times.lt(tail)]
    pv, pb, pq, _, _ = bbo(prior)
    stale = set(prior.loc[pv & pb & pq, "code"])
    ov, ob, oa, _, _ = bbo(f)
    observed = f.loc[ov & ob & oa].groupby("code", sort=False).tail(1).set_index("code")
    rows = []
    for code in codes:
        mid, stamp, age = np.nan, pd.NaT, np.nan
        book_values = dict.fromkeys(("event_bid", "event_ask", "event_bid_qty", "event_ask_qty"),np.nan)
        if code in observed.index:
            last = observed.loc[code]
            stamp, age = last.source_event_time, (cutoff-last.source_event_time).total_seconds()
            book_values = dict(zip(book_values,(last.bid_price_1,last.ask_price_1,last.bid_qty_1,last.ask_qty_1)))
        if code in bilateral.index:
            row = bilateral.loc[code]
            mid, stamp = (row.bid_price_1 + row.ask_price_1) / 2, row.source_event_time
            age, reason = (cutoff - stamp).total_seconds(), "valid"
        else:
            reason = ("one_sided" if code in one else "invalid_book" if code in recent_codes
                      else "stale_observed_book" if code in stale else "no_fresh_frame")
        rows.append(dict(date=day, code=code, auction=auction.get(code, np.nan), midpoint=mid,
                         book_reason=reason, auction_event_time=at.get(code, pd.NaT),
                         book_event_time=stamp, book_age_seconds=age, **book_values))
    result = pd.DataFrame(rows)
    for col in ("auction_event_time", "book_event_time"):
        result[col] = pd.to_datetime(result[col])
    return result


def scalar_endpoint(raw, day, code):
    """Independent row-by-row endpoint selection over canonical source observations."""
    f = canonical_page(raw.loc[raw.code.eq(code)], day)
    cutoff = pd.Timestamp(day + " 09:35")
    auction, last, recent, one, stale = [], None, False, False, False
    for row in f.itertuples():
        stamp = row.source_event_time
        if pd.Timestamp(day + " 09:25") <= stamp < pd.Timestamp(day + " 09:30"):
            if isfinite(row.total_volume) and row.total_volume > 0:
                auction.append((row.open_price, row.total_volume))
        if not stamp < cutoff:
            continue
        values = (row.bid_price_1, row.ask_price_1, row.bid_qty_1, row.ask_qty_1)
        bp, ap = values[0] > 0 and values[2] > 0, values[1] > 0 and values[3] > 0
        be, ae = values[0] == 0 and values[2] == 0, values[1] == 0 and values[3] == 0
        valid = (all(map(isfinite, values)) and (bp or be) and (ap or ae) and (bp or ap)
                 and (not (bp and ap) or values[0] <= values[1]))
        fresh = cutoff - pd.Timedelta(seconds=15) <= stamp
        if fresh:
            recent = True
            one |= valid and (bp != ap)
            if valid and bp and ap:
                last = (values[0] + values[1]) / 2
        elif valid and bp and ap:
            stale = True
    price = auction[-1][0] if auction and all(v == auction[0] for v in auction) else np.nan
    if not isfinite(price) or price <= 0:
        price = np.nan
    reason = ("valid" if last is not None else "one_sided" if one else "invalid_book" if recent
              else "stale_observed_book" if stale else "no_fresh_frame")
    return price, np.nan if last is None else last, reason


def raw_audit(raw, day, code, reduced):
    oracle = scalar_endpoint(raw, day, code)
    row = reduced.loc[reduced.code.eq(code)].iloc[0]
    prefix = verify.equal(oracle[0], row.auction) and verify.equal(oracle[1], row.midpoint) and oracle[2] == row.book_reason
    fakes = []
    for stamp in (pd.Timestamp(day + " 09:35"), pd.Timestamp(day + " 09:36"), pd.Timestamp(day) + pd.Timedelta(days=1, hours=9)):
        fake = dict.fromkeys(NUMERIC, 999.)
        fake.update(code=code, source_event_time=stamp)
        fakes.append(fake)
    changed = reduce_events(pd.concat([raw, pd.DataFrame(fakes)], ignore_index=True), day, [code]).iloc[0]
    future = (verify.equal(changed.auction, row.auction) and verify.equal(changed.midpoint, row.midpoint)
              and changed.book_reason == row.book_reason)
    return dict(date=day, code=code, prefix=bool(prefix), future=bool(future))


def acquire_job(job):
    clocks, additions, samples = _FETCH
    day, market, identity, kind, codes = job
    began, cpu = time.perf_counter(), time.process_time()
    rules = dict(clocks["base_rules"])
    rules.update(clocks["by_date"].get(day, {}))
    rules.update(additions.get((day, market), {}))
    if identity not in rules:
        raise ValueError(f"unregistered selected clock: {day}/{market}/{identity}")
    basis, run_id = identity.split("|", 1)
    quote = lambda s: "'" + s.replace("'", "''") + "'"
    def sql(spec):
        return (mixed.bounded_clock_sql(spec, rules) + " AND source_time_basis = " + quote(basis)
                + " AND run_id = " + quote(run_id))
    interval = DataTimeInterval(day + (" 09:25:00" if kind == "event_endpoints" else " 09:30:00"), day + " 09:35:00")
    totals = dict.fromkeys(mixed.METRICS, 0)
    chunks, audits = [], []
    maximum = splits = 0
    page = []
    try:
        with external_gateway(day, COLUMNS, history=False, date_column="date", physical={}, clock_rules=rules), \
                patch.object(gateway, "build_select_sql", sql):
            plan = QueryPlan.for_research(day, codes, tables=("snapshot",), columns_by_table={"snapshot": COLUMNS},
                                          data_time_intervals_by_table={"snapshot": (interval,)})
            for block in plan.code_range_blocks():
                pos, width = 0, 80
                while pos < len(block):
                    page = block[pos:pos + width]
                    metrics = StreamMetrics()
                    try:
                        pieces = load_table_code_range(plan.code_range_spec("snapshot", page), arrow_threads=4, metrics=metrics)
                    finally:
                        for key in mixed.METRICS:
                            totals[key] += getattr(metrics, key)
                    maximum = max(maximum, metrics.max_completed_query_rows)
                    frame = pd.concat(list(pieces.values()), ignore_index=True) if pieces else pd.DataFrame(columns=COLUMNS)
                    decoded = int(frame.memory_usage(index=True, deep=True).sum())
                    if decoded > mixed.MAX_DECODED:
                        if len(page) == 1:
                            raise ValueError("one selected stock exceeds the decoded page budget")
                        width, splits = len(page) // 2, splits + 1
                        continue
                    if len(frame):
                        keys = frame.source_time_basis.astype(str) + "|" + frame.run_id.astype(str)
                        if not keys.eq(identity).all():
                            raise ValueError("query returned an identity outside the registered selection")
                        frame = normalized_snapshots(frame, rules)
                    else:
                        frame["source_event_time"] = pd.to_datetime(frame.source_event_time)
                    result = reduce_events(frame, day, page)
                    result["market"], result["source_identity"] = market, identity
                    if samples.get(day) in page:
                        audits.append(raw_audit(frame, day, samples[day], result))
                    chunks.append(result)
                    pos += len(page)
                    width = max(1, min(512, width * 2,
                        int(800_000 * len(page) / max(1, metrics.read_rows)),
                        int((48 << 20) * len(page) / max(1, metrics.bytes_read)),
                        int(mixed.MAX_DECODED * len(page) / max(1, decoded))))
        table = pd.concat(chunks, ignore_index=True)
        proof = dict(date=day, market=market, source_identity=identity, kind=kind, stocks=len(codes),
                     **totals, max_page_rows=maximum, decoded_splits=splits, audits=audits,
                     wall_seconds=time.perf_counter()-began, cpu_seconds=time.process_time()-cpu)
        print(json.dumps(dict(stage="gap_source_day", **{k:proof[k] for k in
            ("date", "market", "kind", "stocks", "query_count", "read_rows", "bytes_read", "wall_seconds")})), flush=True)
        return table, proof
    except Exception as error:
        raise RuntimeError(json.dumps(dict(stage="gap_source_day", date=day, market=market, kind=kind,
            source_identity=identity, page_first=page[0] if page else None, page_last=page[-1] if page else None,
            telemetry=totals, error=str(error)))) from error


def retained_inputs(store, hot):
    audit, digest = store.publisher.read_json(store.root / "source-audit.json", with_sha256=True)
    if digest != AUDIT_SHA:
        raise ValueError("signed source audit differs")
    choices, frames = selected.selection_document(), []
    for entry in audit["verified_files"]:
        row = entry["file"]
        source_root = selected.SOURCE_ROOT if Path(row["path"]).is_relative_to(selected.SOURCE_ROOT) else REPAIR_ROOT
        frame = select_events(runner.Store(source_root, hot).read_frame(row), choices)
        frame = frame.loc[frame.date.ge(sources.FORMAL_FIRST)].copy()
        for field in EVENT_FIELDS:
            if field not in frame:
                frame[field] = False if field == "event_auction_ambiguous" else np.nan
        frame["needs_endpoints"] = bool(entry["missing_fields"])
        frames.append(frame[[*math4.KEYS, "market", "source_identity", *EVENT_FIELDS, "needs_endpoints"]])
    raw = pd.concat(frames, ignore_index=True)
    if raw.duplicated(math4.KEYS).any() or len(raw) != audit["totals"]["formal_rows"]:
        raise ValueError("retained formal source keys differ from the signed audit")
    return raw, audit


def jobs_and_base(raw):
    base = raw.loc[~raw.needs_endpoints].copy()
    base["auction"] = base.event_auction
    valid = (base[["event_bid", "event_ask", "event_bid_qty", "event_ask_qty"]].gt(0).all(axis=1)
             & base.event_ask.ge(base.event_bid) & base.event_book_age_seconds.gt(0) & base.event_book_age_seconds.le(15))
    base["midpoint"] = ((base.event_bid + base.event_ask)/2).where(valid)
    base["book_reason"] = np.where(valid, "valid", "no_fresh_frame")
    base["book_age_seconds"] = base.event_book_age_seconds
    base["book_event_time"] = pd.to_datetime(base.date + " 09:35") - pd.to_timedelta(base.book_age_seconds, unit="s")
    base["auction_event_time"] = pd.NaT
    if base.event_auction_ambiguous.fillna(False).any():
        raise ValueError("retained event auction is ambiguous")
    need_reason = base.auction.gt(0) & base.midpoint.isna()
    targets = pd.concat([raw.loc[raw.needs_endpoints].assign(kind="event_endpoints"),
                         base.loc[need_reason].assign(kind="event_missing_reason")], ignore_index=True)
    jobs = []
    for (day, market, identity, kind), group in targets.groupby(["date", "market", "source_identity", "kind"], sort=True):
        jobs.append((day, market, identity, kind, sorted(group.code)))
    if sum(len(j[-1]) for j in jobs) != 3510245 or len(jobs) != 1366:
        raise ValueError("authorized supplemental query scope differs from the audit")
    return jobs, base


def job_key(job):
    return dict(date=job[0], market=job[1], source_identity=job[2], kind=job[3],
                codes_sha256=hashlib.sha256("\n".join(job[4]).encode()).hexdigest(), stocks=len(job[4]))


def speed_gate(daily,jobs):
    values=[p for p in daily if p["kind"]=="event_endpoints"]
    per_market={m:max(p["wall_seconds"] for p in values if p["market"]==m) for m in ("sse","szse")}
    projection=sum(per_market[j[1]] for j in jobs if j[3]=="event_endpoints")/2+600
    return dict(passed=projection<=43200,projected_seconds=projection,cap_seconds=43200,trial=daily)


def source_batches(args, store, identity, jobs):
    trial = []
    for market in ("sse", "szse"):
        local = [j for j in jobs if j[1] == market and j[3] == "event_endpoints"]
        for job in (local[0], max(local, key=lambda j:len(j[4])), local[len(local)//2]):
            if job not in trial:
                trial.append(job)
    trial.extend(j for j in jobs if j[3] == "event_missing_reason")
    trial_keys = {(j[0], j[1]) for j in trial}
    batches = [trial]
    rest = [j for j in jobs if (j[0], j[1]) not in trial_keys]
    batches.extend(rest[i:i+16] for i in range(0,len(rest),16))
    frames, receipts, pending = [], [], []
    for i, batch in enumerate(batches):
        label = f"events/receipts/{i:03}.json"
        previous = store.get(label)
        keys = [job_key(j) for j in batch]
        if previous is None:
            pending.append((i, batch, keys))
        else:
            if previous["identity"] != identity or previous["keys"] != keys:
                raise ValueError(f"event checkpoint identity differs: {label}")
            frames.append(store.read_frame(previous["file"]))
            receipts.append(previous)
    remaining = [j for i,batch,_ in pending if i!=0 for j in batch]
    prior_gate=store.get("events/speed-gate.json")
    trial_receipt=next((r for r in receipts if r["keys"]==[job_key(j) for j in trial]),None)
    if prior_gate is None and trial_receipt is not None:
        prior_gate=speed_gate(trial_receipt["daily"],jobs)
        store.json("events/speed-gate.json",prior_gate)
    if prior_gate is not None and not prior_gate["passed"]:
        raise ValueError("the persisted full-source speed gate did not pass")
    results=None
    for i, batch, keys in pending:
        runner.guard_resources(args.workers)
        if i%10==0:
            runner.check_stage(args,store,identity)
        began = time.perf_counter()
        if i==0:
            group=list(runner.map_jobs(acquire_job,batch,2))
        else:
            if results is None:results=iter(runner.map_jobs(acquire_job,remaining,2))
            group=list(islice(results,len(batch)))
        if len(group) != len(batch):
            raise ValueError("event scheduler stopped before the expected batch")
        table = pd.concat([f for f,_ in group], ignore_index=True)
        proof = dict(identity=identity, keys=keys, file=store.frame(f"events/daily/{i:03}.parquet",table),
                     daily=[p for _,p in group], wall_seconds=time.perf_counter()-began, code_sha=args.revision)
        store.json(f"events/receipts/{i:03}.json",proof)
        frames.append(table)
        receipts.append(proof)
        print(json.dumps(dict(stage="gap_source_checkpoint",batch=i,market_days=sum(len(p["daily"]) for p in receipts),
                              seconds=proof["wall_seconds"])),flush=True)
        if i == 0:
            gate=speed_gate(proof["daily"],jobs)
            store.json("events/speed-gate.json",gate)
            if not gate["passed"]:
                raise ValueError(f"full-source speed gate exceeds 12 hours: {gate['projected_seconds']}")
    combined = pd.concat(frames,ignore_index=True)
    if combined.duplicated(math4.KEYS).any() or len(combined)!=3510245:
        raise ValueError("supplemental event stock-day coverage differs")
    return combined,receipts


def history_job(codes):
    panel, days = _HISTORY
    started = time.process_time()
    parts = []
    for code, group in panel.loc[panel.code.isin(codes)].groupby("code",sort=False):
        values = group.set_index("date")[math4.GAP[0]].reindex(days)
        parts.append(pd.Series(history_z(values).reindex(group.date).to_numpy(),index=group.index))
    return pd.concat(parts),time.process_time()-started


def calculate(panel,days,workers):
    global _HISTORY
    start,cpu=time.perf_counter(),time.process_time()
    panel=panel.sort_values(["code","date"]).reset_index(drop=True)
    panel[math4.GAP[0]],panel["gap_reason"]=math4.gap_state(panel)
    _HISTORY=panel,days
    groups=[c for c in np.array_split(panel.code.unique(),min(panel.code.nunique(),workers*4)) if len(c)]
    results=list(runner.map_jobs(history_job,groups,workers))
    _HISTORY=None
    panel[math4.GAP[2]]=pd.concat([r for r,_ in results])
    panel[math4.GAP[1]]=industry_relative(panel,panel[math4.GAP[0]])
    return panel,dict(wall_seconds=time.perf_counter()-start,
        cpu_seconds=time.process_time()-cpu+(sum(c for _,c in results) if workers>1 else 0),workers=workers)


def prefixes(panel,days,samples,source_audits):
    results=[]
    for day,code in samples.items():
        own=panel.loc[panel.code.eq(code)].set_index("date").reindex(days)
        row=own.loc[day]
        daily=panel.loc[panel.date.eq(day)]
        current=verify.scalar_gap(row)
        peers=daily.loc[daily.industry.eq(row.industry)&daily.code.ne(code),math4.GAP[0]].dropna()
        relative=current-median(peers) if pd.notna(current) and pd.notna(row.industry) and len(peers)>=5 else np.nan
        ix=days.index(day)
        expected={math4.GAP[0]:current,math4.GAP[1]:relative,
            math4.GAP[2]:verify.scalar_z(current,[verify.scalar_gap(r) for r in own.iloc[max(0,ix-60):ix].itertuples()])}
        mutated=own[math4.GAP[0]].copy()
        mutated.loc[mutated.index>day]=999.25
        future_z=history_z(mutated).loc[day]
        source=source_audits[day,code]
        for column,value in expected.items():
            future=bool(source["future"] and (column!=math4.GAP[2] or verify.equal(future_z,row[column])))
            results.append(dict(date=day,code=code,column=column,
                prefix=bool(source["prefix"] and verify.equal(value,row[column])),future=future))
    return results


def structural_reasons(panel,days):
    parts=[]
    for _,group in panel.groupby("code",sort=False):
        past=group.set_index("date")[math4.GAP[0]].reindex(days).shift().rolling(60,min_periods=1)
        f=pd.DataFrame(dict(insufficient_history=past.count().fillna(0).lt(40),zero_variance=past.std().eq(0)))
        parts.append(f.reindex(group.date).set_axis(group.index))
    f=pd.concat(parts)
    structural={math4.GAP[2]:f.insufficient_history|f.zero_variance}
    detail=[]
    for (market,year),g in panel.groupby(["market",panel.date.str[:4]]):
        missing=g[math4.GAP[2]].isna()
        for reason in f:
            detail.append(dict(market=market,year=year,reason=reason,rows=int((missing&f.loc[g.index,reason]).sum())))
    return structural,detail


def extra_comparisons(inputs,hot):
    result=[]
    prior=runner.Store(R02,hot)
    receipt,digest=prior.publisher.read_json(R02/"COMPLETE.json",with_sha256=True)
    if set(receipt["accepted"])!=set((*math4.VOL,*math4.INSTABILITY)):
        raise ValueError("r02 signed variants differ")
    for row in receipt["files"]:
        frame=prior.read_frame(row)
        result.append(dict(row,target=row["path"],review="batch4c-r02",columns=[c for c in frame if c.startswith("fc__")]))
    review=json.loads((sources.REVIEWS/"2026-11-07-batch4c-acceptance.json").read_bytes())
    supplement=review["additional_signed_comparison"]
    # The native supplemental correlation receipt binds the signed batch 1b manifest.
    proof_path=R02/"runtime/2026-11-07-batch1b-correlations.json"
    proof,h=ObjectPublication.for_path(proof_path).read_json(proof_path,with_sha256=True)
    if h!=supplement["receipt"]["sha256"] or proof!=supplement["document"]:
        raise ValueError("native batch 1b supplemental comparison differs from its signed review")
    proof_sha=h
    manifest=proof.get("manifest") or proof.get("source_manifest")
    if manifest is not None:
        manifest_path=Path(manifest["path"])
        doc,h=ObjectPublication.for_path(manifest_path).read_json(manifest_path,with_sha256=True)
        if h!=manifest["sha256"]:
            raise ValueError("batch 1b signed manifest differs")
        for row in proof["source_files"]:
            result.append(dict(row,target=row["path"],review="batch1b-r18",columns=row.get("columns",[])))
    else:
        raise ValueError("the signed batch 1b source manifest is absent")
    return result,dict(r02_complete_sha256=digest,batch1b_supplement_sha256=proof_sha,manifest=manifest)


def run(args):
    global _FETCH
    began,start=runner.moment(),time.perf_counter()
    admission=runner.admission(args)
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    args.hot.mkdir(parents=True,exist_ok=True)
    store=runner.Store(args.root,args.hot)
    registration=load_preregister_document(REGISTRY)
    if sha256(REGISTRY)!=REGISTRY_SHA or registration["counts"]["total"]!=3:
        raise ValueError("round 21 frozen registry differs")
    records=registration["records"]
    raw,audit=retained_inputs(store,args.hot)
    jobs,base=jobs_and_base(raw)
    engine=hashlib.sha256((inspect.getsource(reduce_events)+inspect.getsource(sources.event_auction_evidence)+inspect.getsource(canonical_page)
        +inspect.getsource(normalized_snapshots)+inspect.getsource(bbo)+str(tuple(NUMERIC))).encode()).hexdigest()
    identity=dict(registry_sha256=REGISTRY_SHA,source_audit_sha256=AUDIT_SHA,
        source_summary_sha256=selected.SUMMARY_SHA,selection_sha256=sha256(selected.SELECTION),
        supplement_sha256=sha256(mixed.SUPPLEMENT),clock_sha256=sources.CLOCK_SHA,
        transfer_receipt_sha256=sources.TRANSFER_RECEIPT_SHA,reducer_sha256=engine,
        jobs_sha256=hashlib.sha256(json.dumps([job_key(j) for j in jobs],sort_keys=True).encode()).hexdigest())
    retained,covered=runner.native_capacity_state(store,__import__("cleanup_s3_retired_trials").client("wenjie"))
    capacity=runner.capacity(store,admission,args,identity,retained=retained,covered=covered)
    store.json(f"attempts/{args.attempt}/preflight.json",dict(admission,identity=identity,capacity=capacity))
    previous=store.get("COMPLETE.json")
    if previous:
        if previous["identity"]!=identity:raise ValueError("completed scientific identity differs")
        for row in previous["files"]:store.read_frame(row)
        return store.get("acceptance.json")
    inputs=sources.Inputs(args.hot)
    monthly,unused,_,comparisons=inputs.inspect_copies("4c")
    del unused
    reference,public=inputs.reference_inputs()
    all_days=[d for d in public if sources.WARMUP_FIRST<=d<=sources.LAST]
    pool=sources.signed_pool(monthly,all_days)
    del monthly
    days=[d for d in all_days if d>=sources.FORMAL_FIRST]
    pool=pool.loc[pool.date.ge(sources.FORMAL_FIRST),[*math4.KEYS,"market","prev_close"]].copy()
    samples=runner.safe_dates(pool,days)
    clocks=sources.clock_document();additions,_=mixed.supplemental_clocks(clocks)
    _FETCH=clocks,additions,samples
    supplements,receipts=source_batches(args,store,identity,jobs)
    _FETCH=None
    reason=supplements.loc[supplements.date.isin(selected.MIXED_DAYS)&supplements.market.eq("sse")]
    for row in reason.itertuples():
        target=base.date.eq(row.date)&base.code.eq(row.code)
        if target.sum()!=1 or not verify.equal(row.midpoint,base.loc[target,"midpoint"].iloc[0]):
            raise ValueError("mixed-source retained endpoint changed during reason supplementation")
        base.loc[target,"book_reason"]=row.book_reason
    endpoints=pd.concat([base[[*math4.KEYS,"market","source_identity",*EVENT_COLUMNS]],
        supplements.loc[~(supplements.date.isin(selected.MIXED_DAYS)&supplements.market.eq("sse"))]],ignore_index=True)
    if endpoints.duplicated(math4.KEYS).any():raise ValueError("completed event endpoints repeat stock-day keys")
    work=pool.merge(endpoints.drop(columns="market"),on=math4.KEYS,how="left",validate="one_to_one")
    work=runner.attach_industry(work,reference)
    source_audits={(r["date"],r["code"]):r for p in receipts for d in p["daily"] for r in d["audits"]}
    if set(source_audits)!=set(samples.items()):raise ValueError("ten independent source prefix keys differ")
    # A representative collection of complete stock histories checks process invariance.
    counts=work.groupby("code").size().sort_values(ascending=False)
    representative=work.loc[work.code.isin(counts.index[:512])]
    benchmarks=[];baseline=None
    for workers in sorted({1,min(4,args.workers),min(8,args.workers),args.workers}):
        preview,timing=calculate(representative,days,workers)
        values=preview[[*math4.KEYS,*math4.GAP]]
        if baseline is None:baseline=values
        else:pd.testing.assert_frame_equal(baseline,values,check_exact=True)
        benchmarks.append(dict(rows=len(preview),**timing))
    panel,timing=calculate(work,days,args.workers)
    audits=prefixes(panel,days,samples,source_audits)
    failed=runner._blocked_columns(audits,math4.GAP)+[c for c in math4.GAP if panel[c].isna().all()]
    accepted=[c for c in math4.GAP if c not in failed]
    structural,structural_detail=structural_reasons(panel,days)
    # Existing comparison panels are verified through their original SHA at the read site.
    extras,comparison_proof=extra_comparisons(inputs,args.hot)
    comparisons.extend(extras)
    for row in comparisons:
        if not row.get("columns"):
            with __import__("tempfile").TemporaryDirectory(dir=args.hot) as td:
                local=Path(td)/"panel.parquet";sources.stage(row,local)
                row["columns"]=[c for c in sources.signed_panel_columns(local) if c.startswith("fc__")]
    pairs=verify.stock_pairs(panel,comparisons,args.hot,list(math4.GAP))
    files=runner._write_stocks(store,panel,records,accepted)
    result=dict(status="verified" if not failed else "partial",identity=identity,code_sha=args.revision,
        start=began,end=runner.moment(),wall_seconds=time.perf_counter()-start,root=str(store.root),
        accepted=accepted,failed=sorted(set(failed)),records=records,files=files,coverage=dict(days=len(days),rows=len(panel)),
        independent_audits=audits,raw_source_audits=list(source_audits.values()),compute=timing,benchmarks=benchmarks,
        missing=verify.missing_by_year(panel,math4.GAP,structural),structural_detail=structural_detail,
        gap_reasons=runner._gap_reasons(panel),correlation_pairs=pairs,pairs_over_095=[r for r in pairs if r["above_095"]],
        comparison_proof=comparison_proof,source=dict(files=[p["file"] for p in receipts],
            market_days=sum(len(p["daily"]) for p in receipts),stocks=len(supplements),
            **{key:sum(d[key] for p in receipts for d in p["daily"]) for key in mixed.METRICS}),
        retained_source_bytes=audit["source_bytes"],retained_source_files=audit["source_files"],
        retention_policy="long_term_no_lifecycle_retirement",doris_authorization="用户 2026-11-07 允许查询Doris",
        unchanged_variants=list((*math4.VOL,*math4.INSTABILITY)))
    store.json("acceptance.json",result)
    store.json("COMPLETE.json",dict(identity=identity,status=result["status"],accepted=accepted,failed=result["failed"],files=files))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision",required=True)
    parser.add_argument("--root",type=Path,default=RESULT_ROOT)
    parser.add_argument("--hot",type=Path,required=True)
    parser.add_argument("--workers",type=int,default=15)
    parser.add_argument("--other-s3-bytes",type=int,required=True)
    parser.add_argument("--s3-base-floor-bytes",type=int,required=True)
    parser.add_argument("--attempt",default="r01")
    args=parser.parse_args();args.batch="4c"
    if args.root!=RESULT_ROOT or args.hot.parent!=Path("/tmp") or not args.hot.name.startswith("wenjie-fc-round20-"):
        parser.error("use the authorized r03 root and a dedicated round 20 hot directory")
    if not 1<=args.workers<=15:parser.error("workers must be 1 through 15")
    try:
        result=run(args)
    except Exception:
        if args.hot.exists():
            runner.Store(args.root,args.hot).json(f"attempts/{args.attempt}/FAILED.json",
                dict(at=runner.moment(),code_sha=args.revision,error=traceback.format_exc()))
        raise
    print(json.dumps(dict(status=result["status"],accepted=result["accepted"],root=str(args.root))),flush=True)


if __name__=="__main__":main()
