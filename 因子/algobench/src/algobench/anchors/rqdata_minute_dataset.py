"""带额度、身份和阶段签收的米筐分钟数据集。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import importlib.metadata
import json
from pathlib import Path
import time
from typing import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

import pandas as pd

from ..durable_control import durable_json
from .rqdata_fetch import (BatchManifest, CIRCULATING_CAP_FACTOR, MINUTE_FIELDS, REFERENCE_FIELDS, SCHEMAS,
                           _atomic_write_parquet, _chunks, _sha256_file, fetch_minute_prices,
                           normalize_circulating_market_cap, normalize_price_bars,
                           normalize_suspension_status, to_rq_code)
from .rqdata_network import DownloadWindowClosed, assert_download_window  # 旧调用方从本模块导入
from ..read_cache import release_read_cache


class QuotaWait(RuntimeError):
    """额度不足，已完成分片保持可恢复。"""


def quota_remaining(quota: dict) -> int:
    if "bytes_limit" not in quota or "bytes_used" not in quota:
        raise ValueError("quota response lacks bytes_limit or bytes_used")
    return max(0, int(quota["bytes_limit"]) - int(quota["bytes_used"]))


def canonical_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def normalize_index_future_instruments(instruments) -> dict:
    """中金所股指期货到期日即最后交易日。"""
    result = {}
    for item in instruments:
        if item.exchange != "CFFEX" or item.underlying_symbol not in {"IF", "IH", "IC", "IM"}:
            raise ValueError("only CFFEX IF/IH/IC/IM expiry semantics are supported")
        maturity = pd.Timestamp(item.maturity_date).date().isoformat()
        delisted = pd.Timestamp(item.de_listed_date).date().isoformat()
        if maturity != delisted:
            raise ValueError(f"index future maturity and delisting dates differ: {item.order_book_id}")
        result[item.order_book_id] = dict(order_book_id=item.order_book_id,
            last_trading_date=maturity, maturity_date=maturity, de_listed_date=delisted,
            last_trading_date_source="CFFEX index future maturity_date, equal to de_listed_date",
            listed_date=str(item.listed_date), contract_multiplier=float(item.contract_multiplier))
    return result


def daily_a_share_codes(instruments: pd.DataFrame, day: str) -> list[str]:
    """筛选当日存续的沪深 A 股，上市日包含、退市日不包含。"""
    work = instruments.rename(columns={"order_book_id": "rq_code"}).copy()
    required = {"rq_code", "listed_date", "de_listed_date"}
    if not required.issubset(work):
        raise ValueError("daily instruments lack listing boundaries")
    if work.rq_code.duplicated().any():
        raise ValueError("duplicate daily instruments")
    a_share = work.rq_code.str.match(r"^(?:[03]\d{5}\.XSHE|6\d{5}\.XSHG)$")
    work = work.loc[a_share]
    listed = pd.to_datetime(work.listed_date, errors="coerce", format="ISO8601")
    raw_delisted = work.de_listed_date.astype(str)
    open_end = raw_delisted.isin(["0000-00-00", "None", "NaT", "nan", ""])
    delisted = pd.to_datetime(work.de_listed_date.where(~open_end), errors="coerce", format="ISO8601")
    if listed.isna().any() or (delisted.isna() & ~open_end).any():
        raise ValueError("invalid listing boundaries")
    active = listed.le(pd.Timestamp(day)) & (open_end | delisted.gt(pd.Timestamp(day)))
    return sorted(work.loc[active, "rq_code"].tolist())


def minute_stock_code(value) -> str:
    text = str(value)
    if text.isdigit() and len(text) <= 6:
        text = text.zfill(6)
        text += ".XSHG" if text.startswith("6") else ".XSHE"
    import re
    if not re.fullmatch(r"(?:[03]\d{5}\.XSHE|6\d{5}\.XSHG)", text):
        raise ValueError(f"not a Shanghai/Shenzhen A-share code: {text!r}")
    return text


class RQDataRequests:
    def __init__(self, root: Path, *, client, revision: str, window_check, adaptive_quota_estimates=True):
        self.root, self.client, self.revision = Path(root), client, revision
        self.window_check, self.bytes_per_row = window_check, 128.0
        self.adaptive_quota_estimates = adaptive_quota_estimates
        self.root.mkdir(parents=True, exist_ok=True)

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
        if self.adaptive_quota_estimates and rows and consumed > 0:
            self.bytes_per_row = max(self.bytes_per_row, consumed / rows)
        self._event(dict(status="complete", method=method, parameters=parameters, started_at=at,
                         ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                         before=before, after=after, quota_bytes_delta=consumed, rows=rows,
                         wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu,
                         revision=self.revision))
        return value


class SignedMinuteSourceClient:
    """调用方先验证发布合同；此适配仅复用已签收原始分钟，单日驻留。"""

    def __init__(self, client, *, root, audit_path, version, universes_sha256):
        self.client, self.root, self.audit_path = client, Path(root), Path(audit_path)
        document = json.loads((self.root/"manifest.json").read_text())
        identity = document["identity"]
        if (document.get("complete") is not True or identity.get("schema") != "szse683-atlas-minute-source-v1"
                or identity.get("frequency") != "1m" or identity.get("adjust_type") != "none"
                or identity.get("skip_suspended") is not True or set(identity.get("fields", [])) != set(MINUTE_FIELDS)
                or identity.get("rqdatac_version") != version
                or identity.get("request_universes_sha256") != universes_sha256):
            raise ValueError("minute source identity differs")
        for name, field in (("requests.jsonl", "requests_sha256"), ("batch_manifest.jsonl", "batch_manifest_sha256")):
            if _sha256_file(self.root/name) != document[field]:
                raise ValueError("minute source audit signature differs")
        self.provenance = dict(root=str(self.root), manifest_sha256=_sha256_file(self.root/"manifest.json"),
            identity=identity, records=document["records"], requests_sha256=document["requests_sha256"],
            batch_manifest_sha256=document["batch_manifest_sha256"], executed_code_revision=document["executed_code_revision"])
        self.days = {}
        for record in document["records"]:
            day = record["date_min"]
            path = self.root/"stocks"/(day+".parquet")
            if (record["dataset"] != "minute_price" or record["provider"] != "RQData"
                    or record["status"] not in {"fetched", "cached", "reused"}
                    or day != record["date_max"] or Path(record["path"]) != path or day in self.days):
                raise ValueError("minute source batch identity differs")
            check = json.loads((self.root/"checks"/(day+".json")).read_text())
            codes = frozenset(map(minute_stock_code, check["requested_codes"]))
            if (not codes or any(not c.endswith(".XSHE") for c in codes) or not check["passed"]
                    or not check["native_verified"] or check["content_sha256"] != record["content_sha256"]):
                raise ValueError("minute source day acceptance differs")
            self.days[day] = dict(path=path, codes=codes, record=record)
        if set(self.days) != set(identity["dates"]):
            raise ValueError("minute source date coverage differs")
        self._day, self._frame = None, None

    def __getattr__(self, name):
        return getattr(self.client, name)

    def get_price(self, codes, start, end, **kwargs):
        source = self.days.get(start)
        if (source is None or start != end or kwargs.get("frequency") != "1m"
                or kwargs.get("adjust_type") != "none" or kwargs.get("skip_suspended") is not True
                or set(kwargs.get("fields", [])) != set(MINUTE_FIELDS)):
            return self.client.get_price(codes, start, end, **kwargs)
        covered = sorted(set(codes) & source["codes"])
        if not covered:
            return self.client.get_price(codes, start, end, **kwargs)
        if self._day != start:
            path = source["path"]
            if _sha256_file(path) != source["record"]["content_sha256"]:
                raise ValueError("signed minute source content differs")
            frame = pd.read_parquet(path)
            if (len(frame) != source["record"]["rows"] or not frame.date.eq(start).all()
                    or not frame.rq_code.isin(source["codes"]).all()
                    or frame.duplicated(["rq_code", "timestamp"]).any()):
                raise ValueError("minute source content keys differ")
            self._frame, self._day = frame[["rq_code", "timestamp", *MINUTE_FIELDS]], start
            release_read_cache(path)
        cached = self._frame.loc[self._frame.rq_code.isin(covered)].rename(
            columns=dict(rq_code="order_book_id", timestamp="datetime")).set_index(["order_book_id", "datetime"])
        missing = sorted(set(codes)-source["codes"])
        pieces = [cached]
        if missing:
            response = self.client.get_price(missing, start, end, **kwargs)
            if response is not None:
                pieces.append(response)
        result = pd.concat(pieces).sort_index()
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(date=start, requested_codes=list(codes), reused_codes=covered,
                network_codes=missing, source_path=str(source["path"]),
                source_sha256=source["record"]["content_sha256"], source_manifest_sha256=self.provenance["manifest_sha256"]))+"\n")
        return result


class MinuteDataset(RQDataRequests):
    def __init__(self, root: Path, *, client, panel: pd.DataFrame, signal_sha256: str,
                 revision: str, window_check: Callable[[], None], version: str | None = None,
                 daily_universes: Mapping[str, Sequence[str]] | None = None,
                 prior_coverage: Mapping[str, Sequence[str]] | None = None,
                 prior_identity: dict | None = None,
                 index_codes: Sequence[str] = ("000905.XSHG", "000852.XSHG"),
                 future_symbols: Sequence[str] = ("IC", "IM")):
        self.root, self.client, self.window_check = Path(root), client, window_check
        self.revision = revision
        # 共享额度计数不等于本请求的载荷；逐日数据使用分钟 schema 的固定保守预算。
        self.adaptive_quota_estimates = daily_universes is None
        self.stock_batch_size = 256
        self.index_codes, self.future_symbols = tuple(index_codes), tuple(future_symbols)
        if (not self.index_codes or len(set(self.index_codes)) != len(self.index_codes)
                or not self.future_symbols or len(set(self.future_symbols)) != len(self.future_symbols)
                or not set(self.future_symbols) <= {"IF", "IH", "IC", "IM"}):
            raise ValueError("invalid market minute configuration")
        self.daily_universes = ({day: sorted(set(map(minute_stock_code, codes)))
                                 for day, codes in sorted(daily_universes.items())}
                                if daily_universes is not None else None)
        self.prior_coverage = {day: sorted(set(map(minute_stock_code, codes)))
                               for day, codes in sorted((prior_coverage or {}).items())}
        if self.daily_universes is not None:
            self.codes = sorted({code for codes in self.daily_universes.values() for code in codes})
            self.dates = list(self.daily_universes)
        else:
            self.codes = sorted({to_rq_code(x) for x in panel["code"]})
            self.dates = sorted(pd.to_datetime(panel["date"]).dt.strftime("%Y-%m-%d").unique())
        self.version = version or importlib.metadata.version("rqdatac")
        self.identity = dict(schema="rqdata-minute-dataset-v1", signal_sha256=signal_sha256,
                             codes_sha256=canonical_hash(self.codes), dates_sha256=canonical_hash(self.dates),
                             rqdatac_version=self.version, adjust_type="none")
        if self.daily_universes is not None:
            if not self.dates or self.dates != list(self.daily_universes):
                raise ValueError("daily universe dates differ")
            if self.prior_coverage and not prior_identity:
                raise ValueError("prior coverage requires sealed source identity")
            self.identity = dict(schema="rqdata-minute-daily-universe-v1",
                codes_sha256=canonical_hash(self.codes), dates_sha256=canonical_hash(self.dates),
                daily_universes_sha256=canonical_hash(self.daily_universes),
                prior_coverage_sha256=canonical_hash(self.prior_coverage), prior_identity=prior_identity,
                cutoff_date=self.dates[-1], rqdatac_version=self.version, adjust_type="none",
                index_codes=list(self.index_codes), future_symbols=list(self.future_symbols))
        elif (self.index_codes, self.future_symbols) != (("000905.XSHG", "000852.XSHG"), ("IC", "IM")):
            self.identity.update(index_codes=list(self.index_codes), future_symbols=list(self.future_symbols))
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
        controls = {"codes.json": self.codes, "dates.json": self.dates}
        if self.daily_universes is not None:
            controls.update({"daily_universes.json": self.daily_universes, "prior_coverage.json": self.prior_coverage})
        for name, value in controls.items():
            path = self.root / name
            if path.exists() and json.loads(path.read_text()) != value:
                raise ValueError(f"dataset identity control differs: {name}")
            if not path.exists():
                durable_json(path, value)
        self.batches = BatchManifest(self.root / "batch_manifest.jsonl", schema_version="rqdata-minute-v1")
        self.bytes_per_row = 128.0

    @classmethod
    def from_daily_universes(cls, root: Path, *, daily_universes, **kwargs):
        panel = pd.DataFrame(columns=["date", "code"])
        return cls(root, panel=panel, signal_sha256="", daily_universes=daily_universes, **kwargs)

    def _price_client(self):
        owner = self

        class AuditedPriceClient:
            def get_price(self, codes, start, end, **kwargs):
                return owner.request("get_price", lambda: owner.client.get_price(codes, start, end, **kwargs),
                                     parameters=dict(codes=codes, start=start, end=end, **kwargs),
                                     estimated_rows=len(codes) * 240)
        return AuditedPriceClient()

    def stock_day(self, day: str, *, market: str | None = None) -> dict:
        started, cpu = time.perf_counter(), time.process_time()
        if self.daily_universes is not None:
            if market not in {"XSHE", "XSHG"}:
                raise ValueError("daily stock fetch requires XSHE or XSHG market")
            codes = sorted(set(self.daily_universes[day]) - set(self.prior_coverage.get(day, [])))
            codes = [code for code in codes if code.endswith("." + market)]
            parts = []
            for number, batch in enumerate(_chunks(codes, self.stock_batch_size)):
                record = fetch_minute_prices(self._price_client(), manifest=self.batches,
                    root=self.root / "stocks" / market / f"{number:03d}", codes=batch,
                    trade_date=day, batch_size=self.stock_batch_size,
                    propagate_errors=(QuotaWait, DownloadWindowClosed))
                frame = pd.read_parquet(record.path)
                if len(frame) != record.rows or _sha256_file(record.path) != record.content_sha256:
                    raise ValueError("minute shard durable reread differs")
                parts.append(dict(path=str(record.path), rows=record.rows, bytes=Path(record.path).stat().st_size,
                                  sha256=record.content_sha256, status=record.status))
            return dict(date=day, market=market, requested_codes=len(codes), parts=parts,
                rows=sum(p["rows"] for p in parts), bytes=sum(p["bytes"] for p in parts),
                wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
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

    def market_minutes(self, *, days: Sequence[str] | None = None) -> None:
        dominant_path = self.root / "dominant_contracts.json"
        if dominant_path.exists():
            dominant = json.loads(dominant_path.read_text())
        else:
            dominant = {}
            for symbol in self.future_symbols:
                response = self.request("futures.get_dominant", lambda symbol=symbol: self.client.futures.get_dominant(
                    symbol, self.dates[0], self.dates[-1], rule=0, rank=1),
                    parameters=dict(symbol=symbol, start=self.dates[0], end=self.dates[-1], rule=0, rank=1), estimated_rows=len(self.dates))
                dominant[symbol] = {pd.Timestamp(day).date().isoformat(): str(code) for day, code in response.items()}
            durable_json(dominant_path, dominant)
        if set(dominant) != set(self.future_symbols):
            raise ValueError("dominant contract symbols differ")
        contracts = sorted({dominant[symbol][day] for symbol in dominant for day in self.dates})
        info_path = self.root / "contract_information.json"
        if not info_path.exists():
            raw = self.request("instruments", lambda: self.client.instruments(contracts),
                               parameters=dict(codes=contracts), estimated_rows=len(contracts))
            durable_json(info_path, normalize_index_future_instruments(raw))
        for day in self.dates if days is None else days:
            if day not in self.dates:
                raise ValueError("market minute date exceeds dataset")
            for group, codes in (("indices", list(self.index_codes)),
                                 ("futures", [dominant[symbol][day] for symbol in self.future_symbols])):
                fetch_minute_prices(self._price_client(), manifest=self.batches, root=self.root / group,
                                     codes=codes, trade_date=day,
                                     propagate_errors=(QuotaWait, DownloadWindowClosed))

    def coverage_index(self) -> dict:
        if self.daily_universes is None:
            raise ValueError("coverage index requires daily universes")
        paths = []
        for day in self.dates:
            old = set(self.prior_coverage.get(day, []))
            rows = []
            records = [r for r in self.batches.records if r.dataset == "minute_price"
                       and r.status in {"fetched", "cached"} and Path(r.path).name == day + ".parquet"
                       and "stocks" in Path(r.path).relative_to(self.root).parts]
            returned = {}
            for r in records:
                if _sha256_file(r.path) != r.content_sha256:
                    raise ValueError("coverage shard content differs")
                frame = pd.read_parquet(r.path, columns=["rq_code"])
                release_read_cache(r.path)
                for code, count in frame.groupby("rq_code").size().items():
                    if code in returned:
                        raise ValueError("overlapping minute coverage")
                    returned[code] = (Path(r.path).relative_to(self.root).as_posix(), int(count))
            for code in self.daily_universes[day]:
                prior = code in old
                path, count = returned.get(code, (None, 0))
                if prior and count:
                    raise ValueError("prior minute coverage downloaded twice")
                rows.append(dict(date=day, rq_code=code,
                    run_id=self.identity["prior_identity"]["run_id"] if prior else self.root.name,
                    path=f"stocks/{day}.parquet" if prior else path,
                    rows=None if prior else count, status="prior" if prior else "returned" if count else "missing"))
            path = self.root / "coverage" / f"{day}.parquet"
            _atomic_write_parquet(pd.DataFrame(rows), path, compression="zstd")
            paths.append(dict(path=path.relative_to(self.root).as_posix(), sha256=_sha256_file(path), rows=len(rows)))
        index = dict(schema="rqdata-minute-coverage-v1", dataset_identity_sha256=canonical_hash(self.identity),
                     prior_identity=self.identity["prior_identity"], files=paths)
        durable_json(self.root / "coverage_index.json", index)
        return index

    def manifest(self, *, complete: bool = False) -> dict:
        files = []
        for path in sorted(self.root.rglob("*")):
            if path.is_file() and path.name != "manifest.json":
                item = dict(path=path.relative_to(self.root).as_posix(), sha256=_sha256_file(path), bytes=path.stat().st_size)
                if path.suffix == ".parquet":
                    import pyarrow.parquet as pq
                    item["rows"] = pq.ParquetFile(path).metadata.num_rows
                    release_read_cache(path)
                files.append(item)
        manifest = dict(**self.identity, run_id=self.root.name, revision=self.revision, complete=complete,
                        files=files, generated_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                        timestamp_note="供应商原始时间戳；使用方式由 K2 对照与首日证据确定",
                        retention_review="2026-12-31")
        durable_json(self.root / "manifest.json", manifest)
        return manifest
