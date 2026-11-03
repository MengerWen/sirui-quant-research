from copy import deepcopy
import hashlib
from pathlib import Path
import sys

import pandas as pd
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_batch3 as batch3
import validate_factor_candidates as catalog


def fixture_catalog(path):
    (path / "families").mkdir(parents=True)
    dimension = dict(dimension_id="DIM-TEST", name="合成维度", data_domains=["stock_l2"],
        mechanism="合成机制", routes=["Q1"], priority="P1", priority_reason="合成理由", status="idea",
        data_availability=dict(source="合成", history="合成", status="to_check"))
    (path / "dimensions.yaml").write_text(yaml.safe_dump({"dimensions": [dimension]}, allow_unicode=True), encoding="utf-8")
    families = []
    for family_id in batch3.FAMILIES:
        scope = "market" if family_id == "FAM-LIQUIDITY-COMMON-001" else "stock"
        if family_id == "FAM-LIQCOMMON-INDUSTRY-002":
            scope = "industry"
        family = dict(family_id=family_id, dimension_id="DIM-TEST", name="合成族", route="A",
            a_question=["Q1"], logic={"prediction": "合成方向"}, data=[{"source": "合成", "status": "to_check"}],
            status="idea", scope=scope, computed_forms=["raw"])
        (path / "families" / (family_id + ".yaml")).write_text(yaml.safe_dump(family, allow_unicode=True), encoding="utf-8")
        variant = dict(variant_id="VAR-" + family_id[4:] + "-01", family_id=family_id,
                       definition="合成定义；事件时刻严格早于09:35:00", inputs=["合成历史"],
                       computed_form="raw", basis="合成原文")
        families.append(dict(family_id=family_id, variants=[variant]))
    return {"families": families}


def tree_hashes(path):
    return {str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest() for p in path.rglob("*.yaml")}


def test_overlay_uses_shared_validator_and_preserves_source(tmp_path):
    source = tmp_path / "source"
    payload = fixture_catalog(source)
    before = tree_hashes(source)
    scratch = tmp_path / "scratch"
    proof = batch3.validate_review(payload, source, scratch)
    assert proof["draft_variants"] == 9
    assert len(catalog.load_catalog(scratch).families) == 9
    assert tree_hashes(source) == before


@pytest.mark.parametrize("change", ["duplicate", "wrong_family", "wrong_prefix", "missing_basis", "unknown_form", "cs_rank", "market_relative", "industry_relative"])
def test_invalid_drafts_are_rejected_without_changing_source(tmp_path, change):
    source = tmp_path / "source"
    payload = fixture_catalog(source)
    variant = payload["families"][0]["variants"][0]
    if change == "duplicate":
        payload["families"][0]["variants"].append(deepcopy(variant))
    elif change == "wrong_family":
        variant["family_id"] = batch3.FAMILIES[1]
    elif change == "wrong_prefix":
        variant["variant_id"] = "VAR-TEST-001-01"
    elif change == "missing_basis":
        del variant["basis"]
    elif change in ("market_relative", "industry_relative"):
        target = "FAM-LIQUIDITY-COMMON-001" if change == "market_relative" else "FAM-LIQCOMMON-INDUSTRY-002"
        next(f for f in payload["families"] if f["family_id"] == target)["variants"][0]["computed_form"] = "industry_relative"
    else:
        variant["computed_form"] = "cs_rank" if change == "cs_rank" else "unlisted"
    before = tree_hashes(source)
    with pytest.raises(catalog.ValidationError):
        batch3.validate_review(payload, source, tmp_path / "scratch")
    assert tree_hashes(source) == before


def test_scratch_cannot_be_source_or_existing_directory(tmp_path):
    source = tmp_path / "source"
    payload = fixture_catalog(source)
    for scratch in (source, source / "nested", tmp_path):
        with pytest.raises(ValueError):
            batch3.validate_review(payload, source, scratch)


def test_stage_boundaries_and_unknown_field_presence():
    rows = []
    for stamp, b2, a2 in [("09:24:59", 0, 0), ("09:25:00", 2, 0),
                          ("09:34:59", 0, 0), ("09:35:00", 0, 0),
                          ("14:59:59", None, 0), ("15:00:00", 0, 0)]:
        rows.append(dict(source_event_time="2026-07-03 " + stamp, bid_price_1=10, ask_price_1=10,
                         bid_qty_1=100, ask_qty_1=100, bid_qty_2=b2, ask_qty_2=a2))
    proof = batch3.summarize_snapshot(pd.DataFrame(rows), "2026-07-03")
    assert [proof[k]["rows"] for k in ("091500_092500", "093000_093500", "145700_150000")] == [1, 1, 1]
    assert proof["091500_092500"]["both_unmatched_zero_rows"] == 1
    assert proof["145700_150000"]["complete_layout_rows"] == 0
    assert proof["145700_150000"]["non_null"]["bid_qty_2"] == 0
