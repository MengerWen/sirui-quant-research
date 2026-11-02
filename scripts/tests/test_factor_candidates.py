from copy import deepcopy
from collections import Counter
import hashlib
import json
from pathlib import Path
import os
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import validate_factor_candidates as validator
import render_factor_candidates as renderer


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


def test_industry_forms_preserve_shared_value(tmp_path):
    value = family("specified")
    value["scope"] = "industry"
    value["computed_forms"] = ["raw", "ts_zscore_own_history"]
    validator.load_catalog(write_catalog(tmp_path, families=[value]))
    value["computed_forms"].append("industry_relative")
    with pytest.raises(validator.ValidationError, match="industry 不能使用 industry_relative"):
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


def test_overview_matrix_grouping_pending_and_source_counts(tmp_path):
    dim2 = dimension()
    dim2.update(dimension_id="DIM-EMPTY", name="空维度", routes=["Q2"])
    dim2["literature"] = [dict(checked="yes"), dict(checked="failed")]
    a = family("specified")
    a["a_question"] = ["Q1", "Q4"]
    a["name"] = "测试|名称\n换行"
    b = family("specified")
    b.update(family_id="FAM-B-001", route="B", sources=[dict(checked="no")])
    del b["a_question"]
    b["review"] = family("reviewed")["review"]
    catalog = validator.load_catalog(write_catalog(tmp_path, dimensions=[dimension(), dim2], families=[a, b, reference()]))
    text = renderer.render_overview(catalog)
    assert "| DIM-TEST | 1 | — | — | 1 | 1 |" in text
    assert "| DIM-EMPTY | — | — | — | — | — |" in text
    assert "暂无候选族。" in text
    assert "测试\\|名称<br>换行" in text
    pending = text.split("## 待审核", 1)[1].split("## 出处抽查", 1)[0]
    assert "FAM-TEST-001" in pending
    assert "FAM-B-001" not in pending
    assert "| yes | 1 |" in text and "| failed | 1 |" in text and "| no | 2 |" in text
    assert "| szse | 2 |" in text
    assert text.index("### DIM-EMPTY") < text.index("### DIM-TEST")


def test_overview_bytes_independent_of_input_order_and_repeat(tmp_path):
    first = family()
    second = family()
    second["family_id"] = "FAM-TEST-002"
    dim2 = dimension()
    dim2["dimension_id"] = "DIM-ANOTHER"
    root = write_catalog(tmp_path, dimensions=[dimension(), dim2], families=[second, first])
    assert renderer.main([str(root)]) == 0
    before = (root / "OVERVIEW.md").read_bytes()
    write_catalog(root, dimensions=[dim2, dimension()], families=[first, second])
    assert renderer.main([str(root)]) == 0
    assert (root / "OVERVIEW.md").read_bytes() == before
    assert b"\r" not in before
    assert renderer.main([str(root), "--check"]) == 0
    (root / "OVERVIEW.md").write_bytes(before + b"changed")
    assert renderer.main([str(root), "--check"]) == 1


def test_overview_invalid_input_preserves_existing_output(tmp_path):
    value = family()
    value["dimension_id"] = "DIM-UNKNOWN"
    root = write_catalog(tmp_path, families=[value])
    (root / "OVERVIEW.md").write_bytes(b"preserved")
    assert renderer.main([str(root)]) == 1
    assert (root / "OVERVIEW.md").read_bytes() == b"preserved"


def test_overview_empty_catalog_and_missing_output(tmp_path):
    root = write_catalog(tmp_path, dimensions=[], families=[])
    assert renderer.main([str(root), "--check"]) == 1
    assert renderer.main([str(root)]) == 0
    text = (root / "OVERVIEW.md").read_text(encoding="utf-8")
    assert "无。" in text
    assert "| yes | 0 |" in text


@pytest.mark.parametrize("script", ["validate_factor_candidates.py", "render_factor_candidates.py"])
def test_cli_unicode_paths_under_windows_gbk_streams(tmp_path, script):
    root = write_catalog(tmp_path / "❗候选")
    env = {**os.environ, "PYTHONIOENCODING": "gbk"}
    command = [sys.executable, str(ROOT / "scripts" / script), str(root)]
    result = subprocess.run(command, capture_output=True, encoding="utf-8", env=env, timeout=20)
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    result = subprocess.run([*command[:-1], str(root / "❗missing")], capture_output=True,
                            encoding="utf-8", env=env, timeout=20)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "YAML" in result.stderr


@pytest.mark.parametrize(("market", "scope_name", "expected"), [
    ("szse", "open5m_corrected_344_scope_v3.json", 344),
    ("sse", "sse_public_340_scope_v3.json", 340),
])
def test_real_reference_inventory_exactly_matches_formal_scope(market, scope_name, expected):
    catalog = validator.load_catalog()
    scope = json.loads((ROOT / "因子/algobench/configs" / scope_name).read_text(encoding="utf-8"))
    source_columns = ([row["model_column"] for row in scope["features"]]
                      if market == "szse" else scope["columns"])
    references = [item for item in catalog.families if item["route"] == "reference" and market in item["markets"]]
    actual = [column for item in references for column in item["columns"]]
    assert len(actual) == expected
    assert Counter(actual) == Counter(source_columns)
    assert all(count == 1 for count in Counter(actual).values())
    assert all(scope["content_sha256"] in item["source_registry"] for item in references)
    evidence = json.loads((catalog.root / "reviews/2026-10-30-reference-authority.json").read_text(encoding="utf-8"))
    authority = evidence["authorities"][market]
    if market == "szse":
        assert authority["runtime"]["sha256"] == "5b608dd623287cce07666741b6d158230c8aa43b7323e48d77181dd6bc0c6aeb"
        assert authority["runtime"]["feature_scope_identity"]["content_sha256"] == scope["content_sha256"]
        authority = authority["scope"]
    assert scope["content_sha256"] == authority["recomputed_content_sha256"]
    assert hashlib.sha256(json.dumps(source_columns, separators=(",", ":")).encode()).hexdigest() == authority["columns_sha256"]


def test_basis_preserves_user_direction_and_priority_with_approved_contract():
    catalog = validator.load_catalog()
    readme = (catalog.root / "README.md").read_text(encoding="utf-8")
    example = readme.split("```yaml\n", 1)[1].split("```", 1)[0]
    seed_path = catalog.root / "families/FAM-BASIS-IM-001.yaml"
    seed = yaml.load(seed_path.read_text(encoding="utf-8"), Loader=validator.CandidateLoader)
    initial = yaml.load(example, Loader=validator.CandidateLoader)
    assert seed["direction"] == initial["direction"]
    assert seed["logic"]["falsifier"] == initial["logic"]["falsifier"]
    assert seed["sources"][0] == initial["sources"][0]
    assert "rule=0, rank=1" in seed["logic"]["observation"]
    assert "不足5个交易日时改用下一合约" in seed["logic"]["observation"]
    dimension = next(item for item in catalog.dimensions if item["dimension_id"] == "DIM-FUT-BASIS")
    assert dimension["status"] == "idea" and dimension["priority"] == "P0"
    assert "Q4" in dimension["routes"]
    assert dimension["priority_reason"] == (
        "邹哥 10-27 点名过基差，并举了今年 7–8 月的例子：年化基差从 7–8 扩大到十几二十时，算法单信号反向。"
        "它属于 A 路线的 Q4，直接回答算法单信号什么时候失效。"
        "所需的指数和期指主力 1 分钟线这个周末随米筐全期取数一起拉，成本档 C1。"
        "test 期覆盖 2026 年 7–8 月，正好能检验这个状态。"
    )
