"""核验 C6 识别边界的合成例子；不读取真实行情或估计因子收益。"""

import json
from pathlib import Path
from statistics import mean


def ols(x, y):
    mx, my = mean(x), mean(y)
    vx = sum((v - mx) ** 2 for v in x)
    vy = sum((v - my) ** 2 for v in y)
    cov = sum((a - mx) * (b - my) for a, b in zip(x, y))
    slope = cov / vx
    return {"intercept": my - slope * mx, "slope": slope,
            "r_squared": cov * cov / (vx * vy) if vy else None}


def main():
    # 每个参考价下覆盖全部五种偏移，偏移与参考价无相关。
    pairs = [(b, b - k) for b in range(1000, 1101) for k in range(1, 6)]
    level = ols([p[0] for p in pairs], [p[1] for p in pairs])
    assert abs(level["r_squared"] - 850 / 852) < 1e-12

    spread = list(range(1, 7))
    opposite = ols(spread, [s - 1 for s in spread])
    assert opposite["slope"] == 1 and opposite["r_squared"] == 1

    # 意向 g 在 0..5 均匀、独立于 S；仅保留满足 g<S 的被动订单。
    passive = [(s, g) for s in spread for g in range(6) if g < s]
    filtered = ols([p[0] for p in passive], [p[1] for p in passive])
    assert abs(filtered["slope"] - 0.5) < 1e-12

    # 买价贴最优价和对手价外一tick两种简单规则混合。
    mixtures = []
    for weight in (0.2, 0.5, 0.8):
        fit = ols(spread, [weight * (s - 1) for s in spread])
        assert abs(fit["slope"] - weight) < 1e-12
        mixtures.append({"opposite_rule_weight": weight, **fit})

    # 项目微价的精确代数恒等式：mu = midpoint + S*I/2。
    max_error = 0.0
    for s in spread:
        for qb in (100, 300, 900):
            for qa in (100, 300, 900):
                bid, ask = 1000, 1000 + s
                imbalance = (qb - qa) / (qb + qa)
                micro = (ask * qb + bid * qa) / (qb + qa)
                max_error = max(max_error, abs(micro - (bid + ask) / 2 - s * imbalance / 2))
    assert max_error < 1e-10

    result = {
        "scope": "确定性合成算例，仅检验代数和反例；没有真实L2、IC或统计显著性结果。",
        "independent_offset_price_level_regression": {"orders": len(pairs), **level},
        "one_tick_from_opposite_quote": opposite,
        "passive_selection_induced_slope": {"orders": len(passive), **filtered},
        "simple_rule_mixture_conditional_means": mixtures,
        "microprice_identity_max_absolute_error_ticks": max_error,
    }
    destination = Path(__file__).with_name("algebra_checks.json")
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
