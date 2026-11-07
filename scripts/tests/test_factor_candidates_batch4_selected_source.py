"""Source selection retains one signed identity per market-day and preserves PIT keys."""
import copy

import pandas as pd
import pytest

import factor_candidates_batch4 as math4
import factor_candidates_batch4_selected_source as selected
import factor_candidates_batch4_sources as sources


def test_registered_three_days_consume_only_the_larger_source_without_modifying_saved_data():
    choices = selected.selection_document()
    rows = []
    for (day, market), choice in choices.items():
        identity = choice["source_time_basis"] + "|" + choice["run_id"]
        for source, price in ((identity, 11.), (choice["unselected_identity"], 23.)):
            rows.append(dict(date=day, market=market, code="600000", source_identity=source,
                             **{c: price for c in math4.PRIMITIVES}))
    original = pd.DataFrame(rows)
    before = original.copy(deep=True)
    result = selected.select_frame(original, choices)
    assert len(result) == 3 and not result.duplicated(math4.KEYS).any()
    assert result.auction.eq(11.).all() and result.date.tolist() == list(selected.MIXED_DAYS)
    pd.testing.assert_frame_equal(original, before)


def test_inventory_rejects_an_unregistered_identity_and_an_incomplete_market_day():
    choices = selected.selection_document()
    days = list(selected.MIXED_DAYS)
    rows = []
    for day in days:
        choice = choices[day, "sse"]
        rows.extend([dict(date=day, market="szse", status="single", identities=[]),
            dict(date=day, market="sse", status="mixed", identities=[
                dict(identity=choice["source_time_basis"]+"|"+choice["run_id"], rows=choice["selected_rows"]),
                dict(identity=choice["unselected_identity"], rows=choice["unselected_rows"])])])
    summary = dict(status="source_only_complete", gate=dict(passed=True), market_days=rows)
    selected.validate_inventory(summary, choices, days)
    changed = copy.deepcopy(summary)
    changed["market_days"][-1]["identities"][0]["rows"] += 1
    with pytest.raises(ValueError, match="inventory changed"):
        selected.validate_inventory(changed, choices, days)
    changed = copy.deepcopy(summary)
    changed["market_days"].pop()
    with pytest.raises(ValueError, match="coverage"):
        selected.validate_inventory(changed, choices, days)


def test_raw_stock_prefix_compares_cached_primitives_and_excludes_cutoff_frame():
    import run_factor_candidates_batch4 as runner
    from factor_candidates_batch3a import NUMERIC
    day = "2026-10-14"
    rows = []
    for clock, price in (("09:19:59", 10.), ("09:20:04", 11.), ("09:34:58", 12.)):
        stamp = pd.Timestamp(day+" "+clock)
        row = dict.fromkeys(NUMERIC, 0.)
        row.update(code="600000", source_event_time=stamp, arrival_time=stamp,
                   bid_price_1=price, ask_price_1=price, bid_qty_1=10., ask_qty_1=10.)
        rows.append(row)
    raw = pd.DataFrame(rows)
    reduced = sources.snapshot_page(raw, day)
    result = runner._raw_snapshot_audit(day, raw, reduced, "600000")
    assert result["prefix"] and result["future"]


def test_published_stock_panels_preserve_keys_values_and_order(tmp_path):
    import run_factor_candidates_batch4 as runner
    rows = []
    for code, market in (("600000", "sse"), ("000001", "szse")):
        for day in ("2026-10-16", "2026-10-14"):
            rows.append(dict(date=day, code=code, market=market,
                             **{c: float(i) for i, c in enumerate(math4.VALUE_COLUMNS)}))
    panel = pd.DataFrame(rows, index=[19, 8, 47, 26])
    before = panel.copy(deep=True)
    records, _ = runner.registrations("4c")
    store = runner.Store(tmp_path/"published", tmp_path)
    outputs = runner._write_stocks(store, panel, records, list(math4.VALUE_COLUMNS))
    assert len(outputs) == 4
    for row in outputs:
        restored = store.read_frame(row)
        assert restored.date.tolist() == ["2026-10-14", "2026-10-16"]
        assert restored.index.equals(pd.RangeIndex(2))
        assert len(restored.columns) == 7
    pd.testing.assert_frame_equal(panel, before)


def test_instability_tail_requires_both_frozen_coverage_thresholds():
    panel = pd.DataFrame(dict(date=["2026-10-14"]*4, code=["600000", "600001", "600002", "600003"],
        industry=["A"]*4, grid_coverage=[47,48,48,60],tail_coverage=[12,9,10,12],
        tail_std_bp=[1.2]*4,flips=[2.]*4,
        **{math4.GAP[0]:[0.]*4,math4.INSTABILITY[0]:[1.]*4}))
    result = math4.stock_cross(panel)
    assert result[math4.INSTABILITY[4]].isna().tolist() == [True, True, False, False]
    assert result.loc[2:,math4.INSTABILITY[4]].tolist() == [1.2,1.2]


def test_primitive_continuation_requires_the_same_signed_input_contract(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from algobench.artifact_io import sha256
    import run_factor_candidates_batch4 as runner
    import factor_candidates_batch4_identity_source as mixed
    receipt = dict(identity=dict(source_summary_sha256=selected.SUMMARY_SHA,
        selection_sha256=sha256(selected.SELECTION),supplement_sha256=sha256(mixed.SUPPLEMENT),
        transfer_receipt_sha256=sources.TRANSFER_RECEIPT_SHA,registries=runner.registrations("4c")[1]))
    cache = SimpleNamespace(get=lambda _:receipt)
    monkeypatch.setattr(runner,"Store",lambda root,hot:cache)
    args=SimpleNamespace(reuse_primitives_from=tmp_path,hot=tmp_path)
    assert selected.primitive_store(args,object(),runner) is cache
    receipt["identity"]["supplement_sha256"]="0"*64
    with pytest.raises(ValueError,match="frozen inputs"):
        selected.primitive_store(args,object(),runner)
