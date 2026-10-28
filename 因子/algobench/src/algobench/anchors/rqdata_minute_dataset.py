"""带额度、身份和阶段签收的米筐分钟数据集。"""
from __future__ import annotations

from datetime import datetime, time as clock_time
import hashlib
import importlib.metadata
import json
from pathlib import Path
import time
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

from ..durable_control import durable_json
from .rqdata_fetch import (BatchManifest, CIRCULATING_CAP_FACTOR, REFERENCE_FIELDS, SCHEMAS,
                           _atomic_write_parquet, _chunks, _sha256_file, fetch_minute_prices,
                           normalize_circulating_market_cap, normalize_price_bars,
                           normalize_suspension_status, to_rq_code)


class QuotaWait(RuntimeError):
    """额度不足，已完成分片保持可恢复。"""


class DownloadWindowClosed(RuntimeError):
    """当前处于任务禁止下载的交易时间。"""


def assert_download_window(moment: datetime, *, is_trading_day: Callable) -> None:
    local = moment.astimezone(ZoneInfo("Asia/Shanghai"))
    if is_trading_day(local.date()) and clock_time(8, 50) <= local.time().replace(tzinfo=None) < clock_time(15):
        raise DownloadWindowClosed(f"download window closed at {local.isoformat()}")


def quota_remaining(quota: dict) -> int:
    if "bytes_limit" not in quota or "bytes_used" not in quota:
        raise ValueError("quota response lacks bytes_limit or bytes_used")
    return max(0, int(quota["bytes_limit"]) - int(quota["bytes_used"]))


def canonical_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def normalize_index_future_instruments(instruments) -> dict:
    """IC/IM 到期日即最后交易日；同时保留供应商到期和退市日期。"""
    result = {}
    for item in instruments:
        if item.exchange != "CFFEX" or item.underlying_symbol not in {"IC", "IM"}:
            raise ValueError("only CFFEX IC/IM expiry semantics are supported")
        maturity = pd.Timestamp(item.maturity_date).date().isoformat()
        delisted = pd.Timestamp(item.de_listed_date).date().isoformat()
        if maturity != delisted:
            raise ValueError(f"index future maturity and delisting dates differ: {item.order_book_id}")
        result[item.order_book_id] = dict(order_book_id=item.order_book_id,
            last_trading_date=maturity, maturity_date=maturity, de_listed_date=delisted,
            last_trading_date_source="CFFEX IC/IM maturity_date, equal to de_listed_date",
            listed_date=str(item.listed_date), contract_multiplier=float(item.contract_multiplier))
    return result


class MinuteDataset:
    def __init__(self, root: Path, *, client, panel: pd.DataFrame, signal_sha256: str,
                 revision: str, window_check: Callable[[], None], version: str | None = None):
        self.root, self.client, self.window_check = Path(root), client, window_check
        self.revision = revision
        self.stock_batch_size = 256
        self.codes = sorted({to_rq_code(x) for x in panel["code"]})
        self.dates = sorted(pd.to_datetime(panel["date"]).dt.strftime("%Y-%m-%d").unique())
        self.version = version or importlib.metadata.version("rqdatac")
        self.identity = dict(schema="rqdata-minute-dataset-v1", signal_sha256=signal_sha256,
                             codes_sha256=canonical_hash(self.codes), dates_sha256=canonical_hash(self.dates),
                             rqdatac_version=self.version, adjust_type="none")
        self.root.mkdir(parents=True, exist_ok=True)
        if (self.root / "_SUCCESS").exists():
            raise ValueError("sealed minute dataset is immutable")
        identity_path = self.root / "identity.json"
        if identity_path.exists() and json.loads(identity_path.read_text()) != self.identity:
            raise ValueError("existing dataset identity differs")
        if not identity_path.exists():
            durable_json(identity_path, self.identity)
            durable_json(self.root / "codes.json", self.codes)
            durable_json(self.root / "dates.json", self.dates)
        self.batches = BatchManifest(self.root / "batch_manifest.jsonl", schema_version="rqdata-minute-v1")
        self.bytes_per_row = 128.0

    def _event(self, record: dict) -> None:
        with (self.root / "requests.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str, allow_nan=False) + "\n")

    def request(self, method: str, function: Callable, *, parameters: dict, estimated_rows: int):
        self.window_check()
        before = dict(self.client.user.get_quota())
        needed = max(65536, int(estimated_rows * self.bytes_per_row * 1.25))
        if quota_remaining(before) < needed:
            self._event(dict(status="quota_wait", method=method, parameters=parameters,
                             at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                             before=before, estimated_bytes=needed, revision=self.revision))
            raise QuotaWait(f"remaining quota {quota_remaining(before)} < estimated batch bytes {needed}")
        started, cpu = time.perf_counter(), time.process_time()
        at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        try:
            value = function()
        except Exception as exc:
            self._event(dict(status="failed", method=method, parameters=parameters, started_at=at,
                             ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), before=before,
                             error=f"{type(exc).__name__}: {str(exc)[:500]}", revision=self.revision))
            raise
        after = dict(self.client.user.get_quota())
        rows = len(value) if hasattr(value, "__len__") else 1
        consumed = int(after["bytes_used"]) - int(before["bytes_used"])
        if rows and consumed > 0:
            self.bytes_per_row = max(self.bytes_per_row, consumed / rows)
        self._event(dict(status="complete", method=method, parameters=parameters, started_at=at,
                         ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                         before=before, after=after, quota_bytes_delta=consumed, rows=rows,
                         wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu,
                         revision=self.revision))
        return value

    def _price_client(self):
        owner = self

        class AuditedPriceClient:
            def get_price(self, codes, start, end, **kwargs):
                return owner.request("get_price", lambda: owner.client.get_price(codes, start, end, **kwargs),
                                     parameters=dict(codes=codes, start=start, end=end, **kwargs),
                                     estimated_rows=len(codes) * 240)
        return AuditedPriceClient()

    def stock_day(self, day: str) -> dict:
        started, cpu = time.perf_counter(), time.process_time()
        record = fetch_minute_prices(self._price_client(), manifest=self.batches, root=self.root / "stocks",
                                     codes=self.codes, trade_date=day, batch_size=self.stock_batch_size)
        check = pd.read_parquet(record.path)
        if len(check) != record.rows or _sha256_file(record.path) != record.content_sha256:
            raise ValueError("minute shard durable reread differs")
        result = dict(date=day, rows=record.rows, bytes=Path(record.path).stat().st_size,
                      sha256=record.content_sha256, status=record.status,
                      wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu,
                      first_timestamp=str(check["timestamp"].min()), last_timestamp=str(check["timestamp"].max()))
        print(json.dumps({"stock_day": result}), flush=True)
        return result

    def references(self, *, start: str = "2025-09-01", cache_files: tuple[Path, ...] = ()) -> None:
        end = self.dates[-1]
        cache_audit = []
        reusable = {"price_reference": [], "circulating_market_cap": []}
        for source in cache_files:
            signature = _sha256_file(source)
            frame = pd.read_parquet(source)
            allowed = "provider" in frame and frame["provider"].eq("RQData").all()
            satisfied = []
            for dataset in reusable:
                fields = set(SCHEMAS[dataset].columns) - {"source", "provider", "schema_version", "fetched_at"}
                if allowed and fields.issubset(frame):
                    reusable[dataset].append(frame[list(fields)])
                    satisfied.append(dataset)
            cache_audit.append(dict(path=str(source), sha256=signature, rows=len(frame),
                                    provider_verified=bool(allowed), satisfies=satisfied))
        durable_json(self.root / "reference-cache-audit.json", cache_audit)
        calendar_path = self.root / "reference_calendar.json"
        if calendar_path.exists():
            calendar = json.loads(calendar_path.read_text())
        else:
            raw = self.request("get_trading_dates", lambda: self.client.get_trading_dates(start, end),
                               parameters=dict(start=start, end=end), estimated_rows=300)
            calendar = [pd.Timestamp(x).date().isoformat() for x in raw]
            durable_json(calendar_path, calendar)
        for dataset in reusable:
            cache = pd.concat(reusable[dataset], ignore_index=True) if reusable[dataset] else pd.DataFrame()
            if not cache.empty and cache.duplicated(["rq_code", "date"]).any():
                raise ValueError("conflicting duplicate cached reference rows")
            for number, codes in enumerate(_chunks(self.codes, 256)):
                path = self.root / "reference" / dataset / f"{number:03d}.parquet"
                key = f"{dataset}-{canonical_hash([codes, start, end])}"

                def fetch(codes=codes, dataset=dataset):
                    columns = [c for c in SCHEMAS[dataset].columns if c not in {"source", "provider", "schema_version", "fetched_at"}]
                    candidate = cache.loc[cache["rq_code"].isin(codes) & cache["date"].between(start, end)].copy() if not cache.empty else pd.DataFrame(columns=columns)
                    expected = pd.MultiIndex.from_product([codes, calendar], names=["rq_code", "date"])
                    coverage = pd.MultiIndex.from_frame(candidate[["rq_code", "date"]])
                    missing = expected.difference(coverage)
                    if len(missing) == 0:
                        return candidate
                    requests = [(codes, start, end)] if candidate.empty else [
                        (part["rq_code"].tolist(), day, day)
                        for day, part in missing.to_frame(index=False).groupby("date", sort=True)]
                    pieces = [candidate] if not candidate.empty else []
                    for requested_codes, first, last in requests:
                        if dataset == "price_reference":
                            raw = self.request("get_price", lambda: self.client.get_price(requested_codes, first, last, frequency="1d",
                                           fields=list(REFERENCE_FIELDS), adjust_type="none", skip_suspended=False),
                                           parameters=dict(codes=requested_codes, start=first, end=last, frequency="1d",
                                                           fields=list(REFERENCE_FIELDS), adjust_type="none", skip_suspended=False),
                                           estimated_rows=len(requested_codes) * len(calendar))
                            pieces.append(normalize_price_bars(raw, frequency="1d"))
                        else:
                            raw = self.request("get_factor", lambda: self.client.get_factor(requested_codes, CIRCULATING_CAP_FACTOR, first, last),
                                               parameters=dict(codes=requested_codes, factor=CIRCULATING_CAP_FACTOR, start=first, end=last),
                                               estimated_rows=len(requested_codes) * len(calendar))
                            pieces.append(normalize_circulating_market_cap(raw))
                    return pd.concat(pieces, ignore_index=True)

                record = self.batches.run(dataset=dataset, batch_key=key, path=path, fetcher=fetch,
                                           force=False, compression="zstd", strict_cache=True)
                if record.status == "failed" or record.duplicate_primary_keys:
                    raise ValueError(record.error or "duplicate daily reference")
        path = self.root / "reference" / "index_daily.parquet"

        def index_daily():
            raw = self.request("get_price", lambda: self.client.get_price(["000852.XSHG"], start, end, frequency="1d",
                                fields=list(REFERENCE_FIELDS), adjust_type="none", skip_suspended=False),
                                parameters=dict(codes=["000852.XSHG"], start=start, end=end, frequency="1d",
                                                fields=list(REFERENCE_FIELDS), adjust_type="none", skip_suspended=False),
                                estimated_rows=len(calendar))
            return normalize_price_bars(raw, frequency="1d")
        record = self.batches.run(dataset="price_reference", batch_key="index_daily", path=path,
                                  fetcher=index_daily, force=False, compression="zstd", strict_cache=True)
        if record.status == "failed":
            raise ValueError(record.error)
        for number, codes in enumerate(_chunks(self.codes, 256)):
            path = self.root / "reference/suspension_reference" / f"{number:03d}.parquet"
            def suspension(codes=codes):
                raw = self.request("is_suspended", lambda: self.client.is_suspended(codes, start, end),
                                   parameters=dict(codes=codes, start=start, end=end),
                                   estimated_rows=len(codes) * len(calendar))
                frame = normalize_suspension_status(raw).rename(columns={"code": "rq_code"})
                frame["rq_code"] = frame["rq_code"].map(to_rq_code)
                return frame
            item = self.batches.run(dataset="suspension_reference", batch_key=f"suspension-{canonical_hash([codes, start, end])}",
                                    path=path, fetcher=suspension, force=False, compression="zstd", strict_cache=True)
            if item.status == "failed" or item.duplicate_primary_keys:
                raise ValueError(item.error or "duplicate suspension reference")

    def market_minutes(self) -> None:
        dominant_path = self.root / "dominant_contracts.json"
        if dominant_path.exists():
            dominant = json.loads(dominant_path.read_text())
        else:
            dominant = {}
            for symbol in ("IC", "IM"):
                response = self.request("futures.get_dominant", lambda symbol=symbol: self.client.futures.get_dominant(
                    symbol, self.dates[0], self.dates[-1], rule=0, rank=1),
                    parameters=dict(symbol=symbol, start=self.dates[0], end=self.dates[-1], rule=0, rank=1), estimated_rows=len(self.dates))
                dominant[symbol] = {pd.Timestamp(day).date().isoformat(): str(code) for day, code in response.items()}
            durable_json(dominant_path, dominant)
        contracts = sorted({dominant[symbol][day] for symbol in dominant for day in self.dates})
        info_path = self.root / "contract_information.json"
        if not info_path.exists():
            raw = self.request("instruments", lambda: self.client.instruments(contracts),
                               parameters=dict(codes=contracts), estimated_rows=len(contracts))
            durable_json(info_path, normalize_index_future_instruments(raw))
        for day in self.dates:
            for group, codes in (("indices", ["000905.XSHG", "000852.XSHG"]),
                                 ("futures", [dominant[symbol][day] for symbol in ("IC", "IM")])):
                fetch_minute_prices(self._price_client(), manifest=self.batches, root=self.root / group,
                                     codes=codes, trade_date=day)

    def manifest(self, *, complete: bool = False) -> dict:
        files = []
        for path in sorted(self.root.rglob("*")):
            if path.is_file() and path.name != "manifest.json":
                item = dict(path=path.relative_to(self.root).as_posix(), sha256=_sha256_file(path), bytes=path.stat().st_size)
                if path.suffix == ".parquet":
                    import pyarrow.parquet as pq
                    item["rows"] = pq.ParquetFile(path).metadata.num_rows
                files.append(item)
        manifest = dict(**self.identity, run_id=self.root.name, revision=self.revision, complete=complete,
                        files=files, generated_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                        timestamp_note="供应商原始时间戳；使用方式由 K2 对照与首日证据确定",
                        retention_review="2026-12-31")
        durable_json(self.root / "manifest.json", manifest)
        return manifest
