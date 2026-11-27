"""Exercise the Stage 1 executable and its normalized input contract."""

from datetime import date, timedelta
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
OPEN5 = 9 * 3600 + 35 * 60
LUNCH = 11 * 3600 + 30 * 60
RESTART = 13 * 3600
CLOSE = 15 * 3600
CUTS = [34200, OPEN5, 35100, 41100, LUNCH, RESTART, RESTART + 300, 52200, 53820, CLOSE]


@pytest.fixture(scope="module")
def binary(tmp_path_factory):
    root = tmp_path_factory.mktemp("v2_stage1")
    command = []
    if sys.platform == "win32":
        distro = os.environ.get("SIRUI_STAGE1_TEST_WSL", "SiruiGuardA3Local")
        command = ["wsl", "-d", distro, "--exec"]

        def native(path):
            return subprocess.check_output(
                [*command, "wslpath", "-a", path.as_posix()], encoding="utf-8", timeout=15
            ).strip()
    else:
        if not shutil.which("c++"):
            pytest.skip("a C++20 compiler is required")

        def native(path):
            return str(path)

    program = native(root / "stage1")
    sources = [
        ROOT / "scripts/native/v2_stage1_prescreen.cpp",
        ROOT / "因子/algobench/native/intraday_ml/evaluation.cpp",
    ]
    result = subprocess.run(
        [*command, "c++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror",
         *(native(s) for s in sources), "-o", program],
        timeout=120, capture_output=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, result.stderr
    return [*command, "/usr/bin/env", "-i", "PATH=/nonexistent", program]


def days(count):
    start = date(2024, 7, 1)
    output = []
    while len(output) < count:
        if start.weekday() < 5:
            output.append(start.isoformat())
        start += timedelta(days=1)
    return output


def header(calendar):
    return {
        "schema": "sirui.stage1.signed-normalized.v1",
        "sources": [{"path": "test-fixture", "sha256": "a" * 64}],
        "time_contract": "strict-received-watermark-compute-parameter",
        "allow_subset": True,
        "legacy_columns": {"sse": [], "szse": ["old.pipe"]},
        "calendar": calendar,
        "decisions": [{"cut": cut, "second": cut + 10} for cut in CUTS],
    }


def frame(day, *, close_shift=0, afternoon_delay=0, include_cuts=True):
    stocks = []
    multipliers = [1, 2, 3, 4, 5, 5, 7, 8, 9, 10]
    for index in range(1, 33):
        observations = []
        for cut, multiple in zip(CUTS, multipliers):
            if cut != OPEN5 and not include_cuts:
                continue
            flow = multiple * index
            values = dict(flow=flow, b0=-index, volume=index, concurrent_return=index,
                          quantity_buy=index, quantity_sell=index, auction_i25=-.1,
                          auction_i20=-.05, auction_revision=0, overnight_gap=0)
            values["old.pipe"] = -index
            if cut == CLOSE:
                values.update(flow=flow + close_shift, quantity_buy=2 * index + close_shift,
                              quantity_sell=2 * index + close_shift)
            ready = cut + (afternoon_delay if cut == RESTART + 300 else 1)
            observations.append({
                "cut": cut,
                "available_second": ready,
                "strict_prefix_verified": True,
                "clock_receipt": {
                    "max_received_second": cut - 1, "watermark_second": cut,
                    "feature_ready_second": ready, "parameter_release_second": 0,
                },
                "values": values,
            })
        labels = [{"cut": cut, "values": {"close": {
            "entry_second": cut + 11, "end_second": CLOSE, "end_date": day,
            "gross": index / 10000, "net": (index - 2) / 10000,
        }}} for cut in [OPEN5, RESTART + 300]]
        stocks.append({
            "code": f"{index:06}",
            "group_metadata": {"frozen_before_date": True, "industry": "I", "bucket": "B"},
            "observations": observations, "labels": labels,
        })
    return {"date": day, "stocks": stocks, "synchronized_cuts": []}


def run(binary, first, *frames, success=True):
    result = subprocess.run(binary, input="\n".join(map(json.dumps, [first, *frames])),
                            encoding="utf-8", capture_output=True, timeout=25)
    if not success:
        assert result.returncode == 1
        return result.stderr
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def metric(result, factor, cut=OPEN5):
    return next(row for row in result["metrics"]
                if row["pool"] == "sz_main" and row["segment"] == "oof"
                and row["cut"] == cut and row["factor"] == factor)


def test_lunch_boundaries_and_auction_collinearity(binary):
    calendar = days(1)
    result = run(binary, header(calendar), frame(calendar[0]))
    cut = RESTART + 300
    for name in ("velocity.flow", "acceleration.flow", "restart.flow"):
        row = metric(result, name, cut)
        assert row["coverage"] == 1
        assert row["horizons"]["close"]["rankic"]["mean"] == pytest.approx(1)
        assert row["horizons"]["close"]["pic"]["mean"] is None
    auction = metric(result, "auction_alignment")
    assert auction["correlations"]["old.pipe"]["warn_mean_absolute_rank_gte_095"]
    assert auction["correlations"]["old.pipe"]["mean_rank"] == pytest.approx(1)
    tied = run(binary, header(calendar), frame(calendar[0], afternoon_delay=10))
    assert metric(tied, "restart.flow", cut)["coverage"] == 0


def test_same_day_terminal_values_do_not_enter_opening_features(binary):
    calendar = days(11)
    normal = [frame(day) for day in calendar]
    perturbed = [*normal[:-1], frame(calendar[-1], close_shift=10000)]
    before = run(binary, header(calendar), *normal)
    after = run(binary, header(calendar), *perturbed)
    assert before == after
    assert metric(before, "progress.buy")["valid_stock_days"] == 32
    assert metric(before, "relay")["valid_stock_days"] == 8 * 32


def test_missing_days_do_not_shift_lags(binary):
    calendar = days(5)
    complete = [frame(day) for day in calendar]
    present = [complete[0], *complete[2:]]
    result = run(binary, header(calendar), *present)
    assert not result["all_requested_dates_read"]
    assert metric(result, "relay")["valid_stock_days"] == 0
    assert run(binary, header(calendar), *present) == result
    complete_result = run(binary, header(calendar), *complete)
    assert metric(complete_result, "relay")["valid_stock_days"] == 64


def test_missing_receipt_and_cut_tie_leave_opening_missing(binary):
    calendar = days(1)
    sample = frame(calendar[0])
    for idx, row in enumerate(sample["stocks"]):
        observation = row["observations"][1]
        if idx % 2:
            observation.pop("clock_receipt")
        else:
            observation["clock_receipt"]["max_received_second"] = OPEN5
    result = run(binary, header(calendar), sample)
    assert metric(result, "auction_alignment")["valid_stock_days"] == 0


def test_crowding_requires_prior_scale_and_coefficient_history(binary):
    calendar = days(24)
    inputs = []
    for day_index, day in enumerate(calendar):
        sample = frame(day, include_cuts=False)
        sample["synchronized_cuts"] = [OPEN5]
        for stock_index, row in enumerate(sample["stocks"]):
            industry = stock_index // 8
            row["group_metadata"]["industry"] = str(industry)
            row["observations"][0]["values"]["flow"] = (
                math.sin(day_index / 3) + math.cos((industry + 1) * day_index / 5) +
                math.sin((stock_index + 1) * (day_index + 1))
            )
        inputs.append(sample)
    result = run(binary, header(calendar), *inputs)
    assert metric(result, "crowd_market")["valid_stock_days"] == 4 * 32
    assert metric(result, "crowd_industry")["valid_stock_days"] == 4 * 32
    for sample in inputs:
        sample["synchronized_cuts"] = []
    no_watermark = run(binary, header(calendar), *inputs)
    assert metric(no_watermark, "crowd_market")["valid_stock_days"] == 0


def test_bad_maturity_and_blind_dates_are_rejected(binary):
    calendar = days(3)
    frame0 = frame(calendar[0])
    labels = frame0["stocks"][0]["labels"][0]["values"]
    labels["t2"] = dict(labels["close"], end_date=calendar[1])
    assert "maturity" in run(binary, header(calendar), frame0, success=False)
    assert "outside research period" in run(binary, header(["2026-11-02"]), success=False)
