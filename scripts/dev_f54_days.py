"""复核四个指定开发日的未缩放深市开盘状态，只保存无证券维度的计数及分布。"""
import argparse
from io import BytesIO
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

import _bootstrap
from algobench.formal_factor_collection import scientific_identity, validate_factor_panel, verify_bank_reference
from build_factor_result_collection import collection_store
from dev_f54_window import columns, describe, doc, fetch, relative, require, selftest, raw_array

INDEX = "published/szse-model328-factor-bank/szse-incremental-completion-20261101/result-collection-final.json"
PIN = "3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6"
BANK = "published/szse-model328-factor-bank/corrected344-v3-production-20261029T160636Z/factor-bank"
DAYS = {
    "2024-07-01": "ef71042d41bc8ad14a35c8bc572de488f75508401504531e5554f8026ab2f8d0",
    "2024-10-29": "a8dc95923132e8990f44bc3114771804cc2150ea3e01a9c8fdcd9ad89509ba67",
    "2025-04-17": "f24bf8b22ad98fe852fda33ff79cc6becc32a642664e58daa63d63546b5f0e6b",
    "2025-09-23": "c1a789483cf3d25f16cc5fac18e1cd6973406b8d515214f54cee2bbfe4ce228a",
}


def denominators(group):
    n = group["rows"]
    complete = group["all_11"]
    require(complete <= group["any_state"] <= n, "coverage order")
    group.update(keep_rows=n, complete_rows=complete, lost_rows=n-complete,
                 lost_known_cells=group["recovered"]-11*complete)
    require(sum(v["recovered"] for v in group["states"].values()) == group["recovered"], "cells")
    for state in group["states"].values():
        known = state["recovered"]
        require(complete <= known <= n and known+state["unknown"] == n, "state coverage")
        state.update(keep_rows=n, known_rows=known, complete_rows=complete,
                     lost_known_rows=known-complete)


def signed_panel(store, day, names, expected_digest):
    require(day <= "2025-09-30" and day in store.identity["canonical_dates"], "allowed day")
    key = BANK+"/model328/shards/date="+day+".parquet"
    expected = doc(BANK+"/day_receipts/"+day+"/model328/receipt.json", expected_digest)
    panel, = [a for a in expected["artifacts"] if a["role"] == "panel"]
    require(expected["date"] == day and relative(panel["path"]) == key, "isolated shard")
    receipt, digest = store.load_with_sha256(day, "model328")
    require(digest == expected_digest and receipt["columns"] == names, "accepted day")
    raw = fetch(key, panel["sha256"])
    pf = pq.ParquetFile(BytesIO(raw))
    require(pf.schema.names == ["date", "code", *names] and pf.num_row_groups, "raw layout")
    for i in range(pf.num_row_groups):
        s = pf.metadata.row_group(i).column(0).statistics
        require(s and s.has_min_max and str(s.min)[:10] == str(s.max)[:10] == day, "physical day")
    data = validate_factor_panel(pf.read(use_threads=False).to_pandas(), names, exchange="XSHE",
                                 day=day, stock_keys_sha256=store.identity["stock_keys_sha256"][day])
    return data, digest, panel["sha256"], len(raw)


def measure(store, day, names, selected):
    data, digest, panel_sha, size = signed_panel(store, day, names, DAYS[day])
    values, eps, tiny = raw_array(data, selected)
    summary = describe(values, eps, tiny)
    for name in ("all_rows", "low", "other_positive"):
        denominators(summary[name])
    return dict(receipt_sha256=digest, panel_sha256=panel_sha, panel_bytes=size,
                eps=eps, tiny=tiny, **summary)


def main(target):
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    tests = selftest()
    names, selected, spec = columns()
    index = doc(INDEX, PIN)
    require(index["exchange"] == "XSHE" and index["columns"] == names, "unscaled XSHE scope")
    bank, = [b for b in index["banks"] if set(b["dates"]).intersection(DAYS)]
    require(relative(bank["root"]) == BANK and set(DAYS) <= set(bank["dates"]), "bank")
    store = collection_store(bank, exchange="XSHE", hot_root=target.parent)
    require(store.identity_hash == bank["identity_sha256"] and
            scientific_identity(store, "XSHE") == index["scientific_identity"], "production identity")
    verify_bank_reference(store, bank["acceptance"], list(DAYS), "XSHE")
    output = dict(index_sha256=PIN, scope_sha256=spec, identity=store.identity_hash,
                  acceptance_sha256=bank["acceptance"]["sha256"], tests=tests,
                  days={d:measure(store, d, names, selected) for d in DAYS})
    with target.open("x", encoding="utf8") as f:
        json.dump(output, f, allow_nan=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    main(parser.parse_args().output)
