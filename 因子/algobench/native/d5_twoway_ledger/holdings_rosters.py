"""In-place opening 09:31 roster reconstruction & hash verification on wangly.

Reads ONLY wangly's own signed S3 minute archive (rq1m-full-20261031-r01) and
wangly's read-only signed projection/<day>.bin (for limit_down & limit_up) +
codes.txt / calendar.txt. Verifies all 308 local_order_sha256 and 308
prewarm_identity digests, isolates any mismatched day without blocking D4b,
and emits HROS0001 binary panel-ID rosters + strictly non-security verification
receipts (zero stock codes exported).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
from pathlib import Path
import struct
import sys
import threading

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

MINUTE_PREFIX = "outputs/sirui/imported/wenjie/rqdata-1m/rq1m-full-20261031-r01/"
EXPECTED_TRANSFER_MANIFEST_SHA256 = (
    "1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f"
)
EXPECTED_MINUTE_MANIFEST_SHA256 = (
    "213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed"
)
PROJECTION_NUM_FIELDS = 52
FIELD_LIMIT_UP = 4
FIELD_LIMIT_DOWN = 5
FIRST_MINUTE_NS_OFFSET = 571 * 60 * 1_000_000_000


def require(ok: bool, msg: str) -> None:
    if not ok:
        raise ValueError(msg)


def read_projection_bands(
    projection_dir: Path, day: str, codes: list[str]
) -> dict[str, tuple[float, float]]:
    """Read raw T-day (limit_down, limit_up) from signed projection/<day>.bin."""
    raw = (projection_dir / f"{day}.bin").read_bytes()
    hdr_fmt = "<10sII7d"
    hdr_size = struct.calcsize(hdr_fmt)
    require(len(raw) >= hdr_size, f"Truncated projection header for {day}")
    raw_date, nrows, nfields, *_tail = struct.unpack_from(hdr_fmt, raw, 0)
    require(
        raw_date.decode("ascii") == day and nfields == PROJECTION_NUM_FIELDS,
        f"Projection header mismatch for {day}",
    )
    obs_bytes = nrows * 4
    rows_bytes = nrows * PROJECTION_NUM_FIELDS * 8
    require(
        len(raw) == hdr_size + obs_bytes + rows_bytes,
        f"Projection byte size mismatch for {day}",
    )
    observed = np.frombuffer(raw, dtype="<u4", count=nrows, offset=hdr_size)
    mat = np.frombuffer(
        raw, dtype="<f8", count=nrows * PROJECTION_NUM_FIELDS, offset=hdr_size + obs_bytes
    ).reshape((nrows, PROJECTION_NUM_FIELDS))
    limit_up = mat[:, FIELD_LIMIT_UP]
    limit_down = mat[:, FIELD_LIMIT_DOWN]
    bands: dict[str, tuple[float, float]] = {}
    for k in range(nrows):
        lo = float(limit_down[k])
        hi = float(limit_up[k])
        if math.isfinite(lo) and math.isfinite(hi) and lo > 0.0 and hi > 0.0:
            bands[codes[int(observed[k])]] = (lo, hi)
    return bands


def parse_first_minute_parquet(payload: bytes, day: str) -> list[tuple[str, float, float, float, float]]:
    """Extract 09:31 (row 0, 240, 480, ...) records from one XSHE minute shard."""
    tbl = pq.read_table(
        pa.BufferReader(payload),
        columns=["rq_code", "timestamp", "total_turnover", "open", "close", "volume"],
    )
    nrows = tbl.num_rows
    require(nrows % 240 == 0, f"Incomplete 240-min grid on {day}: {nrows}")
    if nrows == 0:
        return []
    expected_ts = int(np.datetime64(day, "ns").astype(np.int64)) + FIRST_MINUTE_NS_OFFSET
    idx = np.arange(0, nrows, 240, dtype=np.int64)
    sub = tbl.take(idx)
    rq_codes = sub["rq_code"].to_pylist()
    ts_ns = sub["timestamp"].to_numpy().astype("datetime64[ns]").astype(np.int64)
    require(bool(np.all(ts_ns == expected_ts)), f"First-minute timestamp mismatch on {day}")
    turn_arr = sub["total_turnover"].to_numpy(zero_copy_only=False).astype(np.float64)
    open_arr = sub["open"].to_numpy(zero_copy_only=False).astype(np.float64)
    close_arr = sub["close"].to_numpy(zero_copy_only=False).astype(np.float64)
    vol_arr = sub["volume"].to_numpy(zero_copy_only=False).astype(np.float64)
    out: list[tuple[str, float, float, float, float]] = []
    for k, rc in enumerate(rq_codes):
        require(isinstance(rc, str) and len(rc) == 11 and rc.endswith(".XSHE"), f"Bad rq_code {rc}")
        code = rc[:6]
        t = float(turn_arr[k])
        op = float(open_arr[k])
        cl = float(close_arr[k])
        vl = float(vol_arr[k])
        out.append(
            (
                code,
                t if (math.isfinite(t) and t >= 0.0) else -1.0,
                op if math.isfinite(op) else -1.0,
                cl if math.isfinite(cl) else -1.0,
                vl if math.isfinite(vl) else -1.0,
            )
        )
    return out


def select_opening_day(
    target: str,
    window: list[str],
    cache: dict[str, list[tuple[str, float, float, float, float]]],
    day_bands: dict[str, tuple[float, float]],
) -> tuple[list[str], str, int, int]:
    """Exact replica of opening_intent/selection.hpp::select_from_cache."""
    require(
        len(window) >= 1 and window[-1] == target and window == sorted(set(window)),
        f"Invalid history window for {target}",
    )
    hist_sum: dict[str, float] = {}
    hist_cnt: dict[str, int] = {}
    for prev_day in window[:-1]:
        for code, turn, _op, _cl, _vl in cache[prev_day]:
            if turn >= 0.0:
                hist_sum[code] = hist_sum.get(code, 0.0) + turn
                hist_cnt[code] = hist_cnt.get(code, 0) + 1

    ratios: list[float] = []
    items: list[tuple[str, float, float]] = []
    available = 0
    for code, turn, op, cl, vl in cache[target]:
        if turn < 0.0:
            continue
        available += 1
        cnt = hist_cnt.get(code, 0)
        hsum = hist_sum.get(code, 0.0)
        if cnt < 10 or hsum <= 0.0:
            continue
        ratio = turn / (hsum / cnt)
        ratios.append(ratio)
        band = day_bands.get(code)
        if band is None:
            continue
        low = band[0]
        if op <= 0.0 or cl <= 0.0 or vl <= 0.0 or not (cl > low and low > 0.0):
            continue
        items.append((code, ratio, 1.0 - cl / op))

    if not ratios:
        require(len(window) - 1 < 10, f"No usable history with >=10 prior days on {target}")
        return [], sha256(b"").hexdigest(), available, 0

    ratios.sort()
    n = len(ratios)
    center = (ratios[(n - 1) // 2] + ratios[n // 2]) / 2.0
    require(center > 0.0, f"Zero turnover benchmark on {target}")

    ranked: list[tuple[float, str]] = []
    for code, ratio, drop in items:
        if ratio / center >= 2.0 and drop >= 0.01:
            ranked.append((-ratio / center * drop, code))
    ranked.sort()
    selected = [code for _score, code in ranked[:50]]
    packed = "".join(f"{code}\n" for code in selected).encode("ascii")
    return selected, sha256(packed).hexdigest(), available, len(ratios)


def write_hros_binary(
    out_path: Path,
    calendar: list[str],
    entries: list[tuple[bool, list[int], bool, list[int]]],
) -> str:
    """Write HROS0001 binary rosters consumed by d5-ledger --rosters."""
    require(len(calendar) == len(entries), "Calendar/entries length mismatch")
    buf = bytearray()
    buf.extend(b"HROS0001")
    buf.extend(struct.pack("<I", len(calendar)))
    for day, (lok, lids, pok, pids) in zip(calendar, entries, strict=True):
        require(len(day) == 10 and len(lids) <= 50 and len(pids) <= 50, f"Invalid HROS entry {day}")
        buf.extend(day.encode("ascii"))
        buf.extend(struct.pack("<BI", 1 if lok else 0, len(lids)))
        for pid in lids:
            buf.extend(struct.pack("<I", pid))
        buf.extend(struct.pack("<BI", 1 if pok else 0, len(pids)))
        for pid in pids:
            buf.extend(struct.pack("<I", pid))
    data = bytes(buf)
    out_path.write_bytes(data)
    return sha256(data).hexdigest()


def load_wangly_minutes(
    minute_days: list[str], workers: int, repo_root: Path
) -> tuple[dict[str, list[tuple[str, float, float, float, float]]], dict[str, object]]:
    """Fetch & verify all required XSHE first-minute bars from wangly S3."""
    scripts_dir = str(repo_root / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from storage_lifecycle_cli import NativeS3

    api = NativeS3("wangly")
    marker = json.loads(api.get(MINUTE_PREFIX + "_SUCCESS"))
    manifest_bytes = api.get(MINUTE_PREFIX + "TRANSFER_MANIFEST.json")
    manifest_sha = sha256(manifest_bytes).hexdigest()
    require(
        manifest_sha == marker["manifest_sha256"] == EXPECTED_TRANSFER_MANIFEST_SHA256,
        f"wangly rq1m TRANSFER_MANIFEST sha256 mismatch: {manifest_sha}",
    )
    objects = {r["path"]: r for r in json.loads(manifest_bytes)["files"]}
    require(
        objects["manifest.json"]["sha256"] == EXPECTED_MINUTE_MANIFEST_SHA256,
        "wangly rq1m manifest.json sha256 mismatch",
    )

    local_state = threading.local()

    def get_api():
        client = getattr(local_state, "api", None)
        if client is None:
            client = NativeS3("wangly")
            local_state.api = client
        return client

    def fetch_day(day: str) -> tuple[str, list[tuple[str, float, float, float, float]], int]:
        client = get_api()
        rows: list[tuple[str, float, float, float, float]] = []
        seen: set[str] = set()
        total_bytes = 0
        for bucket in range(12):
            rel = f"stocks/XSHE/{bucket:03d}/{day}.parquet"
            rec = objects.get(rel)
            require(rec is not None, f"Missing minute object {rel}")
            data = client.get(MINUTE_PREFIX + rel)
            require(
                data is not None
                and len(data) == rec["bytes"]
                and sha256(data).hexdigest() == rec["sha256"],
                f"Corrupt minute object {rel}",
            )
            total_bytes += len(data)
            for item in parse_first_minute_parquet(data, day):
                require(item[0] not in seen, f"Duplicate code on {day}")
                seen.add(item[0])
                rows.append(item)
        return day, rows, total_bytes

    cache: dict[str, list[tuple[str, float, float, float, float]]] = {}
    fetched_bytes = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for done, (day, rows, nbytes) in enumerate(pool.map(fetch_day, minute_days), 1):
            cache[day] = rows
            fetched_bytes += nbytes
            if done % 50 == 0 or done == len(minute_days):
                print(
                    f"holdings_rosters: loaded {done}/{len(minute_days)} minute days ({fetched_bytes/1e6:.1f} MB)",
                    flush=True,
                )
    meta = {
        "bucket": "wangly",
        "minute_prefix": MINUTE_PREFIX,
        "transfer_manifest_sha256": manifest_sha,
        "minute_manifest_sha256": EXPECTED_MINUTE_MANIFEST_SHA256,
        "minute_days_loaded": len(minute_days),
        "minute_objects_loaded": len(minute_days) * 12,
        "minute_bytes_loaded": fetched_bytes,
    }
    return cache, meta


def build_and_verify_rosters(
    work: Path,
    expected_path: Path,
    out_bin: Path,
    out_json: Path,
    workers: int,
    repo_root: Path,
) -> dict[str, object]:
    calendar = (work / "calendar.txt").read_text(encoding="ascii").split()
    codes = (work / "codes.txt").read_text(encoding="ascii").split()
    require(
        len(calendar) == 308 and calendar[0] == "2024-07-01" and calendar[-1] == "2025-09-30",
        "Dev 308 calendar contract violation",
    )
    code_to_id = {c: idx for idx, c in enumerate(codes)}
    expected = json.loads(expected_path.read_bytes())
    require(expected["calendar"] == calendar, "Expected rosters calendar mismatch")
    prewarm20 = expected["prewarm20_days"]
    require(
        len(prewarm20) == 20 and prewarm20 == sorted(set(prewarm20)) and prewarm20[-1] < calendar[0],
        "Invalid prewarm20_days",
    )

    all_days = prewarm20 + calendar
    require(all("2024-05-31" <= d <= "2025-09-30" for d in all_days), "Dev cutoff violation")
    cache, s3_meta = load_wangly_minutes(all_days, workers=workers, repo_root=repo_root)

    entries: list[tuple[bool, list[int], bool, list[int]]] = []
    local_matched = local_mismatched = prewarm_matched = prewarm_mismatched = 0
    local_unmapped_total = prewarm_unmapped_total = 0
    local_strata = {"no_signal_10": 0, "short_history_10": 0, "full_history_288": 0}
    mismatched_local_days: list[dict[str, object]] = []
    mismatched_prewarm_days: list[dict[str, object]] = []
    per_day_digest_rows: list[dict[str, object]] = []

    proj_dir = work / "projection"
    for idx, day in enumerate(calendar):
        bands = read_projection_bands(proj_dir, day, codes)
        local_win = calendar[max(0, idx - 20) : idx + 1]
        prewarm_win = all_days[idx : idx + 21]  # exactly 20 prior + target

        l_codes, l_hash, l_avail, l_hist = select_opening_day(day, local_win, cache, bands)
        p_codes, p_hash, _p_avail, p_hist = select_opening_day(day, prewarm_win, cache, bands)

        exp_d = expected["days"][day]
        l_unmapped = [c for c in l_codes if c not in code_to_id]
        p_unmapped = [c for c in p_codes if c not in code_to_id]
        local_unmapped_total += len(l_unmapped)
        prewarm_unmapped_total += len(p_unmapped)

        l_ok = (
            l_hash == exp_d["local_order_sha256"]
            and len(l_codes) == int(exp_d["local_intents"])
            and len(l_unmapped) == 0
        )
        p_ok = (
            p_hash == exp_d["prewarm_identity"]
            and len(p_codes) == int(exp_d["prewarm_intents"])
            and len(p_unmapped) == 0
        )

        if idx < 10:
            local_strata["no_signal_10"] += 1
        elif idx < 20:
            local_strata["short_history_10"] += 1
        else:
            local_strata["full_history_288"] += 1

        if l_ok:
            local_matched += 1
        else:
            local_mismatched += 1
            mismatched_local_days.append(
                {
                    "date": day,
                    "actual_sha256": l_hash,
                    "expected_sha256": exp_d["local_order_sha256"],
                    "actual_n": len(l_codes),
                    "expected_n": int(exp_d["local_intents"]),
                    "unmapped_n": len(l_unmapped),
                }
            )
        if p_ok:
            prewarm_matched += 1
        else:
            prewarm_mismatched += 1
            mismatched_prewarm_days.append(
                {
                    "date": day,
                    "actual_sha256": p_hash,
                    "expected_sha256": exp_d["prewarm_identity"],
                    "actual_n": len(p_codes),
                    "expected_n": int(exp_d["prewarm_intents"]),
                    "unmapped_n": len(p_unmapped),
                }
            )

        l_ids = [code_to_id[c] for c in l_codes] if l_ok else []
        p_ids = [code_to_id[c] for c in p_codes] if p_ok else []
        entries.append((l_ok, l_ids, p_ok, p_ids))
        per_day_digest_rows.append(
            {
                "date": day,
                "available_0931": l_avail,
                "bands_count": len(bands),
                "local_hist_n": l_hist,
                "local_n": len(l_codes),
                "local_ok": l_ok,
                "local_sha256": l_hash,
                "prewarm_hist_n": p_hist,
                "prewarm_n": len(p_codes),
                "prewarm_ok": p_ok,
                "prewarm_sha256": p_hash,
            }
        )

    bin_sha = write_hros_binary(out_bin, calendar, entries)
    receipt = {
        "schema": "holdings_roster_verify_v1",
        "s3": s3_meta,
        "rosters_bin_sha256": bin_sha,
        "calendar_days": len(calendar),
        "panel_sz_codes": len(codes),
        "local": {
            "matched_days": local_matched,
            "mismatched_days": local_mismatched,
            "unmapped_panel_total": local_unmapped_total,
            "strata_days": local_strata,
            "isolated_days": mismatched_local_days,
        },
        "prewarm20": {
            "prewarm_days": prewarm20,
            "matched_days": prewarm_matched,
            "mismatched_days": prewarm_mismatched,
            "unmapped_panel_total": prewarm_unmapped_total,
            "isolated_days": mismatched_prewarm_days,
        },
        "day_digests": per_day_digest_rows,
    }
    out_json.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "local_matched": local_matched,
                "local_mismatched": local_mismatched,
                "prewarm_matched": prewarm_matched,
                "prewarm_mismatched": prewarm_mismatched,
                "rosters_bin_sha256": bin_sha,
            }
        ),
        flush=True,
    )
    return receipt


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("expected_json", type=Path)
    p.add_argument("out_bin", type=Path)
    p.add_argument("out_json", type=Path)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[4])
    args = p.parse_args()
    require(1 <= args.workers <= 8, "workers must be 1..8")
    build_and_verify_rosters(
        args.work, args.expected_json, args.out_bin, args.out_json, args.workers, args.repo_root
    )


if __name__ == "__main__":
    main()
