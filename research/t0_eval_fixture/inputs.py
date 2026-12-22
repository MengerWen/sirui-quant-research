"""仅允许本桶已签收输入。日分片先检查日期，跨日元数据只用于定位开发期分片。"""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa

from .dev_catalog import DEFAULT_DEV_CATALOG
from .execution import END, START, dev
from .terrain import CLOCK, POOLS, decode_l2, intraday, surface, validate_bars

PILOT = ("2024-06-03", "2024-08-15", "2024-10-08")
ROOT = Path("/home/wangly/hdd-store/outputs/sirui")
COMPONENT_SHA = "a1d39b5c89a7bb7194767f7aa3926e8dec2c349777b30fcafe66a532c228e41d"
DAILY_FIELDS = ["date", "code", "market", "volume", "limit_down", "limit_up", "is_st", "total_turnover"]
MINUTE_FIELDS = ["rq_code", "timestamp", "close", "low", "high", "volume", "total_turnover"]


def verify(raw, expected):
    if sha256(raw).hexdigest() != expected:
        raise ValueError("签收文件 SHA256 不一致")
    return raw


def read_bytes(record):
    """仅 GET，限制完整响应，先核身份再交给解码器。"""
    from algobench.artifact_io import ObjectPublication
    path = Path(record["path"])
    publisher = ObjectPublication.for_path(path)
    if publisher is None:
        raise ValueError("未登记的对象路径")
    reader = publisher._native_reader()
    key = reader.key(path)
    with reader.objects.request("GET", f"/{reader.bucket}/{key}") as response:
        n = int(response.headers["Content-Length"])
        if response.status != 200 or not 0 < n <= 128*1024**2:
            raise ValueError("对象长度或状态异常")
        data = response.read(n+1)
        if len(data) != n or record.get("bytes", n) != n:
            raise ValueError("对象读取长度不符")
    return verify(data, record["sha256"])


def daily_bytes(day, record, *, suffix=".parquet", read=read_bytes):
    dev(day)
    path = Path(record["path"])
    if path.name != day+suffix or ".." in path.parts:
        raise ValueError("文件不属于当日")
    return read(record)


def parquet(buf, columns, *, partition_date=None, has_verified_partition_bound=True):
    return DEFAULT_DEV_CATALOG.read_parquet_bytes(
        buf,
        columns=columns,
        partition_date=partition_date,
        has_verified_partition_bound=has_verified_partition_bound,
    )


def check_dates(frame, day):
    if frame.empty or not frame.date.astype(str).eq(dev(day)).all():
        raise ValueError("空表或越界日期")
    return frame


def calendar(days):
    out = tuple(d for d in days if START <= d <= END)
    from algobench.ml.szse344_contract import load_contract
    load_contract().folds(out)
    if out[117] != "2024-07-01":
        raise ValueError("折外日历异常")
    return out


def minute_arrays(day, table):
    dev(day)
    if not len(table) or len(table) % 240:
        raise ValueError("分钟分片不完整")
    stamps = table["timestamp"].to_numpy().reshape(-1, 240)
    if not np.all(stamps == np.datetime64(day)+CLOCK.astype("timedelta64[m]")):
        raise ValueError("分钟时标不符")
    ids = table["rq_code"].combine_chunks().dictionary_encode()
    keys = ids.indices.to_numpy().reshape(-1, 240)
    if not np.all(keys == keys[:, :1]):
        raise ValueError("分钟证券键未按日排序")
    names = ids.dictionary.take(keys[:, 0]).to_pylist()
    if len(set(names)) != len(names):
        raise ValueError("重复分钟股票日")
    return names, [table[k].to_numpy().reshape(-1, 240) for k in MINUTE_FIELDS[2:]]


def bars_for(day, ids, providers, read=read_bytes):
    full = providers["full"]
    coverage = parquet(daily_bytes(day, full.record(f"coverage/{day}.parquet"), read=read),
                       ["date", "rq_code", "path", "rows", "run_id", "status"]).to_pandas()
    check_dates(coverage, day)
    if coverage.rq_code.duplicated().any() or len(ids) != len(set(ids)):
        raise ValueError("覆盖清单或参考表重复")
    location = {name: i for i, name in enumerate(ids)}
    arrays = [np.full((len(ids), 240), np.nan) for _ in MINUTE_FIELDS[2:]]
    origins = {source.root.name: source for source in providers.values()}
    need = coverage.loc[coverage.rq_code.isin(location)]
    for (run_id, relative), group in need.groupby(["run_id", "path"], dropna=False):
        if pd.isna(relative) or not relative:
            if not group.rows.eq(0).all():
                raise ValueError("正行数缺失路径")
            continue
        if run_id not in origins or not relative.startswith("stocks/"):
            raise ValueError("分钟分片来源未签收")
        record = origins[run_id].record(relative)
        table = parquet(daily_bytes(day, record, read=read), MINUTE_FIELDS)
        names, values = minute_arrays(day, table)
        offsets = {name: i for i, name in enumerate(names)}
        dst, src = [], []
        for row in group.itertuples(index=False):
            exists = row.rq_code in offsets
            if not (pd.isna(row.rows) and row.status == "prior") and row.rows != 240*int(exists):
                raise ValueError("实收行数与清单不符")
            if exists:
                dst.append(location[row.rq_code])
                src.append(offsets[row.rq_code])
        for matrix, value in zip(arrays, values, strict=True):
            matrix[dst] = value[src]
    return arrays


def membership(ids, groups):
    if set(groups) != set(POOLS[:-1]):
        raise ValueError("缺少沪深300或中证500、1000、2000成分，不能推断非成分池")
    by_key = {}
    for pool, members in groups.items():
        ok_len = (1950 <= len(members) <= 2000) if pool == "2000" else (len(members) == int(pool))
        if not ok_len or len(set(members)) != len(members):
            raise ValueError("成分股数量或唯一性不符")
        for code in members:
            if code in by_key:
                raise ValueError("成分池重叠，需检查时点及版本")
            by_key[code] = pool
    return np.array([by_key.get(k, "other") for k in ids])


def universe(frame):
    allowed = ((frame.market.eq("szse") & frame.code.str.fullmatch(r"(?:00|30)\d{4}")) |
               (frame.market.eq("sse") & frame.code.str.fullmatch(r"(?:60\d|688)\d{3}")))
    work = frame.loc[allowed & frame.volume.gt(0)].copy()
    if work.code.duplicated().any() or set(work.market) != {"szse", "sse"}:
        raise ValueError("日线股票池不完整")
    work["board"] = np.select([work.code.str.startswith("688"), work.code.str.startswith("30")],
                               ["star", "chinext"], default="main")
    return work.reset_index(drop=True)


def group_day(day, frame, bars, pools, *, kernel=None):
    check_dates(frame, day)
    if len(pools) != len(frame) or len(bars[0]) != len(frame):
        raise ValueError("分钟与独立日线分母不一致")
    close, low, high, volume, amount = bars
    audit, groups = {}, {}
    valid = np.empty(close.shape, bool)
    for name, ix in frame.groupby("market").indices.items():
        ok, diag = validate_bars(day, *(a[ix] for a in bars))
        valid[ix] = ok
        st = frame.is_st.to_numpy()[ix]
        known = np.isin(st, [0, 1])
        if not known.any() or np.any(~known & ~pd.isna(st)):
            raise ValueError("DorisL1 ST 未知或非法")
        audit[name] = dict(**diag, eligible=len(ix), st=int(np.sum(st == 1)), st_known=int(known.sum()))
    for key, ix in frame.assign(pool=pools).groupby(["market", "board", "pool"]).indices.items():
        groups["/".join(key)] = surface(close[ix], low[ix], high[ix], amount[ix], valid[ix],
                                        frame.limit_down.to_numpy()[ix], frame.limit_up.to_numpy()[ix],
                                        kernel=kernel)
    return groups, audit


class SignedDays:
    """本桶已签收来源。额外成分以按日签收的事前股票池输入，缺项阻断。"""
    def __init__(self, supplement, l2_sha):
        from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT, source
        self.providers = {name: source(name) for name in ("full", "prior")}
        self.components = source("components")
        component_manifest = self.components.record("manifest.json")
        if component_manifest["sha256"] != COMPONENT_SHA:
            raise ValueError("成分签收版本不符")
        self.files = self.components.json("manifest.json")["files"]
        self.l1 = json.loads(read_bytes(dict(path=L1_ROOT/"manifest.json", sha256=L1_MANIFEST_SHA)))
        if self.l1["provider"] != "DorisL1" or not self.l1["complete"] or "st_status" not in self.l1["tables"]:
            raise ValueError("日线或 ST 非已签收 DorisL1")
        self.days = calendar(self.l1["days"])
        self.previous = dict(zip(self.days, [self.l1["days"][self.l1["days"].index(START)-1], *self.days[:-1]], strict=True))
        if self.previous[START] >= START:
            raise ValueError("缺首日的前一交易日")
        if isinstance(supplement, dict) and set(supplement) == {"prior_sets"}:
            doc = json.loads(read_bytes(supplement["prior_sets"]))
            if doc.get("schema") != "stage0-prior-index-sets-v1" or max(doc["sets"]) > END:
                raise ValueError("前置补充成分不是开发期签收格式")
            self.prior_sets = doc["sets"]
            self.extra = None
        else:
            self.prior_sets = None
            self.extra = supplement
        self.l2 = json.loads(read_bytes(dict(path=ROOT/"szse-full683-20261124/complete.json",
                                              sha256=l2_sha)))["accepted"]
        if not set(self.days) <= set(self.l2):
            raise ValueError("逐笔计数覆盖不足")

    @lru_cache(maxsize=3)
    def month(self, month):
        if not "2023-12" <= month <= END[:7]:
            raise ValueError("日线月份越界")
        rec, = [r for r in self.l1["files"] if r["month"] == month]
        if Path(rec["path"]).name != month+".parquet":
            raise ValueError("月份和路径不符")
        table = parquet(read_bytes(rec), DAILY_FIELDS).to_pandas()
        if not table.date.astype(str).str.startswith(month+"-").all() or str(table.date.max())[:10] > END:
            raise ValueError("日线容器日期不符")
        return table.set_index("date", drop=False)

    @lru_cache(maxsize=4)
    def index_month(self, month):
        if not "2023-12" <= month <= END[:7]:
            raise ValueError("成分时点越界")
        frames = []
        for row in self.files:
            path = row["path"]
            if not path.startswith("index_components/") or not path.endswith(".parquet"):
                continue
            if (month not in path and f"year={month[:4]}/month={month[5:]}" not in path
                    and month.replace("-", "") not in path):
                continue
            table = parquet(read_bytes(self.components.record(path)), ["date", "code", "index_code"])
            df = table.to_pandas()
            if not df.date.astype(str).str.startswith(month+"-").all():
                raise ValueError("成分时点不匹配")
            frames.append(df)
        if not frames:
            raise ValueError("缺该月成分文件")
        return pd.concat(frames, ignore_index=True)

    def pools(self, day):
        from algobench.ml.szse344_data import index_members
        month = pd.Period(day, "M")-1
        snaps = self.index_month(str(month))
        if pd.Timestamp(snaps.date.max()) >= pd.Timestamp(day)-pd.Timedelta(days=1):
            snaps = pd.concat((snaps, self.index_month(str(month-1))))
        groups = {name: index_members(snaps, day, code)
                  for name, code in (("500", "000905.XSHG"), ("1000", "000852.XSHG"))}
        if self.prior_sets is not None:
            before = (pd.Timestamp(day)-pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            candidates = [s for s in self.prior_sets if s < before and s[:7] < day[:7]]
            if not candidates:
                raise ValueError("缺少前置月度成分快照")
            stamp = max(candidates)
            groups["300"] = self.prior_sets[stamp]["csi300"]
            groups["2000"] = self.prior_sets[stamp]["csi2000"]
            return groups
        row = self.extra[day]
        if not row["known_at"] <= self.previous[day]:
            raise ValueError("成分信息晚于上一交易日")
        values = json.loads(daily_bytes(day, row, suffix=".json"))
        for name in ("300", "2000"):
            groups[name] = values[name]
        return groups

    def one(self, day, kernel):
        import zstandard as zstd
        dev(day)
        if day not in self.days:
            raise ValueError("非签收交易日")
        current = universe(self.month(day[:7]).loc[[day]])
        ids = (current.code+np.where(current.market == "szse", ".XSHE", ".XSHG")).tolist()
        components = self.pools(day)
        groups, audit = group_day(day, current, bars_for(day, ids, self.providers),
                                  membership(current.code, components), kernel=kernel)
        record = self.l2[day]
        raw = daily_bytes(day, dict(path=Path(record["root"])/"daily"/(day+".jsonl.zst"),
                          sha256=record["result_sha256"]), suffix=".jsonl.zst")
        with zstd.ZstdDecompressor().stream_reader(raw) as stream:
            data = stream.read(16*1024**2+1)
        if len(data) > 16*1024**2:
            raise ValueError("逐笔计数超出已登记上限")
        keys, delta, missing = decode_l2(data, day)
        prior = self.previous[day]
        previous = self.month(prior[:7]).loc[[prior]]
        money = previous.set_index("code", verify_integrity=True).total_turnover.reindex(keys).to_numpy()
        known = np.isfinite(money) & (money >= 0)
        audit["szse"].update(missing_l2=missing, missing_lag_amount=int((~known).sum()))
        curves = intraday(delta[known], membership(keys, components)[known], money[known])
        return groups, curves, audit
