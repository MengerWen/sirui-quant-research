"""Bounded ETF trade acquisition shared by source collection and panel checks."""
from __future__ import annotations

from dataclasses import asdict
import json

import pandas as pd

import check_factor_candidates_batch3b as common
from algobench.durable_control import durable_json
from algobench.read_cache import release_read_cache
from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
from snapshot.query_plan import QueryPlan

PRE = common.REPO/'PLAN/factor_preregister_candidates_batch3b_v1.yaml'
ETFS = tuple(c for c in common.ETF_CODES if c != '159915')
COLUMNS = ('code', 'channel_no', 'seq', 'data_time', 'price', 'qty', 'side')


def query_etf_trade(day, etf, revision, journal_path, *, identity_check,
                    arrow_threads=1, clock_offset_hours=0, reader=None):
    identity_check(revision)
    if clock_offset_hours not in (0, 8):
        raise ValueError('ETF clock offset requires the verified zero/eight-hour source rule')
    if journal_path.exists():
        journal=json.loads(journal_path.read_text())
        release_read_cache(journal_path)
    else:
        journal=dict(date=day,attempts=[])
    metrics = StreamMetrics()
    start = pd.Timestamp(day+' 09:30:00') + pd.Timedelta(hours=clock_offset_hours)
    end = pd.Timestamp(day+' 09:35:00') + pd.Timedelta(hours=clock_offset_hours)
    plan = QueryPlan.for_research(day, [etf], tables=('trade',), columns_by_table={'trade': COLUMNS},
        data_time_intervals_by_table={'trade': (DataTimeInterval(str(start), str(end)),)})
    entry=dict(etf=etf,revision=revision,clock_offset_hours=clock_offset_hours,
               started_at=common.moment().isoformat(),status='started')
    journal['attempts'].append(entry);durable_json(journal_path,journal)
    try:
        pages = (reader or load_table_code_range)(plan.code_range_spec('trade', [etf]), arrow_threads=arrow_threads,
            max_rows=1000000, max_bytes=64 << 20, query_timeout_seconds=90, metrics=metrics)
        entry['status']='returned'
    except Exception as exc:
        entry.update(status='query_failed',error_type=type(exc).__name__)
        raise
    finally:
        entry.update(completed_at=common.moment().isoformat(),telemetry=asdict(metrics))
        durable_json(journal_path,journal);release_read_cache(journal_path)
    frame = pd.concat(pages.values(), ignore_index=True) if pages else pd.DataFrame(columns=COLUMNS)
    if clock_offset_hours and not frame.empty:
        frame['data_time'] = pd.to_datetime(frame.data_time, errors='raise') - pd.Timedelta(hours=clock_offset_hours)
    return frame, metrics
