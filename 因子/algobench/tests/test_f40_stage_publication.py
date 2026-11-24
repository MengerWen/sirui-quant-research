import hashlib
from pathlib import Path
import shutil

import pytest

from algobench import formal_f40_stages as facts
from test_formal_f40_stages import write_source


class Publication:
    def __init__(self, corrupt=False):
        self.corrupt = corrupt
        self.uploaded = []

    def upload(self, source, target):
        self.uploaded.append((source, target))
        shutil.copyfile(source, target)

    def readback_sha256(self, target):
        return "0" * 64 if self.corrupt else hashlib.sha256(target.read_bytes()).hexdigest()


@pytest.mark.parametrize('positions', [[0, 1, 2, 3], [0, 2, 1, 3], [0, 1]])
def test_f40_kind_reader_preserves_contiguous_interleaved_and_empty_blocks(positions):
    import pandas as pd

    table = facts.pa.table({'kind': ['order', 'order', 'episode', 'episode'],
                            'order_id': [2**53 + 1, 2**53 + 2, None, None],
                            'episode_weight': [None, None, -0., .5]}).take(positions)
    counts = (('order', 2), ('episode', len(positions) - 2))
    result = facts._f40_kind_frames(table, counts)
    for current, (kind, _) in zip(result, counts, strict=True):
        column, = (name for name in table.column_names if name.startswith(kind + '_'))
        expected = table.select([column]).filter(facts.pc.equal(table['kind'], kind)).to_pandas()
        expected.columns = [column.removeprefix(kind + '_')]
        pd.testing.assert_frame_equal(expected, current, check_exact=True)


@pytest.mark.parametrize("corrupt", [False, True])
def test_archive_uses_verified_object_publication_before_releasing_sources(tmp_path, corrupt):
    source, row = write_source(tmp_path / "local" / "facts")
    publication = Publication(corrupt)
    target = tmp_path / "persistent" / "episodes.tar"
    if corrupt:
        with pytest.raises(ValueError, match="readback mismatch"):
            facts.archive_f40_sources(source.parent, target, [row], object_publication=publication)
        assert source.is_file()
        assert (source.parent.parent / "f40_sources.tar").is_file()
    else:
        receipt = facts.archive_f40_sources(source.parent, target, [row], object_publication=publication)
        assert receipt["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
        assert receipt["bytes"] == target.stat().st_size
        assert not source.exists()
        with facts.local_f40_sources(target.parent / "manifest.json", {"sources": [row], "archive": receipt}) as local:
            facts.read_f40_source(local / row["file"], row)
    assert publication.uploaded[0][1] == target


@pytest.mark.parametrize("corrupt", [False, True])
def test_stage_arrays_and_sorted_scientific_audit_use_complete_readback(tmp_path, monkeypatch, corrupt):
    import json
    import sys
    import numpy as np
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    import calibrate_open5m_f40_stages as calibration
    from algobench.formal_calibration_quantiles import WeightedSupportRun
    publication = Publication(corrupt)
    monkeypatch.setattr(calibration.ObjectPublication, "for_path", lambda path: publication)
    run = WeightedSupportRun(np.array([.25, .5]), np.array([.5, .5]), 7)
    audits = {"000002": {"code": "000002", "matching_sha256": "second"},
              "000001": {"code": "000001", "matching_sha256": "first"}}
    if corrupt:
        with pytest.raises(ValueError, match="readback mismatch"):
            calibration._publish_stage_outputs(tmp_path, {"lambda40": run}, audits)
    else:
        hashes = calibration._publish_stage_outputs(tmp_path, {"lambda40": run}, audits)
        assert hashes == tuple(hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
                               for name in ("supports.npz", "stock_audit.jsonl"))
        with np.load(tmp_path / "supports.npz", allow_pickle=False) as arrays:
            assert arrays["lambda40_values"].tobytes() == run.values.tobytes()
            assert arrays["lambda40_weights"].tobytes() == run.weights.tobytes()
        assert [json.loads(line) for line in (tmp_path / "stock_audit.jsonl").read_text().splitlines()] == [audits[key] for key in sorted(audits)]
    assert len(publication.uploaded) == 2


def test_single_thread_prepared_conversion_preserves_parquet_identity(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    source, row = write_source(tmp_path / "source")
    parameters = StructuralCalibrationParameters()
    arrow = facts.pa
    calls = []

    def convert(frame, **kwargs):
        calls.append(kwargs["nthreads"])
        return arrow.Table.from_pandas(frame, **kwargs)

    def reference(frame, **kwargs):
        return arrow.Table.from_pandas(frame, **{**kwargs, "nthreads": None})

    outputs = [tmp_path / name / "000001.parquet" for name in ("reference", "actual")]
    for path in outputs:
        path.parent.mkdir()
    kwargs = dict(concat_tables=arrow.concat_tables, int64=arrow.int64)
    monkeypatch.setattr(facts, "pa", SimpleNamespace(Table=SimpleNamespace(from_pandas=reference), **kwargs))
    expected = facts.prepare_f40_source((str(source), row, parameters, str(outputs[0])))
    monkeypatch.setattr(facts, "pa", SimpleNamespace(Table=SimpleNamespace(from_pandas=convert), **kwargs))
    actual = facts.prepare_f40_source((str(source), row, parameters, str(outputs[1])))
    assert calls == [1, 1]
    assert actual == expected
    assert outputs[0].read_bytes() == outputs[1].read_bytes()


@pytest.mark.parametrize("tamper", [False, True])
def test_streamed_prepared_archive_binds_complete_episode_receipts(tmp_path, tamper):
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    source, row = write_source(tmp_path / "source")
    directory = tmp_path / "prepared"
    directory.mkdir()
    parameters = StructuralCalibrationParameters()
    capture = facts.StreamingF40Archive(directory, tmp_path / "episodes.tar", prepared_sources=True)
    try:
        prepared = facts.prepare_f40_source((str(source), row, parameters, str(directory / row["file"])))
        if tamper:
            prepared["episodes"] += 1
            with pytest.raises(ValueError, match="members differ"):
                capture.finish([prepared])
        else:
            archive = capture.finish([prepared])
            with facts.local_f40_sources(tmp_path / "manifest.json", {"sources": [prepared], "archive": archive}) as local:
                orders, episodes, _ = facts.read_f40_prepared_source(local / prepared["file"], prepared, parameters)
            assert len(orders) == prepared["orders"] and len(episodes) == prepared["episodes"]
            capture.cleanup_sources()
    finally:
        capture.stop()
        capture._executor.shutdown(wait=True)


def test_fused_anchor_reuses_prepared_frames_with_exact_support_bits(tmp_path):
    from dataclasses import asdict, replace
    import numpy as np
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    source, row = write_source(tmp_path / "source")
    parameters = replace(StructuralCalibrationParameters(), f40_episode_wall_seconds=.3)
    output = tmp_path / "prepared.parquet"
    prepared, (_, _, supports, telemetry) = facts.prepare_f40_source_and_anchor((str(source), row, parameters, str(output)))
    _, _, expected, audit = facts.collect_f40_stage((str(output), prepared, "anchor", asdict(parameters), 1.))
    assert telemetry == audit
    for name, run in supports.items():
        assert run.eligible_observations == expected[name].eligible_observations
        for field in ("values", "weights"):
            assert getattr(run, field).tobytes() == getattr(expected[name], field).tobytes()
