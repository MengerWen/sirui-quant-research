"""Focused checks for the bounded round 20 clock audit."""
from __future__ import annotations

import pytest

import check_factor_candidates_batch4_clock as clock
from snapshot import io as gateway
from snapshot.external_snapshot import external_gateway
from snapshot.io import DataTimeInterval
from snapshot.query_plan import QueryPlan


def test_census_pages_are_disjoint_four_column_single_day():
    intervals = tuple(DataTimeInterval(str(start), str(end))
                      for start, end in clock.windows(clock.DAY).values())
    with external_gateway(clock.DAY, clock.COLUMNS, history=False, date_column="date", physical={}):
        plan = QueryPlan.for_research(
            clock.DAY, clock.market_codes(), tables=("snapshot",),
            columns_by_table={"snapshot": clock.COLUMNS},
            data_time_intervals_by_table={"snapshot": intervals}, code_range_page_size=400)
        pages = plan.code_range_pages()
        assert len(pages) == 20
        assert len({code for page in pages for code in page}) == 8000
        sql = gateway.build_select_sql(plan.code_range_spec("snapshot", pages[0]))
        assert "date = '2026-10-16'" in sql and "code >= '600000'" in sql
        assert "09:15:00" in sql and "09:35:00" in sql and "17:15:00" in sql and "17:35:00" in sql
        assert "OFFSET" not in sql and "raw_fields_json" not in sql and "decoded_json" not in sql


def test_existing_rules_and_offset_probe_do_not_hide_other_identities():
    other = "DISK_SSE_BUSINESS_DATETIME_SECONDS|other"
    groups = {(clock.IDENTITY, 0): (10, {"600000", "600001"}),
              (clock.IDENTITY, 8): (2, {"600000"}), (other, 8): (3, {"600001"})}
    observed, confirmed, unresolved, passes = clock.classify(
        groups, {other: 8}, {"offset_hours": 0}, clock.IDENTITY)
    assert len(observed) == 3 and len(confirmed) == 2 and not unresolved and not passes
    assert {r["identity"]:r["rows"] for r in confirmed} == {clock.IDENTITY:10, other:3}
    assert not clock.classify(groups, {}, {"offset_hours": 0}, clock.IDENTITY)[-1]
    assert clock.classify({(clock.IDENTITY, 0):groups[clock.IDENTITY, 0]},
                          {}, {"offset_hours": 0}, clock.IDENTITY)[-1]


@pytest.mark.parametrize("day,identity", [(clock.DAY, clock.IDENTITY),
    ("2026-10-14", "xtp_data_time;receiver_unavailable|zt_20261014_7a319c29415785d2")])
def test_probe_requires_five_fresh_samples_of_the_exact_identity(monkeypatch, day, identity):
    basis, run = identity.split("|")
    sample = dict(code="600000", source_time_basis=basis, run_id=run, offset_hours=0)
    budget = object()
    count = 4

    def verify(frame, requested_day, *, force, query_budget):
        assert frame.to_dict("records") == [dict(code="600000",source_time_basis=basis,run_id=run)]
        assert requested_day == day and force and query_budget is budget
        return [dict(identity=identity, offset_hours=0, samples=[sample]*count)]

    monkeypatch.setattr(clock, "verify_page_clocks", verify)
    with pytest.raises(ValueError, match="five-sample"):
        clock.probe(day, identity, {}, budget)
    count = 5
    assert clock.probe(day, identity, {}, budget)["offset_hours"] == 0
