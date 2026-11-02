#!/usr/bin/env python3
"""按候选表 README 校验 YAML；不读取行情或调用因子计算。

dimensions.yaml 的根为 {dimensions: [...]}; families/*.yaml 每文件一个族。
变体内嵌于 variants，计算链接为 preregistration，模型版本为 model_version。
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
from pathlib import Path
import re
import sys
from typing import Any

import yaml


DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "research/factor-candidates"
DOMAINS = frozenset("stock_l2 stock_daily auction index futures etf cb options hk us macro fundamentals events flows other".split())
QUESTIONS = frozenset(("Q1", "Q2", "Q3", "Q4"))
ROUTES = QUESTIONS | {"B"}
DATA_STATUSES = frozenset(("verified", "per_inventory_1027", "to_check", "unavailable"))
DIMENSION_STATUSES = frozenset(("idea", "specified", "parked", "rejected"))
FAMILY_STATUSES = DIMENSION_STATUSES | {"reviewed", "computed", "in_model"}
FORMS = frozenset("raw ratio_to_adv ratio_to_depth ratio_to_float_cap cs_rank industry_relative vs_prior_window ts_zscore_own_history change_vs_prev_day other".split())
LOGIC_FIELDS = ("mechanism", "observation", "prediction", "horizon", "link_to_algo", "falsifier")
DATA_FIELDS = ("source", "fields", "frequency", "history_from", "coverage", "point_in_time", "status")
REVIEW_FIELDS = ("round", "reviewer", "date", "verdict", "comments", "commit")
ADVANCED = frozenset(("specified", "reviewed", "computed", "in_model"))
ID_PATTERNS = {
    "dimension_id": re.compile(r"DIM-[A-Z0-9]+(?:-[A-Z0-9]+)*", re.ASCII),
    "family_id": re.compile(r"FAM-[A-Z0-9]+(?:-[A-Z0-9]+)*-[0-9]{3}", re.ASCII),
    "variant_id": re.compile(r"VAR-[A-Z0-9]+(?:-[A-Z0-9]+)*-[0-9]{3}-[0-9]{2}", re.ASCII),
}


class CandidateLoader(yaml.SafeLoader):
    """保留 checked: yes/no 的字符串语义，布尔仍可写 true/false。"""


CandidateLoader.yaml_implicit_resolvers = {
    key: [(tag, pattern) for tag, pattern in values if tag != "tag:yaml.org,2002:bool"]
    for key, values in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
CandidateLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false|True|False|TRUE|FALSE)$"), list("tTfF")
)


def _unique_mapping(loader: CandidateLoader, node: yaml.MappingNode) -> dict:
    loader.flatten_mapping(node)
    result: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str):
            raise yaml.constructor.ConstructorError(None, None, "字段名必须是字符串", key_node.start_mark)
        if key in result:
            raise yaml.constructor.ConstructorError(None, None, f"重复字段 {key}", key_node.start_mark)
        result[key] = loader.construct_object(value_node, deep=True)
    return result


CandidateLoader.add_constructor("tag:yaml.org,2002:map", _unique_mapping)


@dataclass(frozen=True)
class Catalog:
    root: Path
    dimensions: list[dict[str, Any]]
    families: list[dict[str, Any]]


class ValidationError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("\n".join(errors))


class Checks:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, file: str, field: str, reason: str) -> None:
        self.errors.append(f"{file}: {field}: {reason}")

    def text(self, value: Any, file: str, field: str) -> bool:
        if isinstance(value, str) and value.strip():
            return True
        self.error(file, field, "须为非空字符串")
        return False

    def mapping(self, value: Any, file: str, field: str) -> dict:
        if isinstance(value, dict):
            return value
        self.error(file, field, "须为 mapping")
        return {}

    def sequence(self, value: Any, file: str, field: str, *, nonempty: bool = False) -> list:
        if not isinstance(value, list) or (nonempty and not value):
            self.error(file, field, "须为非空列表" if nonempty else "须为列表")
            return []
        return value

    def choice(self, value: Any, choices: set | frozenset, file: str, field: str) -> None:
        if not isinstance(value, str) or value not in choices:
            self.error(file, field, "可选值为 " + ", ".join(sorted(choices)))

    def texts(self, value: Any, file: str, field: str, choices=None) -> list:
        values = self.sequence(value, file, field, nonempty=True)
        seen = set()
        for i, item in enumerate(values):
            key = f"{field}[{i}]"
            if self.text(item, file, key):
                if item in seen:
                    self.error(file, key, "列表值重复")
                seen.add(item)
                if choices is not None:
                    self.choice(item, choices, file, key)
        return values

    def required(self, value: dict, fields, file: str, prefix: str = "") -> None:
        for field in fields:
            if field not in value or value[field] is None:
                self.error(file, prefix + field, "缺少必填字段")

    def identifier(self, value: Any, kind: str, file: str, field: str | None = None) -> None:
        if not isinstance(value, str) or not ID_PATTERNS[kind].fullmatch(value):
            self.error(file, field or kind, f"不符合 {kind} 的大写 ASCII ID 格式")


def _read_yaml(path: Path, checks: Checks, file: str) -> Any:
    try:
        return yaml.load(path.read_text(encoding="utf-8-sig"), Loader=CandidateLoader)
    except (OSError, UnicodeError, yaml.YAMLError, RecursionError) as exc:
        checks.error(file, "YAML", str(exc))
        return None


def _sources(values: Any, checks: Checks, file: str, field: str) -> None:
    for i, value in enumerate(checks.sequence(values, file, field)):
        prefix = f"{field}[{i}]."
        source = checks.mapping(value, file, prefix[:-1])
        checks.choice(source.get("checked"), frozenset(("yes", "failed", "no")), file, prefix + "checked")


def _dimension(value: dict, checks: Checks, file: str, prefix: str) -> None:
    checks.required(value, ("dimension_id", "name", "data_domains", "mechanism", "routes",
                            "data_availability", "priority", "priority_reason", "status"), file, prefix)
    checks.identifier(value.get("dimension_id"), "dimension_id", file, prefix + "dimension_id")
    for key in ("name", "mechanism", "priority_reason"):
        checks.text(value.get(key), file, prefix + key)
    checks.texts(value.get("data_domains"), file, prefix + "data_domains", DOMAINS)
    checks.texts(value.get("routes"), file, prefix + "routes", ROUTES)
    availability = checks.mapping(value.get("data_availability"), file, prefix + "data_availability")
    checks.choice(availability.get("status"), DATA_STATUSES, file, prefix + "data_availability.status")
    checks.choice(value.get("priority"), frozenset(("P0", "P1", "P2")), file, prefix + "priority")
    checks.choice(value.get("status"), DIMENSION_STATUSES, file, prefix + "status")
    if value.get("status") in ("parked", "rejected"):
        checks.text(value.get("status_reason"), file, prefix + "status_reason")
    if "literature" in value:
        _sources(value["literature"], checks, file, prefix + "literature")


def _reviews(values: Any, checks: Checks, file: str) -> list:
    reviews = checks.sequence(values, file, "review")
    for i, value in enumerate(reviews):
        prefix = f"review[{i}]."
        review = checks.mapping(value, file, prefix[:-1])
        checks.required(review, REVIEW_FIELDS, file, prefix)
        for key in ("reviewer", "comments", "commit"):
            checks.text(review.get(key), file, prefix + key)
        if not (type(review.get("round")) is int and review["round"] >= 0
                or isinstance(review.get("round"), str) and review["round"].strip()):
            checks.error(file, prefix + "round", "须为非负整数或非空轮次名称")
        date_value = review.get("date")
        try:
            date.fromisoformat(str(date_value))
        except (TypeError, ValueError):
            checks.error(file, prefix + "date", "须为 ISO 日期 YYYY-MM-DD")
        checks.choice(review.get("verdict"), frozenset(("pass", "revise", "reject")), file, prefix + "verdict")
    return reviews


def _family(value: dict, checks: Checks, file: str) -> None:
    checks.required(value, ("family_id", "name", "route", "status"), file)
    checks.identifier(value.get("family_id"), "family_id", file)
    checks.text(value.get("name"), file, "name")
    checks.choice(value.get("route"), frozenset(("A", "B", "reference")), file, "route")
    status = value.get("status")
    checks.choice(status, FAMILY_STATUSES, file, "status")
    if value.get("route") == "reference":
        checks.required(value, ("source_registry", "columns", "column_count", "markets"), file)
        checks.text(value.get("source_registry"), file, "source_registry")
        columns = checks.texts(value.get("columns"), file, "columns")
        checks.texts(value.get("markets"), file, "markets")
        if type(value.get("column_count")) is not int or value["column_count"] != len(columns):
            checks.error(file, "column_count", "须为整数且等于 columns 的列数")
        if status != "in_model":
            checks.error(file, "status", "参照族固定为 in_model")
        return

    checks.required(value, ("dimension_id",), file)
    checks.identifier(value.get("dimension_id"), "dimension_id", file)
    if value.get("route") == "A":
        checks.texts(value.get("a_question"), file, "a_question", QUESTIONS)
    elif value.get("route") == "B" and "a_question" in value:
        checks.error(file, "a_question", "B 路线不能填写 a_question")
    detailed = isinstance(status, str) and status in ADVANCED
    if status == "idea" or detailed:
        checks.required(value, ("logic", "data"), file)
        logic = checks.mapping(value.get("logic"), file, "logic")
        for key in LOGIC_FIELDS if detailed else ("prediction",):
            checks.text(logic.get(key), file, "logic." + key)
        if not detailed:
            for key in LOGIC_FIELDS:
                if key in logic and key != "prediction":
                    checks.text(logic[key], file, "logic." + key)
        data_rows = checks.sequence(value.get("data"), file, "data", nonempty=True)
    else:
        data_rows = checks.sequence(value["data"], file, "data") if "data" in value else []
    if status in ("parked", "rejected"):
        checks.text(value.get("status_reason"), file, "status_reason")
    if detailed:
        checks.required(value, ("role", "scope", "direction", "availability", "computed_forms",
                                "overlap", "cost", "download_estimate", "sources", "review"), file)
    for key, choices in (("role", frozenset(("predictor", "conditioner", "control"))),
                         ("scope", frozenset(("stock", "industry", "market"))),
                         ("cost", frozenset(("C0", "C1", "C2", "C3")))):
        if key in value:
            checks.choice(value[key], choices, file, key)
    if "download_estimate" in value:
        checks.text(value["download_estimate"], file, "download_estimate")
    if "direction" in value:
        direction = checks.mapping(value["direction"], file, "direction")
        checks.choice(direction.get("target"), frozenset(("return", "algo_signal_strength", "none")), file, "direction.target")
        checks.choice(direction.get("sign"), frozenset(("positive", "negative", "nonmonotonic", "unknown")), file, "direction.sign")
        if direction.get("sign") == "nonmonotonic":
            checks.text(direction.get("note"), file, "direction.note")
    if "availability" in value:
        availability = checks.mapping(value["availability"], file, "availability")
        if availability.get("decision_time") != "09:35":
            checks.error(file, "availability.decision_time", '固定为字符串 "09:35"')
        checks.texts(availability.get("inputs"), file, "availability.inputs")
    for i, data in enumerate(data_rows):
        prefix = f"data[{i}]."
        item = checks.mapping(data, file, prefix[:-1])
        if detailed:
            checks.required(item, DATA_FIELDS, file, prefix)
        checks.choice(item.get("status"), DATA_STATUSES, file, prefix + "status")
        for key in ("source", "frequency", "history_from", "coverage"):
            if key in item:
                if key == "history_from" and isinstance(item[key], date):
                    continue
                checks.text(item[key], file, prefix + key)
        if "fields" in item:
            checks.texts(item["fields"], file, prefix + "fields")
        if "point_in_time" in item and type(item["point_in_time"]) is not bool:
            checks.text(item["point_in_time"], file, prefix + "point_in_time")
    if "computed_forms" in value:
        forms = checks.texts(value["computed_forms"], file, "computed_forms", FORMS)
        if value.get("scope") == "market" and any(form in ("cs_rank", "industry_relative") for form in forms):
            checks.error(file, "computed_forms", "market 不能使用 cs_rank、industry_relative")
        if value.get("scope") == "industry" and "industry_relative" in forms:
            checks.error(file, "computed_forms", "industry 不能使用 industry_relative")
        if "other" in forms:
            checks.text(value.get("computed_forms_note"), file, "computed_forms_note")
    if "overlap" in value:
        overlap = checks.mapping(value["overlap"], file, "overlap")
        checks.text(overlap.get("nearest_existing"), file, "overlap.nearest_existing")
    if "sources" in value:
        _sources(value["sources"], checks, file, "sources")
    reviews = _reviews(value["review"], checks, file) if "review" in value else []
    if status in ("reviewed", "computed", "in_model"):
        if not reviews or not isinstance(reviews[-1], dict) or reviews[-1].get("verdict") != "pass":
            checks.error(file, "review", "reviewed 及之后状态的最新一条审核必须为 pass")
    if status in ("computed", "in_model"):
        checks.sequence(value.get("variants"), file, "variants", nonempty=True)
        checks.text(value.get("preregistration"), file, "preregistration")
    if status == "in_model":
        checks.text(value.get("model_version"), file, "model_version")
    if "results" in value:
        for i, result in enumerate(checks.sequence(value["results"], file, "results")):
            if checks.text(result, file, f"results[{i}]"):
                if not re.match(r"^(?:https?://|\.{0,2}/|[A-Za-z0-9_-]+/|\[[^\]]+\]\([^)]+\)$)", result):
                    checks.error(file, f"results[{i}]", "只放 URL 或文件链接")


def load_catalog(root: str | Path = DEFAULT_ROOT) -> Catalog:
    """读取并校验；失败一次列全，不向无效输入生成总览。"""
    root = Path(root)
    checks = Checks()
    raw = _read_yaml(root / "dimensions.yaml", checks, "dimensions.yaml")
    doc = checks.mapping(raw, "dimensions.yaml", "root")
    dimensions = []
    for i, value in enumerate(checks.sequence(doc.get("dimensions"), "dimensions.yaml", "dimensions")):
        item = checks.mapping(value, "dimensions.yaml", f"dimensions[{i}]")
        _dimension(item, checks, "dimensions.yaml", f"dimensions[{i}].")
        dimensions.append(item)
    family_files = sorted((root / "families").glob("*.yaml"))
    if not (root / "families").is_dir():
        checks.error("families/", "directory", "目录不存在")
    families = []
    files: list[str] = []
    for path in family_files:
        file = "families/" + path.name
        item = checks.mapping(_read_yaml(path, checks, file), file, "root")
        _family(item, checks, file)
        if path.stem != item.get("family_id"):
            checks.error(file, "family_id", "文件名必须等于 family_id")
        families.append(item)
        files.append(file)

    dimensions_by_id = set()
    family_ids = set()
    variant_ids = set()
    for i, item in enumerate(dimensions):
        identifier = item.get("dimension_id")
        if isinstance(identifier, str):
            if identifier in dimensions_by_id:
                checks.error("dimensions.yaml", f"dimensions[{i}].dimension_id", "ID 重复")
            dimensions_by_id.add(identifier)
    for item, file in zip(families, files):
        identifier = item.get("family_id")
        if isinstance(identifier, str):
            if identifier in family_ids:
                checks.error(file, "family_id", "ID 重复")
            family_ids.add(identifier)
        if item.get("route") != "reference" or "dimension_id" in item:
            dimension = item.get("dimension_id")
            if not isinstance(dimension, str) or dimension not in dimensions_by_id:
                checks.error(file, "dimension_id", "引用的维度不存在")
    for item, file in zip(families, files):
        if "variants" not in item:
            continue
        for i, value in enumerate(checks.sequence(item["variants"], file, "variants")):
            prefix = f"variants[{i}]."
            variant = checks.mapping(value, file, prefix[:-1])
            identifier = variant.get("variant_id")
            checks.identifier(identifier, "variant_id", file, prefix + "variant_id")
            if isinstance(identifier, str):
                if identifier in variant_ids:
                    checks.error(file, prefix + "variant_id", "ID 重复")
                variant_ids.add(identifier)
            family = variant.get("family_id")
            if not isinstance(family, str) or family not in family_ids:
                checks.error(file, prefix + "family_id", "引用的族不存在")
            elif family != item.get("family_id"):
                checks.error(file, prefix + "family_id", "须属于所在文件的族")
            if isinstance(identifier, str) and isinstance(family, str) and not identifier.startswith("VAR-" + family.removeprefix("FAM-") + "-"):
                checks.error(file, prefix + "variant_id", "须沿用所属族的 KEY 和三位序号")
    if checks.errors:
        raise ValidationError(checks.errors)
    return Catalog(root, dimensions, families)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)
    try:
        catalog = load_catalog(args.root)
    except ValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"校验通过：{len(catalog.dimensions)} 个维度，{len(catalog.families)} 个族")
    return 0


def configure_cli_streams() -> None:
    """工具输出固定 UTF-8，支持 Windows 上含 Unicode 的仓库路径。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


if __name__ == "__main__":
    configure_cli_streams()
    raise SystemExit(main())
