"""代码前波次规格契约校验器 (WaveSpec Schema Validator)。

在任何实验编码或算力派发前，对波次假设规格卡执行强类型与领域合规静态拦截：
强校验 9 大核心契约键：
  hypothesis_family / market / boards / decision_grid_rule / features_added /
  max_feature_available_rule / baseline_ref / kill_condition / inherited_trial_count
并联动沪深交易规则连续竞价时段、市场×板块映射、深市前序试跑诚实继承 (>=3) 与零证券代码约束。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

from .dev_catalog import DEV_MAX_DATE, assert_zero_security_codes, validate_iso_date

REQUIRED_WAVE_SPEC_FIELDS = (
    "hypothesis_family",
    "market",
    "boards",
    "decision_grid_rule",
    "features_added",
    "max_feature_available_rule",
    "baseline_ref",
    "kill_condition",
    "inherited_trial_count",
)

OPTIONAL_WAVE_SPEC_FIELDS = frozenset({
    "wave_id",
    "description",
    "notes",
    "max_date",
    "eval_kernel_sha256",
    "position_mode",
})

ALLOWED_WAVE_SPEC_FIELDS = frozenset(REQUIRED_WAVE_SPEC_FIELDS) | OPTIONAL_WAVE_SPEC_FIELDS

MARKET_BOARDS: dict[str, frozenset[str]] = {
    "XSHE": frozenset({"00", "300"}),
    "XSHG": frozenset({"60", "688"}),
}

MIN_INHERITED_TRIALS_BY_MARKET: dict[str, int] = {
    "XSHE": 3,
    "XSHG": 0,
}

_FAMILY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,63}$")
_FEATURE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,63}$")
_PLACEHOLDER_TOKENS = frozenset({"todo", "tbd", "fixme", "placeholder", "none", "null", "unknown"})
_FORBIDDEN_FEATURE_SUBSTRINGS = ("future_", "forward_ret", "realized_exit", "post_decision", "lookahead")
_CLOCK_RE = re.compile(r"^(\d{2}):(\d{2})(?::(\d{2}))?$")
_QUANT_KILL_RE = re.compile(r"(?:<=|>=|<|>|==)\s*-?\d+(?:\.\d+)?|\d+\s*(?:bp|波|waves?)", re.IGNORECASE)


class WaveSpecValidationError(ValueError):
    """代码前波次契约规格卡校验失败。"""


def _parse_clock_ns(clock_str: str) -> int:
    m = _CLOCK_RE.match(clock_str.strip())
    if not m:
        raise WaveSpecValidationError(f"非法日内时点格式 {clock_str!r}，须为 HH:MM 或 HH:MM:SS")
    hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3) or "0")
    if not (0 <= hh < 24 and 0 <= mm < 60 and 0 <= ss < 60):
        raise WaveSpecValidationError(f"日内时点超出合法时钟范围: {clock_str!r}")
    return ((hh * 60 + mm) * 60 + ss) * 1_000_000_000


def _assert_continuous_auction_decision_clock(clock_str: str) -> int:
    """核对决策截点位于沪深连续竞价可申报可撤单时段 [09:30:00, 11:30:00) 或 [13:00:00, 14:57:00)。"""
    ns = _parse_clock_ns(clock_str)
    am_start = (9 * 60 + 30) * 60 * 1_000_000_000
    am_end = (11 * 60 + 30) * 60 * 1_000_000_000
    pm_start = 13 * 60 * 60 * 1_000_000_000
    pm_end = (14 * 60 + 57) * 60 * 1_000_000_000
    if not ((am_start <= ns < am_end) or (pm_start <= ns < pm_end)):
        raise WaveSpecValidationError(
            f"决策时点 {clock_str!r} 不在沪深连续竞价时段 [09:30, 11:30) ∪ [13:00, 14:57)"
        )
    return ns


def _validate_decision_grid_rule(rule: Any) -> dict[str, Any]:
    if isinstance(rule, dict):
        mode = rule.get("mode")
        if mode not in {"clock_grid", "grid_plus_wakeup", "single_cutoff"}:
            raise WaveSpecValidationError(
                "decision_grid_rule.mode 仅支持 clock_grid / grid_plus_wakeup / single_cutoff"
            )
        cutoffs = rule.get("cutoffs")
        if not isinstance(cutoffs, list) or not cutoffs or any(not isinstance(c, str) for c in cutoffs):
            raise WaveSpecValidationError("decision_grid_rule.cutoffs 必须为非空时点字符串列表")
        if mode == "single_cutoff" and len(cutoffs) != 1:
            raise WaveSpecValidationError("single_cutoff 模式恰好只能包含 1 个时点")
        ns_list = [_assert_continuous_auction_decision_clock(c) for c in cutoffs]
        if ns_list != sorted(set(ns_list)):
            raise WaveSpecValidationError("decision_grid_rule.cutoffs 必须严格递增且无重复")
        if mode == "grid_plus_wakeup":
            wakeup = rule.get("wakeup_rule")
            if not isinstance(wakeup, str) or len(wakeup.strip()) < 4:
                raise WaveSpecValidationError("grid_plus_wakeup 模式必须显式声明非空 wakeup_rule")
        return dict(rule)

    if isinstance(rule, str) and len(rule.strip()) >= 4:
        text = rule.strip()
        if text.lower() in _PLACEHOLDER_TOKENS:
            raise WaveSpecValidationError("decision_grid_rule 不得为占位符")
        times = re.findall(r"\b\d{2}:\d{2}(?::\d{2})?\b", text)
        if not times:
            raise WaveSpecValidationError("字符串格式 decision_grid_rule 必须至少包含一个显式 HH:MM 时点")
        for t in times:
            _assert_continuous_auction_decision_clock(t)
        return {"mode": "rule_expression", "expression": text, "parsed_cutoffs": times}

    raise WaveSpecValidationError("decision_grid_rule 必须为结构化字典或含显式连续竞价时点的规则字符串")


def _validate_features_added(features: Any) -> list[str]:
    if not isinstance(features, list) or not features:
        raise WaveSpecValidationError("features_added 必须为非空列表")
    normalized: list[str] = []
    for item in features:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            name = item["name"].strip()
            offset = item.get("available_offset_ns", 0)
            if type(offset) is not int or offset > 0:
                raise WaveSpecValidationError(
                    f"特征 {name!r} available_offset_ns={offset!r} 越过决策时刻 (>0 前视)"
                )
        else:
            raise WaveSpecValidationError("features_added 元素必须为特征名字符串或含 name 的字典")

        if not _FEATURE_NAME_RE.match(name) or name.lower() in _PLACEHOLDER_TOKENS:
            raise WaveSpecValidationError(f"非法或占位特征名: {name!r}")
        low = name.lower()
        if any(bad in low for bad in _FORBIDDEN_FEATURE_SUBSTRINGS):
            raise WaveSpecValidationError(f"特征名 {name!r} 含疑似前视泄漏关键字")
        normalized.append(name)

    if len(set(normalized)) != len(normalized):
        raise WaveSpecValidationError("features_added 存在重复特征名")
    return normalized


def _validate_max_feature_available_rule(rule: Any) -> dict[str, Any]:
    if isinstance(rule, dict):
        basis = rule.get("clock_basis")
        if basis not in {"R_clock", "E_clock_proxy", "T_minus_1"}:
            raise WaveSpecValidationError(
                "max_feature_available_rule.clock_basis 必须为 R_clock / E_clock_proxy / T_minus_1"
            )
        max_offset = rule.get("max_offset_ns", 0)
        if type(max_offset) is not int or max_offset > 0:
            raise WaveSpecValidationError(
                f"max_feature_available_rule.max_offset_ns 必须为 <= 0 整数，当前为 {max_offset!r}"
            )
        expr = rule.get("rule", "max_feature_available_at_ns <= decision_at_ns")
        if not isinstance(expr, str) or "<=" not in expr or "decision_at" not in expr:
            raise WaveSpecValidationError(
                "max_feature_available_rule.rule 必须显式包含 '<= decision_at' 因果不等式"
            )
        return dict(rule, max_offset_ns=max_offset, rule=expr)

    if isinstance(rule, str):
        text = rule.strip()
        if (
            "<=" not in text
            or "decision_at" not in text
            or re.search(r">\s*decision_at", text)
            or re.search(r"decision_at\s*\+\s*[1-9]", text)
        ):
            raise WaveSpecValidationError(
                "max_feature_available_rule 字符串必须显式约束 '<= decision_at' 且严禁正偏移"
            )
        return {"clock_basis": "declared_expression", "max_offset_ns": 0, "rule": text}

    raise WaveSpecValidationError("max_feature_available_rule 必须为字典或因果不等式字符串")


def _validate_baseline_ref(ref: Any) -> dict[str, Any] | str:
    if isinstance(ref, dict):
        ref_id = ref.get("id") or ref.get("wave_id") or ref.get("commit") or ref.get("sha256")
        if not isinstance(ref_id, str) or len(ref_id.strip()) < 3 or ref_id.strip().lower() in _PLACEHOLDER_TOKENS:
            raise WaveSpecValidationError("baseline_ref 字典必须包含有效的 id / wave_id / commit / sha256")
        return dict(ref)
    if isinstance(ref, str):
        text = ref.strip()
        if len(text) < 3 or text.lower() in _PLACEHOLDER_TOKENS:
            raise WaveSpecValidationError("baseline_ref 字符串长度过短或为占位符")
        return text
    raise WaveSpecValidationError("baseline_ref 必须为非空字符串或字典")


def _validate_kill_condition(cond: Any) -> dict[str, Any] | str:
    if isinstance(cond, dict):
        metric = cond.get("metric")
        op = cond.get("operator")
        threshold = cond.get("threshold")
        if (
            not isinstance(metric, str)
            or not metric.strip()
            or op not in {"<", "<=", ">", ">=", "=="}
            or type(threshold) not in (int, float)
        ):
            raise WaveSpecValidationError(
                "kill_condition 字典必须包含非空 metric、合法比较算子 operator 及数值 threshold"
            )
        max_waves = cond.get("max_consecutive_waves", 2)
        if type(max_waves) is not int or not 1 <= max_waves <= 2:
            raise WaveSpecValidationError("kill_condition.max_consecutive_waves 必须为 1 或 2")
        return dict(cond, max_consecutive_waves=max_waves)

    if isinstance(cond, str):
        text = cond.strip()
        if len(text) < 6 or text.lower() in _PLACEHOLDER_TOKENS or not _QUANT_KILL_RE.search(text):
            raise WaveSpecValidationError(
                "kill_condition 字符串必须包含可证伪的定量比较阈值（例如 'ci95_low_bp <= 0' 或连续 2 波熔断）"
            )
        return text

    raise WaveSpecValidationError("kill_condition 必须为定量字典或含数值阈值的条件字符串")


@dataclass(frozen=True)
class WaveSpec:
    hypothesis_family: str
    market: str
    boards: tuple[str, ...]
    decision_grid_rule: dict[str, Any]
    features_added: tuple[str, ...]
    max_feature_available_rule: dict[str, Any]
    baseline_ref: dict[str, Any] | str
    kill_condition: dict[str, Any] | str
    inherited_trial_count: int
    wave_id: str | None = None
    max_date: str = DEV_MAX_DATE

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "hypothesis_family": self.hypothesis_family,
            "market": self.market,
            "boards": list(self.boards),
            "decision_grid_rule": self.decision_grid_rule,
            "features_added": list(self.features_added),
            "max_feature_available_rule": self.max_feature_available_rule,
            "baseline_ref": self.baseline_ref,
            "kill_condition": self.kill_condition,
            "inherited_trial_count": self.inherited_trial_count,
            "max_date": self.max_date,
        }
        if self.wave_id is not None:
            out["wave_id"] = self.wave_id
        return out


def validate_wave_spec(
    raw_spec: dict[str, Any],
    *,
    min_expected_trials: int | None = None,
    tripped_families: set[str] | frozenset[str] = frozenset(),
) -> WaveSpec:
    """强校验代码前契约规格卡；任一字段缺失、类型不符、市场板块错配或试跑台账瞒报即抛 WaveSpecValidationError。"""
    if not isinstance(raw_spec, dict):
        raise WaveSpecValidationError("wave_spec 顶层必须为 JSON 对象 (dict)")

    missing = [k for k in REQUIRED_WAVE_SPEC_FIELDS if k not in raw_spec]
    if missing:
        raise WaveSpecValidationError(f"wave_spec 缺少必填契约字段: {missing}")

    unknown = sorted(set(raw_spec) - ALLOWED_WAVE_SPEC_FIELDS)
    if unknown:
        raise WaveSpecValidationError(f"wave_spec 含未登记字段: {unknown}")

    try:
        assert_zero_security_codes(raw_spec)
    except ValueError as exc:
        raise WaveSpecValidationError(f"wave_spec 违反零证券代码约束: {exc}") from exc

    family = raw_spec["hypothesis_family"]
    if (
        not isinstance(family, str)
        or not _FAMILY_RE.match(family.strip())
        or family.strip().lower() in _PLACEHOLDER_TOKENS
    ):
        raise WaveSpecValidationError(f"非法 hypothesis_family: {family!r}")
    family = family.strip()
    if family in tripped_families:
        raise WaveSpecValidationError(
            f"假说族 {family!r} 已触发 stagnation_circuit_breaker 连续两波跨零熔断，禁止继续同族微调"
        )

    market = raw_spec["market"]
    if market not in MARKET_BOARDS:
        raise WaveSpecValidationError(f"market 必须为 'XSHE' 或 'XSHG'（禁止跨市混排），当前: {market!r}")

    boards_raw = raw_spec["boards"]
    if (
        not isinstance(boards_raw, (list, tuple))
        or not boards_raw
        or any(not isinstance(b, str) for b in boards_raw)
    ):
        raise WaveSpecValidationError("boards 必须为非空板块字符串列表")
    boards = tuple(b.strip() for b in boards_raw)
    if len(set(boards)) != len(boards):
        raise WaveSpecValidationError(f"boards 存在重复板块: {boards}")
    allowed_boards = MARKET_BOARDS[market]
    illegal_boards = [b for b in boards if b not in allowed_boards]
    if illegal_boards:
        raise WaveSpecValidationError(
            f"市场 {market} 仅允许板块 {sorted(allowed_boards)}，检测到跨市或非法板块: {illegal_boards}"
        )

    grid_rule = _validate_decision_grid_rule(raw_spec["decision_grid_rule"])
    features = tuple(_validate_features_added(raw_spec["features_added"]))
    avail_rule = _validate_max_feature_available_rule(raw_spec["max_feature_available_rule"])
    base_ref = _validate_baseline_ref(raw_spec["baseline_ref"])
    kill_cond = _validate_kill_condition(raw_spec["kill_condition"])

    inherited = raw_spec["inherited_trial_count"]
    if type(inherited) is not int or inherited < 0:
        raise WaveSpecValidationError(
            f"inherited_trial_count 必须为非负整数（严禁用布尔或浮点代替），当前: {inherited!r}"
        )
    market_floor = MIN_INHERITED_TRIALS_BY_MARKET[market]
    required_floor = max(market_floor, min_expected_trials if min_expected_trials is not None else 0)
    if inherited < required_floor:
        raise WaveSpecValidationError(
            f"{market} inherited_trial_count={inherited} 低于诚实台账下限 {required_floor}"
        )

    max_date = raw_spec.get("max_date", DEV_MAX_DATE)
    try:
        max_date_checked = validate_iso_date(max_date)
    except ValueError as exc:
        raise WaveSpecValidationError(f"max_date 非法: {max_date!r}") from exc
    if max_date_checked > DEV_MAX_DATE:
        raise WaveSpecValidationError(f"wave_spec max_date={max_date_checked} 越过开发期上界 {DEV_MAX_DATE}")

    wave_id = raw_spec.get("wave_id")
    if wave_id is not None and (not isinstance(wave_id, str) or not wave_id.strip()):
        raise WaveSpecValidationError("wave_id 若提供必须为非空字符串")

    return WaveSpec(
        hypothesis_family=family,
        market=market,
        boards=boards,
        decision_grid_rule=grid_rule,
        features_added=features,
        max_feature_available_rule=avail_rule,
        baseline_ref=base_ref,
        kill_condition=kill_cond,
        inherited_trial_count=inherited,
        wave_id=wave_id.strip() if isinstance(wave_id, str) else None,
        max_date=max_date_checked,
    )


def load_and_validate_wave_spec(
    path: str | Path,
    *,
    min_expected_trials: int | None = None,
    tripped_families: set[str] | frozenset[str] = frozenset(),
) -> WaveSpec:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    return validate_wave_spec(
        doc,
        min_expected_trials=min_expected_trials,
        tripped_families=tripped_families,
    )
