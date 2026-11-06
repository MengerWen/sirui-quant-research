"""Signed batch 4 sources and bounded, single-day snapshot acquisition."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import time

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from algobench.artifact_io import ObjectPublication, sha256
from algobench.anchors.rqdata_minute_dataset import canonical_hash
from algobench.factor_candidates_batch1a import lifecycle_grid
from algobench.factor_candidates_gap import normalized_snapshots
from check_factor_candidates_batch4 import WenjieSource, roll_selection
from factor_candidates_batch3a import COLUMNS, auction_valid, bbo, canonical_page
import factor_candidates_batch4 as math4
from snapshot.external_snapshot import external_gateway
from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan
from sirui_trading_window import BEIJING

REPO = Path(__file__).resolve().parents[1]
REVIEWS = REPO / "research/factor-candidates/reviews"
COPY_RECEIPT = REVIEWS / "2026-11-06-batch1b-acceptance-r2.json"
COPY_ROOT = Path("/home/wenjie/hdd-store/scratch/sirui/factor-candidates/round18-a")
TRANSFER_RECEIPT = COPY_ROOT / "batch1b-transfer-receipt-143-r04.json"
TRANSFER_RECEIPT_SHA = "df858debf8a06086fe4c089330154d20b1f621cc37356269a84db1d2c18da5db"
CLOCK_SHA = "38de3ac2d808c9f6dd09c57cef91168545f99a4fb1a006758203719aa1bddae5"
CALENDAR_RECEIPT = REVIEWS / "2026-11-02-round7-checks.json"
CALENDAR_SHA = "0c589f6cd9036f9d3f82389520f4ba5867366ebfbe28c0776ff118ca4b235066"
RULESET_REVIEW = "2026-11-02-batch1c-ruleset06-acceptance.json"
INSTABILITY_REVIEW = "2026-11-05-batch3a-acceptance-r3.json"
B_COPY_RECEIPT = REVIEWS / "2026-11-06-round18-integration.json"
SUSPENSIONS = Path("/home/wenjie/hdd-store/outputs/sirui/published/factor-candidates-reference/fc-round8-suspensions-20261102-r01")
SUSPENSION_SHA = "7e9e0a60a8643ac8d84010d18ae5154446edaf732d1dfc7b0ffec8bfa8a738c4"
MINUTE_COLUMNS = ["rq_code", "timestamp", "open", "close", "volume"]
SNAPSHOT_COLUMNS = (*COLUMNS, "capture_received_utc_us", "source_receive_time")
FORMAL_FIRST, LAST = "2024-01-02", "2026-10-30"
WARMUP_FIRST = "2023-08-31"
MIB = 1 << 20


def copy_inventory(receipt):
    request = receipt["projection"]["signed_request"]
    rows = request["copy_files"]
    if len(rows) != request["copy_file_count"] or len({(r["path"], r["sha256"]) for r in rows}) != len(rows):
        raise ValueError("copy inventory count or uniqueness differs")
    if len([r for r in rows if r["kind"] == "signed_pool_input"]) != 39:
        raise ValueError("signed monthly PIT inventory must cover 39 months")
    if any(r["bytes"] <= 0 or len(r["sha256"]) != 64 for r in rows):
        raise ValueError("invalid size or digest in signed copy inventory")
    return rows, request["references"]


def bind_transfer(rows, receipt):
    """Bind original source paths and SHA to the attested wenjie destinations."""
    if not receipt["complete"] or not receipt["native_sha_verified"]:
        raise ValueError("round 18 transfer receipt is incomplete")
    received = {}
    for row in receipt["files"]:
        if row["kind"] == "factor_projection":
            continue
        key = row["source_path"], row["source_sha256"]
        target = Path(row["target"])
        if (key in received or target.parent != COPY_ROOT
                or row["sha256"] != row["source_sha256"] or not row["native_sha_verified"]):
            raise ValueError("invalid or duplicate native original in transfer receipt")
        received[key] = row
    expected = {(row["path"], row["sha256"]) for row in rows}
    if len(expected) != len(rows) or expected != set(received):
        raise ValueError("transfer source-path and SHA coverage differs from the signed request")
    if len({row["target"] for row in received.values()}) != len(rows):
        raise ValueError("native destinations repeat")
    bound = []
    for row in rows:
        actual = received[row["path"], row["sha256"]]
        if actual["bytes"] != row["bytes"] or actual["kind"] != row["kind"]:
            raise ValueError("received copy size or source role differs")
        bound.append(dict(row, target=actual["target"]))
    return bound


def stage(row, local):
    source = Path(row["target"])
    publisher = ObjectPublication.for_path(source)
    publisher.stage_verified(source, local, expected_sha256=row["sha256"], maximum_bytes=row["bytes"])
    if local.stat().st_size != row["bytes"]:
        raise ValueError(f"signed size differs: {source}")


def signed_panel_columns(path):
    return pq.read_schema(path).names


class Inputs:
    """Only round18-a copies and originals that were signed on wenjie."""
    def __init__(self, hot):
        self.hot = Path(hot)
        expected, self.reference = copy_inventory(json.loads(COPY_RECEIPT.read_bytes()))
        publisher = ObjectPublication.for_path(TRANSFER_RECEIPT)
        receipt, digest = publisher.read_json(TRANSFER_RECEIPT, with_sha256=True)
        if digest != TRANSFER_RECEIPT_SHA:
            raise ValueError("signed round 18 native transfer receipt differs")
        self.inventory = bind_transfer(expected, receipt)

    def reference_inputs(self):
        root = Path(self.reference["source"])
        if not root.is_relative_to(Path("/home/wenjie/hdd-store/outputs/sirui/published")):
            raise ValueError("reference is not a wenjie original")
        pub = ObjectPublication.for_path(root)
        manifest, digest = pub.read_json(root / "manifest.json", with_sha256=True)
        if digest != self.reference["manifest_sha256"] or not manifest["complete"]:
            raise ValueError("signed PIT reference manifest differs")
        local = self.hot / "reference"
        local.mkdir(exist_ok=True)
        files = {r["path"]: r for r in manifest["files"]}
        files["manifest.json"] = dict(path="manifest.json", sha256=digest,
                                     bytes=pub.object_size(root / "manifest.json"))
        files["calendar.json"] = dict(path="calendar.json", sha256=manifest["calendar_sha256"],
                                     bytes=pub.object_size(root / "calendar.json"))
        for row in files.values():
            relative = Path(row["path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("invalid reference relative path")
            target = local / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if target.stat().st_size != row["bytes"] or sha256(target) != row["sha256"]:
                    raise ValueError(f"existing reference differs: {target}")
            else:
                stage(dict(row, target=str(root / relative)), target)
        calendar = local / "calendar.json"
        dates = json.loads(calendar.read_bytes())["dates"]
        public = json.loads(CALENDAR_RECEIPT.read_bytes())["B3"]["calendar"]
        if (canonical_hash(public) != CALENDAR_SHA or not dates
                or dates != [d for d in public if dates[0] <= d <= dates[-1]]):
            raise ValueError("signed public calendar differs")
        return local, public

    def inspect_copies(self, batch):
        """Read every native copy through the signed SHA before admitting a run."""
        monthly, rules, market_parts, panels = [], [], {}, []
        for row in self.inventory:
            with TemporaryDirectory(prefix="copy-", dir=self.hot) as name:
                local = Path(name) / "input.parquet"
                stage(row, local)
                if row["kind"] == "signed_pool_input":
                    monthly.append(pd.read_parquet(local))
                    continue
                names = signed_panel_columns(local)
                market = row["review"]
                if "date" not in names:
                    raise ValueError(f"signed panel lacks date: {row['path']}")
                daily = [c for c in names if c.endswith("__shared_market")]
                if batch == "4a" and daily:
                    market_parts.setdefault(market, []).append(pd.read_parquet(local, columns=["date", *daily]))
                if batch == "4c":
                    categoricals = [c for c in names if c.startswith("fc__regime_ruleset_001_06__")]
                    if market == RULESET_REVIEW and categoricals:
                        if len(categoricals) != 1:
                            raise ValueError("one RULESET-06 category per panel expected")
                        rules.append(pd.read_parquet(local, columns=["date", "code", *categoricals])
                                     .rename(columns={categoricals[0]: "ruleset"}))
                    if "code" in names:
                        panels.append(dict(row, columns=[c for c in names if c.startswith("fc__")]))
        return (pd.concat(monthly, ignore_index=True),
                pd.concat(rules, ignore_index=True) if rules else None,
                market_parts, panels)


    def previous_instability(self):
        """Bind the six old stock panels transferred in session one's B."""
        receipt = json.loads(B_COPY_RECEIPT.read_bytes())
        parts = []
        for row in receipt["B"]["input_files"]:
            path = Path(row["path"])
            if path.suffix != ".parquet":
                continue
            if path.parent != COPY_ROOT:
                raise ValueError("old INSTABILITY panel is outside the B copies")
            with TemporaryDirectory(prefix="old-", dir=self.hot) as name:
                local = Path(name) / "old.parquet"
                stage(dict(row, target=str(path)), local)
                columns = [c for c in signed_panel_columns(local) if c.startswith("fc__auction_instability_001_")]
                rename = {c: "VAR-" + c.split("__")[1].upper().replace("_", "-") for c in columns}
                if set(rename.values()) != set(math4.INSTABILITY) or len(columns) != 5:
                    raise ValueError("old INSTABILITY columns differ")
                parts.append(pd.read_parquet(local, columns=["date", "code", *columns]).rename(columns=rename))
        if len(parts) != 6:
            raise ValueError("the six old INSTABILITY panels are required")
        return pd.concat(parts, ignore_index=True)

    def suspensions(self):
        from fetch_factor_candidates_round8_suspensions import validate_states
        pub = ObjectPublication.for_path(SUSPENSIONS)
        manifest, digest = pub.read_json(SUSPENSIONS / "manifest.json", with_sha256=True)
        if digest != SUSPENSION_SHA or not manifest["complete"]:
            raise ValueError("wenjie signed suspension source differs")
        parts = []
        for row in manifest["files"]:
            with TemporaryDirectory(prefix="suspensions-", dir=self.hot) as name:
                local = Path(name) / "states.parquet"
                stage(dict(row, target=str(SUSPENSIONS / row["path"])), local)
                frame = pd.read_parquet(local, columns=["rq_code", "date", "is_suspended"])
                parts.append(frame.assign(code=frame.rq_code.str[:6])[["date", "code", "is_suspended"]])
        scope = dict(calendar=manifest["calendar"], instruments=manifest["instruments"])
        return validate_states(pd.concat(parts, ignore_index=True), scope, manifest["codes"])


def attach_market(frame):
    f = frame.copy()
    code = f["code"].astype("string")
    f["market"] = np.select([code.str.startswith(("00", "30")).to_numpy(bool),
                             code.str.startswith(("60", "68")).to_numpy(bool)], ["szse", "sse"], default="")
    if f["market"].eq("").any():
        raise ValueError("unexpected stock outside the two-exchange A-share pool")
    return f


def signed_pool(raw, days):
    if raw.duplicated(math4.KEYS).any() or sorted(raw["date"].unique()) != days:
        raise ValueError("monthly copy keys or source calendar differ")
    grid = lifecycle_grid(raw, days)
    pool = attach_market(grid.loc[grid.pool].copy())
    formal = pool["date"].ge(FORMAL_FIRST)
    if len(days) != 764 or pool.loc[formal, "date"].nunique() != 683 or formal.sum() != 3517578:
        raise ValueError("source or formal PIT universe differs from the frozen contract")
    return pool


def validate_daily_keys(values, pool, name):
    if values is None:
        raise ValueError(f"{name} panels are not signed in the copy inventory")
    values = values.copy()
    values["date"] = pd.to_datetime(values["date"], format="ISO8601").dt.strftime("%Y-%m-%d")
    values["code"] = values["code"].astype(str).str.zfill(6)
    expected = pool.loc[pool["date"].ge(FORMAL_FIRST), math4.KEYS]
    comparison = expected.merge(values[math4.KEYS], how="outer", validate="one_to_one", indicator=True)
    if not comparison["_merge"].eq("both").all():
        raise ValueError(f"{name} stock-day keys differ from the signed PIT pool")
    return values


def minute_future_unchanged(raw, day, endpoints):
    cutoff = pd.Timestamp(f"{day} 09:35")
    changed = raw.copy()
    future = pd.to_datetime(changed["timestamp"], format="ISO8601").gt(cutoff)
    changed.loc[future, ["open", "close", "volume"]] = 12345.
    extra = raw.iloc[[-1]].copy()
    if not extra.empty:
        extra["timestamp"] = (cutoff + pd.Timedelta(minutes=1)).isoformat()
        extra[["open", "close", "volume"]] = 54321.
        changed = pd.concat([changed, extra], ignore_index=True)
    return math4.minute_endpoints(changed, day).equals(endpoints)


class Minutes:
    """Read each dated shard once per day and project only the signed endpoints."""
    def __init__(self, hot, days, *, futures):
        self.sources = {name: WenjieSource(name, hot) for name in (("full", "prior", "futures") if futures else ("full", "prior"))}
        full = self.sources["full"]
        self.index = {Path(r["path"]).stem: r["path"] for r in full.json("coverage_index.json")["files"]}
        if not set(days) <= self.index.keys():
            raise ValueError("minute coverage index lacks a formal day")
        self.dominant = self.information = self.contract_coverage = self.calendar = None
        if futures:
            extra = self.sources["futures"]
            self.dominant = full.json("dominant_contracts.json")
            self.information = extra.json("contract_information.json")
            self.contract_coverage = extra.frame("coverage.parquet")
            self.contract_coverage["date"] = pd.to_datetime(self.contract_coverage["date"]).dt.strftime("%Y-%m-%d")
            # Only the dominant contracts in the frozen scope enter roll selection.
            expiries = [self.information[self.dominant[s][d]]["last_trading_date"] for s in math4.SYMBOLS for d in days]
            self.calendar = math4.extend_calendar(extra.json("identity.json")["dates"], max(expiries))

    def stock(self, day, *, keep_raw=False):
        full, prior = self.sources["full"], self.sources["prior"]
        by_run = {src.root.name: src for src in (full, prior)}
        coverage = full.frame(self.index[day])
        shards = []
        selected = coverage.loc[coverage.status.isin(["returned", "prior"])]
        if selected[["run_id", "path", "rq_code"]].isna().any().any() or selected.rq_code.duplicated().any():
            raise ValueError(f"ambiguous signed stock minute coverage on {day}")
        for (run, relative), group in selected.groupby(["run_id", "path"]):
            frame = by_run[run].frame(relative, columns=MINUTE_COLUMNS, codes=group.rq_code.tolist())
            if not keep_raw:
                stamps = pd.to_datetime(frame.timestamp, format="ISO8601")
                frame = frame.loc[stamps.isin([pd.Timestamp(f"{day} 09:31"), pd.Timestamp(f"{day} 09:35")])]
            shards.append(frame)
        frame = pd.concat(shards, ignore_index=True) if shards else pd.DataFrame(columns=MINUTE_COLUMNS)
        return frame

    def futures_pairs(self, day, *, audit=False):
        full, extra = self.sources["full"], self.sources["futures"]
        indices = full.frame(f"indices/{day}.parquet", columns=MINUTE_COLUMNS)
        futures = full.frame(f"futures/{day}.parquet", columns=MINUTE_COLUMNS)
        supplementary = {}
        pairs, selected_ids, future_checks = {}, {}, []
        for symbol, spot in math4.SYMBOLS.items():
            dominant = self.dominant[symbol][day]
            selected, reason = roll_selection(day, dominant, self.information, self.calendar)
            if not selected:
                raise ValueError(f"unresolved frozen roll on {day}/{symbol}: {reason}")
            price = futures.loc[futures.rq_code.eq(selected)]
            if price.empty:
                matches = self.contract_coverage.loc[self.contract_coverage.date.eq(day)
                                                     & self.contract_coverage.rq_code.eq(selected)]
                if len(matches) > 1:
                    raise ValueError(f"ambiguous same-contract supplement for {day}/{selected}")
                if len(matches) == 1 and pd.notna(matches.iloc[0].price_path):
                    path = matches.iloc[0].price_path
                    if path not in supplementary:
                        supplementary[path] = extra.frame(path, columns=MINUTE_COLUMNS)
                    price = supplementary[path].loc[supplementary[path].rq_code.eq(selected)]
            cash = indices.loc[indices.rq_code.eq(spot)]
            contract_end = math4.minute_endpoints(price, day).set_index("rq_code").reindex([selected]).iloc[0]
            index_end = math4.minute_endpoints(cash, day).set_index("rq_code").reindex([spot]).iloc[0]
            remaining = (pd.Timestamp(self.information[selected]["last_trading_date"]) - pd.Timestamp(day)).days
            pairs[symbol] = (contract_end.open_0931, contract_end.close_0935, index_end.open_0931,
                             index_end.close_0935, remaining)
            selected_ids[symbol] = selected
            if audit:
                for raw in (price, cash):
                    original = math4.minute_endpoints(raw, day)
                    future_checks.append(minute_future_unchanged(raw, day, original))
        return pairs, selected_ids, bool(all(future_checks))

    def used(self):
        return sorted((row for src in self.sources.values() for row in src.used.values()),
                      key=lambda row: row["path"])


def clock_document():
    # The accepted R15 receipt embeds the exact published clock document.
    # Session one's B-clock-map.json is the older map and cannot substitute.
    clock = json.loads((REVIEWS / INSTABILITY_REVIEW).read_bytes())["clock"]
    raw = (json.dumps(clock["proof"], ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if (hashlib.sha256(raw).hexdigest() != CLOCK_SHA
            or clock["receipt"]["sha256"] != CLOCK_SHA or clock["receipt"]["bytes"] != len(raw)):
        raise ValueError("signed R15 snapshot clock map differs")
    data = clock["proof"]
    if not data.get("complete") or not data.get("base_rules") or not isinstance(data.get("by_date"), dict):
        raise ValueError("signed R15 snapshot clock map is incomplete")
    return data


def zoned_source_utc(source, day):
    zone = r"(?:Z|[+-][0-9]{2}:?[0-9]{2})$"
    stamped = source.where(source.str.contains(zone, na=False))
    try:
        return pd.to_datetime(stamped, format="ISO8601", utc=True, errors="coerce")
    except ImportError as error:
        if str(error) != "Can't determine version for tzdata":
            raise
    # Signed Pandas builds without tzdata metadata can still decode fixed offsets.
    parts = stamped.str.extract(r"([+-])([0-9]{2}):?([0-9]{2})$")
    hours, minutes = (pd.to_numeric(parts[i], errors="coerce") for i in (1, 2))
    valid = stamped.str.endswith("Z", na=False) | (hours.lt(24) & minutes.lt(60))
    offset = (hours * 60 + minutes).fillna(0).astype("int64")
    offset = offset.mask(parts[0].eq("-").fillna(False), -offset)
    wall = pd.to_datetime(stamped.where(valid).str.replace(zone, "", regex=True),
                          format="ISO8601", errors="coerce")
    center, span = pd.Timestamp(day), pd.Timedelta(days=2)
    wall = wall.where(wall.ge(center - span) & wall.lt(center + span))
    utc = wall - pd.to_timedelta(offset, unit="min")
    unit = np.datetime_data(utc.dtype)[0]
    return pd.Series(pd.to_datetime(utc.array.asi8, unit=unit, utc=True, errors="coerce"),
                     index=source.index)


def arrival_times(raw, day):
    """Use a same-day UTC capture stamp or an explicitly zoned source receipt."""
    capture = pd.to_numeric(raw["capture_received_utc_us"], errors="coerce")
    zone_offset = pd.Timedelta(BEIJING.utcoffset(None))
    max_capture = (pd.Timestamp.max - zone_offset).floor("s").value // 1_000
    # Pandas 2.3.3 rounds an uninitialized fraction for NaN epochs. Convert
    # finite placeholders first and restore the missing mask after conversion.
    representable = (capture.gt(0) & capture.le(max_capture)).fillna(False)
    utc = pd.to_datetime(capture.where(representable, 0), unit="us", utc=True,
                         errors="coerce").where(representable)
    source_utc = zoned_source_utc(raw["source_receive_time"].astype("string"), day)
    received = utc.fillna(source_utc)
    utc_naive = pd.Series(pd.to_datetime(received.array.asi8, unit=received.dtype.unit, errors="coerce"),
                          index=raw.index)
    # The study dates use UTC+08:00. Epoch conversion keeps the signed server
    # Pandas build from re-entering its optional time-zone data lookup.
    arrival = utc_naive + zone_offset
    same_day = arrival.ge(pd.Timestamp(day)) & arrival.lt(pd.Timestamp(day) + pd.Timedelta(days=1))
    return arrival.where(same_day & arrival.ge(raw["source_event_time"]))


def snapshot_intervals(day):
    windows = (("09:15:00", "09:25:00"),) if day < FORMAL_FIRST else (
        ("09:15:00", "09:30:00"), ("09:34:45", "09:35:00"))
    return tuple(DataTimeInterval(f"{day} {start}", f"{day} {end}") for start, end in windows)


def book_evidence(frame, cutoff):
    """The last valid event-time book in the allowed tail window, per stock."""
    valid, bid, ask, _, _ = bbo(frame)
    last = frame.loc[valid & bid & ask].groupby("code", sort=False).tail(1).set_index("code")
    result = last[["bid_price_1", "ask_price_1", "bid_qty_1", "ask_qty_1"]].copy()
    result.columns = ["bid", "ask", "bid_qty", "ask_qty"]
    result["book_age_seconds"] = (cutoff - last.source_event_time).dt.total_seconds()
    return result.to_dict("index")


def event_auction_evidence(canonical, start, end):
    times = canonical.source_event_time
    matches = canonical.loc[times.ge(start) & times.lt(end)
                            & np.isfinite(canonical.total_volume) & canonical.total_volume.gt(0)]
    disagreement = matches.groupby("code")[["open_price", "total_volume"]].nunique(dropna=False).gt(1).any(axis=1)
    prices = matches.groupby("code", sort=False).tail(1).set_index("code").open_price
    prices = prices.where(prices.gt(0) & np.isfinite(prices) & ~disagreement)
    return prices.to_dict(), set(disagreement.index[disagreement])


def snapshot_page(frame, day, *, keep_comparison=False):
    """Canonicalize each page once, then reduce its contiguous per-stock arrays."""
    start, end = pd.Timestamp(f"{day} 09:20"), pd.Timestamp(f"{day} 09:25")
    canonical = canonical_page(frame, day)
    valid = canonical.source_event_time.lt(end) & auction_valid(canonical) & np.isfinite(canonical.bid_price_1)
    pre = canonical.loc[valid]
    stamps = pre.source_event_time.to_numpy(dtype="datetime64[ns]").view("int64")
    prices = pre.bid_price_1.to_numpy(float)
    empty = np.array([], dtype=np.intp)
    groups = pre.groupby("code", sort=False).indices
    rows = []
    codes = canonical.code.unique()
    if day >= FORMAL_FIRST:
        cutoff = pd.Timestamp(f"{day} 09:35")
        opening_end = pd.Timestamp(f"{day} 09:30")
        tail_start = cutoff - pd.Timedelta(seconds=15)
        times = frame.source_event_time
        needed = frame.loc[(times.ge(end) & times.lt(opening_end)) | (times.ge(tail_start) & times.lt(cutoff))]
        unknown = needed.loc[needed.arrival_time.isna()].groupby("code").size()
        available = canonical_page(needed.loc[needed.arrival_time.lt(cutoff)], day)
        event = available.source_event_time
        actual = available.loc[event.ge(end) & event.lt(opening_end)
                               & np.isfinite(available.total_volume) & available.total_volume.gt(0)]
        if actual.groupby("code")[["open_price", "total_volume"]].nunique(dropna=False).gt(1).any().any():
            raise ValueError(f"inconsistent pre-continuous opening match state: {day}")
        actual = actual.groupby("code").tail(1).set_index("code").open_price
        recent = available.loc[event.ge(tail_start)]
        book_valid, bid, ask, _, _ = bbo(recent)
        one_sided = set(recent.loc[book_valid & (bid ^ ask), "code"])
        two_sided = recent.loc[book_valid & bid & ask].groupby("code").tail(1).set_index("code")
        midpoint = (two_sided.bid_price_1 + two_sided.ask_price_1) / 2
        recent_codes = set(recent.code)
        earlier = available.loc[event.lt(tail_start)]
        prior_valid, prior_bid, prior_ask, _, _ = bbo(earlier)
        stale = set(earlier.loc[prior_valid & prior_bid & prior_ask, "code"])
        if keep_comparison:
            attested = book_evidence(recent, cutoff)
            observed = book_evidence(canonical.loc[canonical.source_event_time.ge(tail_start)], cutoff)
            event_auction, ambiguous_auction = event_auction_evidence(canonical, end, opening_end)
    for code in codes:
        indices = groups.get(code, empty)
        row = math4.instability_arrays(stamps[indices], prices[indices], start.value, end.value,
                                       keep_path=keep_comparison)
        if day >= FORMAL_FIRST:
            if code in unknown:
                book, mid = "unknown_arrival", np.nan
            elif code in midpoint:
                book, mid = "valid", midpoint[code]
            elif code in one_sided:
                book, mid = "one_sided", np.nan
            elif code in recent_codes:
                book, mid = "invalid_book", np.nan
            elif code in stale:
                book, mid = "stale_observed_book", np.nan
            else:
                book, mid = "no_fresh_frame", np.nan
            row.update(auction=actual.get(code, np.nan), midpoint=mid, book_reason=book,
                       unknown_arrival_frames=int(unknown.get(code, 0)))
            if keep_comparison:
                proved = attested.get(code, {}) if book == "valid" else {}
                event = observed.get(code, {})
                for field in ("bid", "ask", "bid_qty", "ask_qty", "book_age_seconds"):
                    row[field] = proved.get(field, np.nan)
                    row["event_" + field] = event.get(field, np.nan)
                row["event_auction"] = event_auction.get(code, np.nan)
                row["event_auction_ambiguous"] = code in ambiguous_auction
        rows.append(dict(date=day, code=code, **row))
    return rows


def snapshot_day(day, codes, clocks, *, reducer=None):
    """One day, bounded code pages. Return only daily reductions and telemetry."""
    started, cpu = time.perf_counter(), time.process_time()
    clock_rules = dict(clocks["base_rules"])
    clock_rules.update(clocks["by_date"].get(day, {}))
    formal = day >= FORMAL_FIRST
    fields = SNAPSHOT_COLUMNS if formal else COLUMNS
    stats, chunks = [], []
    with external_gateway(day, fields, history=False, date_column="date", physical={}, clock_rules=clock_rules):
        plan = QueryPlan.for_research(day, codes, tables=("snapshot",), columns_by_table={"snapshot": fields},
                                     data_time_intervals_by_table={"snapshot": snapshot_intervals(day)})
        for block in plan.code_range_blocks():
            offset, width = 0, 128
            while offset < len(block):
                batch = block[offset:offset + width]
                spec = plan.code_range_spec("snapshot", batch)
                metrics = StreamMetrics()
                page_start = time.perf_counter()
                pieces = load_table_code_range(spec, arrow_threads=1, metrics=metrics)
                if not pieces:
                    stats.append(dict(**asdict(metrics), code_range=spec.code_range,
                                      seconds=time.perf_counter() - page_start, rows_normalized=0, split=False))
                    offset += len(batch)
                    continue
                raw = pd.concat(list(pieces.values()), ignore_index=True)
                normalized = normalized_snapshots(raw, clock_rules)
                if formal:
                    normalized["arrival_time"] = arrival_times(normalized, day)
                bytes_used = int(normalized.memory_usage(index=True, deep=True).sum())
                split = bytes_used > 512 * MIB or metrics.read_rows > 1_000_000
                stats.append(dict(**asdict(metrics), code_range=spec.code_range,
                                  seconds=time.perf_counter() - page_start, rows_normalized=len(normalized),
                                  decoded_bytes=bytes_used, split=split))
                if split:
                    if len(batch) == 1:
                        raise ValueError(f"single-stock snapshot page exceeds the admitted envelope: {day}/{batch[0]}")
                    width = len(batch) // 2
                    del pieces, raw, normalized
                    continue
                rows = snapshot_page(normalized, day)
                if reducer is not None:
                    reducer(day, normalized, rows)
                chunks.extend(rows)
                del pieces, raw, normalized
                offset += len(batch)
                width = max(1, min(512, width * 2,
                    int(800_000 * len(batch) / max(1, metrics.read_rows)),
                    int(48 * MIB * len(batch) / max(1, metrics.bytes_read)),
                    int(512 * MIB * len(batch) / max(1, bytes_used))))
    frame = pd.DataFrame(chunks).reindex(columns=[*math4.KEYS, *math4.PRIMITIVES])
    stats_summary = dict(date=day, pages=stats, wall_seconds=time.perf_counter() - started,
                         cpu_seconds=time.process_time() - cpu,
                         query_count=sum(p["query_count"] for p in stats),
                         read_rows=sum(p["read_rows"] for p in stats), bytes_read=sum(p["bytes_read"] for p in stats))
    return frame, stats_summary
