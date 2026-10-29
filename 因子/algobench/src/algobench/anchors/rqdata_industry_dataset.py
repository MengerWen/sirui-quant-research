"""带下载窗口、额度和日级恢复记录的申万一级分类。"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, time as clock_time
import importlib.metadata
import io
import json
from pathlib import Path
import socket
import time
import traceback
from zoneinfo import ZoneInfo

import pandas as pd

from .rqdata_fetch import _atomic_write_parquet, _load_rqdata_client, _sha256_file, to_rq_code
from .rqdata_minute_dataset import DownloadWindowClosed, canonical_hash, quota_remaining, QuotaWait
from ..durable_control import durable_json
from ..formal_sse_calibration_records import cleaned


class IndustryRequestFailed(RuntimeError):
    def __init__(self, error_type):
        self.provider_error_type = error_type
        super().__init__("RQData industry request failed: " + error_type)


def assert_industry_download_window(moment, *, is_trading_day):
    local = moment.astimezone(ZoneInfo("Asia/Shanghai"))
    if is_trading_day(local.date()) and clock_time(8, 50) <= local.time().replace(tzinfo=None) < clock_time(9, 35):
        raise DownloadWindowClosed("industry download protected window: " + local.isoformat())


class SocketBudget:
    """单进程共享的 socket 载荷字节预算；每次收发前预付，不积攒突发额度。"""
    def __init__(self, *, down=65536, up=16384, window=lambda: None, clock=time.monotonic, sleep=time.sleep):
        self.rates, self.window, self.clock, self.sleep = dict(recv=down, send=up), window, clock, sleep
        self.bytes = dict(recv=0, send=0)
        self.calls = dict(recv=0, send=0)
        self.wait_seconds = 0.
        self.started = clock()
        self.receive_buffers = []

    def reserve(self, direction, size):
        self.window()
        wait = size / self.rates[direction]
        self.sleep(wait)
        self.wait_seconds += wait
        self.window()

    def record(self, direction, size):
        self.bytes[direction] += size
        self.calls[direction] += 1

    def snapshot(self):
        return dict(receive_limit_Bps=self.rates["recv"], send_limit_Bps=self.rates["send"],
                    received_payload_bytes=self.bytes["recv"], sent_payload_bytes=self.bytes["send"],
                    receive_calls=self.calls["recv"], send_calls=self.calls["send"],
                    reserved_wait_seconds=self.wait_seconds, elapsed_seconds=self.clock()-self.started,
                    chunk_bytes=4096, requested_receive_buffer_bytes=4096,
                    actual_receive_buffer_bytes=sorted(set(self.receive_buffers)))


class PacedSocket:
    def __init__(self, sock, budget):
        self.sock, self.budget = sock, budget
        self._io_refs, self._closed = 0, False
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        if hasattr(socket, "TCP_WINDOW_CLAMP") and getattr(sock, "family", socket.AF_INET) in (socket.AF_INET, socket.AF_INET6):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_WINDOW_CLAMP, 8192)
        budget.receive_buffers.append(sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF))

    def __getattr__(self, name):
        return getattr(self.sock, name)

    def recv(self, size, flags=0):
        size = min(size, 4096)
        self.budget.reserve("recv", size)
        data = self.sock.recv(size, flags)
        self.budget.record("recv", len(data))
        return data

    def recv_into(self, buffer, nbytes=0, flags=0):
        size = min(nbytes or len(buffer), len(buffer), 4096)
        self.budget.reserve("recv", size)
        count = self.sock.recv_into(buffer, size, flags)
        self.budget.record("recv", count)
        return count

    def send(self, data, flags=0):
        part = memoryview(data)[:4096]
        self.budget.reserve("send", len(part))
        count = self.sock.send(part, flags)
        self.budget.record("send", count)
        return count

    def sendall(self, data, flags=0):
        data = memoryview(data)
        while data:
            sent = self.send(data, flags)
            if sent == 0:
                raise ConnectionError("socket closed while sending")
            data = data[sent:]

    def makefile(self, *args, **kwargs):
        return socket.socket.makefile(self, *args, **kwargs)

    def close(self):
        self._closed = True
        if self._io_refs == 0:
            self.sock.close()

    def _decref_socketios(self):
        if self._io_refs > 0:
            self._io_refs -= 1
        if self._closed:
            self.close()


def _load_paced_client(budget):
    import rqdatac.client as module
    from rqdatac.connection import Connection
    original = module._set_sock_factory
    def configure(proxy):
        original(proxy)
        factory = Connection.sock_factory
        def paced(*args, **kwargs):
            budget.window()
            return PacedSocket(factory(*args, **kwargs), budget)
        Connection.set_sock_factory(paced)
    module._set_sock_factory = configure
    try:
        return _load_rqdata_client()
    finally:
        module._set_sock_factory = original


def normalize_industry(raw, *, codes: list[str], day: str, classification_date: str,
                       mode: str) -> pd.DataFrame:
    keys = pd.DataFrame(dict(code=[c.split(".")[0] for c in codes])).assign(date=day)
    if raw is None or raw.empty:
        return keys.assign(industry=None, industry_name=None, classification_date=classification_date, mode="missing")
    frame = raw.reset_index()
    if not {"order_book_id", "index_code", "index_name"}.issubset(frame):
        raise ValueError("unexpected Shenwan level-one fields")
    frame["code"] = frame["order_book_id"].astype(str).str.split(".").str[0]
    if frame["code"].duplicated().any() or not set(frame["code"]).issubset(keys["code"]):
        raise ValueError("duplicate or unexpected industry securities")
    frame = frame.rename(columns={"index_code": "industry", "index_name": "industry_name"})
    for col in ("industry", "industry_name"):
        frame[col] = frame[col].map(lambda value: str(value) if pd.notna(value) and str(value) else None)
    result = keys.merge(frame[["code", "industry", "industry_name"]], on="code", how="left", validate="one_to_one")
    result["classification_date"], result["mode"] = classification_date, mode
    result.loc[result["industry"].isna(), "mode"] = "missing"
    return result


def download_industries(*, panel: pd.DataFrame, root: Path, revision: str,
                        signal_sha256: str, is_trading_day, client=None, version=None,
                        batch_size=256) -> dict:
    now = lambda: datetime.now(ZoneInfo("Asia/Shanghai"))
    if not 1 <= batch_size <= 256:
        raise ValueError("industry batch size must be between 1 and 256")
    window = lambda: assert_industry_download_window(now(), is_trading_day=is_trading_day)
    window()
    root.mkdir(parents=True, exist_ok=True)
    dates = sorted(panel["date"].unique())
    all_codes = sorted({to_rq_code(c) for c in panel["code"]})
    identity = dict(schema="rqdata-shenwan-level1-v1", signal_sha256=signal_sha256,
                    codes_sha256=canonical_hash(all_codes), dates_sha256=canonical_hash(dates))
    codes_path = root / "codes.json"
    if codes_path.exists() and json.loads(codes_path.read_text()) != all_codes:
        raise ValueError("industry security-list identity mismatch")
    if not codes_path.exists():
        durable_json(codes_path, all_codes)
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else dict(**identity, complete=False, files=[], requests=[])
    if any(manifest.get(k) != v for k, v in identity.items()):
        raise ValueError("industry dataset identity mismatch")
    for row in manifest["files"]:
        if _sha256_file(root / row["path"]) != row["sha256"]:
            raise ValueError("industry recovery shard checksum mismatch")
    if manifest["complete"]:
        return manifest
    budget = SocketBudget(window=window)
    live = client is None
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            client = client if client is not None else _load_paced_client(budget)
    except Exception as exc:
        sites = ">".join(f"{row.name}:{row.lineno}" for row in traceback.extract_tb(exc.__traceback__))
        raise RuntimeError("RQData initialization failed: " + type(exc).__name__ + " at " + sites) from None
    manifest["rqdatac_version"] = version or importlib.metadata.version("rqdatac")
    manifest["revision"] = revision
    manifest["batch_size"] = batch_size
    latest = None
    latest_date = now().date().isoformat()

    def request(codes, date, offset):
        window()
        before = dict(client.user.get_quota())
        if quota_remaining(before) < max(65536, len(codes) * 512):
            raise QuotaWait("industry batch exceeds remaining quota")
        started = now().isoformat()
        cpu, wall = time.process_time(), time.perf_counter()
        event = dict(method="shenwan_instrument_industry", parameters=dict(order_book_ids_file="codes.json",
            order_book_ids_sha256=canonical_hash(codes), order_book_ids_count=len(codes),
            order_book_ids_slice=[offset, offset+len(codes)],
            date=date, level=1, expect_df=True, market="cn"), started_at=started, before=before, revision=revision)
        try:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                raw = client.shenwan_instrument_industry(codes, date=date, level=1, expect_df=True, market="cn")
        except Exception as exc:
            event.update(status="failed", error_type=type(exc).__name__)
            raise IndustryRequestFailed(type(exc).__name__) from None
        else:
            event.update(status="complete", rows=0 if raw is None else len(raw))
            return raw
        finally:
            window()
            after = dict(client.user.get_quota())
            event.update(after=after, quota_bytes_delta=int(after["bytes_used"]) - int(before["bytes_used"]),
                         ended_at=now().isoformat(), wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu)
            manifest["requests"].append(event)
            manifest["network_control"] = budget.snapshot()
            if event.get("status") == "failed":
                durable_json(manifest_path, cleaned(manifest))

    def fetch_date(date, *, allow_failed_batches=False):
        frames, errors = [], []
        for offset in range(0, len(all_codes), batch_size):
            try:
                raw = request(all_codes[offset:offset+batch_size], date, offset)
                if raw is not None:
                    frames.append(raw)
            except IndustryRequestFailed as exc:
                if not allow_failed_batches:
                    raise
                errors.append(exc.provider_error_type)
        return (pd.concat(frames) if frames else None), ",".join(sorted(set(errors))) or None

    completed = {row["date"] for row in manifest["files"]}
    for day in dates:
        if day in completed:
            continue
        codes = sorted({to_rq_code(c) for c in panel.loc[panel["date"].eq(day), "code"]})
        historical_error = None
        raw, historical_error = fetch_date(day, allow_failed_batches=True)
        frame = normalize_industry(raw, codes=all_codes, day=day, classification_date=day, mode="historical")
        frame = frame.loc[frame["code"].isin([c.split(".")[0] for c in codes])].reset_index(drop=True)
        missing = frame["industry"].isna()
        if missing.any():
            if latest is None:
                raw_latest, _ = fetch_date(latest_date)
                latest = normalize_industry(raw_latest, codes=all_codes, day=latest_date,
                    classification_date=latest_date, mode="latest").set_index("code")
            for col in ("industry", "industry_name"):
                frame.loc[missing, col] = frame.loc[missing, "code"].map(latest[col])
            filled = missing & frame["industry"].notna()
            frame.loc[filled, "mode"] = "latest"
            frame.loc[filled, "classification_date"] = latest_date
        path = root / "days" / f"{day}.parquet"
        _atomic_write_parquet(frame, path, compression="zstd")
        pd.testing.assert_frame_equal(frame, pd.read_parquet(path))
        manifest["files"].append(dict(path=path.relative_to(root).as_posix(), date=day, rows=len(frame),
            bytes=path.stat().st_size, sha256=_sha256_file(path), historical_error=historical_error,
            mode_counts=frame["mode"].value_counts().to_dict()))
        durable_json(manifest_path, cleaned(manifest))
        print(json.dumps(dict(date=day, rows=len(frame), modes=frame["mode"].value_counts().to_dict())), flush=True)
    manifest["complete"] = True
    manifest["completed_at"] = now().isoformat()
    manifest["total_bytes"] = sum(row["bytes"] for row in manifest["files"])
    manifest["network_control"] = budget.snapshot()
    if live and not (budget.bytes["recv"] > 0 and budget.bytes["send"] > 0):
        raise RuntimeError("RQData industry socket pacing was not exercised")
    durable_json(manifest_path, cleaned(manifest))
    return manifest
