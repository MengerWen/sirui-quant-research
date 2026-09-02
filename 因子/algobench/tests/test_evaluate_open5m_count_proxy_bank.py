from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "evaluate_open5m_count_proxy_bank.py"
SPEC = importlib.util.spec_from_file_location("evaluate_open5m_proxy", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)
LABEL = "ret_intraday_vwap_0944_0945_from_d1_0935_last"
CANCEL_PHASE_REGISTRY = (
    REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_cancel_phase_v1.yaml"
)


def _frames(days: tuple[str, ...], names: int = 30):
    panels = {}
    labels = {}
    for offset, day in enumerate(days):
        value = np.arange(names, dtype=np.float64) + offset
        identity = {
            "date": [day] * names,
            "code": [f"{index:06d}" for index in range(names)],
        }
        panels[day] = pd.DataFrame(
            {**identity, "factor_up": value, "factor_down": -value}
        )
        labels[day] = pd.DataFrame({**identity, LABEL: value * (offset + 1)})
    metadata = pd.DataFrame(
        [
            {
                "record_id": factor,
                "short_alias": factor,
                "formal_column": factor,
                "aggregation": "count",
            }
            for factor in ("factor_up", "factor_down")
        ]
    )
    return panels, labels, metadata


def test_q2_summary_reuses_pearson_spearman_and_raw_icir() -> None:
    panels, labels, metadata = _frames(("2026-04-01", "2026-04-02"))
    daily, summary = MODULE.evaluate_daily_frames(
        panels,
        labels,
        factor_metadata=metadata,
        return_column=LABEL,
        run_kind="q2",
        start="2026-04-01",
        end="2026-06-30",
    )
    up = daily.loc[daily["record_id"].eq("factor_up")]
    down = daily.loc[daily["record_id"].eq("factor_down")]
    assert np.allclose(up["pearson_ic"], 1.0)
    assert np.allclose(up["rank_ic"], 1.0)
    assert np.allclose(down["pearson_ic"], -1.0)
    assert list(summary.columns).index("Rank_IC") == list(summary.columns).index("IC") + 1
    assert list(summary.columns).index("ICIR") == list(summary.columns).index("IC") + 2
    assert summary["ICIR"].isna().all()  # zero daily Rank-IC variance


def test_canary_never_fabricates_icir_and_min_names_is_30() -> None:
    panels, labels, metadata = _frames(("2026-04-01",))
    _, summary = MODULE.evaluate_daily_frames(
        panels,
        labels,
        factor_metadata=metadata,
        return_column=LABEL,
        run_kind="canary",
        start="2026-04-01",
        end="2026-04-01",
    )
    assert summary["ICIR"].isna().all()

    short_panels, short_labels, metadata = _frames(("2026-04-01",), names=29)
    daily, _ = MODULE.evaluate_daily_frames(
        short_panels,
        short_labels,
        factor_metadata=metadata,
        return_column=LABEL,
        run_kind="canary",
        start="2026-04-01",
        end="2026-04-01",
    )
    assert daily[["pearson_ic", "rank_ic"]].isna().all(axis=None)


def test_rejects_any_nonfrozen_label() -> None:
    panels, labels, metadata = _frames(("2026-04-01",))
    with pytest.raises(ValueError, match="permits only"):
        MODULE.evaluate_daily_frames(
            panels,
            labels,
            factor_metadata=metadata,
            return_column="future_return",
            run_kind="canary",
            start="2026-04-01",
            end="2026-04-01",
        )


def test_overlay_metadata_uses_the_shared_ic_pipeline_for_all_520_columns() -> None:
    registry = MODULE.load_count_proxy_registry(CANCEL_PHASE_REGISTRY)
    metadata = MODULE.proxy_factor_metadata(registry)
    days = ("2026-04-01", "2026-04-02", "2026-04-03")
    names = 31
    panels: dict[str, pd.DataFrame] = {}
    labels: dict[str, pd.DataFrame] = {}
    for day_index, day in enumerate(days):
        value = np.arange(names, dtype=np.float64) + day_index
        identity = {
            "date": [day] * names,
            "code": [f"{index:06d}" for index in range(names)],
        }
        factor_values = {
            factor_id: (value if index % 2 == 0 else -value)
            for index, factor_id in enumerate(registry.factor_ids)
        }
        factor_values[registry.formal_factor_ids[-24]] = np.full(names, np.nan)
        panels[day] = pd.DataFrame({**identity, **factor_values})
        labels[day] = pd.DataFrame({**identity, LABEL: value})

    daily, summary = MODULE.evaluate_daily_frames(
        panels,
        labels,
        factor_metadata=metadata,
        return_column=registry.return_column,
        run_kind="q2",
        start="2026-04-01",
        end="2026-06-30",
    )

    phase_metadata = metadata.loc[metadata["kind"].eq("cancel_phase_factor")]
    assert len(metadata) == 520
    assert len(phase_metadata) == 24
    assert phase_metadata["period_ms"].dropna().astype(int).isin([500, 1000]).all()
    assert phase_metadata["kernel"].str.startswith(("heat_", "sharp_")).all()
    assert len(daily) == 520 * 3
    assert set(daily["record_id"]) == set(registry.factor_ids)
    assert set(summary["record_id"]) == set(registry.factor_ids)
    missing = daily.loc[daily["record_id"].eq(registry.formal_factor_ids[-24])]
    assert missing[["pearson_ic", "rank_ic"]].isna().all(axis=None)


def test_cli_forwards_registry_and_interval_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, object] = {}

    def fake_run_evaluation(**kwargs):
        captured.update(kwargs)
        return tmp_path / "evaluation" / "EVALUATION_RESULT.json"

    monkeypatch.setattr(MODULE, "run_evaluation", fake_run_evaluation)
    contract = tmp_path / "INTERVAL_CONTRACT.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(SCRIPT),
            "--panel-root",
            str(tmp_path / "panel"),
            "--output-root",
            str(tmp_path / "evaluation"),
            "--run-kind",
            "full_history",
            "--start",
            "2025-01-02",
            "--end",
            "2026-06-30",
            "--registry",
            str(CANCEL_PHASE_REGISTRY),
            "--interval-contract",
            str(contract),
            "--result-json",
            str(tmp_path / "evaluation" / "EVALUATION_RESULT.json"),
        ],
    )

    assert MODULE.main() == 0
    assert captured["registry_path"] == CANCEL_PHASE_REGISTRY
    assert captured["interval_contract_path"] == contract
    assert json.loads(capsys.readouterr().out)["status"] == "success"


def test_full_history_expected_dates_fail_closed(tmp_path: Path) -> None:
    contract = tmp_path / "INTERVAL_CONTRACT.json"
    contract.write_text(
        json.dumps(
            {
                "actual_start": "2025-01-02",
                "actual_end": "2025-01-03",
                "trading_date_count": 2,
                "trading_dates": ["2025-01-02", "2025-01-03"],
            }
        ),
        encoding="utf-8",
    )
    assert MODULE._expected_interval_dates(
        run_kind="full_history",
        start="2025-01-02",
        end="2026-06-30",
        interval_contract_path=contract,
    ) == ("2025-01-02", "2025-01-03")

    payload = json.loads(contract.read_text(encoding="utf-8"))
    payload["trading_date_count"] = 1
    contract.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="inconsistent"):
        MODULE._expected_interval_dates(
            run_kind="full_history",
            start="2025-01-02",
            end="2026-06-30",
            interval_contract_path=contract,
        )
