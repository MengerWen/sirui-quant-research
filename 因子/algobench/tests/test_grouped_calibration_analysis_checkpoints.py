from pathlib import Path
import sys

import pandas as pd
import pytest
import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from _grouped_calibration_checkpoints import AnalysisCheckpoints, TABLES, restore_predictions


def payload(stage):
    return {name: pd.DataFrame({"value": [1., 2.]}) for name in TABLES[stage]}


def test_completed_stage_roundtrip_and_identity(tmp_path):
    identity = {"revision": "science", "panel_sha256": "panel", "source_sha256": "source"}
    store = AnalysisCheckpoints(tmp_path, identity)
    store.save("predictions", payload("predictions"), 12.5)
    resumed = AnalysisCheckpoints(tmp_path, identity, resume=True)
    tables, seconds = resumed.load("predictions")
    assert seconds == 12.5
    for name, table in tables.items():
        pd.testing.assert_frame_equal(table, payload("predictions")[name])
    assert resumed.load("stock") is None
    with pytest.raises(ValueError, match="explicit resume"):
        AnalysisCheckpoints(tmp_path, identity)
    with pytest.raises(ValueError, match="identity"):
        AnalysisCheckpoints(tmp_path, {**identity, "source_sha256": "changed"}, resume=True)


def test_corruption_and_incomplete_prefix_are_rejected(tmp_path):
    store = AnalysisCheckpoints(tmp_path, {})
    store.save("predictions", payload("predictions"), 1.)
    path = tmp_path / "predictions" / "predictions.parquet"
    with path.open("ab") as sink:
        sink.write(b"corruption")
    with pytest.raises(ValueError, match="hash"):
        AnalysisCheckpoints(tmp_path, {}, resume=True)
    other = tmp_path / "other"
    other.mkdir()
    (other / "stock").mkdir()
    (other / "stock" / "manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="prefix"):
        AnalysisCheckpoints(other, {}, resume=True)


def test_resume_requires_completed_checkpoint_and_ignores_pending(tmp_path):
    (tmp_path / ".pending-predictions").mkdir()
    with pytest.raises(ValueError, match="no completed"):
        AnalysisCheckpoints(tmp_path, {}, resume=True)
    store = AnalysisCheckpoints(tmp_path, {})
    with pytest.raises(ValueError, match="next stage"):
        store.save("stock", payload("stock"), 1.)


def test_selected_predictions_preserve_exact_panel_row_order():
    frame = pd.DataFrame({"date": ["2024-01-02"] * 2, "code": ["000001", "000002"]})
    selected = frame.assign(pred_theta_wall_seconds__slim=[1., 2.])
    restore_predictions(frame, selected)
    assert frame.pred_theta_wall_seconds__slim.tolist() == [1., 2.]
    with pytest.raises(ValueError, match="row order"):
        restore_predictions(frame, selected.iloc[::-1])


def test_analysis_resumes_completed_predictions_and_stock_after_interrupt(tmp_path, monkeypatch):
    import run_grouped_calibration_precheck_analysis as analysis
    from fetch_grouped_calibration_precheck_rqdata import STYLES

    conf = yaml.safe_load((ROOT / "因子/algobench/configs/grouped_calibration_precheck_szse_v1.yaml").read_text(encoding="utf-8"))
    conf.update(stock_k=[1, 2], market_k=[1, 2], cell_stock_k=[2], cell_market_k=[1, 2])
    conf["regression"]["full_alphas"] = [0, .01]
    rng = np.random.default_rng(43)
    frame = pd.DataFrame([{"date": day, "code": f"{i:06d}", "candidate_edge_count": 100,
                           "board": "GEM" if i % 2 else "MainBoard", "rq_industry": "A" if i % 2 else "B",
                           "log_prev_close": float(np.log(2 + i))}
                          for day in ["2024-12-30", "2025-04-02"] for i in range(10)])
    features = ["log_specific_risk", "raw_beta", "log_tick_move", "log_price_above_5", "log_lots_per_trade_20d"]
    features += ["rq_" + style for style in STYLES] + conf["market_features"]
    features += sum([conf["regression"][key] for key in
                     ["slim_activity", "slim_price", "slim_qty", "daily_activity"]], [])
    for name in dict.fromkeys(features):
        if name not in frame:
            frame[name] = rng.uniform(.1, 1, len(frame))
    for name in conf["market_features"]:
        frame[name] = frame.date.map({"2024-12-30": .2, "2025-04-02": .4})
    for kernel in analysis.KERNELS:
        frame[kernel + "__median"] = rng.uniform(.1, 2, len(frame))
        frame["y_" + kernel] = np.log(frame[kernel + "__median"])
        for name, count in [("positive_count", 70), ("zero_count", 20), ("missing_count", 10)]:
            frame[kernel + "__" + name] = count
    store = AnalysisCheckpoints(tmp_path / "checkpoints", {"panel": "same"})
    mechanism = analysis.mechanisms

    def interrupt(*args):
        raise RuntimeError("interrupt before mechanisms")

    monkeypatch.setattr(analysis, "mechanisms", interrupt)
    with pytest.raises(RuntimeError, match="interrupt"):
        analysis.run_analysis(frame, conf, tmp_path / "output", "science", canary=True, checkpoints=store)
    assert store.completed == ["predictions", "stock"]
    saved_predictions, _ = store.load("predictions")
    saved_stock, _ = store.load("stock")
    monkeypatch.setattr(analysis, "mechanisms", mechanism)
    monkeypatch.setattr(analysis, "fit_predictions", interrupt)
    monkeypatch.setattr(analysis, "analyze_stock", interrupt)
    monkeypatch.setattr(analysis, "plots", lambda *args: None)
    resumed = AnalysisCheckpoints(tmp_path / "checkpoints", {"panel": "same"}, resume=True)
    result = analysis.run_analysis(frame, conf, tmp_path / "output", "science", canary=True, checkpoints=resumed)
    assert result["status"] == "canary_complete"
    assert result["performance"]["resumed_stages"] == ["predictions", "stock"]
    assert len(result["tables"]) == 21
    for name, table in {**saved_predictions, **saved_stock}.items():
        if name != "selected_predictions":
            pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / "output" / "tables" / (name + ".parquet")), table)
