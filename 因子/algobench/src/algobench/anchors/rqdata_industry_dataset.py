"""带下载窗口、额度和日级恢复记录的申万一级分类。"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import importlib.metadata
import io
import json
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import pandas as pd

from .rqdata_fetch import _atomic_write_parquet, _load_rqdata_client, _sha256_file, to_rq_code
from .rqdata_minute_dataset import assert_download_window, canonical_hash, quota_remaining, QuotaWait
from ..durable_control import durable_json
from ..formal_sse_calibration_records import cleaned


class IndustryRequestFailed(RuntimeError):
    def __init__(self, error_type):
        self.provider_error_type = error_type
        super().__init__("RQData industry request failed: " + error_type)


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
                        signal_sha256: str, is_trading_day, client=None, version=None) -> dict:
    now = lambda: datetime.now(ZoneInfo("Asia/Shanghai"))
    window = lambda: assert_download_window(now(), is_trading_day=is_trading_day)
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
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            client = client if client is not None else _load_rqdata_client()
    except Exception as exc:
        raise RuntimeError("RQData initialization failed: " + type(exc).__name__) from None
    manifest["rqdatac_version"] = version or importlib.metadata.version("rqdatac")
    manifest["revision"] = revision
    latest = None
    latest_date = now().date().isoformat()

    def request(codes, date):
        window()
        before = dict(client.user.get_quota())
        if quota_remaining(before) < max(65536, len(codes) * 512):
            raise QuotaWait("industry batch exceeds remaining quota")
        started = now().isoformat()
        cpu, wall = time.process_time(), time.perf_counter()
        event = dict(method="shenwan_instrument_industry", parameters=dict(order_book_ids_file="codes.json",
            order_book_ids_sha256=canonical_hash(codes), order_book_ids_count=len(codes),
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
            durable_json(manifest_path, cleaned(manifest))

    completed = {row["date"] for row in manifest["files"]}
    for day in dates:
        if day in completed:
            continue
        codes = sorted({to_rq_code(c) for c in panel.loc[panel["date"].eq(day), "code"]})
        historical_error = None
        try:
            raw = request(all_codes, day)
        except QuotaWait:
            raise
        except Exception as exc:
            historical_error = getattr(exc, "provider_error_type", type(exc).__name__)
            raw = None
        frame = normalize_industry(raw, codes=all_codes, day=day, classification_date=day, mode="historical")
        frame = frame.loc[frame["code"].isin([c.split(".")[0] for c in codes])].reset_index(drop=True)
        missing = frame["industry"].isna()
        if missing.any():
            if latest is None:
                raw_latest = request(all_codes, latest_date)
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
    durable_json(manifest_path, cleaned(manifest))
    return manifest
