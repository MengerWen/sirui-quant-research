"""代码前波次规格契约校验器 (WaveSpec Schema Validator v2)。

在任何实验编码或算力派发前，对波次假设规格卡执行强类型、第一性原理物理机制与防画地为牢静态拦截：
1. 强校验 9 大基础契约键：
   hypothesis_family / market / boards / decision_grid_rule / features_added /
   max_feature_available_rule / baseline_ref / kill_condition / inherited_trial_count
2. 第一性原理防错左移门禁（写码前 0.01 秒硬拦截）：
   - 边际稀释悖论拦截：扩时点/扩覆盖（多截点或含唤醒）实验严禁以单笔均值（per_trade_mean / neutral_vwap_delta 单笔均值）
     作为淘汰或熔断指标，必须绑定日累计总净收益（total_net_bp / account_daily_pnl_bp）或新增交易边际增量；
   - 信号半衰期与成交尺/持有期匹配拦截：含亚分钟（3s/15s/盘口失衡/快撤）微观快信号时，严禁单绑 60s 延迟 neutral_vwap 作主淘汰尺，
     且严禁单绑 >=30m 长持有期而不测 <=10m 短持有期；
   - 双臂单变量对称门控拦截：arm_gating_contract 校验基线与实验臂选股/正边际门槛严格对称，拦截稻草人基线；
   - 反画地为牢门禁：全天正式波次（fullday_*）禁止无豁免降级为 E_clock_proxy 分钟线、禁止无理由丢弃 14:36..14:55 尾盘高流动性窗口、
     禁止设置 <6 次的单股单日死唤醒上限。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Mapping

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
    "primary_anchor",
    "primary_horizon",
    "horizons_evaluated",
    "arm_gating_contract",
    "data_downgrade_waiver",
    "excluded_regimes_reason",
    "allow_slow_vwap_on_fast_signal_reason",
    "parallel_factor_track_id",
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

VALID_VARIED_DIMENSIONS = frozenset({
    "features",
    "clock_grid",
    "horizon_exit",
    "gating_hurdle",
    "sizing_allocation",
    "execution_anchor",
})

SHORT_HORIZONS = frozenset({"1m", "2m", "3m", "5m", "10m"})
LONG_ONLY_HORIZONS = frozenset({"30m", "60m", "session_end", "11:29", "11:30", "14:56", "14:57"})

_FAMILY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,63}$")
_FEATURE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,63}$")
_PLACEHOLDER_TOKENS = frozenset({"todo", "tbd", "fixme", "placeholder", "none", "null", "unknown"})
_FORBIDDEN_FEATURE_SUBSTRINGS = ("future_", "forward_ret", "realized_exit", "post_decision", "lookahead")
_CLOCK_RE = re.compile(r"^(\d{2}):(\d{2})(?::(\d{2}))?$")
_QUANT_KILL_RE = re.compile(r"(?:<=|>=|<|>|==)\s*-?\d+(?:\.\d+)?|\d+\s*(?:bp|波|waves?)", re.IGNORECASE)

# 亚分钟高频盘口/逐笔快特征识别模式
_SUBMINUTE_FAST_FEATURE_RE = re.compile(
    r"(?:^|_)(?:1s|3s|5s|10s|15s|30s|l1_imb|l3_imb|l5_imb|l10_imb|book_slope|microprice|"
    r"cancel_asym_15s|flow_signed_15s|dump_3s|fast1s|imb_shock)(?:_|$)",
    re.IGNORECASE,
)

# 允许用于扩时点/扩覆盖评估的非稀释总收益或边际增量指标关键字
_TOTAL_OR_MARGINAL_METRIC_TOKENS = (
    "total_net_bp",
    "total_delta",
    "account_daily_pnl",
    "account_pnl",
    "marginal_added",
    "sum_net_bp",
)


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
        max_wakeups = rule.get("max_wakeups_per_stock_day")
        if max_wakeups is not None:
            if type(max_wakeups) is not int or max_wakeups < 6:
                raise WaveSpecValidationError(
                    f"max_wakeups_per_stock_day={max_wakeups!r} 过低（<6 会造成早盘轻度异动后全天失明），"
                    "请改用同股在途持仓互斥锁或短冷却窗控制"
                )
        return dict(rule, _parsed_ns=ns_list)

    if isinstance(rule, str) and len(rule.strip()) >= 4:
        text = rule.strip()
        if text.lower() in _PLACEHOLDER_TOKENS:
            raise WaveSpecValidationError("decision_grid_rule 不得为占位符")
        times = re.findall(r"\b\d{2}:\d{2}(?::\d{2})?\b", text)
        if not times:
            raise WaveSpecValidationError("字符串格式 decision_grid_rule 必须至少包含一个显式 HH:MM 时点")
        ns_list = [_assert_continuous_auction_decision_clock(t) for t in times]
        return {"mode": "rule_expression", "expression": text, "parsed_cutoffs": times, "_parsed_ns": ns_list}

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


def _validate_kill_condition(cond: Any) -> tuple[dict[str, Any] | str, str]:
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
        return dict(cond, max_consecutive_waves=max_waves), metric.strip()

    if isinstance(cond, str):
        text = cond.strip()
        if len(text) < 6 or text.lower() in _PLACEHOLDER_TOKENS or not _QUANT_KILL_RE.search(text):
            raise WaveSpecValidationError(
                "kill_condition 字符串必须包含可证伪的定量比较阈值（例如 'total_delta.ci95_low_bp <= 0' 或连续 2 波熔断）"
            )
        return text, text

    raise WaveSpecValidationError("kill_condition 必须为定量字典或含数值阈值的条件字符串")


def _validate_arm_gating_contract(contract: Any) -> dict[str, Any] | None:
    if contract is None:
        return None
    if not isinstance(contract, Mapping):
        raise WaveSpecValidationError("arm_gating_contract 必须为字典对象")
    varied = str(contract.get("varied_dimension", "features")).strip()
    if varied not in VALID_VARIED_DIMENSIONS:
        raise WaveSpecValidationError(
            f"arm_gating_contract.varied_dimension 必须属于 {sorted(VALID_VARIED_DIMENSIONS)}，当前: {varied!r}"
        )
    base_gate = contract.get("baseline_gating")
    cand_gate = contract.get("candidate_gating")
    if base_gate is not None or cand_gate is not None:
        if not isinstance(base_gate, Mapping) or not isinstance(cand_gate, Mapping):
            raise WaveSpecValidationError("arm_gating_contract 须成对提供 baseline_gating 与 candidate_gating")
        if varied != "gating_hurdle" and dict(base_gate) != dict(cand_gate):
            diff_keys = sorted(
                k for k in (set(base_gate) | set(cand_gate)) if base_gate.get(k) != cand_gate.get(k)
            )
            raise WaveSpecValidationError(
                f"检测到稻草人基线双标：varied_dimension={varied!r} 非门控实验，严禁基线与实验臂门控参数不一致 ({diff_keys})"
            )
    return dict(contract)


def _enforce_first_principles_mechanism_gates(
    raw_spec: Mapping[str, Any],
    *,
    family: str,
    grid_rule: Mapping[str, Any],
    features: tuple[str, ...],
    avail_rule: Mapping[str, Any],
    kill_metric_text: str,
) -> None:
    """第一性原理机制与反画地为牢静态门禁（写代码前拦截四类系统性设计事故）。"""
    mode = grid_rule.get("mode")
    parsed_ns = list(grid_rule.get("_parsed_ns", ()))
    is_expanded_clock = mode in {"clock_grid", "grid_plus_wakeup"} and (
        mode == "grid_plus_wakeup" or len(parsed_ns) > 1
    )
    pos_mode = str(raw_spec.get("position_mode", "stage2_unit")).strip()
    kill_low = kill_metric_text.lower()

    # 门禁 A：扩时点/扩覆盖实验禁止以单笔均值 (per_trade_mean) 作为熔断或淘汰主指标（防边际稀释悖论）
    if is_expanded_clock and pos_mode == "stage2_unit":
        uses_total_or_marginal = any(tok in kill_low for tok in _TOTAL_OR_MARGINAL_METRIC_TOKENS)
        if not uses_total_or_marginal:
            raise WaveSpecValidationError(
                f"边际稀释悖论拦截：扩时点/扩覆盖实验 (mode={mode!r}) 在 stage2_unit 下严禁以单笔均值指标 "
                f"{kill_metric_text!r} 作淘汰或熔断判据（盘中新增正收益交易会拉低早盘尖峰单笔均值触发误杀）；"
                "请改用 *_total_delta / daily_total_net_bp / account_daily_pnl_bp 或 marginal_added 指标"
            )

    # 门禁 B：亚分钟微观快信号禁止单绑 60s 延迟 neutral_vwap 作主尺，且禁止单绑 >=30m 长持有期
    wakeup_str = str(grid_rule.get("wakeup_rule", ""))
    has_fast_signal = any(_SUBMINUTE_FAST_FEATURE_RE.search(f) for f in features) or bool(
        _SUBMINUTE_FAST_FEATURE_RE.search(wakeup_str)
    )
    primary_anchor = str(raw_spec.get("primary_anchor", "")).strip().lower()
    vwap_waiver = str(raw_spec.get("allow_slow_vwap_on_fast_signal_reason", "")).strip()
    if has_fast_signal and not vwap_waiver:
        if "neutral_vwap" in kill_low or primary_anchor == "neutral_vwap":
            raise WaveSpecValidationError(
                "成交尺与信号半衰期错配拦截：规格含亚分钟高频快信号（3s/15s/盘口失衡/快撤），"
                "严禁以 60 秒延迟 neutral_vwap 作主淘汰尺（引入 ~30s 踏空衰减与方向性点差双扣）；"
                "请改用 causal_next_snap_taker（实收下一快照真实扫单尺）作主淘汰尺"
            )

    primary_horizon = str(raw_spec.get("primary_horizon", "")).strip()
    horizons_eval = raw_spec.get("horizons_evaluated")
    if has_fast_signal and primary_horizon in LONG_ONLY_HORIZONS:
        has_short = isinstance(horizons_eval, list) and any(str(h).strip() in SHORT_HORIZONS for h in horizons_eval)
        if not has_short:
            raise WaveSpecValidationError(
                f"持有期与信号半衰期错配拦截：亚分钟微观快信号禁止单绑长持有期 {primary_horizon!r} 而不覆盖 "
                f"{sorted(SHORT_HORIZONS)} 短持有期（长窗随机游走会严重稀释短期微观信噪比）"
            )

    # 门禁 C：全天正式策略波次 (fullday_*) 禁止无豁免降级为 E_clock_proxy 1m 线，禁止无故丢弃 14:36..14:55 尾盘窗口
    is_fullday_campaign = family.lower().startswith("fullday_")
    if is_fullday_campaign:
        if avail_rule.get("clock_basis") == "E_clock_proxy":
            waiver = str(raw_spec.get("data_downgrade_waiver", "")).strip()
            if len(waiver) < 12:
                raise WaveSpecValidationError(
                    "数据源画地为牢拦截：全天正式波次 (fullday_*) 禁止无理由弃用已核证 R_clock 的 l2.snapshot "
                    "而降级为 E_clock_proxy 分钟线；请接入双市 R_clock 快照面板或显式填写 data_downgrade_waiver"
                )
        late_pm_1436_ns = (14 * 60 + 36) * 60 * 1_000_000_000
        if parsed_ns and max(parsed_ns) < late_pm_1436_ns:
            excl_reason = str(raw_spec.get("excluded_regimes_reason", "")).strip()
            if len(excl_reason) < 12:
                raise WaveSpecValidationError(
                    "时段画地为牢拦截：fullday_* 全天波次截点过早结束（未覆盖 14:36..14:55 尾盘高流动性窗口），"
                    "请补充尾盘截点（如 14:45/14:50）或显式填写 excluded_regimes_reason"
                )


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
    arm_gating_contract: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        clean_grid = {k: v for k, v in self.decision_grid_rule.items() if k != "_parsed_ns"}
        out: dict[str, Any] = {
            "hypothesis_family": self.hypothesis_family,
            "market": self.market,
            "boards": list(self.boards),
            "decision_grid_rule": clean_grid,
            "features_added": list(self.features_added),
            "max_feature_available_rule": self.max_feature_available_rule,
            "baseline_ref": self.baseline_ref,
            "kill_condition": self.kill_condition,
            "inherited_trial_count": self.inherited_trial_count,
            "max_date": self.max_date,
        }
        if self.wave_id is not None:
            out["wave_id"] = self.wave_id
        if self.arm_gating_contract is not None:
            out["arm_gating_contract"] = self.arm_gating_contract
        return out


def validate_wave_spec(
    raw_spec: dict[str, Any],
    *,
    min_expected_trials: int | None = None,
    tripped_families: set[str] | frozenset[str] = frozenset(),
) -> WaveSpec:
    """强校验代码前契约规格卡；任一字段缺失、机制错配、画地为牢或试跑台账瞒报即抛 WaveSpecValidationError。"""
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
    kill_cond, kill_metric_text = _validate_kill_condition(raw_spec["kill_condition"])
    gating_contract = _validate_arm_gating_contract(raw_spec.get("arm_gating_contract"))

    _enforce_first_principles_mechanism_gates(
        raw_spec,
        family=family,
        grid_rule=grid_rule,
        features=features,
        avail_rule=avail_rule,
        kill_metric_text=kill_metric_text,
    )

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

    clean_grid = {k: v for k, v in grid_rule.items() if k != "_parsed_ns"}
    return WaveSpec(
        hypothesis_family=family,
        market=market,
        boards=boards,
        decision_grid_rule=clean_grid,
        features_added=features,
        max_feature_available_rule=avail_rule,
        baseline_ref=base_ref,
        kill_condition=kill_cond,
        inherited_trial_count=inherited,
        wave_id=wave_id.strip() if isinstance(wave_id, str) else None,
        max_date=max_date_checked,
        arm_gating_contract=gating_contract,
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
