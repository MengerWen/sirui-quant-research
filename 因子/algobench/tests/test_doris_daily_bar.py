"""逐日读取 l1.daily_bar：每条 SQL 只查一天，股票过滤、排序和逐日计数在本地完成。"""
from io import BytesIO
from pathlib import Path
import re
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import _doris_daily_bar as daily_bar  # noqa: E402


def fake_mysql(bars_by_day, market_by_day, sent):
    def run(sql):
        sent.append(sql)
        day = re.search(r'date = "(\d{4}-\d{2}-\d{2})"', sql).group(1)
        text = (market_by_day if "percentile_approx" in sql else bars_by_day).get(day)
        if not text:
            return None
        return pd.read_csv(BytesIO(text.encode()), sep="\t", dtype={"code": str}, na_values=["NULL", "\\N"])
    return run


def test_each_query_reads_one_day_without_ranges_or_server_sorting():
    sent = []
    header = "date\tcode\tprev_close\topen\thigh\tlow\tclose\tvolume\ttotal_turnover\tnum_trades\n"
    bars = {
        "2024-01-03": header + "2024-01-03\t300001\t10.0\t10.1\t10.5\t9.9\t10.2\t100\t1000.0\t5\n"
                               "2024-01-03\t000001\t9.0\t9.1\t9.5\t8.9\t9.2\t200\t2000.0\tNULL\n"
                               "2024-01-03\t159915\t1.0\t1.0\t1.0\t1.0\t1.0\t300\t300.0\t3\n",
        "2024-01-02": header + "2024-01-02\t000001\t8.0\t8.1\t8.5\t7.9\t9.0\t150\t1500.0\t4\n",
    }
    market = {day: "date\tn_rows\tamount\n" + f"{day}\t2\t3000.0\n" for day in ("2024-01-02", "2024-01-03")}

    frame, summary, counts = daily_bar.extract_daily_bars(
        ["2024-01-03", "2024-01-02", "2024-01-04"], run=fake_mysql(bars, market, sent))

    assert [tuple(row) for row in frame[["date", "code"]].itertuples(index=False)] == [
        ("2024-01-02", "000001"), ("2024-01-03", "000001"), ("2024-01-03", "300001")]
    assert pd.isna(frame.loc[1, "num_trades"])
    assert summary.date.tolist() == ["2024-01-02", "2024-01-03"]
    assert counts == [{"date": "2024-01-02", "bars": 1, "market": 1}, {"date": "2024-01-03", "bars": 2, "market": 1},
                      {"date": "2024-01-04", "bars": 0, "market": 0}]
    assert len(sent) == 6
    for sql in sent:
        assert len(re.findall(r'\bdate = "', sql)) == 1
        assert "BETWEEN" not in sql and "ORDER BY" not in sql and ">=" not in sql and "<=" not in sql


def test_market_summary_keeps_the_archived_aggregation():
    archived = (ROOT / "reports/2026-10/2026-10-08-market-layer-precheck-evidence/szse_market_daily.sql").read_text(
        encoding="utf-8")
    select = archived.split("SELECT", 1)[1].split("FROM", 1)[0]
    assert " ".join(select.split()) in " ".join(daily_bar.MARKET_SQL.format(day="2024-01-02").split())
    assert 'code REGEXP "^[03][0-9]{5}$"' in daily_bar.MARKET_SQL.format(day="2024-01-02")


def test_no_rows_at_all_is_an_error():
    with pytest.raises(ValueError):
        daily_bar.extract_daily_bars(["2024-01-02"], run=lambda sql: None)
