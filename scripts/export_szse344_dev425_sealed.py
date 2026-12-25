#!/usr/bin/env python3
"""在 wangly 上零 SQL 封存导出深市 SZSE-344 开发期（严格 <= 2025-09-30 共 425 日）原版全量特征分片。

严格遵守样本防火墙：
- 在打开任何单日因子分片前，先按 `d <= "2025-09-30"` 过滤日期清单；
- 全程 0 条 Doris SQL、不连接米筐、不输出任何证券代码到终端汇总；
- 生成包含 344 列名、425 日期、逐分片 SHA-256 与 09:35:05 因果解锁时戳的 `collection.json`，
  供 `scripts/result_transfer_contract.py publish` 封存并内网直传至 `wenjie`。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
if ALGOBENCH_SRC.is_dir() and str(ALGOBENCH_SRC) not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_SRC))
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if Path("/usr/lib/python3/dist-packages").is_dir() and "/usr/lib/python3/dist-packages" not in sys.path:
    sys.path.append("/usr/lib/python3/dist-packages")

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, assert_zero_security_codes

UNLOCK_093505_NS = ((9 * 60 + 35) * 60 + 5) * 1_000_000_000
SZSE344_COLLECTION_PATH = Path(
    "/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/"
    "szse-incremental-completion-20261101/result-collection-final.json"
)
SZSE344_COLLECTION_SHA256 = "3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6"
DEFAULT_OUT_DIR = Path("/home/wangly/hdd-store/outputs/sirui/published/t0fp-anchor/szse344-dev425-20261225")
DEFAULT_SCRATCH_DIR = Path("/tmp/wangly-t0fp-szse344-export")
EXPECTED_SZSE344_COLS = 344
EXPECTED_DEV_DAYS = 425


def _sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _export_one_day(
    *,
    day: str,
    factors: Any,
    col_names: list[str],
    shards_dir: Path,
    compression: str = "zstd",
) -> dict[str, Any]:
    if str(day)[:10] > DEV_MAX_DATE:
        raise RuntimeError(f"严禁读取留出期日期: {day} > {DEV_MAX_DATE}")
    out_p = shards_dir / f"{day}.parquet"
    if out_p.is_file() and out_p.stat().st_size > 0:
        raw_existing = out_p.read_bytes()
        tbl_chk = pq.read_table(pa.BufferReader(raw_existing), columns=["date", "code"])
        if tbl_chk.num_rows > 0:
            return {
                "date": day,
                "rel_path": f"shards/{day}.parquet",
                "rows": int(tbl_chk.num_rows),
                "bytes": int(len(raw_existing)),
                "sha256": _sha256_bytes(raw_existing),
                "resumed": True,
            }
    df = factors.read_day(day)
    if df is None or len(df) == 0:
        raise RuntimeError(f"SZSE-344 单日数据为空: {day}")
    missing_cols = [c for c in col_names if c not in df.columns]
    if missing_cols:
        raise RuntimeError(f"SZSE-344 {day} 缺失 {len(missing_cols)} 列: {missing_cols[:5]}")
    if "code" not in df.columns:
        raise RuntimeError(f"SZSE-344 {day} 缺少 code 列")
    codes = df["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
    if codes.duplicated().any():
        raise RuntimeError(f"SZSE-344 {day} 存在重复股票代码: {int(codes.duplicated().sum())}")
    arrays: list[pa.Array] = [
        pa.array([str(day)] * len(df), type=pa.string()),
        pa.array(codes.tolist(), type=pa.string()),
    ]
    fields: list[pa.Field] = [
        pa.field("date", pa.string()),
        pa.field("code", pa.string()),
    ]
    for c_nm in col_names:
        vals = df[c_nm].to_numpy(dtype=np.float32, na_value=np.nan, copy=False)
        arrays.append(pa.array(vals, type=pa.float32()))
        fields.append(pa.field(str(c_nm), pa.float32()))
    tbl = pa.Table.from_arrays(arrays, schema=pa.schema(fields))
    sink = pa.BufferOutputStream()
    pq.write_table(tbl, sink, compression=compression)
    raw = sink.getvalue().to_pybytes()
    tmp_p = out_p.with_suffix(".parquet.tmp")
    tmp_p.write_bytes(raw)
    os.replace(tmp_p, out_p)
    return {
        "date": day,
        "rel_path": f"shards/{day}.parquet",
        "rows": int(tbl.num_rows),
        "bytes": int(len(raw)),
        "sha256": _sha256_bytes(raw),
        "resumed": False,
    }


def _open_szse344_dev_collection_preopen_filtered(hot_root: Path, max_date: str) -> tuple[Any, int]:
    """打开任何 SZSE-344 存储前，先校验未修改集合清单 SHA，再剔除 > max_date 日期与越界 bank 后构造 FactorCollection。"""
    from algobench.artifact_io import ObjectPublication
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, load_corrected344_manifest
    from algobench.formal_factor_collection import FactorCollection, content_hash
    from algobench.formal_factor_run_schedule import ReceiptStore

    max_d = str(max_date)[:10]
    if max_d > DEV_MAX_DATE:
        raise ValueError(f"max_date 不得超过开发期上界 {DEV_MAX_DATE}: {max_d}")
    raw_coll_bytes = SZSE344_COLLECTION_PATH.read_bytes()
    if _sha256_bytes(raw_coll_bytes) != SZSE344_COLLECTION_SHA256:
        raise RuntimeError(
            f"SZSE-344 collection.json SHA-256 不符: actual={_sha256_bytes(raw_coll_bytes)} != expected={SZSE344_COLLECTION_SHA256}"
        )
    raw_doc = json.loads(raw_coll_bytes.decode("utf-8"))
    raw_body = {k: v for k, v in raw_doc.items() if k != "content_sha256"}
    if raw_doc.get("schema_version") != "factor-result-collection-v1" or content_hash(raw_body) != raw_doc.get("content_sha256"):
        raise RuntimeError("SZSE-344 原始集合清单内容哈希校验失败")
    if str(raw_doc.get("exchange", "")).upper() != "XSHE":
        raise RuntimeError(f"集合交易所不符: {raw_doc.get('exchange')!r}")

    excluded_after_set: set[str] = set()
    kept_bank_items: list[tuple[dict[str, Any], list[str]]] = []
    for bank in list(raw_doc.get("banks", ())):
        b_dates = [str(d)[:10] for d in bank.get("dates", ())]
        kept_b = [d for d in b_dates if d <= max_d]
        for d in b_dates:
            if d > max_d:
                excluded_after_set.add(d)
        if not kept_b:
            continue
        kept_bank_items.append((bank, kept_b))

    for d in list(raw_doc.get("dates", ())):
        ds = str(d)[:10]
        if ds > max_d:
            excluded_after_set.add(ds)
    if not kept_bank_items:
        raise RuntimeError(f"过滤 <= {max_d} 后无可用 bank")

    manifest = load_corrected344_manifest(CURRENT_METHOD_SCOPE)

    def loader(item: dict[str, Any]) -> Any:
        root = Path(item["root"])
        pub = (
            ObjectPublication(**item["object_publication"])
            if item.get("object_publication")
            else ObjectPublication.for_path(root)
        )
        if pub is None:
            raise ValueError("未登记的因子批次存储路径")
        identity = pub.read_json(root / "run_identity.json")
        return ReceiptStore(
            root,
            Path(hot_root) / item.get("identity_sha256", "new"),
            identity,
            manifest,
            publisher=pub,
        )

    banks_loaded: list[dict[str, Any]] = []
    for item, kept_b in kept_bank_items:
        store = loader(item)
        if store.identity_hash != item["identity_sha256"]:
            raise RuntimeError("SZSE-344 结果集合批次原生身份改变")
        banks_loaded.append({"store": store, "dates": kept_b, "acceptance": item["acceptance"]})

    factors = FactorCollection(banks_loaded, exchange=raw_doc["exchange"], columns=raw_doc["columns"])
    return factors, len(excluded_after_set)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--scratch-dir", type=Path, default=DEFAULT_SCRATCH_DIR)
    parser.add_argument("--max-date", type=str, default=DEV_MAX_DATE)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--expected-days", type=int, default=EXPECTED_DEV_DAYS)
    parser.add_argument("--skip-count-check", action="store_true", default=False)
    args = parser.parse_args()

    max_d = str(args.max_date)[:10]
    if max_d > DEV_MAX_DATE:
        raise ValueError(f"max_date 不得超过开发期上界 {DEV_MAX_DATE}: {max_d}")
    t0 = time.monotonic()
    out_dir = args.out_dir.resolve()
    shards_dir = out_dir / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)
    args.scratch_dir.mkdir(parents=True, exist_ok=True)

    # 严格在打开任何 bank / 分片之前过滤 <= max_d，确保留出期分片零触碰
    factors, excluded_after_count = _open_szse344_dev_collection_preopen_filtered(
        args.scratch_dir / "raw",
        max_d,
    )
    if str(factors.exchange).upper() != "XSHE":
        raise RuntimeError(f"集合交易所不符: {factors.exchange!r}")
    col_names = [str(c) for c in factors.columns]
    if len(col_names) != EXPECTED_SZSE344_COLS:
        raise RuntimeError(f"SZSE-344 列数不符: {len(col_names)} != {EXPECTED_SZSE344_COLS}")

    dev_dates = sorted(str(d)[:10] for d in factors.dates)
    if any(d > max_d for d in dev_dates):
        raise RuntimeError(f"预过滤后仍出现越界日期: {max(dev_dates)} > {max_d}")
    if not dev_dates:
        raise RuntimeError(f"过滤 <= {max_d} 后无可用交易日")
    if max(dev_dates) > DEV_MAX_DATE:
        raise RuntimeError(f"日期防火墙违约: {max(dev_dates)} > {DEV_MAX_DATE}")
    if (not args.skip_count_check) and len(dev_dates) != int(args.expected_days):
        raise RuntimeError(f"开发期交易日数不符: actual={len(dev_dates)} != expected={args.expected_days}")

    eff_w = max(1, min(8, int(args.workers)))
    if eff_w > 1:
        with ThreadPoolExecutor(max_workers=eff_w) as pool:
            recs = list(pool.map(
                lambda d: _export_one_day(day=d, factors=factors, col_names=col_names, shards_dir=shards_dir),
                dev_dates,
            ))
    else:
        recs = [
            _export_one_day(day=d, factors=factors, col_names=col_names, shards_dir=shards_dir)
            for d in dev_dates
        ]
    recs.sort(key=lambda r: r["date"])
    day_to_shard = {r["date"]: r["rel_path"] for r in recs}
    day_to_sha = {r["date"]: r["sha256"] for r in recs}
    day_to_rows = {r["date"]: int(r["rows"]) for r in recs}
    total_bytes = sum(int(r["bytes"]) for r in recs)
    total_rows = sum(int(r["rows"]) for r in recs)

    collection_doc = {
        "schema": "t0fp.szse344_dev425_sealed_collection.v1",
        "exchange": "XSHE",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "max_date_boundary": max_d,
        "unlock_clock_ns": int(UNLOCK_093505_NS),
        "database_queries": 0,
        "columns": col_names,
        "column_count": len(col_names),
        "dates": dev_dates,
        "day_count": len(dev_dates),
        "excluded_post_max_date_count": int(excluded_after_count),
        "total_rows": int(total_rows),
        "total_bytes": int(total_bytes),
        "day_to_rel_shard_path": day_to_shard,
        "day_to_sha256": day_to_sha,
        "day_to_rows": day_to_rows,
        "s3_prefix_on_wenjie": "outputs/sirui/imported/wangly/t0fp-anchor/szse344-dev425-20261225",
    }
    assert_zero_security_codes(collection_doc)
    coll_p = out_dir / "collection.json"
    coll_p.write_text(json.dumps(collection_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    wall_s = time.monotonic() - t0
    print(json.dumps({
        "status": "exported",
        "day_count": len(dev_dates),
        "excluded_post_max_date_count": int(excluded_after_count),
        "column_count": len(col_names),
        "total_rows": int(total_rows),
        "total_bytes": int(total_bytes),
        "wall_seconds": round(wall_s, 2),
        "database_queries": 0,
        "collection_sha256": _sha256_bytes(coll_p.read_bytes()),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
