"""签收的深市早盘开发期日分片。"""

import json
import re
from hashlib import sha256
from pathlib import Path, PurePosixPath

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DEV_MIN_DATE,
    DevSealedCatalog,
    assert_path_within_cutoff,
    validate_iso_date,
)
from research.t0_modular.contracts import OPENING_ANCHOR_SLOT_V5_NS as DECISION
from research.t0_modular.tools import run_wangly_track_a_screen as track
from research.t0_modular.track_a_factor_factory import (
    compute_causal_stock_slot_sigma_bp,
)

from .comparison import CLOCK, TARGETS, folds

NS = 1_000_000_000
LABEL_CLOCK = ["label_start_ns", "label_end_ns", "mature_ns"]
QUOTE_FIELDS = [
    "horizon",
    "missing_reference",
    "label_valid",
    "quote_review_required",
    "entry_mid",
    "exit_mid",
]
ROOT = "/home/wangly/hdd-store/outputs/sirui/"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def checked(raw, pin):
    require(sha256(raw).hexdigest() == pin, "签收摘要不符")
    return raw


def date_bounds(pf, name, low, high, *, nullable=False):
    """签收文件在读取正文前逐行组验证交易日或标签成熟区间。"""
    pos = pf.schema_arrow.get_field_index(name)
    require(pos >= 0, "日期列缺失或重复")
    for i in range(pf.num_row_groups):
        group = pf.metadata.row_group(i)
        stats = group.column(pos).statistics
        require(
            stats is not None
            and (nullable or stats.null_count == 0)
            and (
                stats.null_count == group.num_rows
                or (stats.has_min_max and low <= stats.min <= stats.max <= high)
            ),
            "日期或标签成熟日越界",
        )


def _day_table(data, day, fields):
    columns = ["date", "code", *fields]
    table = DevSealedCatalog(max_date=DEV_MAX_DATE).read_parquet_bytes(
        data, columns=columns, partition_date=day, source_label="XSHE/" + day, date_col="date"
    )
    frame = table.to_pandas(
        use_threads=False, types_mapper=lambda t: pd.Int64Dtype() if pa.types.is_int64(t) else None
    )
    require(frame.date.notna().all() and frame.date.eq(day).all(), "分片错日")
    codes = frame.code.astype("string")
    require(
        codes.str.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}(?:\.XSHE)?").fillna(False).all(), "深市代码错配"
    )
    frame["code"] = codes.str[:6]
    require(not frame.code.duplicated().any(), "日分片重复代码")
    frame.index = frame.pop("code")
    del frame["date"]
    return frame


class Source:
    def __init__(self, reader, mode, proof_dir=None, proof_sha256=None):
        self.reader = reader
        self.diagnostic = mode == "diagnostic"
        require(mode in ("diagnostic", "strict"), "未知来源模式")
        if not self.diagnostic:
            require(proof_dir and proof_sha256, "严格模式缺事前名单、实收时钟及决策后标签签收清单")
        else:
            require(not proof_dir and not proof_sha256, "诊断模式不接受严格凭证")
        self.pins = {"features": track.SZSE344_COLL_SHA}
        self.factor = json.loads(
            reader.get_bytes(track.SZSE344_COLL_REL, expected_sha256=self.pins["features"])
        )
        f = self.factor
        self.days = f["dates"]
        self.windows = list(folds(self.days))
        require(
            len(self.days) == 425
            and self.days[0] == DEV_MIN_DATE
            and self.days[-1] == DEV_MAX_DATE
            and f["exchange"] == "XSHE"
            and f["unlock_clock_ns"] == DECISION,
            "344 日历或解锁时钟不符",
        )
        require(len(f["columns"]) == len(set(f["columns"])) == 344, "344 列签名不符")
        self.features = ["x_" + s for s in f["columns"]]
        if self.diagnostic:
            self.pins["quotes"] = track.QUOTES_V3_COLL_SHA
            doc = json.loads(
                reader.get_bytes(track.QUOTES_V3_COLL_REL, expected_sha256=self.pins["quotes"])
            )
            self.quotes = {}
            for row in doc["days"]:
                day = validate_iso_date(row["date"])
                if DEV_MIN_DATE <= day <= DEV_MAX_DATE:
                    require(day not in self.quotes, "报价重复日期")
                    self.quotes[day] = row["artifacts"]["morning"]
            require(doc["complete"] is True and self.quotes.keys() == set(self.days), "报价清单覆盖不完整")
        else:
            self.proof_dir = Path(proof_dir)
            self.pins["proof"] = proof_sha256
            doc = json.loads(checked((self.proof_dir / "manifest.json").read_bytes(), proof_sha256))
            require(
                doc["schema"] == "xshe344.pit.v1"
                and doc["factor_sha256"] == self.pins["features"]
                and doc["decision_ns"] == DECISION
                and doc["side"] == "buy"
                and doc["independent_received_clock"] is True
                and doc["full_universe"] is True,
                "实收来源、事前覆盖或标签身份不符",
            )
            self.proof = doc["days"]

    def _factors(self, day, *, keys_only=False):
        require(day in self.days, "因子日期越界")
        f = self.factor
        rel = f["day_to_rel_shard_path"][day]
        require(rel == f"shards/{day}.parquet", "344 分片路径错日")
        path = str(PurePosixPath(track.SZSE344_COLL_REL).parent / rel)
        data = self.reader.get_bytes(path, expected_sha256=f["day_to_sha256"][day])
        x = _day_table(data, day, [] if keys_only else f["columns"])
        require(len(x) == f["day_to_rows"][day] > 0, "344 原件行数不符")
        if not keys_only:
            x.columns = self.features
        return x

    def _quotes(self, day):
        require(day in self.days, "报价日期越界")
        obj = self.quotes[day]
        path = obj["path"].removeprefix(ROOT)
        root = PurePosixPath(track.QUOTES_V3_COLL_REL).parent
        require(
            re.fullmatch(rf"{re.escape(str(root))}/days/[a-zA-Z0-9_-]+/{day}/morning\.parquet", path),
            "报价分片路径错日",
        )
        raw = self.reader.get_bytes(path, expected_sha256=obj["sha256"])
        q = _day_table(raw, day, QUOTE_FIELDS)
        for col in QUOTE_FIELDS[1:4]:
            require(pd.api.types.is_bool_dtype(q[col]), "报价状态字段类型错误")
        require(q.horizon.eq("morning").fillna(False).all(), "报价期限错误")
        ok = (
            q.label_valid
            & ~q.missing_reference
            & ~q.quote_review_required
            & q.entry_mid.gt(0)
            & q.exit_mid.gt(0)
            & np.isfinite(q.entry_mid)
            & np.isfinite(q.exit_mid)
        )
        return (1e4 * (q.exit_mid / q.entry_mid - 1)).where(ok)

    def _proof(self, day, kind, fields):
        require(day in self.days, "凭证日期越界")
        rec = self.proof[day]
        if kind == "labels":
            require(day <= validate_iso_date(rec["mature_max"]) <= DEV_MAX_DATE, "标签分片越界")
        path = self.proof_dir / kind / (day + ".parquet")
        require(path.resolve() == self.proof_dir.resolve() / kind / (day + ".parquet"), "凭证路径越界")
        assert_path_within_cutoff(path)
        with pq.ParquetFile(path) as pf:
            date_bounds(pf, "date", day, day)
            if kind == "labels":
                date_bounds(pf, "mature_date", day, rec["mature_max"], nullable=True)
        table = _day_table(checked(path.read_bytes(), rec[kind + "_sha256"]), day, fields)
        for col in CLOCK + ["decision_ns"] if kind == "clock" else LABEL_CLOCK:
            require(pd.api.types.is_integer_dtype(table[col]), "凭证时钟须为整数")
        return table

    def _strict(self, day, history):
        roster = self._proof(day, "clock", ["decision_ns", *CLOCK, "sigma_bp"])
        require(len(roster) > 0 and roster.decision_ns.eq(DECISION).fillna(False).all(), "决策时钟错槽")
        require(roster.source_received_ns.dropna().gt(0).all(), "缺失有效实收时钟")
        require(roster.feature_available_ns.dropna().eq(DECISION).all(), "特征早于解锁或晚于决策")
        x = self._factors(day)
        require(x.index.isin(roster.index).all(), "事前名单未覆盖原始因子")
        panel = roster.join(x)
        if history:
            y = self._proof(day, "labels", [*TARGETS, "mature_date", *LABEL_CLOCK])
            require(y.index.isin(roster.index).all(), "标签超出事前名单")
            known = y[TARGETS].notna().any(axis=1)
            valid = (
                y.mature_date.isin(self.days)
                & y.mature_date.ge(day)
                & y.mature_date.le(self.proof[day]["mature_max"])
                & y.label_start_ns.between(DECISION + 3 * NS, DECISION + 6 * NS)
                & y.label_end_ns.between(0, 86400 * NS - 1)
                & (y.mature_date.gt(day) | y.label_end_ns.gt(y.label_start_ns))
                & y.mature_ns.ge(y.label_end_ns)
                & y.mature_ns.lt(86400 * NS)
            )
            require(valid.fillna(False)[known].all(), "标签起止或成熟时钟越界")
            panel = panel.join(y)
        return panel

    def panel(self, fold_id, stop):
        a, _, c, d = self.windows[fold_id]
        require(c < stop <= d, "预测日期越折")
        rows = []
        start = max(0, a - 20) if self.diagnostic else a
        if self.diagnostic:
            total = sum(self.factor["day_to_rows"][day] for day in self.days[a:stop])
            matrix = np.empty((total, len(self.features)), dtype=np.float32, order="F")
            offset = 0
        for i in range(start, stop):
            day = self.days[i]
            if self.diagnostic:
                # 标签附在已冻结的因子行上。预热的二十天只取股票键和报价。
                shard = self._factors(day, keys_only=i < a)
                x = pd.DataFrame(index=shard.index)
                if i >= a:
                    matrix[offset : offset + len(shard)] = shard.to_numpy(dtype=np.float32, copy=False)
                    offset += len(shard)
                x["absolute_bp"] = self._quotes(day)
                x["decision_ns"] = DECISION
            else:
                x = self._strict(day, i < c)
            x["date"] = day
            x["board"] = np.where(x.index.str.startswith("30"), 3, 2)
            rows.append(x.reset_index())
        panel = pd.concat(rows, ignore_index=True)
        if self.diagnostic:
            for col in CLOCK + ["mature_ns"]:
                panel[col] = pd.Series(pd.NA, index=panel.index, dtype="Int64")
            panel["label_start_ns"] = DECISION - 5 * NS
            panel["label_end_ns"] = 690 * 60 * NS
            panel["mature_date"] = panel.date
            panel["relative_bp"] = panel.absolute_bp - panel.groupby(
                ["date", "board"]
            ).absolute_bp.transform("mean")
            panel["sigma_bp"] = compute_causal_stock_slot_sigma_bp(
                panel.relative_bp.to_numpy(),
                pd.factorize(panel.date)[0],
                pd.factorize(panel.code)[0],
                np.zeros(len(panel), dtype=int),
                panel.board.to_numpy(),
            )
            require(offset == total, "签收分片行数不符")
            metadata = panel.iloc[-total:].reset_index(drop=True)
            panel = pd.DataFrame(matrix, columns=self.features, copy=False)
            for name in metadata:
                panel[name] = metadata[name]
        panel["exchange"] = "XSHE"
        panel["event_id"] = "open_093505"
        panel["side"] = "buy"
        return panel
