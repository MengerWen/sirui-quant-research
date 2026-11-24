"""Integer channel message positions reconstructed from SSE publication rows."""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import cached_property
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime
from .formal_text import normalized_text
from .formal_sse_clock_native import clock_build, order_support, stock_support

CLOCK = "sse-reconstructed-seq-v1"
EQUITY_CLOCK = "sse-reconstructed-seq-equity-v1"
EQUITY_PREFIXES = ("600", "601", "603", "605", "688", "689")
_CLOCK_ARRAYS = ("births", "residuals", "observed")
_DELTA_ENCODING = "positive_deltas_v1"
FIELDS = {
    "trade": ("seq", "channel_no", "code", "side", "bid_id", "ask_id", "data_time"),
    "order": ("seq", "channel_no", "code", "order_id", "data_time"),
    "cancel": ("seq", "channel_no", "code"),
}


def _encode_clock_deltas(arrays):
    encoded = {}
    for name, values in arrays.items():
        deltas = np.diff(values)
        encoded[name] = deltas.astype(np.min_scalar_type(int(deltas.max(initial=0))), copy=False)
        encoded[name + "_initial"] = values[:1]
    return encoded


def _read_clock_arrays(archive, encoding):
    if encoding is None:
        return [archive[name] for name in _CLOCK_ARRAYS]
    if encoding != _DELTA_ENCODING:
        raise ValueError("unsupported channel sequence array encoding")
    arrays = []
    for name in _CLOCK_ARRAYS:
        initial = archive[name + "_initial"]
        deltas = archive[name]
        if (initial.ndim != 1 or initial.size > 1 or initial.dtype != np.int64
                or deltas.ndim != 1 or deltas.dtype.kind != "u"
                or (deltas.size and (not initial.size or np.any(deltas > np.iinfo(np.int64).max)))):
            raise ValueError("invalid channel sequence delta layout")
        restored = np.empty(initial.size + deltas.size, dtype=np.int64)
        restored[:initial.size] = initial
        restored[initial.size:] = deltas
        np.cumsum(restored, out=restored)
        arrays.append(restored)
    return arrays


def load_equity_indices(root, days):
    """Require separately identified Q_equity caches for formal SSE inputs."""
    root=Path(root)
    return {day:{ch:ChannelSequenceIndex.load(root/f'equity-{day}-channel-{ch}.npz',expected_clock=EQUITY_CLOCK)
                 for ch in range(1,7)} for day in days}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def clock_code_version(source_file):
    source = hashlib.sha256(Path(source_file).read_bytes()).hexdigest()
    build = clock_build()
    return _digest({"source": source, "order_support": build[1]}) if build else source


def validate_equity_table_identity(frames, *, day, cutoff):
    """Check the common channel receipt before reusing adapted stock-day tables."""
    identities = [frame.attrs.get("sse_clock_identity", {}) for frame in frames]
    identity = identities[0]
    if (not isinstance(identity, dict) or identity.get("clock") != EQUITY_CLOCK
            or any(other != identity for other in identities[1:])):
        raise ValueError("formal SSE input requires one common Q_equity clock identity")
    empty = all(frame.empty for frame in frames)
    if identity.get("empty_source") is True:
        if not empty or identity.get("day") != day or identity.get("cutoff_exclusive") != cutoff:
            raise ValueError("empty SSE clock identity has a different date/cutoff or nonempty rows")
        return
    required = {"day", "channel_no", "arrays", "completeness", "input_sha256",
                "code_version", "content_sha256"}
    if not required.issubset(identity):
        raise ValueError("formal SSE clock identity is missing its source receipt")
    if identity["content_sha256"] != _digest({k: v for k, v in identity.items() if k != "content_sha256"}):
        raise ValueError("formal SSE clock identity checksum differs")
    if identity["day"] != day or identity["completeness"].get("cutoff_exclusive") != cutoff:
        raise ValueError("formal SSE clock identity has a different date or cutoff")
    for frame in frames:
        if frame.empty:
            continue
        if not frame.channel_no.eq(identity["channel_no"]).all():
            raise ValueError("formal SSE rows differ from the channel identity")
        timestamps = to_datetime(frame.data_time, errors="raise")
        if isinstance(timestamps.dtype, pd.DatetimeTZDtype):
            timestamps = timestamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
        if (timestamps.isna().any() or not timestamps.dt.normalize().eq(pd.Timestamp(day)).all()
                or timestamps.ge(pd.Timestamp(cutoff)).any()):
            raise ValueError("formal SSE adapted rows violate the identity date or exclusive cutoff")


@dataclass(frozen=True)
class ChannelSequenceIndex:
    day: str
    channel_no: int
    births: np.ndarray
    residuals: np.ndarray
    observed: np.ndarray
    completeness: dict
    input_sha256: str
    code_version: str
    descriptive_kappa: float | None = None
    clock: str = CLOCK

    def __post_init__(self):
        if self.clock not in (CLOCK, EQUITY_CLOCK):
            raise ValueError("unsupported reconstructed channel clock")
        for name in ("births", "residuals", "observed"):
            source = np.asarray(getattr(self, name))
            if source.ndim != 1 or (source.size and (
                    not np.issubdtype(source.dtype, np.integer)
                    or np.any(source > np.iinfo(np.int64).max))):
                raise ValueError(f"{name} must contain exact int64 integer positions")
            a = np.array(source, dtype=np.int64, copy=True)
            if np.any(a <= 0) or np.any(np.diff(a) <= 0):
                raise ValueError(f"{name} must be unique increasing positive integers")
            a.setflags(write=False)
            object.__setattr__(self, name, a)
        if not len(self.observed):
            raise ValueError("channel index requires observed source positions")
        for name in ("births", "residuals"):
            if not np.isin(getattr(self, name), self.observed, assume_unique=True).all():
                raise ValueError(f"{name} must belong to observed source positions")
        if np.intersect1d(self.births, self.residuals, assume_unique=True).size:
            raise ValueError("birth and residual source positions must be disjoint")
        if not self.input_sha256 or not self.code_version:
            raise ValueError("channel index requires input and scientific code identities")
        if self.descriptive_kappa is not None and (
                not np.isfinite(self.descriptive_kappa) or self.descriptive_kappa <= 0):
            raise ValueError("descriptive kappa must be positive and finite")

    def map_sequence(self, native):
        a = np.asarray(native)
        if (not np.issubdtype(a.dtype, np.integer) or np.any(a <= 0)
                or np.any(a > np.iinfo(np.int64).max)):
            raise ValueError("native sequence must contain positive integers")
        a = a.astype(np.int64, copy=False)
        base = np.searchsorted(self.observed, a, side="right") if self.clock == EQUITY_CLOCK else a
        if self.clock == EQUITY_CLOCK and (np.any(base == 0)
                or not np.array_equal(self.observed[base-1], a)):
            raise ValueError("equity sequence endpoint is not an observed source position")
        offset = (np.searchsorted(self.births, a, side="right")
                  - np.searchsorted(self.residuals, a, side="right"))
        positive = offset > 0
        if np.any(base[positive] > np.iinfo(np.int64).max - offset[positive]):
            raise ValueError("reconstructed sequence would overflow the int64 range")
        return base + offset

    @cached_property
    def _array_identities(self):
        # Constructor-owned sequence arrays are read-only for their lifetime.
        return {n: hashlib.sha256(getattr(self, n).tobytes()).hexdigest()
                for n in ("births", "residuals", "observed")}

    @property
    def identity(self):
        arrays = dict(self._array_identities)
        value = dict(clock=self.clock, day=self.day, channel_no=self.channel_no,
                     kappa_enabled=False, descriptive_kappa=self.descriptive_kappa,
                     input_sha256=self.input_sha256, code_version=self.code_version,
                     arrays=arrays, completeness=self.completeness)
        return dict(value, content_sha256=_digest(value))

    def save(self, path, *, compression_level=None, encode_deltas=False):
        path = Path(path)
        temporary = path.with_suffix(path.suffix + ".tmp")
        arrays = {name: getattr(self, name) for name in _CLOCK_ARRAYS}
        if encode_deltas:
            arrays = _encode_clock_deltas(arrays)
        if compression_level is None:
            with temporary.open("wb") as stream:
                np.savez_compressed(stream, **arrays)
        else:
            with ZipFile(temporary, "w", compression=ZIP_DEFLATED, compresslevel=compression_level) as archive:
                for name, values in arrays.items():
                    with archive.open(name + ".npy", "w", force_zip64=True) as stream:
                        np.lib.format.write_array(stream, values, allow_pickle=False)
        temporary.replace(path)
        manifest = dict(self.identity, payload_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        if encode_deltas:
            manifest["array_encoding"] = _DELTA_ENCODING
        path.with_suffix(path.suffix + ".json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path, *, expected_identity=None, expected_clock=CLOCK):
        path = Path(path)
        m = json.loads(path.with_suffix(path.suffix + ".json").read_text(encoding="utf-8"))
        if m.get("clock") != expected_clock or expected_clock not in (CLOCK, EQUITY_CLOCK) or m.get("kappa_enabled") is not False:
            raise ValueError("incompatible channel sequence cache")
        if hashlib.sha256(path.read_bytes()).hexdigest() != m["payload_sha256"]:
            raise ValueError("channel sequence payload hash mismatch")
        with np.load(path, allow_pickle=False) as a:
            births, residuals, observed = _read_clock_arrays(a, m.get("array_encoding"))
            result = cls(m["day"], m["channel_no"], births, residuals,
                         observed, m["completeness"], m["input_sha256"],
                         m["code_version"], m["descriptive_kappa"], m["clock"])
        if result.identity["content_sha256"] != m["content_sha256"]:
            raise ValueError("channel sequence identity mismatch")
        if expected_identity is not None and result.identity != expected_identity:
            raise ValueError("channel sequence input/code identity mismatch")
        return result


def _channel_code_projection(values):
    text=values.astype(str)
    if text.empty or text.isna().any():
        codes=text.str.split('.').str[0].str.zfill(6)
        return codes,codes.str.startswith(EQUITY_PREFIXES)
    positions,labels=pd.factorize(text,sort=False)
    normalized=pd.Series(labels,dtype=text.dtype).str.split('.').str[0].str.zfill(6)
    codes=pd.Series(normalized.to_numpy()[positions],index=values.index,dtype=normalized.dtype)
    return codes,normalized.str.startswith(EQUITY_PREFIXES).to_numpy()[positions]


def build_channel_index(trade, order, cancel, *, day, channel_no,
                        input_sha256=None, code_version=None, cutoff="09:35:00", clock=CLOCK, stock_code=None):
    """Build once from all securities of one channel, including pre-open context.

    Source timestamps establish the exclusive cutoff in every nonempty table.
    The native-gap clock retains positions absent from the three tables;
    Q_equity ranks only the observed stock messages.
    Active identity follows reconstruction: bid_id for B, ask_id for S; only an
    active trade before an order's published A produces a birth.
    """
    day = pd.Timestamp(day).strftime("%Y-%m-%d")
    if clock not in (CLOCK, EQUITY_CLOCK):
        raise ValueError("unsupported reconstructed channel clock")
    end = pd.Timestamp(f"{day} {cutoff}")
    start = pd.Timestamp(f"{day} 09:30:00")
    build = clock_build()
    if (build and input_sha256 and clock == EQUITY_CLOCK and isinstance(stock_code, str)
            and len(stock_code) == 6 and stock_code.isascii() and stock_code.isdecimal() and stock_code.startswith(EQUITY_PREFIXES)
            and all("channel_no" in frame and frame.channel_no.eq(channel_no).fillna(False).all() for frame in (trade,order,cancel))):
        stock = stock_support(build[0].stock_clock, (trade, order, cancel), stock_code, end.normalize(), start, end)
        if stock is not None:
            return _channel_result(day, channel_no, *stock, 1, True, end, input_sha256, code_version, clock)
    frames = {}
    hasher = hashlib.sha256()
    for name, source in (("trade", trade), ("order", order), ("cancel", cancel)):
        required = FIELDS[name]
        if not set(required).issubset(source.columns):
            raise ValueError(f"missing {name} channel fields: {set(required)-set(source.columns)}")
        if name == "cancel" and not source.empty and "data_time" not in source:
            raise ValueError("cancel timestamps are required to establish the exclusive cutoff")
        f = source.loc[source.channel_no.eq(channel_no), list(required) +
                       (["data_time"] if name == "cancel" and "data_time" in source else [])].copy()
        if "data_time" in f:
            ts = to_datetime(f.data_time, errors="raise")
            if isinstance(ts.dtype, pd.DatetimeTZDtype):
                ts = ts.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
            if ts.isna().any() or (ts.dt.normalize() != end.normalize()).any():
                raise ValueError("channel index requires one exchange date")
            f["data_time"] = ts
            f = f.loc[ts.lt(end)]
        f['code'],equity=_channel_code_projection(f.code)
        if clock == EQUITY_CLOCK:
            f = f.loc[equity].copy()
        for n in ("seq", "channel_no", "order_id", "bid_id", "ask_id"):
            if n in f:
                if f[n].dtype==np.dtype('int64'):
                    continue
                a = pd.to_numeric(f[n], errors="raise")
                if a.isna().any() or (a != a.astype(np.int64)).any():
                    raise ValueError(f"invalid integer {n}")
                f[n] = a.astype(np.int64)
        if "side" in f:
            f["side"] = normalized_text(f.side.fillna("").astype(str))
        if not f.seq.is_unique:
            f=f.drop_duplicates()
        f = f.sort_values("seq", kind="stable").reset_index(drop=True)
        if f.seq.duplicated().any():
            raise ValueError(f"conflicting {name} channel message position")
        if not input_sha256:
            hasher.update(name.encode())
            hasher.update(pd.util.hash_pandas_object(f, index=False).to_numpy().tobytes())
        frames[name] = f
    t, o, c = (frames[n] for n in ("trade", "order", "cancel"))
    observed = np.sort(np.concatenate([f.seq.to_numpy(np.int64) for f in frames.values()]))
    if not len(observed) or np.any(np.diff(observed) <= 0):
        raise ValueError("empty or conflicting channel message positions")
    # The archived left merge promotes missing add positions to binary64.
    # Preserve its comparison at positions outside the exact integer range.
    if build and observed[0] > 0 and observed[-1] <= 2**53:
        births, residuals, birth_window, residual_window = order_support(build[0], t, o, start)
    else:
        births, residuals, birth_window, residual_window = _pandas_order_support(t, o, start)
    codes = set().union(*(set(f.code) for f in frames.values()))
    window_native = sum(int(f.data_time.ge(start).sum()) for f in frames.values() if "data_time" in f)
    return _channel_result(day, channel_no, births, residuals, observed, window_native, birth_window,
                           residual_window, len(codes), "data_time" in c, end, input_sha256 or hasher.hexdigest(), code_version, clock)


def _channel_result(day, channel_no, births, residuals, observed, window_native, birth_window,
                    residual_window, security_count, cancel_window_known, end, input_sha256, code_version, clock):
    span = int(observed[-1] - observed[0] + 1)
    completeness = dict(observed_messages=len(observed), native_min=int(observed[0]),
                        native_max=int(observed[-1]), native_span=span,
                        observed_fraction=len(observed)/span, missing_positions=span-len(observed),
                        securities=security_count, births=len(births), residuals=len(residuals),
                        native_window_messages=window_native, births_window=birth_window,
                        residuals_window=residual_window,
                        reconstructed_window_messages=window_native+birth_window-residual_window,
                        cancel_window_known=cancel_window_known, cutoff_exclusive=str(end))
    if clock == EQUITY_CLOCK:
        completeness.pop("observed_fraction")
        completeness.update(completeness_applicable=False, securities_basis="all observed equity prefixes",
                            stock_messages=len(observed), birth_ratio=len(births)/len(observed))
    return ChannelSequenceIndex(day, int(channel_no), births, residuals, observed, completeness,
                                input_sha256, code_version or clock_code_version(__file__),
                                clock=clock)


def _pandas_order_support(t, o, start):
    active = t.loc[t.side.isin(["B", "S"])].copy()
    active["order_id"] = np.where(active.side.eq("B"), active.bid_id, active.ask_id)
    active = active.loc[active.order_id.gt(0)]
    first = active.drop_duplicates(["code", "order_id"], keep="first")
    if o.duplicated(["code", "order_id"]).any():
        raise ValueError("duplicate published order add identity")
    adds = o.drop_duplicates(["code", "order_id"], keep="first")
    first = first.merge(adds[["code", "order_id", "seq"]].rename(columns={"seq": "add_seq"}),
                        on=["code", "order_id"], how="left", validate="one_to_one")
    first = first.loc[first.add_seq.isna() | first.seq.lt(first.add_seq)]
    residual = o.merge(first[["code", "order_id", "seq"]].rename(columns={"seq": "birth_seq"}),
                       on=["code", "order_id"], how="inner", validate="many_to_one")
    residual = residual.loc[residual.seq.gt(residual.birth_seq)]
    births = np.sort(first.seq.to_numpy(np.int64))
    residuals = np.sort(residual.seq.to_numpy(np.int64))
    birth_window = int(first.data_time.ge(start).sum())
    residual_window = int(residual.data_time.ge(start).sum())
    return births, residuals, birth_window, residual_window


def descriptive_kappas(indices):
    """Same-day counts are descriptive and never applied to sequence output."""
    counts = {i.channel_no: i.completeness["reconstructed_window_messages"] for i in indices}
    if any(not i.completeness["cancel_window_known"] for i in indices):
        raise ValueError("window message counts require cancel timestamps")
    mean = float(np.mean(list(counts.values())))
    return {c: mean/n if n > 0 else None for c, n in counts.items()}
