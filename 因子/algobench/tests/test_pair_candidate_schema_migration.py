from __future__ import annotations

import algobench.formal_pairing as pairing
import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal
import pyarrow.parquet as pq
import pytest
from algobench.formal_candidate_gates import CandidateGateConfig


def test_pair_candidate_v2_api_contract_is_exposed():
    expected = {
        "PAIR_CANDIDATE_SCHEMA_VERSION_V1",
        "PAIR_CANDIDATE_BASE_COLUMNS",
        "PAIR_CANDIDATE_DERIVED_COLUMNS",
        "PAIR_CANDIDATE_FILE_METADATA_KEYS",
        "PAIR_CANDIDATE_ARROW_SCHEMA_V1",
        "PAIR_CANDIDATE_ARROW_SCHEMA_V2",
        "PAIR_CANDIDATE_ARROW_SCHEMA_V3",
        "PAIR_CANDIDATE_SCHEMA_VERSION_V2",
        "PAIR_CANDIDATE_GATE_COLUMNS",
        "PairCandidateBatchConfig",
        "PairCandidateBuildStats",
        "PairCandidateStore",
        "build_pair_candidate_store",
        "read_pair_candidate_store",
        "iter_pair_candidate_batches",
        "derive_pair_candidate_columns",
        "pair_candidate_fingerprint",
        "update_pair_candidate_fingerprint",
    }
    assert expected <= set(dir(pairing))


def _v2_frame() -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "channel_no": [2014, 2014],
            "cancel_order_id": [1, 1],
            "cancel_seq": [100, 100],
            "cancel_ts": pd.to_datetime(
                ["2024-01-02 09:30:10", "2024-01-02 09:30:10"]
            ),
            "replacement_order_id": [2, 3],
            "replacement_submit_seq": [101, 90],
            "replacement_submit_ts": pd.to_datetime(
                ["2024-01-02 09:30:10.100", "2024-01-02 09:30:09"],
                format="mixed",
            ),
            "side": ["B", "B"],
            "sequence_mode": ["cancel_first", "replace_first"],
            "cancel_event_qty": [100.0, 100.0],
            "cancel_remaining_before": [100.0, 100.0],
            "replacement_submit_qty": [100.0, 50.0],
            "old_price_tick": [100.0, 100.0],
            "directed_price_change_ticks": [1.0, -2.0],
            "cancel_spread_ticks_pre": [2.0, np.nan],
            "schema_version": ["pair_candidates_v2"] * 2,
            "date": ["2024-01-02"] * 2,
            "code": ["000001"] * 2,
        }
    )
    derived = pairing.derive_pair_candidate_columns(frame)
    for column, values in derived.items():
        frame[column] = values
    return frame


def _v3_metadata() -> dict[str, object]:
    config = CandidateGateConfig(
        pair_horizon_seconds=3.0,
        quantity_gate_fraction=1.0,
        limit_price_gate_ticks=10,
    )
    return {
        "pair_candidate_window_seconds": 3.0,
        "pair_candidate_window_events": None,
        "quantity_gate_fraction": 1.0,
        "limit_price_gate_ticks": 10,
        "response_lookback_seconds": 1.0,
        "factor_window_id": "open3m_v1",
        "factor_window_spec_hash": "window-hash",
        "candidate_gate_config_hash": config.config_hash,
    }


def _v3_frame() -> pd.DataFrame:
    frame = _v2_frame().copy()
    frame["schema_version"] = "pair_candidates_v3"
    config_hash = str(_v3_metadata()["candidate_gate_config_hash"])
    frame["cancel_ord_type"] = ["L", "L"]
    frame["replacement_ord_type"] = ["L", "M"]
    frame["replacement_best_opponent_tick_pre"] = [103.0, np.nan]
    frame["replacement_effective_price_tick_pre"] = [101.0, np.nan]
    frame["qty_gate_distance_fraction"] = [0.0, 1.0]
    frame["qty_log_distance_best"] = [0.0, np.log(2.0)]
    frame["qty_reference_selected"] = ["cancelled", "cancelled"]
    frame["price_gate_lane"] = [
        "limit_tick",
        "special_or_marketable",
    ]
    frame["price_gate_distance_ticks"] = [1.0, np.nan]
    frame["replacement_marketability"] = [np.nan, 1.0]
    frame["candidate_gate_config_hash"] = config_hash
    return frame


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cancel_batch_size": 0},
        {"max_pairs_per_batch": -1},
        {"parquet_row_group_rows": 1.5},
    ],
)
def test_batch_config_rejects_non_positive_integers(kwargs):
    with pytest.raises(ValueError):
        pairing.PairCandidateBatchConfig(**kwargs)


def test_v2_store_round_trip_projects_batches_and_keeps_row_schema_compact(tmp_path):
    frame = _v2_frame()
    path = tmp_path / "date=2024-01-02" / "code=000001" / "pairs.parquet"

    pairing.write_pair_candidates(frame, path)
    store = pairing.read_pair_candidate_store(path)

    assert store.schema_version == "pair_candidates_v2"
    assert store.date == "2024-01-02"
    assert store.code == "000001"
    assert store.stats.candidate_row_count == 2
    assert (
        tuple(pq.ParquetFile(path).schema_arrow.names)
        == pairing.PAIR_CANDIDATE_BASE_COLUMNS_V2
    )
    assert not (
        set(pairing.PAIR_CANDIDATE_DERIVED_COLUMNS)
        | set(pairing.PAIR_CANDIDATE_FILE_METADATA_KEYS)
        | {
            "cancel_segment_id",
            "replacement_segment_id",
            "cancel_remaining_after",
            "new_price_tick",
            "price_change_ticks",
            "replace_live_at_cancel",
            "replace_traded_before_cancel",
        }
    ) & set(pq.ParquetFile(path).schema_arrow.names)

    batches = list(
        store.iter_record_batches(
            columns=[
                "replacement_order_id",
                "abs_delta_t_seconds",
                "schema_version",
            ],
            batch_size=1,
        )
    )
    assert [batch.num_rows for batch in batches] == [1, 1]
    assert store.replacement_order_ids().tolist() == [2, 3]
    cancel_first = list(
        store.iter_frames(
            columns=["replacement_order_id"],
            sequence="cancel_first",
            batch_size=1,
        )
    )
    assert pd.concat(cancel_first)["replacement_order_id"].tolist() == [2]

    restored = store.to_frame(include_derived=True, include_file_metadata=True)
    canonical_v2 = (
        *pairing.PAIR_CANDIDATE_BASE_COLUMNS_V2,
        *pairing.PAIR_CANDIDATE_DERIVED_COLUMNS,
        *pairing.PAIR_CANDIDATE_FILE_METADATA_KEYS,
    )
    assert_frame_equal(
        restored[list(canonical_v2)],
        frame[list(canonical_v2)],
        check_like=False,
        check_dtype=True,
        check_exact=True,
    )


def test_v2_projection_avoids_legacy_pandas_path_and_derives_only_on_demand(
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "pairs.parquet"
    pairing.write_pair_candidates(_v2_frame(), path)
    store = pairing.read_pair_candidate_store(path)
    derive_calls: list[tuple[str, ...]] = []
    real_derive = pairing.derive_pair_candidate_columns

    def reject_legacy(*_args, **_kwargs):
        raise AssertionError("v2 projection entered the v1 Pandas path")

    def observed_derive(batch, *, columns):
        derive_calls.append(tuple(columns))
        return real_derive(batch, columns=columns)

    monkeypatch.setattr(pairing, "_project_v1_record_batch", reject_legacy)
    monkeypatch.setattr(pairing, "derive_pair_candidate_columns", observed_derive)

    physical = list(
        store.iter_record_batches(
            columns=["replacement_order_id", "schema_version"],
        )
    )
    derived = list(
        store.iter_record_batches(
            columns=["replacement_order_id", "abs_delta_t_seconds"],
        )
    )

    assert derive_calls == [("abs_delta_t_seconds",)]
    assert physical[0].schema.names == [
        "replacement_order_id",
        "schema_version",
    ]
    assert derived[0].schema.names == [
        "replacement_order_id",
        "abs_delta_t_seconds",
    ]
    assert physical[0].column(0).to_pylist() == [2, 3]


def test_v3_metadata_and_row_gate_hash_mismatch_fail_closed(tmp_path):
    valid = tmp_path / "valid-v3.parquet"
    tampered = tmp_path / "tampered-v3.parquet"
    pairing.write_pair_candidates(
        _v3_frame(),
        valid,
        artifact_metadata=_v3_metadata(),
    )
    table = pq.read_table(valid)
    metadata = dict(table.schema.metadata or {})
    metadata[
        b"algobench.pair_candidates.candidate_gate_config_hash"
    ] = b"0" * 64
    pq.write_table(table.replace_schema_metadata(metadata), tampered)

    with pytest.raises(
        ValueError,
        match="candidate_gate_config_hash mismatch",
    ):
        pairing.read_pair_candidate_store(tampered)


def test_v2_reader_does_not_invent_v3_gate_columns(tmp_path):
    path = tmp_path / "v2.parquet"
    pairing.write_pair_candidates(_v2_frame(), path)
    store = pairing.read_pair_candidate_store(path)

    with pytest.raises(KeyError, match="does not provide"):
        list(
            store.iter_record_batches(
                columns=["candidate_gate_config_hash"]
            )
        )


def test_v2_store_is_read_only_and_cannot_be_finalized_as_v3(tmp_path):
    staging = tmp_path / "staging.parquet"
    final = tmp_path / "final.parquet"
    pairing.write_pair_candidates(_v2_frame(), staging)
    store = pairing.read_pair_candidate_store(staging)
    store._owns_path = True

    with pytest.raises(ValueError, match="only pair_candidates_v3"):
        pairing.write_pair_candidates(store, final)
    assert staging.is_file()
    assert not final.exists()

    store.close()
    assert not staging.exists()


def test_failed_v2_write_does_not_replace_existing_final(tmp_path):
    path = tmp_path / "pairs.parquet"
    path.write_bytes(b"original")
    invalid = _v2_frame().copy()
    invalid.loc[1, "date"] = "2024-01-03"

    with pytest.raises(ValueError):
        pairing.write_pair_candidates(invalid, path)

    assert path.read_bytes() == b"original"


def test_v2_legacy_view_is_rejected(tmp_path):
    path = tmp_path / "pairs.parquet"
    pairing.write_pair_candidates(_v2_frame(), path)

    with pytest.raises(ValueError, match="legacy_v1"):
        pairing.read_pair_candidates(path, view="legacy_v1")


def test_v2_canonical_fingerprint_ignores_batch_and_row_group_layout(tmp_path):
    first = tmp_path / "first.parquet"
    second = tmp_path / "second.parquet"
    pairing.write_pair_candidates(_v2_frame(), first)
    pq.write_table(pq.read_table(first), second, row_group_size=1)

    fingerprints = {
        pairing.pair_candidate_fingerprint(first, batch_size=1),
        pairing.pair_candidate_fingerprint(first, batch_size=100),
        pairing.pair_candidate_fingerprint(second, batch_size=1),
        pairing.pair_candidate_fingerprint(second, batch_size=100),
    }
    assert len(fingerprints) == 1
    assert next(iter(fingerprints)).startswith("pair_candidate_fingerprint_v2:")
