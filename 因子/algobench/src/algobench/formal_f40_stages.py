"""F40的紧凑事实缓存、全局匹配和分阶段定标。"""

from __future__ import annotations

from dataclasses import asdict, replace
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Mapping
import tarfile
import tempfile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .formal_structural_calibration import (
    StructuralCalibrationParameters, _f40_passive_trade_frame,
    _f40_passive_trade_frame_from_lifecycle, build_f40_trade_episodes,
    build_f40_candidates, best_positive_per_anchor, _global_positive_matching_pairs,
    matching_path_lengths,
)
from .formal_calibration_quantiles import reduce_stock_day


SOURCE_SCHEMA = "open5m-f40-compact-facts-v1"
STAGE_SCHEMA = "open5m-f40-staged-two-round-v1"
ORDER_COLUMNS = ("order_id", "ord_type", "side", "submit_price_tick", "submit_qty", "submit_ts", "submit_seq")


def file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def archive_f40_sources(source_root: Path, destination: Path, sources) -> dict[str, object]:
    """将一次回放的已哈希事实按日顺序打包，远程存储只接收一个文件。"""
    names = sorted(row["file"] for row in sources)
    if len(names) != len(set(names)) or any(Path(name).name != name for name in names):
        raise ValueError("F40 source names must be unique basenames")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = source_root.parent / "f40_sources.tar"
    with tarfile.open(temporary, "w") as archive:
        for name in names:
            path = source_root / name
            info = archive.gettarinfo(str(path), arcname=name)
            info.uid = info.gid = info.mtime = 0
            info.uname = info.gname = ""
            with path.open("rb") as handle:
                archive.addfile(info, handle)
    expected_hash = file_sha256(temporary)
    import shutil
    pending = destination.with_suffix(".pending")
    shutil.copyfile(temporary, pending)
    if file_sha256(pending) != expected_hash:
        raise ValueError("persisted F40 source archive hash mismatch")
    pending.replace(destination)
    result = {"file": destination.name, "sha256": expected_hash, "bytes": destination.stat().st_size}
    # 只移除本次清单逐项列出的临时文件；意外文件使rmdir失败并保留现场。
    for name in names:
        (source_root / name).unlink()
    source_root.rmdir()
    temporary.unlink()
    return result


@contextmanager
def local_f40_sources(manifest_path: Path, manifest):
    archive = manifest.get("archive")
    if archive is None:
        yield manifest_path.parent / "f40_sources"
        return
    path = manifest_path.parent / archive["file"]
    if path.stat().st_size != archive["bytes"] or file_sha256(path) != archive["sha256"]:
        raise ValueError("F40 source archive hash mismatch")
    with tempfile.TemporaryDirectory(prefix="sirui-f40-stage-", dir="/tmp" if os.name == "posix" else None) as local:
        root = Path(local)
        expected = {row["file"] for row in manifest["sources"]}
        found = set()
        with tarfile.open(path, "r|") as bundle:
            for entry in bundle:
                if not entry.isfile() or entry.name not in expected or Path(entry.name).name != entry.name or entry.name in found:
                    raise ValueError("unexpected F40 archive entry")
                found.add(entry.name)
                import shutil
                with bundle.extractfile(entry) as source, (root / entry.name).open("wb") as output:
                    shutil.copyfileobj(source, output)
        if found != expected:
            raise ValueError("F40 source archive is incomplete")
        yield root


def write_f40_source(path: Path, replay: object, *, date: str, code: str) -> dict[str, object]:
    lifecycle = replay.lifecycle
    canonical = getattr(replay, "canonical_events", None)
    trades = (_f40_passive_trade_frame(lifecycle, canonical) if canonical is not None
              else _f40_passive_trade_frame_from_lifecycle(lifecycle))
    orders = lifecycle.loc[lifecycle.ord_type.astype(str).eq("L"), list(ORDER_COLUMNS)].copy()
    orders.attrs.clear()
    trades.attrs.clear()
    orders = orders.rename(columns=lambda name: "order_" + name)
    trades = trades.rename(columns=lambda name: "trade_" + name)
    orders["kind"], trades["kind"] = "order", "trade"
    tables = [pa.Table.from_pandas(frame, preserve_index=False) for frame in (orders, trades)]
    table = pa.concat_tables(tables, promote_options="default")
    identity = {"schema_version": SOURCE_SCHEMA, "date": date, "code": code,
                "raw_units_per_tick": float(replay.quote_tick_metadata.raw_units_per_tick)}
    table = table.replace_schema_metadata({b"f40_source": json.dumps(identity, sort_keys=True).encode()})
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".pending")
    pq.write_table(table, staging, compression="zstd", use_dictionary=True)
    staging.replace(path)
    return {**identity, "file": path.name, "sha256": file_sha256(path), "bytes": path.stat().st_size,
            "orders": len(orders), "passive_trades": len(trades)}


def read_f40_source(path: Path, expected: Mapping[str, object]):
    if path.stat().st_size != expected["bytes"] or file_sha256(path) != expected["sha256"]:
        raise ValueError(f"F40 compact source hash mismatch: {path}")
    table = pq.ParquetFile(path).read()
    identity = json.loads(table.schema.metadata[b"f40_source"])
    if identity.get("schema_version") != SOURCE_SCHEMA or any(identity.get(k) != expected[k] for k in ("date", "code", "raw_units_per_tick")):
        raise ValueError("F40 compact source identity mismatch")
    frames = []
    for kind in ("order", "trade"):
        columns = [column for column in table.column_names if column.startswith(kind + "_")]
        rows = table.filter(pc.equal(table["kind"], kind)).select(columns).to_pandas().rename(columns=lambda name: name[len(kind)+1:]).reset_index(drop=True)
        frames.append(rows)
    orders, trades = frames
    if len(orders) != expected["orders"] or len(trades) != expected["passive_trades"]:
        raise ValueError("F40 compact source row count mismatch")
    return orders, trades, float(identity["raw_units_per_tick"])


def match_f40_candidates(candidates: pd.DataFrame, episodes: pd.DataFrame, orders: pd.DataFrame, *, penalty: float) -> pd.DataFrame:
    """按时间、序号、ID编码匹配两侧，原ID不承担破同分含义。"""
    if candidates.empty:
        return candidates.copy()
    episode_axis = episodes.sort_values(["end_ts", "end_seq", "order_id", "episode_id"], kind="stable").episode_id.to_numpy(dtype=np.int64)
    order_axis = orders.sort_values(["submit_ts", "submit_seq", "order_id"], kind="stable").order_id.to_numpy(dtype=np.int64)
    coded = candidates.copy()
    coded["episode_id"] = pd.Index(episode_axis).get_indexer(candidates.episode_id)
    coded["replacement_order_id"] = pd.Index(order_axis).get_indexer(candidates.replacement_order_id)
    if (coded[["episode_id", "replacement_order_id"]].to_numpy() < 0).any():
        raise ValueError("F40 candidate references an absent node")
    pairs = _global_positive_matching_pairs(coded, left="episode_id", right="replacement_order_id", value="W", penalty=penalty)
    if pairs.empty:
        return candidates.iloc[:0].copy()
    pairs["episode_id"] = episode_axis[pairs.episode_id.to_numpy(dtype=np.int64)]
    pairs["replacement_order_id"] = order_axis[pairs.replacement_order_id.to_numpy(dtype=np.int64)]
    return pairs.merge(candidates, on=["episode_id", "replacement_order_id"], validate="one_to_one").sort_values(["episode_end_seq", "replacement_submit_seq", "replacement_order_id"], kind="stable").reset_index(drop=True)


def score_f40_paths(matches: pd.DataFrame, episodes: pd.DataFrame, order_ids: np.ndarray, *, theta_length: float):
    if not math.isfinite(theta_length) or theta_length <= 0:
        raise ValueError("F40 path scale must be positive")
    scores = np.zeros(len(order_ids))
    if matches.empty:
        return scores, pd.DataFrame(columns=["path_id", "source_order_id", "replacement_order_id", "W", "path_score"])
    source_by_episode = episodes.set_index("episode_id").order_id
    source = source_by_episode.loc[matches.episode_id].to_numpy(dtype=np.int64)
    target = matches.replacement_order_id.to_numpy(dtype=np.int64)
    parent = {}
    def find(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node
    for a, b in zip(source, target):
        parent[find(int(b))] = find(int(a))
    groups = {}
    for i, node in enumerate(source):
        groups.setdefault(find(int(node)), []).append(i)
    evidence = []
    index = pd.Index(order_ids)
    all_quality = matches.W.to_numpy(dtype=float)
    for positions in groups.values():
        sources, targets = source[positions], target[positions]
        nodes = np.unique(np.r_[sources, targets])
        if len(positions) != len(nodes)-1 or len(np.unique(sources)) != len(positions) or len(np.unique(targets)) != len(positions):
            continue
        quality = all_quality[positions]
        value = float(np.exp(np.mean(np.log(quality))) * -np.expm1(-len(positions)/theta_length))
        offsets = index.get_indexer(nodes)
        if (offsets < 0).any():
            raise ValueError("F40 path references an absent lifecycle order")
        scores[offsets] = np.maximum(scores[offsets], value)
        path_id = int(nodes.min())
        for i in positions:
            evidence.append({"path_id": path_id, "source_order_id": int(source[i]), "replacement_order_id": int(target[i]), "W": float(all_quality[i]), "path_score": value})
    return scores, pd.DataFrame(evidence)


def collect_f40_stage(task):
    path, receipt, stage, parameters_dict, theta_length = task
    parameters = StructuralCalibrationParameters(**parameters_dict)
    orders, trades, tick = read_f40_source(Path(path), receipt)
    episodes, wall, event = build_f40_trade_episodes(orders, passive_trades=trades,
        episode_wall_seconds=parameters.f40_episode_wall_seconds, episode_event_gap=parameters.f40_episode_event_gap)
    if stage == "episode":
        raw = {"episode_wall_seconds": wall, "episode_event_gate": event}
        telemetry = {"episodes": len(episodes)}
    else:
        effective = replace(parameters, f40_search_wall_seconds=0.) if stage == "anchor" else parameters
        candidates, anchors = build_f40_candidates(episodes, orders, effective, raw_units_per_tick=tick,
            best_only=stage == "cost", minimum_weight=parameters.lambda40 if stage == "match" else 0.)
        telemetry = {"episodes": len(episodes), "candidates": candidates.attrs["full_candidate_count"], "retained_candidates": len(candidates)}
        if stage == "anchor":
            raw = {"search_wall_seconds": anchors["wall"], "search_event_gate": anchors["event"], "price_upper_ticks": anchors["price"]}
        elif stage == "cost":
            raw = {"lambda40": best_positive_per_anchor(candidates, anchor="episode_id", value="W")}
        elif stage == "match":
            matches = match_f40_candidates(candidates, episodes, orders, penalty=parameters.lambda40)
            lengths = matching_path_lengths(matches, episodes)
            scores, evidence = score_f40_paths(matches, episodes, orders.order_id.to_numpy(dtype=np.int64), theta_length=theta_length)
            raw = {"theta40_L": lengths}
            telemetry.update(matches=len(matches), simple_path_edges=len(evidence), nonzero_orders=int(np.count_nonzero(scores)), score_sum=float(scores.sum()), theta40_L_input=theta_length,
                             matching_sha256=hashlib.sha256(matches.to_json(orient="split", double_precision=15).encode()).hexdigest())
        else:
            raise ValueError(f"unknown F40 stage: {stage}")
    return receipt["date"], receipt["code"], {name: reduce_stock_day(values) for name, values in raw.items()}, telemetry
