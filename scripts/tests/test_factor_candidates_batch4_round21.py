"""Retained GAP endpoints must support both time validity and missing reasons."""
import numpy as np
import pandas as pd

from check_factor_candidates_batch4_round21 import event_evidence, select_events
import factor_candidates_batch4_selected_source as selected


def events():
    return pd.DataFrame(dict(date=["2026-10-14"] * 4, market=["sse"] * 4,
        code=["600000", "600001", "600002", "600003"], source_identity=["source"] * 4,
        book_reason=["unknown_arrival"] * 4, event_auction=[10.] * 4,
        event_auction_ambiguous=[False] * 4, event_bid=[9.9, 9.9, 9.9, np.nan],
        event_ask=[10.1, 10.1, 10.1, np.nan], event_bid_qty=[100., 100., 100., np.nan],
        event_ask_qty=[100., 100., 100., np.nan], event_book_age_seconds=[15., 0., 15.001, np.nan]))


def test_event_cutoff_and_freshness_do_not_use_receiver_evidence():
    result = event_evidence(events())
    assert result["event_book_rows"] == 1
    assert result["nonpositive_event_age"] == 1
    assert result["over_15s_event_age"] == 1
    assert result["unavailable"].code.tolist() == ["600001", "600002", "600003"]


def test_missing_two_sided_endpoint_does_not_identify_one_sided_or_stale_reason():
    frame = events().iloc[[-1]]
    result = event_evidence(frame)
    assert not result["unavailable"].event_reason_identifiable.any()
    assert result["unavailable"].book_reason.tolist() == ["unknown_arrival"]
    frame = frame.assign(event_auction_ambiguous=True)
    assert event_evidence(frame)["unavailable"].empty


def test_absent_event_fields_are_reported_before_any_numeric_substitution():
    result = event_evidence(events().drop(columns="event_auction"))
    assert result["missing_fields"] == ["event_auction"]
    assert result["missing_event_rows"] == 4
    assert result["requery_scope"] == [dict(date="2026-10-14", market="sse", stocks=4,
        first_code="600000", last_code="600003", kind="event_endpoints")]


def test_source_selection_preserves_event_evidence_and_saved_objects():
    choices = selected.selection_document()
    choice = choices["2026-10-14", "sse"]
    frame = events().iloc[:2].copy()
    frame["source_identity"] = [choice["source_time_basis"] + "|" + choice["run_id"],
                                 choice["unselected_identity"]]
    saved = frame.copy(deep=True)
    result = select_events(frame, choices)
    assert result.code.tolist() == ["600000"]
    assert result.event_book_age_seconds.tolist() == [15.]
    pd.testing.assert_frame_equal(frame, saved)
