from pathlib import Path
from types import SimpleNamespace
import sys
import json
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import build_open5m_intraday_labels as module
from run_open5m_cancel_phase_panel import atomic_json
from algobench.paths import intraday_label_shard_path


def trades(day):
    return pd.DataFrame({
        "channel_no": [1]*6, "seq": list(range(6)), "qty": [1, 1, 1, 3, 1, 0],
        "price": [10, 1000, 11, 13, 1000, 90],
        "data_time": pd.to_datetime([f"{day} {s}" for s in [
            "09:34:59.999", "09:35:00", "09:44:00", "09:44:30", "09:45:00", "09:34:59.999"]], format="mixed"),
    })


class Scheduler:
    fail_second = True
    plans = []
    def __init__(self, settings, **kwargs):
        pass
    def register(self, name, consumer):
        self.name, self.consumer = name, consumer
    def run(self, plans, *, manifest_path, progress_hot_path, progress_checkpoint_interval_seconds, on_day_complete):
        assert not Path(progress_hot_path).is_relative_to(Path(manifest_path).parent)
        assert progress_checkpoint_interval_seconds >= 60
        type(self).plans = list(plans)
        records = []
        for i, plan in enumerate(plans):
            if i == 1 and type(self).fail_second:
                raise RuntimeError("injected extraction failure")
            assert plan.tables == ("trade",)
            intervals = plan.data_time_intervals_by_table["trade"]
            assert str(intervals[0].end_exclusive).endswith("09:35:00")
            assert str(intervals[1].start_inclusive).endswith("09:44:00")
            payload = self.consumer(SimpleNamespace(date=plan.date, code="000001", trade=trades(plan.date))).payload
            task = SimpleNamespace(consumer=self.name, code="000001", status="done", payload=payload)
            record = SimpleNamespace(date=plan.date, status="done", elapsed_seconds=0.1, compute_seconds=0.1)
            empty = SimpleNamespace(consumer=self.name, code="000002", status="skipped_no_data", payload=None)
            on_day_complete(record, (task, empty))
            records.append(record)
        return SimpleNamespace(dates=records)


def test_daily_commit_survives_later_failure_and_resume_skips_verified_day(tmp_path, monkeypatch):
    panel, output = tmp_path/"panel", tmp_path/"output"
    days = ("2024-01-02", "2024-01-03")
    atomic_json(panel/"run_manifest.json", dict(dates=list(days), status="complete",
        benchmark=False, dates_hash="d"*64, revision="a"*40))
    for day in days:
        atomic_json(panel/"days"/day/"manifest.json", {"identity":{"codes":["000001", "000002"]}})
    monkeypatch.setattr(module, "validate_dates", lambda dates, **kwargs: tuple(dates))
    spec = module.load_spec()
    with pytest.raises(RuntimeError, match="injected"):
        module.build_labels(panel, output, revision="b"*40, scheduler_factory=Scheduler)
    first = intraday_label_shard_path(output, spec.family_id, days[0])
    assert first.with_suffix(".complete.json").exists()
    frame, _ = module.validate_label(first, day=days[0], codes=("000001", "000002"), spec=spec)
    assert frame[module.LABEL].iloc[0] == pytest.approx(0.25)
    assert np.isnan(frame[module.LABEL].iloc[1])
    first_hash = module.file_hash(first)
    Scheduler.fail_second = False
    try:
        result = module.build_labels(panel, output, revision="b"*40, scheduler_factory=Scheduler)
        assert [plan.date for plan in Scheduler.plans] == [days[1]]
        assert result["reused_days"] == 1 and result["processed_days"] == 1
        assert module.file_hash(first) == first_hash
        first.write_bytes(b"damaged")
        with pytest.raises(ValueError, match="hash"):
            module.build_labels(panel, output, revision="b"*40, scheduler_factory=Scheduler)
    finally:
        Scheduler.fail_second = True


def test_full_history_periods_include_every_month_and_calibration_week():
    import evaluate_open5m_cancel_phase_2026h1 as evaluation
    periods = evaluation.evaluation_periods(("2024-01-02", "2026-06-30"))
    names = {p.period_id for p in periods}
    assert {"2024-2026Q2", "2024", "2025", "2026H1", "2026Q1", "2026Q2"} <= names
    assert len([n for n in names if len(n) == 7 and n[4] == "-"]) == 30


@pytest.fixture
def raw_bank_source(tmp_path):
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_raw_bank_startup import list_identity
    from algobench.paths import formal_panel_shard_path
    root = tmp_path / "raw-bank"
    days = ["2024-01-02", "2024-01-03"]
    # Synthetic accepted-calendar fixture; no production data is used by this test.
    calendar = list(pd.bdate_range(days[0], periods=600).strftime("%Y-%m-%d")) + ["2026-06-30"]
    window = load_formal_evaluation_specs(module.SPEC_CONFIG).factor_windows["open5m_v1"]
    files = []
    for day in days:
        shard = formal_panel_shard_path(root, day, window_token=window.output_token)
        shard.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"date": [day]*2, "code": ["000001", "000002"]}).to_parquet(shard, index=False)
        files.append(dict(path=str(shard), sha256=module.file_hash(shard)))
    atomic_json(root/"FACTOR_BANK_RESULT.json", dict(passed=True, full_universe=True,
        business_revision="a"*40, dates=days, factor_files=files))
    atomic_json(root/"run_identity.json", dict(business_revision="a"*40, dates=days, labels_built=False))
    atomic_json(root/"effective_config.json", dict(
        formal_dates=dict(dates=calendar, list_sha256=list_identity(calendar), accepted_l1_equal=True),
        selected_dates=dict(dates=days, list_sha256=list_identity(days)),
        window_config=dict(factor_window_id=window.window_id, label_family_id=module.load_spec().family_id,
            file_sha256=module.file_hash(module.SPEC_CONFIG)), runtime=dict(content_sha256="c"*64)))
    return root


def test_raw_bank_independent_labels_resume_full_source_after_one_day(raw_bank_source, tmp_path, monkeypatch):
    root, output = raw_bank_source, tmp_path/"labels"
    source_hashes = {p: module.file_hash(p) for p in root.rglob("*") if p.is_file()}
    monkeypatch.setattr(Scheduler, "fail_second", False)
    first = module.build_labels(root, output, panel_format="raw_bank", revision="b"*40,
        only_date="2024-01-02", scheduler_factory=Scheduler)
    assert first["processed_days"] == 1
    result = module.build_labels(root, output, panel_format="raw_bank", revision="b"*40,
        scheduler_factory=Scheduler)
    assert [plan.date for plan in Scheduler.plans] == ["2024-01-03"]
    assert result["reused_days"] == 1 and result["processed_days"] == 1
    assert first["source_identity"] == result["source_identity"]
    assert {p: module.file_hash(p) for p in source_hashes} == source_hashes
    spec = module.load_spec()
    frame, meta = module.validate_label(intraday_label_shard_path(output, spec.family_id, "2024-01-03"),
        day="2024-01-03", codes=("000001", "000002"), spec=spec,
        source_identity=result["source_identity"])
    assert frame[module.LABEL].iloc[0] == pytest.approx(.25)
    assert np.isnan(frame[module.LABEL].iloc[1])
    assert meta["source_identity"]["panel_format"] == "raw_bank"


@pytest.mark.parametrize("field,value", [("passed", False), ("full_universe", False),
    ("business_revision", "d"*40), ("dates", ["2024-01-03"])])
def test_raw_bank_source_requires_matching_accepted_identity(raw_bank_source, field, value):
    path = raw_bank_source/"FACTOR_BANK_RESULT.json"
    record = json.loads(path.read_text())
    record[field] = value
    atomic_json(path, record)
    with pytest.raises(ValueError, match="accepted complete universe"):
        module.raw_bank_label_source(raw_bank_source)


def test_raw_bank_source_rejects_changed_shard(raw_bank_source):
    source = json.loads((raw_bank_source/"FACTOR_BANK_RESULT.json").read_text())
    Path(source["factor_files"][0]["path"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="missing or changed"):
        module.raw_bank_label_source(raw_bank_source)


def test_raw_bank_labels_preserve_source_directory(raw_bank_source):
    with pytest.raises(ValueError, match="separate output directory"):
        module.build_labels(raw_bank_source, raw_bank_source/"labels", revision="b"*40,
            panel_format="raw_bank", scheduler_factory=Scheduler)


def test_raw_bank_source_requires_matching_window(raw_bank_source):
    path = raw_bank_source/"effective_config.json"
    record = json.loads(path.read_text())
    record["window_config"]["file_sha256"] = "d"*64
    atomic_json(path, record)
    with pytest.raises(ValueError, match="window identities"):
        module.raw_bank_label_source(raw_bank_source)
