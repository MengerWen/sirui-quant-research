import gzip
import io
import json
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_raw_consensus_audit import maximum_audit
from algobench.formal_production_audit import daily_production_audit
from algobench.formal_exactness import frame_exactness_identity, identities_sha256
from _szse344_cpp_order_recovery import (
    make_order_permutation, read_order_permutation, restore_order_permutation, restore_signed_stock_sequence_order,
)
from probe_szse344_cpp_pages import (
    compare_opening_attribution, find_tied_input_order, native_stock_output_identities, reference_opening_attribution,
)
import run_szse344_cpp_aux_day as day_run
from run_szse344_cpp_aux_day import exact_panel_difference


def test_bundled_depth_keeps_math_sources_and_arrow_notices_after_relocation(tmp_path, monkeypatch):
    import probe_szse344_cpp_pages as pages
    wheel = tmp_path / "site-packages"
    library = wheel / "pyarrow" / "libarrow.so.2500"
    library.parent.mkdir(parents=True)
    library.write_bytes(b"arrow")
    notices = wheel / f"pyarrow-{pa.__version__}.dist-info" / "licenses"
    notices.mkdir(parents=True)
    for name in ("LICENSE.txt", "NOTICE.txt"):
        (notices / name).write_text(name, encoding="utf-8")
    math = tmp_path / "source"
    assembly = math / "linux" / "avx512" / "exp.s"
    assembly.parent.mkdir(parents=True)
    assembly.write_bytes(b"math")
    (math / "LICENSE").write_bytes(b"license")
    expected = {name: pages.sha256(math / name) for name in ("LICENSE", "linux/avx512/exp.s")}
    monkeypatch.setattr(pages, "DEPTH_SVML_FILES", expected)
    output = tmp_path / "build"
    output.mkdir()
    local, source, licenses = pages.bundle_depth_dependencies(output, library, math)
    moved = output.rename(tmp_path / "installed")
    assert pages.sha256(moved / local.name) == pages.sha256(library)
    assert {name: pages.sha256(moved / source.name / name) for name in expected} == expected
    assert licenses == {name: pages.sha256(moved / name) for name in ("ARROW-LICENSE.txt", "ARROW-NOTICE.txt")}


@pytest.mark.parametrize("compact", [False, True])
def test_segmented_stock_payload_has_the_same_wire_bytes_and_input_signatures(compact):
    day, code = "2026-03-19", "300658"
    stock = day_run.empty_stock(day, code)
    tables = {name: getattr(stock, name) for name in day_run.TABLES}
    order = pd.DataFrame(dict(seq=[1, 2], channel_no=[1, 1], code=[code, code], qty=[100, 200], price=[1000, 2000],
        data_time=pd.to_datetime([day + " 09:30:01", day + " 09:30:02"]), side=["B", "S"], order_id=[1, 2],
        ord_type=["2", "2"]))
    columns = day_run.FORMAL_L2_COLUMNS_BY_TABLE["order"]
    tables["order"] = order[list(columns)]
    original, pages, identities = day_run.envelope(tables, day, code, 1, compact=compact)
    segments, segment_pages, segment_identities = day_run.envelope(tables, day, code, 1, compact=compact, segments=True)
    wire = io.BytesIO()
    wire.writelines(segments)
    assert wire.getvalue() == original
    assert pages == segment_pages and identities == segment_identities


@pytest.mark.parametrize("context_codes", [(), ("002194", "002196")])
def test_input_retry_skips_native_scoring_for_wrong_signature(monkeypatch, context_codes):
    code = "002195"
    identities = {"trade": {"rows": 229665}}

    class Input(io.BytesIO):
        def write(self, data):
            pytest.fail("input outside the signed retry identity reached the native scorer")

    consumer = SimpleNamespace(driver="native", parallel_iceberg=False, trace_input_codes=set())
    settings = SimpleNamespace(compute_workers=11, streaming_compute_workers_after_extraction=15,
        streaming_memory_budget_bytes=1 << 34, parser_threads_per_stream=4)
    proc = SimpleNamespace(stdin=Input(), stdout=io.BytesIO(), wait=lambda: 0)
    tables = dict.fromkeys(day_run.TABLES) | {"trade": pd.DataFrame({"seq": [1]})}
    items = [SimpleNamespace(code=value, **tables) for value in sorted((*context_codes, code))]
    monkeypatch.setattr(day_run.subprocess, "Popen", lambda *args, **kwargs: nullcontext(proc))
    transport = {"trade": object()}

    def read(*args, popen_factory_by_table, **kwargs):
        assert popen_factory_by_table is transport
        return iter(items)

    monkeypatch.setattr(day_run, "iter_raw_day_by_code", read)

    def digest(tables, day, observed, page_rows, **kwargs):
        assert observed == code
        return b"stock", {}, identities

    monkeypatch.setattr(day_run, "envelope", digest)
    actual = day_run.native_stock_stream(consumer, None, "2026-01-09", {code}, settings, [],
        required_input_hashes={code: "a" * 64}, context_codes=context_codes, popen_factory_by_table=transport)
    assert actual == {code: {"input_tables": identities, "native_compute_skipped": True}}


def test_full_publication_requires_independent_stock_matching_counts():
    inputs = {"uncovered_nonempty": []}
    maxima = {"stocks_without_signed_arrays": 0}
    matching = {"stocks_without_signed_counts": 0}
    f40 = {"stocks_without_signed_edges": 0}
    methods = {"differing_stocks": 0}
    assert day_run.complete_signed_stock_audits(inputs, maxima, matching, f40, methods)
    assert not day_run.complete_signed_stock_audits(inputs, maxima, None, f40, methods)
    assert not day_run.complete_signed_stock_audits(
        inputs, maxima, {"stocks_without_signed_counts": 1}, f40, methods)


@pytest.mark.parametrize("table", ["order", "trade"])
def test_signed_table_permutation_reproduces_the_ordered_rows(tmp_path, table):
    frame = pd.DataFrame({"channel_no": [2, 1, 2], "seq": [13, 9, 6], "qty": [2, 4, 7]})
    expected = frame_exactness_identity(frame)
    signature = identities_sha256({table: expected})
    chosen = dict(date="2024-12-30", code="000721", reference_sha256="a" * 64)
    document = make_order_permutation(frame, **chosen, expected_input_sha256=signature, expected_order=expected, table=table)
    path = tmp_path / "order-permutation.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    readback = read_order_permutation(path, date=chosen["date"], reference_sha256=chosen["reference_sha256"],
                                     codes={chosen["code"]})
    assert readback["table"] == table
    other = frame.iloc[[1, 2, 0]].reset_index(drop=True)
    assert frame_exactness_identity(other) != expected
    pd.testing.assert_frame_equal(restore_order_permutation(other, readback), frame)
    other.loc[0, "qty"] += 1
    assert restore_order_permutation(other, readback) is None
    document["canonical_ranks"][0] = document["canonical_ranks"][1]
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="cover each signed row"):
        read_order_permutation(path, date=chosen["date"], reference_sha256=chosen["reference_sha256"], codes={chosen["code"]})


def test_signed_sequence_order_requires_the_full_stock_signature():
    expected = pd.DataFrame({"seq": [5, 13, 13], "channel_no": [2, 3, 1], "qty": [7, 4, 2]})
    incoming = expected.iloc[[1, 0, 2]].reset_index(drop=True)
    trade = frame_exactness_identity(pd.DataFrame({"seq": [7], "qty": [1]}))
    signature = identities_sha256({"order": frame_exactness_identity(expected), "trade": trade})
    identities = {"order": frame_exactness_identity(incoming), "trade": trade}

    pd.testing.assert_frame_equal(restore_signed_stock_sequence_order({"order": incoming}, identities, signature)["order"], expected)
    assert restore_signed_stock_sequence_order({"order": incoming}, {**identities, "trade": {"rows": 1}}, signature) == {}
    changed = incoming.copy()
    changed.loc[0, "qty"] += 1
    assert restore_signed_stock_sequence_order({"order": changed}, identities, signature) == {}
    signed_tables = {"order": frame_exactness_identity(expected), "trade": frame_exactness_identity(expected)}
    recovered = restore_signed_stock_sequence_order({"order": incoming, "trade": incoming},
        {"order": frame_exactness_identity(incoming), "trade": frame_exactness_identity(incoming)},
        identities_sha256(signed_tables))
    assert set(recovered) == signed_tables.keys()
    pd.testing.assert_frame_equal(recovered["trade"], expected)


def test_native_days_overlap_only_after_stock_phase(monkeypatch):
    first_ready, second_started, first_finished = Event(), Event(), Event()

    def run(command, *, on_stocks_ready):
        if command == "first":
            assert not second_started.is_set()
            first_ready.set()
            on_stocks_ready()
            assert second_started.wait(5)
            first_finished.set()
            return 0
        assert first_ready.is_set() and not first_finished.is_set()
        second_started.set()
        on_stocks_ready()
        return 1

    monkeypatch.setattr(day_run, "main", run)
    assert day_run.run_days(["first", "second"], overlap_after_stocks=True) == [0, 1]


def test_native_days_do_not_start_next_day_on_stock_phase_failure(monkeypatch):
    started = []

    def run(command, *, on_stocks_ready):
        started.append(command)
        raise ValueError("stock phase failed")

    monkeypatch.setattr(day_run, "main", run)
    with pytest.raises(ValueError, match="stock phase failed"):
        day_run.run_days(["first", "second"], overlap_after_stocks=True)
    assert started == ["first"]


@pytest.mark.parametrize("different_stock_pool", [False, True])
def test_signed_reference_index_checks_pool_and_restores_stock_evidence(tmp_path, different_stock_pool):
    day = "2026-03-19"
    codes = ("002085", "300658")
    reference_hash = "a" * 64
    baseline = dict(date=day, merged_receipt_sha256="b" * 64)
    f40_edges = {code: dict(row_count=0, logical_fingerprint="f" * 64) for code in codes}
    evidence = dict(exactness=[dict(code=codes[0], input_tables_sha256="c" * 64)],
                    calibration=dict(manifests=[dict(stable=dict(entries=dict(f40_matching_edges=f40_edges)))]))
    index = dict(schema="szse344-reference-stock-index-experiment-v1", date=day,
                 reference_sha256=reference_hash, merged_receipt_sha256=baseline["merged_receipt_sha256"],
                 stock_keys_sha256=day_run.content_hash(codes[:1] if different_stock_pool else codes),
                 evidence=evidence, maxima={codes[0]: [["f", 1, [0.0]]]}, matches={codes[0]: {"f40_matches": 0}})
    source = tmp_path / "source.json.gz"
    source.write_bytes(gzip.compress(json.dumps(index).encode()))
    receipt = tmp_path / "reference-index.json"
    digest = day_run.sha256(source)
    receipt.write_text(json.dumps(dict(path=str(source), date=day, reference_sha256=reference_hash,
                                       sha256=digest, bytes=source.stat().st_size)), encoding="utf-8")

    def stage_verified(path, destination, *, expected_sha256, maximum_bytes):
        assert path == source and expected_sha256 == digest and maximum_bytes == source.stat().st_size
        return destination.write_bytes(path.read_bytes())

    mirror = SimpleNamespace(hot_root=tmp_path, publisher=SimpleNamespace(target=str, stage_verified=stage_verified))
    args = (receipt, baseline, reference_hash, codes, mirror)
    if different_stock_pool:
        with pytest.raises(ValueError, match="accepted panel or stock pool"):
            day_run.read_signed_reference_index(*args)
    else:
        (restored, maxima, matches, _), identity = day_run.read_signed_reference_index(*args)
        assert restored == evidence and maxima == {codes[0]: {("f", 1): [0.0]}} and matches == index["matches"]
        assert identity["sha256"] == digest


@pytest.mark.parametrize("infer_string", [False, True])
def test_f40_persisted_only_arrow_digest_matches_complete_audit(infer_string):
    from algobench.formal_derived_fragments import (
        OwnedRawBankAuditInput, persisted_raw_bank_audit_fingerprint, prepare_raw_bank_audit,
    )

    kind = "f40_matching_edges"
    order = pa.array([31, 8, 9, 2, 17, 30], type=pa.int64())
    weights = pa.array([0., -0., np.nextafter(0., 1.), 0.7, np.nextafter(0.7, 1.), np.nan])
    table = pa.table(dict(episode_id=order, replacement_order_id=order, W=weights,
                          episode_end_seq=order, replacement_submit_seq=order, source_order_id=order))
    table = pa.concat_tables([table.slice(0, 2), table.slice(2)]).slice(1)
    larger = pa.table({field.name: np.resize(table[field.name].to_numpy(), 32769) for field in table.schema},
                      schema=table.schema)
    with pd.option_context("future.infer_string", infer_string):
        for batch in (table, table.slice(0, 0), larger):
            evidence = OwnedRawBankAuditInput(kind, batch)
            kwargs = dict(date="2026-03-19", code="002085")
            original, _, _ = prepare_raw_bank_audit(kind, evidence, **kwargs)
            direct, projection, projection_id = prepare_raw_bank_audit(kind, evidence, persisted_only=True, **kwargs)
            assert direct.logical_fingerprint == original.logical_fingerprint
            assert persisted_raw_bank_audit_fingerprint(kind, evidence, **kwargs) == original.logical_fingerprint
            assert projection is None and projection_id is None


@pytest.mark.parametrize("changed", [np.nextafter(0.5, 1.0), np.nan, -0.0])
def test_panel_comparison_identifies_a_changed_bit_or_missing_value(changed):
    value = 0.0 if changed == 0.0 else 0.5
    expected = pd.DataFrame({"date": ["2026-03-19"], "code": ["002085"], "factor": [value]})
    actual = expected.copy()
    assert exact_panel_difference(expected, actual, ["factor"], detailed=True) is None
    actual.loc[0, "factor"] = changed
    difference = exact_panel_difference(expected, actual, ["factor"], detailed=True)
    assert difference["code"] == "002085"
    assert difference["column"] == "factor"
    assert difference["differing_positions"] == 1
    assert difference["expected_bits"] != difference["actual_bits"]


def test_stored_panel_comparison_distinguishes_valid_nan_from_null(tmp_path):
    reference = tmp_path / "reference.parquet"
    candidate = tmp_path / "candidate.parquet"
    keys = {"date": ["2026-03-19"], "code": ["002085"]}
    pq.write_table(pa.table(dict(keys, factor=pa.array([None], type=pa.float64()))), reference)
    pq.write_table(pa.table(dict(keys, factor=pa.array([float("nan")], type=pa.float64()))), candidate)
    artifact = {"path": reference, "sha256": day_run.sha256(reference)}
    count, difference = day_run.compare_stored_panel(
        SimpleNamespace(publisher=None), artifact, candidate, ["002085"], ["factor"], detailed=True)
    assert count == 1
    assert difference == dict(date="2026-03-19", code="002085", column="factor",
                              expected_null=True, actual_null=False)


def test_input_order_comparison_checks_edge_weight_independently_of_stage_time():
    def packet(weight, stage_time):
        batch = pa.RecordBatch.from_pydict(dict(
            factors=[0.5], proxies=[0.4], order_maxima=[37],
            matching=[[{"f40_matches": 1, "f40_assignment_nanoseconds": stage_time}]],
            f40_matching_edges=[[{"order_id": 2**53 + 1, "W": weight}]],
            cancel=[0.2], depth=[0.3]))
        target = pa.BufferOutputStream()
        with pa.ipc.new_stream(target, batch.schema) as writer:
            writer.write_batch(batch)
        return native_stock_output_identities(target.getvalue())

    original = packet(0.5, 103)
    assert packet(0.5, 108) == original
    changed = packet(np.nextafter(0.5, 1.0), 108)
    assert [column for column in original if original[column] != changed[column]] == ["f40_matching_edges"]


def test_tied_order_search_recovers_the_exact_historical_identity_without_editing_values():
    order = pd.DataFrame(dict(channel_no=[1, 1, 1], seq=[1, 1, 2],
                              order_id=[2**53 + 1, 2**53 + 2, 2**53 + 3]))
    accepted = order.iloc[[1, 0, 2]].reset_index(drop=True)
    target = identities_sha256({"order": frame_exactness_identity(accepted)})
    result, variant = find_tied_input_order({"order": order}, target)
    assert result["swap"] == dict(table="order", positions=[0, 1])
    pd.testing.assert_frame_equal(variant["order"], accepted)
    assert order.order_id.iat[0] == 2**53 + 1


def test_order_attribution_detects_changed_tied_members_with_the_same_maxima_and_counts():
    order_ids = np.array([2**53 + 1, 2**53 + 3], dtype=np.int64)
    selected = np.ones(len(order_ids), dtype=bool)
    observed = {name: selected for name in ("a", "b")}
    columns = {"a": np.array([0.7, 0.7]), "b": np.array([0.7, 0.5])}
    original = maximum_audit(order_ids, ("a", "b"), columns, observed, selected, {"buy": selected})
    columns["b"] = columns["b"][::-1]
    changed = maximum_audit(order_ids, ("a", "b"), columns, observed, selected, {"buy": selected})
    expected = reference_opening_attribution({"all": original})
    actual = reference_opening_attribution({"all": changed})
    differences = compare_opening_attribution(actual, expected)
    assert len(differences) == 1 and differences[0]["side"] == "buy"
    left, right = differences[0]["reference"], differences[0]["native"]
    assert left["observable_count"] == right["observable_count"] == 2
    assert left["positive_count"] == right["positive_count"] == 2
    assert left["order_winner_sha256"] != right["order_winner_sha256"]


def test_native_production_method_compares_the_signed_record_and_preserves_its_receipt(monkeypatch):
    day, code = "2026-03-19", "002085"
    counts = dict(nodes=12, censored_nodes=1, positive_count_numerator=4.0,
                  censored_positive_count_numerator=0.25)
    expected = daily_production_audit(dict(date=day, expected_codes=[code], available_codes=[code],
        no_evidence_codes=[], stock_proxy_bank_telemetry=[dict(code=code, special_positive_gap_edges=2,
            aggressive_censoring=dict(**counts, specification_id="f26_adjacent_v2",
                observation="strict_lt_fixed_3.11_seconds", message_axis="S"))]), market="XSHE")
    pointer = {"path": "/accepted/acceptance.json", "sha256": "a" * 64}
    monkeypatch.setattr(day_run, "read_accepted_day_audit", lambda mirror, day: (expected, pointer))
    payload = {code: dict(raw_rows=50, sources=dict(matching=dict(**counts, special_positive_gap_edges=2)))}
    native, summary = day_run.compare_production_audit(object(), day, payload)
    assert native == expected
    assert summary["differing_stocks"] == 0
    assert summary["reference_artifact"] == pointer
    payload[code]["sources"]["matching"]["censored_nodes"] = 2
    _, summary = day_run.compare_production_audit(object(), day, payload)
    assert summary["discrepancies"] == {code: {"censored_nodes": [1, 2]}}


def test_heavy_workspaces_reserve_bounded_memory_for_both_stock_drivers():
    stock, budgets = day_run.stock_workspace_option("300059:32768:16384")
    consumer = day_run.AuxiliaryConsumer("experiment", True, memory_bytes_per_input_row=20_000,
        stock_workspace={stock: budgets})
    heavy = SimpleNamespace(code=stock, input_rows=992_730)
    ordinary = SimpleNamespace(code="000001", input_rows=10_000)
    assert consumer.workspace(heavy) == (32 * 1024**3, 16 * 1024**3)
    assert consumer.estimated_stock_bytes(heavy) == 34 * 1024**3
    assert consumer.estimated_stock_bytes(ordinary) == 200_000_000


def test_compact_depth_payload_matches_formal_source_columns():
    from probe_szse344_cpp_pages import envelope, synthetic
    from algobench.formal_depth_source import QUERY_COLUMNS
    day, code = "2024-12-30", "001391"
    tables = synthetic(day, code)
    narrow = {kind: table.loc[:, list(QUERY_COLUMNS[kind])] for kind, table in tables.items()}
    raw = envelope(tables, day, code, 1, compact=True)
    projected = envelope(narrow, day, code, 1, compact=True)
    import struct
    def read_tables(payload):
        source = io.BytesIO(payload)
        assert len(source.read(struct.calcsize("<8s6sq"))) == struct.calcsize("<8s6sq")
        result = []
        for _ in tables:
            length, = struct.unpack("<q", source.read(8))
            result.append(pa.ipc.open_stream(source.read(length)).read_all())
        assert source.read() == b""
        return result
    assert raw[1] == projected[1]
    assert all(a.equals(b, check_metadata=False) for a, b in zip(read_tables(raw[0]), read_tables(projected[0]), strict=True))
    assert envelope(narrow, day, code, 1, compact=True, record_identities=False) == (*projected[:2], {})
    assert all(raw[2][kind]["rows"] == projected[2][kind]["rows"] for kind in tables)
    with pytest.raises((ValueError, KeyError)):
        envelope(narrow, day, code, 1)
    with pytest.raises(ValueError, match="ownership|stock"):
        envelope(narrow, day, "000001", 1, compact=True)


def test_formal_depth_packet_keeps_native_order_counts_and_sparse_reasons():
    from algobench.formal_opening_depth_native import REASONS, depth_rows
    from algobench.depth_match_registry import depth_match_columns
    table = dict(factor_index=list(range(24)), orders=[3] * 24, side_orders=[2, 1] * 12,
                 observable=[2, 1] * 12, numerator=[1.] * 24, entropy=[np.nan] * 23 + [-0.],
                 value=[1/3] * 24, **{reason: [0] * 24 for reason in REASONS})
    table["book_unknown"][0] = 2
    table["observable"][0] = 0
    table["value"][0] = np.nan
    panel, audit = depth_rows(table.__getitem__, "2024-12-30", "001391", include_empty_fields=False)
    assert list(panel) == ["date", "code", *depth_match_columns()] and np.isnan(panel["dm01_exact_buy"])
    assert audit["N"] == 3 and audit["dm01_exact_buy__reason__book_unknown"] == 2
    assert "dm01_exact_sell__reason__book_unknown" not in audit
    assert "dm01_exact_buy__entropy" not in audit and np.signbit(audit["dm12_persistent_sell__entropy"])
    _, wide = depth_rows(table.__getitem__, "2024-12-30", "001391", include_empty_fields=True)
    assert wide["dm01_exact_sell__reason__book_unknown"] == 0 and np.isnan(wide["dm01_exact_buy__entropy"])
    table["observable"][0] = 1
    with pytest.raises(ValueError, match="missing counts"):
        depth_rows(table.__getitem__, "2024-12-30", "001391", include_empty_fields=False)
