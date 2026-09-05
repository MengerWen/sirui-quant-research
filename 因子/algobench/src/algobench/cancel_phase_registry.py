"""开盘前五分钟撤单相位因子的唯一命名与展开合同。"""

from __future__ import annotations

from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Mapping, Sequence
import hashlib
import json
from dataclasses import asdict
from pathlib import Path


CANCEL_PHASE_SCHEMA_VERSION = "open5m-cancel-phase-registry-v1"
CANCEL_PHASE_AGE_TOKEN = "1000_10000ms"
CANCEL_PHASE_PERIODS_MS = (500, 1000)
CANCEL_PHASE_HEAT_KERNELS = ("heat_20ms", "heat_50ms")
CANCEL_PHASE_SHARP_KERNEL = "sharp_20_50ms"
CANCEL_PHASE_WINDOW_TOKEN = "win_0930_0935"
CANCEL_PHASE_CORE_VERSION = "cancel-phase-fft-v1"


def cancel_phase_columns() -> tuple[str, ...]:
    return tuple(map(render_cancel_phase_column, expand_cancel_phase_specs()))


def cancel_phase_contract() -> dict[str, object]:
    return {
        "schema_version": "open5m-cancel-phase-only-v1",
        "core_version": CANCEL_PHASE_CORE_VERSION,
        "specs": [asdict(spec) for spec in expand_cancel_phase_specs()],
        "columns": list(cancel_phase_columns()),
        "window": "[09:30:00,09:35:00)",
        "lag_tick_ns": 10_000_000,
    }


def cancel_phase_registry_hash() -> str:
    return hashlib.sha256(json.dumps(cancel_phase_contract(), sort_keys=True).encode()).hexdigest()


def load_cancel_phase_only_registry(path: str | Path) -> dict[str, object]:
    """Load the standalone contract without resolving any base registry."""
    import yaml

    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if raw != cancel_phase_contract():
        raise ValueError("phase-only registry differs from the frozen 24-column contract")
    return raw

_FAMILY_CONTRACTS = (
    ("cph01_cancel_phase_kernel_energy", "event_pairs", "heat"),
    ("cph02_cancel_phase_cross_cycle_coherence", "cross_cycle_pairs", "heat"),
    ("cph03_cancel_phase_cross_fitted_total_variation", "cross_fit_cycles", "heat"),
    ("cph04_cancel_phase_kernel_attention_energy", "all_orders_squared", "heat"),
    ("cph05_cancel_phase_cross_order_kernel_energy", "cross_order_pairs", "heat"),
    ("cph06_cancel_phase_sharp_kernel_energy", "event_pairs", "sharp"),
    ("cph07_cancel_phase_cross_order_sharp_kernel_energy", "cross_order_pairs", "sharp"),
)

CANCEL_PHASE_FAMILY_SIZES = MappingProxyType(
    {
        family_id: len(CANCEL_PHASE_PERIODS_MS)
        * (len(CANCEL_PHASE_HEAT_KERNELS) if kernel_axis == "heat" else 1)
        for family_id, _, kernel_axis in _FAMILY_CONTRACTS
    }
)


@dataclass(frozen=True, slots=True)
class CancelPhaseFactorSpec:
    """一个完整、可序列化的撤单相位因子列定义。"""

    family_id: str
    age_token: str
    period_ms: int
    kernel: str
    denominator: str
    window_token: str


def expand_cancel_phase_specs() -> tuple[CancelPhaseFactorSpec, ...]:
    """按 family→age→period→kernel 展开冻结的 24 列。"""

    specs: list[CancelPhaseFactorSpec] = []
    for family_id, denominator, kernel_axis in _FAMILY_CONTRACTS:
        kernels = CANCEL_PHASE_HEAT_KERNELS if kernel_axis == "heat" else (CANCEL_PHASE_SHARP_KERNEL,)
        for period_ms in CANCEL_PHASE_PERIODS_MS:
            for kernel in kernels:
                specs.append(
                    CancelPhaseFactorSpec(
                        family_id=family_id,
                        age_token=CANCEL_PHASE_AGE_TOKEN,
                        period_ms=period_ms,
                        kernel=kernel,
                        denominator=denominator,
                        window_token=CANCEL_PHASE_WINDOW_TOKEN,
                    )
                )
    return tuple(specs)


def render_cancel_phase_column(spec: CancelPhaseFactorSpec) -> str:
    """渲染严格固定维度顺序的正式列名。"""

    _validate_spec(spec)
    return (
        f"{spec.family_id}"
        f"__age_{spec.age_token}"
        f"__period_{spec.period_ms}ms"
        f"__kernel_{spec.kernel}"
        f"__den_{spec.denominator}"
        f"__{spec.window_token}"
    )


_COLUMN_PATTERN = re.compile(
    r"(?P<family>cph\d{2}_[a-z0-9_]+)"
    r"__age_(?P<age>[a-z0-9_]+)"
    r"__period_(?P<period>\d+)ms"
    r"__kernel_(?P<kernel>[a-z0-9_]+)"
    r"__den_(?P<denominator>[a-z0-9_]+)"
    r"__(?P<window>win_[0-9_]+)"
)


def parse_cancel_phase_column(value: str) -> CancelPhaseFactorSpec:
    """解析列名并对未知 token、乱序或族合同不匹配 fail closed。"""

    if not isinstance(value, str):
        raise TypeError("cancel phase column must be a string")
    match = _COLUMN_PATTERN.fullmatch(value)
    if match is None:
        raise ValueError(f"invalid cancel phase column: {value!r}")
    spec = CancelPhaseFactorSpec(
        family_id=match.group("family"),
        age_token=match.group("age"),
        period_ms=int(match.group("period")),
        kernel=match.group("kernel"),
        denominator=match.group("denominator"),
        window_token=match.group("window"),
    )
    _validate_spec(spec)
    if render_cancel_phase_column(spec) != value:
        raise ValueError(f"non-canonical cancel phase column: {value!r}")
    return spec


def validate_cancel_phase_declaration(
    raw: Mapping[str, object],
) -> tuple[CancelPhaseFactorSpec, ...]:
    """核对 YAML 声明与代码内冻结的业务合同完全相等。"""

    if str(raw.get("schema_version", "")) != CANCEL_PHASE_SCHEMA_VERSION:
        raise ValueError("cancel phase schema_version mismatch")
    if str(raw.get("base_schema_version", "")) != "open5m-count-proxy-registry-v3":
        raise ValueError("cancel phase overlay must extend the v3 count proxy registry")
    expected_scope = {
        "available_at": "09:35:00",
        "window": CANCEL_PHASE_WINDOW_TOKEN,
        "event": "every_eligible_cancel_message",
        "weight": "equal_count",
        "side": "pooled_total",
        "age": CANCEL_PHASE_AGE_TOKEN,
        "lag_tick_ns": 10_000_000,
    }
    fixed_scope = raw.get("fixed_scope")
    if not isinstance(fixed_scope, Mapping) or dict(fixed_scope) != expected_scope:
        raise ValueError("cancel phase fixed_scope differs from the frozen contract")
    expected_axes = {
        "period_ms": list(CANCEL_PHASE_PERIODS_MS),
        "heat_kernel": list(CANCEL_PHASE_HEAT_KERNELS),
        "sharp_kernel": [CANCEL_PHASE_SHARP_KERNEL],
    }
    axes = raw.get("axes")
    if not isinstance(axes, Mapping) or dict(axes) != expected_axes:
        raise ValueError("cancel phase axes differ from the frozen contract")
    families = raw.get("families")
    if not isinstance(families, Sequence) or isinstance(families, (str, bytes)):
        raise ValueError("cancel phase families must be a list")
    expected_families = [
        {
            "family_id": family_id,
            "denominator": denominator,
            "kernel_axis": kernel_axis,
            "formal": True,
            "columns": CANCEL_PHASE_FAMILY_SIZES[family_id],
        }
        for family_id, denominator, kernel_axis in _FAMILY_CONTRACTS
    ]
    if list(families) != expected_families:
        raise ValueError("cancel phase family declaration differs from the frozen contract")
    specs = expand_cancel_phase_specs()
    if len(specs) != 24 or len({render_cancel_phase_column(spec) for spec in specs}) != 24:
        raise ValueError("cancel phase expansion must contain 24 unique columns")
    return specs


def _validate_spec(spec: CancelPhaseFactorSpec) -> None:
    if not isinstance(spec, CancelPhaseFactorSpec):
        raise TypeError("spec must be CancelPhaseFactorSpec")
    contract = next((item for item in _FAMILY_CONTRACTS if item[0] == spec.family_id), None)
    if contract is None:
        raise ValueError(f"unknown cancel phase family: {spec.family_id!r}")
    _, expected_denominator, kernel_axis = contract
    if spec.denominator != expected_denominator:
        raise ValueError("cancel phase family/denominator mismatch")
    expected_kernels = CANCEL_PHASE_HEAT_KERNELS if kernel_axis == "heat" else (CANCEL_PHASE_SHARP_KERNEL,)
    if spec.kernel not in expected_kernels:
        raise ValueError("cancel phase family/kernel mismatch")
    if spec.age_token != CANCEL_PHASE_AGE_TOKEN:
        raise ValueError("cancel phase age token mismatch")
    if spec.period_ms not in CANCEL_PHASE_PERIODS_MS:
        raise ValueError("cancel phase period mismatch")
    if spec.window_token != CANCEL_PHASE_WINDOW_TOKEN:
        raise ValueError("cancel phase window token mismatch")
