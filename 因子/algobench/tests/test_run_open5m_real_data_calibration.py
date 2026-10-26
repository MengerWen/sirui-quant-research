from __future__ import annotations

import importlib.util
import errno
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_calibration_quantiles import reduce_stock_day
from algobench.formal_calibration_statistics import PARAMETER_GROUP_IDS, STATISTICS_SCHEMA_VERSION
from algobench.formal_structural_calibration import GROUPED_SUPPORT_IDS, SUPPORT_IDS


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/run_open5m_real_data_calibration.py"
CONFIG = REPO_ROOT / "因子/algobench/configs/formal_real_data_calibration_open5m_2024_2026q2_v2.yaml"


def _load():
    spec = importlib.util.spec_from_file_location("structural_calibration_runner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _config(runner):
    return {
        "input_policy": {
            "labels_and_returns": "forbidden",
            "prior_calibration_results": "forbidden",
        },
        "structural_calibration": {
            "schema_version": runner.RUN_SCHEMA_VERSION,
            "parameter_groups": list(PARAMETER_GROUP_IDS),
            "quantile_mode": "exact_sorted_runs",
        },
    }


def _payload(code: str, value: float = 1.0):
    artifact = reduce_stock_day(np.array([value])).to_artifact(
        weight_level="equal_event_within_stock_day"
    )
    return {
        "date": "2026-04-22",
        "code": code,
        "supports": {name: artifact for name in SUPPORT_IDS},
        "grouped_supports": {
            name: {"XSHE|Main|global": artifact} for name in GROUPED_SUPPORT_IDS
        },
        "rows": {"order": 1, "trade": 2, "cancel": 3, "events": 6},
        "worker_seconds": 1.0,
        "normalize_replay_seconds": 0.5,
        "collect_seconds": 0.25,
    }


def test_v2_config_contains_exactly_nine_parameter_groups() -> None:
    runner = _load()
    raw = runner._load_raw_config(CONFIG)
    assert tuple(raw["structural_calibration"]["parameter_groups"]) == PARAMETER_GROUP_IDS
    source = SCRIPT.read_text(encoding="utf-8")
    assert "CalibrationStageAConsumer" not in source
    assert "FormalFactorEngine" not in source
    sys.path.insert(0, str(REPO_ROOT / "lv2_snapshot_workspace/src"))
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
    plan = runner.structural_query_plan("2026-04-22", ("000001", "300001"), FORMAL_L2_COLUMNS_BY_TABLE)
    assert plan.date == "2026-04-22"
    assert plan.code_range_page_size == 80
    assert plan.table_parallelism == 1
    assert plan.order_by_code_only is False


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        ("2024-01-01", "2024-01-02", "outside"),
        ("2026-06-30", "2026-07-01", "outside"),
        ("2026-01-03", "2026-01-02", "reversed"),
    ],
)
def test_run_contract_rejects_invalid_period(start: str, end: str, message: str) -> None:
    runner = _load()
    with pytest.raises(ValueError, match=message):
        runner.validate_run_contract(
            start_date=start,
            end_date=end,
            output_root=Path("output"),
            scratch_root=Path("scratch"),
            requested_revision="a" * 40,
            actual_revision="a" * 40,
            config=_config(runner),
        )


def test_run_contract_fails_closed_on_revision_paths_and_input_policy(tmp_path: Path) -> None:
    runner = _load()
    common = dict(
        start_date="2026-04-22",
        end_date="2026-04-22",
        requested_revision="a" * 40,
        actual_revision="a" * 40,
        config=_config(runner),
        mode="single-day-benchmark",
    )
    with pytest.raises(ValueError, match="revision"):
        runner.validate_run_contract(
            **{**common, "requested_revision": "b" * 40},
            output_root=tmp_path / "out",
            scratch_root=tmp_path / "scratch",
        )
    with pytest.raises(ValueError, match="distinct"):
        runner.validate_run_contract(
            **common, output_root=tmp_path / "same", scratch_root=tmp_path / "same"
        )
    bad = _config(runner)
    bad["input_policy"]["labels_and_returns"] = "allowed"
    with pytest.raises(ValueError, match="labels"):
        runner.validate_run_contract(
            **{**common, "config": bad},
            output_root=tmp_path / "out",
            scratch_root=tmp_path / "scratch",
        )


def test_partition_conserves_success_and_no_evidence() -> None:
    runner = _load()
    tasks = (
        SimpleNamespace(date="2026-04-22", code="000001", status="done", error=""),
        SimpleNamespace(date="2026-04-22", code="000002", status="no_evidence", error=""),
    )
    available, absent = runner.partition_tasks(
        tasks, expected_codes_by_date={"2026-04-22": ("000001", "000002")}
    )
    assert available["2026-04-22"] == [tasks[0]]
    assert absent["2026-04-22"] == ("000002",)
    with pytest.raises(RuntimeError, match="failed"):
        runner.partition_tasks(
            (SimpleNamespace(date="2026-04-22", code="000001", status="failed", error="boom"),),
            expected_codes_by_date={"2026-04-22": ("000001",)},
        )


def test_partition_treats_scheduler_empty_stock_day_as_no_evidence() -> None:
    runner = _load()
    task = SimpleNamespace(
        date="2026-04-22",
        code="000609",
        status="skipped_no_data",
        error="no rows for the explicit stock-day scope",
    )

    available, absent = runner.partition_tasks(
        (task,), expected_codes_by_date={"2026-04-22": ("000609",)}
    )

    assert available["2026-04-22"] == []
    assert absent["2026-04-22"] == ("000609",)


def test_worker_payload_merge_is_compact_exact_and_equal_stock_day() -> None:
    runner = _load()
    identity = {
        "business_revision": "a" * 40,
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "universe_hash": "d" * 64,
        "input_fingerprint": "e" * 64,
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    pack = runner.merge_worker_payloads(
        [_payload("000001", 1.0), _payload("000002", 3.0)],
        day="2026-04-22",
        identity=identity,
        expected_stock_days=2,
        no_evidence_codes=(),
    )
    assert tuple(pack["parameter_groups"]) == PARAMETER_GROUP_IDS
    decoded = pack["supports"][SUPPORT_IDS[0]]
    assert isinstance(decoded, runner.WeightedSupportRun)
    assert decoded.values.tolist() == [1.0, 3.0]
    assert decoded.weights.tolist() == [0.5, 0.5]
    assert sorted(pack["stock_supports"][GROUPED_SUPPORT_IDS[0]]) == [
        "000001",
        "000002",
    ]
    assert all(row["collector_status"] == "complete" for row in pack["coverage"].values())


@pytest.mark.parametrize("cross_device", [False, True])
def test_day_pack_atomic_receipt_and_resume_identity(tmp_path: Path, monkeypatch, cross_device) -> None:
    runner = _load()
    replace = runner.os.replace
    if cross_device:
        def publish(source, target):
            if Path(source).parent.name == "pending":
                raise OSError(errno.EXDEV, "cross device")
            return replace(source, target)
        monkeypatch.setattr(runner.os, "replace", publish)
    identity = {
        "business_revision": "a" * 40,
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "universe_hash": "d" * 64,
        "input_fingerprint": "e" * 64,
        "statistics_schema_version": STATISTICS_SCHEMA_VERSION,
    }
    pack = runner.merge_worker_payloads(
        [_payload("000001")], day="2026-04-22", identity=identity,
        expected_stock_days=1, no_evidence_codes=(),
    )
    paths = runner.commit_day_pack(
        pack, output_root=tmp_path / "out", scratch_root=tmp_path / "scratch"
    )
    assert paths.pack_path.suffix == ".arrow"
    assert paths.pack_path.read_bytes().startswith(b"ARROW1")
    assert not list(paths.pack_path.parent.glob("*.pending"))
    assert not list((tmp_path / "scratch" / "pending").iterdir())
    receipt = json.loads(paths.receipt_path.read_text(encoding="utf-8"))
    expected = {key: receipt[key] for key in runner.RESUME_IDENTITY_FIELDS}
    loaded = runner.load_reusable_day_pack(
        paths.pack_path, paths.receipt_path, expected_identity=expected
    )
    assert loaded is not None
    decoded = runner.WeightedSupportRun.from_artifact(
        loaded["supports"][SUPPORT_IDS[0]]
    )
    expected_run = pack["supports"][SUPPORT_IDS[0]]
    np.testing.assert_array_equal(decoded.values, expected_run.values)
    np.testing.assert_array_equal(decoded.weights, expected_run.weights)
    assert set(loaded["stock_supports"]) == set(GROUPED_SUPPORT_IDS)
    assert receipt["business_revision"] == "a" * 40
    revision_mismatch = dict(expected)
    revision_mismatch["business_revision"] = "f" * 40
    assert runner.load_reusable_day_pack(
        paths.pack_path,
        paths.receipt_path,
        expected_identity=revision_mismatch,
    ) is None
    expected["universe_hash"] = "0" * 64
    assert runner.load_reusable_day_pack(
        paths.pack_path, paths.receipt_path, expected_identity=expected
    ) is None


def test_cross_device_publication_verifies_staged_bytes_before_replacing(tmp_path, monkeypatch):
    runner = _load()
    pack_path = runner.daily_artifact_paths(tmp_path / "out", "2026-04-22").pack_path
    pack_path.parent.mkdir(parents=True)
    pack_path.write_bytes(b"previous verified package")
    monkeypatch.setattr(runner, "_write_day_pack_arrow", lambda pack, path: path.write_bytes(b"new package"))
    replace = runner.os.replace
    def publish(source, target):
        if Path(source).parent.name == "pending":
            raise OSError(errno.EXDEV, "cross device")
        return replace(source, target)
    monkeypatch.setattr(runner.os, "replace", publish)
    monkeypatch.setattr(runner.shutil, "copyfileobj", lambda source, target, length: target.write(b"corrupt package"))
    with pytest.raises(RuntimeError, match="staged day pack"):
        runner.commit_day_pack({"date": "2026-04-22"}, output_root=tmp_path / "out", scratch_root=tmp_path / "scratch")
    assert pack_path.read_bytes() == b"previous verified package"
    assert not list(pack_path.parent.glob("*.pending"))
    assert not list((tmp_path / "scratch" / "pending").iterdir())


@pytest.mark.parametrize("corruption", ["none", "fact", "transport"])
def test_concurrent_day_publication_binds_only_verified_f40_facts(tmp_path, monkeypatch, corruption):
    from test_formal_f40_stages import write_source
    runner = _load()
    source_root = tmp_path / "hot" / "sources"
    _, source = write_source(source_root)
    if corruption == "fact":
        source["sha256"] = "0" * 64
    manifest = {"date": "2026-04-22", "sources": [source]}
    pack = runner.merge_worker_payloads([_payload("000001")], day="2026-04-22",
        identity={"business_revision": "a" * 40, "calculation_contract_hash": "b" * 64,
            "config_hash": "c" * 64, "universe_hash": "d" * 64, "input_fingerprint": "e" * 64,
            "statistics_schema_version": STATISTICS_SCHEMA_VERSION},
        expected_stock_days=1, no_evidence_codes=())
    pack_started = threading.Event()
    original = runner._prepare_f40_day_sources
    def publish(*args):
        assert pack_started.wait(3), "the independent day pack must start before F40 publication finishes"
        return original(*args)
    monkeypatch.setattr(runner, "_prepare_f40_day_sources", publish)
    if corruption == "transport":
        copyfile = runner.shutil.copyfile
        def copy(source, destination):
            if "out" in Path(destination).parts:
                return Path(destination).write_bytes(b"damaged transport")
            return copyfile(source, destination)
        monkeypatch.setattr(runner.shutil, "copyfile", copy)
    def build_pack():
        pack_started.set()
        return pack
    kwargs = dict(output_root=tmp_path / "out", scratch_root=tmp_path / "scratch",
        f40_source_root=source_root, f40_manifest=manifest)
    if corruption == "none":
        published, paths = runner.commit_day_artifacts(build_pack, **kwargs)
        assert published is pack
        receipt = json.loads(paths.receipt_path.read_text())
        assert receipt["f40_sources_sha256"] == runner._sha256_file(paths.pack_path.with_name("f40_sources.json"))
        assert runner.load_reusable_day_pack(paths.pack_path, paths.receipt_path,
            expected_identity={key: receipt[key] for key in runner.RESUME_IDENTITY_FIELDS}) is not None
    else:
        expected = "F40 compact source hash mismatch" if corruption == "fact" else "persisted F40 archive hash mismatch"
        with pytest.raises(ValueError, match=expected):
            runner.commit_day_artifacts(build_pack, **kwargs)
        paths = runner.daily_artifact_paths(kwargs["output_root"], "2026-04-22")
        assert not paths.receipt_path.exists()


def test_scratch_orphans_are_reported_not_silently_accepted(tmp_path: Path) -> None:
    runner = _load()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "scheduler_progress.jsonl").write_text("{}\n", encoding="utf-8")
    (scratch / "orphan.bin").write_bytes(b"x")
    inventory = runner.audit_scratch_files(scratch)
    assert inventory["orphan_files"] == ["orphan.bin"]


def test_f40_transport_overlaps_independent_day_pack_publication(tmp_path, monkeypatch):
    from test_formal_f40_stages import write_source
    runner = _load()
    source_root = tmp_path / "hot" / "sources"
    _, source = write_source(source_root)
    pack = runner.merge_worker_payloads([_payload("000001")], day="2026-04-22",
        identity={"business_revision": "a" * 40, "calculation_contract_hash": "b" * 64,
            "config_hash": "c" * 64, "universe_hash": "d" * 64, "input_fingerprint": "e" * 64,
            "statistics_schema_version": STATISTICS_SCHEMA_VERSION},
        expected_stock_days=1, no_evidence_codes=())
    transport_started = threading.Event()
    pack_waiting = threading.Event()
    original_pack, original_facts = runner.commit_day_pack, runner._persist_f40_day_sources

    def publish_pack(*args, **kwargs):
        pack_waiting.set()
        assert transport_started.wait(3)
        return original_pack(*args, **kwargs)

    def publish_facts(*args, **kwargs):
        assert pack_waiting.wait(3)
        transport_started.set()
        return original_facts(*args, **kwargs)

    monkeypatch.setattr(runner, "commit_day_pack", publish_pack)
    monkeypatch.setattr(runner, "_persist_f40_day_sources", publish_facts)
    _, paths = runner.commit_day_artifacts(lambda: pack, output_root=tmp_path / "out",
        scratch_root=tmp_path / "scratch", f40_source_root=source_root,
        f40_manifest={"date": "2026-04-22", "sources": [source]})
    receipt = json.loads(paths.receipt_path.read_text())
    assert receipt["f40_sources_sha256"] == runner._sha256_file(paths.pack_path.with_name("f40_sources.json"))


@pytest.mark.parametrize('failed', [False, True])
def test_complete_day_receipt_is_written_once_after_fact_publication(tmp_path, monkeypatch, failed):
    from concurrent.futures import Future
    runner = _load()
    day = '2026-04-22'
    pack = runner.merge_worker_payloads([_payload('000001')], day=day,
        identity=dict(business_revision='a'*40, calculation_contract_hash='b'*64,
            config_hash='c'*64, universe_hash='d'*64, input_fingerprint='e'*64,
            statistics_schema_version=STATISTICS_SCHEMA_VERSION), expected_stock_days=1, no_evidence_codes=())
    facts = Future()
    facts.set_exception(ValueError('fact publication failed')) if failed else facts.set_result('f'*64)
    writes = []
    write = runner.atomic_write_json
    def record(path, value):
        if path.name == 'receipt.json':writes.append(value)
        return write(path, value)
    monkeypatch.setattr(runner,'atomic_write_json',record)
    if failed:
        with pytest.raises(ValueError, match='fact publication failed'):
            runner.commit_day_pack(pack, output_root=tmp_path/'out',scratch_root=tmp_path/'scratch',f40_sources_future=facts)
        assert writes == []
    else:
        runner.commit_day_pack(pack, output_root=tmp_path/'out',scratch_root=tmp_path/'scratch',f40_sources_future=facts)
        assert len(writes) == 1 and writes[0]['f40_sources_sha256'] == 'f'*64


@pytest.mark.parametrize("corrupt", [False, True])
def test_native_structural_publication_verifies_objects_before_binding_facts(tmp_path, monkeypatch, corrupt):
    import hashlib
    from test_formal_f40_stages import write_source
    runner = _load()
    output = tmp_path / "out"
    uploaded = []

    class Publication:
        mount_root = str(output)

        def upload(self, source, target):
            assert target.parent.is_dir()
            data = Path(source).read_bytes()
            target.write_bytes(b"damaged" if corrupt and target.name == "f40_sources.tar" else data)
            uploaded.append(target.name)

        def readback_sha256(self, target):
            return hashlib.sha256(target.read_bytes()).hexdigest()

        def read_json(self, target, **kwargs):
            return json.loads(target.read_text())

        def target(self, target):
            return str(target)

        def stage_verified(self, source, target, *, expected_sha256, maximum_bytes):
            data = source.read_bytes()
            assert len(data) <= maximum_bytes
            if hashlib.sha256(data).hexdigest() != expected_sha256:
                raise ValueError("staged object differs")
            target.write_bytes(data)

    publication = Publication()
    monkeypatch.setattr(runner, "_object_publication_for", lambda path:
        publication if output in Path(path).parents else None)
    source_root = tmp_path / "hot" / "sources"
    _, source = write_source(source_root)
    manifest = {"date": "2026-04-22", "sources": [source]}
    pack = runner.merge_worker_payloads([_payload("000001")], day="2026-04-22",
        identity={"business_revision": "a" * 40, "calculation_contract_hash": "b" * 64,
            "config_hash": "c" * 64, "universe_hash": "d" * 64, "input_fingerprint": "e" * 64,
            "statistics_schema_version": STATISTICS_SCHEMA_VERSION},
        expected_stock_days=1, no_evidence_codes=())
    kwargs = dict(output_root=output, scratch_root=tmp_path / "scratch",
        f40_source_root=source_root, f40_manifest=manifest)
    if corrupt:
        with pytest.raises(ValueError, match="publication readback mismatch"):
            runner.commit_day_artifacts(lambda: pack, **kwargs)
        assert not runner.daily_artifact_paths(output, '2026-04-22').receipt_path.exists()
    else:
        _, paths = runner.commit_day_artifacts(lambda: pack, **kwargs)
        assert {"day_pack.arrow", "f40_sources.tar", "f40_sources.json", "f40_source_validation.json"} <= set(uploaded)
        receipt = json.loads(paths.receipt_path.read_text())
        assert runner.load_reusable_day_pack(paths.pack_path, paths.receipt_path,
            expected_identity={key: receipt[key] for key in runner.RESUME_IDENTITY_FIELDS}) is not None


@pytest.mark.parametrize("local_children", [False, True])
def test_selected_child_directory_is_bound_to_owner_and_date(tmp_path, local_children):
    runner = _load()
    config = {"structural_calibration": {"resource": {"child_runs_in_scratch": local_children}}}
    output = tmp_path / "output"
    scratch = tmp_path / "scratch"
    owner = scratch if local_children else output
    args = SimpleNamespace(date="2026-04-22", daily_output_root=output,
        output_root=owner / ".day_runs" / "date=2026-04-22",
        scratch_root=scratch / "date=2026-04-22")
    runner.validate_daily_output_owner(args, config)
    for invalid in (owner / ".day_runs" / "date=2026-04-21", tmp_path / "unowned" / ".day_runs" / "date=2026-04-22"):
        args.output_root = invalid
        with pytest.raises(ValueError, match="own"):
            runner.validate_daily_output_owner(args, config)


def test_day_collection_checks_cpu_capacity_before_loading_data(monkeypatch):
    runner = _load()
    monkeypatch.setenv("SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY", "14")
    config = {"structural_calibration": {"resource": {"compute_workers": 12,
        "shared_compute_slots": 12, "parser_threads_per_stream": 2}}}
    with pytest.raises(ValueError, match="matching local Linux CPU slots"):
        runner._run(SimpleNamespace(), config, 0.)


def test_completed_scheduler_checkpoint_is_removed_without_touching_other_files(
    tmp_path: Path,
) -> None:
    runner = _load()
    checkpoint = tmp_path / "scheduler_progress.checkpoint.json"
    checkpoint.write_text("{}", encoding="utf-8")
    retained = tmp_path / "scheduler_progress.jsonl"
    retained.write_text("{}\n", encoding="utf-8")

    runner.cleanup_completed_scheduler_checkpoint(tmp_path)

    assert not checkpoint.exists()
    assert retained.exists()


def test_cli_matches_guarded_launcher_contract() -> None:
    runner = _load()
    args = runner.parse_args(
        [
            "--config", str(CONFIG), "--date", "2026-04-22",
            "--output-root", "out", "--scratch-root", "scratch",
            "--expected-revision", "a" * 40, "--mode", "single-day-benchmark",
        ]
    )
    assert args.progress_path is None


def test_child_control_placement_uses_explicit_execution_override(tmp_path, monkeypatch):
    runner = _load()
    config = dict(structural_calibration=dict(resource=dict(child_runs_in_scratch=False)))
    owner, scratch = tmp_path/'out', tmp_path/'work'
    args = SimpleNamespace(date='2026-04-22', daily_output_root=owner,
        scratch_root=scratch/'date=2026-04-22', output_root=scratch/'.day_runs/date=2026-04-22')
    monkeypatch.setenv('SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH','1')
    runner.validate_daily_output_owner(args, config)
    assert config['structural_calibration']['resource']['child_runs_in_scratch'] is False
    monkeypatch.setenv('SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH','0')
    with pytest.raises(ValueError, match='own'):
        runner.validate_daily_output_owner(args, config)


def test_structural_priorities_reuse_complete_disjoint_range_pages(monkeypatch):
    runner = _load()
    monkeypatch.setenv('SIRUI_STRUCTURAL_RANGE_PRIORITY_CODES', '000003,000002')
    codes = ('000001', '000003', '000004', '300001')
    plan = runner.structural_query_plan('2026-04-22', codes, {})
    assert plan.range_priority_codes == ('000003',)
    assert plan.code_range_blocks()[0] == ('000003',)
    assert sorted(code for block in plan.code_range_blocks() for code in block) == list(codes)
    assert plan.tables == ('order', 'trade', 'cancel')
    assert plan.data_time_upper_bound == '2026-04-22 09:35:00'


def test_structural_loader_releases_parser_capacity_only_after_complete_source(tmp_path, monkeypatch):
    pytest.importorskip('fcntl')
    runner = _load()
    import snapshot.replay.inputs as inputs
    from algobench.formal_parallel_structural_pairs import structural_cpu_capacity
    monkeypatch.setenv('SIRUI_STRUCTURAL_CPU_SLOT_ROOT', str(tmp_path))
    monkeypatch.setenv('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY', '16')
    def source(*args, **kwargs):
        assert structural_cpu_capacity(tmp_path) == 12
        yield 'complete-stock'
        assert structural_cpu_capacity(tmp_path) == 12
    monkeypatch.setattr(inputs, 'iter_channel_closed_inputs', source)
    stream = runner.structural_streaming_loader(object(), arrow_threads=4)
    assert next(stream) == 'complete-stock'
    assert structural_cpu_capacity(tmp_path) == 12
    with pytest.raises(StopIteration):
        next(stream)
    assert structural_cpu_capacity(tmp_path) == 16


def test_hot_progress_is_isolated_by_run_roots(tmp_path: Path) -> None:
    runner = _load()
    first = runner.hot_progress_root(tmp_path / "out-1", tmp_path / "scratch-1")
    second = runner.hot_progress_root(tmp_path / "out-2", tmp_path / "scratch-2")
    assert first != second
    assert first.parent == second.parent


def test_independent_control_records_publish_concurrently_and_propagate_failure(tmp_path, monkeypatch):
    runner = _load()
    entered = threading.Barrier(3)
    write = runner.atomic_write_json

    def publish(path, payload):
        entered.wait(timeout=3)
        return write(path, payload)

    monkeypatch.setattr(runner, "atomic_write_json", publish)
    records = [(tmp_path / f"{index}.json", {"index": index}) for index in range(3)]
    runner.publish_control_records(records)
    assert [json.loads(path.read_text()) for path, _ in records] == [value for _, value in records]
    monkeypatch.setattr(runner, "atomic_write_json", lambda *args: (_ for _ in ()).throw(ValueError("publication failed")))
    with pytest.raises(ValueError, match="publication failed"):
        runner.publish_control_records(records)


@pytest.mark.parametrize('corrupt', [False, True])
def test_streamed_f40_persistence_requires_full_readback_and_uploads_only_controls(tmp_path, monkeypatch, corrupt):
    import shutil
    import hashlib
    from test_formal_f40_stages import write_source
    runner = _load()
    source_root = tmp_path/'hot'/'sources'
    _, source = write_source(source_root)
    local_manifest = tmp_path/'hot'/'publication'/'f40_sources.json'
    runner._prepare_f40_day_sources(source_root, local_manifest, dict(sources=[source]))
    remote = tmp_path/'remote'
    remote.mkdir()
    shutil.copyfile(local_manifest.with_name('f40_sources.tar'), remote/'f40_sources.tar')
    uploads, reads = [], []
    class Publication:
        def upload(self, local, target):
            uploads.append(Path(target).name)
            shutil.copyfile(local, target)
        def readback_sha256(self, target):
            reads.append(Path(target).name)
            if corrupt and Path(target).name == 'f40_sources.tar':
                return '0'*64
            with Path(target).open('rb') as handle:
                return hashlib.file_digest(handle,'sha256').hexdigest()
    publication = Publication()
    monkeypatch.setattr(runner, '_object_publication_for', lambda path:
        publication if Path(path).parent == remote else None)
    if corrupt:
        with pytest.raises(ValueError, match='readback differs'):
            runner._persist_f40_day_sources(local_manifest, remote/'f40_sources.json', prepublished_archive=True)
        assert local_manifest.is_file() and local_manifest.with_name('f40_sources.tar').is_file()
    else:
        digest = runner._persist_f40_day_sources(local_manifest, remote/'f40_sources.json', prepublished_archive=True)
        assert digest == hashlib.sha256((remote/'f40_sources.json').read_bytes()).hexdigest()
        assert not local_manifest.exists()
    assert sorted(uploads) == ['f40_source_validation.json','f40_sources.json']
    assert reads.count('f40_sources.tar') == 1


@pytest.mark.parametrize('handoff', [False, True])
def test_source_handoff_releases_extraction_before_next_date(monkeypatch, handoff):
    from contextlib import contextmanager
    import snapshot.replay.inputs as inputs
    import algobench.formal_parallel_structural_pairs as slots
    runner = _load()
    trace=[]
    @contextmanager
    def lease(*a,**kw):
        trace.append('acquired')
        try: yield
        finally: trace.append('released')
    def source(plan, **kwargs):
        kwargs['on_source_complete']('2026-04-22')
        yield 'remaining-stock'
    monkeypatch.setattr(slots,'structural_extraction_slots',lease)
    monkeypatch.setattr(inputs,'iter_channel_closed_inputs',source)
    callback=(lambda day:trace.append('next-source')) if handoff else None
    stream=runner.structural_streaming_loader(object(),on_source_complete=callback)
    assert next(stream)=='remaining-stock'
    assert trace == (['acquired','released','next-source'] if handoff else ['acquired'])
    stream.close()
    assert trace.count('released')==1
