"""Read published R06 comparison inputs with their original signed identities."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from algobench.artifact_io import ObjectPublication
from algobench.formal_factor_collection import open_collection, validate_factor_panel
from algobench.formal_model328_sources import source_panel_frame
from atlas_market import evaluation_manifest_sha256
from build_factor_result_collection import collection_store


def read_json(path, expected_sha):
    path = Path(path)
    publication = ObjectPublication.for_path(path)
    if publication is None:
        raw = path.read_bytes()
        body, digest = json.loads(raw), sha256(raw).hexdigest()
    else:
        body, digest = publication.read_json(path, with_sha256=True)
    if digest != expected_sha:
        raise ValueError(f"expected signed version differs at {path}")
    return body


def signed_frame(row, hot, *, columns, filters=None):
    source = Path(row["path"])
    publication = ObjectPublication.for_path(source)
    if publication is None:
        raise ValueError(f"no native object publication for {source}")
    with TemporaryDirectory(prefix="verified-", dir=hot) as directory:
        path = Path(directory) / "part.parquet"
        publication.stage_verified(source, path, expected_sha256=row["sha256"],
                                   maximum_bytes=64 * 1024**2)
        return pd.read_parquet(path, columns=columns, filters=filters)


class AnchorReader:
    def __init__(self, spec, market, hot):
        document = read_json(spec["path"], spec["sha256"])
        if document["exchange"] != market:
            raise ValueError("anchor market differs from collection")
        self.collection = open_collection(document, store_loader=lambda row: collection_store(
            row, exchange=market, hot_root=hot))
        self.market = market
        self.manifest_sha = evaluation_manifest_sha256(market, self.collection.science)

    @lru_cache(maxsize=2)
    def day(self, date):
        store = self.collection.store_for(date)
        base = store._base(date, "model328")
        commit = store.read_json(base / "COMMIT.json")
        receipt, digest = store.publisher.read_json(store.root / base / "receipt.json", with_sha256=True)
        if (commit["receipt_sha256"] != digest or commit["run_identity_sha256"] != store.identity_hash
                or receipt["run_identity_sha256"] != store.identity_hash or receipt["status"] != "accepted"
                or receipt["date"] != date or receipt["columns"] != self.collection.columns
                or not receipt["business_correctness_passed"] or not receipt["resource_passed"]):
            raise ValueError(f"invalid accepted factor panel receipt for {date}")
        artifact, = [row for row in receipt["artifacts"] if row["role"] == "panel"]
        historical = self.collection.campaign_days.get(date)
        if historical and (historical["receipt_sha256"], historical["panel_sha256"]) != (digest, artifact["sha256"]):
            raise ValueError(f"signed historical panel differs for {date}")
        store.hot_root.mkdir(parents=True, exist_ok=True)
        frame = validate_factor_panel(source_panel_frame(store, artifact), self.collection.columns,
                                     exchange=self.market, day=date,
                                     stock_keys_sha256=store.identity["stock_keys_sha256"][date])
        return frame.set_index("code"), dict(
            panel_sha256=artifact["sha256"], panel_path=artifact["path"],
            receipt_sha256=digest, manifest_sha256=self.manifest_sha,
            runtime=self.collection.science,
        )


class GainmassReader:
    def __init__(self, spec, hot):
        import run_factor_candidates_tplusone_round15 as round15
        self.hot = hot
        self.round15 = round15
        self.spec = spec
        self.root = Path(spec["path"]).parent
        complete = read_json(spec["path"], spec["sha256"])
        if complete["status"] != "verified":
            raise ValueError("Round 15 source is not signed")
        manifest, = [row for row in complete["files"] if Path(row["path"]).name == "manifest.json"]
        self.manifest = read_json(manifest["path"], manifest["sha256"])
        preregister_sha = sha256(round15.prior.PRE.read_bytes()).hexdigest()
        if (self.manifest["preregister_sha256"] != preregister_sha
                or complete["preregister_sha256"] != preregister_sha):
            raise ValueError("Round 15 preregistration differs")
        reference_path = round15.batch2.RAW / "inputs/manifest.json"
        self.l1 = read_json(reference_path, self.manifest["input_manifest_sha256"])
        if not self.l1["complete"]:
            raise ValueError("Round 15 reference source is incomplete")
        round15.worker_init(hot)

    @lru_cache(maxsize=4)
    def anchors(self, market, year, columns):
        key = {"XSHG": "sse", "XSHE": "szse"}[market]
        row, = [row for row in self.manifest["files"] if row["market"] == key and row["year"] == year]
        return signed_frame(row, self.hot, columns=["date", "code", *columns]).set_index(["date", "code"]), row

    def stock(self, day, code):
        calendar = self.l1["days"]
        previous_day = calendar[calendar.index(day) - 1]
        want = [previous_day, day]
        codes = pd.Series([code], dtype="string")
        current, current_sources = self.round15.minutes(day, codes)
        previous, previous_sources = self.round15.minutes(previous_day, codes)
        raw, reference_sources = [], []
        for month in sorted({d[:7] for d in want}):
            row, = [row for row in self.l1["files"] if row["month"] == month]
            reference_sources.append(row)
            raw.append(signed_frame(row, self.hot, columns=["date", "code", "close", "prev_close"],
                                    filters=[("date", "in", want), ("code", "==", code)]))
        price = pd.concat(raw).set_index("date", verify_integrity=True)
        if set(price.index) != set(want) or previous.empty:
            raise ValueError("signed previous minutes or reference prices are missing")
        k = float(price.loc[day, "prev_close"]) / float(price.loc[previous_day, "close"])
        identities = dict(complete=self.spec, input_manifest_sha256=self.manifest["input_manifest_sha256"],
                          previous_day=previous_day, previous_minutes=previous_sources,
                          current_minutes=current_sources, references=reference_sources)
        return previous, current, k, previous_day, identities
