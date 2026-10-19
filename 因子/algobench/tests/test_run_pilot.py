from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "run_pilot.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("run_pilot", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _available_dates() -> list[str]:
    return [
        value.date().isoformat()
        for year in (2020, 2023, 2026)
        for value in pd.bdate_range(f"{year}-06-25", f"{year}-07-08")
    ]


def _universe(dates: tuple[str, ...], count: int = 5) -> pd.DataFrame:
    codes = [f"{index:06d}" for index in range(1, count + 1)]
    return pd.DataFrame(
        [{"date": day, "code": code} for day in dates for code in codes]
    )


def test_pilot_hands_audited_selection_and_resources_to_formal_runner(tmp_path, monkeypatch):
    module = _load_module()
    cfg = SimpleNamespace(output_root=tmp_path)
    engine, label_consumer = object(), object()
    captured = []
    monkeypatch.setattr(module, "load_config", lambda _path: cfg)
    monkeypatch.setattr(module, "expected_attention_dates", lambda *a, **k: ["2026-06-30"])
    monkeypatch.setattr(module, "load_attention_universe", lambda _cfg, dates: _universe(dates))
    monkeypatch.setattr(module.FormalFactorEngine, "from_defaults", lambda **k: engine)
    monkeypatch.setattr(module, "load_formal_label_config", lambda **k: SimpleNamespace(
        vwap_source="rqdata", audit_sample_size=10, audit_min_coverage=1.0))
    monkeypatch.setattr(module, "load_rqdata_price_batch", lambda _cfg: SimpleNamespace(frame=pd.DataFrame()))
    monkeypatch.setattr(module, "audit_rqdata_vwap_units", lambda *a, **k: {"passed": True})
    monkeypatch.setattr(module, "FormalLabelPriceConsumer", lambda: label_consumer)

    class RunnerReceived(RuntimeError):
        pass

    def run(spec):
        captured.append(spec)
        raise RunnerReceived()

    monkeypatch.setattr(module, "run_panel", run)
    with pytest.raises(RunnerReceived):
        module.run_pilot(workers=3, compute_workers=5, parser_threads_per_stream=4,
                         execute_notebook=False, kernel_name="python3", run_kind="smoke",
                         years=(2026,), days_per_year=1, stocks=2)
    spec, = captured
    assert spec.cfg is cfg and spec.engine is engine
    assert spec.scope.dates == ("2026-06-30",)
    assert spec.scope.codes == ("000001", "000005")
    assert (spec.resources.workers, spec.resources.compute_workers,
            spec.resources.parser_threads_per_stream) == (3, 5, 4)
    assert spec.execution.emit_stock_day_progress is True
    assert spec.extra_consumers == ((module.LABEL_CONSUMER_NAME, label_consumer),)
    assert spec.output_root == module.pilot_output_roots(tmp_path, "smoke")[1]
    assert spec.resume is False


def test_default_full_pilot_contract_is_backward_compatible() -> None:
    module = _load_module()
    args = module.build_parser().parse_args([])
    options = module.resolve_pilot_options(args)

    assert options.run_kind == "full"
    assert options.years == (2020, 2023, 2026)
    assert options.days_per_year == 5
    assert options.stocks == 10
    assert options.execute_notebook is True
    assert options.expected_stock_days == 150
    assert args.workers == 4
    assert args.compute_workers == 8
    assert args.parser_threads == 8


def test_smoke_preset_and_explicit_overrides_have_clear_priority() -> None:
    module = _load_module()
    smoke = module.resolve_pilot_options(
        module.build_parser().parse_args(["--smoke"])
    )
    overridden = module.resolve_pilot_options(
        module.build_parser().parse_args(
            [
                "--smoke",
                "--years",
                "2023,2026",
                "--days-per-year",
                "2",
                "--stocks",
                "3",
                "--execute-notebook",
            ]
        )
    )

    assert smoke.run_kind == "smoke"
    assert smoke.days_per_year == 1
    assert smoke.stocks == 2
    assert smoke.execute_notebook is False
    assert smoke.expected_stock_days == 6
    assert overridden.years == (2023, 2026)
    assert overridden.days_per_year == 2
    assert overridden.stocks == 3
    assert overridden.execute_notebook is True
    assert overridden.expected_stock_days == 12


def test_date_and_stock_selection_obey_requested_limits() -> None:
    module = _load_module()
    dates = module.select_pilot_dates(
        _available_dates(), years=(2020, 2026), days_per_year=1
    )
    codes = module.select_pilot_codes(_universe(dates), dates, stocks=2)

    assert len(dates) == 2
    assert dates[0].startswith("2020-") and dates[1].startswith("2026-")
    assert codes == ("000001", "000005")


def test_smoke_and_full_output_roots_are_versioned_and_isolated(tmp_path) -> None:
    module = _load_module()
    base = tmp_path / "algobench"
    smoke_root, smoke_output = module.pilot_output_roots(base, "smoke")
    full_root, full_output = module.pilot_output_roots(base, "full")

    assert smoke_root != full_root
    assert smoke_root.name == "smoke"
    assert full_root.name == "full"
    assert smoke_root.parent.name == module.PILOT_OUTPUT_VERSION
    assert smoke_output == smoke_root / "algobench"
    assert full_output == full_root / "algobench"


def test_progress_events_are_immediately_visible(capsys) -> None:
    module = _load_module()
    module.progress_event("labels", "assembling formal9")

    assert capsys.readouterr().out == "[pilot][labels] assembling formal9\n"


def test_main_forwards_fixed_scheduler_settings(monkeypatch) -> None:
    module = _load_module()
    captured = {}

    def fake_run_pilot(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(module, "run_pilot", fake_run_pilot)

    assert (
        module.main(
            [
                "--workers",
                "3",
                "--compute-workers",
                "2",
                "--parser-threads",
                "5",
            ]
        )
        == 0
    )
    assert captured["workers"] == 3
    assert captured["compute_workers"] == 2
    assert captured["parser_threads_per_stream"] == 5
