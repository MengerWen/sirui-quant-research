from copy import deepcopy
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import validate_factor_candidates as validator


def dimension():
    return dict(dimension_id="DIM-TEST", name="测试维度", data_domains=["stock_l2"],
                mechanism="测试机制", routes=["Q1"],
                data_availability=dict(source="合成数据", history="合成期间", status="to_check"),
                priority="P1", priority_reason="合成判断", status="idea")


def family(status="idea"):
    value = dict(family_id="FAM-TEST-001", dimension_id="DIM-TEST", name="测试族", route="A",
                 a_question=["Q1"], logic=dict(prediction="取值越高信号越强"),
                 data=[dict(source="合成数据", status="to_check")], status=status)
    if status in validator.ADVANCED:
        value.update(role="conditioner", scope="stock",
                     logic={key: "合成说明" for key in validator.LOGIC_FIELDS},
                     direction=dict(target="algo_signal_strength", sign="positive"),
                     availability=dict(decision_time="09:35", inputs=["前一交易日收盘"]),
                     data=[dict(source="合成数据", fields=["close"], frequency="1d",
                                history_from="2024-01-02", coverage="stock", point_in_time=True,
                                status="to_check")], computed_forms=["raw"],
                     overlap=dict(nearest_existing="none"), cost="C0", download_estimate="0 B",
                     sources=[dict(type="oral", who="测试者", date="2026-10-30", checked="no")], review=[])
    if status in ("reviewed", "computed", "in_model"):
        value["review"] = [dict(round=0, reviewer="测试者", date="2026-10-30", verdict="pass",
                                comments="合成审核", commit="synthetic")]
    if status in ("computed", "in_model"):
        value.update(variants=[dict(variant_id="VAR-TEST-001-01", family_id="FAM-TEST-001")],
                     preregistration="../../PLAN/synthetic.yaml")
    if status == "in_model":
        value["model_version"] = "synthetic-v1"
    if status in ("parked", "rejected"):
        value["status_reason"] = "合成原因"
    return value


def reference():
    return dict(family_id="FAM-REF-001", name="合成参照", route="reference",
                source_registry="synthetic.json#columns", columns=["one", "two"],
                column_count=2, markets=["szse"], status="in_model")


def write_catalog(root, *, dimensions=None, families=None):
    root.mkdir(parents=True, exist_ok=True)
    (root / "families").mkdir(exist_ok=True)
    (root / "dimensions.yaml").write_text(yaml.safe_dump(
        {"dimensions": [dimension()] if dimensions is None else dimensions}, allow_unicode=True), encoding="utf-8")
    for i, item in enumerate([family()] if families is None else families):
        name = item.get("family_id") if isinstance(item.get("family_id"), str) else f"invalid-{i}"
        (root / "families" / f"{name}.yaml").write_text(
            yaml.safe_dump(item, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return root


def set_path(value, path, replacement):
    parts = path.split(".")
    for part in parts[:-1]:
        value = value[int(part)] if isinstance(value, list) else value[part]
    value[int(parts[-1]) if isinstance(value, list) else parts[-1]] = replacement


def delete_path(value, path):
    parts = path.split(".")
    for part in parts[:-1]:
        value = value[int(part)] if isinstance(value, list) else value[part]
    del value[int(parts[-1]) if isinstance(value, list) else parts[-1]]


@pytest.mark.parametrize("status", sorted(validator.FAMILY_STATUSES))
def test_each_family_state_accepts_its_required_fields(tmp_path, status):
    validator.load_catalog(write_catalog(tmp_path, families=[family(status)]))


@pytest.mark.parametrize("status", sorted(validator.DIMENSION_STATUSES))
def test_each_dimension_state(tmp_path, status):
    value = dimension()
    value.update(status=status, status_reason="合成原因")
    validator.load_catalog(write_catalog(tmp_path, dimensions=[value]))


@pytest.mark.parametrize("field", ["dimension_id", "name", "data_domains", "mechanism", "routes",
                                  "data_availability", "priority", "priority_reason", "status"])
def test_dimension_required_fields(tmp_path, field):
    value = dimension()
    del value[field]
    with pytest.raises(validator.ValidationError, match=field):
        validator.load_catalog(write_catalog(tmp_path, dimensions=[value]))


@pytest.mark.parametrize(("status", "field"), [
    *[("idea", field) for field in ("family_id", "dimension_id", "name", "route", "logic.prediction", "data")],
    *[("specified", field) for field in ("role", "scope", "direction", "availability", "computed_forms", "overlap",
                                        "cost", "download_estimate", "sources", "review")],
    *[("specified", "logic." + field) for field in validator.LOGIC_FIELDS],
    *[("specified", "data.0." + field) for field in validator.DATA_FIELDS],
    *[("reviewed", "review.0." + field) for field in validator.REVIEW_FIELDS],
    ("computed", "variants"), ("computed", "preregistration"), ("in_model", "model_version"),
    ("parked", "status_reason"), ("rejected", "status_reason"),
])
def test_family_state_required_fields(tmp_path, status, field):
    value = family(status)
    delete_path(value, field)
    with pytest.raises(validator.ValidationError):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


@pytest.mark.parametrize(("path", "allowed", "invalid"), [
    ("data_domains", [[x] for x in sorted(validator.DOMAINS)], ["stocks"]),
    ("routes", [[x] for x in sorted(validator.ROUTES)], ["Q5"]),
    ("priority", ["P0", "P1", "P2"], "P3"),
    ("status", ["idea", "specified"], "computed"),
    ("data_availability.status", sorted(validator.DATA_STATUSES), "unknown"),
])
def test_dimension_enumerations_have_passing_and_failing_yaml(tmp_path, path, allowed, invalid):
    for option in allowed:
        value = dimension()
        set_path(value, path, option)
        validator.load_catalog(write_catalog(tmp_path, dimensions=[value]))
    set_path(value, path, invalid)
    with pytest.raises(validator.ValidationError):
        validator.load_catalog(write_catalog(tmp_path, dimensions=[value]))


@pytest.mark.parametrize(("path", "allowed", "invalid"), [
    ("role", ["predictor", "conditioner", "control"], "condition"),
    ("scope", ["stock", "industry", "market"], "global"),
    ("cost", ["C0", "C1", "C2", "C3"], "C4"),
    ("direction.target", ["return", "algo_signal_strength", "none"], "price"),
    ("direction.sign", ["positive", "negative", "unknown", "nonmonotonic"], "zero"),
    ("data.0.status", sorted(validator.DATA_STATUSES), "unknown"),
    ("sources.0.checked", ["yes", "failed", "no"], "maybe"),
    ("computed_forms", [[x] for x in sorted(validator.FORMS)], ["rank"]),
    ("a_question", [[x] for x in sorted(validator.QUESTIONS)], ["Q5"]),
    ("review.0.verdict", ["pass", "revise", "reject"], "approved"),
    ("route", ["A", "B"], "C"),
    ("status", ["specified"], "registered"),
])
def test_family_enumerations_have_passing_and_failing_yaml(tmp_path, path, allowed, invalid):
    for option in allowed:
        value = family("specified")
        value.update(computed_forms_note="合成说明", review=family("reviewed")["review"])
        value["direction"]["note"] = "先上升后下降"
        set_path(value, path, option)
        if path == "route" and option == "B":
            del value["a_question"]
        validator.load_catalog(write_catalog(tmp_path, families=[value]))
    set_path(value, path, invalid)
    with pytest.raises(validator.ValidationError):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


@pytest.mark.parametrize("status", ["parked", "rejected"])
def test_dimension_terminal_reason(tmp_path, status):
    value = dimension()
    value["status"] = status
    with pytest.raises(validator.ValidationError, match="status_reason"):
        validator.load_catalog(write_catalog(tmp_path, dimensions=[value]))


@pytest.mark.parametrize(("path", "bad", "message"), [
    ("family_id", "FAM-test-001", "family_id"),
    ("dimension_id", "DIM-test", "dimension_id"),
    ("dimension_id", "DIM-UNKNOWN", "维度不存在"),
    ("a_question", [], "a_question"),
    ("availability.decision_time", "09:36", "decision_time"),
    ("availability.inputs", [], "inputs"),
    ("computed_forms", ["other"], "computed_forms_note"),
    ("direction.sign", "nonmonotonic", "direction.note"),
    ("data", [], "data"),
    ("logic.prediction", "", "prediction"),
    ("overlap.nearest_existing", "", "nearest_existing"),
    ("review", [dict(round=0)], "review"),
    ("review.0.date", "not-a-date", "date"),
    ("results", ["单因子效果很好"], "results"),
])
def test_structural_constraints(tmp_path, path, bad, message):
    value = family("specified")
    value["review"] = family("reviewed")["review"]
    set_path(value, path, bad)
    with pytest.raises(validator.ValidationError, match=message):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


@pytest.mark.parametrize("form", ["cs_rank", "industry_relative"])
def test_market_form_constraint_and_stock_exception(tmp_path, form):
    value = family("specified")
    value["computed_forms"] = [form]
    validator.load_catalog(write_catalog(tmp_path, families=[value]))
    value["scope"] = "market"
    with pytest.raises(validator.ValidationError, match="market"):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


@pytest.mark.parametrize("question", [None, [], ["Q1"]])
def test_b_route_cannot_contain_a_question_even_empty(tmp_path, question):
    value = family()
    value["route"] = "B"
    del value["a_question"]
    validator.load_catalog(write_catalog(tmp_path, families=[value]))
    value["a_question"] = question
    with pytest.raises(validator.ValidationError, match="a_question"):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


@pytest.mark.parametrize("status", ["reviewed", "computed", "in_model"])
@pytest.mark.parametrize("verdict", ["revise", "reject", None])
def test_latest_review_must_pass_not_any_historical_pass(tmp_path, status, verdict):
    value = family(status)
    validator.load_catalog(write_catalog(tmp_path, families=[value]))
    if verdict:
        latest = deepcopy(value["review"][-1])
        latest["verdict"] = verdict
        value["review"].append(latest)
    else:
        value["review"] = []
    with pytest.raises(validator.ValidationError, match="最新一条审核"):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


def test_identity_uniqueness_filename_and_foreign_keys(tmp_path):
    path = write_catalog(tmp_path, dimensions=[dimension(), dimension()])
    with pytest.raises(validator.ValidationError, match="ID 重复"):
        validator.load_catalog(path)
    write_catalog(path)
    original = path / "families/FAM-TEST-001.yaml"
    duplicate = path / "families/FAM-OTHER-002.yaml"
    duplicate.write_bytes(original.read_bytes())
    with pytest.raises(validator.ValidationError) as exc:
        validator.load_catalog(path)
    assert "文件名必须等于 family_id" in str(exc.value)
    assert "ID 重复" in str(exc.value)


@pytest.mark.parametrize(("field", "bad", "message"), [
    ("variant_id", "VAR-test-001-01", "ASCII"),
    ("variant_id", "VAR-OTHER-001-01", "KEY"),
    ("family_id", "FAM-UNKNOWN-001", "族不存在"),
    ("family_id", "FAM-REF-001", "所在文件"),
])
def test_variant_identity_and_parent(tmp_path, field, bad, message):
    value = family("computed")
    validator.load_catalog(write_catalog(tmp_path, families=[value, reference()]))
    value["variants"][0][field] = bad
    with pytest.raises(validator.ValidationError, match=message):
        validator.load_catalog(write_catalog(tmp_path, families=[value, reference()]))


def test_variant_ids_unique(tmp_path):
    value = family("computed")
    value["variants"].append(deepcopy(value["variants"][0]))
    with pytest.raises(validator.ValidationError, match="ID 重复"):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


@pytest.mark.parametrize("field", ["family_id", "name", "source_registry", "columns", "column_count", "markets", "status"])
def test_reference_fields_and_exception_from_candidate_review(tmp_path, field):
    value = reference()
    validator.load_catalog(write_catalog(tmp_path, families=[value]))
    del value[field]
    with pytest.raises(validator.ValidationError):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


@pytest.mark.parametrize(("field", "bad"), [
    ("columns", ["one", "one"]), ("column_count", 3), ("column_count", True),
    ("markets", []), ("status", "idea"),
])
def test_reference_counts_and_state(tmp_path, field, bad):
    value = reference()
    value[field] = bad
    with pytest.raises(validator.ValidationError):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


@pytest.mark.parametrize("bad", [None, 1, [], {}, False])
@pytest.mark.parametrize("path", ["role", "scope", "cost", "route", "status", "a_question", "logic", "data", "review", "sources", "direction", "availability", "computed_forms"])
def test_malformed_types_report_errors_without_crashing(tmp_path, path, bad):
    value = family("specified")
    value[path] = bad
    if bad == [] and path in ("review", "sources"):
        return
    with pytest.raises(validator.ValidationError):
        validator.load_catalog(write_catalog(tmp_path, families=[value]))


def test_checked_yes_no_remain_strings_and_bool_is_not_checked(tmp_path):
    path = write_catalog(tmp_path, families=[family("specified")])
    file = path / "families/FAM-TEST-001.yaml"
    for checked in ("yes", "no", "failed"):
        text = yaml.safe_dump(family("specified"), allow_unicode=True).replace("checked: 'no'", f"checked: {checked}")
        file.write_text(text, encoding="utf-8")
        assert validator.load_catalog(path).families[0]["sources"][0]["checked"] == checked
    file.write_text(text.replace("checked: failed", "checked: true"), encoding="utf-8")
    with pytest.raises(validator.ValidationError, match="checked"):
        validator.load_catalog(path)


@pytest.mark.parametrize("text", ["dimensions: [", "dimensions: []\ndimensions: []", "- not-a-mapping", "!!python/object:bad {}", "dimensions: [1]", "1: value", "? [x, y]\n: value"])
def test_yaml_errors_have_file_field_reason(tmp_path, text, capsys):
    write_catalog(tmp_path)
    (tmp_path / "dimensions.yaml").write_text(text, encoding="utf-8")
    assert validator.main([str(tmp_path)]) == 1
    stderr = capsys.readouterr().err
    assert "dimensions.yaml:" in stderr
    assert "Traceback" not in stderr


def test_cli_success_and_missing_files(tmp_path, capsys):
    assert validator.main([str(write_catalog(tmp_path))]) == 0
    assert "校验通过" in capsys.readouterr().out
    assert validator.main([str(tmp_path / "missing")]) == 1
    assert "dimensions.yaml" in capsys.readouterr().err
