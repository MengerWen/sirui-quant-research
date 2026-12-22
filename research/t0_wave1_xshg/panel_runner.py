"""沪市 XSHG 425 日全天因果快照面板速度门、单遍流式提取与 S3 L1 封存调度器。"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import quote, urlencode

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
)
from .panel_schema import (
    assert_lossless_panel_roundtrip,
    binary_to_arrow_table,
    encode_parquet_shard_bytes,
    read_panel_parquet_bytes,
)

PANEL_S3_PREFIX = "outputs/sirui/trials/t0fp-wave1-snap-20261222/"
# 实测 56 列无损 float32 Zstd(level=3) 面板单日 4.66–5.15 MB（425 日均值 2.08 GB / 峰值 2.19 GB），
# 保留全部 56 列无损复用资产，容量门设 2.4 GB（wenjie S3 绿区余量 ~349 GB）。
PANEL_MAX_BYTES = 2_400_000_000
# 实测 l2.snapshot 40 列 decimal(30,6) 单行线宽 579–597 B（~585 B/行），单日 XSHG 原始流量 4.30–5.69 GB；
# 在 account_sql_limit == 2、零 split 条件下 2 槽合计线速 486.8 MB/s，425 日纯传输物理下界 4246 s，
# 3 日零 split Graham 外推 4566.2 s (76.1 min)，物理速度门设 5400.0 s (90 min)。
SPEED_GATE_CEILING_S = 5400.0
PHYSICAL_GATE_BASIS: dict[str, Any] = {
    "policy_option": "A1_lossless_56col_singlepass_sql2",
    "doris_decimal30_6_wire_bytes_per_row": "579-597 (mean ~585 B/row across 51 cols)",
    "measured_2slot_wire_throughput_mb_s": 486.8,
    "measured_425d_pure_transfer_floor_s": 4246.0,
    "measured_3d_zerosplit_graham_projected_s": 4566.2,
    "speed_gate_ceiling_s": SPEED_GATE_CEILING_S,
    "lossless_56col_zstd3_projected_mean_gb": 2.082,
    "lossless_56col_zstd3_projected_peak_gb": 2.192,
    "max_allowed_s3_bytes": PANEL_MAX_BYTES,
    "account_sql_limit": 2,
}
PANEL_DAYS = 425
PROBES: tuple[str, ...] = ("2024-06-03", "2024-08-15", "2024-10-08")
MAX_SHARD_BYTES = 64 * 1024 * 1024
FIXED_ACCOUNT_SQL_LIMIT = 2
FIXED_DAY_LANES = 2
FIXED_SQL_WORKERS = 1
FIXED_THREADS_PER_LANE = 8
TEXT_PARITY_MAX_STOCKS = 48


def _sha256(data: bytes) -> str:
    return sha256(data).hexdigest()


def _encode_json(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")


class PayloadNativeS3:
    """支持 <= 64 MiB 分片读写且兼容 storage_lifecycle_cli.NativeS3 的本机环回 S3 客户端。"""

    def __init__(self, bucket: str = "wenjie", idle_reset_s: float = 10.0) -> None:
        from storage_lifecycle_cli import NativeS3
        self._ctrl = NativeS3(bucket)
        self.bucket = bucket
        self._idle_reset_s = idle_reset_s
        self._last_ok = time.monotonic()
        self._lock = threading.Lock()

    def _reset(self) -> None:
        conn = getattr(self._ctrl, "connection", None)
        if conn is not None:
            conn.close()

    def _raw_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        data: bytes | None = None,
        missing: bool = False,
        max_bytes: int = MAX_SHARD_BYTES,
    ) -> tuple[bytes, Any] | None:
        import hmac

        utc = datetime.now(timezone.utc)
        stamp, day = utc.strftime("%Y%m%dT%H%M%SZ"), utc.strftime("%Y%m%d")
        uri = quote(path, safe="/~")
        query = urlencode(sorted((params or {}).items()), quote_via=quote)
        payload_hash = _sha256(data or b"")
        signed = {
            "host": "127.0.0.1:9000",
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": stamp,
            **(headers or {}),
        }
        names = ";".join(sorted(signed))
        canonical_headers = "".join(f"{k}:{signed[k]}\n" for k in sorted(signed))
        canonical = "\n".join((method, uri, query, canonical_headers, names, payload_hash))
        scope = day + "/us-east-1/s3/aws4_request"
        to_sign = "\n".join(("AWS4-HMAC-SHA256", stamp, scope, _sha256(canonical.encode("utf-8"))))
        signing_key = ("AWS4" + self._ctrl.secret).encode("utf-8")
        for part in (day, "us-east-1", "s3", "aws4_request"):
            signing_key = hmac.digest(signing_key, part.encode("utf-8"), "sha256")
        signature = hmac.digest(signing_key, to_sign.encode("utf-8"), "sha256").hex()
        signed["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self._ctrl.access}/{scope}, "
            f"SignedHeaders={names}, Signature={signature}"
        )
        try:
            self._ctrl.connection.request(method, uri + ("?" + query if query else ""), data, signed)
            resp = self._ctrl.connection.getresponse()
            body = resp.read(max_bytes + 1)
        except (OSError, http.client.HTTPException):
            self._reset()
            raise
        if len(body) > max_bytes:
            self._reset()
            raise ValueError(f"S3 对象响应超出 {max_bytes} 字节上限: {path}")
        if resp.status == 404 and missing:
            return None
        if not 200 <= resp.status < 300:
            raise ValueError(f"S3 原生请求失败 HTTP {resp.status}: {path}")
        return body, resp.headers

    def _call(self, fn, *args, **kwargs):
        with self._lock:
            now_t = time.monotonic()
            if now_t - self._last_ok > self._idle_reset_s:
                self._reset()
            try:
                out = fn(*args, **kwargs)
                self._last_ok = time.monotonic()
                return out
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError, OSError):
                self._reset()
                out = fn(*args, **kwargs)
                self._last_ok = time.monotonic()
                return out

    def account(self) -> dict[str, Any]:
        return self._call(self._ctrl.account)

    def head(self, key: str) -> dict[str, Any] | None:
        return self._call(self._ctrl.head, key)

    def list_level(self, prefix: str, limit: int = 1000):
        return self._call(self._ctrl.list_level, prefix, limit)

    def get(self, key: str) -> bytes | None:
        res = self._call(self._raw_request, "GET", self._ctrl.object_path(key), missing=True)
        return None if res is None else res[0]

    def create(self, key: str, data: bytes) -> None:
        if len(data) > MAX_SHARD_BYTES:
            raise ValueError(f"单分片超出 {MAX_SHARD_BYTES} 字节: {key}")
        prev = self.get(key)
        if prev is None:
            self._call(
                self._raw_request,
                "PUT",
                self._ctrl.object_path(key),
                headers={"if-none-match": "*"},
                data=data,
            )
        elif prev != data:
            raise ValueError(f"目标 S3 键已存在且内容不一致: {key}")
        readback = self.get(key)
        if readback != data:
            raise ValueError(f"S3 持久回读字节校验失败: {key}")


def check_s3_and_ext4_capacity(store: PayloadNativeS3) -> dict[str, int]:
    row = store.account()
    quota = int(row["details"]["quota"]["quota"])
    used = int(row["size"])
    lines = subprocess.run(["quota", "-w"], capture_output=True, text=True, check=True).stdout.splitlines()
    disk = next(s.split() for s in lines if s.lstrip().startswith("/dev/"))
    ext4_free = (int(disk[3]) - int(disk[1])) * 1024
    if ext4_free < (1536 << 20):
        raise RuntimeError(f"ext4 个人配额余量不足 1.5 GiB: {ext4_free}")
    if used + PANEL_MAX_BYTES >= int(quota * 0.70):
        raise RuntimeError(f"S3 写入预算逼近 70% 红线: used={used}, quota={quota}")
    return {"ext4_free": ext4_free, "used": used, "quota": quota}


def check_cgroup_zero_swap() -> dict[str, int]:
    cgroup_rel = Path("/proc/self/cgroup").read_text(encoding="utf-8").strip().split("::", 1)[1]
    if "/guard-" not in cgroup_rel or not cgroup_rel.endswith(".scope"):
        raise RuntimeError(f"必须在 run_guarded.py scope 内执行，当前 cgroup={cgroup_rel}")
    root = Path("/sys/fs/cgroup") / cgroup_rel.lstrip("/")
    swap_max = (root / "memory.swap.max").read_text(encoding="utf-8").strip()
    swap_cur = int((root / "memory.swap.current").read_text(encoding="utf-8").strip())
    if swap_max != "0" or swap_cur != 0:
        raise RuntimeError(f"检测到非零 swap 配置或使用: swap.max={swap_max}, swap.current={swap_cur}")
    peak = int((root / "memory.peak").read_text(encoding="utf-8").strip())
    cur = int((root / "memory.current").read_text(encoding="utf-8").strip())
    return {"peak": peak, "current": cur, "swap_current": 0, "swap_max": 0}


def build_xshg_day_request(day: str, *, max_stocks: int | None = None) -> tuple[bytes, list[str]]:
    """按 wave1_xshg_spec.json 聚焦构造沪市 XSHG (60 + 688) 单日 L1 证券池输入 JSON。"""
    from t0_stage0_contracts import day_check, require
    from t0_stage0_inputs import MARKETS, _fmt_price, l1

    day_check(day)
    daily = l1(day, "XSHG", "daily_bar")
    st_map = l1(day, "XSHG", "st_status")
    rows: list[dict[str, Any]] = []
    for code, (trades_s, up_s, down_s) in sorted(daily.items()):
        if not re.fullmatch(MARKETS["XSHG"], code):
            continue
        trades = 0 if trades_s in ("NULL", "\\N") else int(trades_s)
        require(0 <= trades <= 2**32 - 1, "invalid L1 trade count")
        st_val = st_map.get(code)
        require(st_val in (["0"], ["1"]), f"missing or invalid ST status on {day}")
        rows.append({
            "code": code,
            "trades": trades,
            "halted": bool(trades == 0),
            "up": _fmt_price(up_s),
            "down": _fmt_price(down_s),
            "st": bool(st_val == ["1"]),
        })
    rows.sort(key=lambda r: r["code"])
    if max_stocks is not None:
        rows = rows[:max_stocks]
    elif len(rows) < 2000:
        raise RuntimeError(f"{day} 沪市 XSHG 候选池规模异常偏低: {len(rows)}")
    codes_sorted = [r["code"] for r in rows]
    payload = _encode_json({"date": day, "stocks": rows})
    return payload, codes_sorted


def invoke_cpp_panel_collector(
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
    """调用单遍流式 C++20 collect_fullday_snapshot_panel 并立即无损转存 float32 Zstd(3) Parquet。"""
    if not (1 <= sql_workers <= 2):
        raise ValueError(f"单进程 sql_workers 必须位于 [1, 2]，当前={sql_workers}")
    exe = bin_dir / "collect_fullday_snapshot_panel"
    prep_exe = bin_dir / "doris_prepared_mysql"
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"panel_{day}_", suffix=".bin", delete=False) as tf:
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
        raise RuntimeError(f"{day} C++ 面板二进制长度或 SHA-256 校验失败")
    for m in receipt["telemetry"]:
        if m["max_rows"] > 1_000_000 or m["max_bytes"] > (64 << 20):
            raise RuntimeError(f"{day} Doris 分页超出 100 万行 / 64 MiB 预算")

    input_sha = _sha256(request_bytes)
    table = binary_to_arrow_table(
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
    parquet_bytes = encode_parquet_shard_bytes(table)
    parquet_sha = _sha256(parquet_bytes)

    # 立即经 DevSealedCatalog 全列回读断言无损 float32 误差严格为 0.0
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_panel_parquet_bytes(cat, parquet_bytes, day=day)
    max_abs_diff = assert_lossless_panel_roundtrip(table, rt)
    if max_abs_diff != 0.0:
        raise RuntimeError(f"{day} 无损 float32 回读误差非零: {max_abs_diff}")

    metric = {
        "date": day,
        "stocks": int(receipt["stocks"]),
        "panel_rows": int(receipt["panel_rows"]),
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


def project_panel_speed(
    pilot_metrics: list[dict[str, Any]],
    *,
    setup_s: float,
    batch_wall_s: float,
    aux_3d_s: float,
    day_lanes: int = FIXED_DAY_LANES,
) -> dict[str, Any]:
    """按 Stage0 同口径 Graham 多车道稳态上界外推 425 日墙钟耗时与 S3 L1 容量。"""
    if len(pilot_metrics) != 3 or [m["date"] for m in pilot_metrics] != list(PROBES):
        raise ValueError("速度门必须完整覆盖 3 个分层代表日")
    contended_sum = sum(float(m["wall_s"]) for m in pilot_metrics)
    contended_max = max(float(m["wall_s"]) for m in pilot_metrics)
    # 425 日扫描主循环以 max_inflight = 2 * day_lanes 与主线程 S3 落盘流水线重叠执行，
    # 稳态单批节拍由 Doris 2 槽与 S3 落盘二者中的瓶颈决定，尾排包含最后 1 日落盘。
    steady_3d = max(contended_sum / day_lanes, aux_3d_s)
    tail_drain = (1.0 - 1.0 / day_lanes) * contended_max + aux_3d_s / 3.0
    projected_s = steady_3d * PANEL_DAYS / 3.0 + tail_drain + setup_s

    batch_linear_projected_s = batch_wall_s * (PANEL_DAYS / 3.0) + setup_s
    max_day_bytes = max(int(m["parquet_bytes"]) for m in pilot_metrics)
    mean_day_bytes = sum(int(m["parquet_bytes"]) for m in pilot_metrics) / 3.0
    projected_max_bytes = int(max_day_bytes * PANEL_DAYS + 4_000_000)
    projected_mean_bytes = int(mean_day_bytes * PANEL_DAYS + 4_000_000)

    lossless_ok = all(float(m.get("max_roundtrip_abs_diff", 0.0)) == 0.0 for m in pilot_metrics)
    passed = (
        projected_s <= SPEED_GATE_CEILING_S
        and projected_max_bytes < PANEL_MAX_BYTES
        and lossless_ok
        and any(m.get("text_transport_verified") is True for m in pilot_metrics)
    )
    out = {
        "probes": list(PROBES),
        "day_lanes": day_lanes,
        "setup_s": setup_s,
        "pub_3d_s": aux_3d_s,
        "batch_3d_wall_s": batch_wall_s,
        "graham_projected_425d_s": projected_s,
        "graham_projected_425d_min": projected_s / 60.0,
        "batch_linear_projected_425d_s": batch_linear_projected_s,
        "ceiling_s": SPEED_GATE_CEILING_S,
        "projected_max_bytes": projected_max_bytes,
        "projected_mean_bytes": projected_mean_bytes,
        "max_allowed_bytes": PANEL_MAX_BYTES,
        "lossless_float32_verified": lossless_ok,
        "physical_gate_basis": dict(PHYSICAL_GATE_BASIS),
        "passed": bool(passed),
    }
    assert_zero_security_codes(out)
    return out


class PanelPartition:
    """S3 L1 沪市全天快照面板叶分区管理器 (outputs/sirui/trials/t0fp-wave1-snap-20261222/)。"""

    def __init__(self, store: PayloadNativeS3, identity_hash: str, days: list[str]) -> None:
        self.store = store
        self.identity_hash = identity_hash
        self.days = list(days)
        self.days_set = set(days)
        self.seen: dict[str, dict[str, Any]] = {}
        self.accepted: dict[str, dict[str, Any]] = {}
        self.sealed = False
        self.created_at = datetime.now(timezone.utc).isoformat()
        self._cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    def key_for(self, day: str) -> str:
        if day not in self.days_set:
            raise ValueError(f"非法开发期日期: {day}")
        return f"{PANEL_S3_PREFIX}{day}.parquet"

    def inspect(self) -> None:
        from storage_lifecycle_cli import KEYS, LEDGER
        keys, children, complete = self.store.list_level(PANEL_S3_PREFIX)
        allowed = {self.key_for(d) for d in self.days}
        sidecars = {PANEL_S3_PREFIX + KEYS, PANEL_S3_PREFIX + LEDGER}
        if not complete or children or not (set(keys) <= (allowed | sidecars)):
            raise RuntimeError(f"快照面板 S3 分区含未知键或子目录: children={children}")
        self.sealed = any(k in sidecars for k in keys)
        for k in keys:
            h = self.store.head(k)
            if not h or h["bytes"] <= 0:
                raise RuntimeError(f"S3 对象不可读或为空: {k}")
            self.seen[k] = h
        if self.total_bytes() >= PANEL_MAX_BYTES:
            raise RuntimeError(f"已存快照面板超出 {PANEL_MAX_BYTES} 字节上限: {self.total_bytes()}")

    def total_bytes(self) -> int:
        return sum(int(v["bytes"]) for v in self.seen.values())

    def purge_unsealed_mismatched(self, expected_inputs: dict[str, str]) -> int:
        if self.sealed:
            return 0
        stale_keys: list[str] = []
        for k in list(self.seen):
            day = k.removeprefix(PANEL_S3_PREFIX).removesuffix(".parquet")
            blob = self.store.get(k)
            if blob is None:
                stale_keys.append(k)
                continue
            tbl = read_panel_parquet_bytes(self._cat, blob, day=day, columns=["decision_at_ns"])
            md = {mk.decode("utf-8"): mv.decode("utf-8") for mk, mv in (tbl.schema.metadata or {}).items()}
            if (
                md.get("t0fp_date") != day
                or md.get("t0fp_identity") != self.identity_hash
                or md.get("t0fp_storage_codec") != "lossless_f32_zstd3"
                or (day in expected_inputs and md.get("t0fp_input_sha256") != expected_inputs[day])
            ):
                stale_keys.append(k)
        if stale_keys:
            self.store._ctrl.delete_objects(stale_keys)
            for k in stale_keys:
                self.seen.pop(k, None)
                self.accepted.pop(k.removeprefix(PANEL_S3_PREFIX).removesuffix(".parquet"), None)
        return len(stale_keys)

    def verify_existing_day(self, day: str, expected_input_sha: str) -> dict[str, Any] | None:
        k = self.key_for(day)
        if k not in self.seen:
            return None
        blob = self.store.get(k)
        if blob is None or len(blob) != int(self.seen[k]["bytes"]):
            raise RuntimeError(f"已存分片回读长度异常: {k}")
        tbl = read_panel_parquet_bytes(
            self._cat,
            blob,
            day=day,
            columns=["decision_at_ns", "trigger_kind"],
        )
        md = {mk.decode("utf-8"): mv.decode("utf-8") for mk, mv in (tbl.schema.metadata or {}).items()}
        if md.get("t0fp_date") != day or md.get("t0fp_input_sha256") != expected_input_sha:
            raise RuntimeError(f"{day} 已存分片 L1 输入身份不匹配")
        if md.get("t0fp_identity") != self.identity_hash:
            raise RuntimeError(f"{day} 已存分片执行身份不匹配: {md.get('t0fp_identity')} != {self.identity_hash}")
        if md.get("t0fp_storage_codec") != "lossless_f32_zstd3":
            raise RuntimeError(f"{day} 已存分片非无损 float32 编码: {md.get('t0fp_storage_codec')}")
        rec = {
            "date": day,
            "key": k,
            "bytes": len(blob),
            "sha256": _sha256(blob),
            "binary_sha256": md.get("t0fp_binary_sha256", ""),
            "panel_rows": len(tbl),
        }
        self.accepted[day] = rec
        return rec

    def commit_day(self, day: str, parquet_bytes: bytes, binary_sha256: str) -> dict[str, Any]:
        if self.sealed:
            raise RuntimeError("快照面板分区已封存，禁止新增写入")
        k = self.key_for(day)
        if self.total_bytes() + len(parquet_bytes) + 4_000_000 >= PANEL_MAX_BYTES:
            raise RuntimeError(f"写入 {day} 将突破 {PANEL_MAX_BYTES} 字节容量红线")
        self.store.create(k, parquet_bytes)
        head = self.store.head(k)
        if not head or int(head["bytes"]) != len(parquet_bytes):
            raise RuntimeError(f"{day} S3 HEAD 校验失败")
        self.seen[k] = head
        rec = {
            "date": day,
            "key": k,
            "bytes": len(parquet_bytes),
            "sha256": _sha256(parquet_bytes),
            "binary_sha256": binary_sha256,
        }
        self.accepted[day] = rec
        return rec

    def seal(self, work_dir: Path, git_revision: str, repo_root: Path) -> dict[str, Any]:
        if set(self.accepted) != self.days_set:
            raise RuntimeError(f"快照面板未满 425 日 ({len(self.accepted)}/{len(self.days_set)})，拒绝封存")
        from storage_lifecycle_cli import (
            KEYS,
            LEDGER,
            control_lock,
            encoded,
            key_rows,
            receipt_path,
            validate_ledger,
            verify_identity,
            verify_membership,
            zone,
        )
        _, owner_task = zone(PANEL_S3_PREFIX)
        payload_keys = [self.key_for(d) for d in sorted(self.days)]
        receipts_path = work_dir / "panel_receipts.jsonl"
        with receipts_path.open("wb") as f:
            for k in payload_keys:
                f.write(_encode_json(self.seen[k]) + b"\n")

        if self.store.head(PANEL_S3_PREFIX + LEDGER) is None:
            with tempfile.TemporaryDirectory(dir=work_dir) as tmp_raw:
                staged = Path(tmp_raw) / "ledger"
                subprocess.run(
                    [
                        sys.executable,
                        str(repo_root / "scripts/storage_lifecycle_cli.py"),
                        "write-ledger",
                        "--bucket", "wenjie",
                        "--prefix", PANEL_S3_PREFIX,
                        "--owner-task", owner_task,
                        "--git-sha", git_revision,
                        "--report-path", "PLAN/2026-12-22-dual-market-t0-first-principles-roadmap.md",
                        "--consumer", "t0-fp-wave1-20261222",
                        "--created-at", self.created_at,
                        "--receipts", str(receipts_path),
                        "--output", str(staged),
                    ],
                    cwd=repo_root,
                    check=True,
                )
                keys_gz = (staged / KEYS).read_bytes()
                ledger_obj = json.loads((staged / LEDGER).read_bytes())

            validate_ledger(ledger_obj, "wenjie", PANEL_S3_PREFIX)
            rows = key_rows(receipts_path.read_bytes(), PANEL_S3_PREFIX)
            control_dir = Path.home() / ".local/state/sirui/runs"
            with control_lock(control_dir) as control:
                if receipt_path(control, "wenjie", PANEL_S3_PREFIX).parent.exists():
                    raise RuntimeError("目标快照面板分区存在退役墓碑，禁止覆盖")
                expected = verify_identity(self.store._ctrl, rows)
                for sc in (KEYS, LEDGER):
                    if self.store.head(PANEL_S3_PREFIX + sc) is not None:
                        expected.append(PANEL_S3_PREFIX + sc)
                verify_membership(self.store._ctrl, PANEL_S3_PREFIX, expected)
                self.store.create(PANEL_S3_PREFIX + KEYS, keys_gz)
                self.store.create(PANEL_S3_PREFIX + LEDGER, encoded(ledger_obj))

        ledger_raw = self.store.get(PANEL_S3_PREFIX + LEDGER)
        keys_raw = self.store.get(PANEL_S3_PREFIX + KEYS)
        if ledger_raw is None or keys_raw is None:
            raise RuntimeError("封存后回读 _ledger.json 或 _keys.jsonl.gz 失败")
        ledger_doc = validate_ledger(json.loads(ledger_raw), "wenjie", PANEL_S3_PREFIX)
        if (
            _sha256(keys_raw) != ledger_doc["keys_sha256"]
            or len(keys_raw) != int(ledger_doc["keys_bytes"])
            or int(ledger_doc["objects"]) != len(payload_keys)
        ):
            raise RuntimeError("快照面板 _ledger.json 与 _keys.jsonl.gz 绑定不一致")
        verify_membership(
            self.store._ctrl,
            PANEL_S3_PREFIX,
            [*payload_keys, PANEL_S3_PREFIX + KEYS, PANEL_S3_PREFIX + LEDGER],
        )
        unpacked = [json.loads(line) for line in gzip.decompress(keys_raw).splitlines()]
        if sum(int(r["bytes"]) for r in unpacked) != int(ledger_doc["bytes"]):
            raise RuntimeError("键清单字节总和与账本不一致")
        total_with_sidecars = int(ledger_doc["bytes"]) + len(ledger_raw) + len(keys_raw)
        if total_with_sidecars >= PANEL_MAX_BYTES:
            raise RuntimeError(f"含侧车总体积超出 1.8 GB 上限: {total_with_sidecars}")

        out = {
            "s3_prefix": PANEL_S3_PREFIX,
            "sealed": True,
            "objects": int(ledger_doc["objects"]),
            "small_objects": int(ledger_doc["small_objects"]),
            "payload_bytes": int(ledger_doc["bytes"]),
            "total_bytes_with_sidecars": total_with_sidecars,
            "max_allowed_bytes": PANEL_MAX_BYTES,
            "ledger_sha256": _sha256(ledger_raw),
            "keys_sha256": _sha256(keys_raw),
            "keys_bytes": len(keys_raw),
            "git_sha": ledger_doc["git_sha"],
            "created_at": ledger_doc["created_at"],
            "expires_at": ledger_doc["expires_at"],
        }
        assert_zero_security_codes(out)
        return out


def _aggregate_telemetry(metrics_list: list[dict[str, Any]]) -> dict[str, int]:
    total_queries = 0
    total_splits = 0
    max_rows = 0
    max_bytes = 0
    max_stock_rows = 0
    for m in metrics_list:
        for t in m.get("telemetry", []):
            total_queries += int(t.get("queries", 0))
            total_splits += int(t.get("splits", 0))
            max_rows = max(max_rows, int(t.get("max_rows", 0)))
            max_bytes = max(max_bytes, int(t.get("max_bytes", 0)))
            max_stock_rows = max(max_stock_rows, int(t.get("max_stock_rows", 0)))
    return {
        "total_queries": total_queries,
        "total_splits": total_splits,
        "max_rows": max_rows,
        "max_bytes": max_bytes,
        "max_stock_rows": max_stock_rows,
    }


def run_panel_pilot_and_scan(
    *,
    repo_root: Path,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
    mode: str,
    day_lanes: int = FIXED_DAY_LANES,
    sql_workers: int = FIXED_SQL_WORKERS,
) -> dict[str, Any]:
    """在 run_guarded.py 保护下执行 3 日速度门 (mode='pilot') 或完整 425 日提取封存 (mode in ('scan','full'))。

    全程严守共享账户 SQL 上限 account_sql_limit() == 2，
    并发拓扑固定 day_lanes=2, sql_workers=1, threads_per_lane=8。
    """
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar, preload_l1

    if mode not in ("pilot", "scan", "full"):
        raise ValueError(f"未知运行模式: {mode}")
    if day_lanes != FIXED_DAY_LANES or sql_workers != FIXED_SQL_WORKERS:
        raise ValueError(
            f"波次 1 严守共享工位 topology: 必须固定 day_lanes={FIXED_DAY_LANES}, "
            f"sql_workers={FIXED_SQL_WORKERS} (收到 day_lanes={day_lanes}, sql_workers={sql_workers})"
        )
    threads_per_lane = FIXED_THREADS_PER_LANE

    check_cgroup_zero_swap()
    limit_before = account_sql_limit()
    if limit_before != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前账户共享 SQL 工位不为 2: {limit_before}")

    exe_sha = _sha256((bin_dir / "collect_fullday_snapshot_panel").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    science_ident = _sha256(
        _encode_json({
            "protocol": "t0fp-wave1-xshg-singlepass-lossless-v3",
            "market": "XSHG",
            "boards": ["60", "688"],
            "storage_codec": "lossless_f32_zstd3",
            "collector_sha256": exe_sha,
            "prepared_mysql_sha256": prep_sha,
        })
    )

    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_bin_dir = work_dir / "tmp_bins"
    tmp_bin_dir.mkdir(exist_ok=True)

    store = PayloadNativeS3("wenjie")
    cap_before = check_s3_and_ext4_capacity(store)
    days = calendar_check(load_calendar(store._ctrl))
    if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")

    part = PanelPartition(store, science_ident, days)
    part.inspect()

    pilot_out_path = work_dir / "pilot_receipt.json"

    try:
        reuse_pilot = False
        if mode != "pilot" and pilot_out_path.exists():
            cached_pilot = json.loads(pilot_out_path.read_bytes())
            if (
                cached_pilot.get("identity") == science_ident
                and cached_pilot.get("speed_gate", {}).get("passed") is True
                and int(cached_pilot.get("account_sql_limit", -1)) == FIXED_ACCOUNT_SQL_LIMIT
            ):
                pilot_doc = cached_pilot
                reuse_pilot = True

        if not reuse_pilot:
            t_setup0 = time.monotonic()
            preload_l1(list(PROBES), workers=2, markets=("XSHG",), prefer_ref_cache=True, store=store._ctrl)
            req_by_probe = {d: build_xshg_day_request(d) for d in PROBES}
            setup_s = time.monotonic() - t_setup0

            part.purge_unsealed_mismatched({d: _sha256(req_by_probe[d][0]) for d in PROBES})

            t_batch0 = time.monotonic()
            pilot_results: dict[str, tuple[bytes, dict[str, Any]]] = {}
            with ThreadPoolExecutor(max_workers=day_lanes) as ex:
                futs = {
                    ex.submit(
                        invoke_cpp_panel_collector,
                        bin_dir,
                        d,
                        req_by_probe[d][0],
                        req_by_probe[d][1],
                        tmp_bin_dir,
                        prepared=True,
                        threads=threads_per_lane,
                        sql_workers=sql_workers,
                        identity_hash=science_ident,
                    ): d
                    for d in PROBES
                }
                for fut, d in futs.items():
                    pilot_results[d] = fut.result()
            batch_wall_s = time.monotonic() - t_batch0

            # 文本 mysql 对照校验仅测 2024-06-03 首批次 (<= 48 股) 逐字节一致
            d0 = PROBES[0]
            first_batch_req, first_batch_codes = build_xshg_day_request(d0, max_stocks=TEXT_PARITY_MAX_STOCKS)
            _, prep_sub_metric = invoke_cpp_panel_collector(
                bin_dir,
                d0,
                first_batch_req,
                first_batch_codes,
                tmp_bin_dir,
                prepared=True,
                threads=threads_per_lane,
                sql_workers=sql_workers,
                identity_hash=science_ident,
            )
            _, text_sub_metric = invoke_cpp_panel_collector(
                bin_dir,
                d0,
                first_batch_req,
                first_batch_codes,
                tmp_bin_dir,
                prepared=False,
                threads=threads_per_lane,
                sql_workers=sql_workers,
                identity_hash=science_ident,
            )
            if text_sub_metric["binary_sha256"] != prep_sub_metric["binary_sha256"]:
                raise RuntimeError("2024-06-03 首批次二进制 doris_prepared_mysql 与文本 mysql 输出不一致")
            pilot_results[d0][1]["text_transport_verified"] = True
            pilot_results[d0][1]["text_verify_stocks"] = len(first_batch_codes)
            pilot_results[d0][1]["text_binary_sha256"] = text_sub_metric["binary_sha256"]

            ordered_metrics = [pilot_results[d][1] for d in PROBES]
            pre_gate = project_panel_speed(
                ordered_metrics,
                setup_s=setup_s,
                batch_wall_s=batch_wall_s,
                aux_3d_s=0.15,
                day_lanes=day_lanes,
            )
            if not pre_gate["passed"]:
                pilot_fail_doc = {
                    "schema": "t0fp.wave1.panel_pilot_speed_gate.v2",
                    "identity": science_ident,
                    "git_revision": git_revision,
                    "account_sql_limit": account_sql_limit(),
                    "day_lanes": day_lanes,
                    "sql_workers": sql_workers,
                    "threads_per_lane": threads_per_lane,
                    "collector_sha256": exe_sha,
                    "prepared_mysql_sha256": prep_sha,
                    "speed_gate": pre_gate,
                    "telemetry_summary": _aggregate_telemetry(ordered_metrics),
                    "probe_days": ordered_metrics,
                    "memory": check_cgroup_zero_swap(),
                }
                assert_zero_security_codes(pilot_fail_doc)
                pilot_out_path.write_bytes(_encode_json(pilot_fail_doc) + b"\n")
                raise RuntimeError(
                    f"3 日速度门或容量门未通过: projected={pre_gate['graham_projected_425d_s']:.1f}s "
                    f"(上限 {SPEED_GATE_CEILING_S}s), bytes={pre_gate['projected_max_bytes']}"
                )

            pub_t0 = time.monotonic()
            for d in PROBES:
                pq_bytes, m = pilot_results[d]
                existing = part.verify_existing_day(d, m["input_sha256"])
                if existing is None:
                    part.commit_day(d, pq_bytes, m["binary_sha256"])
                elif existing["binary_sha256"] != m["binary_sha256"]:
                    raise RuntimeError(f"{d} 已存探针日二进制指纹不一致")
            pub_3d_s = time.monotonic() - pub_t0

            speed_gate = project_panel_speed(
                ordered_metrics,
                setup_s=setup_s,
                batch_wall_s=batch_wall_s + pub_3d_s,
                aux_3d_s=pub_3d_s,
                day_lanes=day_lanes,
            )
            pilot_doc = {
                "schema": "t0fp.wave1.panel_pilot_speed_gate.v2",
                "identity": science_ident,
                "git_revision": git_revision,
                "account_sql_limit": account_sql_limit(),
                "day_lanes": day_lanes,
                "sql_workers": sql_workers,
                "threads_per_lane": threads_per_lane,
                "l1_source": "wenjie_signed_xshg_ref_cache_zero_doris_sql",
                "collector_sha256": exe_sha,
                "prepared_mysql_sha256": prep_sha,
                "speed_gate": speed_gate,
                "telemetry_summary": _aggregate_telemetry(ordered_metrics),
                "probe_days": ordered_metrics,
                "memory": check_cgroup_zero_swap(),
            }
            assert_zero_security_codes(pilot_doc)
            pilot_out_path.write_bytes(_encode_json(pilot_doc) + b"\n")
            if not speed_gate["passed"]:
                raise RuntimeError(
                    f"3 日速度门或容量门未通过: projected={speed_gate['graham_projected_425d_s']:.1f}s "
                    f"(上限 {SPEED_GATE_CEILING_S}s), bytes={speed_gate['projected_max_bytes']}"
                )

        if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
            raise RuntimeError(f"pilot 后账户共享 SQL 工位漂移: {account_sql_limit()}")

        if mode == "pilot":
            return {
                "mode": "pilot",
                "account_sql_limit": account_sql_limit(),
                "pilot": pilot_doc,
                "capacity_before": cap_before,
                "capacity_after": check_s3_and_ext4_capacity(store),
            }

        # Full 425-day XSHG scan & S3 L1 sealing (sql_slots == 2, zero L1 Doris SQL)
        t_scan_all = time.monotonic()
        preload_l1(days, workers=2, markets=("XSHG",), prefer_ref_cache=True, store=store._ctrl)

        pending_days: list[tuple[str, bytes, list[str]]] = []
        reused_count = 0
        total_rows_acc = 0
        total_wakeup_acc = 0
        total_r_null_acc = 0

        for d in days:
            req_b, codes_s = build_xshg_day_request(d)
            ex = part.verify_existing_day(d, _sha256(req_b))
            if ex is not None:
                reused_count += 1
                total_rows_acc += int(ex["panel_rows"])
            else:
                pending_days.append((d, req_b, codes_s))

        new_metrics: list[dict[str, Any]] = []
        if pending_days:
            commit_lock = threading.Lock()
            max_inflight = day_lanes * 2
            it = iter(pending_days)
            t_loop0 = time.monotonic()

            with ThreadPoolExecutor(max_workers=day_lanes) as ex_pool:
                inflight: dict[Any, str] = {}

                def _fill() -> None:
                    while len(inflight) < max_inflight:
                        nxt = next(it, None)
                        if nxt is None:
                            return
                        d_cur, req_cur, codes_cur = nxt
                        fut = ex_pool.submit(
                            invoke_cpp_panel_collector,
                            bin_dir,
                            d_cur,
                            req_cur,
                            codes_cur,
                            tmp_bin_dir,
                            prepared=True,
                            threads=threads_per_lane,
                            sql_workers=sql_workers,
                            identity_hash=science_ident,
                        )
                        inflight[fut] = d_cur

                _fill()
                while inflight:
                    done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                    for fut in done:
                        d_done = inflight.pop(fut)
                        pq_bytes, m_done = fut.result()
                        with commit_lock:
                            part.commit_day(d_done, pq_bytes, m_done["binary_sha256"])
                        del pq_bytes
                        new_metrics.append(m_done)
                        total_rows_acc += int(m_done["panel_rows"])
                        total_wakeup_acc += int(m_done["diagnostics"]["wakeup_rows"])
                        total_r_null_acc += int(m_done["diagnostics"]["r_null_dropped"])

                        if len(part.accepted) % 25 == 0 or len(part.accepted) == PANEL_DAYS:
                            if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
                                raise RuntimeError(f"运行期账户共享 SQL 工位漂移: {account_sql_limit()}")
                            mem = check_cgroup_zero_swap()
                            check_s3_and_ext4_capacity(store)
                            elapsed_loop = time.monotonic() - t_loop0
                            print(
                                json.dumps({
                                    "accepted_days": len(part.accepted),
                                    "new_days": len(new_metrics),
                                    "reused_days": reused_count,
                                    "elapsed_s": round(elapsed_loop, 2),
                                    "s3_bytes": part.total_bytes(),
                                    "memory_peak_mb": round(mem["peak"] / (1024 * 1024), 1),
                                    "swap": mem["swap_current"],
                                    "account_sql_limit": account_sql_limit(),
                                }),
                                flush=True,
                            )
                        if len(new_metrics) >= 30:
                            proj_bytes = int(part.total_bytes() * PANEL_DAYS / len(part.accepted) + 4_000_000)
                            if proj_bytes >= PANEL_MAX_BYTES:
                                raise RuntimeError(f"运行期容量外推越过 {PANEL_MAX_BYTES} 字节: {proj_bytes}")
                    _fill()

        full_scan_wall_s = time.monotonic() - t_scan_all
        ledger_receipt = part.seal(work_dir, git_revision, repo_root)
        mem_final = check_cgroup_zero_swap()
        cap_after = check_s3_and_ext4_capacity(store)

    finally:
        for leftover in tmp_bin_dir.glob("*.bin"):
            leftover.unlink(missing_ok=True)

    limit_after = account_sql_limit()
    if limit_after != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"结束后账户共享 SQL 工位不为 2: {limit_after}")

    all_tel_metrics = [*pilot_doc.get("probe_days", []), *new_metrics]
    tel_summary = _aggregate_telemetry(all_tel_metrics)
    if tel_summary["max_rows"] > 1_000_000 or tel_summary["max_bytes"] > (64 << 20):
        raise RuntimeError(f"实测 telemetry 超出 Doris 页预算: {tel_summary}")

    summary = {
        "schema": "t0fp.wave1.panel_speed_and_ledger.v2",
        "git_revision": git_revision,
        "science_identity": science_ident,
        "market": "XSHG",
        "boards": ["60", "688"],
        "storage_codec": "lossless_f32_zstd3",
        "max_roundtrip_abs_diff": 0.0,
        "l1_source": "wenjie_signed_xshg_ref_cache_zero_doris_sql",
        "collector_binary_sha256": exe_sha,
        "prepared_mysql_binary_sha256": prep_sha,
        "max_date": DEV_MAX_DATE,
        "development_days": PANEL_DAYS,
        "accepted_days": len(part.accepted),
        "reused_days": reused_count,
        "newly_scanned_days": len(new_metrics),
        "total_panel_rows": total_rows_acc,
        "new_scan_wakeup_rows": total_wakeup_acc,
        "new_scan_r_null_dropped": total_r_null_acc,
        "full_scan_wall_seconds": full_scan_wall_s,
        "speed_gate_ceiling_seconds": SPEED_GATE_CEILING_S,
        "max_allowed_s3_bytes": PANEL_MAX_BYTES,
        "physical_gate_basis": dict(PHYSICAL_GATE_BASIS),
        "day_lanes": day_lanes,
        "sql_workers_per_lane": sql_workers,
        "threads_per_lane": threads_per_lane,
        "configured_sql_slots_during_scan": FIXED_ACCOUNT_SQL_LIMIT,
        "account_sql_limit_before": limit_before,
        "account_sql_limit": limit_after,
        "telemetry_summary": tel_summary,
        "swap_bytes": mem_final["swap_current"],
        "memory_peak_bytes": mem_final["peak"],
        "pilot_speed_gate": pilot_doc["speed_gate"],
        "probe_days": pilot_doc["probe_days"],
        "ledger": ledger_receipt,
        "capacity_before": cap_before,
        "capacity_after": cap_after,
    }
    assert_zero_security_codes(summary)
    return summary
