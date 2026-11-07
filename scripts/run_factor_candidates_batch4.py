"""Run the frozen batch 4a and 4c contracts under an admitted wenjie guard."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import hashlib
import json
from itertools import islice
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import numpy as np
import pandas as pd
import pyarrow as pa

from algobench.artifact_io import ObjectPublication, publish_file, sha256
from algobench.durable_control import durable_json
from algobench.formal.preregister import load_preregister_document
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
from run_factor_candidates_batch1a import attach_industry
from sirui_trading_window import BEIJING, seconds_until_allowed
from snapshot.account_sql import account_sql_limit
import factor_candidates_batch4 as math4
import factor_candidates_batch4_sources as sources
import verify_factor_candidates_batch4 as verify

GIB, MIB = 1 << 30, 1 << 20
ROOT = Path("/home/wenjie/hdd-store/outputs/sirui/factor-candidates")
FREEZE_COMMIT = "5c22cdfd0cbd221c78cdf56402fd09fd506471ae"
REPO = sources.REPO
_MARKET_CONTEXT = _SNAPSHOT_CONTEXT = _STOCK_CONTEXT = None


def moment():
    return datetime.now(BEIJING).isoformat()


def json_safe(value):
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k,v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, np.generic):
        return json_safe(value.item())
    if value is pd.NA or isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def registrations(batch):
    names = [f"batch{batch}"]
    if batch == "4c":
        names.append("batch3a_round19")
    rows, documents = [], []
    for name in names:
        path = REPO / f"PLAN/factor_preregister_candidates_{name}_v1.yaml"
        document = load_preregister_document(path)
        blob = subprocess.check_output(["git", "show", f"{FREEZE_COMMIT}:{path.relative_to(REPO).as_posix()}"], cwd=REPO)
        digest = hashlib.sha256(blob).hexdigest()
        if (sha256(path) != digest or document["mutation_policy"] != "versioned_frozen_contract"
                or document["counts"]["total"] != len(document["records"])):
            raise ValueError(f"frozen preregistration differs: {path}")
        documents.append(dict(path=str(path.relative_to(REPO)), sha256=digest))
        rows.extend(document["records"])
    expected = set((*math4.BASIS, *math4.LEAD, *math4.ABSORB) if batch == "4a" else math4.VALUE_COLUMNS)
    if set(r["variant_id"] for r in rows) != expected or len(rows) != len(expected):
        raise ValueError("frozen variant identity differs")
    return rows, documents


def system_free():
    quota = subprocess.run(["quota", "-w"], check=True, capture_output=True, text=True)
    row = next(line.split() for line in quota.stdout.splitlines() if "/dev/" in line)
    return (int(row[3]) - int(row[1])) * 1024


def guard_resources(workers):
    account = Path("/sys/fs/cgroup/user.slice/user-1005.slice")
    group = Path("/proc/self/cgroup").read_text().strip().split(":")[-1]
    scope = Path("/sys/fs/cgroup") / group.lstrip("/")
    peers = []
    for peer in (account / "user@1005.service/app.slice").glob("guard-*.scope"):
        try:
            if "populated 1" not in (peer / "cgroup.events").read_text():
                continue
            q, p = (peer / "cpu.max").read_text().split()
            memory = (peer / "memory.max").read_text().strip()
            if q == "max" or memory == "max":
                raise ValueError(f"unbounded active scope: {peer.name}")
            peers.append(dict(name=peer.name, cpu=int(q)/int(p), memory=int(memory)))
        except FileNotFoundError:
            if peer.exists():
                raise
    own = next((r for r in peers if r["name"] == scope.name), None)
    if (own is None or own["cpu"] != workers + 1 or own["memory"] != 48 * GIB
            or (scope / "memory.swap.max").read_text().strip() != "0"):
        raise ValueError("own scope CPU, hard memory or swap differs from the round 20 launcher")
    current = int((account / "memory.current").read_text())
    if sum(r["cpu"] for r in peers) > 16 or sum(r["memory"] for r in peers) > 100 * GIB or current > 100 * GIB:
        raise ValueError("active wenjie jobs exceed the round 20 shared account budget")
    return peers, current, scope


def admission(args):
    from cleanup_s3_retired_trials import client
    if os.name != "posix" or os.getuid() != 1005 or Path.home() != Path("/home/wenjie"):
        raise ValueError("wenjie account required")
    if seconds_until_allowed(datetime.now(BEIJING)):
        raise ValueError("protected trading window")
    if not REPO.is_relative_to(Path("/tmp")) or not REPO.name.startswith("wenjie-fc-round20-"):
        raise ValueError("round 20 detached checkout under /tmp is required")
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    symbolic = subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], cwd=REPO, capture_output=True)
    if actual != args.revision or symbolic.returncode != 1:
        raise ValueError("server SHA or detached status differs from the authorized checkout")
    free = system_free()
    if free < SYSTEM_FREE_RESERVE_BYTES + 64 * MIB:
        raise ValueError(f"system quota below one GiB reserve plus 64 MiB: {free}")
    peers, memory, scope = guard_resources(args.workers)
    vfs = os.statvfs(args.hot.parent)
    tmp_free = vfs.f_bavail * vfs.f_frsize
    if tmp_free < 4 * GIB or memory + 4 * GIB > 100 * GIB:
        raise ValueError("bounded hot stage or account memory unavailable")
    lock = Path(sys.prefix).parent / "COMPLETE.json"
    env = json.loads(lock.read_bytes())
    if not env["complete"] or env["lock_sha256"] != sha256(REPO / "requirements/server-py314.lock"):
        raise ValueError("server environment does not match its signed lock")
    native_threads = {k: os.environ.get(k) for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                     "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")}
    if any(v != "1" for v in native_threads.values()):
        raise ValueError("native worker pools must be restricted to one thread")
    account = client("wenjie").account()
    return dict(at=moment(), account="wenjie", revision=actual, argv=sys.argv, interpreter=sys.executable,
        lock_sha256=env["lock_sha256"], environment_receipt_sha256=sha256(lock), native_threads=native_threads,
        allocator={k:os.environ.get(k) for k in ("LD_PRELOAD","MALLOC_CONF","MALLOC_ARENA_MAX","PYTHONMALLOC")},
        scopes=peers, scope=str(scope), account_memory_current=memory, hot_free_bytes=tmp_free,
        system_free_bytes=free, s3_current_bytes=int(account["size"]),
        s3_quota_bytes=int(account["details"]["quota"]["quota"]), sql_slots=account_sql_limit())


class Store:
    """Persist durable readback receipts. A recovery read always checks payload SHA."""
    def __init__(self, root, hot):
        self.root, self.hot = Path(root), Path(hot)
        self.publisher = ObjectPublication.for_path(self.root)

    def get(self, relative):
        path = self.root / relative
        if self.publisher:
            return self.publisher.read_json(path, optional=True)
        return json.loads(path.read_bytes()) if path.exists() else None

    def _publish(self, local, relative, *, allow_existing=False):
        path = self.root / relative
        digest = sha256(local)
        present = path.is_file()
        if self.publisher and not allow_existing:
            try:
                self.publisher.object_size(path)
                present = True
            except Exception as error:
                if getattr(error, "status", None) != 404:
                    raise
                present = False
        if not allow_existing and present:
            current = self.publisher.readback_sha256(path) if self.publisher else sha256(path)
            if current != digest:
                raise ValueError(f"existing artifact differs: {path}")
        else:
            publish_file(local, path, expected_sha256=digest, object_publication=self.publisher)
        return dict(path=str(path), sha256=digest, bytes=local.stat().st_size)

    def json(self, relative, value, *, mutable=False):
        with TemporaryDirectory(dir=self.hot, prefix="meta-") as directory:
            local = Path(directory) / "metadata.json"
            durable_json(local, json_safe(value))
            return self._publish(local, relative, allow_existing=mutable)

    def frame(self, relative, frame):
        frame = frame.reset_index(drop=True)
        with TemporaryDirectory(dir=self.hot, prefix="values-") as directory:
            local = Path(directory) / "frame.parquet"
            frame.to_parquet(local, index=False, compression="zstd")
            pd.testing.assert_frame_equal(frame, pd.read_parquet(local), check_exact=True)
            return dict(self._publish(local, relative), rows=len(frame))

    def read_frame(self, row):
        path = Path(row["path"])
        if not path.is_relative_to(self.root):
            raise ValueError("checkpoint object escapes the run root")
        if not self.publisher:
            if path.stat().st_size != row["bytes"] or sha256(path) != row["sha256"]:
                raise ValueError(f"checkpoint changed: {path}")
            return pd.read_parquet(path)
        with TemporaryDirectory(dir=self.hot, prefix="restore-") as directory:
            local = Path(directory) / "frame.parquet"
            sources.stage(dict(row, target=str(path)), local)
            frame = pd.read_parquet(local)
        if len(frame) != row["rows"]:
            raise ValueError(f"checkpoint row count differs: {path}")
        return frame



def native_capacity_state(store, objects):
    prefix = store.root.relative_to("/home/wenjie/hdd-store").as_posix() + "/"
    seen = {}
    token, tokens = None, set()
    while True:
        page = objects.page(prefix, token=token, limit=1000)
        for row in page["rows"]:
            key = row["key"]
            if not key.startswith(prefix) or key in seen:
                raise ValueError("native run listing is inconsistent")
            seen[key] = int(row["bytes"])
        if page["complete"]:
            break
        token = page["next_token"]
        if not token or token in tokens:
            raise ValueError("native run listing cursor did not advance")
        tokens.add(token)
    covered = 0
    for key in seen:
        relative = key[len(prefix):]
        if not relative.startswith("primitives/") or not relative.endswith(".json"):
            continue
        receipt = store.get(relative)
        file = receipt["file"]
        target = Path(file["path"]).relative_to(store.root).as_posix()
        if seen.get(prefix + target) != file["bytes"]:
            raise ValueError(f"native signed checkpoint is absent or has changed: {target}")
        covered += file["bytes"]
    return sum(seen.values()), covered

def capacity(store, admission, args, identity, *, retained=0, covered=0):
    plan = store.get("capacity.json")
    output_budget = (256 if args.batch == "4a" else 1792) * MIB
    fixed = max(admission["s3_current_bytes"], args.s3_base_floor_bytes) if not plan else plan["base_bytes"]
    stable = dict(base_bytes=fixed, base_floor_bytes=args.s3_base_floor_bytes,
                  quota_bytes=admission["s3_quota_bytes"], budget_bytes=output_budget, identity=identity)
    if plan:
        expected = {**stable, "identity": {k:v for k,v in stable["identity"].items() if k != "code_sha"}}
        previous = {**plan, "identity": {k:v for k,v in plan["identity"].items() if k != "code_sha"}}
        if expected != previous:
            raise ValueError("fixed account budget identity differs; reconcile before retrying")
    if not 0 <= covered <= min(retained, output_budget):
        raise ValueError("retained and covered budget counters do not reconcile")
    peak = (max(admission["s3_current_bytes"], fixed + retained) + output_budget - covered
            + args.other_s3_bytes + 512 * MIB + 2 * GIB)
    if peak > stable["quota_bytes"]:
        raise ValueError(f"peak S3 budget exceeds quota: {peak} > {stable['quota_bytes']}")
    if not plan:
        store.json("capacity.json", stable)
    return dict(stable, peak_bytes=peak, other_pending_bytes=args.other_s3_bytes, retained_bytes=retained,
                covered_bytes=covered, transient_and_fault_bytes=512 * MIB + 2 * GIB)


def market_job(day):
    minutes, codes, sampled = _MARKET_CONTEXT
    start, cpu = time.perf_counter(), time.process_time()
    minutes_used = {key:set(src.used) for key,src in minutes.sources.items()}
    raw = minutes.stock(day, keep_raw=day in sampled)
    ends = math4.minute_endpoints(raw, day)
    pairs, selected, pair_future = minutes.futures_pairs(day, audit=day in sampled)
    row = math4.market_primitives(pairs, math4.absorb_day(codes[day], ends))
    row.update(date=day)
    if day in sampled:
        row.update({f"oracle_{k}": v for k,v in verify.scalar_market_primitive(pairs, codes[day], raw, day).items()})
        row["intraday_future_pass"] = pair_future and sources.minute_future_unchanged(raw, day, ends)
    files = [entry for key,src in minutes.sources.items() for path,entry in src.used.items() if path not in minutes_used[key]]
    return row, dict(date=day, contracts=selected, seconds=time.perf_counter()-start,
                     cpu_seconds=time.process_time()-cpu, files=files)


def minute_job(day):
    minutes, sampled = _MARKET_CONTEXT
    raw = minutes.stock(day, keep_raw=day in sampled)
    ends = math4.minute_endpoints(raw, day)
    audit = sources.minute_future_unchanged(raw, day, ends) if day in sampled else None
    row = ends[["rq_code", "close_0935", "volume_0935"]].assign(date=day, code=ends.rq_code.str[:6])
    files = [entry for entry in minutes.used() if day in entry["path"]]
    return row.drop(columns="rq_code"), audit, files


def qualified(pool, days, suspensions):
    previous = dict(zip(days[1:], days))
    earlier = pool.loc[pool.date.isin({previous[d] for d in days if d >= sources.FORMAL_FIRST}),
                       ["date", "code", "market"]]
    earlier = earlier.merge(suspensions, on=math4.KEYS, how="left", validate="one_to_one")
    if earlier.is_suspended.isna().any():
        raise ValueError("signed T−1 suspension state incomplete")
    earlier = earlier.loc[~earlier.is_suspended.astype(bool)]
    rq = earlier.code + earlier.market.map({"sse": ".XSHG", "szse": ".XSHE"})
    by_date = rq.groupby(earlier.date).agg(list).to_dict()
    return {d:by_date.get(prior, []) for d,prior in previous.items() if d >= sources.FORMAL_FIRST}


def safe_dates(pool, days):
    # Deterministic cross-exchange prefix keys spread over the signed range.
    selected = {}
    for i, day in enumerate(verify.select_dates(days)):
        market = "sse" if i % 2 else "szse"
        candidates = sorted(pool.loc[pool.date.eq(day) & pool.market.eq(market), "code"])
        selected[day] = candidates[(i + 1) * len(candidates) // 12]
    return selected


def _raw_snapshot_audit(day, frames, reduced, code):
    from factor_candidates_batch3a import canonical_page
    raw = frames.loc[frames.code.eq(code)]
    if raw.empty:
        return None
    canonical = canonical_page(raw, day)
    oracle = verify.scalar_grid(canonical, day)
    row = next(r for r in reduced if r["code"] == code)
    gap = math4.gap_book(raw, day)
    prefix = (all(verify.equal(row[c], v) for c,v in oracle.items())
              and verify.equal(row["auction"], gap[0]) and verify.equal(row["midpoint"], gap[1])
              and row["book_reason"] == gap[2])
    fake = raw.iloc[[-1]].copy()
    fake["source_event_time"] = pd.Timestamp(f"{day} 09:35:00")
    fake["arrival_time"] = pd.Timestamp(f"{day} 09:35:00")
    fake["bid_price_1"] = 543.21
    mutated = sources.snapshot_page(pd.concat([raw, fake], ignore_index=True), day)[0]
    future = (all(verify.equal(row[c], mutated[c]) for c in oracle)
              and verify.equal(row["auction"], mutated["auction"])
              and verify.equal(row["midpoint"], mutated["midpoint"]) and row["book_reason"] == mutated["book_reason"])
    return dict(code=code, prefix=bool(prefix), future=bool(future))


def snapshot_job(day):
    by_date, clocks, sampled = _SNAPSHOT_CONTEXT
    audit = []

    def inspect(_, frames, reduced):
        result = _raw_snapshot_audit(day, frames, reduced, sampled[day])
        if result:
            audit.append(result)

    table, stats = sources.snapshot_day(day, by_date[day], clocks, reducer=inspect if day in sampled else None)
    if len(audit) > 1:
        raise ValueError(f"sample stock split between query pages: {day}")
    stats["audit"] = audit[0] if audit else None
    print(json.dumps(dict(stage="source_day", **{k:stats[k] for k in
        ("date","wall_seconds","cpu_seconds","query_count","read_rows","bytes_read")})), flush=True)
    return table, stats


def stock_job(codes):
    stock, calendar = _STOCK_CONTEXT
    start = time.process_time()
    table = math4.stock_history(stock.loc[stock.code.isin(codes)], calendar)
    return table, time.process_time() - start


def map_jobs(fn, inputs, workers):
    if workers == 1:
        yield from map(fn, inputs)
        return
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork")) as executor:
        iterator = iter(inputs)
        while batch := list(islice(iterator, workers * 2)):
            yield from executor.map(fn, batch, chunksize=1)


def checkpoint(store, label, identity, days, build):
    metadata = store.get(f"primitives/{label}.json")
    if metadata is not None:
        if metadata["identity"] != identity or metadata["days"] != list(days):
            raise ValueError(f"daily checkpoint identity changed: {label}")
        return store.read_frame(metadata["file"]), metadata
    started = time.perf_counter()
    frame, daily = build(days)
    record = store.frame(f"primitives/{label}.parquet", frame)
    metadata = dict(identity=identity, days=list(days), file=record, daily=daily,
                    seconds=time.perf_counter()-started)
    store.json(f"primitives/{label}.json", metadata)
    print(json.dumps(dict(stage="checkpoint", label=label, completed_days=len(days), seconds=metadata["seconds"])), flush=True)
    return frame, metadata


def _blocked_columns(audits, columns):
    return [c for c in columns if
            sum(r["column"] == c and r["prefix"] and r["future"] for r in audits) != 10]


def write_market(store, panel, records, accepted, pool):
    active = [r for r in records if r["variant_id"] in accepted]
    mapping = {r["variant_id"]: r["shared_market_column"] for r in active}
    values = panel[["date", *mapping]].rename(columns=mapping)
    broadcasts = pool.loc[pool.date.isin(values.date), ["date", "market"]].merge(
        values, on="date", validate="many_to_one")
    same = broadcasts.groupby("date")[list(mapping.values())].nunique(dropna=False).le(1).all().all()
    if len(broadcasts) != 3517578 or not same:
        raise ValueError("shared market values fail the two-exchange daily broadcast")
    return [store.frame("values/market.parquet", values)] if mapping else []


def _source_telemetry(receipts):
    rows = [r for receipt in receipts for r in receipt["daily"]]
    return dict(days=len(rows), query_count=sum(r.get("query_count",0) for r in rows),
                read_rows=sum(r.get("read_rows",0) for r in rows),
                bytes_read=sum(r.get("bytes_read",0) for r in rows),
                source_cpu_seconds=sum(r.get("cpu_seconds",0.) for r in rows),
                checkpoint_seconds=sum(r["seconds"] for r in receipts),
                primitive_bytes=sum(r["file"]["bytes"] for r in receipts),
                primitive_files=[r["file"] for r in receipts])


def check_stage(args, store, identity):
    from cleanup_s3_retired_trials import client
    guard_resources(args.workers)
    if system_free() < SYSTEM_FREE_RESERVE_BYTES + 64 * MIB:
        raise ValueError("system disk dipped below round 20 reserve")
    objects = client("wenjie")
    retained, covered = native_capacity_state(store, objects)
    account = objects.account()
    capacity(store, dict(s3_current_bytes=int(account["size"]),
                         s3_quota_bytes=int(account["details"]["quota"]["quota"])),
             args, identity, retained=retained, covered=covered)


def run_4a(args, store, identity, records, inputs, pool, days, market_other, pre_seconds):
    global _MARKET_CONTEXT
    formal = [d for d in days if d >= sources.FORMAL_FIRST]
    minutes = sources.Minutes(args.hot, formal, futures=True)
    codes = qualified(pool, days, inputs.suspensions())
    sampled = verify.select_dates(formal)
    _MARKET_CONTEXT = minutes, codes, sampled

    def build(batch):
        outputs = list(map_jobs(market_job, batch, args.workers))
        rows, receipts = zip(*outputs)
        return pd.DataFrame(rows), list(receipts)

    quarter = [d for d in formal if d < "2024-04-01"]
    first, trial = checkpoint(store, "quarter", identity, quarter, build)
    check_stage(args, store, identity)
    gate = store.get("speed-gate.json")
    if gate is None:
        started = time.perf_counter()
        preview = math4.market_history(first, quarter)
        verify.market_pairs(preview, market_other)
        benchmark = store.frame("trial/market-preview.parquet", preview)
        fixed_seconds = pre_seconds + time.perf_counter() - started
        predicted = fixed_seconds + trial["seconds"] / len(quarter) * len(formal)
        # Carry the slowest week rather than a per-day process maximum.
        samples = [r["seconds"] for r in trial["daily"]]
        weeks = [sum(samples[i:i+5])/len(samples[i:i+5]) for i in range(0,len(samples),5) if len(samples[i:i+5]) == 5]
        tail = max(weeks) / (sum(samples)/len(samples)) if sum(samples) else 1.
        conservative = fixed_seconds + trial["seconds"] / len(quarter) * len(formal) * max(1.,tail)
        gate = dict(identity=identity, quarter_days=len(quarter), quarter_seconds=trial["seconds"],
                    projected_seconds=predicted, upper_seconds=conservative, cap_seconds=21_600,
                    passed=conservative <= 21_600, preview=benchmark)
        store.json("speed-gate.json", gate)
    if gate["identity"] != identity:
        raise ValueError("speed gate identity differs")
    if not gate["passed"]:
        return dict(status="speed_gate_stopped", gate=gate, source=_source_telemetry([trial]))
    frames, receipts = [first], [trial]
    months = sorted({d[:7] for d in formal[len(quarter):]})
    for month in months:
        check_stage(args, store, identity)
        dates = [d for d in formal if d.startswith(month)]
        part, proof = checkpoint(store, month, identity, dates, build)
        frames.append(part)
        receipts.append(proof)
    rows = pd.concat(frames, ignore_index=True)
    panel = math4.market_history(rows, formal)
    audits = verify.market_prefixes(formal, rows, panel)
    columns = (*math4.BASIS, *math4.LEAD, *math4.ABSORB)
    failed = sorted(set(_blocked_columns(audits, columns)) | {c for c in columns if panel[c].isna().all()})
    accepted = [c for c in columns if c not in failed]
    structural = {}
    for target, raw, window, minimum in ((math4.BASIS[1],math4.BASIS[0],60,40),
            (math4.ABSORB[1],math4.ABSORB[0],60,40),(math4.ABSORB[2],math4.ABSORB[0],20,15)):
        structural[target] = panel[raw].shift().rolling(window, min_periods=1).count().fillna(0).lt(minimum)
    ratios = panel["n"] / panel["N"].where(panel["N"].gt(0))
    distribution = {c: s.quantile([0,.01,.05,.25,.5,.75,.95,.99,1]).to_dict()
                    for c,s in (("n",panel["n"]),("N",panel["N"]),("n_over_N",ratios))}
    pairs = verify.market_pairs(panel, market_other)
    return dict(status="verified" if not failed else "partial", gate=gate, source=_source_telemetry(receipts),
        accepted=accepted, failed=failed, independent_audits=audits, n_N=distribution,
        missing=verify.missing_by_year(panel, columns, structural, market=True),
        pairs_over_095=[p for p in pairs if p["above_095"]], correlation_pairs=pairs,
        files=write_market(store, panel, records, accepted, pool), market_broadcast_passed=True,
        inputs=[*minutes.used(), *[x for r in receipts for d in r["daily"] for x in d["files"]]])


def source_schedule(days, sizes):
    warm = [d for d in days if d < sources.FORMAL_FIRST]
    formal = [d for d in days if d >= sources.FORMAL_FIRST]
    low = min(warm, key=sizes.__getitem__)
    high = max(warm, key=sizes.__getitem__)
    ranked = sorted(formal, key=lambda d:(sizes[d],d))
    trial = sorted(set([low, high, ranked[len(ranked)//2], ranked[int(len(ranked)*.9)], ranked[-1], formal[-1]]))
    return trial, [d for d in days if d not in trial]


def _source_build(dates, workers):
    results = list(map_jobs(snapshot_job, dates, min(2, account_sql_limit(), workers)))
    frames, metrics = zip(*results)
    return pd.concat(frames, ignore_index=True), list(metrics)


def _structural_stocks(panel, days):
    structural = {c: panel.ruleset.eq(math4.NO_LIMIT) for c in math4.VOL}
    for target, raw in ((math4.GAP[2],math4.GAP[0]), (math4.INSTABILITY[2],math4.INSTABILITY[0])):
        rows = []
        for _,group in panel.groupby("code", sort=False):
            v = group.set_index("date")[raw].reindex(days)
            history = v.shift().rolling(60, min_periods=1)
            reason = history.count().fillna(0).lt(40) | history.std().eq(0)
            rows.append(reason.reindex(group.date).set_axis(group.index))
        structural[target] = pd.concat(rows)
    prior = panel.groupby("code", sort=False)["variation_bp"].transform(
        lambda s:s.notna().cumsum().shift(fill_value=0).lt(20))
    for c in math4.INSTABILITY[:3]:
        if c not in structural:
            structural[c] = prior
    return structural


def _gap_reasons(formal):
    return formal.assign(year=formal.date.str[:4]).groupby(
        ["market","year","gap_reason"], dropna=False).size().rename("rows").reset_index().to_dict("records")


def _new_old(panel, old):
    joined = panel[["date","code","market",*math4.INSTABILITY]].merge(
        old, on=math4.KEYS, suffixes=("_new","_old"), validate="one_to_one")
    result = []
    for (market,year), group in joined.groupby(["market", joined.date.str[:4]]):
        for c in math4.INSTABILITY:
            left,right = group[c+"_new"],group[c+"_old"]
            result.append(dict(market=market,year=year,column=c,rows=len(group),
                old_missing=int(right.isna().sum()), new_missing=int(left.isna().sum()),
                **verify.correlation(left,right)))
    return result


def _write_stocks(store, panel, records, accepted):
    parts = []
    for kind in ("values", "instability/values"):
        for (market,year), group in panel.groupby(["market", panel.date.str[:4]]):
            columns = {r["variant_id"]: r["market_columns"][market] for r in records
                       if r["variant_id"] in accepted and ((r["variant_id"] in math4.INSTABILITY) == (kind.startswith("instability")))}
            if columns:
                f = group[[*math4.KEYS,*columns]].sort_values(math4.KEYS).rename(columns=columns)
                parts.append(store.frame(f"{kind}/{market}-{year}.parquet", f))
    return parts


def _stock_calculate(work, days, workers):
    global _STOCK_CONTEXT
    _STOCK_CONTEXT = work, days
    codes = work.code.unique()
    groups = [part for part in np.array_split(codes, min(len(codes),workers*4)) if len(part)]
    chunks = list(map_jobs(stock_job, groups, workers))
    _STOCK_CONTEXT = None
    combined = pd.concat([part for part, _ in chunks], ignore_index=True)
    return math4.stock_cross(combined), sum(cpu for _, cpu in chunks)


def run_4c(args, store, identity, records, inputs, reference, pool, days, rules, comparisons, pre_seconds):
    global _MARKET_CONTEXT, _SNAPSHOT_CONTEXT
    stage_started = time.perf_counter()
    formal_days = [d for d in days if d >= sources.FORMAL_FIRST]
    sampled = safe_dates(pool, formal_days)
    by_date = {day: sorted(g.code) for day,g in pool.groupby("date",sort=False)}
    _SNAPSHOT_CONTEXT = by_date, sources.clock_document(), sampled
    _MARKET_CONTEXT = sources.Minutes(args.hot, formal_days, futures=False), sampled
    selected_source = None
    if getattr(args, "reuse_signed_sources", False):
        import factor_candidates_batch4_selected_source as selected
        raw, selected_source = selected.materialize(args, store, identity, pool, days, sys.modules[__name__])
        source_audits, prefix_queries = selected.audit_sources(args, store, raw, sampled, sys.modules[__name__])
        selected_source["prefix_queries"] = prefix_queries
        gate = dict(identity=identity, passed=True, cap_seconds=43_200,
                    source_gate=selected_source["historical_speed_gate"])
        receipts = []
    else:
        trial, remaining = source_schedule(days, {d:len(v) for d,v in by_date.items()})
        builder = lambda dates: _source_build(dates, args.workers)
        sample, first = checkpoint(store, "source-trial", identity, trial, builder)
        check_stage(args, store, identity)
        gate = store.get("speed-gate.json")
        if gate is None:
            start = time.perf_counter()
            preview_days = [d for d in trial if d >= sources.FORMAL_FIRST]
            minute_samples = list(map_jobs(minute_job, preview_days, args.workers))
            minute_seconds = time.perf_counter() - start
            sample_pool = pool.loc[pool.date.isin(trial), [*math4.KEYS,"market","prev_close","limit_up","limit_down"]]
            preview = sample_pool.merge(sample, on=math4.KEYS, how="left", validate="one_to_one")
            preview = attach_industry(preview, reference)
            preview[math4.GAP[0]], _ = math4.gap_state(preview)
            form_started = time.perf_counter()
            times = {}
            for workers in sorted({1, min(4,args.workers), min(8,args.workers), args.workers}):
                t = time.perf_counter()
                values, cpu = _stock_calculate(preview, trial, workers)
                times[workers] = dict(wall_seconds=time.perf_counter()-t, cpu_seconds=cpu)
                local = values[[*math4.KEYS,*math4.INSTABILITY]].sort_values(math4.KEYS).reset_index(drop=True)
                if workers == 1:
                    baseline = local
                else:
                    pd.testing.assert_frame_equal(baseline, local, check_exact=True)
            write_start = time.perf_counter()
            proof = store.frame("trial/source-preview.parquet", baseline)
            write_seconds = time.perf_counter() - write_start
            # Source work uses measured per-worker days adjusted by actual concurrent
            # cycle time, avoiding a second divide by the SQL slot count.
            source_samples = first["daily"]
            serial = sum(r["wall_seconds"] for r in source_samples)
            factor = first["seconds"] / serial if serial else 1.
            source_by_group = {warm:max(r["wall_seconds"] for r in source_samples
                              if (r["date"] < sources.FORMAL_FIRST) == warm) for warm in (True, False)}
            source_projection = factor * (81*source_by_group[True] + 683*source_by_group[False])
            projected = (pre_seconds + source_projection + minute_seconds*683/len(preview_days)
                         + times[args.workers]["wall_seconds"]*764/len(trial)
                         + write_seconds*764/len(trial) + (time.perf_counter()-form_started))
            gate = dict(identity=identity, trial_days=trial, source_trial_seconds=first["seconds"],
                        source_projection_seconds=source_projection, minute_trial_seconds=minute_seconds,
                        compute_comparison=times, provisional_preview=proof, projected_seconds=projected,
                        cap_seconds=43_200, passed=projected <= 43_200)
            store.json("speed-gate.json", gate)
        if gate["identity"] != identity:
            raise ValueError("speed gate identity differs")
        if not gate["passed"]:
            return dict(status="speed_gate_stopped", gate=gate, source=_source_telemetry([first]))
        frames, receipts = [sample], [first]
        for offset in range(0,len(remaining),8):
            if offset % 64 == 0:
                check_stage(args, store, identity)
            else:
                guard_resources(args.workers)
            part, proof = checkpoint(store, f"source-{offset//8:03}", identity, remaining[offset:offset+8], builder)
            frames.append(part)
            receipts.append(proof)
        check_stage(args, store, identity)
        raw = pd.concat(frames, ignore_index=True)
        if sorted(raw.date.unique()) != days:
            raise ValueError("source day coverage differs from the 764-day contract")
        receipts_by_day = {r["date"]:r for m in receipts for r in m["daily"]}
        source_audits = {(d,r["audit"]["code"]):r["audit"] for d,r in receipts_by_day.items() if r["audit"]}
    if selected_source is not None:
        minute_parts, minute_audits, minute_files = selected.minute_reductions(args, store, formal_days,
                                                                             sys.modules[__name__])
    else:
        minute_parts, minute_audits, minute_files = [], {}, []
        for (part, audit, files), day in zip(map_jobs(minute_job, formal_days, args.workers), formal_days):
            minute_parts.append(part)
            minute_files.extend(files)
            if audit is not None:
                minute_audits[day] = audit
    _MARKET_CONTEXT = _SNAPSHOT_CONTEXT = None
    work = pool[[*math4.KEYS,"market","prev_close","limit_up","limit_down"]].merge(
        raw, on=math4.KEYS, how="left", validate="one_to_one")
    work = work.merge(pd.concat(minute_parts, ignore_index=True), on=math4.KEYS, how="left", validate="one_to_one")
    work = attach_industry(work.merge(rules, on=math4.KEYS, how="left", validate="one_to_one"), reference)
    work["ruleset"] = work["ruleset"].astype("string").fillna("缺失")
    work[math4.GAP[0]], work["gap_reason"] = math4.gap_state(work)
    conflicts = {}
    unknown = work.unknown_arrival_frames.fillna(0).gt(0)
    if selected_source is not None:
        resolved = work.market.eq("sse") & work.date.isin(selected.MIXED_DAYS)
        work.loc[resolved, ["auction", "midpoint", math4.GAP[0]]] = np.nan
        work.loc[resolved, ["book_reason", "gap_reason"]] = "unknown_arrival"
        unknown &= ~resolved
    if unknown.any() and selected_source is None:
        conflicts["FAM-GAP-REJECTION-001"] = dict(reason="snapshot arrival not attested by the frozen cutoff contract",
                                                  stock_days=int(unknown.sum()))
    try:
        work[math4.VOL[0]], work[math4.VOL[1]] = math4.limit_room(work)
    except math4.LimitPriceConflict as error:
        conflicts["FAM-VOL-LIMITROOM-001"] = dict(reason=str(error))
        work[list(math4.VOL)] = np.nan
    if selected_source is not None:
        gate.update(selected.compute_gate(args, store, work, days,
            pre_seconds+time.perf_counter()-stage_started, sys.modules[__name__],
            source_gate=selected_source["historical_speed_gate"]))
        if not gate["passed"]:
            return dict(status="speed_gate_stopped", gate=gate, source=selected_source)
    calculate_start = time.perf_counter()
    panel, cpu = _stock_calculate(work, days, args.workers)
    calculate_wall = time.perf_counter()-calculate_start
    print(json.dumps(dict(stage="stock_calculated", rows=len(panel), seconds=calculate_wall,
                          worker_cpu_seconds=cpu, workers=args.workers)), flush=True)
    formal = panel.loc[panel.date.ge(sources.FORMAL_FIRST)].copy()
    if len(formal) != 3517578:
        raise ValueError("formal panel stock-day count differs")
    audits = verify.stock_prefixes(panel, days, list(sampled.items()), source_audits, minute_audits)
    print(json.dumps(dict(stage="independent_prefixes", checks=len(audits),
                          failures=sum(not (r["prefix"] and r["future"]) for r in audits))), flush=True)
    failed = set(_blocked_columns(audits, math4.VALUE_COLUMNS)) | {
        c for c in math4.VALUE_COLUMNS if formal[c].isna().all()}
    if "FAM-GAP-REJECTION-001" in conflicts:
        failed.update(math4.GAP)
    if "FAM-VOL-LIMITROOM-001" in conflicts:
        failed.update(math4.VOL)
    accepted = [c for c in math4.VALUE_COLUMNS if c not in failed]
    no_limit = formal.ruleset.eq(math4.NO_LIMIT)
    volume_mismatch = int(formal.loc[no_limit, list(math4.VOL)].notna().any(axis=1).sum())
    if volume_mismatch:
        failed.update(math4.VOL)
        accepted = [c for c in accepted if c not in failed]
    by_year = formal.assign(year=formal.date.str[:4])
    duration = (by_year.groupby(["market","year"])["longest_gap_seconds"]
                .quantile([0,.25,.5,.75,.95,.99,1]).rename("seconds").reset_index())
    gap_proof = _gap_reasons(formal)
    pairs = verify.stock_pairs(formal, comparisons, args.hot, list(math4.VALUE_COLUMNS))
    old = sources.validate_daily_keys(inputs.previous_instability(), pool, "signed old INSTABILITY")
    outputs = _write_stocks(store, formal, records, accepted)
    instability = [f for f in outputs if "/instability/values/" in f["path"]]
    if instability:
        supplement = next(r for r in identity["registries"] if "batch3a_round19" in r["path"])
        store.json("instability/manifest.json", dict(registry=supplement,
            code_sha=identity["code_sha"], source_clock_sha256=identity["clock_sha256"],
            files=instability, original_receipt=sources.INSTABILITY_REVIEW))
    return dict(status="verified" if not failed else "partial", gate=gate, source=selected_source if selected_source is not None else _source_telemetry(receipts),
        stock_cpu_seconds=cpu, stock_wall_seconds=calculate_wall,
        independent_audits=audits, accepted=accepted, failed=sorted(failed),
        missing=verify.missing_by_year(formal, math4.VALUE_COLUMNS, _structural_stocks(panel, days)),
        conflicts=conflicts, gap_reasons=gap_proof, vol_ruleset=dict(no_limit=int(no_limit.sum()),
            both_missing=int(formal.loc[no_limit,list(math4.VOL)].isna().all(axis=1).sum()), mismatch=volume_mismatch),
        instability_new_old=_new_old(formal,old), longest_gap_distribution=duration.to_dict("records"),
        pairs_over_095=[p for p in pairs if p["above_095"]], correlation_pairs=pairs,
        files=outputs, minute_inputs=minute_files)


def run(args):
    started, wall = moment(), time.perf_counter()
    admission_proof = admission(args)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    args.hot.mkdir(parents=True, exist_ok=True)
    store = Store(args.root, args.hot)
    records, registries = registrations(args.batch)
    identity = dict(batch=args.batch, registries=registries, code_sha=args.revision,
                    copy_manifest_sha256=sha256(sources.COPY_RECEIPT), transfer_receipt_sha256=sources.TRANSFER_RECEIPT_SHA,
                    clock_sha256=sources.CLOCK_SHA if args.batch=="4c" else None)
    if getattr(args, "reuse_signed_sources", False):
        if args.batch != "4c":
            raise ValueError("source choices apply only to batch 4c")
        import factor_candidates_batch4_selected_source as selected
        identity.update(source_summary_sha256=selected.SUMMARY_SHA,
                        selection_sha256=sha256(selected.SELECTION),
                        supplement_sha256=sha256(selected.mixed.SUPPLEMENT))
        if getattr(args, "reuse_primitives_from", None):
            prior = ObjectPublication.for_path(args.reuse_primitives_from)
            _, digest = prior.read_json(args.reuse_primitives_from/"COMPLETE.json", with_sha256=True)
            identity.update(primitive_continuation_root=str(args.reuse_primitives_from),
                            primitive_complete_sha256=digest)
    existing = store.get("COMPLETE.json")
    if existing:
        if existing["identity"] != identity:
            raise ValueError("completed run identity differs")
        for row in existing.get("files", []):
            store.read_frame(row)
        return existing
    from cleanup_s3_retired_trials import client
    retained, covered = native_capacity_state(store, client("wenjie"))
    capacity_proof = capacity(store, admission_proof, args, identity, retained=retained, covered=covered)
    control = Path() if args.attempt == "r01" else Path("attempts") / args.attempt
    store.json(control / "preflight.json", dict(admission_proof, capacity=capacity_proof), mutable=True)
    inputs = sources.Inputs(args.hot)
    raw, rules, market, comparisons = inputs.inspect_copies(args.batch)
    store.json(control / "verified-input-copies.json", dict(
        transfer_receipt=str(sources.TRANSFER_RECEIPT), transfer_receipt_sha256=sources.TRANSFER_RECEIPT_SHA,
        verified_at=moment(), files=inputs.inventory, bytes=sum(row["bytes"] for row in inputs.inventory)),
        mutable=True)
    print(json.dumps(dict(stage="input_copies_verified", files=len(inputs.inventory))), flush=True)
    reference, public = inputs.reference_inputs()
    days = [d for d in public if sources.WARMUP_FIRST <= d <= sources.LAST]
    pool = sources.signed_pool(raw, days)
    del raw
    common = (args, store, identity, records, inputs)
    if args.batch == "4a":
        result = run_4a(*common, pool, days, market, time.perf_counter()-wall)
    else:
        rules = sources.validate_daily_keys(rules, pool, "signed RULESET-06")
        result = run_4c(*common, reference, pool, days, rules, comparisons, time.perf_counter()-wall)
    result.update(identity=identity, start=started, end=moment(), wall_seconds=time.perf_counter()-wall,
                  accounts=["wenjie"], root=str(args.root), copy_files=inputs.inventory,
                  records=[r for r in records if r["variant_id"] in result.get("accepted",[])])
    store.json("acceptance.json", result)
    if result["status"] in {"verified","partial"} and result["files"]:
        store.json("COMPLETE.json", dict(identity=identity,status=result["status"],files=result["files"],
                                        accepted=result["accepted"], failed=result["failed"]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", choices=["4a","4c"], required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--hot", type=Path, required=True)
    parser.add_argument("--other-s3-bytes", type=int, required=True)
    parser.add_argument("--s3-base-floor-bytes", type=int, required=True,
                        help="Independently reconciled conservative minimum for the initial account base")
    parser.add_argument("--workers", type=int, default=15)
    parser.add_argument("--reuse-signed-sources", action="store_true",
                        help="Consume the registered source choices from signed 4c daily reductions")
    parser.add_argument("--reuse-primitives-from", type=Path,
                        help="Reuse immutable daily and minute primitives from the approved batch 4c run")
    parser.add_argument("--attempt", default="r01",
                        help="Use a fresh control subdirectory when retrying; value checkpoints remain immutable")
    args = parser.parse_args()
    if args.reuse_primitives_from is not None and (not args.reuse_signed_sources
            or args.reuse_primitives_from != ROOT/"batch4c/fc-batch4c-20261107-r01"
            or args.root == args.reuse_primitives_from):
        parser.error("primitive continuation requires a separate result root and the approved signed source")
    if not 1 <= args.workers <= 15 or min(args.other_s3_bytes, args.s3_base_floor_bytes) < 0:
        parser.error("invalid account resource allocation")
    if len(args.attempt) != 3 or args.attempt[0] != "r" or not args.attempt[1:].isascii() or not args.attempt[1:].isdigit():
        parser.error("attempt must be rNN")
    if args.root.parent != ROOT/f"batch{args.batch}" or not args.root.name.startswith(f"fc-batch{args.batch}-"):
        parser.error("the new run root must be on the specified wenjie hdd-store path")
    if args.hot.parent != Path("/tmp") or not args.hot.name.startswith("wenjie-fc-round20-"):
        parser.error("use a dedicated round 20 hot directory in tmpfs")
    result = run(args)
    print(json.dumps(json_safe(dict(status=result["status"], root=str(args.root),
                                   accepted=result.get("accepted", []))), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
