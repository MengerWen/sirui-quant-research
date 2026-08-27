"""无收益标签的撤单后三秒候选门真实 L2 审计。"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import re
from typing import Sequence

import pandas as pd


STUDY_START = "2024-01-02"
STUDY_END = "2026-06-30"
EXPECTED_DATE_COUNT = 601
NULL_SHIFT_MILLISECONDS = (17_000, 29_000, 43_000)
HISTOGRAM_END_EXCLUSIVE_MS = 15_000
HISTOGRAM_BIN_MS = 10
SUMMARY_THRESHOLDS_MS = (100, 250, 500, 1_000, 2_000, 3_000, 5_000, 10_000, 15_000)
SUMMARY_BANDS_MS = ((2_500, 2_750), (2_750, 3_000), (3_000, 3_250), (3_250, 3_500))

_CODE_RE = re.compile(r"^[0-9]{6}$")


@dataclass(frozen=True)
class GateAuditDay:
    date: str
    summary: pd.DataFrame
    histogram: pd.DataFrame


def build_three_second_gate_audit_sql(date: str, codes: Sequence[str]) -> str:
    """生成固定只读 SQL；不允许任意表名、日期或证券代码注入。"""

    day = str(date)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("date must be YYYY-MM-DD")
    universe = tuple(dict.fromkeys(str(code) for code in codes))
    if not universe or any(_CODE_RE.fullmatch(code) is None for code in universe):
        raise ValueError("codes must be non-empty unique six-digit strings")
    if any(code[0] not in {"0", "3"} for code in universe):
        raise ValueError("three-second gate audit supports SZSE ordinary A shares only")

    start = f"{day} 09:30:00"
    end = f"{day} 09:35:00"
    quoted = ", ".join(f"'{code}'" for code in universe)
    shift_rows = []
    for kind, shift_ms in enumerate(NULL_SHIFT_MILLISECONDS, start=2):
        shift_seconds = shift_ms // 1_000
        wrap_back_ms = shift_ms - 60_000
        boundary = 60 - shift_seconds
        shift_rows.append(
            f"""
  SELECT c.code, c.channel_no, c.side, c.qty, c.seq,
         milliseconds_add(
           c.data_time,
           IF(SECOND(c.data_time) < {boundary}, {shift_ms}, {wrap_back_ms})
         ) AS data_time,
         {kind} AS kind, -1 AS sort_seq, a.activity_quintile
  FROM cancel c JOIN activity a ON a.code=c.code
  WHERE c.date='{day}' AND c.data_time>='{start}' AND c.data_time<'{end}'
    AND c.qty>0 AND c.side IS NOT NULL AND c.code IN ({quoted})
""".strip()
        )
    shifted = "\n  UNION ALL\n".join(shift_rows)
    threshold_columns = ",\n       ".join(
        f"SUM(IF(lag_ms BETWEEN 0 AND {threshold},1,0)) AS le_{threshold}ms"
        for threshold in SUMMARY_THRESHOLDS_MS
    )
    band_columns = ",\n       ".join(
        f"SUM(IF(lag_ms>={left} AND lag_ms<{right},1,0)) AS band_{left}_{right}ms"
        for left, right in SUMMARY_BANDS_MS
    )
    return f"""
WITH order_base AS (
  SELECT code, channel_no, side, qty, seq, data_time
  FROM `order`
  WHERE date='{day}' AND data_time>='{start}' AND data_time<'{end}'
    AND qty>0 AND side IS NOT NULL AND code IN ({quoted})
), activity_counts AS (
  SELECT code, COUNT(*) AS order_count FROM order_base GROUP BY code
), activity AS (
  SELECT code, NTILE(5) OVER (ORDER BY order_count, code) AS activity_quintile
  FROM activity_counts
), orders AS (
  SELECT o.code, o.channel_no, o.side, o.qty, o.seq, o.data_time,
         0 AS kind, o.seq AS sort_seq, a.activity_quintile
  FROM order_base o JOIN activity a ON a.code=o.code
), anchors AS (
  SELECT c.code, c.channel_no, c.side, c.qty, c.seq, c.data_time,
         1 AS kind, c.seq AS sort_seq, a.activity_quintile
  FROM cancel c JOIN activity a ON a.code=c.code
  WHERE c.date='{day}' AND c.data_time>='{start}' AND c.data_time<'{end}'
    AND c.qty>0 AND c.side IS NOT NULL AND c.code IN ({quoted})
  UNION ALL
{shifted}
), events AS (
  SELECT * FROM orders UNION ALL SELECT * FROM anchors
), linked AS (
  SELECT *,
         MIN(IF(kind=0,data_time,NULL)) OVER (
           PARTITION BY code,channel_no,side,qty
           ORDER BY data_time,sort_seq,kind
           ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING
         ) AS next_order_time,
         MIN(IF(kind=0,seq,NULL)) OVER (
           PARTITION BY code,channel_no,side,qty
           ORDER BY data_time,sort_seq,kind
           ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING
         ) AS next_order_seq
  FROM events
), anchor_gaps AS (
  SELECT code,activity_quintile,kind,seq,next_order_seq,
         milliseconds_diff(next_order_time,data_time) AS lag_ms
  FROM linked WHERE kind IN (1,2,3,4)
)
SELECT 'summary',kind,activity_quintile,code,
       COUNT(*) AS anchor_count,
       SUM(IF(lag_ms IS NOT NULL,1,0)) AS observed_count,
       {threshold_columns},
       {band_columns},
       SUM(IF(kind=1 AND lag_ms BETWEEN 0 AND 3000
              AND next_order_seq-seq-1<=10,1,0)) AS event_le_10_within_3s,
       SUM(IF(kind=1 AND lag_ms BETWEEN 0 AND 3000
              AND next_order_seq-seq-1 BETWEEN 11 AND 100,1,0)) AS event_11_100_within_3s,
       SUM(IF(kind=1 AND lag_ms BETWEEN 0 AND 3000
              AND next_order_seq-seq-1 BETWEEN 101 AND 1000,1,0)) AS event_101_1000_within_3s,
       SUM(IF(kind=1 AND lag_ms BETWEEN 0 AND 3000
              AND next_order_seq-seq-1>1000,1,0)) AS event_gt_1000_within_3s
FROM anchor_gaps
GROUP BY kind,activity_quintile,code
UNION ALL
SELECT 'hist',kind,activity_quintile,'',
       FLOOR(lag_ms/{HISTOGRAM_BIN_MS})*{HISTOGRAM_BIN_MS},COUNT(*),
       0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0
FROM anchor_gaps
WHERE lag_ms>=0 AND lag_ms<{HISTOGRAM_END_EXCLUSIVE_MS}
GROUP BY kind,activity_quintile,FLOOR(lag_ms/{HISTOGRAM_BIN_MS})
UNION ALL
SELECT 'hist',kind,0,'',
       FLOOR(lag_ms/{HISTOGRAM_BIN_MS})*{HISTOGRAM_BIN_MS},COUNT(*),
       0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0
FROM anchor_gaps
WHERE lag_ms>=0 AND lag_ms<{HISTOGRAM_END_EXCLUSIVE_MS}
GROUP BY kind,FLOOR(lag_ms/{HISTOGRAM_BIN_MS})
ORDER BY 1,2,3,4,5;
""".strip()


def parse_three_second_gate_audit_rows(date: str, stdout: str) -> GateAuditDay:
    """解析固定 SQL 的 summary/hist 结果并验证守恒和身份。"""

    summary_rows: list[dict[str, object]] = []
    histogram_rows: list[dict[str, object]] = []
    threshold_names = [f"le_{value}ms" for value in SUMMARY_THRESHOLDS_MS]
    band_names = [f"band_{left}_{right}ms" for left, right in SUMMARY_BANDS_MS]
    summary_names = [
        "anchor_count",
        "observed_count",
        *threshold_names,
        *band_names,
        "event_le_10_within_3s",
        "event_11_100_within_3s",
        "event_101_1000_within_3s",
        "event_gt_1000_within_3s",
    ]
    expected_width = 4 + len(summary_names)
    for row in csv.reader(io.StringIO(stdout), delimiter="\t"):
        if not row:
            continue
        if len(row) != expected_width:
            raise ValueError(f"unexpected gate audit row width: {len(row)}")
        record_type = row[0]
        kind = int(row[1])
        activity_quintile = int(row[2])
        if kind not in {1, 2, 3, 4} or activity_quintile not in {0, 1, 2, 3, 4, 5}:
            raise ValueError("invalid gate audit kind or activity quintile")
        if record_type == "summary":
            code = row[3]
            if _CODE_RE.fullmatch(code) is None or activity_quintile == 0:
                raise ValueError("invalid summary identity")
            values = [int(value) for value in row[4:]]
            payload = {
                "date": str(date),
                "kind": kind,
                "activity_quintile": activity_quintile,
                "code": code,
                **dict(zip(summary_names, values, strict=True)),
            }
            if payload["observed_count"] > payload["anchor_count"]:
                raise ValueError("observed_count exceeds anchor_count")
            previous = 0
            for name in threshold_names:
                current = int(payload[name])
                if current < previous or current > int(payload["observed_count"]):
                    raise ValueError("threshold counts are not monotone")
                previous = current
            summary_rows.append(payload)
        elif record_type == "hist":
            if row[3] != "":
                raise ValueError("histogram code must be empty")
            lag_bin_ms = int(row[4])
            count = int(row[5])
            if (
                lag_bin_ms < 0
                or lag_bin_ms >= HISTOGRAM_END_EXCLUSIVE_MS
                or lag_bin_ms % HISTOGRAM_BIN_MS
                or count <= 0
            ):
                raise ValueError("invalid histogram bin")
            if any(int(value) != 0 for value in row[6:]):
                raise ValueError("histogram padding must be zero")
            histogram_rows.append(
                {
                    "date": str(date),
                    "kind": kind,
                    "activity_quintile": activity_quintile,
                    "lag_bin_ms": lag_bin_ms,
                    "count": count,
                }
            )
        else:
            raise ValueError(f"unexpected gate audit record type: {record_type}")
    summary = pd.DataFrame(summary_rows)
    histogram = pd.DataFrame(histogram_rows)
    if summary.empty or histogram.empty:
        raise ValueError("gate audit output is empty")
    anchor_totals = summary.groupby("kind", sort=True)["anchor_count"].sum()
    if len(anchor_totals) != 4 or anchor_totals.nunique() != 1:
        raise ValueError("actual and shifted anchors are not conserved")
    if summary.duplicated(["kind", "code"]).any():
        raise ValueError("duplicate gate audit summary rows")
    if histogram.duplicated(["kind", "activity_quintile", "lag_bin_ms"]).any():
        raise ValueError("duplicate gate audit histogram rows")
    return GateAuditDay(date=str(date), summary=summary, histogram=histogram)


__all__ = [
    "EXPECTED_DATE_COUNT",
    "GateAuditDay",
    "HISTOGRAM_BIN_MS",
    "HISTOGRAM_END_EXCLUSIVE_MS",
    "NULL_SHIFT_MILLISECONDS",
    "STUDY_END",
    "STUDY_START",
    "build_three_second_gate_audit_sql",
    "parse_three_second_gate_audit_rows",
]
