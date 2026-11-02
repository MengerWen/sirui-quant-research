"""具体股指期货合约的日线、近月分钟线与逐字段来源。"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from ..durable_control import durable_json
from ..read_cache import release_read_cache
from .rqdata_fetch import (BatchManifest, MINUTE_FIELDS, SCHEMAS, COMMON_COLUMNS,
                           _atomic_write_parquet, _reset_index, _sha256_file)
from .rqdata_minute_dataset import canonical_hash, QuotaWait
from .rqdata_network import DownloadWindowClosed

SYMBOLS = ("IF", "IH", "IC", "IM")
DAILY_FIELDS = (*MINUTE_FIELDS, "open_interest", "settlement")
FUTURES_FIELDS = (*MINUTE_FIELDS, "open_interest")


def normalize_bars(raw, *, dataset):
    schema = SCHEMAS[dataset]
    columns = [c for c in schema.columns if c not in COMMON_COLUMNS]
    if raw is None or raw.empty:
        return pd.DataFrame(columns=columns)
    frame = _reset_index(raw).rename(columns={"order_book_id": "rq_code"})
    key = next((k for k in ("datetime", "timestamp", "date") if k in frame), None)
    if key is None:
        raise ValueError("futures response lacks a time key")
    stamps = pd.to_datetime(frame[key], errors="raise")
    if stamps.dt.tz is not None:
        stamps = stamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    frame["date"] = stamps.dt.strftime("%Y-%m-%d")
    if "timestamp" in columns:
        frame["timestamp"] = stamps.astype("datetime64[ns]")
    frame["rq_code"] = frame.rq_code.astype(str)
    for field in set(columns) - {"rq_code", "date", "timestamp"}:
        frame[field] = pd.to_numeric(frame[field], errors="raise").astype("float64")
    if frame.duplicated(list(schema.primary_key)).any():
        raise ValueError("duplicate futures response keys")
    return frame[columns].sort_values(list(schema.primary_key)).reset_index(drop=True)


def active_contracts(information, day, symbol):
    return sorted((code for code, item in information.items()
                   if code.startswith(symbol) and item["listed_date"] <= day <= item["last_trading_date"]),
                  key=lambda code: (information[code]["last_trading_date"], code))


def immutable_json(path, value=None):
    path = Path(path)
    if value is not None and not path.exists():
        durable_json(path, dict(value=value, sha256=canonical_hash(value)))
    document = json.loads(path.read_text(encoding="utf-8"))
    if canonical_hash(document["value"]) != document["sha256"]:
        raise ValueError("signed futures metadata checksum differs")
    if value is not None and canonical_hash(document["value"]) != canonical_hash(value):
        raise ValueError("signed futures metadata identity differs")
    return document["value"]


class FuturesContracts:
    def __init__(self, root, *, requests, revision, information, dates, source_root,
                 source_manifest_sha256, output_budget_bytes=1024**3):
        self.root, self.requests, self.revision = Path(root), requests, revision
        self.information, self.dates = information, list(dates)
        self.source = Path(source_root)
        self.output_budget_bytes = output_budget_bytes
        transfer_path = self.source / "TRANSFER_MANIFEST.json"
        if _sha256_file(transfer_path) != source_manifest_sha256:
            raise ValueError("dominant minute publication differs from pinned source")
        transfer = json.loads(transfer_path.read_text(encoding="utf-8"))
        success = json.loads((self.source/"_SUCCESS").read_text(encoding="utf-8"))
        if (success["manifest_sha256"] != source_manifest_sha256 or transfer["producer"] != "wenjie"
                or transfer["run_id"] != self.source.name or transfer["producer_host"] != "dataserver-1"):
            raise ValueError("dominant minute publication is not signed by wenjie")
        self.source_files = {item["path"]: item for item in transfer["files"]}
        self.source_identity = dict(run_id=transfer["run_id"],
            transfer_manifest_sha256=source_manifest_sha256, revision=transfer["git_revision"])
        self.identity = dict(schema="rqdata-futures-contracts-v1", run_id=self.root.name,
            start=self.dates[0], end=self.dates[-1], dates=self.dates,
            symbols=list(SYMBOLS), information_sha256=canonical_hash(information),
            source=self.source_identity, daily_fields=list(DAILY_FIELDS),
            minute_fields=list(FUTURES_FIELDS), selection="nearest two inclusive live expiries before open",
            units=dict(volume="contract", open_interest="contract", total_turnover="CNY"))
        immutable_json(self.root/"identity.json", self.identity)
        immutable_json(self.root/"contract_information.json", information)
        self.manifest = BatchManifest(self.root/"batch_manifest.jsonl")

    def _batch(self, dataset, relative, codes, start, end, fields, frequency, fetcher=None):
        path = self.root/relative
        key = canonical_hash(dict(dataset=dataset, codes=sorted(codes), start=start, end=end,
                                  fields=list(fields), frequency=frequency))
        old = next((r for r in self.manifest.records if r.path == str(path)), None)
        if old is not None and old.batch_key != key:
            raise ValueError("futures shard request identity differs")
        def fetch():
            value = self.requests.request("get_price", lambda: self.requests.client.get_price(
                list(codes), start, end, frequency=frequency, fields=list(fields),
                adjust_type="none", skip_suspended=True), parameters=dict(codes=list(codes),
                start=start, end=end, fields=list(fields), frequency=frequency),
                estimated_rows=len(codes)*(240 if frequency == "1m" else len(self.dates)))
            frame = normalize_bars(value, dataset=dataset)
            if not frame.rq_code.isin(codes).all() or not frame.date.between(start, end).all():
                raise ValueError("futures response exceeds requested bounds")
            return frame
        record = self.manifest.run(dataset=dataset, batch_key=key, path=path,
            fetcher=fetcher or fetch, force=False, strict_cache=True, compression="zstd",
            propagate_errors=(QuotaWait, DownloadWindowClosed))
        if record.status == "failed" or record.duplicate_primary_keys:
            raise ValueError(record.error or "duplicate futures shard keys")
        return record

    def source_day(self, day):
        relative = f"futures/{day}.parquet"
        expected = self.source_files.get(relative)
        if expected is None:
            return pd.DataFrame(columns=["rq_code", "date", "timestamp", *MINUTE_FIELDS]), None
        path = self.source/relative
        if _sha256_file(path) != expected["sha256"]:
            raise ValueError("signed dominant minute shard content differs")
        frame = pd.read_parquet(path, columns=["rq_code", "date", "timestamp", *MINUTE_FIELDS])
        release_read_cache(path)
        return frame, dict(**self.source_identity, path=relative, sha256=expected["sha256"])

    def minute_day(self, day):
        selected = [(symbol, rank+1, code) for symbol in SYMBOLS
                    for rank, code in enumerate(active_contracts(self.information, day, symbol)[:2])]
        codes = [code for _, _, code in selected]
        source, provenance = self.source_day(day)
        reused = sorted(set(codes) & set(source.rq_code))
        missing = sorted(set(codes) - set(reused))
        records = {}
        if reused:
            records["reused"] = self._batch("minute_price", f"minute/reused/{day}.parquet",
                reused, day, day, MINUTE_FIELDS, "1m",
                fetcher=lambda: source.loc[source.rq_code.isin(reused)].copy())
            records["oi"] = self._batch("futures_open_interest", f"minute/oi/{day}.parquet",
                reused, day, day, ("open_interest",), "1m")
        if missing:
            records["new"] = self._batch("futures_minute", f"minute/new/{day}.parquet",
                missing, day, day, FUTURES_FIELDS, "1m")
        coverage, issues = [], []
        for symbol in SYMBOLS:
            if sum(selected_symbol == symbol for selected_symbol, _, _ in selected) != 2:
                issues.append(dict(symbol=symbol, issue="fewer than two live expiries"))
        frames = {kind: pd.read_parquet(record.path) for kind, record in records.items()}
        for symbol, rank, code in selected:
            price_kind, oi_kind = ("reused", "oi") if code in reused else ("new", "new")
            prices = frames[price_kind].loc[lambda f: f.rq_code.eq(code)]
            oi = frames[oi_kind].loc[lambda f: f.rq_code.eq(code)]
            same_keys = prices.timestamp.tolist() == oi.timestamp.tolist()
            if len(prices) != 240 or len(oi) != 240 or not same_keys:
                issues.append(dict(code=code, price_rows=len(prices), oi_rows=len(oi), same_keys=same_keys))
            coverage.append(dict(date=day, symbol=symbol, rank=rank, rq_code=code,
                price_path=Path(records[price_kind].path).relative_to(self.root).as_posix(),
                price_sha256=records[price_kind].content_sha256,
                open_interest_path=Path(records[oi_kind].path).relative_to(self.root).as_posix(),
                open_interest_sha256=records[oi_kind].content_sha256,
                price_origin_run=provenance["run_id"] if code in reused else self.root.name,
                price_origin_path=provenance["path"] if code in reused else None,
                price_origin_sha256=provenance["sha256"] if code in reused else None,
                rows=len(prices), open_interest_rows=len(oi)))
        paths = [record.path for record in records.values()]
        check = dict(date=day, selected=selected, issues=issues,
            expired_front=[code for _, rank, code in selected if rank == 1 and self.information[code]["last_trading_date"] < day],
            coverage=coverage, signed_paths={str(Path(p).relative_to(self.root)): _sha256_file(p) for p in paths})
        immutable_json(self.root/f"checks/days/{day}.json", check)
        for path in paths:
            release_read_cache(path)
        return check

    def daily(self):
        return self._batch("futures_daily", "daily.parquet", sorted(self.information),
            self.dates[0], self.dates[-1], DAILY_FIELDS, "1d")

    def finalize(self, *, comparison_days):
        daily = pd.read_parquet(self.root/"daily.parquet")
        release_read_cache(self.root/"daily.parquet")
        daily_issues, coverage, minute_issues, expired = [], [], [], []
        counts = daily.groupby(["date", "rq_code"]).size().to_dict()
        for day in self.dates:
            for symbol in SYMBOLS:
                active = active_contracts(self.information, day, symbol)
                missing = [code for code in active if counts.get((day, code), 0) != 1]
                if len(active) != 4 or missing:
                    daily_issues.append(dict(date=day, symbol=symbol, active=active, missing=missing))
            check = immutable_json(self.root/f"checks/days/{day}.json")
            coverage.extend(check["coverage"])
            minute_issues.extend(dict(date=day, **issue) for issue in check["issues"])
            expired.extend(dict(date=day, code=code) for code in check["expired_front"])
        index = pd.DataFrame(coverage)
        _atomic_write_parquet(index, self.root/"coverage.parquet", compression="zstd")
        comparisons = []
        for day in comparison_days:
            source, _ = self.source_day(day)
            sample = index.loc[index.date.eq(day)]
            reused = pd.concat([pd.read_parquet(self.root/path) for path in sample.price_path.unique()],
                               ignore_index=True) if len(sample) else pd.DataFrame()
            common = sorted(set(source.rq_code) & set(reused.get("rq_code", [])))
            keys = ["rq_code", "timestamp"]
            a = source.loc[source.rq_code.isin(common), keys+list(MINUTE_FIELDS)].sort_values(keys).reset_index(drop=True)
            b = reused.loc[reused.rq_code.isin(common), keys+list(MINUTE_FIELDS)].sort_values(keys).reset_index(drop=True)
            comparisons.append(dict(date=day, codes=common, rows=len(a), equal=a.equals(b),
                method="same-source six-field reuse assembly; no independent provider re-download"))
            for path in sample.price_path.unique():
                release_read_cache(self.root/path)
        checks = dict(daily_contract_count_issues=daily_issues, minute_count_issues=minute_issues,
            expired_front=expired, dominant_comparisons=comparisons,
            contract_count=len(self.information), daily_contract_days=len(daily),
            minute_contract_days=len(index), minute_rows=int(index.rows.sum()),
            open_interest_rows=int(index.open_interest_rows.sum()),
            reused_contract_days=int(index.price_origin_run.ne(self.root.name).sum()))
        durable_json(self.root/"checks/summary.json", checks)
        files = []
        for path in sorted(self.root.rglob("*")):
            if path.is_file() and path.name != "manifest.json":
                files.append(dict(path=path.relative_to(self.root).as_posix(),
                    bytes=path.stat().st_size, sha256=_sha256_file(path)))
        if sum(item["bytes"] for item in files) > self.output_budget_bytes:
            raise ValueError("futures output exceeded admitted budget")
        document = dict(**self.identity, revision=self.revision, complete=True, checks=checks,
            files=files, retention_review="2026-12-31", field_coverage="coverage.parquet")
        durable_json(self.root/"manifest.json", document)
        return document
