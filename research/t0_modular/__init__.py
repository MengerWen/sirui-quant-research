"""沪深 1 亿日内 T0 模块化五层窄腰架构。

职责切分：
- M1 (`m1_panel_clock`): 因子与实收时钟面板底座、无偏分层抽样、静默零值与缺数分离、数据漏斗。
- M2 (`m2_pure_prediction`): 四段无重叠中价特质收益预测、Student-t 有限样本 LCB、真实右删失 KM、组加权正则与事后收缩。
- M3 (`m3_exec_selector`): 最小报价单位感知的三态主被动执行选择器（100% 意图单全分母与 D04 逆向漂移惩罚）。
- M4 (`m4_unified_ledger`): 统一单路径逐股净头寸 T+1 动态账簿、跨向内生对冲、老仓影子价格与集中对冲底仓。
- M5 (`m5_microscope_and_falsification`): 三张总师显微镜底表、脱敏零代码校验与红队四问证伪套件。
"""

from .contracts import (
    ALL_MKT_90_SPOT_10_CASH,
    ALL_MKT_100_SPOT_0_CASH,
    CONCENTRATED_CAPACITY_BASKET,
    DECISION_CUTOFFS_NS_V5,
    DEV_MAX_DATE,
    EQUITY_CONSERVATION_TOL_RMB,
    FEE_ROUNDTRIP_BP,
    INITIAL_EQUITY_RMB,
    OPENING_ANCHOR_SLOT_V5_ID,
    OPENING_ANCHOR_SLOT_V5_NS,
    SEGMENT_NAMES,
    ArtifactHeader,
    BoardId,
    ExecutionAction,
    HorizonSegments,
    RuntimeInvocationLedger,
    Side,
    assert_dev_max_date,
    assert_zero_security_codes,
    compute_tick_burden_bp,
    student_t_finite_sample_z,
)

__all__ = [
    "ALL_MKT_90_SPOT_10_CASH",
    "ALL_MKT_100_SPOT_0_CASH",
    "CONCENTRATED_CAPACITY_BASKET",
    "DECISION_CUTOFFS_NS_V5",
    "DEV_MAX_DATE",
    "EQUITY_CONSERVATION_TOL_RMB",
    "FEE_ROUNDTRIP_BP",
    "INITIAL_EQUITY_RMB",
    "OPENING_ANCHOR_SLOT_V5_ID",
    "OPENING_ANCHOR_SLOT_V5_NS",
    "SEGMENT_NAMES",
    "ArtifactHeader",
    "BoardId",
    "ExecutionAction",
    "HorizonSegments",
    "RuntimeInvocationLedger",
    "Side",
    "assert_dev_max_date",
    "assert_zero_security_codes",
    "compute_tick_burden_bp",
    "student_t_finite_sample_z",
]
