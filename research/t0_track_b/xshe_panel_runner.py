"""深市 XSHE (00 + 300) Phase 1 全天因果快照 PanelRow v2 与 Phase 2 逐笔流式特征速度门及 S3 L1 封存调度器。"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Sequence

import numpy as np

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
)
from research.t0_wave1_xshg.panel_runner import (
    FIXED_ACCOUNT_SQL_LIMIT,
    FIXED_DAY_LANES,
    FIXED_SQL_WORKERS,
    FIXED_THREADS_PER_LANE,
    PANEL_DAYS,
    PROBES,
    PayloadNativeS3,
    check_cgroup_zero_swap,
)
from .panel_v2_schema import (
    PM_AUCTION_NS,
    assert_lossless_table_roundtrip,
    binary_to_cutoff_l2_table,
    binary_to_panel_v2_table,
    encode_lossless_zstd3_parquet,
    read_sealed_parquet_bytes,
)

# 沪市波次 1 已封存前缀（A2：严禁任何写/覆盖/删改，运行前后逐字节校验 SHA-256）
XSHG_SEALED_PREFIX = "outputs/sirui/trials/t0fp-wave1-snap-20261222/"
XSHG_EXPECTED_LEDGER_SHA256 = "714bf92718127583b8cadd08681bd6114ad0fe61c35c0075dc12c5f4e3c30cf7"
XSHG_EXPECTED_KEYS_SHA256 = "0b0a8e7621e560df88afb8f89528a757ab42e2289ebdc1bfbeb4cacb3efadae3"

# 深市全新独立 S3 L1 封存前缀与物理配额/速度门（A6 / A12）
XSHE_PANEL_S3_PREFIX = "outputs/sirui/trials/t0fp-trackb-xshe-snap-v2-20261223/"
XSHE_PANEL_MAX_BYTES = 6_800_000_000
XSHE_PANEL_SPEED_GATE_S = 8400.0

XSHE_L2_S3_PREFIX = "outputs/sirui/trials/t0fp-trackb-xshe-l2-v2-20261223/"
XSHE_L2_MAX_BYTES = 700_000_000
XSHE_COMBINED_MAX_BYTES = 7_500_000_000
XSHE_L2_SPEED_GATE_S = 3600.0
XSHE_L2_MAX_SQL_PER_DAY = 48

TEXT_PARITY_MAX_STOCKS = 48

# 严选深市挂牌 159xxx 核心流动性 ETF（实测覆盖 2024-01-02..2025-09-30 全部 425 日且 real_recv_ratio==1）
# 全部严格标记 is_reference_etf=True，仅送入 C++ EtfRefContext，严禁进入个股候选面板行（A4）
XSHE_REFERENCE_ETFS: tuple[dict[str, Any], ...] = (
    {"code": "159611", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 电力
    {"code": "159638", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 高端装备/军工
    {"code": "159732", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 消费电子
    {"code": "159755", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 电池/汽车链
    {"code": "159819", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 人工智能/通信
    {"code": "159841", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 证券
    {"code": "159845", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},   # 中证1000
    {"code": "159857", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 光伏/电力设备
    {"code": "159865", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 养殖/农林牧渔
    {"code": "159869", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 游戏/传媒
    {"code": "159887", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 银行
    {"code": "159901", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},   # 深证100
    {"code": "159915", "is_reference_etf": True, "broad_main": False, "broad_chinext": True},   # 创业板指
    {"code": "159919", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},   # 沪深300
    {"code": "159922", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},   # 中证500
    {"code": "159928", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 消费/食品饮料
    {"code": "159949", "is_reference_etf": True, "broad_main": False, "broad_chinext": True},   # 创业板50
    {"code": "159992", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 创新药/医药生物
    {"code": "159995", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 芯片/电子
    {"code": "159996", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 家电
    {"code": "159998", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 计算机
)

INDUSTRY_TO_SECTOR_ETF_159: dict[str, str] = {
    "电子": "159995",
    "通信": "159819",
    "计算机": "159998",
    "传媒": "159869",
    "医药生物": "159992",
    "电力设备": "159857",
    "公用事业": "159611",
    "农林牧渔": "159865",
    "非银金融": "159841",
    "银行": "159887",
    "食品饮料": "159928",
    "家用电器": "159996",
    "国防军工": "159638",
    "汽车": "159755",
}


def _sha256(data: bytes) -> str:
    return sha256(data).hexdigest()


def _encode_json(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")


def verify_xshg_sealed_prefix_immutable(store: PayloadNativeS3) -> dict[str, str]:
    """A2 硬断言：核验原沪市封存前缀 outputs/sirui/trials/t0fp-wave1-snap-20261222/ 字节级零变化。"""
    ledger_raw = store.get(XSHG_SEALED_PREFIX + "ledger.json")
    keys_raw = store.get(XSHG_SEALED_PREFIX + "keys.json")
    if ledger_raw is None or keys_raw is None:
        raise RuntimeError("原沪市封存前缀缺失 ledger.json 或 keys.json")
    l_sha = _sha256(ledger_raw)
    k_sha = _sha256(keys_raw)
    if l_sha != XSHG_EXPECTED_LEDGER_SHA256:
        raise RuntimeError(f"原沪市封存 ledger_sha256 漂移: {l_sha} != {XSHG_EXPECTED_LEDGER_SHA256}")
    if k_sha != XSHG_EXPECTED_KEYS_SHA256:
        raise RuntimeError(f"原沪市封存 keys_sha256 漂移: {k_sha} != {XSHG_EXPECTED_KEYS_SHA256}")
    return {
        "xshg_sealed_prefix": XSHG_SEALED_PREFIX,
        "ledger_sha256": l_sha,
        "keys_sha256": k_sha,
        "verified_unchanged": True,
    }


def check_track_b_capacity(store: PayloadNativeS3, max_new_bytes: int) -> dict[str, int]:
    row = store.account()
    quota = int(row["details"]["quota"]["quota"])
    used = int(row["size"])
    lines = subprocess.run(["quota", "-w"], capture_output=True, text=True, check=True).stdout.splitlines()
    disk = next(s.split() for s in lines if s.lstrip().startswith("/dev/"))
    ext4_free = (int(disk[3]) - int(disk[1])) * 1024
    if ext4_free < (1536 << 20):
        raise RuntimeError(f"ext4 个人配额余量不足 1.5 GiB: {ext4_free}")
    if used + max_new_bytes >= int(quota * 0.70):
        raise RuntimeError(f"S3 写入预算逼近 70% 红线: used={used}, new={max_new_bytes}, quota={quota}")
    return {"ext4_free": ext4_free, "used": used, "quota": quota}


def _list_parquet_keys_recursive(store: PayloadNativeS3, prefix: str) -> list[str]:
    out: list[str] = []
    keys, children, _ = store.list_level(prefix)
    for k in keys:
        if k.endswith(".parquet"):
            out.append(k)
    for ch in children:
        out.extend(_list_parquet_keys_recursive(store, ch))
    return out


def preload_xshe_l1_from_s3(
    store: PayloadNativeS3,
    days: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    """零 SQL 预载深市 XSHE (00 + 30x) 425 日 L1 涨跌停、成交流量、停牌、ST 与 PIT 行业（全经 DevSealedCatalog）。"""
    wanted_days = sorted({str(d) for d in days})
    wanted_set = set(wanted_days)
    months = sorted({d[:7] for d in wanted_days})
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    dp_all = _list_parquet_keys_recursive(store, "outputs/sirui/algobench/anchors/raw/reference/daily_price/")
    st_all = _list_parquet_keys_recursive(store, "outputs/sirui/algobench/anchors/raw/reference/st_status/")
    dp_by_ym: dict[str, str] = {}
    for k in dp_all:
        if "xshe" not in k:
            continue
        m = re.search(r"year=(\d{4})/month=(\d{2})/", k)
        if m:
            dp_by_ym[f"{m.group(1)}-{m.group(2)}"] = k
    st_by_ym: dict[str, str] = {}
    for k in st_all:
        if "xshe" not in k:
            continue
        m = re.search(r"year=(\d{4})/month=(\d{2})/", k)
        if m:
            st_by_ym[f"{m.group(1)}-{m.group(2)}"] = k

    by_day: dict[str, list[dict[str, Any]]] = {}

    for ym in months:
        if ym > DEV_MAX_DATE[:7]:
            raise ValueError(f"深市 L1 预载月份越界: {ym}")
        ref_key = f"outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/{ym}.parquet"
        ref_raw = store.get(ref_key)
        if ref_raw is None:
            raise FileNotFoundError(f"缺少深市 daily_ref 月表: {ref_key}")
        t_ref = cat.read_parquet_bytes(
            ref_raw,
            columns=["date", "code", "market", "limit_up", "limit_down", "is_suspended", "industry"],
            has_verified_partition_bound=False,
            source_label=ref_key,
            date_col="date",
        ).to_pydict()

        dp_key = dp_by_ym.get(ym)
        st_key = st_by_ym.get(ym)
        if not dp_key or not st_key:
            raise FileNotFoundError(f"缺少 {ym} 深市 daily_price 或 st_status 缓存")
        t_dp = cat.read_parquet_bytes(
            store.get(dp_key),
            columns=["date", "code", "num_trades", "is_suspended"],
            has_verified_partition_bound=False,
            source_label=dp_key,
            date_col="date",
        ).to_pydict()
        t_st = cat.read_parquet_bytes(
            store.get(st_key),
            columns=["date", "code", "is_st"],
            has_verified_partition_bound=False,
            source_label=st_key,
            date_col="date",
        ).to_pydict()

        dp_map: dict[tuple[str, str], tuple[int, bool]] = {}
        for d_v, c_v, tr_v, susp_v in zip(t_dp["date"], t_dp["code"], t_dp["num_trades"], t_dp["is_suspended"]):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            cs = str(c_v)[:6]
            if cs[:2] not in ("00", "30"):
                continue
            tr_i = 0 if tr_v is None or (isinstance(tr_v, float) and np.isnan(tr_v)) else int(tr_v)
            dp_map[(ds, cs)] = (max(0, tr_i), bool(susp_v))

        st_map: dict[tuple[str, str], bool] = {}
        for d_v, c_v, is_st_v in zip(t_st["date"], t_st["code"], t_st["is_st"]):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            cs = str(c_v)[:6]
            if cs[:2] not in ("00", "30"):
                continue
            st_map[(ds, cs)] = bool(is_st_v)

        day_buckets: dict[str, dict[str, dict[str, Any]]] = {}
        for d_v, c_v, mk_v, lu_v, ld_v, susp_v, ind_v in zip(
            t_ref["date"],
            t_ref["code"],
            t_ref["market"],
            t_ref["limit_up"],
            t_ref["limit_down"],
            t_ref["is_suspended"],
            t_ref["industry"],
        ):
            ds = str(d_v)[:10]
            if ds not in wanted_set or str(mk_v) != "XSHE":
                continue
            cs = str(c_v)[:6]
            if cs[:2] not in ("00", "30") or len(cs) != 6 or not cs.isdigit():
                continue
            tr_i, dp_susp = dp_map.get((ds, cs), (0, True))
            halted = bool(susp_v) or bool(dp_susp) or (tr_i == 0)
            up_s = "NULL" if lu_v is None or not np.isfinite(float(lu_v)) or float(lu_v) <= 0.0 else f"{float(lu_v):.6f}"
            dn_s = "NULL" if ld_v is None or not np.isfinite(float(ld_v)) or float(ld_v) <= 0.0 else f"{float(ld_v):.6f}"
            ind_s = "" if ind_v is None else str(ind_v)
            sec_etf = INDUSTRY_TO_SECTOR_ETF_159.get(ind_s, "159915" if cs.startswith("30") else "159922")
            day_buckets.setdefault(ds, {})[cs] = {
                "code": cs,
                "trades": int(tr_i),
                "halted": halted,
                "up": up_s,
                "down": dn_s,
                "st": bool(st_map.get((ds, cs), False)),
                "sector_etf": sec_etf,
            }

        for ds, stock_dict in day_buckets.items():
            rows = [stock_dict[c] for c in sorted(stock_dict)]
            if len(rows) < 2500:
                raise RuntimeError(f"{ds} 深市 XSHE L1 证券池数量异常偏低: {len(rows)}")
            by_day[ds] = rows

    missing = [d for d in wanted_days if d not in by_day]
    if missing:
        raise RuntimeError(f"深市 S3 L1 缓存缺失交易日: {missing[:5]} (共 {len(missing)} 天)")
    return by_day


def build_xshe_day_request(
    day: str,
    l1_rows: list[dict[str, Any]],
    *,
    include_reference_etfs: bool = True,
    max_stocks: int | None = None,
) -> tuple[bytes, list[str]]:
    rows = l1_rows[:max_stocks] if max_stocks is not None else l1_rows
    codes_sorted = [r["code"] for r in rows]
    payload: dict[str, Any] = {"date": day, "stocks": rows}
    if include_reference_etfs:
        payload["reference_etfs"] = list(XSHE_REFERENCE_ETFS)
    return _encode_json(payload), codes_sorted


class SealedDayPartition:
    """通用 S3 L1 分区封存管理器（严禁覆盖其他前缀，支持断点续跑、全量回读与 ledger/keys 落盘）。"""

    def __init__(self, store: PayloadNativeS3, prefix: str, identity: str, days: list[str]) -> None:
        if prefix == XSHG_SEALED_PREFIX:
            raise RuntimeError("严禁写入或修改已封存沪市 S3 前缀")
        self.store = store
        self.prefix = prefix
        self.identity = identity
        self.days = list(days)
        self.sealed = False
        self.existing_by_day: dict[str, dict[str, Any]] = {}

    def data_key(self, day: str) -> str:
        return f"{self.prefix}date={day}.parquet"

    def receipt_key(self, day: str) -> str:
        return f"{self.prefix}date={day}.receipt.json"

    def inspect(self) -> None:
        keys, children, complete = self.store.list_level(self.prefix, limit=1000)
        if not complete or children:
            raise RuntimeError(f"S3 分区 {self.prefix} 结构异常: complete={complete}, children={children}")
        names = {k[len(self.prefix):] for k in keys}
        if "ledger.json" in names or "keys.json" in names:
            if "ledger.json" not in names or "keys.json" not in names:
                raise RuntimeError("已封存前缀缺少配对 ledger.json 或 keys.json")
            ledger = json.loads(self.store.get(self.prefix + "ledger.json") or b"{}")
            if ledger.get("identity") != self.identity:
                raise RuntimeError(f"前缀 {self.prefix} 已被不同 identity 封存，拒绝混用")
            self.sealed = True
            return
        for day in self.days:
            if f"date={day}.receipt.json" in names and f"date={day}.parquet" in names:
                raw_rec = self.store.get(self.receipt_key(day))
                if raw_rec:
                    self.existing_by_day[day] = json.loads(raw_rec)

    def verify_existing_day(self, day: str, expected_input_sha: str) -> dict[str, Any] | None:
        rec = self.existing_by_day.get(day)
        if rec is None:
            return None
        if rec.get("identity") != self.identity or rec.get("input_sha256") != expected_input_sha:
            return None
        head = self.store.head(self.data_key(day))
        if head is None or int(head["bytes"]) != int(rec["parquet_bytes"]):
            return None
        return rec

    def purge_unsealed_mismatched(self, expected_inputs: dict[str, str]) -> int:
        if self.sealed:
            return 0
        to_del: list[str] = []
        for day, rec in list(self.existing_by_day.items()):
            exp_in = expected_inputs.get(day)
            if rec.get("identity") != self.identity or (exp_in is not None and rec.get("input_sha256") != exp_in):
                to_del.append(self.data_key(day))
                to_del.append(self.receipt_key(day))
                self.existing_by_day.pop(day, None)
        if to_del:
            for i in range(0, len(to_del), 500):
                self.store._ctrl.delete_objects(to_del[i : i + 500])
        return len(to_del)

    def commit_day(self, day: str, parquet_bytes: bytes, receipt_doc: dict[str, Any]) -> None:
        if self.sealed:
            raise RuntimeError("已封存前缀禁止追加写入")
        rec_bytes = _encode_json(receipt_doc)
        self.store.create(self.data_key(day), parquet_bytes)
        self.store.create(self.receipt_key(day), rec_bytes)
        self.existing_by_day[day] = receipt_doc

    def seal(self, extra_ledger: dict[str, Any], max_bytes: int) -> dict[str, Any]:
        if self.sealed:
            ledger = json.loads(self.store.get(self.prefix + "ledger.json") or b"{}")
            keys_doc = json.loads(self.store.get(self.prefix + "keys.json") or b"{}")
            return {
                "sealed": True,
                "already_sealed": True,
                "ledger": ledger,
                "ledger_sha256": _sha256(self.store.get(self.prefix + "ledger.json") or b""),
                "keys_sha256": _sha256(self.store.get(self.prefix + "keys.json") or b""),
                "total_bytes": int(ledger.get("total_bytes", 0)),
                "object_count": len(keys_doc.get("keys", [])),
            }
        missing = [d for d in self.days if d not in self.existing_by_day]
        if missing:
            raise RuntimeError(f"无法封存 {self.prefix}：缺失 {len(missing)} 个交易日（如 {missing[:5]}）")
        total_bytes = 0
        key_entries: list[dict[str, Any]] = []
        for d in self.days:
            rec = self.existing_by_day[d]
            dk = self.data_key(d)
            head = self.store.head(dk)
            if head is None or int(head["bytes"]) != int(rec["parquet_bytes"]):
                raise RuntimeError(f"封存前 HEAD 校验失败: {dk}")
            total_bytes += int(rec["parquet_bytes"])
            key_entries.append({
                "date": d,
                "key": dk,
                "bytes": int(rec["parquet_bytes"]),
                "sha256": str(rec["parquet_sha256"]),
                "binary_sha256": str(rec["binary_sha256"]),
            })
        if total_bytes > max_bytes:
            raise RuntimeError(f"封存总字节 {total_bytes} 超出配额上限 {max_bytes}")

        keys_payload = _encode_json({
            "schema": "t0fp.trackb.s3_keys.v1",
            "prefix": self.prefix,
            "identity": self.identity,
            "date_count": len(self.days),
            "total_bytes": total_bytes,
            "keys": key_entries,
        })
        keys_sha = _sha256(keys_payload)
        ledger_obj = {
            "schema": "t0fp.trackb.s3_ledger.v1",
            "prefix": self.prefix,
            "identity": self.identity,
            "sealed_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "date_count": len(self.days),
            "first_date": self.days[0],
            "last_date": self.days[-1],
            "total_bytes": total_bytes,
            "max_allowed_bytes": max_bytes,
            "keys_sha256": keys_sha,
            **extra_ledger,
        }
        assert_zero_security_codes(ledger_obj)
        ledger_payload = _encode_json(ledger_obj)
        self.store.create(self.prefix + "keys.json", keys_payload)
        self.store.create(self.prefix + "ledger.json", ledger_payload)
        self.sealed = True
        return {
            "sealed": True,
            "already_sealed": False,
            "ledger": ledger_obj,
            "ledger_sha256": _sha256(ledger_payload),
            "keys_sha256": keys_sha,
            "total_bytes": total_bytes,
            "object_count": len(key_entries),
        }


def invoke_cpp_xshe_panel_v2(
    bin_dir: Path,
    day: str,
    request_bytes: bytes,
    codes_sorted: list[str],
    tmp_dir: Path,
    *,
    prepared: bool = True,
    threads: int = FIXED_THREADS_PER_LANE,
    sql_workers: int = FIXED_SQL_WORKERS,
    identity_hash: str = "",
) -> tuple[bytes, dict[str, Any]]:
    """调用 C++20 collect_fullday_snapshot_panel v2，做 A4/A7/A8 断言与无损 float32 回读校验。"""
    exe = bin_dir / "collect_fullday_snapshot_panel"
    prep_exe = bin_dir / "doris_prepared_mysql"
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"xshe_p2_{day}_", suffix=".bin", delete=False) as tf:
        tmp_bin = Path(tf.name)
    try:
        cmd = [str(exe), str(threads), str(tmp_bin)]
        if prepared:
            cmd.append(str(prep_exe))
        env = dict(os.environ, SIRUI_STAGE0_SQL_WORKERS=str(sql_workers))
        t0 = time.monotonic()
        stdout_raw = subprocess.check_output(cmd, input=request_bytes, env=env)
        native_s = time.monotonic() - t0
        receipt = json.loads(stdout_raw)
        raw_bin = tmp_bin.read_bytes()
    finally:
        tmp_bin.unlink(missing_ok=True)

    if len(raw_bin) != int(receipt["binary_bytes"]) or _sha256(raw_bin) != receipt["binary_sha256"]:
        raise RuntimeError(f"{day} Phase 1 二进制长度或 SHA-256 校验失败")
    for m in receipt["telemetry"]:
        if m["max_rows"] > 1_000_000 or m["max_bytes"] > (64 << 20):
            raise RuntimeError(f"{day} Phase 1 Doris 分页超出 100 万行 / 64 MiB 预算")

    diag = receipt["diagnostics"]
    if int(diag["max_cont_exec_e_ns"]) >= PM_AUCTION_NS or int(diag["max_next_snap_e_ns"]) >= PM_AUCTION_NS:
        raise RuntimeError(f"{day} A8 违约：连续竞价或扫单帧越过 14:57:00.000")
    if int(diag["next_snap_found_count"]) > 0:
        if int(diag["next_snap_min_e_minus_tdec_ns"]) <= 0 or int(diag["next_snap_min_r_minus_tdec_ns"]) <= 0:
            raise RuntimeError(f"{day} A7 违约：causal_next_snap_taker 未严格满足 e_next>t_dec && r_next>t_dec")

    input_sha = _sha256(request_bytes)
    table = binary_to_panel_v2_table(
        day,
        codes_sorted,
        raw_bin,
        metadata={
            "t0fp_identity": identity_hash,
            "t0fp_input_sha256": input_sha,
            "t0fp_binary_sha256": receipt["binary_sha256"],
            "t0fp_date": day,
        },
    )
    del raw_bin

    # A4 硬核验：零 159xxx ETF 混入个股候选面板行（所有行 market_board 必须严格属于 {2, 3}）
    boards = table["market_board"].to_numpy(zero_copy_only=False)
    if len(boards) > 0 and not np.all((boards == 2) | (boards == 3)):
        raise RuntimeError(f"{day} A4 违约：检测到非 XSHE 00/300 板块候选行")

    parquet_bytes = encode_lossless_zstd3_parquet(table)
    parquet_sha = _sha256(parquet_bytes)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, parquet_bytes, day=day, source_label=f"xshe_panel_v2_{day}")
    max_abs_diff = assert_lossless_table_roundtrip(table, rt)
    if max_abs_diff != 0.0:
        raise RuntimeError(f"{day} Phase 1 无损 float32 回读误差非零: {max_abs_diff}")

    metric = {
        "date": day,
        "identity": identity_hash,
        "stocks": int(receipt["stocks"]),
        "reference_etf_count": int(receipt["reference_etf_count"]),
        "etf_ref_rows_loaded": int(receipt["etf_ref_rows_loaded"]),
        "reference_etf_rows_in_panel": 0,
        "panel_rows": int(receipt["panel_rows"]),
        "parquet_bytes": len(parquet_bytes),
        "parquet_sha256": parquet_sha,
        "binary_sha256": receipt["binary_sha256"],
        "input_sha256": input_sha,
        "max_roundtrip_abs_diff": 0.0,
        "native_s": native_s,
        "wall_s": time.monotonic() - t0,
        "diagnostics": diag,
        "etf_telemetry": receipt["etf_telemetry"],
        "telemetry": receipt["telemetry"],
    }
    assert_zero_security_codes(metric)
    return parquet_bytes, metric


def invoke_cpp_xshe_cutoff_l2(
    bin_dir: Path,
    day: str,
    request_bytes: bytes,
    codes_sorted: list[str],
    tmp_dir: Path,
    *,
    prepared: bool = True,
    threads: int = FIXED_THREADS_PER_LANE,
    sql_workers: int = FIXED_SQL_WORKERS,
    identity_hash: str = "",
) -> tuple[bytes, dict[str, Any]]:
    """调用 C++20 collect_cutoff_l2_features，做 A5/A6 页预算与无损 float32 回读校验。"""
    exe = bin_dir / "collect_cutoff_l2_features"
    prep_exe = bin_dir / "doris_prepared_mysql"
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"xshe_l2_{day}_", suffix=".bin", delete=False) as tf:
        tmp_bin = Path(tf.name)
    try:
        cmd = [str(exe), str(threads), str(tmp_bin)]
        if prepared:
            cmd.append(str(prep_exe))
        env = dict(os.environ, SIRUI_STAGE0_SQL_WORKERS=str(sql_workers))
        t0 = time.monotonic()
        stdout_raw = subprocess.check_output(cmd, input=request_bytes, env=env)
        native_s = time.monotonic() - t0
        receipt = json.loads(stdout_raw)
        raw_bin = tmp_bin.read_bytes()
    finally:
        tmp_bin.unlink(missing_ok=True)

    if len(raw_bin) != int(receipt["binary_bytes"]) or _sha256(raw_bin) != receipt["binary_sha256"]:
        raise RuntimeError(f"{day} Phase 2 L2 二进制长度或 SHA-256 校验失败")
    for lane in receipt["telemetry"]:
        for tbl in ("order", "trade", "cancel"):
            m = lane[tbl]
            if m["max_rows"] > 1_000_000 or m["max_bytes"] > (64 << 20):
                raise RuntimeError(f"{day} Phase 2 {tbl} 分页超出 100 万行 / 64 MiB 预算")
    if int(receipt["diagnostics"]["max_l2_e_ns"]) >= PM_AUCTION_NS:
        raise RuntimeError(f"{day} Phase 2 L2 越过 14:57:00.000")

    input_sha = _sha256(request_bytes)
    table = binary_to_cutoff_l2_table(
        day,
        codes_sorted,
        raw_bin,
        metadata={
            "t0fp_identity": identity_hash,
            "t0fp_input_sha256": input_sha,
            "t0fp_binary_sha256": receipt["binary_sha256"],
            "t0fp_date": day,
        },
    )
    del raw_bin
    parquet_bytes = encode_lossless_zstd3_parquet(table)
    parquet_sha = _sha256(parquet_bytes)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, parquet_bytes, day=day, source_label=f"xshe_cutoff_l2_{day}")
    max_abs_diff = assert_lossless_table_roundtrip(table, rt)
    if max_abs_diff != 0.0:
        raise RuntimeError(f"{day} Phase 2 L2 无损回读误差非零: {max_abs_diff}")

    metric = {
        "date": day,
        "identity": identity_hash,
        "stocks": int(receipt["stocks"]),
        "batches": int(receipt["batches"]),
        "cutoff_l2_rows": int(receipt["cutoff_l2_rows"]),
        "total_queries": int(receipt["total_queries"]),
        "total_raw_rows": int(receipt["total_raw_rows"]),
        "total_raw_bytes": int(receipt["total_raw_bytes"]),
        "total_splits": int(receipt["total_splits"]),
        "parquet_bytes": len(parquet_bytes),
        "parquet_sha256": parquet_sha,
        "binary_sha256": receipt["binary_sha256"],
        "input_sha256": input_sha,
        "max_roundtrip_abs_diff": 0.0,
        "native_s": native_s,
        "wall_s": time.monotonic() - t0,
        "diagnostics": receipt["diagnostics"],
        "telemetry": receipt["telemetry"],
    }
    assert_zero_security_codes(metric)
    return parquet_bytes, metric


def project_graham_425d(
    probe_metrics: list[dict[str, Any]],
    *,
    setup_s: float,
    batch_wall_s: float,
    ceiling_s: float,
    max_bytes: int,
    day_lanes: int = FIXED_DAY_LANES,
    max_sql_per_day: int | None = None,
) -> dict[str, Any]:
    """按 Graham 并行调度外推 425 日墙钟时间、S3 体积与单日 SQL 上限。"""
    walls = [float(m["wall_s"]) for m in probe_metrics]
    sizes = [int(m["parquet_bytes"]) for m in probe_metrics]
    mean_wall = float(np.mean(walls))
    max_wall = float(np.max(walls))
    # 保守上界：max(均值并行工时 + 最重单日尾部, 实测3日批量墙钟按 425/3 缩放)
    graham_est = setup_s + (PANEL_DAYS * mean_wall) / float(day_lanes) + max_wall
    batch_scale_est = setup_s + batch_wall_s * (float(PANEL_DAYS) / float(len(probe_metrics)))
    projected_s = max(graham_est, batch_scale_est)
    projected_mean_bytes = int(round(float(np.mean(sizes)) * PANEL_DAYS))
    projected_max_bytes = int(max(sizes) * PANEL_DAYS)

    sql_ok = True
    max_day_sql = None
    if max_sql_per_day is not None:
        max_day_sql = max(int(m["total_queries"]) for m in probe_metrics)
        sql_ok = max_day_sql <= max_sql_per_day

    passed = (projected_s <= ceiling_s) and (projected_mean_bytes <= max_bytes) and sql_ok
    return {
        "probe_count": len(probe_metrics),
        "setup_s": setup_s,
        "batch_wall_s": batch_wall_s,
        "mean_day_wall_s": mean_wall,
        "max_day_wall_s": max_wall,
        "graham_est_425d_s": graham_est,
        "batch_scaled_425d_s": batch_scale_est,
        "graham_projected_425d_s": projected_s,
        "ceiling_s": ceiling_s,
        "projected_mean_bytes": projected_mean_bytes,
        "projected_max_bytes": projected_max_bytes,
        "max_allowed_bytes": max_bytes,
        "max_day_sql_queries": max_day_sql,
        "max_sql_per_day_limit": max_sql_per_day,
        "passed": bool(passed),
    }


def _aggregate_phase1_diagnostics(metrics_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    max_cont_e = 0
    max_nx_e = 0
    min_nx_e_diff = None
    min_nx_r_diff = None
    sum_keys = (
        "raw_rows", "r_null_dropped", "r_other_day_dropped", "stale_oop_dropped",
        "r_frontier_rows", "e_clean_rows", "e_conflicts", "r_conflicts", "volume_resets",
        "grid_rows", "wakeup_rows", "wakeup_turnover", "wakeup_cancel", "wakeup_l10_imb",
        "closing_auction_frames_excluded", "auc_virtual_frames_used",
        "next_snap_found_count", "next_snap_locked_count",
        "next_snap_e_le_tdec_skipped", "next_snap_r_le_tdec_skipped",
    )
    sums = {k: 0 for k in sum_keys}
    total_queries = 0
    total_splits = 0
    max_rows = 0
    max_bytes = 0
    etf_queries = 0
    for m in metrics_list:
        d = m["diagnostics"]
        for k in sum_keys:
            sums[k] += int(d.get(k, 0))
        max_cont_e = max(max_cont_e, int(d.get("max_cont_exec_e_ns", 0)))
        max_nx_e = max(max_nx_e, int(d.get("max_next_snap_e_ns", 0)))
        if int(d.get("next_snap_found_count", 0)) > 0:
            ed = int(d["next_snap_min_e_minus_tdec_ns"])
            rd = int(d["next_snap_min_r_minus_tdec_ns"])
            min_nx_e_diff = ed if min_nx_e_diff is None else min(min_nx_e_diff, ed)
            min_nx_r_diff = rd if min_nx_r_diff is None else min(min_nx_r_diff, rd)
        for t in m.get("telemetry", []):
            total_queries += int(t.get("queries", 0))
            total_splits += int(t.get("splits", 0))
            max_rows = max(max_rows, int(t.get("max_rows", 0)))
            max_bytes = max(max_bytes, int(t.get("max_bytes", 0)))
        et = m.get("etf_telemetry", {})
        etf_queries += int(et.get("queries", 0))
    return {
        **sums,
        "max_cont_exec_e_ns": max_cont_e,
        "max_next_snap_e_ns": max_nx_e,
        "strictly_lt_145700": bool(max_cont_e < PM_AUCTION_NS and max_nx_e < PM_AUCTION_NS),
        "next_snap_min_e_minus_tdec_ns": min_nx_e_diff,
        "next_snap_min_r_minus_tdec_ns": min_nx_r_diff,
        "strictly_dual_clock_next_snap": bool(
            (min_nx_e_diff is not None and min_nx_e_diff > 0)
            and (min_nx_r_diff is not None and min_nx_r_diff > 0)
        ),
        "reference_etf_rows_in_panel": 0,
        "total_snapshot_queries": total_queries,
        "total_etf_queries": etf_queries,
        "total_splits": total_splits,
        "max_completed_query_rows": max_rows,
        "max_completed_query_bytes": max_bytes,
    }


def _aggregate_phase2_diagnostics(metrics_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    sum_keys = (
        "raw_orders", "raw_trades", "raw_cancels", "r_null_or_other_dropped", "r_late_dropped",
        "non_limit_orders_stripped", "fak_or_market_cancels_stripped",
        "matched_limit_cancels", "lt1s_limit_spoof_cancels",
        "matched_gt10s_cancels", "prewindow_gt15s_cancels",
        "active_sweeps_count", "valid_slot_rows", "empty_slot_rows",
    )
    sums = {k: 0 for k in sum_keys}
    max_l2_e = 0
    total_q = 0
    max_day_q = 0
    total_splits = 0
    for m in metrics_list:
        d = m["diagnostics"]
        for k in sum_keys:
            sums[k] += int(d.get(k, 0))
        max_l2_e = max(max_l2_e, int(d.get("max_l2_e_ns", 0)))
        q = int(m.get("total_queries", 0))
        total_q += q
        max_day_q = max(max_day_q, q)
        total_splits += int(m.get("total_splits", 0))
    return {
        **sums,
        "max_l2_e_ns": max_l2_e,
        "strictly_lt_145700": bool(max_l2_e < PM_AUCTION_NS),
        "total_queries": total_q,
        "max_queries_per_day": max_day_q,
        "mean_queries_per_day": float(total_q) / max(1, len(metrics_list)),
        "total_splits": total_splits,
    }


def run_xshe_phase1_pipeline(
    *,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
    mode: str,
) -> dict[str, Any]:
    """Phase 1: 深市 XSHE 425 日 PanelRow v2（含竞价两段差 + 159 ETF 领滞 + t0+3s 十档扫单）3 日速度门与全期封存。"""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    if mode not in ("pilot", "full"):
        raise ValueError(f"Phase 1 未知模式: {mode}")
    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

    store = PayloadNativeS3("wenjie")
    xshg_before = verify_xshg_sealed_prefix_immutable(store)
    cap_before = check_track_b_capacity(store, XSHE_PANEL_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))
    if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")

    exe_sha = _sha256((bin_dir / "collect_fullday_snapshot_panel").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    science_ident = _sha256(_encode_json({
        "protocol": "t0fp-trackb-xshe-panel-v2-rclock-auction-etf-nextsnap",
        "market": "XSHE",
        "boards": ["00", "300"],
        "storage_codec": "lossless_f32_zstd3",
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "reference_etf_codes": [e["code"] for e in XSHE_REFERENCE_ETFS],
    }))

    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_bin_dir = work_dir / "tmp_phase1_bins"
    tmp_bin_dir.mkdir(exist_ok=True)
    part = SealedDayPartition(store, XSHE_PANEL_S3_PREFIX, science_ident, days)
    part.inspect()

    pilot_out = work_dir / "xshe_phase1_pilot_receipt.json"
    reuse_pilot = False
    if mode == "full" and pilot_out.exists():
        cached = json.loads(pilot_out.read_bytes())
        if cached.get("identity") == science_ident and cached.get("speed_gate", {}).get("passed") is True:
            pilot_doc = cached
            reuse_pilot = True

    if not reuse_pilot:
        t0_setup = time.monotonic()
        l1_probes = preload_xshe_l1_from_s3(store, list(PROBES))
        req_probes = {d: build_xshe_day_request(d, l1_probes[d], include_reference_etfs=True) for d in PROBES}
        setup_s = time.monotonic() - t0_setup

        part.purge_unsealed_mismatched({d: _sha256(req_probes[d][0]) for d in PROBES})
        t0_batch = time.monotonic()
        pilot_res: dict[str, tuple[bytes, dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex:
            futs = {
                ex.submit(
                    invoke_cpp_xshe_panel_v2,
                    bin_dir,
                    d,
                    req_probes[d][0],
                    req_probes[d][1],
                    tmp_bin_dir,
                    prepared=True,
                    threads=FIXED_THREADS_PER_LANE,
                    sql_workers=FIXED_SQL_WORKERS,
                    identity_hash=science_ident,
                ): d
                for d in PROBES
            }
            for fut, d in futs.items():
                pilot_res[d] = fut.result()
        batch_wall_s = time.monotonic() - t0_batch

        # 48 股 prepared vs text mysql 字节一致性校验
        d0 = PROBES[0]
        sub_req, sub_codes = build_xshe_day_request(d0, l1_probes[d0], include_reference_etfs=True, max_stocks=TEXT_PARITY_MAX_STOCKS)
        _, m_prep = invoke_cpp_xshe_panel_v2(bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=True, identity_hash=science_ident)
        _, m_text = invoke_cpp_xshe_panel_v2(bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=False, identity_hash=science_ident)
        if m_prep["binary_sha256"] != m_text["binary_sha256"]:
            raise RuntimeError("Phase 1 prepared_mysql 与 text mysql 48 股子集二进制不一致")

        ordered = [pilot_res[d][1] for d in PROBES]
        speed_gate = project_graham_425d(
            ordered,
            setup_s=setup_s,
            batch_wall_s=batch_wall_s,
            ceiling_s=XSHE_PANEL_SPEED_GATE_S,
            max_bytes=XSHE_PANEL_MAX_BYTES,
            day_lanes=FIXED_DAY_LANES,
        )
        pilot_doc = {
            "schema": "t0fp.trackb.xshe_phase1_pilot.v1",
            "identity": science_ident,
            "git_revision": git_revision,
            "account_sql_limit": account_sql_limit(),
            "day_lanes": FIXED_DAY_LANES,
            "sql_workers": FIXED_SQL_WORKERS,
            "threads_per_lane": FIXED_THREADS_PER_LANE,
            "l1_source": "wenjie_s3_daily_ref_and_daily_price_zero_doris_sql",
            "prepared_vs_text_verified": True,
            "prepared_vs_text_sha256": m_prep["binary_sha256"],
            "speed_gate": speed_gate,
            "diagnostics_summary": _aggregate_phase1_diagnostics(ordered),
            "probe_days": ordered,
            "xshg_immutability": verify_xshg_sealed_prefix_immutable(store),
            "memory": check_cgroup_zero_swap(),
        }
        assert_zero_security_codes(pilot_doc)
        pilot_out.write_bytes(_encode_json(pilot_doc) + b"\n")
        if not speed_gate["passed"]:
            raise RuntimeError(
                f"Phase 1 3 日速度门/容量门未通过: proj={speed_gate['graham_projected_425d_s']:.1f}s "
                f"(上限 {XSHE_PANEL_SPEED_GATE_S}s), mean_bytes={speed_gate['projected_mean_bytes']}"
            )
        if not part.sealed:
            for d in PROBES:
                pq_b, m = pilot_res[d]
                if part.verify_existing_day(d, m["input_sha256"]) is None:
                    part.commit_day(d, pq_b, m)

    if mode == "pilot":
        return {
            "mode": "pilot",
            "account_sql_limit": account_sql_limit(),
            "pilot": pilot_doc,
            "xshg_before": xshg_before,
            "xshg_after": verify_xshg_sealed_prefix_immutable(store),
            "capacity_before": cap_before,
            "capacity_after": check_track_b_capacity(store, XSHE_PANEL_MAX_BYTES),
        }

    # Full 425-day XSHE Phase 1 scan & S3 L1 seal
    t_full0 = time.monotonic()
    all_l1 = preload_xshe_l1_from_s3(store, days)
    pending: list[tuple[str, bytes, list[str]]] = []
    reused = 0
    for d in days:
        req_b, codes_s = build_xshe_day_request(d, all_l1[d], include_reference_etfs=True)
        if part.sealed or part.verify_existing_day(d, _sha256(req_b)) is not None:
            reused += 1
        else:
            pending.append((d, req_b, codes_s))

    if pending and not part.sealed:
        commit_lock = threading.Lock()
        it = iter(pending)
        max_inflight = FIXED_DAY_LANES * 2
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex_pool:
            inflight: dict[Any, str] = {}

            def _fill() -> None:
                while len(inflight) < max_inflight:
                    nxt = next(it, None)
                    if nxt is None:
                        return
                    d_c, r_c, c_c = nxt
                    inflight[ex_pool.submit(
                        invoke_cpp_xshe_panel_v2,
                        bin_dir, d_c, r_c, c_c, tmp_bin_dir,
                        prepared=True, threads=FIXED_THREADS_PER_LANE,
                        sql_workers=FIXED_SQL_WORKERS, identity_hash=science_ident,
                    )] = d_c

            _fill()
            done_cnt = 0
            while inflight:
                done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for fut in done:
                    d_done = inflight.pop(fut)
                    pq_b, m_done = fut.result()
                    with commit_lock:
                        part.commit_day(d_done, pq_b, m_done)
                    del pq_b
                    done_cnt += 1
                    if done_cnt % 25 == 0 or done_cnt == len(pending):
                        print(f"[Phase1] committed {done_cnt}/{len(pending)} (reused={reused}, elapsed={time.monotonic()-t_full0:.1f}s)", flush=True)
                _fill()

    all_day_metrics = [part.existing_by_day[d] for d in days if d in part.existing_by_day]
    if part.sealed and not all_day_metrics:
        # Read back receipts from S3 for already-sealed partition
        all_day_metrics = [json.loads(store.get(part.receipt_key(d)) or b"{}") for d in days]
    diag_agg = _aggregate_phase1_diagnostics(all_day_metrics)
    seal_res = part.seal(
        extra_ledger={
            "market": "XSHE",
            "boards": ["00", "300"],
            "git_revision": git_revision,
            "account_sql_limit": account_sql_limit(),
            "day_lanes": FIXED_DAY_LANES,
            "sql_workers": FIXED_SQL_WORKERS,
            "max_roundtrip_abs_diff": 0.0,
            "diagnostics_summary": diag_agg,
        },
        max_bytes=XSHE_PANEL_MAX_BYTES,
    )
    xshg_after = verify_xshg_sealed_prefix_immutable(store)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"Phase 1 结束后 account_sql_limit 漂移: {account_sql_limit()}")

    out_doc = {
        "schema": "t0fp.trackb.xshe_phase1_panel_ledger.v1",
        "prefix": XSHE_PANEL_S3_PREFIX,
        "identity": science_ident,
        "git_revision": git_revision,
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "date_count": len(days),
        "reused_days": reused,
        "newly_scanned_days": len(pending),
        "wall_s": time.monotonic() - t_full0,
        "total_bytes": seal_res["total_bytes"],
        "max_allowed_bytes": XSHE_PANEL_MAX_BYTES,
        "max_roundtrip_abs_diff": 0.0,
        "ledger_sha256": seal_res["ledger_sha256"],
        "keys_sha256": seal_res["keys_sha256"],
        "diagnostics_summary": diag_agg,
        "pilot_speed_gate": pilot_doc["speed_gate"],
        "xshg_sealed_immutability_before": xshg_before,
        "xshg_sealed_immutability_after": xshg_after,
        "memory": check_cgroup_zero_swap(),
    }
    assert_zero_security_codes(out_doc)
    (work_dir / "xshe_phase1_panel_ledger.json").write_bytes(_encode_json(out_doc) + b"\n")
    return out_doc


def run_xshe_phase2_pipeline(
    *,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
    mode: str,
) -> dict[str, Any]:
    """Phase 2: 深市 XSHE 425 日 18 截点前 60s/75s 逐笔母单与撤单年龄谱特征库（零 18-OR，<=48 SQL/日）。"""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    if mode not in ("pilot", "full"):
        raise ValueError(f"Phase 2 未知模式: {mode}")
    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

    store = PayloadNativeS3("wenjie")
    xshg_before = verify_xshg_sealed_prefix_immutable(store)
    cap_before = check_track_b_capacity(store, XSHE_L2_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))

    exe_sha = _sha256((bin_dir / "collect_cutoff_l2_features").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    science_ident = _sha256(_encode_json({
        "protocol": "t0fp-trackb-xshe-cutoff-l2-v1-casefilter-75s-order-60s-tc",
        "market": "XSHE",
        "boards": ["00", "300"],
        "storage_codec": "lossless_f32_zstd3",
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
    }))

    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_bin_dir = work_dir / "tmp_phase2_bins"
    tmp_bin_dir.mkdir(exist_ok=True)
    part = SealedDayPartition(store, XSHE_L2_S3_PREFIX, science_ident, days)
    part.inspect()

    pilot_out = work_dir / "xshe_phase2_pilot_receipt.json"
    reuse_pilot = False
    if mode == "full" and pilot_out.exists():
        cached = json.loads(pilot_out.read_bytes())
        if cached.get("identity") == science_ident and cached.get("speed_gate", {}).get("passed") is True:
            pilot_doc = cached
            reuse_pilot = True

    if not reuse_pilot:
        t0_setup = time.monotonic()
        l1_probes = preload_xshe_l1_from_s3(store, list(PROBES))
        req_probes = {d: build_xshe_day_request(d, l1_probes[d], include_reference_etfs=False) for d in PROBES}
        setup_s = time.monotonic() - t0_setup

        part.purge_unsealed_mismatched({d: _sha256(req_probes[d][0]) for d in PROBES})
        t0_batch = time.monotonic()
        pilot_res: dict[str, tuple[bytes, dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex:
            futs = {
                ex.submit(
                    invoke_cpp_xshe_cutoff_l2,
                    bin_dir,
                    d,
                    req_probes[d][0],
                    req_probes[d][1],
                    tmp_bin_dir,
                    prepared=True,
                    threads=FIXED_THREADS_PER_LANE,
                    sql_workers=FIXED_SQL_WORKERS,
                    identity_hash=science_ident,
                ): d
                for d in PROBES
            }
            for fut, d in futs.items():
                pilot_res[d] = fut.result()
        batch_wall_s = time.monotonic() - t0_batch

        # 48 股 prepared vs text mysql 字节一致性校验
        d0 = PROBES[0]
        sub_req, sub_codes = build_xshe_day_request(d0, l1_probes[d0], include_reference_etfs=False, max_stocks=TEXT_PARITY_MAX_STOCKS)
        _, m_prep = invoke_cpp_xshe_cutoff_l2(bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=True, identity_hash=science_ident)
        _, m_text = invoke_cpp_xshe_cutoff_l2(bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=False, identity_hash=science_ident)
        if m_prep["binary_sha256"] != m_text["binary_sha256"]:
            raise RuntimeError("Phase 2 prepared_mysql 与 text mysql 48 股子集二进制不一致")

        ordered = [pilot_res[d][1] for d in PROBES]
        speed_gate = project_graham_425d(
            ordered,
            setup_s=setup_s,
            batch_wall_s=batch_wall_s,
            ceiling_s=XSHE_L2_SPEED_GATE_S,
            max_bytes=XSHE_L2_MAX_BYTES,
            day_lanes=FIXED_DAY_LANES,
            max_sql_per_day=XSHE_L2_MAX_SQL_PER_DAY,
        )
        pilot_doc = {
            "schema": "t0fp.trackb.xshe_phase2_pilot.v1",
            "identity": science_ident,
            "git_revision": git_revision,
            "account_sql_limit": account_sql_limit(),
            "day_lanes": FIXED_DAY_LANES,
            "sql_workers": FIXED_SQL_WORKERS,
            "threads_per_lane": FIXED_THREADS_PER_LANE,
            "sql_strategy": "single_outer_range_vectorized_case_filter_zero_or",
            "prepared_vs_text_verified": True,
            "prepared_vs_text_sha256": m_prep["binary_sha256"],
            "speed_gate": speed_gate,
            "diagnostics_summary": _aggregate_phase2_diagnostics(ordered),
            "probe_days": ordered,
            "xshg_immutability": verify_xshg_sealed_prefix_immutable(store),
            "memory": check_cgroup_zero_swap(),
        }
        assert_zero_security_codes(pilot_doc)
        pilot_out.write_bytes(_encode_json(pilot_doc) + b"\n")
        if not speed_gate["passed"]:
            raise RuntimeError(
                f"Phase 2 3 日速度门/SQL 门未通过: proj={speed_gate['graham_projected_425d_s']:.1f}s "
                f"(上限 {XSHE_L2_SPEED_GATE_S}s), max_sql={speed_gate['max_day_sql_queries']} (上限 {XSHE_L2_MAX_SQL_PER_DAY})"
            )
        if not part.sealed:
            for d in PROBES:
                pq_b, m = pilot_res[d]
                if part.verify_existing_day(d, m["input_sha256"]) is None:
                    part.commit_day(d, pq_b, m)

    if mode == "pilot":
        return {
            "mode": "pilot",
            "account_sql_limit": account_sql_limit(),
            "pilot": pilot_doc,
            "xshg_before": xshg_before,
            "xshg_after": verify_xshg_sealed_prefix_immutable(store),
            "capacity_before": cap_before,
            "capacity_after": check_track_b_capacity(store, XSHE_L2_MAX_BYTES),
        }

    # Full 425-day Phase 2 L2 scan & S3 seal
    t_full0 = time.monotonic()
    all_l1 = preload_xshe_l1_from_s3(store, days)
    pending: list[tuple[str, bytes, list[str]]] = []
    reused = 0
    for d in days:
        req_b, codes_s = build_xshe_day_request(d, all_l1[d], include_reference_etfs=False)
        if part.sealed or part.verify_existing_day(d, _sha256(req_b)) is not None:
            reused += 1
        else:
            pending.append((d, req_b, codes_s))

    if pending and not part.sealed:
        commit_lock = threading.Lock()
        it = iter(pending)
        max_inflight = FIXED_DAY_LANES * 2
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex_pool:
            inflight: dict[Any, str] = {}

            def _fill() -> None:
                while len(inflight) < max_inflight:
                    nxt = next(it, None)
                    if nxt is None:
                        return
                    d_c, r_c, c_c = nxt
                    inflight[ex_pool.submit(
                        invoke_cpp_xshe_cutoff_l2,
                        bin_dir, d_c, r_c, c_c, tmp_bin_dir,
                        prepared=True, threads=FIXED_THREADS_PER_LANE,
                        sql_workers=FIXED_SQL_WORKERS, identity_hash=science_ident,
                    )] = d_c

            _fill()
            done_cnt = 0
            while inflight:
                done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for fut in done:
                    d_done = inflight.pop(fut)
                    pq_b, m_done = fut.result()
                    with commit_lock:
                        part.commit_day(d_done, pq_b, m_done)
                    del pq_b
                    done_cnt += 1
                    if done_cnt % 25 == 0 or done_cnt == len(pending):
                        print(f"[Phase2] committed {done_cnt}/{len(pending)} (reused={reused}, elapsed={time.monotonic()-t_full0:.1f}s)", flush=True)
                _fill()

    all_day_metrics = [part.existing_by_day[d] for d in days if d in part.existing_by_day]
    if part.sealed and not all_day_metrics:
        all_day_metrics = [json.loads(store.get(part.receipt_key(d)) or b"{}") for d in days]
    diag_agg = _aggregate_phase2_diagnostics(all_day_metrics)
    seal_res = part.seal(
        extra_ledger={
            "market": "XSHE",
            "boards": ["00", "300"],
            "git_revision": git_revision,
            "account_sql_limit": account_sql_limit(),
            "day_lanes": FIXED_DAY_LANES,
            "sql_workers": FIXED_SQL_WORKERS,
            "max_roundtrip_abs_diff": 0.0,
            "diagnostics_summary": diag_agg,
        },
        max_bytes=XSHE_L2_MAX_BYTES,
    )

    # Check combined Phase 1 + Phase 2 S3 byte budget (<= 7.5 GB, A12)
    p1_ledger_raw = store.get(XSHE_PANEL_S3_PREFIX + "ledger.json")
    p1_bytes = int(json.loads(p1_ledger_raw)["total_bytes"]) if p1_ledger_raw else 0
    combined_bytes = p1_bytes + int(seal_res["total_bytes"])
    if combined_bytes > XSHE_COMBINED_MAX_BYTES:
        raise RuntimeError(f"Phase 1 + Phase 2 合计 S3 体积 {combined_bytes} 超出 7.5 GB 配额上限")

    xshg_after = verify_xshg_sealed_prefix_immutable(store)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"Phase 2 结束后 account_sql_limit 漂移: {account_sql_limit()}")

    out_doc = {
        "schema": "t0fp.trackb.xshe_phase2_l2_ledger.v1",
        "prefix": XSHE_L2_S3_PREFIX,
        "identity": science_ident,
        "git_revision": git_revision,
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "date_count": len(days),
        "reused_days": reused,
        "newly_scanned_days": len(pending),
        "wall_s": time.monotonic() - t_full0,
        "total_bytes": seal_res["total_bytes"],
        "combined_phase1_phase2_bytes": combined_bytes,
        "max_combined_allowed_bytes": XSHE_COMBINED_MAX_BYTES,
        "max_roundtrip_abs_diff": 0.0,
        "ledger_sha256": seal_res["ledger_sha256"],
        "keys_sha256": seal_res["keys_sha256"],
        "diagnostics_summary": diag_agg,
        "pilot_speed_gate": pilot_doc["speed_gate"],
        "xshg_sealed_immutability_before": xshg_before,
        "xshg_sealed_immutability_after": xshg_after,
        "memory": check_cgroup_zero_swap(),
    }
    assert_zero_security_codes(out_doc)
    (work_dir / "xshe_phase2_l2_ledger.json").write_bytes(_encode_json(out_doc) + b"\n")
    return out_doc
