"""单日全市场申请与已签收快照。所有时间均为北京日内纳秒。"""
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import assert_parquet_metadata_within_cutoff
from research.t0_eval_fixture.execution import dev
from research.t0_track_b.snap_v3_runner import _eval_etf_ret_bp

KEY = ["date", "exchange", "code", "decision_ns", "event_id", "side"]
FACTORS = ("recovery", "sector_bp")
CLOCKS = ["event_ns", "source_received_ns", "feature_available_ns"]
SECOND = 10**9
DAY = 86400 * SECOND
INTENT = KEY + ["model_id", "board", "etf_exchange", "etf_code", "mapping_date"]
SOURCE = ["date", "exchange", "code", *CLOCKS, "independent_r", "covered"]
COLUMNS = {"intents": INTENT, "book": SOURCE + ["bid10", "ask10"], "etf": SOURCE + ["mid"]}


def read_day(root: Path, day: str, table: str) -> pd.DataFrame:
    """读取前逐行组检查单日 ISO 字符串日期，禁止从跨期文件切片。"""
    dev(day)
    if table not in COLUMNS:
        raise ValueError("未知分区")
    with pq.ParquetFile(root / day / f"{table}.parquet") as file:
        assert_parquet_metadata_within_cutoff(file, max_date=day, date_col="date")
        index = file.schema.names.index("date")
        for k in range(file.num_row_groups):
            group = file.metadata.row_group(k)
            if not group.num_rows:
                continue
            stats = group.column(index).statistics
            if not stats or stats.null_count != 0 or stats.min != day or stats.max != day:
                raise ValueError("行组日期未证明为指定单日")
        return file.read(columns=COLUMNS[table], use_threads=False).to_pandas(use_threads=False)


def identity(rows, keys):
    if rows[keys].isna().any().any() or rows.duplicated(keys).any():
        raise ValueError("事件身份缺失或重复")
    if not (rows.exchange.isin(["XSHE", "XSHG"]) & rows.side.isin([-1, 1])
            & rows.code.astype(str).str.fullmatch("[0-9]{6}")).all():
        raise ValueError("交易所、证券或方向不合法")
    if not pd.api.types.is_integer_dtype(rows.decision_ns) or not rows.decision_ns.between(1, DAY-1).all():
        raise ValueError("决策时间须为日内纳秒")


def _lookup(out, data, name, step):
    is_book = name == "recovery"
    keys = ["exchange", "code"] if is_book else ["etf_exchange", "etf_code"]
    values = np.full(len(out), np.nan)
    received = np.full(len(out), -1, dtype=np.int64)
    available = received.copy()
    if len(data):
        data = data.reset_index(drop=True)
        for col in CLOCKS:
            if not pd.api.types.is_integer_dtype(data[col]):
                raise ValueError("时钟须为整数纳秒")
        data = data.loc[data[CLOCKS].notna().all(axis=1)].copy()
        proof = data.independent_r.eq(True) & data.covered.eq(True)
        # 即使源级声明为独立时钟，沪市事件与接收相等仍无逐条及时性证据。
        data["usable"] = proof & ~(data.exchange.eq("XSHG") & data.event_ns.eq(data.source_received_ns))
        event, recv, avail = (data[x] for x in CLOCKS)
        if not ((event > 0) & (event <= recv) & (recv <= avail) & (avail < DAY)).all():
            raise ValueError("源时钟倒置")
        if data.duplicated(["exchange", "code", "feature_available_ns"]).any():
            raise ValueError("同一可用时刻须先由源按序号归并")
        data = data.sort_values("feature_available_ns")
        groups = data.groupby(["exchange", "code"], sort=False).indices
        for key, idx in out.groupby(keys, sort=False).indices.items():
            if key not in groups:
                continue
            g = data.iloc[groups[key]]
            a = g.feature_available_ns.to_numpy(np.int64)
            r = g.source_received_ns.to_numpy(np.int64)
            e = g.event_ns.to_numpy(np.int64)
            t = out.decision_ns.to_numpy(np.int64)[idx]
            anchors = t[:, None] - step * np.array([2, 1, 0] if is_book else [2, 0])
            loc = np.searchsorted(a, anchors, side="right") - 1
            valid = loc[:, 0] >= 0
            loc = np.maximum(loc, 0)
            valid &= g.usable.fillna(False).to_numpy(bool)[loc].all(axis=1)
            # 时段内每个锚点必须有独立新鲜观测，午休与延迟乱序不可拼接。
            valid &= ((np.diff(e[loc], axis=1) > 0).all(axis=1)
                      & ((anchors - e[loc]) < step).all(axis=1))
            first = e[loc[:, 0]]
            valid &= (((first >= 34200*SECOND) & (t <= 41400*SECOND))
                      | ((first >= 46800*SECOND) & (t < 53820*SECOND)))
            if is_book:
                sides = []
                for col in ("bid10", "ask10"):
                    q = g[col].to_numpy(float, na_value=np.nan)[loc]
                    valid &= np.isfinite(q).all(axis=1) & (q > 0).all(axis=1)
                    lost = q[:, 0] - q[:, 1]
                    restored = np.divide(q[:, 2]-q[:, 1], lost, out=np.zeros(len(q)), where=lost > 0)
                    sides.append(restored.clip(0, 1))
                signal = sides[0] - sides[1]
            else:
                mid = g.mid.to_numpy(float, na_value=np.nan)
                with np.errstate(divide="ignore", invalid="ignore"):
                    ok, signal, _ = _eval_etf_ret_bp(a, mid, t, 2*step)
                valid &= ok & np.isfinite(mid[loc]).all(axis=1) & np.isfinite(signal)
            dest = idx[valid]
            values[dest] = signal[valid]
            received[dest] = r[loc[valid]].max(axis=1)
            available[dest] = a[loc[valid, -1]]
    out[name] = values
    for col, array in (("received_ns", received), ("available_ns", available)):
        out[f"{name}_{col}"] = pd.Series(array).mask(array < 0).astype("Int64")


def features(intents, book, etf, *, previous_day, step_ns):
    """按输入顺序保留所有意图，缺证的对应来源置空。"""
    if not isinstance(step_ns, int) or not 0 < step_ns < DAY:
        raise ValueError("锚点间隔非法")
    out = intents[INTENT].copy()
    if out.empty or out.board.isna().any():
        raise ValueError("缺少全市场意图或板块")
    out.reset_index(drop=True, inplace=True)
    identity(out, KEY + ["model_id"])
    day = dev(out.date.iloc[0])
    if any(not x.date.eq(day).fillna(False).all() for x in (out, book, etf)):
        raise ValueError("只接受单日分区")
    prior = date.fromisoformat(previous_day)
    if prior >= date.fromisoformat(day) or prior.weekday() >= 5:
        raise ValueError("上一交易日非法")
    dates = out.mapping_date.dropna().unique()
    if any(date.fromisoformat(x) > prior for x in dates):
        raise ValueError("行业快照晚于上一交易日")
    out.loc[out.mapping_date.isna(), "etf_code"] = None
    _lookup(out, book, "recovery", step_ns)
    _lookup(out, etf, "sector_bp", step_ns)
    return out
