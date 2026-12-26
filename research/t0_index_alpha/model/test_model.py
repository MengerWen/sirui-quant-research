import lightgbm as lgb
import numpy as np
import pandas as pd
import pytest

from research.t0_modular.m2_pure_prediction import fit_group_weighted_ridge

from . import comparison
from .smoke import sample


def test_rolling_calendar():
    days = pd.bdate_range("2024-01-02", "2024-06-28").strftime("%Y-%m-%d").tolist()[-117:]
    days += pd.bdate_range("2024-07-01", periods=25).strftime("%Y-%m-%d").tolist()
    folds = list(comparison.folds(days))
    assert folds == [(0, 87, 117, 139), (22, 109, 139, 142)]
    with pytest.raises(ValueError):
        list(comparison.folds(days + ["2025-10-01"]))


def compare(days, frame, **kwargs):
    return comparison.compare_fold(days, 0, frame, ["x_flow", "x_depth"], source_sha256="a" * 64, **kwargs)


def test_purging_and_pit():
    days, frame = sample()
    frame.loc[869, "mature_date"] = days[87]
    frame.loc[1169, "mature_date"] = days[117]
    out, audit = compare(days, frame)
    assert (audit[0]["core"]["n"], audit[0]["val"]["n"]) == (869, 299)
    assert set(out.model_id) == {a + "_" + t for a in ("R", "T", "TR") for t in comparison.TARGETS}
    assert len(out) == 240 and not out.duplicated(comparison.KEY + ["model_id"]).any()
    assert out.groupby("model_id").score_bp.std().gt(0).all()
    frame.loc[[869, 1169], comparison.TARGETS] = 1e8
    frame.loc[1170:, comparison.TARGETS] = np.nan
    frame.loc[1170:, "mature_date"] = None
    frame["future_quote_available"] = False
    changed, _ = compare(days, frame)
    pd.testing.assert_frame_equal(out, changed)
    frame.loc[1170:, "sigma_bp"] *= 2
    scaled, _ = compare(days, frame)
    np.testing.assert_allclose(scaled.score_bp, 2 * out.score_bp)
    frame.loc[1170, "feature_available_ns"] += 2
    with pytest.raises(ValueError, match="时钟"):
        compare(days, frame)


def test_frozen_alignment():
    days, frame = sample()
    out, _ = compare(days, frame)
    legacy = {"ref_d4b_b0_frozen": {(days[117], "000000"): 3.0}}
    refs, counts = comparison.align_frozen(out, legacy=legacy)
    assert counts == {"intents": 40, "B": 0, "D": 0, "paired": 0}
    assert len(refs) == 80 and refs.status.eq("diagnostic").sum() == 1
    assert refs.score_bp.isna().all()
    one = out.iloc[:1][comparison.KEY + comparison.CLOCK + ["fold"]]
    proof = pd.concat(
        [
            one.assign(
                model_id=a, score=3.0, source_sha256="b" * 64, mature_max=days[116], test_start=days[117]
            )
            for a in ("B", "D")
        ]
    )
    refs, counts = comparison.align_frozen(out, verified=proof)
    assert counts == {"intents": 40, "B": 1, "D": 1, "paired": 1}
    assert refs.loc[refs.status == "ok", "score"].sum() == 6
    proof.loc[proof.model_id == "D", "feature_available_ns"] += 2
    _, counts = comparison.align_frozen(out, verified=proof)
    assert counts["paired"] == 0
    with pytest.raises(ValueError):
        comparison.align_frozen(out, verified=proof.assign(decision_ns=1))
    with pytest.raises(ValueError):
        comparison.align_frozen(out, verified=pd.concat([proof, proof]))


def test_restart(tmp_path):
    from . import smoke

    one = smoke.run(tmp_path)
    assert one["completed"] == ["morning", "intraday"]
    before = (tmp_path / "morning.json").read_bytes()
    (tmp_path / "intraday.json").rename(tmp_path / ".unpublished")
    two = smoke.run(tmp_path)
    assert two["reused"] == ["morning"]
    assert two["results"] == one["results"]
    assert before == (tmp_path / "morning.json").read_bytes()
    assert smoke.run(tmp_path)["reused"] == one["completed"]
    (tmp_path / "morning.json").write_bytes(before.replace(b'"fold":0', b'"fold":1'))
    with pytest.raises(ValueError, match="回执"):
        smoke.run(tmp_path)


@pytest.mark.parametrize("target", comparison.TARGETS)
def test_direct_and_residual_independent_refit(target):
    days, frame = sample()
    scores, audit = compare(days, frame)
    x = frame[["x_flow", "x_depth"]].to_numpy(dtype=np.float32)
    core = x[:870]
    z = (x - np.median(core, axis=0)) / np.std(core, axis=0, dtype=np.float64).astype(np.float32)
    y = (frame[target] / frame.sigma_bp).to_numpy()
    # 独立单目标回归与两个全新 Dataset，核验共享 Gram、换标签及还原口径。
    r = fit_group_weighted_ridge(z[:870], y[:870], alpha_base=40.0).predict(z)
    for arm in ("R", "T", "TR"):
        pred = r
        if arm != "R":
            label = y if arm == "T" else y - r
            data = lgb.Dataset(z[:870], label=label[:870])
            tree = lgb.train(audit[0]["params"], data, num_boost_round=60)
            raw = tree.predict(z, num_threads=1)
            pred = raw if arm == "T" else r + 0.5 * raw
        delta = np.mean((y - pred)[870:1170])
        expected = (pred[1170:] + delta) * frame.sigma_bp.to_numpy()[1170:]
        actual = scores.loc[scores.model_id.eq(arm + "_" + target), "score_bp"]
        np.testing.assert_allclose(actual, expected, rtol=1e-5, atol=1e-4)


def test_market_side_isolation_and_missing_intents():
    days, frame = sample()
    first, _ = compare(days, frame)
    _, other = sample(comparison.BoardId.SSE_STAR, "sell", False)
    other[comparison.TARGETS] *= 100
    other.loc[1170, "sigma_bp"] = np.nan
    other["source_received_ns"] = other.source_received_ns.astype("Int64")
    other.loc[1171, "source_received_ns"] = pd.NA
    other.loc[1172, ["x_flow", "x_depth"]] = np.nan
    mixed, meta = compare(days, pd.concat([frame, other]))
    assert len(meta) == 2
    pd.testing.assert_frame_equal(
        first, mixed.loc[mixed.exchange.eq("XSHE")].reset_index(drop=True), check_dtype=False
    )
    missing = mixed[mixed.status.eq("missing_evidence")]
    assert len(missing) == 18 and missing.score_bp.isna().all()
    with pytest.raises(ValueError, match="板块"):
        compare(days, frame.assign(board=3))
    with pytest.raises(ValueError, match="时钟"):
        compare(days, frame.assign(decision_ns=frame.decision_ns + 1))
    with pytest.raises(ValueError, match="重复"):
        compare(days, pd.concat([frame, frame]))
    with pytest.raises(ValueError, match="事前"):
        comparison.compare_fold(days, 0, frame, ["absolute_bp"], source_sha256="a" * 64)
    with pytest.raises(ValueError, match="线程"):
        compare(days, frame, threads=17)


def test_nullable_targets_and_cold_start():
    days, frame = sample()
    frame["absolute_bp"] = frame.absolute_bp.astype("Float64")
    frame.loc[0, "absolute_bp"] = pd.NA
    frame.loc[1, "mature_date"] = None
    frame.loc[870:1169, "relative_bp"] = np.nan
    out, audit = compare(days, frame)
    assert audit[0]["core"]["n"] == 868 and audit[0]["val"]["n"] == 0
    assert out.status.eq("insufficient_history").all() and len(out) == 240
    assert out.score_bp.isna().all()
    with pytest.raises(ValueError, match="覆盖"):
        comparison.align_frozen(out.iloc[1:])


def test_feature_rows_follow_sorted_positions_and_own_storage():
    _, frame = sample()
    frame = frame.sample(frac=1, random_state=82)
    frame.index = np.arange(len(frame)) // 2
    frame.iloc[3, frame.columns.get_loc("x_depth")] = np.nan
    features = ["x_depth", "x_flow"]
    pos = np.array([3, 800, 1, 301, 0])
    expected = frame.iloc[pos][features].to_numpy(dtype=np.float32)
    cols = [frame[k].to_numpy() for k in features]
    x = comparison._feature_rows(cols, pos)
    np.testing.assert_array_equal(x, expected)
    assert x.dtype == np.float32 and x.flags.f_contiguous
    x[:] = 0
    np.testing.assert_array_equal(frame.iloc[pos][features].to_numpy(dtype=np.float32), expected)


def test_clock_evidence_across_training_prediction_and_frozen():
    days, frame = sample()
    clocks = comparison.CLOCK
    frame = frame.astype(dict.fromkeys(clocks, "Int64"))
    t = comparison.OPEN_NS
    missing = [(0, 0), (0, t), (t, 0), (-1, t), (t, -1), (None, t), (t, None), (None, None)]
    for start in (0, 870, 1170):
        for i, pair in enumerate(missing):
            frame.loc[start + i, clocks] = pair
    frame.loc[1170 + len(missing), clocks] = [t, t]
    out, audit = compare(days, frame)
    assert len(out) == 240
    assert (audit[0]["core"]["n"], audit[0]["val"]["n"]) == (870 - len(missing), 300 - len(missing))
    absent = out.status.eq("missing_evidence")
    assert absent.sum() == 6 * len(missing) and out.loc[absent, "score_bp"].isna().all()
    assert out.loc[~absent, "status"].eq("ok").all()
    rows = out[out.model_id.eq("R_absolute_bp")][comparison.KEY + clocks + ["fold", "test_start"]]
    rows = rows.assign(score=3.0, source_sha256="b" * 64, mature_max=days[116])
    proof = pd.concat([rows.assign(model_id=a) for a in ("B", "D")])
    refs, counts = comparison.align_frozen(out, verified=proof)
    n = 40 - len(missing)
    assert counts == {"intents": 40, "B": n, "D": n, "paired": n}
    assert len(refs) == 80 and refs.status.eq("missing_evidence").sum() == 2 * len(missing)
    for pair in [(t, t - 1), (t + 1, None), (None, t + 1)]:
        frame.loc[1170, clocks] = pair
        with pytest.raises(ValueError, match="时钟"):
            compare(days, frame)


def test_zero_clocks_are_not_evidence():
    days, frame = sample()
    out, _ = compare(days, frame)
    one = out.iloc[:1][comparison.KEY + ["fold", "test_start"]].assign(
        score=3.0,
        source_sha256="b" * 64,
        mature_max=days[116],
        source_received_ns=0,
        feature_available_ns=0,
    )
    proof = pd.concat([one.assign(model_id=a) for a in ("B", "D")])
    _, counts = comparison.align_frozen(out, verified=proof)
    frame.loc[1170, comparison.CLOCK] = 0
    new, _ = compare(days, frame)
    assert (counts["B"], counts["D"], counts["paired"], int(new.status.eq("missing_evidence").sum())) == (
        0,
        0,
        0,
        6,
    )
