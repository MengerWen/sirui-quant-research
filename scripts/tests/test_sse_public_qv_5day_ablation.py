import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_sse_public_qv_5day_ablation as ablation


AGGRESSIVENESS = (
    "orders", "unclosed_orders", "sweep_levels_sum", "sweep_levels_ge2_orders",
    "sweep_levels_max", "depth_consumption_l1_sum", "depth_consumption_l1_orders",
    "depth_consumption_l1_l2_sum", "depth_consumption_l1_l2_orders", "trade_legs_sum",
    "trade_legs_ge3_orders", "leg_price_dispersion_ticks_sum", "leg_price_dispersion_bps_sum",
)


def test_coverage_and_paired_correlations_use_distinct_denominators():
    strict = pd.DataFrame({c: [np.nan, 0., 1., 2.] for c in ablation.DEPTH})
    public = pd.DataFrame({c: [3., 0., 1., 2.] for c in ablation.DEPTH})
    panels = dict(strict=strict, public_qv=public)
    coverage = ablation.coverage(panels)
    key = "dm01_exact_buy"
    assert len(ablation.DEPTH) == 20
    assert coverage["strict"]["finite_rate"] == .75
    assert coverage["public_qv"]["finite_rate"] == 1
    stats = coverage["strict"]["columns"][key]
    assert stats["nonzero_rate_of_pool"] == .5
    assert stats["nonzero_rate_of_finite"] == 2 / 3
    assert stats["p50"] == 1
    assert stats["std"] == pytest.approx(np.sqrt(2 / 3))
    metrics = ablation.daily_correlations(panels, {"close": pd.Series([0., 1., 2., 3.])})
    assert metrics["close"][key]["strict"]["rank_ic"] == pytest.approx(1)
    assert metrics["close"][key]["public_qv"]["stocks"] == 4
    assert metrics["close"][key]["paired"]["public_qv"]["rank_ic"] == pytest.approx(1)
    aggregate = ablation.mean_correlations([metrics, metrics])["close"][key]["paired"]["public_qv"]
    assert aggregate["stock_days"] == 6
    assert aggregate["rank_ic_days"] == 2


def test_public_diagnostics_weight_orders_and_depth_eligibility():
    buy = [(1, 0, 2, 1, 2, 1.5, 1, .5, 1, 3, 1, 1, 10),
           (3, 1, 3, 0, 1, 3, 2, 0, 0, 4, 0, 0, 0)]
    data = {f"public_aggressiveness_{k}_{s}": v for s, rows in (("buy", buy), ("sell", [(0,) * 13] * 2))
            for k, v in zip(AGGRESSIVENESS, zip(*rows, strict=True), strict=True)}
    data.update(pure_t_orders=[1, 3], pure_t_exhausted_orders=[0, 2])
    output = ablation.public_metrics(pd.DataFrame(data))
    assert output["pure_t_exhausted_rate"] == .5
    metrics = output["public_aggressiveness"]["buy"]
    assert metrics["unclosed_orders"] == 1
    assert metrics["sweep_levels_ge2_share"] == .25
    assert metrics["depth_consumption_l1_mean"] == 1.5
    assert metrics["depth_consumption_l1_l2_mean"] == .5
    assert metrics["trade_legs_mean"] == 1.75
    assert output["public_aggressiveness"]["sell"]["trade_legs_mean"] is None
    json.dumps(output, allow_nan=False)


def test_parity_checks_bits_and_rejects_changes_outside_depth():
    columns = [*ablation.DEPTH, *[f"factor_{i}" for i in range(320)]]
    strict = pd.DataFrame([[0.] * len(columns)], columns=columns)
    public = strict.assign(dm01_exact_buy=1, pure_t_orders=1)
    assert ablation.other_factor_parity({"strict": strict, "public_qv": public}) == 320
    public["factor_0"] = -0.
    with pytest.raises(ValueError, match="non-depth"):
        ablation.other_factor_parity({"strict": strict, "public_qv": public})


def test_untrusted_archive_is_rejected_before_creating_run(tmp_path):
    archive = tmp_path / "archive"
    archive.write_bytes(b"not the signed archive")
    assert hashlib.sha256(archive.read_bytes()).hexdigest() != ablation.read_json(ablation.WAVE)[
        "cleanup"]["main_archive"]["sha256"]
    with pytest.raises(ValueError, match="archive SHA-256"):
        ablation.prepare(archive, tmp_path / "build", tmp_path / "run", "test")
    assert not (tmp_path / "run").exists()


def test_assess_checks_signatures_and_writes_finite_report(tmp_path, monkeypatch):
    wave = ablation.read_json(ablation.WAVE)["factor_trials"]["factor-steady"]["days"]
    frames = {}
    for mode in ablation.MODES:
        target = tmp_path / mode
        target.mkdir()
        days = []
        for day in ablation.DAYS:
            config = target / day / "day.json"
            config.parent.mkdir()
            prefix = f"ablation/{mode}"
            config.write_text(json.dumps({"store": {"prefix": prefix}}))
            frame = pd.DataFrame({
                "date": [day], "code": ["600000"], **{c: [1.] for c in ablation.DEPTH},
                **{f"factor_{i}": [0.] for i in range(320)},
            })
            if mode == "public_qv":
                frame = frame.assign(pure_t_orders=0, pure_t_exhausted_orders=0, **{
                    f"public_aggressiveness_{name}_{side}": 0 for name in AGGRESSIVENESS for side in ("buy", "sell")
                })
            frames[tmp_path / prefix / f"model328/shards/date={day}.parquet"] = frame
            days.append({**wave[day], "rows": 1, "scored_stocks": 1, "resumed": False})
        (target / "campaign-result.json").write_text(json.dumps({"complete": True, "days": days}))
        guard = target / "guard.json"
        guard.write_text(json.dumps({
            "exit_code": 0, "resource_usage": {"cpu_usage_seconds": 2, "memory_peak_bytes": 16},
            "business_command_timing": {"active_wall_seconds": 1, "raw_wall_seconds": 1},
        }))
        (target / "guard.pointer").write_text(str(guard))
    monkeypatch.setitem(sys.modules, "sse340_sources", SimpleNamespace(
        MOUNT=tmp_path, read_frame=lambda record: frames[Path(record["path"])].copy()))
    monkeypatch.setattr(ablation, "WAVE", tmp_path / "expected.json")
    ablation.WAVE.write_text(json.dumps({"factor_trials": {"factor-steady": {
        "days": {d: {**wave[d], "rows": 1} for d in ablation.DAYS}
    }}}))
    ablation.main(["assess", "--work", str(tmp_path)])
    report = ablation.read_json(tmp_path / "summary.json")
    assert report["summary"]["strict_matches_all_wave14_panel_shas"]
    assert report["summary"]["public_finite_above_95_percent"]
    assert report["summary"]["performance"]["public_qv_minus_strict"]["memory_peak_bytes"] == 0
    assert "五日合计" in (tmp_path / "summary.md").read_text(encoding="utf-8")
    receipt = {**wave[ablation.DAYS[0]], "input_identities_sha256": "altered"}
    with pytest.raises(ValueError, match="fingerprint"):
        ablation.verify_wave_inputs(receipt, wave[ablation.DAYS[0]])
