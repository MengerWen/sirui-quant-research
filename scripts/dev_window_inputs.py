"""全开发期（308日）深市开盘窗口特征与独立报价输入签收与断点提取。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import time

import numpy as np
import pandas as pd
import pyarrow as pa

from dev_f54_days import (BANK, INDEX, PIN, collection_store, columns, doc, raw_array, relative,
                          require, scientific_identity, signed_panel, verify_bank_reference)
from dev_f54_window import FACTORS, recover

PINS = {
    "calendar.txt": "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94",
    "codes.txt": "0f909a53d6c86d6458dcad9f0233e1b10b0ec0730c8aa1c5a9d359e8762b39db",
    "d4b.scores": "51a4cc90919f33ae93359ab4c3e6487ecdb0335415a034ea7efc30484f434154",
    "prepare-audit.json": "01a8a44a2c21e57625ecd35f03fc9d1fb59bf9bb520ed2830595710273d641b0",
}
STATE_FACTORS = tuple(FACTORS[1:])
STATE_NAMES = tuple(f"F{num}" for num in STATE_FACTORS)
TRADE_STATE_IDX = (4, 5, 8)  # F91, F92, F95
RECEIPT_SCHEMA = "wholewindow-v1"


def signed(path):
    return sha256(path.read_bytes()).hexdigest()


def write(target, data):
    part = target.with_suffix(".tmp")
    part.write_text(json.dumps(data, allow_nan=False), encoding="utf8")
    os.replace(part, target)


def axes(work, *, tail=None):
    require(all(signed(work / name) == digest for name, digest in PINS.items()), "sealed work")
    all_days = (work / "calendar.txt").read_text().split()
    codes = pd.Index((work / "codes.txt").read_text().split())
    require(len(all_days) == 308 and all_days == sorted(set(all_days)) and
            all_days[0] == "2024-07-01" and all_days[-120] == "2025-04-10" and
            all_days[-60] == "2025-07-09" and all_days[-1] == "2025-09-30", "study dates")
    require(len(codes) == 2912 and codes.is_unique and codes.is_monotonic_increasing, "code axis")
    if tail is not None:
        require(1 <= tail <= len(all_days), "tail length")
        return all_days[-tail:], codes
    return all_days, codes


def scores(work, days, codes):
    result = {day: np.full(len(codes), np.nan) for day in days}
    axis = {s: i for i, s in enumerate(codes)}
    with (work / "d4b.scores").open("rb") as f:
        for line in f:
            day = line[:10].decode("ascii")
            if day not in result:
                continue
            date, venue, code, ch, value = line.decode("ascii").split()
            if ch == "morning":
                require(date == day and venue == "XSHE" and np.isfinite(float(value)), "morning keys")
                i = axis[code]
                require(np.isnan(result[day][i]), "unique D4b")
                result[day][i] = float(value)
    return result


def project(work, day, n):
    b, s = [(work / key / (day + ".bin")).read_bytes() for key in ("projection", "support")]
    header = struct.Struct("<10sII7d")
    date, count, width, *_ = header.unpack_from(b)
    require(date.decode("ascii") == day and width == 52 and struct.unpack_from("<10sI", s) == (date, count),
            "projection identity")
    ids = np.frombuffer(b, "<u4", count, header.size).astype(int)
    require(np.all(np.diff(ids) > 0) and ids[-1] < n and
            np.array_equal(ids, np.frombuffer(s, "<u4", count, 14)), "support identity")
    panel, support = np.full((n, 52), np.nan), np.full((n, 12), np.nan)
    panel[ids] = np.frombuffer(b, "<f8", offset=header.size + 4 * count).reshape(count, 52)
    support[ids] = np.frombuffer(s, "<f8", offset=14 + 4 * count).reshape(count, 12)
    observed = np.zeros(n, bool)
    observed[ids] = True
    return panel, support, observed, sha256(b).hexdigest(), sha256(s).hexdigest()


def quotes(panel, support, w, buy):
    i, k = 18 + 8 * w, 3 + 3 * w
    px = panel[:, i + buy]
    ok = ((px > 0) & (panel[:, i + 2] > 0) & (support[:, k + 1 + buy] > 0) & (support[:, k] == 0) &
          (panel[:, i + 3 + buy] == 0) & (panel[:, i + 5:i + 8] == 0).all(axis=1) & (panel[:, 0] > 0))
    return np.where(ok, px * panel[:, 0], np.nan)


def source(root, days, names):
    index = doc(INDEX, PIN)
    require(index["exchange"] == "XSHE" and index["columns"] == names, "raw scope")
    bank, = [b for b in index["banks"] if set(days).intersection(b["dates"])]
    require(relative(bank["root"]) == BANK and set(days) <= set(bank["dates"]), "bank")
    store = collection_store(bank, exchange="XSHE", hot_root=root)
    require(store.identity_hash == bank["identity_sha256"] and
            scientific_identity(store, "XSHE") == index["scientific_identity"], "science")
    verify_bank_reference(store, bank["acceptance"], days, "XSHE")
    return store, bank["acceptance"]["sha256"]


def _aggregate_stats(results):
    scalar_keys = ("raw", "scored", "observed", "scored_outside_seen", "seen_outside_raw",
                   "eligible", "matches", "member", "states", "both", "conflict", "invalid",
                   "entry", "exit", "all_11", "any_state", "all_trade3")
    agg = {k: int(sum(r["stats"][k] for r in results)) for k in scalar_keys}
    agg["state_known"] = {
        name: int(sum(r["stats"]["state_known"][name] for r in results))
        for name in STATE_NAMES
    }
    agg["state_unknown"] = {
        name: int(agg["raw"] - agg["state_known"][name])
        for name in STATE_NAMES
    }
    return agg


def run(work, root, count, workers, *, start=0, tag=None):
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    all_days, codes = axes(work)
    require(0 <= start < len(all_days) and 1 <= count <= len(all_days) - start and 1 <= workers <= 8,
            "bounded design")
    days = all_days[start:start + count]
    names, selected, spec = columns()
    store, bank = source(root, days, names)
    n = len(codes)
    cache = root / "days"
    cache.mkdir(parents=True, exist_ok=True)
    score = scores(work, days, codes)
    start_ts = time.monotonic()

    def one(day):
        fx, out, receipt = [cache / (day + suffix) for suffix in (".features.npz", ".outcomes.npz", ".receipt.json")]
        if receipt.exists():
            a = json.loads(receipt.read_bytes())
            require(a.get("schema") == RECEIPT_SCHEMA and a["day"] == day and a["bank"] == bank and
                    a["spec"] == spec and signed(fx) == a["features"] and signed(out) == a["outcomes"],
                    "signed resume")
            return a
        marker = store.read_json("day_receipts/" + day + "/model328/COMMIT.json")
        require(marker["run_identity_sha256"] == store.identity_hash, "commit identity")
        frame, digest, panel_sha, size = signed_panel(store, day, names, marker["receipt_sha256"])
        v, eps, tiny = raw_array(frame, selected)
        states, _, both, _, bad, invalid = recover(v, eps, tiny)
        ids = codes.get_indexer(frame.code)
        require((ids >= 0).all() and len(set(ids)) == len(ids), "factor keys")
        known = np.zeros(n, bool)
        known[ids] = True
        features = np.full((n, 35), np.nan)
        features[ids] = np.column_stack([v.reshape(-1, 24), states])
        p, s, seen, ps, ss = project(work, day, n)
        sc = score[day]
        scored = np.isfinite(sc)
        eligible = seen & (p[:, 2] > 0) & (p[:, 0] > 0) & (p[:, 8] > 0) & (p[:, 7] == 0)
        require(scored.any() and not (scored & ~known).any(), "D4b outside raw keys")
        entry, exit_px = quotes(p, s, 0, 1), quotes(p, s, 1, 0)
        complete = np.isfinite(entry + exit_px + quotes(p, s, 0, 0) + quotes(p, s, 1, 1))
        np.savez(fx, score=sc, raw=features, eligible=eligible, known=known)
        np.savez(out, entry=entry, exit=exit_px, complete=complete, mark=p[:, 1],
                 member=p[:, 9] > 0, turnover=p[:, 15])
        finite_states = np.isfinite(states)
        state_known = {name: int(finite_states[:, j].sum()) for j, name in enumerate(STATE_NAMES)}
        stats = dict(
            raw=int(known.sum()), scored=int(scored.sum()), observed=int(seen.sum()),
            scored_outside_seen=int((scored & ~seen).sum()), seen_outside_raw=int((seen & ~known).sum()),
            eligible=int(eligible.sum()), matches=int((known & scored & seen).sum()),
            member=int((p[:, 9] > 0).sum()), states=int(finite_states.sum()),
            both=int(both.sum()), conflict=int(bad.sum()), invalid=int(invalid.sum()),
            entry=int(np.isfinite(entry).sum()), exit=int(np.isfinite(exit_px).sum()),
            all_11=int(finite_states.all(axis=1).sum()),
            any_state=int(finite_states.any(axis=1).sum()),
            all_trade3=int(finite_states[:, TRADE_STATE_IDX].all(axis=1).sum()),
            state_known=state_known,
        )
        a = dict(schema=RECEIPT_SCHEMA, day=day, bank=bank, spec=spec, receipt=digest, panel=panel_sha,
                 size=size, projection=ps, support=ss, features=signed(fx), outcomes=signed(out), stats=stats)
        write(receipt, a)
        return a

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = []
        for i, res in enumerate(pool.map(one, days), 1):
            results.append(res)
            if i % 10 == 0 or i == count:
                print("accepted", i, "of", count, "elapsed", round(time.monotonic() - start_ts, 2), flush=True)

    records = []
    alignment_days = []
    for prev, cur in zip(days, days[1:]):
        with np.load(cache / (prev + ".outcomes.npz"), allow_pickle=False) as lag, \
                np.load(cache / (cur + ".features.npz"), allow_pickle=False) as x:
            member = lag["member"]
            scored_mask = np.isfinite(x["score"])
            pool = member & x["eligible"] & scored_mask
            require(pool.any() and x["known"][pool].all(), "member score join")
            n_pool = int(pool.sum())
            top = (n_pool * 2 + 99) // 100
            width = (n_pool * 5 + 99) // 100 - top
            unqualified = int((member & ~x["eligible"]).sum())
            missing_score = int((member & x["eligible"] & ~scored_mask).sum())
            without_panel = int((member & ~x["known"]).sum())
            prior_cnt = int(member.sum())
            require(prior_cnt == unqualified + missing_score + n_pool, "previous member denominator")
            pool_states = np.isfinite(x["raw"][pool, 24:])
            known_cnt = pool_states.sum(axis=1)
            records.append(n_pool)
            alignment_days.append(dict(
                day=cur, prior_day=prev, prior=prior_cnt, unqualified=unqualified,
                missing_score=missing_score, scored=n_pool, without_panel=without_panel,
                head_slots=top, tail_slots=width,
                pool_all_11=int((known_cnt == 11).sum()),
                pool_partial=int(((known_cnt > 0) & (known_cnt < 11)).sum()),
                pool_no_state=int((known_cnt == 0).sum()),
                pool_all_trade3=int(pool_states[:, TRADE_STATE_IDX].all(axis=1).sum()),
            ))

    align_totals = {
        k: int(sum(d[k] for d in alignment_days))
        for k in ("prior", "unqualified", "missing_score", "scored", "without_panel",
                  "head_slots", "tail_slots", "pool_all_11", "pool_partial",
                  "pool_no_state", "pool_all_trade3")
    } if alignment_days else {}
    out_tag = tag or (str(count) if start == 0 else f"s{start}-n{count}")
    manifest = dict(
        schema=RECEIPT_SCHEMA, index=PIN, bank=bank, spec=spec, identity=store.identity_hash,
        axis=PINS, start=start, day_count=len(days), first_day=days[0], last_day=days[-1],
        days=results, aggregates=_aggregate_stats(results),
        alignment_totals=align_totals, alignment_days=alignment_days,
        pool_min=min(records) if records else None,
        pool_max=max(records) if records else None,
        pool_sum=sum(records),
    )
    write(root / f"source-{out_tag}.json", manifest)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("count", type=int)
    parser.add_argument("workers", type=int)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--tag", type=str, default=None)
    args = parser.parse_args(argv)
    run(args.work, args.root, args.count, args.workers, start=args.start, tag=args.tag)


if __name__ == "__main__":
    main()
