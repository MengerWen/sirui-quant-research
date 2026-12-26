"""日切读取 wenjie 原面板，单写者先落分片，再原子签收。"""
import argparse
from hashlib import sha256
import http.client
import io
import json
from pathlib import Path
import re
import sys
import time

import pandas as pd
import pyarrow as pa
import pyarrow.csv as csv
import pyarrow.parquet as pq

from algobench.ml.artifacts import atomic_write_bytes
from research.t0_eval_fixture.dev_catalog import DevSealedCatalog, file_sha256
from research.t0_eval_fixture.execution import dev
from research.t0_track_b import snap_v4_l2_v3_runner as panels
from research.t0_wave3_joint_oof.data_loader import LargeObjectNativeS3, LocalMirrorNativeS3
from scripts.t0_stage0_contracts import calendar_check, encode
from . import adapter

GATE = ("2024-10-08", "2025-05-19", "2025-09-30")
SPEC = "2A878C01BE09A96DB55BF98AD7C7505A607F2A22A2CD7CF811C71BEAE39A3618"
PREFIX = {"XSHE": (panels.XSHE_SNAP_V4_S3_PREFIX, panels.XSHE_L2_V3_S3_PREFIX),
          "XSHG": (panels.XSHG_SNAP_V4_S3_PREFIX, panels.XSHG_L2_V3_S3_PREFIX)}
FAMILIES = (("snap-v4", "t0fp_panel_schema", "snap_v4_448b", adapter.SNAP),
            ("l2-v3", "t0fp_l2_schema", "l2_v3_48b", adapter.L2))


def calendar(days):
    if not isinstance(days, list) or len(days) != 425 or days[117] != "2024-07-01":
        raise ValueError("需要完整开发日历")
    return calendar_check(days)


class _CheckedConnection(http.client.HTTPConnection):
    expected = None

    def getresponse(self):
        response = super().getresponse()
        if self.expected:
            interval, version, size = self.expected
            if (response.status != 206 or response.getheader("Content-Range") != interval
                    or response.getheader("ETag") != version or response.length != size):
                response.close()
                self.close()
                raise ValueError("Range 响应或版本不匹配")
        return response


def _head(store, key):
    head = store.head(key)
    if (not head or head.get("key") != key or not head.get("etag")
            or not 12 < head["bytes"] <= store.max_bytes):
        raise ValueError("日分区缺失或版本未证")
    if isinstance(store, LocalMirrorNativeS3):
        stat = store._resolve_key(key).stat()
        head["etag"] = f"{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}"
    return head


def read_range(store, head, start, stop):
    key, size = head["key"], stop-start
    if not 0 <= start < stop <= head["bytes"] or _head(store, key) != head:
        raise ValueError("源对象发生变化")
    if isinstance(store, LocalMirrorNativeS3):
        with store._resolve_key(key).open("rb", buffering=0) as src:
            src.seek(start)
            data = src.read(size)
    else:
        connection = store._ctrl.connection
        if not isinstance(connection, _CheckedConnection):
            raise ValueError("缺少 Range 验收")
        interval = f"{start}-{stop-1}"
        connection.expected = (f"bytes {interval}/{head['bytes']}", head["etag"], size)
        try:
            data, _ = store._call(store._raw_request, "GET", store._ctrl.object_path(key),
                                  headers={"range": "bytes="+interval, "if-match": head["etag"]},
                                  max_bytes=size)
        finally:
            connection.expected = None
    if len(data) != size or _head(store, key) != head:
        raise ValueError("分段长度或版本不符")
    return data


def load(store, day, market, expected_sources=None):
    dev(day)
    if market not in PREFIX:
        raise ValueError("未知市场")
    catalog = DevSealedCatalog(max_date=day)
    inputs, records, checked = [], {}, []
    for prefix, (family, tag, schema, cols) in zip(PREFIX[market], FAMILIES):
        key = prefix+day+".parquet"
        head = _head(store, key)
        if expected_sources is not None and any(expected_sources[family].get(k) != v for k, v in head.items()):
            raise ValueError("原执行来源版本不一致")
        end = head["bytes"]
        tail = read_range(store, head, end-8, end)
        length = int.from_bytes(tail[:4], "little")
        if tail[-4:] != b"PAR1" or not 0 < length < end-12:
            raise ValueError("非法 Parquet 页尾")
        offset = end-8-length
        footer = read_range(store, head, offset, end-8) + tail
        pf = pq.ParquetFile(pa.BufferReader(b"PAR1"+footer))
        if not pf.num_row_groups or not set(cols).issubset(pf.schema.names):
            raise ValueError("缺字段或空行组")
        md = pf.schema_arrow.metadata or {}
        expected = {tag: schema, "t0fp_date": day, "t0fp_market": market}
        if any(md.get(k.encode()) != v.encode() for k, v in expected.items()):
            raise ValueError("面板来源或版本不匹配")
        ids = {}
        for k in ("t0fp_identity", "t0fp_input_sha256", "t0fp_binary_sha256"):
            ids[k] = md.get(k.encode(), b"").decode()
            if not re.fullmatch("[a-f0-9]{64}", ids[k]):
                raise ValueError("面板缺签名")
        pos = pf.schema.names.index("date")
        for i in range(pf.num_row_groups):
            stats = pf.metadata.row_group(i).column(pos).statistics
            if not stats or stats.null_count != 0 or stats.min != day or stats.max != day:
                raise ValueError("跨日行组")
        checked.append((family, cols, head, offset, footer, ids))
    for family, cols, head, offset, footer, ids in checked:
        key = head["key"]
        raw = read_range(store, head, 0, offset) + footer
        if expected_sources is not None and sha256(raw).hexdigest() != expected_sources[family]["sha256"]:
            raise ValueError("原分区摘要不一致")
        inputs.append(catalog.read_parquet_bytes(raw, columns=cols, source_label=key,
                                                 partition_date=day, date_col="date"))
        records[family] = dict(head, sha256=sha256(raw).hexdigest(), **ids)
    return inputs, records


EXEC_SHA = "99c7312cd4a8e72159daa8d02a208f61f00f855a"
SUMMARY_SHA = "8bab7f291705565cdcdb517e5a930653af2ce86307b5de8a0308ff074e14289d"
EXEC_ROOT = Path("/tmp/wenjie-t0ia-exec") / EXEC_SHA / "engineering"


def verify_bundle(root):
    raw = (root / "summary.json").read_bytes()
    if sha256(raw).hexdigest() != SUMMARY_SHA:
        raise ValueError("原执行摘要不一致")
    bundle = {}
    for doc in json.loads(raw):
        ident = doc["identity"]
        key = (ident["day"], ident["market"])
        if (key in bundle or key[0] not in GATE or key[1] not in PREFIX
                or ident["git"] != EXEC_SHA or ident["spec"] != SPEC or ident["scope"] != "engineering"):
            raise ValueError("原执行签收身份不一致")
        path = root / f"{key[0]}-{key[1]}.csv"
        if (path.is_symlink() or json.loads(path.with_suffix(".json").read_bytes()) != doc
                or path.stat().st_size != doc["bytes"] or file_sha256(path) != doc["sha256"]):
            raise ValueError("原 CSV 文件验签失败")
        with path.open("rb") as stream:
            fields = stream.readline(4096).decode("ascii").strip().split(",")
        if (len(fields) != len(set(fields)) or not set(adapter.PROOF).issubset(fields)
                or fields[:10] != ["code", "decision_ns", "trigger", "side", "source_received_ns",
                                  "feature_available_ns", "exit_ns", "pre_event_ns",
                                  "pre_ask_cents", "pre_bid_cents"]):
            raise ValueError("执行事前字段错误")
        bundle[key] = doc
    if len(bundle) != len(GATE)*len(PREFIX):
        raise ValueError("签收数量错误")
    return bundle


def read_proof(root, day, market, sources, signed=None):
    if root is None:
        return None, None
    dev(day)
    path = root / f"{day}-{market}.csv"
    receipt = json.loads(path.with_suffix(".json").read_bytes())
    if signed is not None and receipt != signed:
        raise ValueError("签收发生变化")
    ident = receipt["identity"]
    if (ident["day"] != day or ident["market"] != market or ident["spec"] != SPEC
            or ident["scope"] not in ("engineering", "development")
            or any(ident["sources"][k]["sha256"] != v["sha256"] for k, v in sources.items())):
        raise ValueError("执行时钟来源不匹配")
    if file_sha256(path) != receipt["sha256"]:
        raise ValueError("执行时钟验签失败")
    types = {k: pa.int64() for k in adapter.PROOF}
    types["code"] = pa.string()
    proof = csv.read_csv(path, read_options=csv.ReadOptions(use_threads=False),
                         convert_options=csv.ConvertOptions(include_columns=adapter.PROOF,
                                                            column_types=types)).to_pandas(use_threads=False)
    if signed is not None and (int((proof.trigger >= 0).sum()) != ident["events"]
                               or file_sha256(path) != signed["sha256"]):
        raise ValueError("执行事件数或来源变化")
    return proof, receipt["sha256"]


def _stats(frame):
    return dict(rows=len(frame), candidates=int(frame.candidate.sum()),
                requests=int(frame.request.sum()),
                missing_depth=int(frame.depth_bias.isna().sum()),
                missing_flow=int(frame.x_depth_flow.isna().sum()),
                missing_parent=int(frame.x_depth_parent.isna().sum()),
                missing_r=int(frame.observed_received_ns.isna().sum()),
                timely_proven=int(frame.timely_proven.sum()),
                unproved=int((~frame.timely_proven).sum()),
                matched=int(frame.clock_match.sum()),
                matched_candidates=int((frame.clock_match & frame.candidate).sum()),
                same_r=int(frame.same_r_conflict.sum()),
                clock_mismatch=int(frame.clock_status.eq("clock_mismatch").sum()),
                price_mismatch=int(frame.clock_status.eq("price_mismatch").sum()),
                opposite=int(frame.strength.lt(0).sum()), neutral=int(frame.strength.eq(0).sum()),
                withheld=int((frame.candidate & ~frame.request).sum()))


def sign(path, doc):
    atomic_write_bytes(path, encode(doc))
    if json.loads(path.read_bytes()) != doc:
        raise IOError("回执回读失败")


def shard(store, root, proof_root, day, market, kernel, machine, signed=None):
    started = time.monotonic()
    expected = signed["identity"]["sources"] if signed else None
    tables, sources = load(store, day, market, expected)
    proof, proof_sha = read_proof(proof_root, day, market, sources, signed)
    if signed and (len(tables[0]) != signed["identity"]["events"]
                   or adapter._ordered(tables[0], adapter.SNAP, day)[["code", "decision_at_ns", "trigger_kind"]]
                   .rename(columns={"decision_at_ns": "decision_ns", "trigger_kind": "trigger"})
                   .merge(proof.loc[proof.trigger >= 0], on=["code", "decision_ns", "trigger"],
                          validate="one_to_one").shape[0] != len(tables[0])):
        raise ValueError("执行事前键不完整")
    identity = dict(spec=SPEC, machine=machine, day=day, market=market, kernel=kernel,
                    inputs=sources, proof_sha256=proof_sha, events=len(tables[0]),
                    proof_path=str((proof_root / f"{day}-{market}.csv").resolve()) if proof_root else None,
                    snap_clock="max_available_bound", proof_clock="single_frame_only" if proof_root else None,
                    l2_clock="max_E_plus_300ms_R" if market == "XSHG" else "max_E_R",
                    l2_usage="diagnostic_only")
    path = root / f"{day}-{market}.parquet"
    marker = path.with_suffix(".json")
    if marker.exists():
        doc = json.loads(marker.read_bytes())
        if (doc["identity"] != identity or not path.is_file() or file_sha256(path) != doc["sha256"]
                or doc["counts"]["rows"] != 2*len(tables[0])):
            raise ValueError("签收内容与本轮不一致")
        return doc
    frame = adapter.candidates(*tables, day, market, proof)
    grid = frame.loc[frame.side.eq("buy")]
    if (grid.board.nunique() != 2 or
            not grid.trigger_kind.eq(0).groupby(grid.code).sum().eq(len(adapter.GRID)).all()):
        raise ValueError("板块或全天网格覆盖不全")
    buffer = io.BytesIO()
    frame.to_parquet(buffer, index=False, compression="zstd")
    raw = buffer.getvalue()
    atomic_write_bytes(path, raw)
    digest = sha256(raw).hexdigest()
    if file_sha256(path) != digest or pq.ParquetFile(path).metadata.num_rows != len(frame):
        raise IOError("分片回读失败")
    groups = {f"{board}-{side}": _stats(part)
              for (board, side), part in frame.groupby(["board", "side"])}
    periods = {f"{period}-{side}": _stats(part)
               for (period, side), part in frame.groupby(["period", "side"])}
    doc = dict(identity=identity, counts=_stats(frame), groups=groups, periods=periods,
               bytes=len(raw), sha256=digest, wall_s=time.monotonic()-started)
    sign(marker, doc)
    return doc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--exec-root", type=Path)
    parser.add_argument("--calendar", type=Path, help="仅含开发期 425 日的 JSON 数组，默认三日工程样本")
    parser.add_argument("--mirror", type=Path)
    args = parser.parse_args(argv)
    days = calendar(json.loads(args.calendar.read_bytes())) if args.calendar else GATE
    bundle = {}
    if args.mirror:
        store = LocalMirrorNativeS3(args.mirror)
    else:
        if args.exec_root != EXEC_ROOT or args.calendar:
            raise ValueError("wenjie 仅使用原执行三日签收")
        bundle = verify_bundle(args.exec_root)
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
        store = LargeObjectNativeS3("wenjie")
        store._ctrl.connection = _CheckedConnection("127.0.0.1", 9000, timeout=18)
    machine = "mirror" if args.mirror else "wenjie"
    kernel = [file_sha256(Path(p)) for p in (__file__, adapter.__file__)]
    documents = []
    for day in days:
        for market in PREFIX:
            doc = shard(store, args.out, args.exec_root, day, market, kernel, machine, bundle.get((day, market)))
            documents.append(doc)
            print(day, market, doc["counts"], flush=True)
    counts = {k: sum(d["counts"][k] for d in documents) for k in documents[0]["counts"]}
    summary = dict(**counts, machine=machine, days=len(days), partitions=len(documents),
                   single_frame_supplied=args.exec_root is not None, diagnostic_only=True,
                   exec_summary_sha=SUMMARY_SHA if bundle else None,
                   distribution={f"{d['identity']['day']}-{d['identity']['market']}": d["periods"]
                                 for d in documents},
                   bytes=sum(d["bytes"] for d in documents), spec=SPEC,
                   receipts=[sha256(encode(d)).hexdigest() for d in documents],
                   gaps=["same_r_uniqueness", "per_input_r", "raw_book_history", "cancel_survival", "sector_etf_clock",
                         "independent_xshg_l2", "exact_l2_r", "legacy_B0_D4b_clock"])
    sign(args.out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    main()
